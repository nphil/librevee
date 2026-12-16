"""Tests for H60B0 Patch 2 HA integration: live AA 42 zone read-back, 3-zone 50 fps E0 streaming
(8-LED ring + 5-ch RGB+White ceiling ripple + bottom warm/cool white), E6 ripple motor control,
E7 opt-in combined power budget (100..150%), E5 2-byte physical button events (librevee_button),
opt-in E1/E2 mic, and H60B0-aware AI Look Builder + Palettes + Saved Looks + Preview."""

from __future__ import annotations

import base64
from datetime import date
import json
from typing import Any
import unittest

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.librevee.ai import DATA_KEY as AI_KEY, AiManager, engine, prompts
from custom_components.librevee.ai.engine import Context
from custom_components.librevee.ai.providers import AiSettings
from custom_components.librevee.ai.providers.ha_ai_task import _structure
from custom_components.librevee.ai.render import render
from custom_components.librevee.ai.spec import (
    H60B0_HD_MIN_BRIGHTNESS,
    MIN_BRIGHTNESS,
    llm_schema,
    spec_from_model,
    validate_spec,
)
from custom_components.librevee.const import (
    CONF_ESPHOME_NOISE_PSK,
    CONF_ESPHOME_PORT,
    CONF_TRANSPORT,
    CONF_UDP_STREAM,
    TRANSPORT_ESPHOME,
)
from custom_components.librevee.effects import ws_api as fx_ws
from custom_components.librevee.lamp import (
    EVENT_BUTTON,
    H60B0_NUM_PIXELS,
    PATCH_CAP_BAUD_SWITCH,
    PATCH_CAP_EFFECT_GATE,
    PATCH_CAP_MIC,
    PATCH_CAP_MOTOR_CTRL,
    PATCH_CAP_POWER_BUDGET,
    PATCH_CAP_RF_PUSH,
    PATCH_CAP_STREAM,
    LibreveeLamp,
)
from custom_components.librevee.looks import KIND_DIY, LooksStore
from custom_components.librevee.palettes import DATA_KEY as PAL_KEY, PaletteManager
from custom_components.librevee.palettes import ws_api as pal_ws
from custom_components.librevee.palettes.layout import parse_stops, render_palette
from custom_components.librevee.stream_engine import (
    HD_MOTIONS,
    normalize_stream_spec,
    render_h60b0_stream_frame,
    render_stream_preview_frames,
)

from .test_ai_api import FakeOpenAI, chat
from .test_esphome_lamp_transport import (
    VALID_PSK,
    _FakeApiClient,
    _FakeEntity,
    _FakeReconnect,
    _FakeService,
    _FakeState,
)
from .test_lamp_platform import PlatformTestCase
from .ws_call import call_ws, error_code, result

H60B0_DEVICE_ID = "AA:BB:CC:DD:EE:FF:00:B0"
ENTITY = "light.uplighter"
CTX = Context(daypart="evening", night=False, season="autumn", today=date(2026, 10, 20))
NIGHT = Context(daypart="night", night=True, season="winter", today=date(2026, 1, 5))

H60B0_ALL_CAPS = (
    PATCH_CAP_STREAM
    | PATCH_CAP_MIC
    | PATCH_CAP_EFFECT_GATE
    | PATCH_CAP_BAUD_SWITCH
    | PATCH_CAP_RF_PUSH
    | PATCH_CAP_MOTOR_CTRL
    | PATCH_CAP_POWER_BUDGET
)  # 0x7F = 127


class _H60B0ApiClient(_FakeApiClient):
    """Fake ESPHome client exposing H60B0 Patch 2 entities & actions."""

    def __init__(
        self,
        *args: Any,
        include_patch2_entities: bool = True,
        button_object_id: str = "button_rf_event",
        **kwargs: Any,
    ) -> None:
        if include_patch2_entities and kwargs.get("services") is None:
            kwargs["services"] = [
                "lamp_turn",
                "lamp_brightness",
                "lamp_colorwc",
                "lamp_pt_real",
                "lamp_razer",
                "lamp_request_state",
                "lamp_stream_h60b0",
                "lamp_stream_stop",
                "lamp_motor",
                "lamp_power_budget",
            ]
        super().__init__(*args, **kwargs)
        self._include_patch2 = include_patch2_entities
        self._button_object_id = button_object_id
        self.switch_calls: list[tuple[int, bool]] = []

    async def list_entities_services(self) -> tuple[list[_FakeEntity], list[_FakeService]]:
        entities, services = await super().list_entities_services()
        if self._include_patch2:
            entities.extend(
                [
                    _FakeEntity(6, self._button_object_id),
                    _FakeEntity(7, "microphone"),
                    _FakeEntity(8, "microphone_level"),
                    _FakeEntity(9, "microphone_peak"),
                    _FakeEntity(10, "microphone_beat"),
                ]
            )
        return entities, services

    def switch_command(self, key: int, state: bool) -> None:
        self.switch_calls.append((key, bool(state)))

    def push_missing(self, key: int) -> None:
        assert self.on_state is not None
        self.on_state(_FakeState(key, "", missing_state=True))


class _H60B0Reconnect(_FakeReconnect):
    def __init__(
        self,
        *,
        initial_patched: bool = True,
        initial_caps: int = H60B0_ALL_CAPS,
        initial_zones: dict[str, Any] | None = None,
        initial_motor: dict[str, Any] | None = None,
        initial_power_budget: int | None = None,
        initial_button_json: str | None = None,
        initial_button_missing: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._initial_patched = initial_patched
        self._initial_caps = initial_caps
        self._initial_zones = initial_zones
        self._initial_motor = initial_motor
        self._initial_power_budget = initial_power_budget
        self._initial_button_json = initial_button_json
        self._initial_button_missing = initial_button_missing

    async def start(self) -> None:
        await self.client.connect(login=True)
        await self.on_connect()
        self.client.push_state(5, True)
        self.client.push_state(4, H60B0_DEVICE_ID)
        self.client.push_state(3, "H60B0 BLE hw 3.04.01 sw 1.00.16")
        zones = (
            self._initial_zones
            if self._initial_zones is not None
            else {
                "ripple": True,
                "side": True,
                "bottom": False,
                "ripple_kelvin": 0,
                "ripple_speed": 42,
                "bottom_kelvin": 3000,
                "bottom_brightness": 65,
            }
        )
        state_payload: dict[str, Any] = {
            "onOff": 1,
            "brightness": 75,
            "r": 120,
            "g": 180,
            "b": 255,
            "kelvin": 0,
            "mode": 15,
            "pt": "uwEAsgAI",
            "zones": zones,
        }
        if self._initial_patched:
            state_payload.update(
                {
                    "patched": True,
                    "patch_caps": self._initial_caps,
                    "num_pixels": H60B0_NUM_PIXELS,
                }
            )
            if self._initial_motor is not None:
                state_payload["motor"] = self._initial_motor
            if self._initial_power_budget is not None:
                state_payload["power_budget"] = self._initial_power_budget
        self.client.push_state(1, json.dumps(state_payload))
        if isinstance(self.client, _H60B0ApiClient) and self.client._include_patch2:
            self.client.push_state(7, False)
            if self._initial_button_missing:
                self.client.push_missing(6)
            elif self._initial_button_json is not None:
                self.client.push_state(6, self._initial_button_json)


class PureH60B0StreamTest(unittest.TestCase):
    def test_stream_spec_h60b0_extensions_and_h6072_backward_compat(self) -> None:
        # Plain H6072 spec serializes WITHOUT any H60B0 keys
        h6072 = normalize_stream_spec({"colors": ["#ff0000", "#0000ff"], "motion": "aurora"})
        self.assertEqual(
            set(h6072.as_dict()),
            {"stops", "smooth", "motion", "speed", "warm_white", "cold_white", "brightness"},
        )

        # H60B0 3-zone spec accepts both flat and nested ripple_white_blend / motor forms
        h60b0 = normalize_stream_spec(
            {
                "colors": ["#ff6600", "#0099ff"],
                "motion": "comet",
                "speed": 55,
                "warm_white": 30,
                "cold_white": 10,
                "ripple_color": "#22dd88",
                "ripple_white_blend": {"warm_white": 25, "cold_white": 5},
                "motor": {"mode": "oscillate", "freq_hz": 20, "osc_period_s": 10},
                "brightness": 80,
            }
        )
        self.assertEqual(h60b0.ripple_color, (0x22, 0xDD, 0x88))
        self.assertEqual(h60b0.ripple_warm_white, 25)
        self.assertEqual(h60b0.ripple_cold_white, 5)
        self.assertEqual(h60b0.motor_mode, "pendulum")
        self.assertEqual(h60b0.motor_freq, 20)
        self.assertEqual(h60b0.motor_osc_s, 10)
        self.assertEqual(normalize_stream_spec(h60b0.as_dict()), h60b0)

        # Invalid motor mode or ripple color rejected
        with self.assertRaises(ValueError):
            normalize_stream_spec({"colors": ["#ff0000"], "motor_mode": "turbo"})
        with self.assertRaises(ValueError):
            normalize_stream_spec({"colors": ["#ff0000"], "ripple_color": "nope"})

    def test_all_12_motions_render_valid_h60b0_3zone_frames(self) -> None:
        self.assertEqual(len(HD_MOTIONS), 12)
        for motion in HD_MOTIONS:
            spec = normalize_stream_spec(
                {
                    "stops": [
                        {"pos": 0.0, "color": [255, 50, 20]},
                        {"pos": 0.5, "color": [20, 230, 140]},
                        {"pos": 1.0, "color": [40, 90, 255]},
                    ],
                    "motion": motion,
                    "speed": 65,
                    "warm_white": 40,
                    "cold_white": 20,
                    "ripple_warm_white": 30,
                    "ripple_cold_white": 10,
                    "brightness": 80,
                }
            )
            for t_s in (0.0, 0.5, 2.35):
                ring, rip, rww, rcw, bww, bcw = render_h60b0_stream_frame(
                    spec, t_s, mic_level=170, mic_peak=220, mic_beat=(t_s > 1.0)
                )
                self.assertEqual(len(ring), 24, motion)
                self.assertEqual(len(rip), 3, motion)
                self.assertTrue(all(0 <= v <= 255 for v in (*rip, rww, rcw, bww, bcw)), motion)
                self.assertTrue(any(b > 0 for b in ring), (motion, t_s))
                self.assertTrue(any(c > 0 for c in rip), (motion, t_s))

            if motion != "still":
                f0 = render_h60b0_stream_frame(spec, 0.0, mic_level=40, mic_peak=60, mic_beat=False)
                f1 = render_h60b0_stream_frame(spec, 0.9, mic_level=210, mic_peak=240, mic_beat=True)
                self.assertNotEqual(f0[0], f1[0], motion)

    def test_brightness_scaling_and_h60b0_preview_shape(self) -> None:
        full = normalize_stream_spec(
            {
                "colors": [[200, 100, 40]],
                "ripple_color": [100, 200, 50],
                "motion": "still",
                "warm_white": 100,
                "cold_white": 50,
                "ripple_warm_white": 80,
                "ripple_cold_white": 20,
                "brightness": 100,
            }
        )
        half = full.with_brightness(50)
        ring_f, rip_f, rww_f, rcw_f, bww_f, bcw_f = render_h60b0_stream_frame(full, 0.0)
        ring_h, rip_h, rww_h, rcw_h, bww_h, bcw_h = render_h60b0_stream_frame(half, 0.0)
        # Controller caps by hand: ring (200,100,40) -> (88,44,17) per pixel; ripple (100,200,50) -> (58,116,29);
        # bottom pair 255+128 -> 169+85; ripple zone 1021 > 512 scales it; PSU total 1524 > 1024 scales all
        # by 1024/1524: ring (59,29,11), ripple (19,38,9), bottom 113/57. Brightness then scales linearly.
        self.assertEqual(tuple(ring_f[:3]), (59, 29, 11))
        self.assertEqual(tuple(ring_h[:3]), (30, 15, 6))
        self.assertEqual(rip_f, (19, 38, 9))
        self.assertEqual(rip_h, (10, 19, 5))
        self.assertEqual((bww_f, bcw_f), (113, 57))
        self.assertEqual((bww_h, bcw_h), (57, 29))
        self.assertEqual((rww_f, rcw_f), (68, 16))
        self.assertEqual((rww_h, rcw_h), (34, 8))

        # Preview for H60B0 (num_pixels=8) includes 8 ring colors, ripple hex list, and 4 white blend keys
        prev_still = render_stream_preview_frames(full, num_pixels=8)
        self.assertEqual(prev_still["loop_ms"], 0)
        self.assertEqual(len(prev_still["frames"]), 1)
        self.assertEqual(len(prev_still["frames"][0]), 8)
        self.assertEqual(prev_still["ripple"], ["#64c832"])
        self.assertEqual(
            prev_still["white_blend"],
            {"warm": 100, "cold": 50, "ripple_warm": 80, "ripple_cold": 20},
        )

        anim = normalize_stream_spec({"colors": ["#ff0044", "#00ccff"], "motion": "aurora"})
        prev_anim = render_stream_preview_frames(anim, num_pixels=8)
        self.assertGreater(len(prev_anim["frames"]), 10)
        self.assertEqual(len(prev_anim["ripple"]), len(prev_anim["frames"]))
        self.assertTrue(all(len(f) == 8 for f in prev_anim["frames"]))
        self.assertTrue(all(r.startswith("#") and len(r) == 7 for r in prev_anim["ripple"]))

    def test_ai_prompt_schema_and_spec_validation_for_patched_vs_stock_h60b0(self) -> None:
        # Patched H60B0 prompt mentions all H60B0 Patch 2 capabilities
        sys_p = prompts.system_prompt("H60B0", hd=True)
        for needle in ("8-LED", "5-channel", "pendulum", "15-180", "2%", "sound", "ripple_white_blend"):
            self.assertIn(needle, sys_p)
        # Stock H60B0 prompt stays untouched
        stock_p = prompts.system_prompt("H60B0", hd=False)
        self.assertNotIn("ripple_white_blend", stock_p)
        self.assertNotIn("pendulum", stock_p)

        # Schema & HA AI Task structure include motor + ripple_white_blend + 2% floor for H60B0 HD only
        sc_h60b0 = llm_schema(hd=True, sku="H60B0")
        self.assertIn("motor", sc_h60b0["properties"])
        self.assertIn("ripple_white_blend", sc_h60b0["properties"])
        self.assertEqual(sc_h60b0["properties"]["brightness_pct"]["minimum"], H60B0_HD_MIN_BRIGHTNESS)
        sc_h6072 = llm_schema(hd=True, sku="H6072")
        self.assertNotIn("motor", sc_h6072["properties"])
        self.assertEqual(sc_h6072["properties"]["brightness_pct"]["minimum"], MIN_BRIGHTNESS)
        # HA AI Task structure builds cleanly for H60B0 HD
        struct = _structure(hd=True, h60b0=True)
        self.assertIsNotNone(struct)

        # Patched H60B0 allows 2% night-light floor AND all 3 zones simultaneously + motor + ripple white
        raw_model = {
            "name": "Midnight Tide",
            "reason": "Ultra-dim 2% night light across all three zones.",
            "palette": ["#1a3a8a", "#149c98", "#ffd2a0"],
            "layout": "gradient",
            "energy": "calm",
            "motion": "aurora",
            "brightness_pct": 2,
            "white_blend": {"warm_white": 18, "cold_white": 0},
            "ripple_white_blend": {"warm_white": 12, "cold_white": 0},
            "motor": {"mode": "pendulum", "freq_hz": 20, "osc_period_s": 12},
            "stops": [],
            "smooth": True,
        }
        spec_hd, rep_hd = spec_from_model(raw_model, "H60B0", night=True, hd=True)
        self.assertEqual(spec_hd["brightness_pct"], 2)
        self.assertEqual(spec_hd["motor"], {"mode": "pendulum", "freq_hz": 20, "osc_period_s": 12})
        self.assertEqual(spec_hd["ripple_white_blend"], {"warm_white": 12, "cold_white": 0})
        self.assertTrue(all(spec_hd["parts"][p]["on"] for p in ("body", "projector", "base")))
        self.assertEqual(rep_hd["dropped"], [])

        # Stock H60B0 still clamps to 5% floor, enforces 2-of-3 zones, and drops motor/ripple_white_blend
        spec_stock, rep_stock = validate_spec(spec_hd, "H60B0", night=False, hd=False)
        self.assertEqual(spec_stock["brightness_pct"], MIN_BRIGHTNESS)
        self.assertEqual(sum(1 for p in spec_stock["parts"].values() if p["on"]), 2)
        self.assertNotIn("motor", spec_stock)
        self.assertNotIn("ripple_white_blend", spec_stock)
        self.assertTrue(any("motor" in d for d in rep_stock["dropped"]))
        self.assertTrue(any("ripple_white_blend" in d for d in rep_stock["dropped"]))

        # Rules engine for patched H60B0 generates motor + ripple_white_blend + HD motion
        gen_hd = engine.generate(sku="H60B0", ctx=CTX, seed=11, mode="prompt", prompt="cosy fireplace", hd=True)
        val_hd, rep = validate_spec(gen_hd, "H60B0", hd=True)
        self.assertEqual(rep, {"clamped": [], "dropped": [], "approximated": []})
        self.assertEqual(val_hd["parts"]["body"]["motion"]["type"], "embers")
        self.assertIn("motor", val_hd)
        self.assertIn("ripple_white_blend", val_hd)
        self.assertGreater(val_hd["ripple_white_blend"]["warm_white"], 0)


class H60B0Patch2IntegrationTest(PlatformTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.clients: list[_H60B0ApiClient] = []
        self.reconnects: list[_H60B0Reconnect] = []
        self.ai = AiManager(self.hass)
        self.hass.data[AI_KEY] = self.ai
        self.palettes = PaletteManager(self.hass)
        self.hass.data[PAL_KEY] = self.palettes

    async def _make_esphome_h60b0(
        self,
        *,
        include_patch2_entities: bool = True,
        initial_patched: bool = True,
        initial_caps: int = H60B0_ALL_CAPS,
        initial_zones: dict[str, Any] | None = None,
        initial_motor: dict[str, Any] | None = None,
        initial_power_budget: int | None = None,
        initial_button_json: str | None = None,
        initial_button_missing: bool = False,
        button_object_id: str = "button_rf_event",
        load_ha_platforms: bool = True,
    ) -> tuple[LibreveeLamp, _H60B0ApiClient, _H60B0Reconnect]:
        looks = LooksStore(self.hass)
        await looks.async_load()

        def client_factory(*args: Any, **kwargs: Any) -> _H60B0ApiClient:
            cli = _H60B0ApiClient(
                *args,
                include_patch2_entities=include_patch2_entities,
                button_object_id=button_object_id,
                **kwargs,
            )
            self.clients.append(cli)
            return cli

        def reconnect_factory(**kwargs: Any) -> _H60B0Reconnect:
            rec = _H60B0Reconnect(
                initial_patched=initial_patched,
                initial_caps=initial_caps,
                initial_zones=initial_zones,
                initial_motor=initial_motor,
                initial_power_budget=initial_power_budget,
                initial_button_json=initial_button_json,
                initial_button_missing=initial_button_missing,
                **kwargs,
            )
            self.reconnects.append(rec)
            return rec

        lamp = LibreveeLamp(
            self.hass,
            device_id=H60B0_DEVICE_ID,
            sku="H60B0",
            name="Uplighter",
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
        if load_ha_platforms:
            entry = self.add_entry("librevee", unique_id=H60B0_DEVICE_ID)
            await self.load_platforms(lamp, entry)
        return lamp, self.clients[-1], self.reconnects[-1]

    async def test_live_aa42_zones_on_stock_and_patched_esphome_vs_lan(self) -> None:
        # Stock H60B0 controller on ESPHome STILL gets real live AA 42 zone read-back!
        lamp, client, _ = await self._make_esphome_h60b0(
            include_patch2_entities=False,
            initial_patched=False,
        )
        try:
            self.assertFalse(lamp.controller_patched)
            self.assertFalse(lamp.supports_hd_stream)
            self.assertTrue(lamp.has_live_zones)
            self.assertIs(lamp.zone_is_on("ripple"), True)
            self.assertIs(lamp.zone_is_on("side"), True)
            self.assertIs(lamp.zone_is_on("bottom"), False)
            self.assertEqual(lamp.state.ripple_speed, 42)
            self.assertEqual(lamp.state.zones["bottom"].kelvin, 3000)
            self.assertEqual(lamp.state.zones["bottom"].brightness, 65)

            main_st = self.hass.states.get(ENTITY)
            self.assertEqual(main_st.attributes["state_source"], "esphome_push")
            self.assertFalse(main_st.attributes.get("assumed_state", False))
            self.assertNotIn("supports_motor_control", main_st.attributes)
            self.assertNotIn("power_budget_pct", main_st.attributes)

            rip_st = self.hass.states.get("light.uplighter_ripple")
            self.assertEqual(rip_st.state, "on")
            self.assertEqual(rip_st.attributes["state_source"], "esphome_push")
            self.assertFalse(rip_st.attributes.get("assumed_state", False))
            bot_sw = self.hass.states.get("switch.uplighter_bottom_light")
            self.assertEqual(bot_sw.state, "off")
            self.assertFalse(bot_sw.attributes.get("assumed_state", False))

            # Live controller push flips bottom ON, ripple OFF, changes kelvin & speed
            client.push_state(
                1,
                json.dumps(
                    {
                        "onOff": 1,
                        "brightness": 55,
                        "r": 0,
                        "g": 0,
                        "b": 0,
                        "kelvin": 4000,
                        "mode": 2,
                        "pt": "",
                        "zones": {
                            "ripple": False,
                            "side": True,
                            "bottom": True,
                            "ripple_kelvin": 3500,
                            "ripple_speed": 18,
                            "bottom_kelvin": 4200,
                            "bottom_brightness": 88,
                        },
                    }
                ),
            )
            await self.hass.async_block_till_done()
            self.assertIs(lamp.zone_is_on("ripple"), False)
            self.assertIs(lamp.zone_is_on("bottom"), True)
            self.assertEqual(lamp.state.brightness, 55)
            self.assertEqual(lamp.state.ripple_speed, 18)
            self.assertEqual(lamp.state.zones["ripple"].kelvin, 3500)
            self.assertEqual(lamp.state.zones["bottom"].kelvin, 4200)
            self.assertEqual(lamp.state.zones["bottom"].brightness, 88)
            self.assertEqual(self.hass.states.get("light.uplighter_bottom").state, "on")
            self.assertEqual(self.hass.states.get("switch.uplighter_ripple_light").state, "off")
        finally:
            await lamp.async_stop()

        # Stock Govee LAN H60B0 stays assumed_state=True and state_source="last_set"
        lan_lamp, _fake = await self.make("H60B0", device_id="AA:BB:CC:DD:EE:FF:00:B9")
        await self.load_platforms(
            lan_lamp, self.add_entry("librevee", unique_id="AA:BB:CC:DD:EE:FF:00:B9")
        )
        lan_st = self.hass.states.get(lan_lamp.primary_entity_id)
        self.assertEqual(lan_st.attributes["state_source"], "last_set")
        self.assertTrue(lan_st.attributes.get("assumed_state"))
        self.assertFalse(lan_lamp.has_live_zones)

    async def test_e6_motor_and_e7_power_budget_services_state_push_and_validation(self) -> None:
        lamp, client, _ = await self._make_esphome_h60b0(
            initial_motor={"mode": 3, "freq_hz": 24, "osc_period_s": 10, "dir": 1},
            initial_power_budget=115,
        )
        try:
            self.assertTrue(lamp.supports_hd_stream)
            self.assertTrue(lamp.supports_motor_control)
            self.assertTrue(lamp.supports_power_budget)

            attrs = self.hass.states.get(ENTITY).attributes
            self.assertIs(attrs["controller_patched"], True)
            self.assertEqual(attrs["controller_num_pixels"], 8)
            self.assertEqual(attrs["controller_patch_caps"], 127)
            self.assertIs(attrs["supports_motor_control"], True)
            self.assertIs(attrs["supports_power_budget"], True)
            self.assertEqual(attrs["motor_mode"], "pendulum")
            self.assertEqual(attrs["motor_freq_hz"], 24)
            self.assertEqual(attrs["motor_osc_period_s"], 10)
            self.assertEqual(attrs["motor_dir"], 1)
            self.assertEqual(attrs["power_budget_pct"], 115)
            self.assertIsNone(attrs["last_button_event"])

            # Call librevee.set_motor across modes including ultra-slow 20 Hz
            for mode, mode_id, speed, osc in (
                ("forward", 1, 20, 6),
                ("reverse", 2, 95, 6),
                ("pendulum", 3, 35, 14),
                ("stock", 0, 0, 6),
            ):
                await self.hass.services.async_call(
                    "librevee",
                    "set_motor",
                    {"entity_id": ENTITY, "mode": mode, "speed_hz": speed, "osc_period_s": osc},
                    blocking=True,
                )
                self.assertEqual(
                    client.calls[-1],
                    ("lamp_motor", {"mode": mode_id, "freq_hz": speed, "osc_period_s": osc}),
                )
                st = self.hass.states.get(ENTITY).attributes
                self.assertEqual(st["motor_mode"], mode)
                self.assertEqual(st["motor_freq_hz"], speed)

            # Invalid motor speed (1..14 Hz) rejected
            with self.assertRaises(ServiceValidationError):
                await lamp.async_set_motor("forward", speed_hz=8)
            with self.assertRaises(ServiceValidationError):
                await lamp.async_set_motor("pendulum", speed_hz=40, osc_period_s=2)

            # Call librevee.set_power_budget (100..150)
            await self.hass.services.async_call(
                "librevee",
                "set_power_budget",
                {"entity_id": ENTITY, "percent": 135},
                blocking=True,
            )
            self.assertEqual(client.calls[-1], ("lamp_power_budget", {"percent": 135}))
            self.assertEqual(self.hass.states.get(ENTITY).attributes["power_budget_pct"], 135)

            # Controller E7 reply pushes updated power_budget immediately even within grace period
            client.push_state(
                1,
                json.dumps(
                    {
                        "onOff": 1,
                        "brightness": 75,
                        "r": 0,
                        "g": 0,
                        "b": 0,
                        "kelvin": 0,
                        "mode": 15,
                        "patched": True,
                        "patch_caps": H60B0_ALL_CAPS,
                        "num_pixels": 8,
                        "motor": {"mode": 2, "freq_hz": 48, "osc_period_s": 6, "dir": 2},
                        "power_budget": 140,
                    }
                ),
            )
            await self.hass.async_block_till_done()
            attrs = self.hass.states.get(ENTITY).attributes
            self.assertEqual(attrs["motor_mode"], "reverse")
            self.assertEqual(attrs["motor_freq_hz"], 48)
            self.assertEqual(attrs["motor_dir"], 2)
            self.assertEqual(attrs["power_budget_pct"], 140)

            # Out-of-range power budget raises ServiceValidationError
            with self.assertRaises(ServiceValidationError):
                await lamp.async_set_power_budget(99)
            with self.assertRaises(ServiceValidationError):
                await lamp.async_set_power_budget(155)
        finally:
            await lamp.async_stop()

        # Unpatched LAN lamp raises HomeAssistantError for both motor & power budget
        lan_lamp, _ = await self.make("H60B0", device_id="AA:BB:CC:DD:EE:FF:00:B8")
        with self.assertRaises(HomeAssistantError):
            await lan_lamp.async_set_motor("forward", speed_hz=40)
        with self.assertRaises(HomeAssistantError):
            await lan_lamp.async_set_power_budget(120)

    async def test_e5_button_events_and_immediate_stream_handback(self) -> None:
        events: list[dict[str, Any]] = []
        self.hass.bus.async_listen(EVENT_BUTTON, lambda ev: events.append(dict(ev.data)))

        # Cached replay on connect (seq=3) must NOT fire a stale press
        lamp, client, reconnect = await self._make_esphome_h60b0(
            initial_button_json=json.dumps(
                {"button": "power", "event": "short", "btn_id": 1, "event_id": 1, "seq": 3}
            ),
            button_object_id="button_rf_event",
        )
        try:
            await self.hass.async_block_till_done()
            self.assertEqual(events, [])
            self.assertIsNone(lamp.last_button_event)

            # Start an active 3-zone stream
            await lamp.async_start_stream_effect(
                {"colors": ["#ff2200", "#0088ff"], "motion": "aurora", "speed": 50},
                name="Aurora Ring",
            )
            self.assertTrue(lamp.stream_runner.active)

            # Duplicate seq=3 ignored
            client.push_state(
                6,
                json.dumps({"button": "power", "event": "short", "btn_id": 1, "event_id": 1, "seq": 3}),
            )
            await self.hass.async_block_till_done()
            self.assertEqual(events, [])
            self.assertTrue(lamp.stream_runner.active)

            # Real gesture (seq=4): fires librevee_button AND stops active stream immediately!
            client.push_state(
                6,
                json.dumps({"button": "mode", "event": "double", "btn_id": 2, "event_id": 2, "seq": 4}),
            )
            await self.hass.async_block_till_done()
            self.assertFalse(lamp.stream_runner.active)
            self.assertIsNone(lamp.state.active_stream)
            self.assertEqual(len(events), 1)
            self.assertEqual(
                events[0],
                {
                    "entity_id": ENTITY,
                    "device_id": H60B0_DEVICE_ID,
                    "name": "Uplighter",
                    "button": "mode",
                    "event": "double",
                    "btn_id": 2,
                    "event_id": 2,
                    "seq": 4,
                },
            )
            self.assertEqual(
                self.hass.states.get(ENTITY).attributes["last_button_event"],
                {"button": "mode", "event": "double"},
            )

            # Follow-up C1 + AA 42 state push right after button press is accepted immediately (grace cleared!)
            client.push_state(
                1,
                json.dumps(
                    {
                        "onOff": 0,
                        "brightness": 75,
                        "r": 0,
                        "g": 0,
                        "b": 0,
                        "kelvin": 0,
                        "mode": 15,
                        "patched": True,
                        "patch_caps": H60B0_ALL_CAPS,
                        "num_pixels": 8,
                        "zones": {
                            "ripple": False,
                            "side": False,
                            "bottom": False,
                            "ripple_kelvin": 0,
                            "ripple_speed": 42,
                            "bottom_kelvin": 3000,
                            "bottom_brightness": 65,
                        },
                    }
                ),
            )
            await self.hass.async_block_till_done()
            self.assertIs(lamp.state.power, False)

            # Reconnect replays seq=4 (skipped), then seq=5 fires
            await reconnect.on_disconnect(False)
            await reconnect.on_connect()
            client.push_state(
                6,
                json.dumps({"button": "mode", "event": "double", "btn_id": 2, "event_id": 2, "seq": 4}),
            )
            await self.hass.async_block_till_done()
            self.assertEqual(len(events), 1)
            client.push_state(
                6,
                json.dumps({"button": "power", "event": "long", "btn_id": 1, "event_id": 4, "seq": 5}),
            )
            await self.hass.async_block_till_done()
            self.assertEqual(len(events), 2)
            self.assertEqual(events[1]["button"], "power")
            self.assertEqual(events[1]["event"], "long")
        finally:
            await lamp.async_stop()

    async def test_h60b0_3zone_stream_runner_no_reversal_motor_mic_and_handback(self) -> None:
        lamp, client, _ = await self._make_esphome_h60b0()
        try:
            # Start 3-zone stream with distinct start/end colors + ripple color + white + motor
            spec = {
                "stops": [
                    {"pos": 0.0, "color": [255, 0, 0]},
                    {"pos": 1.0, "color": [0, 0, 255]},
                ],
                "motion": "still",
                "warm_white": 40,
                "cold_white": 10,
                "ripple_color": [0, 255, 100],
                "ripple_warm_white": 30,
                "ripple_cold_white": 0,
                "motor_mode": "pendulum",
                "motor_freq": 28,
                "motor_osc_s": 9,
                "brightness": 100,
            }
            await lamp.async_start_stream_effect(spec, name="3-Zone Test")
            self.assertTrue(lamp.stream_runner.active)

            # Verify motor E6 was sent AND lamp_stream_h60b0 (NOT lamp_stream_h6072) was called
            motor_calls = [p for n, p in client.calls if n == "lamp_motor"]
            self.assertEqual(motor_calls[-1], {"mode": 3, "freq_hz": 28, "osc_period_s": 9})
            self.assertFalse(any(n == "lamp_stream_h6072" for n, _ in client.calls))
            h60b0_calls = [p for n, p in client.calls if n == "lamp_stream_h60b0"]
            self.assertGreaterEqual(len(h60b0_calls), 1)
            frame = h60b0_calls[-1]
            ring = base64.b64decode(frame["pixels_b64"])
            self.assertEqual(len(ring), 24)
            # CRITICAL: H60B0 ring is NOT reversed (pixel 0 = red, pixel 7 = blue!)
            # Firmware caps (ring 150, ripple 204, zone 512, then the 1024 PSU budget; E7 off) scale the
            # frame by 1024/1276 (ring 509 + ripple RGB 394 + ripple white 116 + bottom 257 units):
            # ring 150 -> 120, ripple (0,255,100) -> (0,90,35), whites 76/102/26 -> 46/81/20.
            self.assertEqual(tuple(ring[:3]), (120, 0, 0))
            self.assertEqual(tuple(ring[-3:]), (0, 0, 120))
            self.assertEqual((frame["ripple_r"], frame["ripple_g"], frame["ripple_b"]), (0, 90, 35))
            self.assertEqual(frame["ripple_ww"], 46)
            self.assertEqual(frame["ripple_cw"], 0)
            self.assertEqual(frame["bottom_ww"], 81)
            self.assertEqual(frame["bottom_cw"], 20)

            # Adjusting motor via set_motor does NOT stop the active stream!
            await lamp.async_set_motor("reverse", speed_hz=45)
            self.assertTrue(lamp.stream_runner.active)

            # Opt-in E1/E2 mic toggle works on H60B0 and feeds `sound` motion
            await self.hass.services.async_call(
                "librevee",
                "set_microphone",
                {"entity_id": ENTITY, "enabled": True},
                blocking=True,
            )
            self.assertEqual(client.switch_calls[-1], (7, True))
            client.push_state(8, 200)
            client.push_state(9, 240)
            client.push_state(10, True)
            await self.hass.async_block_till_done()
            self.assertEqual(lamp.microphone_level, 200)
            self.assertIs(lamp.microphone_beat, True)

            # Live swap to sound motion -> zero lamp_stream_stop flicker
            client.calls.clear()
            await lamp.async_start_stream_effect(
                {"colors": ["#ff00aa", "#00eeff"], "motion": "sound", "speed": 60, "brightness": 85},
                name="Sound Bloom",
            )
            self.assertFalse(any(n == "lamp_stream_stop" for n, _ in client.calls))
            self.assertTrue(any(n == "lamp_stream_h60b0" for n, _ in client.calls))

            # Zone command hands back cleanly (stops stream)
            client.calls.clear()
            await lamp.async_zone_set("ripple", rgb=(255, 128, 0))
            self.assertFalse(lamp.stream_runner.active)
            self.assertTrue(any(n == "lamp_stream_stop" for n, _ in client.calls))
        finally:
            await lamp.async_stop()

    async def test_patched_h60b0_ai_palettes_looks_and_preview_revert(self) -> None:
        lamp, client, _ = await self._make_esphome_h60b0()
        try:
            # 1. AI Look Builder (rules + OpenAI model) renders patched H60B0 to engine="stream"
            ai_res = await self.ai.async_generate(
                {ENTITY: lamp},
                {"entity_id": ENTITY, "mode": "prompt", "prompt": "northern lights", "use_ai": "never", "seed": 42},
            )
            r_entry = ai_res["renders"][ENTITY]
            self.assertEqual(r_entry["engine"], "stream")
            self.assertIn("stream_spec", r_entry)
            self.assertEqual(r_entry["stream_spec"]["motion"], "aurora")
            self.assertIn("motor_mode", r_entry["stream_spec"])
            self.assertTrue(lamp.stream_runner.active)
            self.assertTrue(any(n == "lamp_stream_h60b0" for n, _ in client.calls))

            # Fake OpenAI model receives H60B0 HD prompt & schema and produces stream with motor + ripple white
            fake_ai = FakeOpenAI()
            fake_ai.script = [
                chat(
                    json.dumps(
                        {
                            "name": "Sunset Drift",
                            "reason": "Slow pendulum sunset over all three zones.",
                            "palette": ["#ff5e3a", "#ff9500", "#7b3fe4"],
                            "layout": "gradient",
                            "energy": "calm",
                            "motion": "comet",
                            "brightness_pct": 55,
                            "white_blend": {"warm_white": 20, "cold_white": 0},
                            "ripple_white_blend": {"warm_white": 15, "cold_white": 0},
                            "motor": {"mode": "pendulum", "freq_hz": 22, "osc_period_s": 11},
                            "stops": [],
                            "smooth": True,
                        }
                    )
                )
            ]
            await fake_ai.server.start_server()
            self.addAsyncCleanup(fake_ai.server.close)
            self.ai.configure(
                AiSettings(
                    kind="openai",
                    base_url=fake_ai.base,
                    model="test",
                    api_key="k",
                    local=True,
                )
            )
            from .fake_http import use_plain_session

            await use_plain_session(self)
            model_res = await self.ai.async_generate(
                {ENTITY: lamp},
                {"entity_id": ENTITY, "mode": "prompt", "prompt": "sunset", "use_ai": "always", "seed": 7},
            )
            self.assertEqual(model_res["source"], "ai")
            self.assertEqual(model_res["renders"][ENTITY]["engine"], "stream")
            ss = model_res["renders"][ENTITY]["stream_spec"]
            self.assertEqual(ss["motion"], "comet")
            self.assertEqual(ss["ripple_warm_white"], 15)
            self.assertEqual(ss["motor_mode"], "pendulum")
            self.assertEqual(ss["motor_freq"], 22)
            # Model got the H60B0 HD prompt
            sent_sys = fake_ai.requests[-1]["messages"][0]["content"]
            self.assertIn("H60B0", sent_sys)
            self.assertIn("pendulum", sent_sys)

            # 2. Palettes render to StreamSpec on patched H60B0 (ring + ripple + optional white)
            pal_res = result(
                await call_ws(
                    self.hass,
                    pal_ws.ws_apply,
                    type="librevee/palettes/apply",
                    entity_id=ENTITY,
                    colors=["#ff2266", "#2288ff", "#22ffaa"],
                    name="Neon Reef",
                    motion="prism",
                    speed=60,
                    warm_white=15,
                    ripple_warm_white=20,
                )
            )
            self.assertIn("stream_spec", pal_res)
            self.assertEqual(pal_res["stream_spec"]["motion"], "prism")
            self.assertEqual(pal_res["stream_spec"]["warm_white"], 15)
            self.assertEqual(pal_res["stream_spec"]["ripple_warm_white"], 20)
            self.assertTrue(lamp.stream_runner.active)

            # 3. WS librevee/stream/save -> LooksStore replay + librevee/effects/frames (8 ring + ripple)
            saved = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_stream_save,
                    type="librevee/stream/save",
                    entity_id=ENTITY,
                    name="My 3-Zone",
                    spec=pal_res["stream_spec"],
                )
            )
            self.assertTrue(saved["saved"])
            self.assertIn("My 3-Zone", lamp.looks.names(H60B0_DEVICE_ID, KIND_DIY))

            fx_look = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_frames,
                    type="librevee/effects/frames",
                    entity_id=ENTITY,
                    item={"type": "look", "name": "My 3-Zone", "kind": "diy"},
                )
            )
            self.assertEqual(len(fx_look["frames"][0]), 8)
            self.assertIn("ripple", fx_look)
            self.assertEqual(len(fx_look["ripple"]), len(fx_look["frames"]))
            self.assertEqual(
                fx_look["white_blend"],
                {"warm": 15, "cold": 0, "ripple_warm": 20, "ripple_cold": 0},
            )

            # Stop stream, then replay saved DIY look -> restarts 3-zone stream!
            await lamp.async_stop_stream_effect(send_stop=True)
            self.assertFalse(lamp.stream_runner.active)
            await lamp.async_apply_look(KIND_DIY, "My 3-Zone")
            self.assertTrue(lamp.stream_runner.active)
            self.assertEqual(lamp.state.active_stream["motion"], "prism")

            # 4. LampPreview start + stop reverts back to the active 3-zone stream!
            preview_spec = {
                "colors": ["#ffaa00", "#ff3300"],
                "motion": "embers",
                "speed": 40,
                "motor_mode": "forward",
                "motor_freq": 50,
            }
            p_start = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_preview_start,
                    type="librevee/preview/start",
                    entity_id=ENTITY,
                    item={"type": "stream", "name": "Temp Embers", "spec": preview_spec},
                    seconds=20,
                )
            )
            self.assertEqual(lamp.state.active_stream["motion"], "embers")
            stopped = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_preview_stop,
                    type="librevee/preview/stop",
                    entity_id=ENTITY,
                    preview_id=p_start["preview_id"],
                )
            )
            self.assertTrue(stopped["stopped"])
            self.assertTrue(lamp.stream_runner.active)
            self.assertEqual(lamp.state.active_stream["motion"], "prism")

            # Stock H60B0 render_palette & render stay 100% untouched (engine != "stream")
            stock_lamp, _ = await self.make("H60B0", device_id="AA:BB:CC:DD:EE:FF:00:B7")
            stops, grad = parse_stops(["#ff0000", "#0000ff"], None)
            stock_pal = render_palette(stock_lamp, stops, gradient=grad)
            self.assertEqual(stock_pal.engine, "static")
            self.assertIsNone(stock_pal.stream_spec)
            stock_spec, _ = validate_spec(
                engine.generate(sku="H60B0", ctx=CTX, seed=1, hd=False), "H60B0", hd=False
            )
            stock_ai = render(stock_spec, stock_lamp)
            self.assertIn(stock_ai.engine, ("static", "native"))
            self.assertIsNone(stock_ai.stream_spec)
        finally:
            await lamp.async_stop()

    async def test_preview_restores_motor_and_cancels_on_motor_button_or_rf(self) -> None:
        lamp, client, _ = await self._make_esphome_h60b0()
        try:
            # 1. Non-stream lamp (motor=stock) previews a stream with motor_mode=forward -> revert restores stock
            self.assertEqual(lamp.motor_mode, "stock")
            p1 = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_preview_start,
                    type="librevee/preview/start",
                    entity_id=ENTITY,
                    item={
                        "type": "stream",
                        "name": "Fast Preview",
                        "spec": {
                            "colors": ["#ff0044", "#00ccff"],
                            "motion": "comet",
                            "motor_mode": "forward",
                            "motor_freq": 55,
                            "motor_osc_s": 6,
                        },
                    },
                    seconds=20,
                )
            )
            self.assertTrue(lamp.preview.active)
            self.assertEqual(lamp.motor_mode, "forward")
            self.assertEqual(lamp.motor_freq_hz, 55)
            client.calls.clear()
            stopped = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_preview_stop,
                    type="librevee/preview/stop",
                    entity_id=ENTITY,
                    preview_id=p1["preview_id"],
                )
            )
            self.assertTrue(stopped["stopped"])
            self.assertEqual(lamp.motor_mode, "stock")
            self.assertEqual(lamp.motor_freq_hz, 0)
            motor_calls = [p for n, p in client.calls if n == "lamp_motor"]
            self.assertEqual(motor_calls[-1], {"mode": 0, "freq_hz": 0, "osc_period_s": 6})

            # 2. Active stream WITHOUT motor_mode (while manual motor was reverse 40 Hz) previews pendulum
            #    -> revert restores reverse 40 Hz even though snap.active_stream has motor_mode=None!
            await lamp.async_start_stream_effect(
                {"colors": ["#22ffaa", "#1166ff"], "motion": "aurora"}, name="Base Aurora"
            )
            await lamp.async_set_motor("reverse", speed_hz=40, osc_period_s=6)
            self.assertEqual((lamp.motor_mode, lamp.motor_freq_hz), ("reverse", 40))
            p2 = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_preview_start,
                    type="librevee/preview/start",
                    entity_id=ENTITY,
                    item={
                        "type": "stream",
                        "name": "Pendulum Preview",
                        "spec": {
                            "colors": ["#ffaa00", "#ff3300"],
                            "motion": "embers",
                            "motor_mode": "pendulum",
                            "motor_freq": 25,
                            "motor_osc_s": 12,
                        },
                    },
                    seconds=20,
                )
            )
            self.assertEqual((lamp.motor_mode, lamp.motor_freq_hz, lamp.motor_osc_period_s), ("pendulum", 25, 12))
            client.calls.clear()
            await call_ws(
                self.hass,
                fx_ws.ws_preview_stop,
                type="librevee/preview/stop",
                entity_id=ENTITY,
                preview_id=p2["preview_id"],
            )
            self.assertTrue(lamp.stream_runner.active)
            self.assertEqual(lamp.state.active_stream["motion"], "aurora")
            self.assertEqual((lamp.motor_mode, lamp.motor_freq_hz), ("reverse", 40))
            motor_calls = [p for n, p in client.calls if n == "lamp_motor"]
            self.assertEqual(motor_calls[-1], {"mode": 2, "freq_hz": 40, "osc_period_s": 6})

            # 3. Lamp that was OFF previews a stream with custom motor -> revert turns OFF & resets local motor
            await lamp.async_turn_off()
            self.assertIs(lamp.state.power, False)
            p3 = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_preview_start,
                    type="librevee/preview/start",
                    entity_id=ENTITY,
                    item={
                        "type": "stream",
                        "name": "Off Preview",
                        "spec": {
                            "colors": ["#ff0000", "#0000ff"],
                            "motion": "flow",
                            "motor_mode": "forward",
                            "motor_freq": 60,
                        },
                    },
                    seconds=20,
                )
            )
            self.assertEqual(lamp.motor_mode, "forward")
            await call_ws(
                self.hass,
                fx_ws.ws_preview_stop,
                type="librevee/preview/stop",
                entity_id=ENTITY,
                preview_id=p3["preview_id"],
            )
            self.assertIs(lamp.state.power, False)
            self.assertEqual((lamp.motor_mode, lamp.motor_freq_hz, lamp.motor_dir), ("stock", 0, 0))

            # 4. Manual async_set_motor during preview cancels the pending revert
            await lamp.async_turn_on()
            await call_ws(
                self.hass,
                fx_ws.ws_preview_start,
                type="librevee/preview/start",
                entity_id=ENTITY,
                item={
                    "type": "stream",
                    "name": "Motor Cancel Test",
                    "spec": {"colors": ["#ff0088", "#00ff88"], "motion": "prism"},
                },
                seconds=20,
            )
            self.assertTrue(lamp.preview.active)
            await lamp.async_set_motor("pendulum", speed_hz=30, osc_period_s=8)
            self.assertFalse(lamp.preview.active)
            await self.hass.async_block_till_done()
            self.assertIsNone(self.hass.states.get(ENTITY).attributes["preview"])

            # 5. Physical H60B0 button press during preview cancels LampPreview immediately
            await call_ws(
                self.hass,
                fx_ws.ws_preview_start,
                type="librevee/preview/start",
                entity_id=ENTITY,
                item={
                    "type": "stream",
                    "name": "Button Cancel Test",
                    "spec": {"colors": ["#00aaff", "#ffaa00"], "motion": "flow"},
                },
                seconds=20,
            )
            self.assertTrue(lamp.preview.active)
            lamp._handle_button_event(
                {"button": "power", "event": "short", "btn_id": 1, "event_id": 1, "seq": 99}
            )
            self.assertFalse(lamp.preview.active)
            self.assertFalse(lamp.stream_runner.active)
            await self.hass.async_block_till_done()
            self.assertIsNone(self.hass.states.get(ENTITY).attributes["preview"])

            # 6. Physical RF remote press during preview also cancels LampPreview immediately
            await call_ws(
                self.hass,
                fx_ws.ws_preview_start,
                type="librevee/preview/start",
                entity_id=ENTITY,
                item={
                    "type": "stream",
                    "name": "RF Cancel Test",
                    "spec": {"colors": ["#ff2222", "#2222ff"], "motion": "aurora"},
                },
                seconds=20,
            )
            self.assertTrue(lamp.preview.active)
            lamp._handle_rf_event({"key": "warmer", "code": 26, "seq": 100})
            self.assertFalse(lamp.preview.active)
            self.assertFalse(lamp.stream_runner.active)
            await self.hass.async_block_till_done()
            self.assertIsNone(self.hass.states.get(ENTITY).attributes["preview"])
        finally:
            await lamp.async_stop()

    async def test_power_budget_resets_to_100_when_omitted_on_patched_state_json(self) -> None:
        lamp, client, _ = await self._make_esphome_h60b0(initial_power_budget=135)
        try:
            self.assertEqual(lamp.power_budget_pct, 135)
            self.assertEqual(self.hass.states.get(ENTITY).attributes["power_budget_pct"], 135)

            # Simulate controller reset / ESPHome reconnect where firmware resets power_budget_ = 0
            # and therefore omits `power_budget` from the patched `state_json` push.
            client.push_state(
                1,
                json.dumps(
                    {
                        "onOff": 1,
                        "brightness": 75,
                        "r": 0,
                        "g": 0,
                        "b": 0,
                        "kelvin": 0,
                        "mode": 15,
                        "pt": "",
                        "patched": True,
                        "patch_caps": H60B0_ALL_CAPS,
                        "num_pixels": 8,
                    }
                ),
            )
            await self.hass.async_block_till_done()
            self.assertEqual(lamp.power_budget_pct, 100)
            self.assertEqual(self.hass.states.get(ENTITY).attributes["power_budget_pct"], 100)
        finally:
            await lamp.async_stop()
