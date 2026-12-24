"""The AI looks, without lamps or network: colour maths, the spec validator, the rules engine,
themes, tolerant JSON reading and the static render."""

from __future__ import annotations

from datetime import date
import io
import json
import unittest

from custom_components.librevee.ai import engine, palette as pal, themes
from custom_components.librevee.ai.engine import Context
from custom_components.librevee.ai.providers.base import parse_model_json
from custom_components.librevee.ai.spec import (
    CAPABILITIES,
    derive_spec,
    palette_rgb,
    spec_from_model,
    validate_spec,
)

CTX = Context(daypart="evening", night=False, season="autumn", today=date(2026, 10, 20))
NIGHT = Context(daypart="night", night=True, season="winter", today=date(2026, 1, 5))


def valid(spec: dict, sku: str, **kw):
    return validate_spec(spec, sku, **kw)


class PaletteTest(unittest.TestCase):
    def test_hex_and_oklab_round_trip(self) -> None:
        self.assertEqual(pal.parse_hex("#F80"), (255, 136, 0))
        self.assertEqual(pal.parse_hex("ff8800"), (255, 136, 0))
        self.assertIsNone(pal.parse_hex("#12345"))
        self.assertIsNone(pal.parse_hex(5))
        for rgb in ((0, 0, 0), (255, 255, 255), (200, 30, 90), (12, 200, 140)):
            back = pal.oklab_to_rgb(pal.rgb_to_oklab(rgb))
            self.assertLessEqual(max(abs(a - b) for a, b in zip(rgb, back)), 1)

    def test_gradient_hits_its_ends_and_lch_stays_in_gamut(self) -> None:
        g = pal.gradient([(255, 0, 0), (0, 0, 255)], 5)
        self.assertEqual((g[0], g[-1]), ((255, 0, 0), (0, 0, 255)))
        self.assertEqual(len(g), 5)
        for hue in range(0, 360, 30):
            rgb = pal.from_lch(0.7, 0.5, hue)  # absurd chroma is pulled back into range
            self.assertTrue(all(0 <= c <= 255 for c in rgb))

    def test_white_kelvin_round_trip(self) -> None:
        for k in (2700, 4000, 6500):
            self.assertLessEqual(abs(pal.rgb_to_kelvin(pal.kelvin_to_rgb(k), 2000, 9000) - k), 200)


class SpecTest(unittest.TestCase):
    def spec(self, **over):
        base = derive_spec(
            name="N", reason="r", entries=[{"hex": "#ff0000"}, {"hex": "#00ff00"}, {"hex": "#0000ff"}],
            layout="gradient", energy="medium", brightness_pct=80, sku="H60B0",
        )
        base.update(over)
        return base

    def test_kelvin_is_clamped_per_lamp(self) -> None:
        raw = self.spec(palette=[{"kelvin": 1500}, {"kelvin": 12000}])
        spec, report = valid(raw, "H60B0")
        self.assertEqual([e["kelvin"] for e in spec["palette"]], [2700, 6500])
        self.assertIn("kelvin", report["clamped"])
        spec, _ = valid(raw, "H6072")
        self.assertEqual([e["kelvin"] for e in spec["palette"]], [2000, 9000])

    def test_brightness_floor_and_night_clamp(self) -> None:
        self.assertEqual(valid(self.spec(brightness_pct=0), "H60B0")[0]["brightness_pct"], 5)
        spec, report = valid(self.spec(brightness_pct=100, palette=[{"kelvin": 6500}, {"hex": "#fff"}]), "H60B0", night=True)
        self.assertEqual(spec["brightness_pct"], 40)
        self.assertEqual(spec["palette"][0]["kelvin"], 4000)  # no cold white at night
        self.assertIn("brightness_pct", report["clamped"])

    def test_never_three_parts_lit(self) -> None:
        raw = self.spec()
        for p in raw["parts"].values():
            p["on"] = True
        spec, report = valid(raw, "H60B0")
        self.assertEqual([k for k, p in spec["parts"].items() if p["on"]], ["body", "projector"])
        self.assertTrue(any("base" in d for d in report["dropped"]))
        raw["parts"]["body"]["on"] = False  # projector + base is a legal pair
        spec, _ = valid(raw, "H60B0")
        self.assertEqual([k for k, p in spec["parts"].items() if p["on"]], ["projector", "base"])

    def test_lamp_without_parts_drops_them_and_unknown_motion_is_shown_still(self) -> None:
        raw = self.spec()
        raw["parts"]["body"]["motion"] = {"type": "flow", "speed": 50}
        spec, report = valid(raw, "H6072")
        self.assertEqual(list(spec["parts"]), ["body"])
        self.assertEqual(spec["parts"]["body"]["motion"], {"type": "flow", "speed": 50, "depth": 50})
        self.assertTrue(any("projector" in d for d in report["dropped"]))
        raw["parts"]["body"]["motion"] = {"type": "ripple"}  # the body has no ripple
        spec, report = valid(raw, "H6072")
        self.assertEqual(spec["parts"]["body"]["motion"], {"type": "none"})
        self.assertTrue(any("ripple" in a for a in report["approximated"]))

    def test_colour_names_hex_and_garbage(self) -> None:
        raw = self.spec(palette=["Red", "#0F0", "not a colour", {"hex": "#00f"}, 7])
        spec, report = valid(raw, "H6072")
        self.assertEqual([e["hex"] for e in spec["palette"]], ["#e8343c", "#00ff00", "#0000ff"])
        self.assertEqual(report["dropped"].count("palette colour"), 2)
        with self.assertRaises(ValueError):
            valid(self.spec(palette=["nope"]), "H6072")
        with self.assertRaises(ValueError):
            valid("x", "H6072")

    def test_model_output_is_derived_and_clamped(self) -> None:
        raw = {
            "name": "x" * 90, "reason": "y" * 300, "palette": ["#112233", "#445566"],
            "layout": "swirl", "energy": "extreme", "motion": "flow", "brightness_pct": 500,
        }
        spec, _ = spec_from_model(raw, "H60B0")
        self.assertEqual(len(spec["name"]), 40)
        self.assertEqual(spec["layout"] if "layout" in spec else spec["parts"]["body"]["look"]["type"], "gradient")
        self.assertEqual(spec["energy"], "medium")
        self.assertEqual(spec["brightness_pct"], 100)
        self.assertEqual(spec["parts"]["body"]["motion"]["type"], "flow")
        with self.assertRaises(ValueError):
            spec_from_model({"palette": []}, "H60B0")
        with self.assertRaises(ValueError):
            spec_from_model([], "H60B0")


class EngineTest(unittest.TestCase):
    def test_every_seed_validates_for_both_lamps_without_clamping(self) -> None:
        for sku in CAPABILITIES:
            for seed in range(60):
                for wild in engine.WILDNESS:
                    raw = engine.generate(sku=sku, ctx=CTX, seed=seed, wildness=wild)
                    spec, report = validate_spec(raw, sku)
                    self.assertEqual(report, {"clamped": [], "dropped": [], "approximated": []}, (sku, seed, wild))
                    self.assertGreaterEqual(len(spec["palette"]), 3)
                    rgb = [palette_rgb(e) for e in spec["palette"]]
                    gaps = [pal.distance(a, b) for i, a in enumerate(rgb) for b in rgb[i + 1:]]
                    self.assertGreater(min(gaps), 0.02, (seed, rgb))  # colours are really different

    def test_same_seed_same_result_other_seed_other_result(self) -> None:
        a = engine.generate(sku="H60B0", ctx=CTX, seed=7)
        self.assertEqual(a, engine.generate(sku="H60B0", ctx=CTX, seed=7))
        self.assertNotEqual(a["palette"], engine.generate(sku="H60B0", ctx=CTX, seed=8)["palette"])
        self.assertEqual(
            engine.generate(sku="H60B0", ctx=CTX, seed=7)["palette"],
            engine.generate(sku="H6072", ctx=CTX, seed=7)["palette"],
        )  # one palette serves both lamps

    def test_night_is_dim_and_calm(self) -> None:
        for seed in range(30):
            spec, _ = validate_spec(engine.generate(sku="H6072", ctx=NIGHT, seed=seed), "H6072", night=True)
            self.assertLessEqual(spec["brightness_pct"], 40)
            self.assertEqual(spec["energy"], "calm")

    def test_themes_use_their_palettes_and_limits(self) -> None:
        for theme in themes.load_themes():
            for seed in range(3):
                raw = engine.generate(sku="H60B0", ctx=CTX, seed=seed, mode="theme", theme_id=theme["id"])
                spec, _ = validate_spec(raw, "H60B0")
                self.assertIn([e["hex"] for e in spec["palette"]], [[c.lower() for c in p["colors"]] for p in theme["palettes"]])
                low, high = theme["brightness"]
                self.assertTrue(low <= spec["brightness_pct"] <= high or spec["brightness_pct"] == 5)
        # romance is tasteful: low and warm, never a bright pure red
        for seed in range(20):
            spec, _ = validate_spec(engine.generate(sku="H60B0", ctx=CTX, seed=seed, mode="theme", theme_id="romance"), "H60B0")
            self.assertLessEqual(spec["brightness_pct"], 50)

    def test_prompt_finds_a_theme_or_the_colours_named(self) -> None:
        raw = engine.generate(sku="H6072", ctx=CTX, seed=1, mode="prompt", prompt="spooky halloween party")
        self.assertEqual(raw["theme"], "halloween")
        raw = engine.generate(sku="H6072", ctx=CTX, seed=1, mode="prompt", prompt="teal and orange")
        hues = [pal.to_lch(palette_rgb(e))[2] for e in raw["palette"]]
        self.assertTrue(any(160 < h < 210 for h in hues), hues)
        self.assertTrue(any(30 < h < 70 for h in hues), hues)

    def test_words_inside_other_words_are_not_requests(self) -> None:
        for text in ("something nice for dinner", "a rainbow", "a holiday", "calm blue colors"):
            theme = themes.match_prompt(text)
            self.assertNotIn(theme and theme["id"], ("winter", "rainy", "holi"), text)
        self.assertEqual(themes.find_word("i am tired", "red"), -1)
        self.assertEqual(themes.find_word("a reddish glow", "red"), 2)

    def test_energy_sets_the_speed_of_a_model_look(self) -> None:
        def speed(energy: str) -> int:
            raw = {"palette": ["#112233", "#445566"], "motion": "Flow", "energy": energy}
            return spec_from_model(raw, "H6072")[0]["parts"]["body"]["motion"]["speed"]

        self.assertLess(speed("calm"), speed("medium"))
        self.assertLess(speed("medium"), speed(" Lively "))

    def test_variations_keep_a_model_looks_own_stops(self) -> None:
        raw = {
            "palette": ["#ff0000", "#0000ff"],
            "stops": [{"pos": 0.0, "color": [0, 0, 255]}, {"pos": 0.2, "color": [255, 0, 0]}],
        }
        base = spec_from_model(raw, "H6072", hd=True)[0]
        again = engine.generate(
            sku="H6072", ctx=CTX, seed=2, mode="refine", base_spec=base, refine="brighter", hd=True
        )
        self.assertEqual(again["stops"], base["stops"])

    def test_echo_keeps_the_base_colour_of_spots(self) -> None:
        look = {"type": "spots", "colors": [0, 1, 2], "spread": "along"}
        flipped = engine.echo({"parts": {"body": {"look": look}}})
        self.assertEqual(flipped["parts"]["body"]["look"]["colors"], [0, 2, 1])

        base = engine.generate(sku="H60B0", ctx=CTX, seed=3)
        warmer = engine.generate(sku="H60B0", ctx=CTX, seed=4, mode="refine", base_spec=base, refine="make it warmer and dimmer")
        self.assertLess(warmer["brightness_pct"], base["brightness_pct"])
        self.assertNotEqual(warmer["palette"], base["palette"])
        locked = engine.generate(sku="H60B0", ctx=CTX, seed=5, mode="similar", base_spec=base, lock=[0, 1, 2])
        self.assertEqual(locked["palette"][:3], base["palette"][:3])  # the locked three stay
        similar = engine.generate(sku="H60B0", ctx=CTX, seed=5, mode="similar", base_spec=base)
        self.assertNotEqual(similar["palette"], base["palette"])
        for a, b in zip(similar["palette"], base["palette"]):
            self.assertLess(pal.distance(palette_rgb(a), palette_rgb(b)), 0.2)  # still a relative

    def test_pair_partners(self) -> None:
        spec, _ = validate_spec(engine.generate(sku="H6072", ctx=CTX, seed=2), "H6072")
        comp = engine.complement(spec)
        self.assertNotEqual(comp["palette"], spec["palette"])
        echoed = engine.echo(spec)
        self.assertEqual(echoed["parts"]["body"]["look"]["colors"], spec["parts"]["body"]["look"]["colors"][::-1])

    def test_photo_palette(self) -> None:
        from PIL import Image

        img = Image.new("RGB", (40, 40), (200, 30, 40))
        for x in range(20, 40):
            for y in range(40):
                img.putpixel((x, y), (20, 60, 200))
        buf = io.BytesIO()
        img.save(buf, "JPEG")
        colours = engine.photo_palette(buf.getvalue())
        hues = sorted(round(pal.to_lch(c)[2]) for c in colours)
        self.assertGreaterEqual(len(colours), 2)
        self.assertTrue(any(h < 50 or h > 330 for h in hues) and any(220 < h < 290 for h in hues), hues)
        with self.assertRaises(ValueError):
            engine.photo_palette(b"not an image")

    def test_photo_palette_refuses_oversized_input_before_decoding(self) -> None:
        from unittest.mock import patch

        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (40, 40), (200, 30, 40)).save(buf, "PNG")
        with patch.object(engine, "PHOTO_MAX_BYTES", 10), self.assertRaisesRegex(ValueError, "too large"):
            engine.photo_palette(buf.getvalue())
        with patch.object(engine, "PHOTO_MAX_PIXELS", 100), self.assertRaisesRegex(ValueError, "too many pixels"):
            engine.photo_palette(buf.getvalue())


class ThemesTest(unittest.TestCase):
    def test_windows(self) -> None:
        xmas = themes.get_theme("christmas")
        self.assertEqual(themes.window(xmas, date(2026, 12, 20))["days_left"], 5)
        self.assertIsNone(themes.window(xmas, date(2026, 7, 1)))
        self.assertIsNotNone(themes.window(xmas, date(2026, 12, 26)))  # one day after
        self.assertIsNone(themes.window(xmas, date(2026, 12, 27)))
        self.assertEqual(themes.easter(2026), date(2026, 4, 5))
        self.assertIsNotNone(themes.window(themes.get_theme("easter"), date(2026, 4, 1)))
        self.assertEqual(themes._event_date(themes.get_theme("thanksgiving")["when"], 2026), date(2026, 11, 26))

    def test_seasons_flip_in_the_south_and_unknown_years_are_silent(self) -> None:
        summer = themes.get_theme("summer")
        self.assertIsNotNone(themes.window(summer, date(2026, 7, 10)))
        self.assertIsNone(themes.window(summer, date(2026, 7, 10), southern=True))
        self.assertIsNotNone(themes.window(summer, date(2026, 1, 10), southern=True))
        self.assertIsNone(themes.window(themes.get_theme("diwali"), date(2040, 11, 1)))

    def test_prompt_matching_and_scene_names(self) -> None:
        self.assertEqual(themes.match_prompt("a cosy fireplace evening")["id"], "cozy")
        self.assertIsNone(themes.match_prompt("zzz"))

        class S:
            def __init__(self, name):
                self.name = name

        found = themes.scene_names(themes.get_theme("christmas"), [S("Classic Christmas"), S("Ocean"), S("Candy\xa0Cane")])
        self.assertEqual(found, ["Classic Christmas", "Candy\xa0Cane"])

    def test_data_is_well_formed(self) -> None:
        ids = [t["id"] for t in themes.load_themes()]
        self.assertEqual(len(ids), len(set(ids)))
        for t in themes.load_themes():
            self.assertIn(t["group"], ("holidays", "moods", "seasons", "moments"))
            for p in t["palettes"]:
                self.assertTrue(all(pal.parse_hex(c) for c in p["colors"]), t["id"])


class ParseModelJsonTest(unittest.TestCase):
    GOOD = {"name": "A", "palette": ["#112233", "#445566"]}

    def test_tolerated_shapes(self) -> None:
        text = json.dumps(self.GOOD)
        for answer in (
            text,
            f"```json\n{text}\n```",
            f"Sure! Here you go:\n{text}\nEnjoy.",
            text[:-1] + ",}",
            '{"name": "A", "palette": ["#112233", "#445566"',  # cut off by max_tokens
            '{"name": "A", "palette": ["#112233", "#445566"], "reason": "half a sen',
            self.GOOD,
        ):
            self.assertEqual(parse_model_json(answer)["palette"], ["#112233", "#445566"], answer)

    def test_hopeless_answers(self) -> None:
        for answer in ("I cannot do that.", "", "[1, 2]", None, 5):
            with self.assertRaises(ValueError):
                parse_model_json(answer)
