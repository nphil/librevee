"""Tests for Group 2 lamp features: hardware AA read-back, Eye Protection, Sunrise Wake, Sleep Fade."""

from __future__ import annotations

import base64

from homeassistant.exceptions import ServiceValidationError

from custom_components.librevee import frames as fr
from custom_components.librevee.const import (
    CONF_ESPHOME_NOISE_PSK,
    CONF_ESPHOME_PORT,
    CONF_TRANSPORT,
    CONF_UDP_STREAM,
    TRANSPORT_ESPHOME,
)
from custom_components.librevee.lamp import LibreveeLamp
from custom_components.librevee.looks import LooksStore

from .lamp_harness import LampTestCase
from .test_esphome_lamp_transport import DEVICE_ID, VALID_PSK, _FakeApiClient, _FakeReconnect


class TestGroup2FramesAndReadback(LampTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.clients: list[_FakeApiClient] = []

    def _client_factory(self, *args, **kwargs):
        cli = _FakeApiClient(*args, **kwargs)
        self.clients.append(cli)
        return cli

    async def _make_esphome_h6072(self) -> tuple[LibreveeLamp, _FakeApiClient]:
        looks = LooksStore(self.hass)
        await looks.async_load()
        lamp = LibreveeLamp(
            self.hass,
            device_id=DEVICE_ID,
            sku="H6072",
            name="Dining Room Lamp",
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
                "client_factory": self._client_factory,
                "reconnect_factory": _FakeReconnect,
            },
        )
        await lamp.async_start(first_reply_timeout=2.0)
        await self.hass.async_block_till_done()
        return lamp, self.clients[-1]

    async def test_frame_builders_match_disassembled_firmware_layouts(self) -> None:
        # H6072 Eye Protection (`33 BA 01 <en> <r> <g> <b>`)
        eye = fr.eye_protection(True, 100, 85, 60)
        self.assertEqual(len(eye), 20)
        self.assertEqual(eye[:7], bytes([0x33, 0xBA, 0x01, 1, 100, 85, 60]))
        self.assertEqual(fr.xor_frame(eye[:-1]), eye)

        # H6072 Sleep Fade (`33 11 <en> <bri>=10> <dur<=240> <rem<=240>`)
        slp = fr.sleep_fade_h6072(True, 5, 300)  # clamps bri->10, dur->240
        self.assertEqual(slp[:6], bytes([0x33, 0x11, 1, 10, 240, 240]))

        # H6072 Sunrise Wake (`33 12 <en> <bri>=10> <hr> <min> <mask> <ramp>=10>`)
        wk = fr.wake_alarm_h6072(True, 80, 6, 45, 0x3E, 20)
        self.assertEqual(wk[:8], bytes([0x33, 0x12, 1, 80, 6, 45, 0x3E, 20]))

        # H60B0 Sleep & Wake (10-byte and 12-byte layouts with big-endian Kelvin)
        slp_b0 = fr.sleep_fade_h60b0(True, 60, 45, kelvin=2700)
        self.assertEqual(slp_b0[:12], bytes([0x33, 0x11, 1, 60, 45, 0, 0, 0, 0, 0, 0x0A, 0x8C]))
        wk_b0 = fr.wake_alarm_h60b0(True, 90, 7, 15, 0x7F, 30, kelvin=2700)
        self.assertEqual(wk_b0[:14], bytes([0x33, 0x12, 1, 90, 7, 15, 0x7F, 30, 0, 0, 0, 0, 0x0A, 0x8C]))

        # 1-based H6072 segment queries (`AA A5 1..3`)
        self.assertEqual(fr.query_segments(1)[:3], bytes([0xAA, 0xA5, 1]))
        self.assertEqual(fr.query_segments(3)[:3], bytes([0xAA, 0xA5, 3]))
        with self.assertRaises(ValueError):
            fr.query_segments(0)

    async def test_esphome_pt_reply_decodes_gradient_eye_wake_sleep_and_segments(self) -> None:
        lamp, client = await self._make_esphome_h6072()
        try:
            # Push AA A3 (gradient ON)
            f_grad = fr.xor_frame(bytes([0xAA, 0xA3, 1]))
            client.push_state(2, base64.b64encode(f_grad).decode())
            self.assertIs(lamp.state.gradient, True)

            # Push AA BA 01 (Eye Protection ON, R100 G85 B60)
            f_eye = fr.xor_frame(bytes([0xAA, 0xBA, 0x01, 1, 100, 85, 60]))
            client.push_state(2, base64.b64encode(f_eye).decode())
            self.assertEqual(lamp.state.eye_protection, {"enabled": True, "r": 100, "g": 85, "b": 60})

            # Push AA 12 (Sunrise Wake 06:30, 85%, 25m ramp, weekdays 0x3E)
            f_wake = fr.xor_frame(bytes([0xAA, 0x12, 1, 85, 6, 30, 0x3E, 25]))
            client.push_state(2, base64.b64encode(f_wake).decode())
            self.assertEqual(
                lamp.state.wake,
                {"enabled": True, "final_brightness": 85, "hour": 6, "minute": 30, "repeat_mask": 0x3E, "ramp_minutes": 25},
            )

            # Push AA 11 (Sleep Fade ON, 60% start, 45m duration, 20m remaining)
            f_sleep = fr.xor_frame(bytes([0xAA, 0x11, 1, 60, 45, 20]))
            client.push_state(2, base64.b64encode(f_sleep).decode())
            self.assertEqual(
                lamp.state.sleep,
                {"enabled": True, "start_brightness": 60, "duration_minutes": 45, "remaining_minutes": 20},
            )

            # Push AA A5 group 3 (slots 6 and 7 -> Lyra top indices 1 and 0!)
            # Layout: AA A5 <group> <b_s6> <r_s6> <g_s6> <b_s6> <b_s7> <r_s7> <g_s7> <b_s7> ...
            f_seg3 = fr.xor_frame(bytes([0xAA, 0xA5, 3, 70, 10, 20, 30, 95, 255, 100, 50]))
            client.push_state(2, base64.b64encode(f_seg3).decode())
            self.assertEqual(lamp.state.segments[0].rgb, (255, 100, 50))
            self.assertEqual(lamp.state.segments[0].brightness, 95)
            self.assertEqual(lamp.state.segments[1].rgb, (10, 20, 30))
            self.assertEqual(lamp.state.segments[1].brightness, 70)

            # Push comma-separated multi-frame `pt_reply` (exact format emitted by `format_pt_reply_b64` in C++)
            f_grad_off = fr.xor_frame(bytes([0xAA, 0xA3, 0]))
            f_eye_off = fr.xor_frame(bytes([0xAA, 0xBA, 0x01, 0, 90, 80, 70]))
            combo = f"{base64.b64encode(f_grad_off).decode()},{base64.b64encode(f_eye_off).decode()}"
            client.push_state(2, combo)
            self.assertIs(lamp.state.gradient, False)
            self.assertEqual(lamp.state.eye_protection, {"enabled": False, "r": 90, "g": 80, "b": 70})

            # In Kelvin white mode, zeroed AA A5 RGB slots clear stale RGB overrides
            lamp.state.kelvin = 3000
            f_seg3_zero = fr.xor_frame(bytes([0xAA, 0xA5, 3, 50, 0, 0, 0, 80, 0, 0, 0]))
            client.push_state(2, base64.b64encode(f_seg3_zero).decode())
            self.assertIsNone(lamp.state.segments[0].rgb)
            self.assertIsNone(lamp.state.segments[1].rgb)

            # sync_hardware queues all 7 read-only AA queries on H6072
            client.calls.clear()
            await lamp.async_sync_hardware()
            await lamp.drain(2.0)
            sent_frames = [
                base64.b64decode(cmd)
                for svc, data in client.calls
                if svc == "lamp_pt_real"
                for cmd in data["commands"]
            ]
            heads = [f[:3] for f in sent_frames]
            self.assertIn(bytes([0xAA, 0xA3, 0]), heads)
            self.assertIn(bytes([0xAA, 0xBA, 1]), heads)
            self.assertIn(bytes([0xAA, 0x11, 0]), heads)
            self.assertIn(bytes([0xAA, 0x12, 0]), heads)
            self.assertIn(bytes([0xAA, 0xA5, 1]), heads)
            self.assertIn(bytes([0xAA, 0xA5, 2]), heads)
            self.assertIn(bytes([0xAA, 0xA5, 3]), heads)
        finally:
            await lamp.async_stop()

    async def test_setters_and_model_validation(self) -> None:
        lamp, client = await self._make_esphome_h6072()
        try:
            client.calls.clear()
            await lamp.async_set_eye_protection(True, r=100, g=80, b=50)
            await lamp.async_set_wake(True, hour=7, minute=15, final_brightness=90, ramp_minutes=30, repeat_mask=0x7F)
            await lamp.async_set_sleep(True, start_brightness=45, duration_minutes=20)
            await lamp.drain(2.0)
            self.assertEqual(len(client.calls), 3)
            self.assertEqual(lamp.state.eye_protection, {"enabled": True, "r": 100, "g": 80, "b": 50})
            self.assertEqual(lamp.state.wake["hour"], 7)
            self.assertEqual(lamp.state.sleep["duration_minutes"], 20)
        finally:
            await lamp.async_stop()

        # H60B0 rejects Eye Protection and LAN-mode rejects sync_hardware
        lamp_b0, _fake = await self.make("H60B0")
        with self.assertRaises(ServiceValidationError):
            await lamp_b0.async_set_eye_protection(True)
        with self.assertRaises(ServiceValidationError):
            await lamp_b0.async_sync_hardware()
        await lamp_b0.async_set_wake(True, hour=6, minute=0, final_brightness=100, ramp_minutes=30, repeat_mask=0x7F)
        await lamp_b0.async_set_sleep(True, start_brightness=40, duration_minutes=30)
        await lamp_b0.drain(2.0)
        self.assertTrue(lamp_b0.state.wake["enabled"])
        self.assertTrue(lamp_b0.state.sleep["enabled"])
