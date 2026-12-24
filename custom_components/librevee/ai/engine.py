"""The rules engine: seeded palettes from colour harmony, no model and no network needed.

It is the fallback for every AI failure and the whole generator when no AI is configured. Same
seed, same inputs, same result. Pure Python, well under 50 ms.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import random
import re
from typing import Any

from . import palette as pal
from . import themes
from .spec import COLOR_NAMES, ENERGIES, clean_stops, derive_spec, palette_rgb

CANDIDATES = 24
WILDNESS = ("calm", "balanced", "wild")
PHOTO_MAX_BYTES = 8 * 1024 * 1024  # an uploaded photo is capped at 2 MB; this guards other callers
PHOTO_MAX_PIXELS = 24_000_000  # the header's width x height, checked before anything is decoded

_TEMPLATES = {
    "calm": ("analogous", "mono"),
    "balanced": ("analogous", "complement", "split"),
    "wild": ("triad", "split", "complement", "tetrad"),
}
_OFFSETS = {
    "mono": (0, 0, 0, 0),
    "analogous": (0, 25, -25, 50),
    "complement": (0, 180, 20, 160),
    "split": (0, 150, 210, 30),
    "triad": (0, 120, 240, 60),
    "tetrad": (0, 90, 180, 270),
}
_LAYOUTS = {
    "calm": ("gradient", "gradient", "solid"),
    "balanced": ("gradient", "bands", "gradient"),
    "wild": ("bands", "spots", "gradient", "bands"),
}
_NOUNS = (  # by hue family, starting at red
    ("Ember", "Cherry", "Poppy"),
    ("Amber", "Marmalade", "Sunset"),
    ("Honey", "Daybreak", "Saffron"),
    ("Meadow", "Fern", "Moss"),
    ("Lagoon", "Jade", "Tide"),
    ("Harbour", "Ice", "Glacier"),
    ("Midnight", "Indigo", "Dusk"),
    ("Orchid", "Plum", "Twilight"),
    ("Blush", "Rose", "Peony"),
)
_ADJECTIVES = ("Quiet", "Soft", "Golden", "Velvet", "Bright", "Hazy", "Slow", "Electric", "Lazy", "Warm")
_MODIFIERS = {
    "warm": ("warmer", "warm"),
    "cool": ("cooler", "cool"),
}


@dataclass
class Context:
    """What the lamp's surroundings say (all coarse, nothing identifying)."""

    daypart: str = "day"  # morning | day | evening | night
    night: bool = False
    season: str = "summer"
    weather: str | None = None
    southern: bool = False
    today: date = field(default_factory=date.today)


def _anchor_hue(rng: random.Random, ctx: Context) -> float:
    if ctx.night or ctx.daypart == "evening":
        return rng.choice([rng.uniform(10, 60), rng.uniform(300, 350)])
    if ctx.daypart == "morning":
        return rng.choice([rng.uniform(30, 75), rng.uniform(190, 230)])
    if ctx.weather in ("rainy", "pouring", "lightning-rainy", "snowy"):
        return rng.uniform(200, 260)
    return rng.uniform(0, 360)


def _hue_name(rng: random.Random, hue: float) -> str:
    family = _NOUNS[int(((hue + 20) % 360) / 40) % len(_NOUNS)]
    return f"{rng.choice(_ADJECTIVES)} {rng.choice(family)}"


def _build(rng: random.Random, hue: float, template: str, chroma_scale: float, n: int) -> list[pal.Rgb]:
    offsets = list(_OFFSETS[template])
    out: list[pal.Rgb] = []
    for i in range(n):
        off = offsets[i % len(offsets)] + rng.uniform(-8, 8)
        # dominant colour deeper, the accent lighter and livelier (roughly 60-30-10)
        lightness = (0.58, 0.68, 0.78, 0.72, 0.64)[i % 5] + rng.uniform(-0.04, 0.04)
        chroma = (0.12, 0.14, 0.17, 0.15, 0.13)[i % 5] * chroma_scale * rng.uniform(0.85, 1.15)
        out.append(pal.from_lch(lightness, chroma, hue + off))
    return out


def _score(colours: list[pal.Rgb], target_chroma: float) -> float:
    if len(colours) < 2:
        return 0.0
    gaps = [pal.distance(a, b) for i, a in enumerate(colours) for b in colours[i + 1 :]]
    chromas = [pal.to_lch(c)[1] for c in colours]
    lights = [pal.to_lch(c)[0] for c in colours]
    distinct = min(gaps)
    muddy = 1.0 if max(lights) - min(lights) < 0.06 else 0.0
    return (
        min(distinct, 0.12) * 4
        - abs(sum(chromas) / len(chromas) - target_chroma) * 3
        - muddy
        + (max(lights) - min(lights))
    )


def _best_of(rng: random.Random, hue_for, wildness: str, n_colours: int) -> tuple[list[pal.Rgb], float]:
    scale = {"calm": 0.8, "balanced": 1.0, "wild": 1.25}[wildness]
    target = 0.13 * scale
    best: tuple[float, list[pal.Rgb], float] | None = None
    for _ in range(CANDIDATES):
        hue = hue_for()
        colours = _build(rng, hue, rng.choice(_TEMPLATES[wildness]), scale, n_colours)
        score = _score(colours, target) + rng.uniform(0, 0.05)
        if best is None or score > best[0]:
            best = (score, colours, hue)
    assert best is not None
    return best[1], best[2]


def _brightness(rng: random.Random, ctx: Context, theme: dict[str, Any] | None) -> int:
    if theme and theme.get("brightness"):
        low, high = theme["brightness"]
    else:
        low, high = {"night": (15, 35), "evening": (35, 65), "morning": (40, 70), "day": (60, 90)}[
            "night" if ctx.night else ctx.daypart
        ]
    return rng.randint(low, high)


def _energy(wildness: str, ctx: Context, theme: dict[str, Any] | None) -> str:
    if theme and theme.get("energy") in ENERGIES:
        return theme["energy"]
    if ctx.night:
        return "calm"
    return {"calm": "calm", "balanced": "medium", "wild": "lively"}[wildness]


def _has_word(text: str, words: tuple[str, ...]) -> bool:
    return any(themes.find_word(text, w) >= 0 for w in words)


_BRIGHTER = ("brighter", "lighter", "brighten")


def asks_brightness(text: str) -> bool:
    """True when a request says itself how bright: "brighter", or a percentage."""
    text = text.lower()
    return _has_word(text, _BRIGHTER) or re.search(r"\d\s*(%|percent)", text) is not None


def _prompt_colours(text: str) -> list[pal.Rgb]:
    found = []
    for word, hex_ in COLOR_NAMES.items():
        at = themes.find_word(text, word)
        if at >= 0:
            found.append((at, pal.parse_hex(hex_)))
    return [c for _, c in sorted(found) if c]


def _entries(colours: list[pal.Rgb]) -> list[dict[str, Any]]:
    return [{"hex": pal.to_hex(c)} for c in colours]


_HD_WARM_KEYWORDS = (
    "cozy", "cosy", "warm", "fireplace", "fire", "firelight", "fireside", "hearth", "candle", "candlelight", "reading", "read",
    "autumn", "fall", "sunset", "golden", "amber", "honey", "hygge", "lounge", "date", "dinner",
)
_HD_MOTION_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("fire", "fireplace", "firelight", "fireside", "ember", "hearth", "campfire", "candle", "candlelight", "lava"), "embers"),
    (("aurora", "northern", "nebula", "cosmos", "galaxy", "twilight", "ocean", "sea", "lagoon"), "aurora"),
    (("rain", "rainfall", "storm", "drizzle", "shower", "waterfall"), "rain"),
    (("comet", "meteor", "shooting", "star", "laser", "race"), "comet"),
    (("prism", "rainbow", "crystal", "disco", "neon", "cyber", "party", "festival", "pride"), "prism"),
    (("music", "sound", "beat", "rhythm", "audio", "bass", "concert"), "sound"),
    (("twinkle", "sparkle", "starlight", "fairy", "christmas", "holiday", "snow", "snowfall"), "twinkle"),
    (("calm", "meditate", "sleep", "relax", "breathe", "zen", "reading"), "breathe"),
)


def _hd_pick_motion(
    rng: random.Random,
    *,
    prompt: str,
    theme: dict[str, Any] | None,
    wildness: str,
    ctx: Context,
    is_photo: bool,
) -> tuple[str, int]:
    """Choose a tasteful 132-LED HD motion and speed for the rules engine."""
    haystack = " ".join(
        part
        for part in (
            prompt.lower(),
            (theme["id"] + " " + theme["name"] + " " + theme.get("brief", "")).lower() if theme else "",
        )
        if part
    )
    for keywords, motion in _HD_MOTION_KEYWORDS:
        if _has_word(haystack, keywords):
            speed = {"calm": 28, "balanced": 48, "wild": 72}[wildness]
            if ctx.night:
                speed = min(speed, 35)
            return motion, speed
    if ctx.weather in ("rainy", "pouring", "lightning-rainy"):
        return "rain", 38 if not ctx.night else 25
    if is_photo:
        return rng.choice(("aurora", "flow", "breathe")), 35
    if ctx.night:
        return rng.choice(("aurora", "breathe", "embers", "none")), 26
    pool = {
        "calm": ("aurora", "breathe", "embers", "flow"),
        "balanced": ("aurora", "embers", "flow", "rain", "prism", "comet"),
        "wild": ("prism", "comet", "embers", "aurora", "chase", "twinkle"),
    }[wildness]
    speed = {"calm": 28, "balanced": 48, "wild": 72}[wildness]
    return rng.choice(pool), speed


def _hd_white_blend(
    *,
    prompt: str,
    theme: dict[str, Any] | None,
    palette: list[pal.Rgb],
    energy: str,
    ctx: Context,
) -> dict[str, int]:
    """Add a subtle warm-white blend when the mood/theme benefits from natural white warmth."""
    haystack = " ".join(
        part
        for part in (
            prompt.lower(),
            (theme["id"] + " " + theme["name"] + " " + theme.get("brief", "")).lower() if theme else "",
        )
        if part
    )
    if _has_word(haystack, ("reading", "read", "study", "focus", "work")):
        return {"warm_white": 32, "cold_white": 0 if ctx.night else 18}
    if _has_word(haystack, _HD_WARM_KEYWORDS):
        return {"warm_white": 22 if energy == "calm" else 16, "cold_white": 0}
    # Check if the palette itself is predominantly warm (orange/gold/amber hues)
    warm_count = 0
    for rgb in palette:
        _, chroma, hue = pal.to_lch(rgb)
        if chroma < 0.08 or (hue <= 75 or hue >= 340):
            warm_count += 1
    if warm_count >= max(2, len(palette) - 1) and (ctx.daypart in ("evening", "morning") or energy == "calm"):
        return {"warm_white": 14, "cold_white": 0}
    return {"warm_white": 0, "cold_white": 0}


def _h60b0_hd_motor(
    *,
    prompt: str,
    motion: str,
    energy: str,
    ctx: Context,
) -> dict[str, Any]:
    """Choose a tasteful H60B0 Patch 2 custom ripple motor profile for the rules engine."""
    text = prompt.lower()
    if _has_word(text, ("pendulum", "sway", "oscillate", "wave", "ocean", "sea", "meditate", "zen")):
        return {"mode": "pendulum", "freq_hz": 20 if ctx.night else 26, "osc_period_s": 10}
    if _has_word(text, ("reverse", "backward", "rain", "storm")):
        return {"mode": "reverse", "freq_hz": 22 if ctx.night else 38, "osc_period_s": 6}
    if motion in ("aurora", "breathe", "embers") or energy == "calm" or ctx.night:
        return {"mode": "pendulum", "freq_hz": 20 if ctx.night else 28, "osc_period_s": 9}
    if motion == "rain":
        return {"mode": "reverse", "freq_hz": 36, "osc_period_s": 6}
    if motion in ("prism", "comet", "chase", "sound") or energy == "lively":
        return {"mode": "forward", "freq_hz": 75, "osc_period_s": 6}
    return {"mode": "forward", "freq_hz": 42, "osc_period_s": 6}


def _h60b0_hd_ripple_white(white_blend: dict[str, int], *, ctx: Context) -> dict[str, int]:
    """Mirror a gentle warm/cool white sheen into the H60B0 5-channel ceiling ripple."""
    ww = round(white_blend.get("warm_white", 0) * 0.75)
    cw = 0 if ctx.night else round(white_blend.get("cold_white", 0) * 0.5)
    return {"warm_white": max(0, min(100, ww)), "cold_white": max(0, min(100, cw))}


def generate(
    *,
    sku: str,
    ctx: Context,
    seed: int,
    mode: str = "surprise",
    prompt: str = "",
    theme_id: str | None = None,
    wildness: str = "balanced",
    base_spec: dict[str, Any] | None = None,
    refine: str = "",
    lock: list[int] | None = None,
    colours: list[pal.Rgb] | None = None,
    hd: bool = False,
) -> dict[str, Any]:
    """One unvalidated spec. `colours` (from a photo) replaces the generated palette."""
    rng = random.Random(seed)
    wildness = wildness if wildness in WILDNESS else "balanced"
    prompt = (prompt or "").strip()[:300]
    if base_spec and mode in ("similar", "refine"):
        return _from_base(rng, sku, ctx, base_spec, mode, refine, lock or [], hd=hd)

    theme = themes.get_theme(theme_id) if theme_id else None
    if theme is None and prompt and len(_prompt_colours(prompt.lower())) < 2:
        theme = themes.match_prompt(prompt)  # two named colours beat a theme word
    name = reason = ""
    layout = rng.choice(_LAYOUTS[wildness])
    if colours:
        palette = colours[:5]
        name, reason = "From your photo", "Colours picked from your photo."
        layout = "gradient"
    elif theme:
        choice = rng.choice(theme["palettes"])
        palette = [pal.parse_hex(c) or (255, 255, 255) for c in choice["colors"]]
        name = choice["name"]
        reason = f"{name} for {theme['name'].lower()}."[:90]
        if len(palette) <= 2 and wildness == "wild":
            layout = "bands"
    else:
        wanted = _prompt_colours(prompt.lower()) if prompt else []
        n = rng.choice((3, 3, 4)) if wildness != "calm" else 3
        if wanted:
            hues = [pal.to_lch(c)[2] for c in wanted]
            palette, _ = _best_of(rng, lambda: rng.choice(hues), wildness, n)
            palette = wanted[:2] + palette[len(wanted[:2]) :]
            name = prompt[:40].capitalize()
            reason = "Built around the colours you asked for."
        else:
            warm = any(w in prompt.lower() for w in _MODIFIERS["warm"])
            cool = any(w in prompt.lower() for w in _MODIFIERS["cool"])
            if warm:
                hue_for = lambda: rng.uniform(5, 60)  # noqa: E731
            elif cool:
                hue_for = lambda: rng.uniform(180, 260)  # noqa: E731
            else:
                hue_for = lambda: _anchor_hue(rng, ctx)  # noqa: E731
            palette, hue = _best_of(rng, hue_for, wildness, n)
            name = prompt[:40].capitalize() if prompt else _hue_name(rng, hue)
            reason = {
                "night": "Low and easy on the eyes for the night.",
                "evening": "Warm tones for the evening.",
                "morning": "A gentle start to the morning.",
            }.get(ctx.daypart if not ctx.night else "night", "A fresh palette for the room.")
    energy = _energy(wildness, ctx, theme)
    brightness_pct = _brightness(rng, ctx, theme)
    if hd:
        motion, speed = _hd_pick_motion(
            rng,
            prompt=prompt,
            theme=theme,
            wildness=wildness,
            ctx=ctx,
            is_photo=bool(colours),
        )
        white_blend = _hd_white_blend(
            prompt=prompt,
            theme=theme,
            palette=palette,
            energy=energy,
            ctx=ctx,
        )
        ripple_wb = _h60b0_hd_ripple_white(white_blend, ctx=ctx) if sku == "H60B0" else None
        motor = (
            _h60b0_hd_motor(prompt=prompt, motion=motion, energy=energy, ctx=ctx)
            if sku == "H60B0"
            else None
        )
        return derive_spec(
            name=name,
            reason=reason,
            entries=_entries(palette),
            layout=layout,
            energy=energy,
            brightness_pct=brightness_pct,
            sku=sku,
            theme=theme["id"] if theme else None,
            motion=motion,
            speed=speed,
            hd=True,
            white_blend=white_blend,
            ripple_white_blend=ripple_wb,
            motor=motor,
            smooth=layout != "bands",
        )
    return derive_spec(
        name=name,
        reason=reason,
        entries=_entries(palette),
        layout=layout,
        energy=energy,
        brightness_pct=brightness_pct,
        sku=sku,
        theme=theme["id"] if theme else None,
    )


# -- similar and refine --------------------------------------------------------------------


def _shift(rgb: pal.Rgb, *, hue: float = 0.0, lightness: float = 0.0, chroma: float = 1.0) -> pal.Rgb:
    l, c, h = pal.to_lch(rgb)
    return pal.from_lch(l + lightness, c * chroma, h + hue)


def _toward(rgb: pal.Rgb, target: float, amount: float) -> pal.Rgb:
    l, c, h = pal.to_lch(rgb)
    diff = ((target - h + 180) % 360) - 180
    return pal.from_lch(l, c, h + max(-amount, min(amount, diff)))


def _from_base(
    rng: random.Random,
    sku: str,
    ctx: Context,
    base: dict[str, Any],
    mode: str,
    refine: str,
    lock: list[int],
    *,
    hd: bool = False,
) -> dict[str, Any]:
    entries = [dict(e) for e in base.get("palette") or [] if isinstance(e, dict)]
    if not entries:
        return generate(sku=sku, ctx=ctx, seed=rng.randrange(2**31), hd=hd)
    colours = [palette_rgb(e) for e in entries]
    before = list(colours)
    energy = base.get("energy") if base.get("energy") in ENERGIES else "medium"
    brightness = int(base.get("brightness_pct") or 70)
    text = refine.lower()
    body = base.get("parts", {}).get("body", {})
    layout = (body.get("look", {}) or {}).get("type") or "gradient"
    if layout == "white":
        layout = "gradient"
    free = [i for i in range(len(colours)) if i not in lock]
    if mode == "similar":
        for i in free:
            colours[i] = _shift(colours[i], hue=rng.uniform(-18, 18), lightness=rng.uniform(-0.04, 0.04))
    else:
        for i in free:
            c = colours[i]
            if "warmer" in text or "warm" in text:
                c = _toward(c, 45, 25)
            if "cooler" in text or "cool" in text:
                c = _toward(c, 235, 25)
            if any(w in text for w in ("vivid", "colourful", "colorful", "bolder")):
                c = _shift(c, chroma=1.25)
            if any(w in text for w in ("muted", "pastel", "softer", "less saturated")):
                c = _shift(c, chroma=0.75, lightness=0.03)
            if "darker" in text or "dimmer" in text:
                c = _shift(c, lightness=-0.08)
            colours[i] = c
        for word, hex_ in COLOR_NAMES.items():
            if f"more {word}" in text and free:
                colours[free[-1]] = pal.parse_hex(hex_) or colours[free[-1]]
        step = ENERGIES.index(energy)
        if any(w in text for w in ("calmer", "slower", "softer", "relax")):
            step -= 1
        if any(w in text for w in ("livelier", "faster", "energetic", "wilder")):
            step += 1
        energy = ENERGIES[max(0, min(2, step))]
        if any(w in text for w in ("darker", "dimmer", "dim")):
            brightness -= 20
        if any(w in text for w in _BRIGHTER):
            brightness += 20
    if hd:
        base_motion = (body.get("motion") or {}).get("type", "none")
        base_speed = (body.get("motion") or {}).get("speed")
        motion = base_motion
        if mode == "refine":
            for keywords, m_name in _HD_MOTION_KEYWORDS:
                if _has_word(text, keywords):
                    motion = m_name
                    break
            if any(w in text for w in ("still", "static", "no motion", "stop moving")):
                motion = "none"
        raw_wb = base.get("white_blend") if isinstance(base.get("white_blend"), dict) else {}
        ww = int(raw_wb.get("warm_white") or 0)
        cw = int(raw_wb.get("cold_white") or 0)
        if mode == "refine":
            if "warmer" in text or "warm white" in text:
                ww = min(100, ww + 15)
                cw = max(0, cw - 10)
            if "cooler" in text or "cool white" in text:
                cw = min(100, cw + 15)
                ww = max(0, ww - 10)
        ripple_wb: dict[str, int] | None = None
        motor: dict[str, Any] | None = None
        if sku == "H60B0":
            raw_rwb = (
                base.get("ripple_white_blend")
                if isinstance(base.get("ripple_white_blend"), dict)
                else {}
            )
            rww = int(raw_rwb.get("warm_white") or 0)
            rcw = int(raw_rwb.get("cold_white") or 0)
            if mode == "refine":
                if "warmer" in text or "warm white" in text:
                    rww = min(100, rww + 12)
                    rcw = max(0, rcw - 10)
                if "cooler" in text or "cool white" in text:
                    rcw = min(100, rcw + 12)
                    rww = max(0, rww - 10)
            ripple_wb = {"warm_white": rww, "cold_white": rcw}
            raw_m = base.get("motor") if isinstance(base.get("motor"), dict) else None
            motor = dict(raw_m) if raw_m else _h60b0_hd_motor(prompt=text, motion=motion, energy=energy, ctx=ctx)
            if mode == "refine":
                if "pendulum" in text or "oscillate" in text:
                    motor["mode"] = "pendulum"
                elif "reverse" in text:
                    motor["mode"] = "reverse"
                elif "forward" in text:
                    motor["mode"] = "forward"
                if any(w in text for w in ("calmer", "slower", "softer", "relax")):
                    motor["freq_hz"] = max(15, int(motor.get("freq_hz") or 40) - 15)
                if any(w in text for w in ("livelier", "faster", "energetic", "wilder")):
                    motor["freq_hz"] = min(180, int(motor.get("freq_hz") or 40) + 20)
        # A model's own stops keep their places; each takes the new colour of the palette entry it was.
        stops = [
            {"pos": s["pos"], "color": colours[min(range(len(before)), key=lambda i: pal.distance(before[i], s["color"]))]}
            for s in clean_stops(base.get("stops"))
        ]
        return derive_spec(
            name=str(base.get("name") or "Variation")[:40],
            reason=("A close variation." if mode == "similar" else f"Adjusted: {refine.strip()}"[:90]),
            entries=_entries(colours),
            layout=layout,
            energy=energy,
            brightness_pct=max(2 if sku == "H60B0" else 5, min(100, brightness)),
            sku=sku,
            theme=base.get("theme"),
            motion=motion,
            speed=int(base_speed) if base_speed is not None else {"calm": 28, "medium": 48, "lively": 72}[energy],
            hd=True,
            white_blend={"warm_white": ww, "cold_white": cw},
            ripple_white_blend=ripple_wb,
            motor=motor,
            smooth=base.get("smooth", layout != "bands"),
            stops=stops,
        )
    return derive_spec(
        name=str(base.get("name") or "Variation")[:40],
        reason=("A close variation." if mode == "similar" else f"Adjusted: {refine.strip()}"[:90]),
        entries=_entries(colours),
        layout=layout,
        energy=energy,
        brightness_pct=max(5, min(100, brightness)),
        sku=sku,
        theme=base.get("theme"),
    )


def complement(spec: dict[str, Any]) -> dict[str, Any]:
    """The partner look for a second lamp: every colour turned half way round the colour wheel."""
    out = dict(spec)
    out["palette"] = [
        {"hex": pal.to_hex(pal.rotate_hue(palette_rgb(e), 180)), "role": e.get("role")}
        if "hex" in e
        else dict(e)
        for e in spec["palette"]
    ]
    if isinstance(spec.get("stops"), list):
        rotated: list[dict[str, Any]] = []
        for s in spec["stops"]:
            if isinstance(s, dict) and isinstance(s.get("color"), (list, tuple)) and len(s["color"]) == 3:
                c = pal.rotate_hue((int(s["color"][0]), int(s["color"][1]), int(s["color"][2])), 180)
                rotated.append({"pos": s["pos"], "color": [c[0], c[1], c[2]]})
            else:
                rotated.append(dict(s))
        out["stops"] = rotated
    return out


def echo(spec: dict[str, Any]) -> dict[str, Any]:
    """The partner look that runs the other way: the same colours, reversed along the lamp."""
    out = {**spec, "parts": {k: dict(v) for k, v in spec["parts"].items()}}
    body = out["parts"].get("body")
    if body:
        look = dict(body["look"])
        kept = 1 if look.get("type") == "spots" else 0  # the first colour of "spots" is the base
        look["colors"] = look["colors"][:kept] + look["colors"][kept:][::-1]
        body["look"] = look
    if isinstance(spec.get("stops"), list):
        flipped = [
            {**s, "pos": round(1.0 - float(s["pos"]), 4)}
            if isinstance(s, dict) and "pos" in s
            else dict(s)
            for s in spec["stops"]
        ]
        flipped.sort(key=lambda s: float(s.get("pos", 0.0)) if isinstance(s, dict) else 0.0)
        out["stops"] = flipped
    return out


def photo_palette(image_bytes: bytes, count: int = 4) -> list[pal.Rgb]:
    """Dominant colours of a photo (blocking: run in the executor). Raises ValueError if unreadable."""
    try:
        from PIL import Image  # Pillow ships with Home Assistant
    except ImportError as err:  # pragma: no cover
        raise ValueError("photo colours need Pillow") from err
    import io

    if len(image_bytes) > PHOTO_MAX_BYTES:
        raise ValueError("the image file is too large")
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            if img.width * img.height > PHOTO_MAX_PIXELS:
                raise ValueError("the image has too many pixels")
            img = img.convert("RGB")
            img.thumbnail((64, 64))
            quant = img.quantize(colors=10, method=Image.Quantize.MEDIANCUT)
            palette = quant.getpalette() or []
            counts = sorted(quant.getcolors() or [], reverse=True)
    except ValueError:
        raise
    except Exception as err:  # noqa: BLE001 - any decoder failure is just "unreadable"
        raise ValueError("could not read the image") from err
    candidates: list[tuple[float, pal.Rgb]] = []
    total = sum(n for n, _ in counts) or 1
    for n, idx in counts:
        rgb = (palette[idx * 3], palette[idx * 3 + 1], palette[idx * 3 + 2])
        _, chroma, _ = pal.to_lch(rgb)
        candidates.append(((n / total) ** 0.5 * (0.35 + chroma * 4), rgb))
    chosen: list[pal.Rgb] = []
    for _, rgb in sorted(candidates, reverse=True):
        if all(pal.distance(rgb, c) > 0.08 for c in chosen):
            chosen.append(rgb)
        if len(chosen) >= count:
            break
    if len(chosen) < 2:
        raise ValueError("the image has too few distinct colours")
    return chosen

