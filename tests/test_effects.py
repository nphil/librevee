"""Native effects: the codec, the playback drawing, and `librevee/effects/frames`.
Every effect here is built in the test; nothing comes from a capture."""

from __future__ import annotations

import base64
import unittest

import voluptuous as vol

from custom_components.librevee.effects import codec as c, items, sim
from custom_components.librevee.effects import motion
from custom_components.librevee.effects import ws_api as fx_ws
from custom_components.librevee.scenes import Scene

from .test_ai_api import AiCase
from .ws_call import call_ws, error_code, result

# The H60B0 "Green Reign" scene as written in docs/devices/effect-format.md (appendix).
GREEN_REIGN = bytes.fromhex(
    "51 002b 0a 01 28 00 00 00 09 00 01 8b 8b 00 01 14 14 02 ef 14 04 16fe14 000000 ffd340 000000 "
    "10 00 00 00 00 80 00 00 02 00 01 ff 000f 01 0d 01 00 01 32 32 01 32 0001 01 41fe28".replace(" ", "")
)


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


class CodecTest(unittest.TestCase):
    def test_catalogue_example_decodes_and_encodes_back_exactly(self) -> None:
        scene = c.decode_h60b0(GREEN_REIGN)
        self.assertEqual(scene.effects[0].colours, [(22, 254, 20), (0, 0, 0), (255, 211, 64), (0, 0, 0)])
        self.assertEqual(scene.effects[0].motion, 2)
        self.assertEqual(len(scene.ripples), 1)
        self.assertEqual(c.encode_h60b0(scene), GREEN_REIGN)

    def test_stream_padding_is_tolerated_only_when_asked(self) -> None:
        padded = GREEN_REIGN + bytes(7)
        self.assertEqual(len(c.decode_h60b0(padded, exact=False).effects), 1)
        with self.assertRaises((ValueError, IndexError)):
            c.decode_h60b0(padded)

    def test_5a_payload_round_trips_through_the_a3_stream(self) -> None:
        scene = c.SceneH60B0([c.make_effect([(255, 0, 0), (0, 0, 255)], dwell=50, ext=c.EXT_BOTH)], [c.make_ripple(colours=[(9, 9, 9)])])
        wire = c.h60b0_wire_5a(scene)
        opcode, data = c.stream_from_frames(c.a3_frames(0x5A, wire))
        self.assertEqual(opcode, 0x5A)
        back = c.decode_5a(data)
        self.assertEqual(back.effects[0].colours, [(255, 0, 0), (0, 0, 255)])
        self.assertEqual(back.ripples[0].colours, [(9, 9, 9)])

    def test_h6072_stream_and_no_stream(self) -> None:
        block = c.encode_block([c.make_effect([(1, 2, 3)])])
        opcode, data = c.stream_from_frames(c.a3_frames(0x02, block))
        self.assertEqual(opcode, 2)
        self.assertEqual(c.parse_block(data, ext=False, exact=False)[0].colours, [(1, 2, 3)])
        self.assertIsNone(c.stream_from_frames([bytes(20)]))


class SimTest(unittest.TestCase):
    def test_steady_scene_is_one_exact_frame(self) -> None:
        loop = sim.render_effects([c.make_effect([(255, 0, 0)])], None, 8)
        self.assertEqual((len(loop.frames), loop.approximate, loop.frames[0][3]), (1, False, (255, 0, 0)))

    def test_colour_steps_loop_by_their_dwell(self) -> None:
        effect = c.make_effect([(255, 0, 0), (0, 0, 255)], dwell=50)  # 2 colours x 50 ticks x 20 ms
        loop = sim.render_effects([effect], None, 8)
        self.assertEqual(loop.loop_ms, 2000)
        self.assertTrue(loop.approximate)
        self.assertEqual((loop.frames[0][0], loop.frames[len(loop.frames) // 2 + 1][0]), ((255, 0, 0), (0, 0, 255)))

    def test_every_loop_is_within_ten_seconds_and_twenty_fps(self) -> None:
        loop = sim.render_effects(c.decode_h60b0(GREEN_REIGN).effects, c.decode_h60b0(GREEN_REIGN).ripples, 8)
        self.assertLessEqual(loop.loop_ms, 10_000)
        self.assertLessEqual(len(loop.frames), 200)
        slow = sim.render_effects([c.make_effect([(1, 1, 1), (2, 2, 2)] * 4, dwell=255)], None, 8)
        self.assertLessEqual(slow.loop_ms, 10_000)
        self.assertEqual(len(slow.frames[0]), 8)

    def test_a_ripple_follows_the_frames(self) -> None:
        loop = sim.render_effects([c.make_effect([(255, 0, 0), (0, 255, 0)], dwell=20, ext=c.EXT_BOTH)], [c.make_ripple(colours=[(9, 8, 7)])], 8)
        self.assertEqual(len(loop.ripple), len(loop.frames))
        self.assertEqual(loop.ripple[0], (9, 8, 7))

    def test_resample_keeps_ends(self) -> None:
        out = sim.resample([(0, 0, 0), (255, 255, 255)], 5)
        self.assertEqual((len(out), out[0], out[-1]), (5, (0, 0, 0), (255, 255, 255)))

    def test_higher_priority_layer_wins(self) -> None:
        top = c.make_effect([(0, 255, 0)], priority=2)
        bottom = c.make_effect([(255, 0, 0)], priority=1)
        self.assertEqual(sim.render_effects([bottom, top], None, 4).frames[0][0], (0, 255, 0))


class MotionTest(unittest.TestCase):
    BASE = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)]

    def test_each_motion_loops_seamlessly_and_stays_in_range(self) -> None:
        for kind in motion.MOTIONS:
            frames = motion.frames_for(self.BASE, kind, speed=50, depth=60)
            self.assertLessEqual(len(frames), 200, kind)
            self.assertTrue(all(len(f) == 4 and all(0 <= v <= 255 for c_ in f for v in c_) for f in frames), kind)
            self.assertGreater(len({tuple(f) for f in frames}), 1, kind)  # it does move

    def test_speed_sets_the_period_and_direction_flips_flow(self) -> None:
        self.assertGreater(len(motion.frames_for(self.BASE, "flow", speed=0)), len(motion.frames_for(self.BASE, "flow", speed=100)))
        fwd = motion.frames_for(self.BASE, "flow", speed=50)
        rev = motion.frames_for(self.BASE, "flow", speed=50, reverse=True)
        self.assertEqual(fwd[1], rev[-1])


class FramesApiTest(AiCase):
    async def lamp_with_scenes(self, sku: str):
        lamp, _ = await self.lamp(sku)
        steady = b64(c.encode_block([c.make_effect([(255, 0, 0)])])) if sku == "H6072" else b64(c.encode_h60b0(c.SceneH60B0([c.make_effect([(255, 0, 0)], ext=c.EXT_BOTH)], [])))
        moving = b64(c.encode_block([c.make_effect([(255, 0, 0), (0, 0, 255)], dwell=40)])) if sku == "H6072" else b64(GREEN_REIGN)
        lamp.catalogue.scenes = [
            Scene(name="Steady", category="c", code=11, param=steady),
            Scene(name="Moving", category="c", code=12, param=moving),
            Scene(name="Empty", category="c", code=13, param=""),
            Scene(name="Junk", category="c", code=14, param=b64(b"\x00\x01")),
        ]
        lamp.catalogue._by_name = {s.name: s for s in lamp.catalogue.scenes}
        return lamp

    async def frames(self, item: dict, entity: str = "light.test_lamp"):
        return await call_ws(self.hass, fx_ws.ws_frames, type="librevee/effects/frames", entity_id=entity, item=item)

    async def check_scenes(self, sku: str) -> None:
        lamp = await self.lamp_with_scenes(sku)
        still = result(await self.frames({"type": "scene", "name": "Steady"}))
        self.assertEqual((len(still["frames"]), still["approximate"], still["frames"][0][0]), (1, False, "#ff0000"))
        moving = result(await self.frames({"type": "scene", "name": "Moving"}))
        self.assertTrue(moving["approximate"])
        self.assertEqual(moving["fps"], 20)
        self.assertLessEqual(moving["loop_ms"], 10_000)
        self.assertEqual(len(moving["frames"][0]), lamp.segment_count)
        if sku == "H60B0":
            self.assertEqual(len(moving["ripple"]), len(moving["frames"]))
        else:
            self.assertNotIn("ripple", moving)

    async def test_catalogue_scene_h6072(self) -> None:
        await self.check_scenes("H6072")

    async def test_catalogue_scene_h60b0(self) -> None:
        await self.check_scenes("H60B0")

    async def test_scene_errors(self) -> None:
        await self.lamp_with_scenes("H6072")
        self.assertEqual(error_code(await self.frames({"type": "scene", "name": "Nope"})), "not_found")
        self.assertEqual(error_code(await self.frames({"type": "scene", "name": "Empty"})), "not_renderable")
        self.assertEqual(error_code(await self.frames({"type": "scene", "name": "Junk"})), "not_renderable")
        self.assertEqual(error_code(await self.frames({"type": "scene", "name": "Steady"}, "light.nope")), "not_found")
        with self.assertRaises(vol.Invalid):
            fx_ws.ws_frames._ws_schema({"id": 1, "type": "librevee/effects/frames", "entity_id": "light.test_lamp", "item": {"type": "bogus"}})

    async def test_result_is_cached_per_scene(self) -> None:
        lamp = await self.lamp_with_scenes("H6072")
        items._CACHE.clear()
        await self.frames({"type": "scene", "name": "Moving"})
        first = next(iter(items._CACHE.values()))
        await self.frames({"type": "scene", "name": "Moving"})
        self.assertEqual(len(items._CACHE), 1)
        self.assertIs(next(iter(items._CACHE.values())), first)

    async def test_palette_with_motion(self) -> None:
        await self.lamp("H60B0")
        still = result(await self.frames({"type": "palette", "colors": ["#ff0000", "#0000ff"]}))
        self.assertEqual((len(still["frames"]), still["approximate"]), (1, False))
        moving = result(await self.frames({"type": "palette", "colors": ["#ff0000", "#0000ff"], "motion": "flow", "speed": 100}))
        self.assertTrue(moving["approximate"])
        self.assertGreater(len(moving["frames"]), 1)
        self.assertLessEqual(moving["loop_ms"], 10_000)
        self.assertEqual(error_code(await self.frames({"type": "palette"})), "invalid_format")

    async def test_ai_spec(self) -> None:
        await self.lamp("H60B0")
        spec = {
            "name": "Test", "palette": [{"hex": "#ff9a3c"}, {"hex": "#2b6cff"}], "layout": "gradient", "energy": "medium",
            "motion": "none", "brightness_pct": 60,
        }
        loop = result(await self.frames({"type": "spec", "spec": spec}))
        self.assertEqual(len(loop["frames"]), 1)
        moving = result(await self.frames({"type": "spec", "spec": {**spec, "parts": {"body": {"motion": {"type": "wave", "speed": 90, "depth": "deep"}}}}}))
        self.assertTrue(moving["approximate"])  # the lamp plays it still for now, the card draws the intended motion
        self.assertGreater(len(moving["frames"]), 1)
        self.assertEqual(error_code(await self.frames({"type": "spec", "spec": {"nonsense": 1}})), "invalid_format")

    async def test_active_item_follows_the_lamp(self) -> None:
        lamp = await self.lamp_with_scenes("H6072")
        await lamp.async_set_segments([0], rgb=(0, 255, 0))
        plain = result(await self.frames({"type": "active"}))
        self.assertEqual(plain["frames"][0][0], "#00ff00")
        lamp.state.active = {"kind": "scene", "name": "Moving"}
        playing = result(await self.frames({"type": "active"}))
        self.assertTrue(playing["approximate"])
        self.assertEqual(playing["loop_ms"], result(await self.frames({"type": "scene", "name": "Moving"}))["loop_ms"])

    async def test_saved_look_as_still_and_as_stream(self) -> None:
        lamp = await self.lamp_with_scenes("H6072")
        await lamp.async_set_segments([1], rgb=(0, 0, 255))
        await lamp.async_save_look("Blue top", lamp.snapshot_frames(), "snapshot")
        look = result(await self.frames({"type": "look", "name": "Blue top"}))
        self.assertEqual(look["frames"][0][1], "#0000ff")
        await lamp.async_save_look("Stream", c.a3_frames(0x02, c.encode_block([c.make_effect([(1, 2, 3), (4, 5, 6)], dwell=30)])), "diy")
        stream = result(await self.frames({"type": "look", "name": "Stream", "kind": "diy"}))
        self.assertTrue(stream["approximate"])
        self.assertEqual(error_code(await self.frames({"type": "look", "name": "missing"})), "not_found")
