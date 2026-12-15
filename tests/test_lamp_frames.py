"""Golden bytes for every Govee lamp frame builder (checked against frames the real app sent)."""

from __future__ import annotations

import base64
import unittest

from custom_components.librevee import frames as fr

# Cached `exampleEffect` of the H6072 in the app: an `a3` stream of 8 parts, then the selector.
APP_SCENE_STREAM = [
    "a300010802032c00020f0a0002864301a71414e1",
    "a301864403a614140181140582723ddc4f12d5cd",
    "a3029b70750f0be26a100400f21000fd002650ce",
    "a30300000102018b0001ea141402ed1405be1694",
    "a3040be4a113302b2fdae1d5f3d7461100fd00ae",
    "a30500f600265500000102018b0001e814140241",
    "a306ed1405be160be4a113302b2fdae1d5f3d752",
    "a3ff461300fd0000800000000000000000000074",
]
APP_SCENE_SELECT = "33050492010000000000000000000000000000a1"


def hexed(frame: bytes) -> str:
    return frame.hex()


class FrameTest(unittest.TestCase):
    def test_xor_checksum_and_padding(self) -> None:
        frame = fr.xor_frame(bytes([0x33, 0x01, 0x01]))
        self.assertEqual(len(frame), 20)
        self.assertEqual(frame[19], 0x33)  # 33 ^ 01 ^ 01
        with self.assertRaises(ValueError):
            fr.xor_frame(bytes(20))

    def test_zone_power(self) -> None:
        self.assertEqual(hexed(fr.zone_power(fr.ZONE_RIPPLE, True)), "3330010100000000000000000000000000000003")
        self.assertEqual(hexed(fr.zone_power(fr.ZONE_BOTTOM, False)), "3330030000000000000000000000000000000000")

    def test_ripple(self) -> None:
        self.assertEqual(hexed(fr.ripple_color((255, 174, 84), 2700)), "33052c0101ffae540a8c00000000000000000099")
        self.assertEqual(hexed(fr.ripple_color((255, 0, 0), None)), "33052c0101ff00000000000000000000000000e5")
        self.assertEqual(hexed(fr.ripple_brightness(100)), "33052c010264000000000000000000000000007d")
        self.assertEqual(hexed(fr.ripple_speed(40)), "33052c0103280000000000000000000000000030")
        self.assertEqual(hexed(fr.ripple_speed(100)), "33052c01036400000000000000000000000000" + "7c")

    def test_side_mask_is_one_byte_bit_per_slot(self) -> None:
        self.assertEqual(fr.side_segment_mask([1]), 0x02)
        self.assertEqual(fr.side_segment_mask(list(range(8))), 0xFF)
        self.assertEqual(hexed(fr.side_color((255, 0, 0), None, fr.side_segment_mask([1]))), "33052c0201ff00000000020000000000000000e4")
        self.assertEqual(hexed(fr.side_color((255, 174, 84), 2700, 0xFF)), "33052c0201ffae540a8cff000000000000000065")
        self.assertEqual(hexed(fr.side_brightness(52, 0xFF)), "33052c020234ff000000000000000000000000d1")

    def test_bottom_is_white_only_and_clamped(self) -> None:
        self.assertEqual(hexed(fr.bottom_color_temp(2700)), "33052c03010a8c0000000000000000000000009e")
        # 9000 K would black the lamp out: clamped to 6500 (0x1964)
        self.assertEqual(hexed(fr.bottom_color_temp(9000)), "33052c0301196400000000000000000000000065")
        self.assertEqual(fr.bottom_color_temp(1000), fr.bottom_color_temp(2700))
        self.assertEqual(hexed(fr.bottom_brightness(100)), "33052c030264000000000000000000000000007f")

    def test_h6072_segments(self) -> None:
        self.assertEqual(fr.lyra_segment_mask([1]), 0x40)  # 2nd from the top
        self.assertEqual(fr.lyra_segment_mask([0]), 0x80)
        self.assertEqual(
            hexed(fr.segments_color((255, 0, 0), None, (0, 0, 0), 0x40)),
            "33051501ff00000000000000400000000000009d",
        )
        self.assertEqual(
            hexed(fr.segments_color(None, 2700, (255, 174, 84), 0xFF)),
            "330515010000000a8cffae54ff0000000000005e",
        )
        self.assertEqual(hexed(fr.segments_brightness(50, 0x80)), "3305150232800000000000000000000000000093")

    def test_music_and_master_brightness(self) -> None:
        self.assertEqual(hexed(fr.music(3, 50)), "3305130332000000000000000000000000000014")
        self.assertEqual(hexed(fr.music_h6072(0, 50, b"\x00")), "33050f003200000000000000000000000000000b")
        self.assertEqual(hexed(fr.music_h6072(4, 60, b"\x01\x00")), "33050f043c010000000000000000000000000000")
        self.assertEqual(hexed(fr.gradient(True)), "33a3010000000000000000000000000000000091")
        self.assertEqual(hexed(fr.gradient(False)), "33a3000000000000000000000000000000000090")
        self.assertEqual(hexed(fr.master_brightness(57)), "330439000000000000000000000000000000000e")

    def test_parse_frame(self) -> None:
        good = "33 30 01 01 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 03"
        self.assertEqual(fr.parse_frame(good), fr.zone_power(1, True))
        self.assertEqual(fr.parse_frame("33 30 01 01"), fr.zone_power(1, True))  # checksum added
        with self.assertRaises(ValueError):
            fr.parse_frame(good[:-2] + "04")
        with self.assertRaises(ValueError):
            fr.parse_frame("zz")
        with self.assertRaises(ValueError):
            fr.parse_frame("33 30 " * 12)


class SceneStreamTest(unittest.TestCase):
    def test_stream_matches_the_apps_own_frames(self) -> None:
        raw = [bytes.fromhex(h) for h in APP_SCENE_STREAM]
        stream = b"".join(f[2:19] for f in raw)
        self.assertEqual(stream[:3], bytes([1, 8, 2]))  # 01 <parts> 02
        param = base64.b64encode(stream[3:]).decode()
        built = fr.scene_frames(param, 0x0192)
        self.assertEqual([hexed(f) for f in built[:-1]], APP_SCENE_STREAM)
        self.assertEqual(hexed(built[-1]), APP_SCENE_SELECT)

    def test_part_indexes_and_counts(self) -> None:
        param = base64.b64encode(bytes(range(40))).decode()  # 43 bytes with header -> 3 parts
        built = fr.scene_frames(param, 0x1234)
        self.assertEqual([f[1] for f in built[:-1]], [0x00, 0x01, 0xFF])
        self.assertEqual(built[0][2:5], bytes([1, 3, 2]))
        self.assertEqual(built[-1][:5], bytes([0x33, 0x05, 0x04, 0x34, 0x12]))
        for f in built:
            self.assertEqual(fr.xor_frame(f[:19]), f)

    def test_empty_parameter_sends_only_the_selector(self) -> None:
        self.assertEqual([hexed(f) for f in fr.scene_frames("", 0x0192)], [APP_SCENE_SELECT])
        self.assertEqual(len(fr.scene_frames(None, 5)), 1)

    def test_bad_parameter(self) -> None:
        with self.assertRaises(ValueError):
            fr.scene_frames("!!!", 1)
        with self.assertRaises(ValueError):
            fr.scene_frames(base64.b64encode(bytes(5000)).decode(), 1)


def h6095_param(layers: list[bytes]) -> bytes:
    """A made-up parameter in the decoded H6095 layout: `50 LL 00 00 NN 00 (len body)…`."""
    body = bytes([0, 0, len(layers), 0]) + b"".join(bytes([len(x) - 1]) + x for x in layers)
    return bytes([0x50, len(body) - 1]) + body


class H6095SceneFramesTest(unittest.TestCase):
    """Prepared, unused (the model is unverified): what the app code says the frames are."""

    LAYER = bytes([0, 1, 0, 0, 0, 19, 0x7F, 0, 3, 0, 0x64, 0, 3]) + bytes(range(9)) + bytes(8)  # 30 bytes

    def test_stream_is_opcode_58_without_the_marker_byte(self) -> None:
        param = h6095_param([self.LAYER])
        built = fr.h6095_scene_frames(param, 19516)
        self.assertEqual(built[:-1], fr.stream_frames(0x58, param[1:]))
        self.assertEqual(built[0][:6], bytes([0xA3, 0x00, 0x01, len(built) - 1, 0x58, param[1]]))
        self.assertEqual(built[-2][1], 0xFF)

    def test_selector_has_the_extra_bytes(self) -> None:
        built = fr.h6095_scene_frames(h6095_param([self.LAYER]), 19516)
        self.assertEqual(built[-1], fr.xor_frame(bytes([0x33, 0x05, 0x04, 19516 & 0xFF, 19516 >> 8, 0x00, 0xFF])))
        self.assertEqual(fr.select_scene_h6095(0x1234)[:7], bytes([0x33, 0x05, 0x04, 0x34, 0x12, 0x00, 0xFF]))

    def test_other_models_keep_their_streams(self) -> None:
        h6072 = base64.b64encode(bytes([0x02] + [0] * 30)).decode()
        self.assertEqual(fr.scene_frames(h6072, 7)[0][4], 0x02)

    def test_rejects_what_is_not_an_h6095_parameter(self) -> None:
        good = h6095_param([self.LAYER])
        for bad in (b"", b"\x50", b"\x51" + good[1:], good[:-1], good + b"\x00"):
            with self.assertRaises(ValueError, msg=bad.hex()):
                fr.h6095_scene_frames(bad, 1)


if __name__ == "__main__":
    unittest.main()
