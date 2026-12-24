"""Tests for the 132-LED + Dual-White Live Animation Engine and its integration across
LibreveeLamp, LooksStore, LampPreview, AI Look Builder, Palettes, Effects, and WS API."""

from __future__ import annotations

import asyncio
import base64
from datetime import date
from dataclasses import replace
import json
import math
from typing import Any
from unittest.mock import MagicMock, patch
import unittest

from homeassistant.exceptions import HomeAssistantError

from custom_components.librevee.ai import DATA_KEY as AI_KEY, AiManager, engine, prompts
from custom_components.librevee.ai.engine import Context
from custom_components.librevee.ai.providers import AiSettings
from custom_components.librevee.ai.render import render, spec_to_stream_spec
from custom_components.librevee.ai.spec import (
    HD_ONLY_MOTIONS,
    llm_schema,
    spec_from_model,
    validate_spec,
)
from custom_components.librevee.effects import codec as c
from custom_components.librevee.effects import ws_api as fx_ws
from custom_components.librevee.looks import KIND_DIY, LooksStore
from custom_components.librevee.palettes import DATA_KEY as PAL_KEY, PaletteManager
from custom_components.librevee.palettes import ws_api as pal_ws
from custom_components.librevee.scenes import Scene
from custom_components.librevee.stream_engine import (
    HD_MOTIONS,
    WHITE_CH_CAP,
    StreamSpec,
    h60b0_controller_limits,
    h6072_controller_limits,
    normalize_stream_spec,
    render_h60b0_stream_frame,
    render_stream_frame,
    render_stream_preview_frames,
)

from custom_components.librevee.const import (
    CONF_ESPHOME_NOISE_PSK,
    CONF_ESPHOME_PORT,
    CONF_TRANSPORT,
    CONF_UDP_STREAM,
    TRANSPORT_ESPHOME,
)
from custom_components.librevee.lamp import LibreveeLamp
from .fake_http import use_plain_session
from .test_ai_api import FakeOpenAI, chat
from .test_esphome_lamp_transport import DEVICE_ID, VALID_PSK
from .test_lamp_patch2 import _Patch2ApiClient, _Patch2Reconnect
from .test_lamp_platform import PlatformTestCase
from .ws_call import call_ws, error_code, result

ENTITY = "light.test_lamp"
CTX = Context(daypart="evening", night=False, season="autumn", today=date(2026, 10, 20))


class PureStreamRendererTest(unittest.TestCase):
    def test_normalize_stops_colors_and_errors(self) -> None:
        # Shorthand `colors` with hex & rgb triples
        s = normalize_stream_spec(
            {"colors": ["#ff0000", [0, 255, 0], "#0000ff"], "motion": "aurora", "speed": 200, "warm_white": 150}
        )
        self.assertEqual(len(s.stops), 3)
        self.assertEqual([st.pos for st in s.stops], [0.0, 0.5, 1.0])
        self.assertEqual(s.stops[0].color, (255, 0, 0))
        self.assertEqual(s.stops[2].color, (0, 0, 255))
        self.assertEqual(s.motion, "aurora")
        self.assertEqual(s.speed, 100)
        self.assertEqual(s.warm_white, 100)
        self.assertEqual(s.brightness, 100)

        # Unsorted stops get sorted and clamped
        s2 = normalize_stream_spec(
            {
                "stops": [
                    {"pos": 1.4, "color": [300, -5, 10]},
                    {"pos": -0.2, "color": [10, 20, 30]},
                    {"pos": 0.3, "hex": "#112233"},
                ],
                "motion": "none",
                "smooth": False,
                "brightness": 0,
            }
        )
        self.assertEqual([st.pos for st in s2.stops], [0.0, 0.3, 1.0])
        self.assertEqual(s2.stops[0].color, (10, 20, 30))
        self.assertEqual(s2.stops[2].color, (255, 0, 10))
        self.assertEqual(s2.motion, "still")
        self.assertFalse(s2.smooth)
        self.assertEqual(s2.brightness, 1)

        # Round-trip as_dict
        self.assertEqual(normalize_stream_spec(s2.as_dict()), s2)

        # >16 stops downsampled to 16 preserving endpoints
        many = [{"pos": i / 24, "color": [i * 10, 0, 255 - i * 10]} for i in range(25)]
        s3 = normalize_stream_spec({"stops": many})
        self.assertEqual(len(s3.stops), 16)
        self.assertEqual(s3.stops[0].pos, 0.0)
        self.assertEqual(s3.stops[-1].pos, 1.0)

        # Invalid specs raise ValueError
        for bad in (
            {},
            {"stops": []},
            {"colors": ["not-a-color"]},
            {"colors": ["#ff0000"], "motion": "nonexistent"},
        ):
            with self.assertRaises(ValueError):
                normalize_stream_spec(bad)

    def test_all_12_hd_motions_render_valid_frames(self) -> None:
        self.assertEqual(len(HD_MOTIONS), 12)
        for motion in HD_MOTIONS:
            spec = normalize_stream_spec(
                {
                    "stops": [
                        {"pos": 0.0, "color": [255, 40, 10]},
                        {"pos": 0.5, "color": [20, 220, 140]},
                        {"pos": 1.0, "color": [40, 80, 255]},
                    ],
                    "motion": motion,
                    "speed": 65,
                    "warm_white": 40,
                    "cold_white": 20,
                    "brightness": 80,
                }
            )
            for t_s in (0.0, 0.5, 2.35):
                rgb, ww, cw = render_stream_frame(
                    spec, t_s, mic_level=160, mic_peak=210, mic_beat=(t_s > 1.0)
                )
                self.assertEqual(len(rgb), 132 * 3, motion)
                self.assertTrue(0 <= ww <= WHITE_CH_CAP, (motion, ww))
                self.assertTrue(0 <= cw <= WHITE_CH_CAP, (motion, cw))
                self.assertTrue(any(b > 0 for b in rgb), (motion, t_s))

            # Animated modes produce changing frames over time
            if motion != "still":
                f0, _, _ = render_stream_frame(spec, 0.0, mic_level=40, mic_peak=60, mic_beat=False)
                f1, _, _ = render_stream_frame(spec, 0.9, mic_level=210, mic_peak=240, mic_beat=True)
                self.assertNotEqual(f0, f1, motion)

    def test_brightness_scales_both_rgb_and_white_proportionally(self) -> None:
        full = normalize_stream_spec(
            {"colors": [[20, 10, 5]], "motion": "still", "warm_white": 40, "cold_white": 20, "brightness": 100}
        )
        half = full.with_brightness(50)
        rgb_full, ww_full, cw_full = render_stream_frame(full, 0.0)
        rgb_half, ww_half, cw_half = render_stream_frame(half, 0.0)
        self.assertEqual(tuple(rgb_full[:3]), (20, 10, 5))
        self.assertEqual(tuple(rgb_half[:3]), (10, 5, 3))
        self.assertEqual(ww_full, round(WHITE_CH_CAP * 0.4))
        self.assertEqual(cw_full, round(WHITE_CH_CAP * 0.2))
        self.assertEqual(ww_half, round(ww_full * 0.5))
        self.assertEqual(cw_half, round(cw_full * 0.5))

    def test_h6072_brightness_is_linear_below_the_controller_caps(self) -> None:
        for colour, full_px in (((255, 255, 255), 163), ((255, 0, 0), 255), ((128, 128, 128), 128)):
            spec = normalize_stream_spec({"colors": [list(colour)], "motion": "still"})
            ref = render_stream_frame(spec, 0.0)[0][0]
            self.assertEqual(ref, full_px)  # 100% is the controller's own per-pixel cap (490 / 3 = 163)
            levels = [render_stream_frame(spec.with_brightness(p), 0.0)[0][0] for p in range(10, 101, 10)]
            self.assertEqual(levels, sorted(set(levels)), colour)  # strictly rising: no dead slider range
            for p, v in zip(range(10, 101, 10), levels):
                self.assertEqual(v, int(ref * p / 100 + 0.5), (colour, p))
        warm = normalize_stream_spec({"colors": [[0, 0, 0]], "motion": "still", "warm_white": 100})
        self.assertEqual(render_stream_frame(warm, 0.0)[1], WHITE_CH_CAP)
        self.assertEqual(render_stream_frame(warm.with_brightness(50), 0.0)[1], round(WHITE_CH_CAP / 2))

    def test_h60b0_brightness_is_linear_below_the_controller_caps(self) -> None:
        # Ring pixel cap 150 (50 per channel for white), ripple cap 204 (68 per channel for white).
        for colour, ring_px, rip_px in (((255, 255, 255), 50, 68), ((255, 0, 0), 150, 204), ((128, 128, 128), 50, 68)):
            spec = normalize_stream_spec({"colors": [list(colour)], "motion": "still", "ripple_color": list(colour)})
            ring, rip, *_ = render_h60b0_stream_frame(spec, 0.0)
            self.assertEqual((ring[0], rip[0]), (ring_px, rip_px), colour)
            ring_levels, rip_levels = [], []
            for p in range(10, 101, 10):
                ring_p, rip_p, *_ = render_h60b0_stream_frame(spec.with_brightness(p), 0.0)
                ring_levels.append(ring_p[0])
                rip_levels.append(rip_p[0])
                self.assertEqual(ring_p[0], int(ring_px * p / 100 + 0.5), (colour, p))
                self.assertEqual(rip_p[0], int(rip_px * p / 100 + 0.5), (colour, p))
            self.assertEqual(ring_levels, sorted(ring_levels))
            self.assertGreater(ring_levels[-1], ring_levels[0])
            self.assertGreater(rip_levels[-1], rip_levels[0])
            self.assertGreater(ring_levels[8], ring_levels[4])  # 90% is brighter than 50%

    def test_controller_limits_match_the_firmware_formulas(self) -> None:
        # H6072: white pair 2399+2399 -> 1559 each; grey 163 per channel; PSU 2045/1024 scale.
        px, ww, cw = h6072_controller_limits(bytes([255] * 396), 2399, 2399)
        self.assertEqual((px[0], ww, cw), (81, 780, 780))
        # H60B0: ring 1200 + ripple 204 fill the PSU exactly; a bottom white pair then scales everything.
        ring, rip, rww, rcw, bww, bcw = h60b0_controller_limits(bytes([255] * 24), (255, 255, 255), 0, 0, 0, 0)
        self.assertEqual((ring[0], rip, bww), (50, (68, 68, 68), 0))
        ring, rip, _, _, bww, _ = h60b0_controller_limits(bytes([255] * 24), (255, 255, 255), 0, 0, 255, 0)
        self.assertEqual((ring[0], rip, bww), (33, (45, 45, 45), 170))
        ring, rip, _, _, bww, _ = h60b0_controller_limits(bytes([255] * 24), (255, 255, 255), 0, 0, 255, 0, 150)
        self.assertEqual((ring[0], rip, bww), (50, (68, 68, 68), 255))  # E7 150% budget

    def test_lamp_frames_are_already_inside_the_controller_caps(self) -> None:
        for motion in HD_MOTIONS:
            for pct in (100, 63, 7):
                spec = normalize_stream_spec(
                    {
                        "stops": [{"pos": 0.0, "color": [255, 240, 10]}, {"pos": 1.0, "color": [255, 255, 255]}],
                        "motion": motion,
                        "warm_white": 60,
                        "cold_white": 50,
                        "ripple_warm_white": 60,
                        "ripple_cold_white": 40,
                        "brightness": pct,
                    }
                )
                for t_s in (0.0, 0.7, 3.1):
                    out = render_stream_frame(spec, t_s, mic_level=200, mic_peak=230, mic_beat=True)
                    self.assertEqual(h6072_controller_limits(*out), out, (motion, pct))
                    out60 = render_h60b0_stream_frame(spec, t_s, mic_level=200, mic_peak=230, mic_beat=True)
                    self.assertEqual(h60b0_controller_limits(*out60), out60, (motion, pct))

    def test_h6072_kelvin_white_look_matches_the_stock_mixer(self) -> None:
        from custom_components.librevee.ai.render import spec_to_stream_spec

        def white_spec(kelvin: int, motion: str = "none") -> dict[str, Any]:
            return {
                "palette": [{"kelvin": kelvin}],
                "parts": {
                    "body": {"on": True, "look": {"type": "white", "colors": [0]}, "motion": {"type": motion}},
                },
                "brightness_pct": 100,
            }

        # (kelvin, stock warm counts, stock cold counts) from docs/devices/h6072-light-controller.md
        for kelvin, warm, cold in ((2700, 2231, 312), (4000, 1919, 890), (5500, 1559, 1559), (6500, 1113, 1799)):
            spec = spec_to_stream_spec(white_spec(kelvin))
            rgb, ww, cw = render_stream_frame(spec, 0.0)
            self.assertFalse(any(rgb), kelvin)
            self.assertLessEqual(abs(ww - warm), 13, (kelvin, ww, warm))
            self.assertLessEqual(abs(cw - cold), 13, (kelvin, cw, cold))
        moving = spec_to_stream_spec(white_spec(4000, "chase"))
        self.assertTrue(any(render_stream_frame(moving, 1.0)[0]))  # motions that ride on RGB keep their RGB

    def test_heads_glide_instead_of_hopping(self) -> None:
        spec = normalize_stream_spec(
            {
                "stops": [
                    {"pos": 0.0, "color": [255, 0, 0]},
                    {"pos": 0.5, "color": [0, 255, 0]},
                    {"pos": 1.0, "color": [0, 0, 255]},
                ],
                "speed": 50,
            }
        )

        def max_step(render: Any, times: list[float]) -> int:
            worst, prev = 0, None
            for t_s in times:
                cur = render(t_s)
                if prev is not None:
                    worst = max(worst, max(abs(a - b) for a, b in zip(cur, prev)))
                prev = cur
            return worst

        around_h6072 = [1.9 + k * 0.001 for k in range(700)]  # covers the chase lap and the comet turn
        around_h60b0 = [k * 0.001 for k in range(2500)]
        for motion in ("chase", "comet"):
            s = replace(spec, motion=motion)
            step_a = max_step(lambda t: render_stream_frame(s, t, limits=False)[0], around_h6072)
            step_b = max_step(lambda t: render_h60b0_stream_frame(s, t, limits=False)[0], around_h60b0)
            # A hard-edged head moved 190-215 levels in one millisecond at this speed.
            self.assertLess(step_a, 25, f"H6072 {motion}")
            self.assertLess(step_b, 25, f"H60B0 {motion}")

    def test_smooth_vs_crisp_bands_and_sound_idle_vs_active(self) -> None:
        smooth = normalize_stream_spec({"colors": [[255, 0, 0], [0, 0, 255]], "smooth": True})
        bands = normalize_stream_spec({"colors": [[255, 0, 0], [0, 0, 255]], "smooth": False})
        rgb_s, _, _ = render_stream_frame(smooth, 0.0)
        rgb_b, _, _ = render_stream_frame(bands, 0.0)
        # Midpoint pixel 65: smooth is purple blend, bands is pure red
        self.assertGreater(rgb_s[65 * 3 + 2], 100)
        self.assertEqual(tuple(rgb_b[65 * 3 : 66 * 3]), (255, 0, 0))
        self.assertEqual(tuple(rgb_b[66 * 3 : 67 * 3]), (0, 0, 255))

        sound = normalize_stream_spec({"colors": [[0, 200, 255], [255, 40, 180]], "motion": "sound"})
        idle0, _, _ = render_stream_frame(sound, 0.0, mic_level=0, mic_peak=0, mic_beat=False)
        idle1, _, _ = render_stream_frame(sound, 1.5, mic_level=0, mic_peak=0, mic_beat=False)
        self.assertNotEqual(idle0, idle1)  # gentle idle breath even when silent
        loud, _, _ = render_stream_frame(sound, 0.0, mic_level=240, mic_peak=250, mic_beat=True)
        self.assertGreater(sum(loud), sum(idle0))

    def test_step_shows_the_requested_stop_colours_with_uneven_stops(self) -> None:
        stops = [
            {"pos": 0.0, "color": [255, 0, 0]},
            {"pos": 0.8, "color": [0, 255, 0]},
            {"pos": 1.0, "color": [0, 0, 255]},
        ]
        want = {(255, 0, 0), (0, 255, 0), (0, 0, 255)}
        for smooth in (True, False):
            spec = normalize_stream_spec({"stops": stops, "motion": "step", "smooth": smooth})
            seen_6072: set[tuple[int, int, int]] = set()
            seen_60b0: set[tuple[int, int, int]] = set()
            for k in range(30):
                rgb, _, _ = render_stream_frame(spec, k * 0.1, limits=False)
                seen_6072 |= {tuple(rgb[i : i + 3]) for i in range(0, len(rgb), 3)}
                ring = render_h60b0_stream_frame(spec, k * 0.1, limits=False)[0]
                seen_60b0 |= {tuple(ring[i : i + 3]) for i in range(0, len(ring), 3)}
            self.assertEqual(seen_6072, want, f"H6072 smooth={smooth}")
            self.assertEqual(seen_60b0, want, f"H60B0 smooth={smooth}")

    def test_palette_rotate_keeps_the_gradient_ramp(self) -> None:
        from custom_components.librevee.palettes.layout import palette_to_stream_spec

        stops = [(0.0, (255, 0, 0)), (1.0, (0, 0, 255))]
        spec = palette_to_stream_spec(stops, gradient=True, rotate=2)
        rgb, _, _ = render_stream_frame(spec, 0.0, limits=False)
        # The ramp still passes through blends (not two solid blocks) and the palette's ends meet once.
        blends = {tuple(rgb[i : i + 3]) for i in range(0, len(rgb), 3) if rgb[i] > 40 and rgb[i + 2] > 40}
        self.assertGreater(len(blends), 20)
        seams = [i for i in range(1, 132) if abs(rgb[i * 3] - rgb[(i - 1) * 3]) > 150]
        self.assertEqual(len(seams), 1)

    def test_preview_frames_shape(self) -> None:
        still = normalize_stream_spec({"colors": ["#ff0000", "#0000ff"], "motion": "still", "warm_white": 25})
        p_still = render_stream_preview_frames(still, num_pixels=24)
        self.assertEqual(p_still["fps"], 20)
        self.assertEqual(p_still["loop_ms"], 0)
        self.assertEqual(len(p_still["frames"]), 1)
        self.assertEqual(len(p_still["frames"][0]), 24)
        self.assertFalse(p_still["approximate"])
        self.assertEqual(p_still["white_blend"], {"warm": 25, "cold": 0})

        anim = normalize_stream_spec({"colors": ["#ff0000", "#00ff00"], "motion": "comet", "cold_white": 30})
        p_anim = render_stream_preview_frames(anim, num_pixels=24)
        self.assertGreater(len(p_anim["frames"]), 10)
        self.assertGreater(p_anim["loop_ms"], 0)
        self.assertEqual(p_anim["white_blend"], {"warm": 0, "cold": 30})


class StreamIntegrationTest(PlatformTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.clients: list[_Patch2ApiClient] = []
        self.reconnects: list[_Patch2Reconnect] = []
        self.ai = AiManager(self.hass)
        self.hass.data[AI_KEY] = self.ai
        self.palettes = PaletteManager(self.hass)
        self.hass.data[PAL_KEY] = self.palettes

    async def _make_esphome_lamp(
        self,
        *,
        include_patch2_entities: bool = True,
        initial_patched: bool = True,
        load_ha_platforms: bool = True,
    ) -> tuple[LibreveeLamp, _Patch2ApiClient, _Patch2Reconnect]:
        looks = LooksStore(self.hass)
        await looks.async_load()

        def client_factory(*args: Any, **kwargs: Any) -> _Patch2ApiClient:
            cli = _Patch2ApiClient(
                *args,
                include_patch2_entities=include_patch2_entities,
                **kwargs,
            )
            self.clients.append(cli)
            return cli

        def reconnect_factory(**kwargs: Any) -> _Patch2Reconnect:
            rec = _Patch2Reconnect(initial_patched=initial_patched, **kwargs)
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

    async def test_runner_live_swap_brightness_handback_and_hw_power_off(self) -> None:
        lamp, client, _ = await self._make_esphome_lamp()
        try:
            self.assertTrue(lamp.supports_hd_stream)
            # Initially no active_stream
            attrs = self.hass.states.get(ENTITY).attributes
            self.assertIn("active_stream", attrs)
            self.assertIsNone(attrs["active_stream"])

            # Start aurora stream
            spec1 = {"colors": ["#10e090", "#4060ff"], "motion": "aurora", "speed": 60, "warm_white": 20, "brightness": 80}
            await lamp.async_start_stream_effect(spec1, name="Northern Lights")
            self.assertTrue(lamp.stream_runner.active)
            self.assertEqual(lamp.state.active, {"kind": "stream", "name": "Northern Lights"})
            self.assertEqual(lamp.state.brightness, 80)
            self.assertIsNotNone(lamp.state.active_stream)
            await self.hass.async_block_till_done()
            attrs = self.hass.states.get(ENTITY).attributes
            self.assertEqual(attrs["active_stream"]["motion"], "aurora")
            self.assertEqual(attrs["active_stream"]["warm_white"], 20)
            stream_calls = [c for c in client.calls if c[0] == "lamp_stream_h6072"]
            self.assertGreaterEqual(len(stream_calls), 1)
            self.assertEqual(len(base64.b64decode(stream_calls[-1][1]["pixels_b64"])), 396)

            # Live swap in-place -> ZERO lamp_stream_stop flicker!
            client.calls.clear()
            spec2 = {"colors": ["#ff5500", "#ffaa00"], "motion": "embers", "speed": 50, "warm_white": 30, "brightness": 90}
            await lamp.async_start_stream_effect(spec2, name="Embers")
            self.assertTrue(lamp.stream_runner.active)
            self.assertFalse(any(name == "lamp_stream_stop" for name, _ in client.calls))
            self.assertEqual(lamp.state.active_stream["motion"], "embers")
            self.assertEqual(lamp.state.brightness, 90)

            # Brightness change scales in-place WITHOUT stopping the stream!
            client.calls.clear()
            await lamp.async_set_brightness(40)
            self.assertTrue(lamp.stream_runner.active)
            self.assertEqual(lamp.state.brightness, 40)
            self.assertEqual(lamp.state.active_stream["brightness"], 40)
            self.assertFalse(any(name == "lamp_stream_stop" for name, _ in client.calls))
            self.assertFalse(any(name == "lamp_brightness" for name, _ in client.calls))
            # Next frame has scaled ww (~30% * 40% * 2399 = 288)
            latest = [p for name, p in client.calls if name == "lamp_stream_h6072"][-1]
            self.assertAlmostEqual(latest["ww"], round(0.30 * 0.40 * WHITE_CH_CAP), delta=3)

            # async_set_rgb hands back cleanly (stops stream first)
            client.calls.clear()
            await lamp.async_set_rgb((0, 255, 0))
            self.assertFalse(lamp.stream_runner.active)
            self.assertIsNone(lamp.state.active_stream)
            self.assertTrue(any(name == "lamp_stream_stop" for name, _ in client.calls))

            # Start again -> async_apply_scene stops stream cleanly
            lamp.catalogue.scenes = [
                Scene(
                    name="Red",
                    category="c",
                    code=21,
                    param=base64.b64encode(c.encode_block([c.make_effect([(255, 0, 0)])])).decode(),
                )
            ]
            lamp.catalogue._by_name = {"Red": lamp.catalogue.scenes[0]}
            await lamp.async_start_stream_effect(spec1, name="Aurora")
            client.calls.clear()
            await lamp.async_apply_scene("Red")
            self.assertFalse(lamp.stream_runner.active)
            self.assertIsNone(lamp.state.active_stream)
            self.assertTrue(any(name == "lamp_stream_stop" for name, _ in client.calls))

            # Start again -> async_turn_off stops stream BEFORE power off
            await lamp.async_start_stream_effect(spec1, name="Aurora")
            client.calls.clear()
            await lamp.async_turn_off()
            self.assertFalse(lamp.stream_runner.active)
            self.assertIsNone(lamp.state.active_stream)
            self.assertIs(lamp.state.power, False)
            self.assertTrue(any(name == "lamp_stream_stop" for name, _ in client.calls))

            # Hardware power OFF (physical button / RF remote) stops stream cleanly!
            await lamp.async_turn_on()
            await lamp.async_start_stream_effect(spec1, name="Aurora")
            lamp._last_power_on_at = None  # past turn-on grace period
            self.assertTrue(lamp.stream_runner.active)
            lamp._handle_status({"onOff": 0})
            await self.hass.async_block_till_done()
            self.assertFalse(lamp.stream_runner.active)
            self.assertIsNone(lamp.state.active_stream)
            self.assertIs(lamp.state.power, False)
        finally:
            await lamp.async_stop()

    async def test_startup_never_auto_starts_stream_and_stock_omits_attribute(self) -> None:
        # Stock unpatched ESPHome lamp omits `active_stream`
        stock_lamp, _, _ = await self._make_esphome_lamp(
            include_patch2_entities=False,
            initial_patched=False,
        )
        try:
            self.assertFalse(stock_lamp.supports_hd_stream)
            attrs = self.hass.states.get(ENTITY).attributes
            self.assertNotIn("active_stream", attrs)
        finally:
            await stock_lamp.async_stop()

        # Startup/reload with stale active_stream on disk NEVER sends stream frames
        from homeassistant.helpers.storage import Store

        disk_store: Store[dict[str, Any]] = Store(
            self.hass, 1, f"librevee.lamp_{DEVICE_ID.replace(':', '').lower()}"
        )
        await disk_store.async_save(
            {
                "power": True,
                "brightness": 80,
                "active": {"kind": "stream", "name": "Old"},
                "active_stream": {
                    "stops": [{"pos": 0.0, "color": [255, 0, 0]}],
                    "motion": "aurora",
                    "speed": 50,
                },
            }
        )
        restarted, client, _ = await self._make_esphome_lamp(load_ha_platforms=False)
        try:
            self.assertFalse(restarted.stream_runner.active)
            self.assertIsNone(restarted.state.active_stream)
            self.assertIsNone(restarted.state.active)
            self.assertFalse(any(name == "lamp_stream_h6072" for name, _ in client.calls))
        finally:
            await restarted.async_stop()

    async def test_handback_on_kelvin_segments_music_and_runner_disconnect(self) -> None:
        lamp, _client, reconnect = await self._make_esphome_lamp()
        spec = {"colors": ["#ff0044", "#00ccff"], "motion": "flow", "speed": 50}
        try:
            for action in (
                lambda: lamp.async_set_kelvin(3500),
                lambda: lamp.async_set_segments([0, 1], rgb=(10, 20, 30)),
                lambda: lamp.async_set_music(on=True),
                lambda: lamp.async_clear_effect(),
            ):
                await lamp.async_start_stream_effect(spec, name="Flow")
                self.assertTrue(lamp.stream_runner.active)
                await action()
                self.assertFalse(lamp.stream_runner.active)
                self.assertIsNone(lamp.state.active_stream)

            # A lamp that stays away ends the look; its own brightness is what counts again
            await lamp.async_set_brightness(80)
            with patch.multiple("custom_components.librevee.stream_engine", RESUME_WINDOW_S=0.1, RESUME_POLL_S=0.01):
                await lamp.async_start_stream_effect({**spec, "brightness": 30}, name="Flow")
                self.assertTrue(lamp.stream_runner.active)
                await reconnect.on_disconnect(False)
                await asyncio.sleep(0.3)
            self.assertFalse(lamp.stream_runner.active)
            self.assertIsNone(lamp.state.active_stream)
            self.assertEqual(lamp.state.brightness, 80)
        finally:
            await lamp.async_stop()

    def _report(self, client: Any, *, on: bool, brightness: int = 100) -> None:
        """What a lamp sends right after it connected: its own light, not the look streamed on top."""
        client.push_state(5, True)
        client.push_state(
            1,
            json.dumps(
                {
                    "onOff": int(on), "brightness": brightness, "r": 255, "g": 0, "b": 0, "kelvin": 0,
                    "mode": 15, "patched": 1, "patch_caps": 31, "num_pixels": 132,
                }
            ),
        )

    async def test_a_look_goes_on_after_a_short_dropout(self) -> None:
        lamp, client, reconnect = await self._make_esphome_lamp()
        try:
            with patch.multiple("custom_components.librevee.stream_engine", RESUME_WINDOW_S=5.0, RESUME_POLL_S=0.02):
                await lamp.async_start_stream_effect(
                    {"colors": ["#ff0044", "#00ccff"], "motion": "flow", "speed": 50, "brightness": 40}, name="Flow"
                )
                await reconnect.on_disconnect(False)
                await asyncio.sleep(0.1)
                self.assertTrue(lamp.stream_runner.active)  # waiting
                client.calls.clear()
                await reconnect.on_connect()
                self._report(client, on=True)
                await asyncio.sleep(0.3)
                self.assertGreater(sum(name == "lamp_stream_h6072" for name, _ in client.calls), 2)
                self.assertEqual(lamp.state.active["name"], "Flow")
                self.assertEqual(lamp.state.brightness, 40)  # the lamp's 100 is not what it shows

                # Back, but switched off meanwhile: it stays off.
                await reconnect.on_disconnect(False)
                await reconnect.on_connect()
                self._report(client, on=False)
                client.calls.clear()
                await asyncio.sleep(0.2)
                self.assertFalse(lamp.stream_runner.active)
                self.assertIs(lamp.state.power, False)
                self.assertFalse([name for name, _ in client.calls if name == "lamp_stream_h6072"])
        finally:
            await lamp.async_stop()

    async def test_the_brightness_of_a_look_stays_when_the_look_ends(self) -> None:
        lamp, client, _ = await self._make_esphome_lamp()
        look = {"colors": ["#ff0044", "#00ccff"], "motion": "flow", "speed": 50, "brightness": 40}

        def sent() -> list[tuple[str, Any]]:
            return [
                (name, args.get("brightness", args.get("on")))
                for name, args in client.calls
                if name in ("lamp_brightness", "lamp_colorwc", "lamp_turn")
            ]

        async def quiet() -> None:
            await lamp.drain()
            await asyncio.sleep(0.03)

        try:
            await lamp.async_set_brightness(100)
            await lamp.async_start_stream_effect(look, name="Dim")
            await quiet()
            client.calls.clear()
            await lamp.async_set_rgb((0, 255, 0))
            await quiet()
            self.assertEqual([name for name, _ in sent()], ["lamp_brightness", "lamp_colorwc"])
            self.assertEqual(lamp.state.brightness, 40)

            # The lamp is at 40 itself now: nothing to put right the second time.
            await lamp.async_start_stream_effect(look, name="Dim")
            await quiet()
            client.calls.clear()
            await lamp.async_stop_stream_effect()
            await quiet()
            self.assertEqual(sent(), [])

            # Switched off during a look at another level: the lamp gets that level when it comes on, not before.
            await lamp.async_start_stream_effect({**look, "brightness": 70}, name="Brighter")
            await quiet()
            client.calls.clear()
            await lamp.async_turn_off()
            await quiet()
            self.assertEqual([name for name, _ in sent()], ["lamp_turn"])
            client.calls.clear()
            await lamp.async_turn_on()
            await quiet()
            self.assertEqual([name for name, _ in sent()], ["lamp_turn", "lamp_brightness"])
        finally:
            await lamp.async_stop()

    async def test_two_quick_previews_go_back_to_what_was_there_before_both(self) -> None:
        lamp, _client, _ = await self._make_esphome_lamp()
        try:
            await lamp.async_set_rgb((10, 200, 30))
            before = lamp.state.as_dict()

            def play(colour: str, delay: float) -> Any:
                async def run() -> None:
                    await asyncio.sleep(delay)  # a slow link: the second tap comes before the first is through
                    await lamp.async_start_stream_effect({"colors": [colour], "motion": "still"}, name=colour)

                return run

            (first, _), (second, _) = await asyncio.gather(
                lamp.preview.async_start("one", play("#ff0000", 0.05), 20),
                lamp.preview.async_start("two", play("#0000ff", 0.0), 20),
            )
            self.assertEqual(lamp.state.active["name"], "#0000ff")
            self.assertFalse(await lamp.preview.async_stop(first))  # the timer of a replaced preview
            self.assertTrue(lamp.preview.active)
            self.assertTrue(await lamp.preview.async_stop(second))
            self.assertEqual(lamp.state.as_dict(), before)
        finally:
            await lamp.async_stop()

    async def test_preview_snapshot_and_revert_with_streams(self) -> None:
        timers: list[tuple[float, Any, MagicMock]] = []

        def later(_hass, delay, action):
            cancel = MagicMock()
            timers.append((delay, action, cancel))
            return cancel

        with patch("custom_components.librevee.preview.async_call_later", later):
            lamp, client, _ = await self._make_esphome_lamp()
            try:
                # 1) Preview a stream over stock solid colour -> reverts to stock & stops stream
                await lamp.async_set_rgb((10, 200, 30))
                before = lamp.state.as_dict()
                res = result(
                    await call_ws(
                        self.hass,
                        fx_ws.ws_preview_start,
                        type="librevee/preview/start",
                        entity_id=ENTITY,
                        item={
                            "type": "stream",
                            "name": "Temp Comet",
                            "spec": {"colors": ["#ff0000", "#ffff00"], "motion": "comet", "speed": 70},
                        },
                    )
                )
                self.assertTrue(res["preview_id"])
                self.assertTrue(lamp.stream_runner.active)
                self.assertEqual(lamp.state.active_stream["motion"], "comet")

                await call_ws(
                    self.hass,
                    fx_ws.ws_preview_stop,
                    type="librevee/preview/stop",
                    entity_id=ENTITY,
                    preview_id=res["preview_id"],
                )
                self.assertFalse(lamp.stream_runner.active)
                self.assertIsNone(lamp.state.active_stream)
                self.assertEqual(lamp.state.as_dict(), before)

                # 2) Preview a scene over an active stream -> reverts back to the original stream!
                lamp.catalogue.scenes = [
                    Scene(
                        name="Blue",
                        category="c",
                        code=22,
                        param=base64.b64encode(c.encode_block([c.make_effect([(0, 0, 255)])])).decode(),
                    )
                ]
                lamp.catalogue._by_name = {"Blue": lamp.catalogue.scenes[0]}
                orig_spec = {"colors": ["#22cc88", "#6644ff"], "motion": "aurora", "speed": 45, "warm_white": 15}
                await lamp.async_start_stream_effect(orig_spec, name="My Aurora")
                before_stream = lamp.state.as_dict()
                res2 = result(
                    await call_ws(
                        self.hass,
                        fx_ws.ws_preview_start,
                        type="librevee/preview/start",
                        entity_id=ENTITY,
                        item={"type": "scene", "name": "Blue"},
                    )
                )
                self.assertFalse(lamp.stream_runner.active)
                self.assertEqual(lamp.state.active, {"kind": "scene", "name": "Blue"})

                await call_ws(
                    self.hass,
                    fx_ws.ws_preview_stop,
                    type="librevee/preview/stop",
                    entity_id=ENTITY,
                    preview_id=res2["preview_id"],
                )
                self.assertTrue(lamp.stream_runner.active)
                self.assertEqual(lamp.state.active_stream["motion"], "aurora")
                self.assertEqual(lamp.state.as_dict(), before_stream)
            finally:
                await lamp.async_stop()

    async def test_looks_store_stream_persistence_replay_rename_delete_and_compat(self) -> None:
        # Backward compatibility: load legacy storage dict without "streams" key
        store = LooksStore(self.hass)
        await store._store.async_save({"looks": {DEVICE_ID: {"snapshot": {"Old": ["330464" + "00" * 16 + "57"]}}}})
        await store.async_load()
        self.assertEqual(store.names(DEVICE_ID, "snapshot"), ["Old"])
        self.assertIsNone(store.stream(DEVICE_ID, "Old"))

        lamp, _client, _ = await self._make_esphome_lamp()
        try:
            spec = {"colors": ["#ff2200", "#ffaa00", "#0088ff"], "motion": "rain", "speed": 55, "warm_white": 10}
            await lamp.async_start_stream_effect(spec, name="Storm")
            await lamp.async_save_current_look("Rainy Night", kind=KIND_DIY)

            # Both fallback frames and full StreamSpec are persisted
            self.assertIn("Rainy Night", lamp.looks.names(lamp.device_id, KIND_DIY))
            saved_spec = lamp.looks.stream(lamp.device_id, "Rainy Night")
            self.assertIsNotNone(saved_spec)
            self.assertEqual(saved_spec["motion"], "rain")
            self.assertTrue(lamp.looks.frames(lamp.device_id, KIND_DIY, "Rainy Night"))

            # Stop stream, then replay saved DIY look -> restarts 132-LED stream with active_look kind="diy"
            await lamp.async_stop_stream_effect()
            self.assertFalse(lamp.stream_runner.active)
            await lamp.async_play_look(KIND_DIY, "Rainy Night")
            self.assertTrue(lamp.stream_runner.active)
            self.assertEqual(lamp.state.active, {"kind": KIND_DIY, "name": "Rainy Night"})
            self.assertEqual(lamp.state.active_stream["motion"], "rain")

            # Rename syncs streams
            await lamp.async_rename_look("Rainy Night", "Midnight Rain", KIND_DIY)
            self.assertIsNone(lamp.looks.stream(lamp.device_id, "Rainy Night"))
            self.assertEqual(lamp.looks.stream(lamp.device_id, "Midnight Rain")["motion"], "rain")

            # Reload into a fresh LooksStore from disk preserves streams
            reloaded = LooksStore(self.hass)
            await reloaded.async_load()
            self.assertEqual(reloaded.stream(lamp.device_id, "Midnight Rain")["motion"], "rain")

            # Delete syncs streams
            await lamp.async_delete_look("Midnight Rain", KIND_DIY)
            self.assertIsNone(lamp.looks.stream(lamp.device_id, "Midnight Rain"))
        finally:
            await lamp.async_stop()

    async def test_a_look_with_the_ring_off_does_not_stream_colour_to_the_ring(self) -> None:
        raw = {
            "palette": ["#ff0000", "#0000ff"],
            "parts": {
                "body": {"on": False, "look": {"type": "gradient", "colors": [0, 1]}, "motion": {"type": "twinkle"}},
                "projector": {"on": True, "look": {"type": "solid", "colors": [1]}},
                "base": {"on": True, "look": {"type": "white", "colors": [0]}},
            },
        }
        stream = spec_to_stream_spec(validate_spec(raw, "H60B0", hd=True)[0], is_h60b0=True)
        ring, ripple, _rww, _rcw, bottom_warm, bottom_cold = render_h60b0_stream_frame(stream, 0.7)
        self.assertEqual(set(ring), {0})
        self.assertGreater(ripple[2], 0)
        self.assertGreater(bottom_warm + bottom_cold, 0)

        lamp, _client, _ = await self._make_esphome_lamp()
        try:
            raw = {
                "palette": ["#ff0000", "#0000ff"],
                "parts": {"body": {"on": True, "look": {"type": "gradient", "colors": [0, 1]}}},
                "stops": [{"pos": 0.0, "color": [0, 0, 255]}, {"pos": 1.0, "color": [255, 0, 0]}],
            }
            colors = render(validate_spec(raw, lamp.sku, hd=True)[0], lamp).preview["body"]["colors"]
            self.assertEqual((colors[0], colors[-1]), ([0, 0, 255], [255, 0, 0]))
        finally:
            await lamp.async_stop()

    async def test_ai_hd_prompts_specs_engine_render_and_stock_unchanged(self) -> None:
        # Prompts & schemas differ cleanly between hd=True and hd=False
        stock_prompt = prompts.system_prompt("H6072", hd=False)
        hd_prompt = prompts.system_prompt("H6072", hd=True)
        self.assertNotIn("132", stock_prompt)
        self.assertIn("132", hd_prompt)
        self.assertIn("white_blend", hd_prompt)
        self.assertIn("aurora", hd_prompt)

        stock_schema = llm_schema(hd=False)
        hd_schema = llm_schema(hd=True)
        self.assertNotIn("white_blend", stock_schema["properties"])
        self.assertIn("white_blend", hd_schema["properties"])
        self.assertIn("stops", hd_schema["properties"])
        for m in HD_ONLY_MOTIONS:
            self.assertNotIn(m, stock_schema["properties"]["motion"]["enum"])
            self.assertIn(m, hd_schema["properties"]["motion"]["enum"])

        # validate_spec: hd=True preserves HD motion + white_blend; hd=False clamps/strips
        hd_raw = {
            "name": "Aurora Night",
            "reason": "Northern lights.",
            "palette": ["#18d88a", "#7b3fe4"],
            "layout": "gradient",
            "energy": "calm",
            "motion": "aurora",
            "brightness_pct": 60,
            "white_blend": {"warm_white": 20, "cold_white": 50},
            "stops": [{"pos": 0.0, "color": [24, 216, 138]}, {"pos": 1.0, "color": [123, 63, 228]}],
            "smooth": True,
        }
        spec_hd, rep_hd = spec_from_model(hd_raw, "H6072", hd=True, night=True)
        self.assertEqual(spec_hd["parts"]["body"]["motion"]["type"], "aurora")
        self.assertEqual(spec_hd["white_blend"], {"warm_white": 20, "cold_white": 20})  # night clamped cold white
        self.assertIn("white_blend", rep_hd["clamped"])
        self.assertEqual(len(spec_hd["stops"]), 2)

        spec_stock, rep_stock = validate_spec(spec_hd, "H60B0", hd=False)
        self.assertEqual(spec_stock["parts"]["body"]["motion"]["type"], "none")
        self.assertNotIn("white_blend", spec_stock)
        self.assertTrue(any("aurora" in a for a in rep_stock["approximated"]))

        # Engine HD rules pick embers + warm_white for fireplace prompt
        fp_hd = engine.generate(sku="H6072", ctx=CTX, seed=7, mode="prompt", prompt="cosy fireplace", hd=True)
        self.assertEqual(fp_hd["parts"]["body"]["motion"]["type"], "embers")
        self.assertGreater(fp_hd["white_blend"]["warm_white"], 0)
        streamed = spec_to_stream_spec(validate_spec(fp_hd, "H6072", hd=True)[0])
        self.assertGreaterEqual(len(streamed.stops), 3)

        fp_stock = engine.generate(sku="H6072", ctx=CTX, seed=7, mode="prompt", prompt="cosy fireplace", hd=False)
        self.assertNotIn("white_blend", fp_stock)
        self.assertEqual(fp_stock["parts"]["body"]["motion"]["type"], "none")

        # End-to-end AiManager with patched H6072 vs stock H60B0
        fake_ai = FakeOpenAI()
        await fake_ai.server.start_server()
        self.addAsyncCleanup(fake_ai.server.close)
        await use_plain_session(self)
        self.ai.configure(AiSettings(kind="openai", base_url=fake_ai.base, model="small", timeout=5))
        fake_ai.script = [chat(hd_raw)]

        patched_lamp, _, _ = await self._make_esphome_lamp()
        try:
            res = await self.ai.async_generate(
                {ENTITY: patched_lamp},
                {"mode": "prompt", "prompt": "northern lights", "apply": True, "seed": 42},
            )
            self.assertEqual(res["source"], "ai")
            self.assertEqual(res["renders"][ENTITY]["engine"], "stream")
            self.assertEqual(res["renders"][ENTITY]["stream_spec"]["motion"], "aurora")
            self.assertTrue(patched_lamp.stream_runner.active)
            self.assertIn("132", fake_ai.requests[-1]["messages"][0]["content"])

            # Save AI spec on patched lamp stores both stream + fallback
            saved = await self.ai.async_save_spec(patched_lamp, "My Aurora", res["spec"], kind=KIND_DIY)
            self.assertTrue(saved["saved"])
            self.assertEqual(patched_lamp.looks.stream(patched_lamp.device_id, "My Aurora")["motion"], "aurora")

            # Revert stops the stream cleanly
            await self.ai.async_revert(res["undo_token"])
            self.assertFalse(patched_lamp.stream_runner.active)
        finally:
            await patched_lamp.async_stop()

        # Stock H60B0 stays static/native (unchanged)
        stock_b0, _ = await self.make("H60B0", device_id="AA:BB:CC:DD:EE:FF:00:33")
        res_b0 = await self.ai.async_generate(
            {"light.b0": stock_b0},
            {"mode": "surprise", "apply": False, "seed": 5},
        )
        self.assertEqual(res_b0["renders"]["light.b0"]["engine"], "static")
        self.assertNotIn("stream_spec", res_b0["renders"]["light.b0"])

    async def test_palettes_ws_and_stream_ws_commands_end_to_end(self) -> None:
        lamp, _client, _ = await self._make_esphome_lamp()
        try:
            # Palettes preserve >8 stops (up to 16) with true positions, HD motion & dual white
            stops_12 = [
                {"pos": round(i / 11, 3), "hex": f"#{i * 20:02x}{255 - i * 20:02x}{(i * 40) % 256:02x}"}
                for i in range(12)
            ]
            pal_res = result(
                await call_ws(
                    self.hass,
                    pal_ws.ws_apply,
                    type="librevee/palettes/apply",
                    entity_id=ENTITY,
                    stops=stops_12,
                    motion="prism",
                    speed=65,
                    warm_white=15,
                    cold_white=5,
                )
            )
            self.assertIn("stream_spec", pal_res)
            self.assertEqual(len(pal_res["stream_spec"]["stops"]), 12)
            self.assertEqual(pal_res["stream_spec"]["motion"], "prism")
            self.assertEqual(pal_res["stream_spec"]["warm_white"], 15)
            self.assertEqual(pal_res["stream_spec"]["cold_white"], 5)
            self.assertTrue(lamp.stream_runner.active)

            # librevee/effects/frames works for stream, active, patched palette, patched spec, saved stream look
            fx_stream = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_frames,
                    type="librevee/effects/frames",
                    entity_id=ENTITY,
                    item={
                        "type": "stream",
                        "spec": {"colors": ["#ff0000", "#00ff00"], "motion": "comet", "warm_white": 18},
                    },
                )
            )
            self.assertEqual(fx_stream["fps"], 20)
            self.assertFalse(fx_stream["approximate"])
            self.assertEqual(len(fx_stream["frames"][0]), 24)
            self.assertEqual(fx_stream["white_blend"], {"warm": 18, "cold": 0})

            fx_active = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_frames,
                    type="librevee/effects/frames",
                    entity_id=ENTITY,
                    item={"type": "active"},
                )
            )
            self.assertGreater(len(fx_active["frames"]), 1)
            self.assertEqual(fx_active["white_blend"], {"warm": 15, "cold": 5})

            fx_pal = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_frames,
                    type="librevee/effects/frames",
                    entity_id=ENTITY,
                    item={"type": "palette", "stops": stops_12, "motion": "aurora", "warm_white": 12},
                )
            )
            self.assertGreater(len(fx_pal["frames"]), 1)
            self.assertEqual(fx_pal["white_blend"], {"warm": 12, "cold": 0})

            fx_spec = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_frames,
                    type="librevee/effects/frames",
                    entity_id=ENTITY,
                    item={
                        "type": "spec",
                        "spec": {
                            "name": "Embers",
                            "palette": [{"hex": "#ff4400"}, {"hex": "#ffbb00"}],
                            "parts": {"body": {"on": True, "look": {"type": "gradient", "colors": [0, 1]}, "motion": {"type": "embers", "speed": 50}}},
                            "white_blend": {"warm_white": 25, "cold_white": 0},
                            "brightness_pct": 70,
                        },
                    },
                )
            )
            self.assertGreater(len(fx_spec["frames"]), 1)
            self.assertEqual(fx_spec["white_blend"], {"warm": 25, "cold": 0})

            # librevee/stream/apply
            apply_res = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_stream_apply,
                    type="librevee/stream/apply",
                    entity_id=ENTITY,
                    name="Studio Glow",
                    spec={"colors": ["#ff00aa", "#00ddff"], "motion": "flow", "speed": 75, "cold_white": 10},
                )
            )
            self.assertTrue(apply_res["applied"])
            self.assertEqual(apply_res["spec"]["motion"], "flow")
            self.assertEqual(lamp.state.active, {"kind": "stream", "name": "Studio Glow"})

            # librevee/stream/save
            save_res = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_stream_save,
                    type="librevee/stream/save",
                    entity_id=ENTITY,
                    name="Neon Flow",
                    spec=apply_res["spec"],
                )
            )
            self.assertTrue(save_res["saved"])
            self.assertEqual(save_res["name"], "Neon Flow")
            self.assertIn("Neon Flow", save_res["looks"][KIND_DIY])

            # librevee/effects/frames on saved stream look returns animated HD preview
            fx_look = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_frames,
                    type="librevee/effects/frames",
                    entity_id=ENTITY,
                    item={"type": "look", "kind": "diy", "name": "Neon Flow"},
                )
            )
            self.assertGreater(len(fx_look["frames"]), 1)
            self.assertEqual(fx_look["white_blend"], {"warm": 0, "cold": 10})

            # librevee/stream/stop
            stop_res = result(
                await call_ws(
                    self.hass,
                    fx_ws.ws_stream_stop,
                    type="librevee/stream/stop",
                    entity_id=ENTITY,
                )
            )
            self.assertEqual(stop_res, {"stopped": True})
            self.assertFalse(lamp.stream_runner.active)
            self.assertIsNone(lamp.state.active_stream)
        finally:
            await lamp.async_stop()

        # Stock / unpatched lamp cleanly rejects librevee/stream/apply and preview/start(type=stream)
        stock_lamp, _ = await self.make("H6072", device_id="AA:BB:CC:DD:EE:FF:00:44")
        await self.load_platforms(stock_lamp, self.add_entry("librevee", unique_id="AA:BB:CC:DD:EE:FF:00:44"))
        stock_ent = stock_lamp.primary_entity_id
        self.assertEqual(
            error_code(
                await call_ws(
                    self.hass,
                    fx_ws.ws_stream_apply,
                    type="librevee/stream/apply",
                    entity_id=stock_ent,
                    spec={"colors": ["#ff0000"], "motion": "still"},
                )
            ),
            "unsupported_lamp",
        )
        self.assertEqual(
            error_code(
                await call_ws(
                    self.hass,
                    fx_ws.ws_preview_start,
                    type="librevee/preview/start",
                    entity_id=stock_ent,
                    item={"type": "stream", "spec": {"colors": ["#ff0000"], "motion": "still"}},
                )
            ),
            "unsupported_lamp",
        )

    async def test_regression_1_wire_pixel_order_reversed_for_h6072_hardware(self) -> None:
        """CRITICAL #1: logical index 0 = top, 131 = bottom -> H6072 wire LED 0 = bottom, 131 = top."""
        lamp, client, _ = await self._make_esphome_lamp()
        try:
            client.calls.clear()
            await lamp.async_start_stream_effect(
                {"colors": ["#ff0000", "#0000ff"], "motion": "still", "smooth": True},
                name="Top Red Bottom Blue",
            )
            frame_payload = [p for name, p in client.calls if name == "lamp_stream_h6072"][-1]
            decoded = base64.b64decode(frame_payload["pixels_b64"])
            self.assertEqual(len(decoded), 396)
            # Wire LED 0 is physical BOTTOM (#0000ff), wire LED 131 is physical TOP (#ff0000)
            self.assertEqual(tuple(decoded[:3]), (0, 0, 255))
            self.assertEqual(tuple(decoded[-3:]), (255, 0, 0))
        finally:
            await lamp.async_stop()

    async def test_regression_2_rf_remote_stops_stream_immediately_and_allows_status_push(self) -> None:
        """CRITICAL #2: E5 RF press immediately stops streaming & clears grace window for follow-up status."""
        lamp, client, _ = await self._make_esphome_lamp()
        try:
            await lamp.async_start_stream_effect(
                {"colors": ["#ff0000", "#00ff00"], "motion": "aurora", "speed": 60},
                name="Aurora",
            )
            self.assertTrue(lamp.stream_runner.active)
            client.calls.clear()

            # RF remote press arrives
            lamp._handle_rf_event({"key": "color", "code": 12, "seq": 10})
            self.assertFalse(lamp.stream_runner.active)
            self.assertIsNone(lamp.state.active_stream)
            self.assertIsNone(lamp.state.active)

            # Follow-up status push from controller (within 28 ms!) MUST NOT be suppressed by STATUS_GRACE_S
            lamp._handle_status(
                {
                    "onOff": 1,
                    "brightness": 73,
                    "color": {"r": 12, "g": 34, "b": 56},
                    "patched": True,
                    "patch_caps": 0x1F,
                    "num_pixels": 132,
                }
            )
            self.assertEqual(lamp.state.brightness, 73)
            self.assertEqual(lamp.state.rgb, (12, 34, 56))

            # Wait >2 frame intervals and confirm ZERO stream frames overwrote the RF button press
            await asyncio.sleep(0.08)
            self.assertFalse(any(name == "lamp_stream_h6072" for name, _ in client.calls))
        finally:
            await lamp.async_stop()

    async def test_regression_3_stopping_saved_diy_stream_clears_active(self) -> None:
        """CRITICAL #3: stopping a saved DIY stream look clears `state.active` cleanly everywhere."""
        lamp, _client, _ = await self._make_esphome_lamp()
        try:
            spec = {"colors": ["#10e090", "#4060ff"], "motion": "aurora", "speed": 50}
            await lamp.async_save_stream_look("Saved Aurora", spec)

            # 1) Play saved DIY stream look, then stop via librevee/stream/stop
            await lamp.async_play_look(KIND_DIY, "Saved Aurora")
            self.assertEqual(lamp.state.active, {"kind": KIND_DIY, "name": "Saved Aurora"})
            self.assertIsNotNone(lamp.state.active_stream)
            # Persisted storage dict must NOT retain active look while streaming
            persisted = lamp._storage_dict()
            self.assertIsNone(persisted["active_stream"])
            self.assertIsNone(persisted["active"])

            await lamp.async_stop_stream_effect()
            self.assertIsNone(lamp.state.active_stream)
            self.assertIsNone(lamp.state.active)

            # 2) Play again, then hardware power-off clears active too
            await lamp.async_play_look(KIND_DIY, "Saved Aurora")
            lamp._last_power_on_at = None
            lamp._handle_status(
                {"onOff": 0, "patched": True, "patch_caps": 0x1F, "num_pixels": 132}
            )
            self.assertIsNone(lamp.state.active_stream)
            self.assertIsNone(lamp.state.active)

            # 3) Play again, then async_turn_off clears active too
            await lamp.async_turn_on()
            await lamp.async_play_look(KIND_DIY, "Saved Aurora")
            self.assertTrue(lamp.stream_runner.active)
            await lamp.async_turn_off()
            self.assertIsNone(lamp.state.active_stream)
            self.assertIsNone(lamp.state.active)
        finally:
            await lamp.async_stop()

    async def test_regression_4_concurrent_start_race_and_runner_wakeup_preservation(self) -> None:
        """CRITICAL #4: concurrent turn_off beats in-flight start; runner never swallows in-flight spec swap."""
        lamp, client, _ = await self._make_esphome_lamp()
        try:
            # Part A: lamp is OFF; start_stream awaits async_drain while turn_off arrives concurrently
            await lamp.async_turn_off()
            drain_gate = asyncio.Event()
            drain_entered = asyncio.Event()
            orig_drain = lamp._lan.async_drain

            async def slow_drain(timeout: float) -> None:
                drain_entered.set()
                await drain_gate.wait()
                await orig_drain(timeout)

            with patch.object(lamp._lan, "async_drain", slow_drain):
                start_task = asyncio.create_task(
                    lamp.async_start_stream_effect({"colors": ["#ff0000"], "motion": "still"}, name="Race")
                )
                await drain_entered.wait()
                await lamp.async_turn_off()
                drain_gate.set()
                await start_task
            self.assertFalse(lamp.stream_runner.active)
            self.assertIsNone(lamp.state.active_stream)
            self.assertIs(lamp.state.power, False)

            # Part B: Spec swap arriving while a slow frame send is in flight renders immediately (not swallowed)
            await lamp.async_turn_on()
            send_started = asyncio.Event()
            release_send = asyncio.Event()
            orig_send = lamp._async_send_stream_frame
            sent_wws: list[int] = []

            async def gated_send(pixels: bytes, ww: int, cw: int, lease_ms: int) -> None:
                sent_wws.append(ww)
                if len(sent_wws) == 1:
                    send_started.set()
                    await release_send.wait()
                await orig_send(pixels, ww, cw, lease_ms)

            with patch.object(lamp, "_async_send_stream_frame", gated_send):
                t1 = asyncio.create_task(
                    lamp.async_start_stream_effect(
                        {"colors": ["#ff0000"], "motion": "still", "warm_white": 10}, name="First"
                    )
                )
                await send_started.wait()
                # Swap to warm_white=80 WHILE frame 1 is still in flight
                t2 = asyncio.create_task(
                    lamp.async_start_stream_effect(
                        {"colors": ["#00ff00"], "motion": "still", "warm_white": 80}, name="Second"
                    )
                )
                await asyncio.sleep(0.01)
                release_send.set()
                await asyncio.gather(t1, t2)
            # Second spec MUST have rendered immediately without waiting for STILL_KEEPALIVE_S (0.35s)
            # 80% warm over pure green exceeds the controller's PSU budget, so it is sent already scaled to 1691
            self.assertIn(1691, sent_wws)
        finally:
            await lamp.async_stop()

    async def test_regression_5_ai_hd_completeness(self) -> None:
        """IMPORTANT #7: ha_ai_task HD structure, openai_compat 600 tokens, complement/echo stops, _clean_stops endpoints."""
        from custom_components.librevee.ai.providers.ha_ai_task import _structure
        from .test_ai_api import ai_task_stub

        # 1) ha_ai_task structure: stock vs HD
        stock_keys = {str(k) for k in _structure(hd=False).schema}
        hd_keys = {str(k) for k in _structure(hd=True).schema}
        self.assertEqual(stock_keys, {"name", "reason", "palette", "layout", "energy", "motion", "brightness_pct"})
        self.assertTrue({"white_blend", "stops", "smooth"} <= hd_keys)

        self.ai.configure(AiSettings(kind="ai_task", entity_id="ai_task.home", timeout=5))
        with ai_task_stub(return_value=MagicMock(data={"name": "Aurora", "reason": "ok", "palette": ["#00ff88", "#4400ff"], "layout": "gradient", "energy": "calm", "motion": "aurora", "brightness_pct": 60})) as call:
            await self.ai.provider.async_complete(
                [{"role": "system", "content": "SYS"}, {"role": "user", "content": "USER"}],
                schema=llm_schema(hd=True),
                temperature=0.5,
                seed=1,
            )
        self.assertIn("white_blend", {str(k) for k in call.await_args.kwargs["structure"].schema})

        # 2) openai_compat uses 600 max_tokens for HD schema, 300 for stock
        fake_ai = FakeOpenAI()
        await fake_ai.server.start_server()
        self.addAsyncCleanup(fake_ai.server.close)
        await use_plain_session(self)
        self.ai.configure(AiSettings(kind="openai", base_url=fake_ai.base, model="small", timeout=5))
        await self.ai.provider.async_complete(
            [{"role": "user", "content": "u"}], schema=llm_schema(hd=False), temperature=0.5, seed=1
        )
        await self.ai.provider.async_complete(
            [{"role": "user", "content": "u"}], schema=llm_schema(hd=True), temperature=0.5, seed=1
        )
        self.assertEqual(fake_ai.requests[0]["max_tokens"], 300)
        self.assertEqual(fake_ai.requests[1]["max_tokens"], 600)

        # 3) complement() rotates stop colors; echo() flips stop positions
        base = {
            "palette": [{"hex": "#ff0000"}, {"hex": "#0000ff"}],
            "parts": {"body": {"on": True, "look": {"type": "gradient", "colors": [0, 1], "spread": "along"}, "motion": {"type": "aurora"}}},
            "stops": [{"pos": 0.0, "color": [255, 0, 0]}, {"pos": 0.25, "color": [0, 255, 0]}, {"pos": 1.0, "color": [0, 0, 255]}],
        }
        comp = engine.complement(base)
        self.assertNotEqual(comp["stops"][0]["color"], [255, 0, 0])
        self.assertEqual(comp["stops"][0]["pos"], 0.0)

        ech = engine.echo(base)
        self.assertEqual([s["pos"] for s in ech["stops"]], [0.0, 0.75, 1.0])
        self.assertEqual(ech["stops"][0]["color"], [0, 0, 255])
        self.assertEqual(ech["stops"][-1]["color"], [255, 0, 0])

        # 4) _clean_stops sorts FIRST then downsamples preserving 0.0 and 1.0 endpoints
        unsorted_20 = [
            {"pos": 1.0, "color": [0, 0, 255]},
            *[{"pos": round(i / 19, 3), "color": [i * 10, 100, 50]} for i in range(18, 0, -1)],
            {"pos": 0.0, "color": [255, 0, 0]},
        ]
        cleaned, _ = validate_spec({"palette": ["#ff0000", "#0000ff"], "stops": unsorted_20}, "H6072", hd=True)
        self.assertEqual(len(cleaned["stops"]), 16)
        self.assertEqual(cleaned["stops"][0], {"pos": 0.0, "color": [255, 0, 0]})
        self.assertEqual(cleaned["stops"][-1], {"pos": 1.0, "color": [0, 0, 255]})

    async def test_regression_6_looks_store_diy_stream_isolated_from_snapshot_same_name(self) -> None:
        """IMPORTANT #8b: snapshot and diy looks sharing a name never collide on `_streams`."""
        lamp, _client, _ = await self._make_esphome_lamp()
        try:
            # Save a DIY 132-LED stream look named "Sunset" AND a Snapshot look also named "Sunset"
            await lamp.async_save_stream_look(
                "Sunset",
                {"colors": ["#ff4400", "#ffbb00"], "motion": "embers", "speed": 50},
            )
            await lamp.async_set_segments([0], rgb=(10, 20, 30))
            await lamp.async_save_look("Sunset", lamp.snapshot_frames(), kind="snapshot")

            # Playing snapshot "Sunset" plays static snapshot frames (NOT the DIY stream!)
            await lamp.async_play_look("snapshot", "Sunset")
            self.assertFalse(lamp.stream_runner.active)
            self.assertEqual(lamp.state.active, {"kind": "snapshot", "name": "Sunset"})

            # Renaming or deleting snapshot "Sunset" MUST NOT touch DIY stream "Sunset"
            await lamp.async_rename_look("Sunset", "Old Sunset", kind="snapshot")
            self.assertEqual(lamp.looks.stream(lamp.device_id, "Sunset")["motion"], "embers")
            await lamp.async_delete_look("Old Sunset", kind="snapshot")
            self.assertEqual(lamp.looks.stream(lamp.device_id, "Sunset")["motion"], "embers")

            # Playing DIY "Sunset" still launches the 132-LED stream cleanly!
            await lamp.async_play_look(KIND_DIY, "Sunset")
            self.assertTrue(lamp.stream_runner.active)
            self.assertEqual(lamp.state.active, {"kind": KIND_DIY, "name": "Sunset"})
        finally:
            await lamp.async_stop()

