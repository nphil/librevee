"""Tests for H6072 Patch 2 HA integration: E3 patched metadata, E5 RF remote events,
E1/E2 opt-in hardware microphone, and E0 132-LED + dual-white pixel streaming."""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any
from unittest.mock import MagicMock, patch

from homeassistant.exceptions import HomeAssistantError

from custom_components.librevee.const import (
    CONF_ESPHOME_NOISE_PSK,
    CONF_ESPHOME_PORT,
    CONF_TRANSPORT,
    CONF_UDP_STREAM,
    TRANSPORT_ESPHOME,
)
from custom_components.librevee.effects.ws_api import ws_microphone
from custom_components.librevee.lamp import (
    EVENT_RF_REMOTE,
    H6072_NUM_PIXELS,
    PATCH_CAP_MIC,
    PATCH_CAP_RF_PUSH,
    PATCH_CAP_STREAM,
    LibreveeLamp,
    upsample_pixels,
)
from custom_components.librevee.looks import LooksStore

from .test_esphome_lamp_transport import (
    DEVICE_ID,
    VALID_PSK,
    _FakeApiClient,
    _FakeEntity,
    _FakeReconnect,
    _FakeService,
    _FakeState,
)
from .test_lamp_platform import PlatformTestCase

ALL_PATCH2_CAPS = 0x1F  # STREAM | MIC | EFFECT_GATE | BAUD_SWITCH | RF_PUSH


class _Patch2ApiClient(_FakeApiClient):
    """Fake ESPHome client exposing Patch 2 optional entities & services."""

    def __init__(
        self,
        *args: Any,
        include_patch2_entities: bool = True,
        rf_object_id: str = "rf_remote_event",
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
                "lamp_stream_h6072",
                "lamp_stream_stop",
            ]
        super().__init__(*args, **kwargs)
        self._include_patch2 = include_patch2_entities
        self._rf_object_id = rf_object_id
        self.switch_calls: list[tuple[int, bool]] = []

    async def list_entities_services(self) -> tuple[list[_FakeEntity], list[_FakeService]]:
        entities, services = await super().list_entities_services()
        if self._include_patch2:
            entities.extend(
                [
                    _FakeEntity(6, self._rf_object_id),
                    _FakeEntity(7, "microphone"),
                    _FakeEntity(8, "microphone_level"),
                    _FakeEntity(9, "microphone_peak"),
                    _FakeEntity(10, "microphone_beat"),
                ]
            )
        return entities, services

    def switch_command(self, key: int, state: bool) -> None:
        # Matches real aioesphomeapi.APIClient.switch_command (synchronous, returns None)
        self.switch_calls.append((key, bool(state)))

    def push_missing(self, key: int) -> None:
        assert self.on_state is not None
        self.on_state(_FakeState(key, "", missing_state=True))


class _Patch2Reconnect(_FakeReconnect):
    def __init__(
        self,
        *,
        initial_patched: bool = True,
        initial_rf_json: str | None = None,
        initial_rf_missing: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._initial_patched = initial_patched
        self._initial_rf_json = initial_rf_json
        self._initial_rf_missing = initial_rf_missing

    async def start(self) -> None:
        await self.client.connect(login=True)
        await self.on_connect()
        self.client.push_state(5, True)
        self.client.push_state(4, DEVICE_ID)
        self.client.push_state(3, "H6072 BLE hw 3.02.00 sw 2.04.10")
        state_payload: dict[str, Any] = {
            "onOff": 1,
            "brightness": 50,
            "r": 255,
            "g": 180,
            "b": 80,
            "kelvin": 0,
            "mode": 15,
            "pt": "uwEAsgAI",
        }
        if self._initial_patched:
            state_payload.update(
                {
                    "patched": True,
                    "patch_caps": ALL_PATCH2_CAPS,
                    "num_pixels": H6072_NUM_PIXELS,
                }
            )
        self.client.push_state(1, json.dumps(state_payload))
        if isinstance(self.client, _Patch2ApiClient) and self.client._include_patch2:
            self.client.push_state(7, False)
            if self._initial_rf_missing:
                self.client.push_missing(6)
            elif self._initial_rf_json is not None:
                self.client.push_state(6, self._initial_rf_json)


class TestLampPatch2(PlatformTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.clients: list[_Patch2ApiClient] = []
        self.reconnects: list[_Patch2Reconnect] = []

    async def _make_esphome_lamp(
        self,
        *,
        include_patch2_entities: bool = True,
        initial_patched: bool = True,
        initial_rf_json: str | None = None,
        initial_rf_missing: bool = False,
        rf_object_id: str = "rf_remote_event",
        load_ha_platforms: bool = True,
    ) -> tuple[LibreveeLamp, _Patch2ApiClient, _Patch2Reconnect]:
        looks = LooksStore(self.hass)
        await looks.async_load()

        def client_factory(*args: Any, **kwargs: Any) -> _Patch2ApiClient:
            cli = _Patch2ApiClient(
                *args,
                include_patch2_entities=include_patch2_entities,
                rf_object_id=rf_object_id,
                **kwargs,
            )
            self.clients.append(cli)
            return cli

        def reconnect_factory(**kwargs: Any) -> _Patch2Reconnect:
            rec = _Patch2Reconnect(
                initial_patched=initial_patched,
                initial_rf_json=initial_rf_json,
                initial_rf_missing=initial_rf_missing,
                **kwargs,
            )
            self.reconnects.append(rec)
            return rec

        lamp = LibreveeLamp(
            self.hass,
            device_id=DEVICE_ID,
            sku="H6072",
            name="Test Lamp",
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
            entry = self.add_entry("librevee", unique_id=DEVICE_ID)
            await self.load_platforms(lamp, entry)
        return lamp, self.clients[-1], self.reconnects[-1]

    async def test_state_json_patched_metadata_and_stock_clutter_free(self) -> None:
        # Stock / unpatched ESPHome lamp (older firmware with no Patch 2 entities)
        stock_lamp, stock_client, _ = await self._make_esphome_lamp(
            include_patch2_entities=False,
            initial_patched=False,
        )
        try:
            self.assertFalse(stock_lamp.controller_patched)
            self.assertEqual(stock_lamp.controller_patch_caps, 0)
            self.assertIsNone(stock_lamp.controller_num_pixels)
            attrs = self.hass.states.get("light.test_lamp").attributes
            self.assertIs(attrs["controller_patched"], False)
            self.assertNotIn("controller_patch_caps", attrs)
            self.assertNotIn("controller_num_pixels", attrs)
            self.assertNotIn("last_rf_key", attrs)
            self.assertNotIn("microphone_enabled", attrs)
            self.assertNotIn("microphone_level", attrs)

            # Live E3 upgrade push updates patched metadata immediately (even with no extra entities)
            stock_client.push_state(
                1,
                json.dumps(
                    {
                        "onOff": 1,
                        "brightness": 80,
                        "r": 255,
                        "g": 100,
                        "b": 50,
                        "kelvin": 0,
                        "mode": 15,
                        "patched": True,
                        "patch_caps": PATCH_CAP_STREAM | PATCH_CAP_MIC | PATCH_CAP_RF_PUSH,
                        "num_pixels": 132,
                    }
                ),
            )
            await self.hass.async_block_till_done()
            self.assertTrue(stock_lamp.controller_patched)
            self.assertEqual(
                stock_lamp.controller_patch_caps,
                PATCH_CAP_STREAM | PATCH_CAP_MIC | PATCH_CAP_RF_PUSH,
            )
            self.assertEqual(stock_lamp.controller_num_pixels, 132)
            attrs = self.hass.states.get("light.test_lamp").attributes
            self.assertIs(attrs["controller_patched"], True)
            self.assertEqual(attrs["controller_num_pixels"], 132)
            self.assertEqual(
                attrs["controller_patch_caps"],
                PATCH_CAP_STREAM | PATCH_CAP_MIC | PATCH_CAP_RF_PUSH,
            )
        finally:
            await stock_lamp.async_stop()

    async def test_rf_event_skips_initial_stale_state_and_fires_on_new_seq(self) -> None:
        events: list[dict[str, Any]] = []
        self.hass.bus.async_listen(EVENT_RF_REMOTE, lambda ev: events.append(dict(ev.data)))

        # Reconnect scenario: ESPHome replays cached seq=4 on subscribe_states -> MUST NOT fire
        lamp, client, reconnect = await self._make_esphome_lamp(
            initial_rf_json=json.dumps({"key": "power", "code": 7, "seq": 4}),
        )
        try:
            await self.hass.async_block_till_done()
            self.assertEqual(events, [])
            self.assertIsNone(lamp.last_rf_key)

            # Duplicate seq=4 is ignored
            client.push_state(6, json.dumps({"key": "power", "code": 7, "seq": 4}))
            await self.hass.async_block_till_done()
            self.assertEqual(events, [])

            # Repeated press of SAME key with seq=5 fires librevee_rf_remote!
            client.push_state(6, json.dumps({"key": "power", "code": 7, "seq": 5}))
            await self.hass.async_block_till_done()
            self.assertEqual(len(events), 1)
            self.assertEqual(
                events[0],
                {
                    "entity_id": "light.test_lamp",
                    "device_id": DEVICE_ID,
                    "name": "Test Lamp",
                    "key": "power",
                    "code": 7,
                    "seq": 5,
                },
            )
            self.assertEqual(lamp.last_rf_key, "power")
            self.assertEqual(lamp.last_rf_code, 7)
            self.assertEqual(self.hass.states.get("light.test_lamp").attributes["last_rf_key"], "power")

            # Another press of the SAME key (seq=6) fires again
            client.push_state(6, json.dumps({"key": "power", "code": 7, "seq": 6}))
            await self.hass.async_block_till_done()
            self.assertEqual(len(events), 2)
            self.assertEqual(events[1]["seq"], 6)

            # Disconnect + reconnect replays cached seq=6 -> MUST be skipped, then seq=7 fires
            await reconnect.on_disconnect(False)
            await reconnect.on_connect()
            client.push_state(6, json.dumps({"key": "power", "code": 7, "seq": 6}))
            await self.hass.async_block_till_done()
            self.assertEqual(len(events), 2)

            client.push_state(6, json.dumps({"key": "warmer", "code": 26, "seq": 7}))
            await self.hass.async_block_till_done()
            self.assertEqual(len(events), 3)
            self.assertEqual(events[2]["key"], "warmer")
            self.assertEqual(events[2]["code"], 26)
            self.assertEqual(events[2]["seq"], 7)
            self.assertEqual(lamp.last_rf_key, "warmer")
        finally:
            await lamp.async_stop()

    async def test_rf_event_fresh_boot_missing_state_fires_first_press(self) -> None:
        events: list[dict[str, Any]] = []
        self.hass.bus.async_listen(EVENT_RF_REMOTE, lambda ev: events.append(dict(ev.data)))

        # Fresh lamp boot: ESPHome sends missing_state=True initially; first real press seq=1 must fire!
        lamp, client, _ = await self._make_esphome_lamp(
            initial_rf_missing=True,
            rf_object_id="rf_event",
        )
        try:
            await self.hass.async_block_till_done()
            self.assertEqual(events, [])
            client.push_state(6, json.dumps({"key": "brightness_up", "code": 1, "seq": 1}))
            await self.hass.async_block_till_done()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["key"], "brightness_up")
            self.assertEqual(events[0]["seq"], 1)
        finally:
            await lamp.async_stop()

    async def test_set_microphone_service_live_updates_and_unpatched_error(self) -> None:
        lamp, client, _ = await self._make_esphome_lamp()
        try:
            # Startup never sends commands (read-only)
            self.assertEqual(client.switch_calls, [])
            self.assertIs(lamp.microphone_enabled, False)

            # Call HA service librevee.set_microphone ON
            await self.hass.services.async_call(
                "librevee",
                "set_microphone",
                {"entity_id": "light.test_lamp", "enabled": True},
                blocking=True,
            )
            self.assertEqual(client.switch_calls, [(7, True)])
            self.assertIs(lamp.microphone_enabled, True)

            # Live E1 reports reach an open meter in one message and never write an entity state:
            # each would be a database row, 10 times a second.
            await self.hass.async_block_till_done()
            self.assertIs(self.hass.states.get("light.test_lamp").attributes["microphone_enabled"], True)
            written: list[Any] = []
            self.hass.bus.async_listen("state_changed", written.append)
            meter = MagicMock(subscriptions={})
            with patch("custom_components.librevee.effects.ws_api._authorized_lamp", return_value=lamp):
                ws_microphone(self.hass, meter, {"id": 5, "entity_id": "light.test_lamp"})
            client.push_state(8, 128)
            client.push_state(9, 210)
            client.push_state(10, True)
            await asyncio.sleep(0.1)
            await self.hass.async_block_till_done()
            self.assertEqual(
                [call.args[0] for call in meter.send_message.call_args_list],
                [{"id": 5, "type": "event", "event": {"level": 128, "peak": 210, "beat": True}}],
            )
            self.assertEqual(written, [])
            client.push_state(8, 90)
            meter.subscriptions[5]()  # the meter closes with a message still pending
            client.push_state(8, 30)
            await asyncio.sleep(0.1)
            self.assertEqual(meter.send_message.call_count, 1)

            # Turn OFF clears live levels
            await self.hass.services.async_call(
                "librevee",
                "set_microphone",
                {"entity_id": "light.test_lamp", "enabled": False},
                blocking=True,
            )
            self.assertEqual(client.switch_calls[-1], (7, False))
            attrs = self.hass.states.get("light.test_lamp").attributes
            self.assertIs(attrs["microphone_enabled"], False)
            self.assertEqual((lamp.microphone_level, lamp.microphone_peak, lamp.microphone_beat), (0, 0, False))
        finally:
            await lamp.async_stop()

        # Unpatched LAN lamp raises HomeAssistantError
        lan_lamp, _fake = await self.make("H6072", device_id="AA:BB:CC:DD:EE:FF:00:22")
        with self.assertRaises(HomeAssistantError):
            await lan_lamp.async_set_microphone(True)

    async def test_stream_pixels_interpolation_dual_white_stop_and_errors(self) -> None:
        # Pure upsampler checks: 1-color fill, 2-color gradient, 2-color bands, 132 exact
        solid = upsample_pixels([(10, 20, 30)])
        self.assertEqual(len(solid), 396)
        self.assertEqual(solid[:3], bytes([10, 20, 30]))
        self.assertEqual(solid[-3:], bytes([10, 20, 30]))

        grad = upsample_pixels([(255, 0, 0), (0, 0, 255)], gradient=True)
        self.assertEqual(len(grad), 396)
        self.assertEqual(tuple(grad[:3]), (255, 0, 0))
        self.assertEqual(tuple(grad[-3:]), (0, 0, 255))
        # Midpoint should be blended roughly halfway
        mid = tuple(grad[65 * 3 : 66 * 3])
        self.assertTrue(120 <= mid[0] <= 135 and mid[1] == 0 and 120 <= mid[2] <= 135)

        bands = upsample_pixels([(255, 0, 0), (0, 0, 255)], gradient=False)
        self.assertEqual(tuple(bands[65 * 3 : 66 * 3]), (255, 0, 0))
        self.assertEqual(tuple(bands[66 * 3 : 67 * 3]), (0, 0, 255))

        exact_in = [(i, (i * 2) % 256, 255 - i) for i in range(132)]
        exact_out = upsample_pixels(exact_in)
        self.assertEqual(len(exact_out), 396)
        self.assertEqual(tuple(exact_out[42 * 3 : 43 * 3]), exact_in[42])

        # Full HA service call tests on patched H6072
        lamp, client, _ = await self._make_esphome_lamp()
        try:
            client.calls.clear()
            await self.hass.services.async_call(
                "librevee",
                "stream_pixels",
                {
                    "entity_id": "light.test_lamp",
                    "colors": [[255, 0, 0], [0, 128, 255]],
                    "gradient": True,
                    "warm_white": 100,
                    "cold_white": 50,
                    "lease_ms": 400,
                },
                blocking=True,
            )
            self.assertEqual(len(client.calls), 1)
            svc_name, payload = client.calls[0]
            self.assertEqual(svc_name, "lamp_stream_h6072")
            decoded = base64.b64decode(payload["pixels_b64"])
            self.assertEqual(len(decoded), 396)
            # H6072 hardware wire order: LED 0 = bottom (last color), LED 131 = top (first color)
            self.assertEqual(tuple(decoded[:3]), (0, 128, 255))
            self.assertEqual(tuple(decoded[-3:]), (255, 0, 0))
            self.assertEqual(payload["ww"], 2399)
            self.assertEqual(payload["cw"], 1200)
            self.assertEqual(payload["lease_ms"], 400)

            # 1-color solid via service call with default dual-white/lease
            client.calls.clear()
            await self.hass.services.async_call(
                "librevee",
                "stream_pixels",
                {"entity_id": "light.test_lamp", "colors": [[12, 34, 56]]},
                blocking=True,
            )
            self.assertEqual(client.calls[0][0], "lamp_stream_h6072")
            decoded_solid = base64.b64decode(client.calls[0][1]["pixels_b64"])
            self.assertEqual(decoded_solid, bytes([12, 34, 56]) * 132)
            self.assertEqual(client.calls[0][1]["ww"], 0)
            self.assertEqual(client.calls[0][1]["cw"], 0)
            self.assertEqual(client.calls[0][1]["lease_ms"], 300)

            # stop_stream service calls lamp_stream_stop
            client.calls.clear()
            await self.hass.services.async_call(
                "librevee",
                "stop_stream",
                {"entity_id": "light.test_lamp"},
                blocking=True,
            )
            self.assertEqual(client.calls, [("lamp_stream_stop", {})])
        finally:
            await lamp.async_stop()

        # Unpatched ESPHome lamp raises HomeAssistantError for stream_pixels and stop_stream
        unpatched_lamp, _, _ = await self._make_esphome_lamp(
            initial_patched=False,
            load_ha_platforms=False,
        )
        try:
            with self.assertRaises(HomeAssistantError):
                await unpatched_lamp.async_stream_pixels([(255, 0, 0)])
            with self.assertRaises(HomeAssistantError):
                await unpatched_lamp.async_stop_stream()
            with self.assertRaises(HomeAssistantError):
                await unpatched_lamp.async_set_microphone(True)
        finally:
            await unpatched_lamp.async_stop()

        # Malformed RGB triples raise ValueError (not IndexError or silent truncation)
        with self.assertRaises(ValueError):
            upsample_pixels([(255, 0)])  # type: ignore[list-item]
        with self.assertRaises(ValueError):
            upsample_pixels([(255, 0, 0, 128)])  # type: ignore[list-item]

    async def test_disconnected_esphome_lamp_reports_not_connected(self) -> None:
        lamp, _client, reconnect = await self._make_esphome_lamp(load_ha_platforms=False)
        try:
            self.assertTrue(lamp.connected)
            self.assertTrue(lamp.controller_patched)
            await reconnect.on_disconnect(False)
            self.assertFalse(lamp.connected)

            for coro in (
                lamp.async_set_microphone(True),
                lamp.async_stream_pixels([(255, 0, 0)]),
                lamp.async_stop_stream(),
            ):
                with self.assertRaises(HomeAssistantError) as ctx:
                    await coro
                self.assertIn("not connected", str(ctx.exception).lower())
        finally:
            await lamp.async_stop()

    async def test_stale_mic_and_rf_state_cleared_on_disconnect_and_unpatch(self) -> None:
        lamp, client, reconnect = await self._make_esphome_lamp(
            initial_rf_missing=True,
        )
        try:
            transport = lamp._lan
            # Turn mic on, receive live readings + RF key press
            client.push_state(7, True)
            client.push_state(8, 140)
            client.push_state(9, 220)
            client.push_state(10, True)
            client.push_state(6, json.dumps({"key": "power", "code": 7, "seq": 1}))
            await self.hass.async_block_till_done()
            self.assertEqual(lamp.microphone_level, 140)
            self.assertEqual(lamp.microphone_peak, 220)
            self.assertIs(lamp.microphone_beat, True)
            self.assertEqual(lamp.last_rf_key, "power")

            # Turning mic off zeroes transport cached levels immediately
            client.push_state(7, False)
            self.assertEqual(transport.microphone_level, 0)
            self.assertEqual(transport.microphone_peak, 0)
            self.assertIs(transport.microphone_beat, False)

            # Live mic levels cleared to None on disconnect
            client.push_state(7, True)
            client.push_state(8, 95)
            client.push_state(9, 180)
            client.push_state(10, True)
            await reconnect.on_disconnect(False)
            await self.hass.async_block_till_done()
            self.assertIsNone(lamp.microphone_level)
            self.assertIsNone(lamp.microphone_peak)
            self.assertIsNone(lamp.microphone_beat)
            self.assertIsNone(transport.microphone_level)
            self.assertIsNone(transport.microphone_peak)
            self.assertIsNone(transport.microphone_beat)

            # Reconnect, populate mic + RF state, then transition patched: true -> false
            await reconnect.on_connect()
            client.push_state(5, True)
            client.push_state(7, True)
            client.push_state(8, 111)
            client.push_state(9, 222)
            client.push_state(10, True)
            client.push_missing(6)
            client.push_state(6, json.dumps({"key": "cooler", "code": 15, "seq": 2}))
            await self.hass.async_block_till_done()
            self.assertEqual(lamp.last_rf_key, "cooler")
            self.assertEqual(lamp.microphone_level, 111)

            client.push_state(
                1,
                json.dumps(
                    {
                        "onOff": 1,
                        "brightness": 50,
                        "r": 255,
                        "g": 255,
                        "b": 255,
                        "kelvin": 0,
                        "mode": 15,
                    }
                ),
            )
            await self.hass.async_block_till_done()
            self.assertFalse(lamp.controller_patched)
            self.assertIsNone(lamp.microphone_enabled)
            self.assertIsNone(lamp.microphone_level)
            self.assertIsNone(lamp.microphone_peak)
            self.assertIsNone(lamp.microphone_beat)
            self.assertIsNone(lamp.last_rf_key)
            self.assertIsNone(lamp.last_rf_code)
            self.assertIsNone(transport.microphone_enabled)
            self.assertIsNone(transport.microphone_level)
            self.assertIsNone(transport.microphone_peak)
            self.assertIsNone(transport.microphone_beat)
            attrs = self.hass.states.get("light.test_lamp").attributes
            self.assertIs(attrs["controller_patched"], False)
            self.assertNotIn("last_rf_key", attrs)
        finally:
            await lamp.async_stop()
