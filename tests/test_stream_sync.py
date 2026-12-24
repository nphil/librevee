"""Tests for cross-room synchronized HD streaming and shared microphone across patched Librevee lamps."""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any
import unittest
from unittest.mock import patch

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.librevee import async_setup as librevee_async_setup
from custom_components.librevee.const import (
    CONF_ESPHOME_NOISE_PSK,
    CONF_ESPHOME_PORT,
    CONF_TRANSPORT,
    CONF_UDP_STREAM,
    DOMAIN,
    TRANSPORT_ESPHOME,
)
from custom_components.librevee.effects import ws_api as fx_ws
from custom_components.librevee.lamp import (
    H6072_NUM_PIXELS,
    PATCH_CAP_BAUD_SWITCH,
    PATCH_CAP_EFFECT_GATE,
    PATCH_CAP_MIC,
    PATCH_CAP_RF_PUSH,
    PATCH_CAP_STREAM,
    LibreveeLamp,
    _reverse_rgb_pixels,
)
from custom_components.librevee.looks import LooksStore
from custom_components.librevee.stream_engine import (
    normalize_stream_spec,
    render_h60b0_stream_frame,
    render_stream_frame,
    shift_rgb_hue,
    shift_spec_hue,
)
from custom_components.librevee.stream_sync import (
    DATA_KEY as SYNC_DATA_KEY,
    SYNC_MODES,
    StreamSyncManager,
    compute_sync_offsets,
)

from .test_esphome_lamp_transport import (
    VALID_PSK,
    _FakeApiClient,
    _FakeEntity,
    _FakeReconnect,
    _FakeService,
)
from .test_h60b0_patch2 import H60B0_ALL_CAPS, H60B0_DEVICE_ID, _H60B0ApiClient, _H60B0Reconnect
from .test_lamp_platform import PlatformTestCase
from .ws_call import call_ws, error_code, result

H6072_DEVICE_ID = "AA:BB:CC:DD:EE:FF:00:72"
H6072_2_DEVICE_ID = "AA:BB:CC:DD:EE:FF:00:73"
H6072_ALL_CAPS = (
    PATCH_CAP_STREAM
    | PATCH_CAP_MIC
    | PATCH_CAP_EFFECT_GATE
    | PATCH_CAP_BAUD_SWITCH
    | PATCH_CAP_RF_PUSH
)  # 0x1F


class _H6072ApiClient(_FakeApiClient):
    """Fake ESPHome client exposing H6072 Patch 2 entities & actions."""

    def __init__(self, *args: Any, include_patch2: bool = True, **kwargs: Any) -> None:
        if include_patch2 and kwargs.get("services") is None:
            kwargs["services"] = [
                "lamp_turn",
                "lamp_brightness",
                "lamp_colorwc",
                "lamp_pt_real",
                "lamp_razer",
                "lamp_request_state",
                "lamp_stream_h6072",
                "lamp_stream_stop",
            ]
        super().__init__(*args, **kwargs)
        self._include_patch2 = include_patch2
        self.switch_calls: list[tuple[int, bool]] = []

    async def list_entities_services(self) -> tuple[list[_FakeEntity], list[_FakeService]]:
        entities, services = await super().list_entities_services()
        if self._include_patch2:
            entities.extend(
                [
                    _FakeEntity(6, "rf_event"),
                    _FakeEntity(7, "microphone"),
                    _FakeEntity(8, "microphone_level"),
                    _FakeEntity(9, "microphone_peak"),
                    _FakeEntity(10, "microphone_beat"),
                ]
            )
        return entities, services

    def switch_command(self, key: int, state: bool) -> None:
        self.switch_calls.append((key, bool(state)))


class _H6072Reconnect(_FakeReconnect):
    def __init__(
        self,
        *,
        device_id: str = H6072_DEVICE_ID,
        initial_patched: bool = True,
        initial_caps: int = H6072_ALL_CAPS,
        initial_mic_on: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._device_id = device_id
        self._initial_patched = initial_patched
        self._initial_caps = initial_caps
        self._initial_mic_on = initial_mic_on

    async def start(self) -> None:
        await self.client.connect(login=True)
        await self.on_connect()
        self.client.push_state(5, True)
        self.client.push_state(4, self._device_id)
        self.client.push_state(3, "H6072 BLE hw 3.01.01 sw 2.04.10")
        payload: dict[str, Any] = {
            "onOff": 1,
            "brightness": 80,
            "r": 255,
            "g": 120,
            "b": 40,
            "kelvin": 0,
            "mode": 21,
            "pt": "uwEAsgAI",
        }
        if self._initial_patched:
            payload.update(
                {
                    "patched": True,
                    "patch_caps": self._initial_caps,
                    "num_pixels": H6072_NUM_PIXELS,
                }
            )
        self.client.push_state(1, json.dumps(payload))
        if isinstance(self.client, _H6072ApiClient) and self.client._include_patch2:
            self.client.push_state(7, self._initial_mic_on)
            self.client.push_state(6, "")


class PureStreamSyncMathTest(unittest.TestCase):
    def test_hue_shift_and_spec_shift(self) -> None:
        self.assertEqual(shift_rgb_hue((255, 0, 0), 0.0), (255, 0, 0))
        self.assertEqual(shift_rgb_hue((255, 0, 0), 360.0), (255, 0, 0))
        self.assertEqual(shift_rgb_hue((255, 0, 0), 180.0), (0, 255, 255))
        self.assertEqual(shift_rgb_hue((255, 0, 0), 120.0), (0, 255, 0))
        self.assertEqual(shift_rgb_hue((255, 0, 0), 240.0), (0, 0, 255))

        spec = normalize_stream_spec(
            {
                "colors": [[255, 0, 0], [0, 255, 0]],
                "ripple_color": [0, 0, 255],
                "motion": "flow",
                "speed": 60,
                "brightness": 85,
            }
        )
        self.assertIs(shift_spec_hue(spec, 0.0), spec)
        comp = shift_spec_hue(spec, 180.0)
        self.assertEqual(comp.stops[0].color, (0, 255, 255))
        self.assertEqual(comp.stops[1].color, (255, 0, 255))
        self.assertEqual(comp.ripple_color, (255, 255, 0))
        self.assertEqual(comp.brightness, 85)
        self.assertEqual(comp.speed, 60)

    def test_compute_sync_offsets(self) -> None:
        self.assertEqual(SYNC_MODES, ("mirror", "wave", "complement"))
        self.assertEqual([compute_sync_offsets("mirror", i, 2) for i in range(2)], [(0.0, 0.0), (0.0, 0.0)])
        self.assertEqual([compute_sync_offsets("wave", i, 2) for i in range(2)], [(0.0, 0.0), (-0.5, 0.0)])
        self.assertEqual(
            [compute_sync_offsets("complement", i, 2) for i in range(2)],
            [(0.0, 0.0), (0.0, 180.0)],
        )
        p0, h0 = compute_sync_offsets("wave", 0, 3)
        p1, _ = compute_sync_offsets("wave", 1, 3)
        p2, _ = compute_sync_offsets("wave", 2, 3)
        self.assertEqual((p0, h0), (0.0, 0.0))
        self.assertAlmostEqual(p1, -1.0 / 3.0)
        self.assertAlmostEqual(p2, -2.0 / 3.0)
        self.assertEqual(
            [compute_sync_offsets("complement", i, 3)[1] for i in range(3)],
            [0.0, 120.0, 240.0],
        )

    def test_phase_offset_exact_lag_and_default_identity(self) -> None:
        spec = normalize_stream_spec(
            {"colors": ["#ff0000", "#00ff00", "#0000ff"], "motion": "flow", "speed": 50}
        )
        spd = 0.15 + (spec.speed / 100.0) * 1.85
        # Default render == explicit phase_offset=0.0, hue_shift_deg=0.0
        self.assertEqual(
            render_stream_frame(spec, 1.25),
            render_stream_frame(spec, 1.25, phase_offset=0.0, hue_shift_deg=0.0),
        )
        self.assertEqual(
            render_h60b0_stream_frame(spec, 1.25),
            render_h60b0_stream_frame(spec, 1.25, phase_offset=0.0, hue_shift_deg=0.0),
        )

        # In `flow`, phase = (t * spd * 0.25 + phase_offset) % 1.0, so lagging by -0.5 cycles
        # at t = t0 + half_period produces the EXACT same frame as phase_offset=0.0 at t = t0!
        half_period_s = 0.5 / (spd * 0.25)
        f_lead_h6072 = render_stream_frame(spec, 0.3, phase_offset=0.0)
        f_lag_h6072 = render_stream_frame(spec, 0.3 + half_period_s, phase_offset=-0.5)
        self.assertEqual(f_lead_h6072, f_lag_h6072)
        self.assertNotEqual(
            render_stream_frame(spec, 0.3, phase_offset=0.0),
            render_stream_frame(spec, 0.3, phase_offset=-0.5),
        )

        # Same exact phase lag on H60B0 ring (index 0 of returned tuple)
        f_lead_h60b0 = render_h60b0_stream_frame(spec, 0.3, phase_offset=0.0)
        f_lag_h60b0 = render_h60b0_stream_frame(spec, 0.3 + half_period_s, phase_offset=-0.5)
        self.assertEqual(f_lead_h60b0[0], f_lag_h60b0[0])
        self.assertNotEqual(
            render_h60b0_stream_frame(spec, 0.3, phase_offset=0.0)[0],
            render_h60b0_stream_frame(spec, 0.3, phase_offset=-0.5)[0],
        )


class StreamSyncIntegrationTest(PlatformTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.clients: list[Any] = []
        self.sync_mgr = StreamSyncManager(self.hass)
        self.hass.data[SYNC_DATA_KEY] = self.sync_mgr

    async def _make_h6072(
        self,
        *,
        device_id: str = H6072_DEVICE_ID,
        name: str = "Lyra",
        initial_patched: bool = True,
        initial_mic_on: bool = False,
    ) -> tuple[LibreveeLamp, _H6072ApiClient]:
        looks = LooksStore(self.hass)
        await looks.async_load()

        def client_factory(*args: Any, **kwargs: Any) -> _H6072ApiClient:
            cli = _H6072ApiClient(*args, include_patch2=initial_patched, **kwargs)
            self.clients.append(cli)
            return cli

        def reconnect_factory(**kwargs: Any) -> _H6072Reconnect:
            return _H6072Reconnect(
                device_id=device_id,
                initial_patched=initial_patched,
                initial_mic_on=initial_mic_on,
                **kwargs,
            )

        lamp = LibreveeLamp(
            self.hass,
            device_id=device_id,
            sku="H6072",
            name=name,
            host="127.0.0.1",
            client=None,
            looks=looks,
            options={
                CONF_TRANSPORT: TRANSPORT_ESPHOME,
                CONF_ESPHOME_PORT: 6053,
                CONF_ESPHOME_NOISE_PSK: VALID_PSK,
                CONF_UDP_STREAM: True,
            },
            auto_fetch_scenes=False,
            esphome_kwargs={
                "min_interval": 0.01,
                "client_factory": client_factory,
                "reconnect_factory": reconnect_factory,
            },
        )
        await lamp.async_start(first_reply_timeout=2.0)
        await self.hass.async_block_till_done()
        entry = self.add_entry(DOMAIN, unique_id=device_id)
        await self.load_platforms(lamp, entry)
        return lamp, self.clients[-1]

    async def _make_h60b0(
        self,
        *,
        device_id: str = H60B0_DEVICE_ID,
        name: str = "Uplighter",
        initial_patched: bool = True,
    ) -> tuple[LibreveeLamp, _H60B0ApiClient]:
        looks = LooksStore(self.hass)
        await looks.async_load()

        def client_factory(*args: Any, **kwargs: Any) -> _H60B0ApiClient:
            cli = _H60B0ApiClient(*args, include_patch2_entities=initial_patched, **kwargs)
            self.clients.append(cli)
            return cli

        def reconnect_factory(**kwargs: Any) -> _H60B0Reconnect:
            return _H60B0Reconnect(
                initial_patched=initial_patched,
                initial_caps=H60B0_ALL_CAPS,
                **kwargs,
            )

        lamp = LibreveeLamp(
            self.hass,
            device_id=device_id,
            sku="H60B0",
            name=name,
            host="127.0.0.1",
            client=None,
            looks=looks,
            options={
                CONF_TRANSPORT: TRANSPORT_ESPHOME,
                CONF_ESPHOME_PORT: 6053,
                CONF_ESPHOME_NOISE_PSK: VALID_PSK,
                CONF_UDP_STREAM: True,
            },
            auto_fetch_scenes=False,
            esphome_kwargs={
                "min_interval": 0.01,
                "client_factory": client_factory,
                "reconnect_factory": reconnect_factory,
            },
        )
        await lamp.async_start(first_reply_timeout=2.0)
        await self.hass.async_block_till_done()
        entry = self.add_entry(DOMAIN, unique_id=device_id)
        await self.load_platforms(lamp, entry)
        return lamp, self.clients[-1]

    async def test_mirror_wave_and_complement_across_mixed_h6072_and_h60b0(self) -> None:
        lyra, cli_lyra = await self._make_h6072()
        upl, cli_upl = await self._make_h60b0()
        try:
            e_lyra = lyra.primary_entity_id
            e_upl = upl.primary_entity_id
            assert e_lyra and e_upl
            fixed_t = 0.4
            clock = lambda: fixed_t  # noqa: E731

            # 1. Mirror mode: both render exact same clock with 0 phase offset and 0 hue shift
            flow_spec = {
                "colors": ["#ff0000", "#00ff00", "#0000ff"],
                "motion": "flow",
                "speed": 50,
                "brightness": 100,
            }
            norm_flow = normalize_stream_spec(flow_spec)
            res = await self.sync_mgr.async_start_sync(
                [e_lyra, e_upl], flow_spec, mode="mirror", name="Mirror Mix", clock_fn=clock
            )
            self.assertEqual(res["mode"], "mirror")
            self.assertEqual(res["entity_ids"], [e_lyra, e_upl])
            self.assertEqual(lyra.stream_runner.phase_offset, 0.0)
            self.assertEqual(upl.stream_runner.phase_offset, 0.0)
            self.assertEqual(lyra.stream_runner.hue_shift_deg, 0.0)
            self.assertEqual(upl.stream_runner.hue_shift_deg, 0.0)

            lyra_calls = [c for c in cli_lyra.calls if c[0] == "lamp_stream_h6072"]
            upl_calls = [c for c in cli_upl.calls if c[0] == "lamp_stream_h60b0"]
            self.assertTrue(lyra_calls and upl_calls)

            exp_lyra_px, exp_ww, exp_cw = render_stream_frame(norm_flow, fixed_t, phase_offset=0.0)
            self.assertEqual(
                base64.b64decode(lyra_calls[-1][1]["pixels_b64"]),
                _reverse_rgb_pixels(exp_lyra_px),
            )
            self.assertEqual(lyra_calls[-1][1]["ww"], exp_ww)
            self.assertEqual(lyra_calls[-1][1]["cw"], exp_cw)

            exp_upl_ring, exp_rip, *_ = render_h60b0_stream_frame(norm_flow, fixed_t, phase_offset=0.0)
            self.assertEqual(base64.b64decode(upl_calls[-1][1]["pixels_b64"]), exp_upl_ring)
            self.assertEqual(
                (
                    upl_calls[-1][1]["ripple_r"],
                    upl_calls[-1][1]["ripple_g"],
                    upl_calls[-1][1]["ripple_b"],
                ),
                exp_rip,
            )

            # 2. Wave mode: lamp 0 gets phase_offset=0.0, lamp 1 gets phase_offset=-0.5
            cli_lyra.calls.clear()
            cli_upl.calls.clear()
            res_wave = await self.sync_mgr.async_start_sync(
                [e_lyra, e_upl], flow_spec, mode="wave", clock_fn=clock
            )
            self.assertEqual(res_wave["mode"], "wave")
            self.assertEqual(lyra.stream_runner.phase_offset, 0.0)
            self.assertEqual(upl.stream_runner.phase_offset, -0.5)

            upl_wave_calls = [c for c in cli_upl.calls if c[0] == "lamp_stream_h60b0"]
            self.assertTrue(upl_wave_calls)
            exp_wave_ring, _, *_ = render_h60b0_stream_frame(norm_flow, fixed_t, phase_offset=-0.5)
            self.assertEqual(base64.b64decode(upl_wave_calls[-1][1]["pixels_b64"]), exp_wave_ring)
            self.assertNotEqual(exp_wave_ring, exp_upl_ring)

            # 3. Complement mode: lamp 0 stays red (255,0,0), lamp 1 shifts +180 deg to cyan (0,255,255)
            cli_lyra.calls.clear()
            cli_upl.calls.clear()
            red_spec = {
                "colors": [[255, 0, 0]],
                "ripple_color": [255, 0, 0],
                "motion": "still",
                "brightness": 100,
            }
            res_comp = await self.sync_mgr.async_start_sync(
                [e_lyra, e_upl], red_spec, mode="complement", clock_fn=clock
            )
            self.assertEqual(res_comp["mode"], "complement")
            self.assertEqual(lyra.stream_runner.hue_shift_deg, 0.0)
            self.assertEqual(upl.stream_runner.hue_shift_deg, 180.0)

            lyra_comp_calls = [c for c in cli_lyra.calls if c[0] == "lamp_stream_h6072"]
            upl_comp_calls = [c for c in cli_upl.calls if c[0] == "lamp_stream_h60b0"]
            lyra_px = base64.b64decode(lyra_comp_calls[-1][1]["pixels_b64"])
            upl_ring = base64.b64decode(upl_comp_calls[-1][1]["pixels_b64"])
            self.assertEqual(tuple(lyra_px[:3]), (255, 0, 0))
            # The ring is the hue-shifted cyan after the controller's 150 per-pixel cap (255+255 -> 75+75).
            self.assertEqual(tuple(upl_ring[:3]), (0, 75, 75))
            self.assertEqual(
                (
                    upl_comp_calls[-1][1]["ripple_r"],
                    upl_comp_calls[-1][1]["ripple_g"],
                    upl_comp_calls[-1][1]["ripple_b"],
                ),
                (0, 102, 102),  # and the ripple after its 204 cap
            )
        finally:
            await self.sync_mgr.async_stop_sync(None)
            await lyra.async_stop()
            await upl.async_stop()

    async def test_shared_microphone_auto_enable_disable_and_preserve_user_mic(self) -> None:
        lyra, cli_lyra = await self._make_h6072(initial_mic_on=False)
        upl, cli_upl = await self._make_h60b0()
        try:
            e_lyra = lyra.primary_entity_id
            e_upl = upl.primary_entity_id
            assert e_lyra and e_upl
            self.assertIs(lyra.microphone_enabled, False)
            self.assertIs(upl.microphone_enabled, False)

            sound_spec = {
                "colors": ["#ff4000", "#0080ff"],
                "motion": "sound",
                "speed": 60,
                "brightness": 100,
            }
            norm_sound = normalize_stream_spec(sound_spec)
            fixed_t = 0.25
            clock = lambda: fixed_t  # noqa: E731

            # Omitting mic_source_entity_id defaults to entity_ids[0] (Lyra) and auto-enables its mic
            res = await self.sync_mgr.async_start_sync(
                [e_lyra, e_upl], sound_spec, mode="mirror", clock_fn=clock
            )
            self.assertEqual(res["mic_source"], e_lyra)
            self.assertIs(lyra.microphone_enabled, True)
            self.assertEqual(cli_lyra.switch_calls[-1], (7, True))
            self.assertEqual(cli_upl.switch_calls, [])

            # Push audio energy ONLY on Lyra (Uplighter's own mic remains silent 0/0/False)
            cli_lyra.push_state(8, 220)
            cli_lyra.push_state(9, 245)
            cli_lyra.push_state(10, True)
            cli_upl.calls.clear()
            await asyncio.sleep(0.06)

            upl_sound_calls = [c for c in cli_upl.calls if c[0] == "lamp_stream_h60b0"]
            self.assertTrue(upl_sound_calls)
            exp_active_ring, exp_active_rip, *_ = render_h60b0_stream_frame(
                norm_sound, fixed_t, mic_level=220, mic_peak=245, mic_beat=True
            )
            exp_idle_ring, *_ = render_h60b0_stream_frame(
                norm_sound, fixed_t, mic_level=0, mic_peak=0, mic_beat=False
            )
            self.assertEqual(base64.b64decode(upl_sound_calls[-1][1]["pixels_b64"]), exp_active_ring)
            self.assertEqual(
                (
                    upl_sound_calls[-1][1]["ripple_r"],
                    upl_sound_calls[-1][1]["ripple_g"],
                    upl_sound_calls[-1][1]["ripple_b"],
                ),
                exp_active_rip,
            )
            self.assertNotEqual(exp_active_ring, exp_idle_ring)

            # Stopping sync turns off the auto-enabled mic and sends lamp_stream_stop to both lamps
            stop_res = await self.sync_mgr.async_stop_sync(e_lyra)
            self.assertTrue(stop_res["stopped"])
            self.assertIs(lyra.microphone_enabled, False)
            self.assertEqual(cli_lyra.switch_calls[-1], (7, False))
            self.assertTrue(any(c[0] == "lamp_stream_stop" for c in cli_lyra.calls))
            self.assertTrue(any(c[0] == "lamp_stream_stop" for c in cli_upl.calls))

            # Now user already has Lyra's mic ON before starting sync -> must stay ON after stop!
            await lyra.async_set_microphone(True)
            cli_lyra.switch_calls.clear()
            await self.sync_mgr.async_start_sync(
                [e_lyra, e_upl], sound_spec, mode="mirror", mic_source_entity_id=e_lyra, clock_fn=clock
            )
            self.assertEqual(cli_lyra.switch_calls, [])  # did not redundantly toggle
            await self.sync_mgr.async_stop_sync(e_lyra)
            self.assertIs(lyra.microphone_enabled, True)
            self.assertEqual(cli_lyra.switch_calls, [])  # preserved user's mic=ON!
        finally:
            await self.sync_mgr.async_stop_sync(None)
            await lyra.async_stop()
            await upl.async_stop()

    async def test_rf_remote_and_user_action_detach_cleanly(self) -> None:
        lyra, cli_lyra = await self._make_h6072(initial_mic_on=False)
        upl, cli_upl = await self._make_h60b0()
        lyra2, cli_lyra2 = await self._make_h6072(device_id=H6072_2_DEVICE_ID, name="Bedroom Lyra")
        try:
            e_lyra = lyra.primary_entity_id
            e_upl = upl.primary_entity_id
            e_lyra2 = lyra2.primary_entity_id
            assert e_lyra and e_upl and e_lyra2

            sound_spec = {"colors": ["#ff0055", "#00ccff"], "motion": "sound", "speed": 50}

            # 2-lamp sync with auto-mic on Lyra: RF remote press on Lyra ends the sync; the Uplighter
            # keeps moving to Lyra's microphone, which goes off with its look.
            await self.sync_mgr.async_start_sync([e_lyra, e_upl], sound_spec, mode="wave")
            self.assertTrue(self.sync_mgr.status()["active"])
            self.assertIs(lyra.microphone_enabled, True)

            cli_lyra.push_state(6, json.dumps({"key": "color_cycle", "code": 5, "seq": 1}))
            await self.hass.async_block_till_done()

            self.assertFalse(self.sync_mgr.status()["active"])
            self.assertFalse(lyra.stream_runner.active)
            self.assertTrue(upl.stream_runner.active)
            self.assertIs(lyra.microphone_enabled, True)

            await upl.async_stop_stream_effect(send_stop=True)
            self.assertIs(lyra.microphone_enabled, False)

            # 3-lamp sync where detached lamp IS the mic source: remaining 2 lamps stay synced
            # and keep reading audio while the detached mic source remains connected.
            await self.sync_mgr.async_start_sync(
                [e_lyra, e_upl, e_lyra2],
                sound_spec,
                mode="mirror",
                mic_source_entity_id=e_lyra,
            )
            self.assertIs(lyra.microphone_enabled, True)

            # Manual HA command on Lyra detaches ONLY Lyra
            await lyra.async_turn_on(rgb=(0, 255, 0))
            await self.hass.async_block_till_done()

            st = self.sync_mgr.status()
            self.assertTrue(st["active"])
            self.assertEqual(st["groups"][0]["entity_ids"], [e_upl, e_lyra2])
            self.assertEqual(st["groups"][0]["mic_source"], e_lyra)
            self.assertIs(lyra.microphone_enabled, True)  # still feeding remaining 2 lamps
            self.assertTrue(upl.stream_runner.active)
            self.assertTrue(lyra2.stream_runner.active)

            # Stopping remaining group releases Lyra's auto-enabled mic cleanly
            await self.sync_mgr.async_stop_sync(e_upl)
            self.assertFalse(self.sync_mgr.status()["active"])
            self.assertIs(lyra.microphone_enabled, False)
        finally:
            await self.sync_mgr.async_stop_sync(None)
            await lyra.async_stop()
            await upl.async_stop()
            await lyra2.async_stop()

    async def test_ws_commands_and_ha_services(self) -> None:
        self.assertTrue(await librevee_async_setup(self.hass, {}))
        # Use the manager initialized by async_setup
        self.sync_mgr = self.hass.data[SYNC_DATA_KEY]
        lyra, _ = await self._make_h6072()
        upl, _ = await self._make_h60b0()
        stock, _ = await self._make_h6072(
            device_id=H6072_2_DEVICE_ID, name="Stock Lyra", initial_patched=False
        )
        try:
            e_lyra = lyra.primary_entity_id
            e_upl = upl.primary_entity_id
            e_stock = stock.primary_entity_id
            assert e_lyra and e_upl and e_stock

            spec = {"colors": ["#ff8800", "#4400ff"], "motion": "aurora", "speed": 55}

            # 1. WS sync_status when idle
            st0 = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_stream_sync_status,
                    type="librevee/stream/sync_status",
                )
            )
            self.assertEqual(st0, {"active": False, "groups": []})

            # 2. WS sync rejects unpatched lamp
            err_msg = await call_ws(
                self.hass,
                fx_ws.ws_stream_sync,
                type="librevee/stream/sync",
                entity_ids=[e_lyra, e_stock],
                spec=spec,
                mode="wave",
            )
            self.assertEqual(error_code(err_msg), "unsupported_lamp")

            # 3. WS sync succeeds on 2 patched lamps
            sync_res = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_stream_sync,
                    type="librevee/stream/sync",
                    entity_ids=[e_lyra, e_upl],
                    spec=spec,
                    mode="complement",
                    name="Dual Aurora",
                )
            )
            self.assertTrue(sync_res["synced"])
            self.assertEqual(sync_res["mode"], "complement")
            self.assertEqual(sync_res["entity_ids"], [e_lyra, e_upl])
            self.assertEqual(sync_res["name"], "Dual Aurora")

            # 4. WS sync_status reflects active group for either member
            st1 = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_stream_sync_status,
                    type="librevee/stream/sync_status",
                    entity_id=e_upl,
                )
            )
            self.assertTrue(st1["active"])
            self.assertEqual(len(st1["groups"]), 1)
            self.assertEqual(st1["groups"][0]["group_id"], sync_res["group_id"])

            # 5. WS sync_stop stops the group cleanly
            stop_ws = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_stream_sync_stop,
                    type="librevee/stream/sync_stop",
                    entity_id=e_lyra,
                )
            )
            self.assertTrue(stop_ws["stopped"])
            self.assertFalse(lyra.stream_runner.active)
            self.assertFalse(upl.stream_runner.active)

            # 6. HA services: librevee.sync_stream and librevee.stop_sync_stream
            self.assertTrue(self.hass.services.has_service(DOMAIN, "sync_stream"))
            self.assertTrue(self.hass.services.has_service(DOMAIN, "stop_sync_stream"))

            svc_res = await self.hass.services.async_call(
                DOMAIN,
                "sync_stream",
                {
                    "entity_ids": [e_lyra, e_upl],
                    "spec": spec,
                    "mode": "wave",
                    "name": "Service Wave",
                },
                blocking=True,
                return_response=True,
            )
            self.assertEqual(svc_res["mode"], "wave")
            self.assertTrue(self.sync_mgr.status(e_lyra)["active"])
            self.assertTrue(lyra.stream_runner.active)
            self.assertTrue(upl.stream_runner.active)

            await self.hass.services.async_call(
                DOMAIN,
                "stop_sync_stream",
                {"entity_id": e_upl},
                blocking=True,
            )
            self.assertFalse(self.sync_mgr.status()["active"])
            self.assertFalse(lyra.stream_runner.active)
            self.assertFalse(upl.stream_runner.active)

            # Service rejects < 2 lamps
            with self.assertRaises((ServiceValidationError, HomeAssistantError)):
                await self.hass.services.async_call(
                    DOMAIN,
                    "sync_stream",
                    {"entity_ids": [e_lyra], "spec": spec},
                    blocking=True,
                )

            # 7. HA Target picker (`area_id` / `device_id`) resolves Librevee lamps seamlessly
            from homeassistant.helpers import (
                area_registry as ar,
                device_registry as dr,
                entity_registry as er,
            )

            area_reg = ar.async_get(self.hass)
            dev_reg = dr.async_get(self.hass)
            ent_reg = er.async_get(self.hass)
            area = area_reg.async_create("Living Room")
            dev_ids: list[str] = []
            for eid in (e_lyra, e_upl):
                ent = ent_reg.async_get(eid)
                assert ent is not None and ent.device_id is not None
                dev_ids.append(ent.device_id)
                dev_reg.async_update_device(ent.device_id, area_id=area.id)

            area_res = await self.hass.services.async_call(
                DOMAIN,
                "sync_stream",
                {"area_id": area.id, "spec": spec, "mode": "mirror"},
                blocking=True,
                return_response=True,
            )
            self.assertEqual(set(area_res["entity_ids"]), {e_lyra, e_upl})
            self.assertTrue(self.sync_mgr.status(e_lyra)["active"])
            await self.hass.services.async_call(
                DOMAIN,
                "stop_sync_stream",
                {"device_id": dev_ids[0]},
                blocking=True,
            )
            self.assertFalse(self.sync_mgr.status()["active"])
        finally:
            await self.sync_mgr.async_stop_sync(None)
            await lyra.async_stop()
            await upl.async_stop()
            await stock.async_stop()

    async def test_concurrent_start_sync_serialized_under_lock(self) -> None:
        lyra, cli_lyra = await self._make_h6072(initial_mic_on=False)
        upl, _cli_upl = await self._make_h60b0()
        try:
            e_lyra = lyra.primary_entity_id
            e_upl = upl.primary_entity_id
            assert e_lyra and e_upl

            orig_set_mic = lyra.async_set_microphone
            mic_enable_calls = 0

            async def _slow_set_mic(enabled: bool) -> None:
                nonlocal mic_enable_calls
                if enabled:
                    mic_enable_calls += 1
                await asyncio.sleep(0.03)
                await orig_set_mic(enabled)

            lyra.async_set_microphone = _slow_set_mic  # type: ignore[method-assign]

            sound_spec = {"colors": ["#ff0055", "#00ccff"], "motion": "sound", "speed": 60}
            res1, res2 = await asyncio.gather(
                self.sync_mgr.async_start_sync([e_lyra, e_upl], sound_spec, mode="mirror"),
                self.sync_mgr.async_start_sync([e_lyra, e_upl], sound_spec, mode="wave"),
            )
            st = self.sync_mgr.status()
            self.assertTrue(st["active"])
            self.assertEqual(len(st["groups"]), 1)
            self.assertEqual(res1["group_id"], res2["group_id"])
            self.assertEqual(mic_enable_calls, 1)
            self.assertEqual(cli_lyra.switch_calls, [(7, True)])
        finally:
            await self.sync_mgr.async_stop_sync(None)
            await lyra.async_stop()
            await upl.async_stop()

    async def test_three_lamp_mic_source_disconnect_clears_shared_mic_on_remaining_runners(
        self,
    ) -> None:
        lyra, cli_lyra = await self._make_h6072(initial_mic_on=False)
        upl, _cli_upl = await self._make_h60b0()
        lyra2, _cli_lyra2 = await self._make_h6072(
            device_id=H6072_2_DEVICE_ID, name="Bedroom Lyra"
        )
        try:
            e_lyra = lyra.primary_entity_id
            e_upl = upl.primary_entity_id
            e_lyra2 = lyra2.primary_entity_id
            assert e_lyra and e_upl and e_lyra2

            sound_spec = {"colors": ["#ff4000", "#0080ff"], "motion": "sound", "speed": 55}

            # Case 1: Mic source drops out for good while still a member of the 3-lamp group.
            await self.sync_mgr.async_start_sync(
                [e_lyra, e_upl, e_lyra2],
                sound_spec,
                mode="mirror",
                mic_source_entity_id=e_lyra,
            )
            self.assertIsNot(upl.stream_runner._mic_reader, upl.stream_runner._default_mic_reader)
            self.assertIsNot(
                lyra2.stream_runner._mic_reader, lyra2.stream_runner._default_mic_reader
            )

            with patch.multiple("custom_components.librevee.stream_engine", RESUME_WINDOW_S=0.1, RESUME_POLL_S=0.01):
                cli_lyra.push_state(5, False)
                await self.hass.async_block_till_done()
                self.assertEqual(len(self.sync_mgr.status()["groups"][0]["entity_ids"]), 3)  # it may come back
                await asyncio.sleep(0.6)

            st = self.sync_mgr.status()
            self.assertTrue(st["active"])
            self.assertEqual(st["groups"][0]["entity_ids"], [e_upl, e_lyra2])
            self.assertIsNone(st["groups"][0]["mic_source"])
            self.assertIs(upl.stream_runner._mic_reader, upl.stream_runner._default_mic_reader)
            self.assertIs(lyra2.stream_runner._mic_reader, lyra2.stream_runner._default_mic_reader)

            # Case 2: Mic source left the group (still connected), then drops out and comes back.
            cli_lyra.push_state(5, True)
            await self.hass.async_block_till_done()
            await self.sync_mgr.async_start_sync(
                [e_lyra, e_upl, e_lyra2],
                sound_spec,
                mode="mirror",
                mic_source_entity_id=e_lyra,
            )
            await lyra.async_turn_on(rgb=(0, 255, 0))
            await self.hass.async_block_till_done()
            self.assertEqual(self.sync_mgr.status()["groups"][0]["mic_source"], e_lyra)
            self.assertIsNot(upl.stream_runner._mic_reader, upl.stream_runner._default_mic_reader)
            self.assertIsNot(
                lyra2.stream_runner._mic_reader, lyra2.stream_runner._default_mic_reader
            )

            cli_lyra.push_state(8, 90)
            self.assertEqual(upl.stream_runner._mic_reader()[0], 90)
            cli_lyra.push_state(5, False)
            await self.hass.async_block_till_done()
            self.assertEqual(upl.stream_runner._mic_reader(), (0, 0, False))
            with patch("custom_components.librevee.stream_sync.MIC_RESTORE_RETRY_S", 0.01):
                cli_lyra.switch_calls.clear()
                cli_lyra.push_state(5, True)
                cli_lyra.push_state(7, False)  # it rebooted: the microphone is off at every boot
                for _ in range(100):
                    if cli_lyra.switch_calls:
                        break
                    await asyncio.sleep(0.02)
            self.assertEqual(cli_lyra.switch_calls, [(7, True)])  # the sync still listens to it
        finally:
            await self.sync_mgr.async_stop_sync(None)
            await lyra.async_stop()
            await upl.async_stop()
            await lyra2.async_stop()

    async def test_a_preview_on_a_synced_lamp_ends_back_in_step(self) -> None:
        lyra, _cli_lyra = await self._make_h6072()
        upl, _cli_upl = await self._make_h60b0()
        try:
            eids = [lyra.primary_entity_id, upl.primary_entity_id]
            flow = {"colors": ["#ff0000", "#0000ff"], "motion": "flow", "speed": 50}
            await self.sync_mgr.async_start_sync(eids, flow, mode="wave", name="Together")
            offsets = (lyra.stream_runner.phase_offset, upl.stream_runner.phase_offset)
            clock = upl.stream_runner._clock_fn

            async def other_look() -> None:
                await upl.async_start_stream_effect({"colors": ["#00ff00"], "motion": "still"}, name="Other")

            await upl.preview.async_start("Other", other_look, 20)
            self.assertFalse(self.sync_mgr.status()["active"])
            self.assertTrue(await upl.preview.async_stop())
            (group,) = self.sync_mgr.status()["groups"]
            self.assertEqual((group["entity_ids"], group["mode"], group["name"]), (eids, "wave", "Together"))
            self.assertEqual((lyra.stream_runner.phase_offset, upl.stream_runner.phase_offset), offsets)
            self.assertIs(upl.stream_runner._clock_fn, clock)

            # The other lamp was given something else during the preview: it is left alone.
            await upl.preview.async_start("Other", other_look, 20)
            await lyra.async_set_rgb((1, 2, 3))
            self.assertTrue(await upl.preview.async_stop())
            self.assertFalse(self.sync_mgr.status()["active"])
            self.assertFalse(lyra.stream_runner.active)
            self.assertTrue(upl.stream_runner.active)
        finally:
            await self.sync_mgr.async_stop_sync(None)
            await lyra.async_stop()
            await upl.async_stop()

    async def test_the_last_lamp_of_a_sound_sync_keeps_the_microphone_until_its_look_ends(self) -> None:
        lyra, cli_lyra = await self._make_h6072(initial_mic_on=False)
        upl, _cli_upl = await self._make_h60b0()
        try:
            eids = [lyra.primary_entity_id, upl.primary_entity_id]
            sound = {"colors": ["#ff4000", "#0080ff"], "motion": "sound", "speed": 60}
            await self.sync_mgr.async_start_sync(eids, sound, mode="mirror")
            await lyra.async_turn_on(rgb=(0, 255, 0))  # the lamp with the microphone gets another look
            await self.hass.async_block_till_done()
            self.assertFalse(self.sync_mgr.status()["active"])  # one lamp is no sync
            self.assertIs(lyra.microphone_enabled, True)
            cli_lyra.push_state(8, 120)
            self.assertEqual(upl.stream_runner._mic_reader()[0], 120)

            await upl.async_turn_off()
            for _ in range(50):
                if lyra.microphone_enabled is False:
                    break
                await asyncio.sleep(0.02)
            self.assertIs(lyra.microphone_enabled, False)
            self.assertEqual(self.sync_mgr._groups, {})
        finally:
            await self.sync_mgr.async_stop_sync(None)
            await lyra.async_stop()
            await upl.async_stop()

    async def test_mic_left_on_by_a_sync_is_switched_off_when_its_lamp_comes_back(self) -> None:
        lyra, cli_lyra = await self._make_h6072(initial_mic_on=False)
        upl, _cli_upl = await self._make_h60b0()
        try:
            e_lyra = lyra.primary_entity_id
            e_upl = upl.primary_entity_id
            assert e_lyra and e_upl
            sound_spec = {"colors": ["#ff4000", "#0080ff"], "motion": "sound", "speed": 60}
            await self.sync_mgr.async_start_sync([e_lyra, e_upl], sound_spec, mode="mirror")
            self.assertIs(lyra.microphone_enabled, True)  # the sync switched it on

            cli_lyra.push_state(5, False)  # the mic lamp drops out mid-stream; the stop cannot reach it
            await self.hass.async_block_till_done()
            await self.sync_mgr.async_stop_sync(None)
            self.assertIs(lyra.microphone_enabled, True)

            cli_lyra.switch_calls.clear()
            cli_lyra.push_state(5, True)  # it returns: the mic goes back to how the user had it
            for _ in range(100):
                if cli_lyra.switch_calls:
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(cli_lyra.switch_calls, [(7, False)])
            self.assertIs(lyra.microphone_enabled, False)
        finally:
            await self.sync_mgr.async_stop_sync(None)
            await lyra.async_stop()
            await upl.async_stop()

    async def test_a_mic_the_user_switched_on_is_not_touched_when_the_lamp_returns(self) -> None:
        lyra, cli_lyra = await self._make_h6072(initial_mic_on=True)
        upl, _cli_upl = await self._make_h60b0()
        try:
            e_lyra = lyra.primary_entity_id
            e_upl = upl.primary_entity_id
            assert e_lyra and e_upl
            sound_spec = {"colors": ["#ff4000", "#0080ff"], "motion": "sound", "speed": 60}
            await self.sync_mgr.async_start_sync([e_lyra, e_upl], sound_spec, mode="mirror")
            cli_lyra.push_state(5, False)
            await self.hass.async_block_till_done()
            await self.sync_mgr.async_stop_sync(None)
            cli_lyra.push_state(5, True)
            await asyncio.sleep(0.3)
            self.assertEqual(cli_lyra.switch_calls, [])
            self.assertIs(lyra.microphone_enabled, True)
        finally:
            await self.sync_mgr.async_stop_sync(None)
            await lyra.async_stop()
            await upl.async_stop()

    async def test_unloading_the_synced_mic_lamp_leaves_the_group_and_gives_the_mic_back(self) -> None:
        lyra, cli_lyra = await self._make_h6072(initial_mic_on=False)
        upl, _cli_upl = await self._make_h60b0()
        try:
            e_lyra = lyra.primary_entity_id
            e_upl = upl.primary_entity_id
            assert e_lyra and e_upl
            sound_spec = {"colors": ["#ff4000", "#0080ff"], "motion": "sound", "speed": 60}
            await self.sync_mgr.async_start_sync([e_lyra, e_upl], sound_spec, mode="mirror")
            cli_lyra.switch_calls.clear()

            await lyra.async_stop()  # what unloading (reloading) the lamp's config entry does
            await self.hass.async_block_till_done()

            self.assertEqual(self.sync_mgr.status()["groups"], [])
            self.assertEqual(cli_lyra.switch_calls, [(7, False)])
            self.assertIs(upl.stream_runner._mic_reader, upl.stream_runner._default_mic_reader)
        finally:
            await self.sync_mgr.async_stop_sync(None)
            await upl.async_stop()

    async def test_a_lamp_reloaded_before_its_mic_could_be_switched_off_gets_it_switched_off(self) -> None:
        lyra, cli_lyra = await self._make_h6072(initial_mic_on=False)
        upl, _cli_upl = await self._make_h60b0()
        lyra2 = None
        try:
            e_lyra = lyra.primary_entity_id
            e_upl = upl.primary_entity_id
            assert e_lyra and e_upl
            sound_spec = {"colors": ["#ff4000", "#0080ff"], "motion": "sound", "speed": 60}
            await self.sync_mgr.async_start_sync([e_lyra, e_upl], sound_spec, mode="mirror")
            cli_lyra.push_state(5, False)  # the mic lamp is offline when its entry is reloaded
            await self.hass.async_block_till_done()
            await lyra.async_stop()

            lyra2, cli_lyra2 = await self._make_h6072(initial_mic_on=True)  # the sync left it on
            for _ in range(100):
                if cli_lyra2.switch_calls:
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(cli_lyra2.switch_calls, [(7, False)])
        finally:
            await self.sync_mgr.async_stop_sync(None)
            if lyra2 is not None:
                await lyra2.async_stop()
            await upl.async_stop()

    async def test_non_sound_motion_with_mic_source_does_not_enable_mic(self) -> None:
        lyra, cli_lyra = await self._make_h6072(initial_mic_on=False)
        upl, cli_upl = await self._make_h60b0()
        try:
            e_lyra = lyra.primary_entity_id
            e_upl = upl.primary_entity_id
            assert e_lyra and e_upl

            flow_spec = {"colors": ["#ff0000", "#0000ff"], "motion": "flow", "speed": 50}
            res = await self.sync_mgr.async_start_sync(
                [e_lyra, e_upl],
                flow_spec,
                mode="wave",
                mic_source_entity_id=e_lyra,
            )
            self.assertIsNone(res["mic_source"])
            self.assertIs(lyra.microphone_enabled, False)
            self.assertEqual(cli_lyra.switch_calls, [])
            self.assertEqual(cli_upl.switch_calls, [])
            self.assertIs(lyra.stream_runner._mic_reader, lyra.stream_runner._default_mic_reader)
            self.assertIs(upl.stream_runner._mic_reader, upl.stream_runner._default_mic_reader)
        finally:
            await self.sync_mgr.async_stop_sync(None)
            await lyra.async_stop()
            await upl.async_stop()

    async def test_a_refused_mic_leaves_the_running_sync_as_it_was(self) -> None:
        lyra, _cli_lyra = await self._make_h6072(initial_mic_on=False)
        upl, _cli_upl = await self._make_h60b0()
        try:
            eids = [lyra.primary_entity_id, upl.primary_entity_id]
            flow = {"colors": ["#ff0000", "#0000ff"], "motion": "flow", "speed": 50}
            started = await self.sync_mgr.async_start_sync(eids, flow, mode="wave")
            with (
                patch.object(lyra, "async_set_microphone", side_effect=HomeAssistantError("busy")),
                self.assertRaises(HomeAssistantError),
            ):
                await self.sync_mgr.async_start_sync(eids, {**flow, "motion": "sound"}, mode="wave")

            (group,) = self.sync_mgr._groups.values()
            self.assertEqual(group.group_id, started["group_id"])
            self.assertEqual(group.entity_ids, eids)
            self.assertEqual(group.spec.motion, "flow")
            self.assertTrue(lyra.stream_runner.active and upl.stream_runner.active)
        finally:
            await self.sync_mgr.async_stop_sync(None)
            await lyra.async_stop()
            await upl.async_stop()

    async def test_h60b0_set_motor_during_sync_does_not_detach(self) -> None:
        lyra, _cli_lyra = await self._make_h6072()
        upl, cli_upl = await self._make_h60b0()
        try:
            e_lyra = lyra.primary_entity_id
            e_upl = upl.primary_entity_id
            assert e_lyra and e_upl

            flow_spec = {"colors": ["#ff8800", "#4400ff"], "motion": "aurora", "speed": 55}
            res = await self.sync_mgr.async_start_sync([e_lyra, e_upl], flow_spec, mode="wave")
            group_id = res["group_id"]

            await upl.async_set_motor("pendulum", speed_hz=45, osc_period_s=20)
            await self.hass.async_block_till_done()

            st = self.sync_mgr.status(e_upl)
            self.assertTrue(st["active"])
            self.assertEqual(st["groups"][0]["group_id"], group_id)
            self.assertEqual(st["groups"][0]["entity_ids"], [e_lyra, e_upl])
            self.assertTrue(lyra.stream_runner.active)
            self.assertTrue(upl.stream_runner.active)
            self.assertEqual(upl.motor_mode, "pendulum")
            self.assertEqual(upl.motor_freq_hz, 45)
            self.assertEqual(upl.motor_osc_period_s, 20)
            self.assertTrue(any(c[0] == "lamp_motor" for c in cli_upl.calls))
        finally:
            await self.sync_mgr.async_stop_sync(None)
            await lyra.async_stop()
            await upl.async_stop()
