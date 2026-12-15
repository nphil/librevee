"""Native effects: the encoder, the `5a` upload of H60B0 scenes, and playing a motion on a lamp.
Every effect is built here; nothing comes from a capture."""

from __future__ import annotations

import base64
import unittest

from custom_components.librevee import frames as fr
from custom_components.librevee.ai.render import async_apply, render
from custom_components.librevee.ai.spec import validate_spec
from custom_components.librevee.effects import codec as c, encoder, sim
from custom_components.librevee.effects import ws_api as fx_ws
from custom_components.librevee.palettes.layout import render_palette

from .fake_lamp import until
from .test_ai_api import AiCase
from .test_effects import GREEN_REIGN
from .test_preview import ENTITY, PreviewCase
from .ws_call import call_ws, result

COLOURS = [(255, 0, 0)] * 3 + [(0, 255, 0)] * 3 + [(0, 0, 255)] * 2
STOPS = [(255, 0, 0), (0, 255, 0), (0, 0, 255)]
BLUE = (0, 0, 255)
SELECT_CUSTOM = "33050492" + "01" + "00" * 14  # `33 05 04 <0x0192 LE16>`, zero padded; XOR follows


def decode(sku: str, native: encoder.Native):
    """Effects (and ripples) of the stream the way the lamp reads it."""
    stream = c.stream_from_frames(native.frames()[:-1])
    assert stream is not None and stream[0] == native.opcode
    if sku == "H6072":
        return c.parse_block(stream[1], ext=False, exact=False), None
    scene = c.decode_5a(stream[1])
    return scene.effects, scene.ripples


def make(sku: str, kind: str, **motion):
    return encoder.encode(sku, {"type": kind, **motion}, COLOURS, STOPS, BLUE)


class EncoderTest(unittest.TestCase):
    def test_every_motion_is_a_valid_effect_that_moves_on_both_lamps(self) -> None:
        for sku, opcode, layers in (("H6072", 0x02, 10), ("H60B0", 0x5A, 5)):
            for kind in encoder.NATIVE_MOTIONS:
                with self.subTest(sku=sku, kind=kind):
                    native = make(sku, kind, speed=50, depth=60)
                    self.assertEqual(native.opcode, opcode)
                    effects, ripples = decode(sku, native)
                    self.assertTrue(1 <= len(effects) <= layers)
                    if sku == "H60B0":
                        self.assertEqual(len(ripples), len(effects))
                        self.assertTrue(all(r.colours == [BLUE] for r in ripples))
                        self.assertTrue(all(e.ext == c.EXT_BOTH for e in effects))
                    loop = sim.render_effects(effects, ripples, 8)
                    self.assertGreater(len({tuple(f) for f in loop.frames}), 1)
                    self.assertLessEqual(loop.loop_ms, 10_000)

    def test_frames_are_the_stream_then_the_custom_selector(self) -> None:
        for sku in ("H6072", "H60B0"):
            built = make(sku, "flow", speed=50).frames()
            self.assertEqual(built[-1][:19].hex(), SELECT_CUSTOM)
            self.assertEqual(built[0][:2], bytes([0xA3, 0x00]))
            self.assertEqual(built[-2][1], 0xFF)
            self.assertTrue(all(len(f) == 20 for f in built))
            self.assertTrue(all(_xor(f[:19]) == f[19] for f in built))

    def test_relatives_and_unknown_motions(self) -> None:
        self.assertEqual(make("H6072", "wave").approximated, ["wave shown as flow"])
        self.assertEqual(make("H60B0", "pulse").approximated, ["pulse shown as breathe"])
        self.assertIsNone(make("H6072", "ripple"))
        self.assertIsNone(make("H6072", "none"))
        self.assertIsNone(encoder.encode("H7131", {"type": "flow"}, COLOURS, STOPS))

    def test_speed_and_direction_reach_the_effect_bytes(self) -> None:
        fast, slow = (decode("H6072", make("H6072", "flow", speed=s))[0][0] for s in (100, 0))
        self.assertLess(fast.pre[2], slow.pre[2])  # dwell in ticks
        back = decode("H6072", make("H6072", "flow", dir="ccw"))[0][0]
        self.assertTrue(back.pre[0] & 0x40)
        self.assertFalse(decode("H6072", make("H6072", "flow", dir="cw"))[0][0].pre[0] & 0x40)
        self.assertLess(make("H6072", "step", speed=100).opcode, 0x10)
        a, b = (decode("H6072", make("H6072", "chase", speed=s))[0][1].f_out[2] for s in (0, 100))
        self.assertLess(a, b)  # higher update rate byte = faster

    def test_breathe_depth_sets_how_dark_it_gets(self) -> None:
        shallow, deep = (decode("H6072", make("H6072", "breathe", depth=d))[0][0].entries[0][1] for d in (10, 100))
        self.assertGreater(shallow, deep)

    def test_ramp_byte_follows_the_firmware_scale(self) -> None:
        self.assertEqual(encoder._ramp_byte(100, 100), 0xC8)  # one level per tick
        self.assertEqual(encoder._ramp_byte(100, 200), 0xC7)  # one level per two ticks
        self.assertEqual(encoder._ramp_byte(200, 100), 0xC9)  # two levels per tick
        self.assertEqual(encoder._ramp_byte(235, 47), 0xCC)  # five levels per tick

    def test_breathe_is_always_clearly_visible(self) -> None:
        for depth in (0, 50, 100):
            entry = decode("H6072", make("H6072", "breathe", depth=depth))[0][0].entries[0]
            self.assertGreaterEqual(entry[0] - entry[1], 150, depth)
            self.assertLessEqual(entry[1], 0x69, depth)

    def test_never_faster_than_the_safety_period(self) -> None:
        for kind in ("breathe", "twinkle", "flow", "step"):
            loop = sim.render_effects(decode("H6072", make("H6072", kind, speed=100, depth=100))[0], None, 8)
            self.assertGreaterEqual(loop.loop_ms, 2_000, kind)

    def test_a_flat_colour_look_uses_one_layer_per_colour_run(self) -> None:
        ten = [(255, 0, 0)] * 4 + [(0, 255, 0)] * 3 + [(0, 0, 255)] * 3
        native = encoder.encode("H6072", {"type": "breathe"}, ten, STOPS)
        self.assertEqual([(e.width, e.start) for e in decode("H6072", native)[0]], [(4, 0), (3, 4), (3, 7)])
        many = [(i * 25, 0, 255 - i * 25) for i in range(10)]  # ten colours: five layers on the H60B0
        native = encoder.encode("H60B0", {"type": "twinkle"}, many, STOPS)
        self.assertEqual(len(decode("H60B0", native)[0]), 5)


def _xor(b: bytes) -> int:
    x = 0
    for v in b:
        x ^= v
    return x


class SceneUploadTest(unittest.TestCase):
    def test_h60b0_catalogue_scene_is_uploaded_as_5a(self) -> None:
        built = fr.scene_frames(base64.b64encode(GREEN_REIGN).decode(), 0x0192)
        opcode, data = c.stream_from_frames(built[:-1])
        self.assertEqual(opcode, 0x5A)
        scene = c.decode_5a(data)
        self.assertEqual(scene, c.decode_h60b0(GREEN_REIGN))
        self.assertEqual(built[-1], fr.select_scene(0x0192))

    def test_repack_drops_the_marker_and_the_command_byte(self) -> None:
        repacked = fr.repack_h60b0(GREEN_REIGN)
        self.assertEqual(c.h60b0_wire_5a(c.decode_h60b0(GREEN_REIGN)), repacked)
        with self.assertRaises(ValueError):
            fr.repack_h60b0(GREEN_REIGN[:-1])
        with self.assertRaises(ValueError):
            fr.repack_h60b0(bytes([0x01, 0x05]) + bytes(10))

    def test_h6072_scene_stays_opcode_02(self) -> None:
        param = base64.b64encode(c.encode_block([c.make_effect([(1, 2, 3)])])).decode()
        self.assertEqual(c.stream_from_frames(fr.scene_frames(param, 7)[:-1])[0], 0x02)

    def test_an_old_h60b0_look_is_replayed_as_5a(self) -> None:
        old = [*fr.stream_frames(fr.OP_SCENE, GREEN_REIGN), fr.select_scene(21)]
        new = fr.upgrade_stream(old)
        self.assertEqual(c.stream_from_frames(new[:-1])[0], 0x5A)
        self.assertEqual(new[-1], fr.select_scene(21))
        h6072 = [*fr.stream_frames(fr.OP_SCENE, c.encode_block([c.make_effect([(1, 2, 3)])])), fr.select_scene(5)]
        self.assertEqual(fr.upgrade_stream(h6072), h6072)
        self.assertEqual(fr.upgrade_stream([fr.select_scene(5)]), [fr.select_scene(5)])


def raw_spec(**body_motion):
    return {
        "name": "Moving", "palette": [{"hex": "#ff9a3c"}, {"hex": "#2b6cff"}], "layout": "gradient",
        "energy": "medium", "motion": "none", "brightness_pct": 60,
        "parts": {"body": {"motion": body_motion}},
    }


class NativeApplyH6072Test(AiCase):
    async def test_a_spec_with_motion_plays_natively_and_is_remembered(self) -> None:
        lamp, fake = await self.lamp("H6072")
        spec, _ = validate_spec(raw_spec(type="breathe", speed=40), "H6072")
        rendered = render(spec, lamp)
        self.assertEqual(rendered.engine, "native")
        self.assertEqual(c.stream_from_frames(rendered.frames[:-1])[0], 0x02)
        self.assertEqual(rendered.preview["body"]["motion"]["type"], "breathe")
        await async_apply(lamp, rendered)
        self.assertTrue(await until(lambda: any(f[:3] == b"\x33\x05\x04" for f in fake.frames())))
        sent = fake.frames()
        self.assertEqual(sent[-1][:5], bytes.fromhex("3305049201"))
        self.assertEqual(lamp.state.active["kind"], "native")
        self.assertEqual(lamp.snapshot_frames(), rendered.frames)
        self.assertEqual(lamp.state.as_dict()["active"]["name"], "Moving")

    async def test_a_still_spec_stays_static(self) -> None:
        lamp, _ = await self.lamp("H6072")
        spec, _ = validate_spec(raw_spec(type="none"), "H6072")
        rendered = render(spec, lamp)
        self.assertEqual(rendered.engine, "static")
        self.assertIsNone(c.stream_from_frames(rendered.frames))

    async def test_palette_motion_is_native_and_still_palette_is_not(self) -> None:
        lamp, _ = await self.lamp("H6072")
        stops = [(0.0, (255, 0, 0)), (1.0, (0, 0, 255))]
        moving = render_palette(lamp, stops, gradient=True, motion={"type": "flow", "speed": 80})
        self.assertEqual(moving.engine, "native")
        self.assertEqual(render_palette(lamp, stops, gradient=True).engine, "static")
        self.assertEqual(render_palette(lamp, stops, gradient=True, motion={"type": "ripple"}).engine, "static")


class NativeApplyH60B0Test(AiCase):
    async def test_ring_motion_is_a_5a_upload_then_zone_frames(self) -> None:
        lamp, fake = await self.lamp("H60B0")
        spec, _ = validate_spec(raw_spec(type="flow", speed=60), "H60B0")
        rendered = render(spec, lamp)
        self.assertEqual(rendered.engine, "native")
        stream_end = next(i for i, f in enumerate(rendered.frames) if f[:3] == b"\x33\x05\x04")
        self.assertEqual(c.stream_from_frames(rendered.frames[:stream_end])[0], 0x5A)
        later = rendered.frames[stream_end + 1:]
        self.assertTrue(any(f[:2] == b"\x33\x30" for f in later))  # zone power follows the effect
        self.assertFalse(any(f[:3] == b"\x33\x05\x15" for f in later))  # no per-segment colours
        await async_apply(lamp, rendered)
        self.assertTrue(await until(lambda: lamp.state.active is not None and lamp.state.active["kind"] == "native"))
        self.assertEqual(lamp.snapshot_frames(), rendered.frames)

    async def test_a_ring_that_is_off_has_nothing_to_animate(self) -> None:
        lamp, _ = await self.lamp("H60B0")
        raw = raw_spec(type="flow")
        raw["parts"]["body"]["on"] = False
        raw["parts"]["projector"] = {"on": True}
        raw["parts"]["base"] = {"on": True}
        spec, _ = validate_spec(raw, "H60B0")
        self.assertEqual(render(spec, lamp).engine, "static")


class PreviewNativeTest(PreviewCase):
    async def test_preview_of_a_palette_motion_plays_the_native_effect(self) -> None:
        lamp, fake = await self.lamp("H6072")
        item = {"type": "palette", "colors": ["#ff0000", "#0000ff"], "motion": "flow", "speed": 70}
        drawn = result(await call_ws(self.hass, fx_ws.ws_frames, type="librevee/effects/frames", entity_id=ENTITY, item=item))
        self.assertGreater(len(drawn["frames"]), 1)
        before = len(fake.frames())
        res = result(await self.start(item))
        self.assertTrue(res["preview_id"])
        self.assertTrue(await until(lambda: any(f[:5] == bytes.fromhex("3305049201") for f in fake.frames()[before:])))
        self.assertEqual(lamp.state.active["kind"], "native")
        self.fire()
        await self.drain_tasks(lamp, fake)
        self.assertNotEqual((lamp.state.active or {}).get("kind"), "native")
