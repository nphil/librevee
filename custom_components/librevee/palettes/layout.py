"""A palette (swatches or a gradient) spread over a lamp's segments and zones, as still frames.

Rules follow docs/palette-sources.md section 8: gradients are sampled in OKLab, swatches become
bands (4 or fewer) or a smooth gradient (5 or more), the H60B0 side ring is a closed loop, the
ripple takes the most colourful swatch and the bottom light a white.
"""

from __future__ import annotations

from typing import Any

from .. import frames as fr
from ..ai import palette as pal
from ..ai.render import Render, _groups, native_frames
from ..lamp import LibreveeLamp
from ..models import ZONE_IDS

Stop = tuple[float, pal.Rgb]

MAX_STOPS = 32
FLOOR = 8  # about 3 % of the brightest channel: dark stops stay visible and keep their hue
LOOP_GAP = 0.12  # first and last colour closer than this make a seamless ring as they are
RIPPLE_SPEED = 30
BOOST = 1.3


def parse_stops(colors: list[str] | None, stops: list[dict[str, Any]] | None) -> tuple[list[Stop], bool]:
    """(stops with positions 0..1, True when they are a continuous gradient)."""
    if stops:
        parsed: list[Stop] = []
        for item in stops[:MAX_STOPS]:
            rgb = pal.parse_hex(item.get("hex"))
            if rgb is not None:
                parsed.append((min(1.0, max(0.0, float(item["pos"]))), rgb))
        parsed.sort(key=lambda s: s[0])
        if len(parsed) < 2:
            raise ValueError("a gradient needs at least two valid colours")
        return parsed, True
    rgbs = [c for c in (pal.parse_hex(h) for h in (colors or [])[:MAX_STOPS]) if c is not None]
    if not rgbs:
        raise ValueError("no valid colours")
    last = max(1, len(rgbs) - 1)
    return [(i / last, c) for i, c in enumerate(rgbs)], False


def sample(stops: list[Stop], t: float) -> pal.Rgb:
    """The gradient's colour at position `t` (0..1), blended in OKLab."""
    if t <= stops[0][0]:
        return stops[0][1]
    for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
        if t <= p1:
            return pal.mix(c0, c1, 0.0 if p1 == p0 else (t - p0) / (p1 - p0))
    return stops[-1][1]


def boost(rgb: pal.Rgb, factor: float = BOOST) -> pal.Rgb:
    light, chroma, hue = pal.to_lch(rgb)
    return pal.from_lch(light, min(0.37, chroma * factor), hue)


def floor(rgb: pal.Rgb) -> pal.Rgb:
    top = max(rgb)
    if top >= FLOOR:
        return rgb
    if top == 0:
        return (FLOOR, FLOOR, FLOOR)
    k = FLOOR / top
    return (round(rgb[0] * k), round(rgb[1] * k), round(rgb[2] * k))


def segment_colors(
    stops: list[Stop],
    n: int,
    *,
    gradient: bool,
    ring: bool,
    layout: str | None = None,
    reverse: bool = False,
    mirror: bool = False,
    rotate: int = 0,
    boost_saturation: bool = False,
) -> list[pal.Rgb]:
    """The colour of each of `n` segments, 0 = top."""
    count = (n + 1) // 2 if mirror else n
    layout = layout or ("smooth" if gradient or len(stops) >= 5 else "bands")
    if layout == "bands" and not gradient:
        colours = [stops[min(len(stops) - 1, i * len(stops) // count)][1] for i in range(count)]
    elif ring and mirror is False:
        looped = pal.distance(stops[0][1], stops[-1][1]) < LOOP_GAP
        if looped:
            colours = [sample(stops, i / count) for i in range(count)]
        else:  # not loop friendly: go out and back so the seam at the top disappears
            colours = [sample(stops, 1 - abs(2 * i / count - 1)) for i in range(count)]
    else:
        colours = [sample(stops, i / max(1, count - 1)) for i in range(count)]
    if mirror:
        colours = (colours + colours[::-1])[:n] if n % 2 == 0 else (colours + colours[-2::-1])[:n]
    if reverse:
        colours = colours[::-1]
    if rotate:
        k = rotate % n
        colours = colours[-k:] + colours[:-k]
    if boost_saturation:
        colours = [boost(c) for c in colours]
    return [floor(c) for c in colours]


def render_palette(
    lamp: LibreveeLamp, stops: list[Stop], *, gradient: bool, motion: dict[str, Any] | None = None, **options: Any
) -> Render:
    """Frames and preview that paint `stops` on `lamp`. Brightness is left as it is.

    With a `motion` (flow, breathe, twinkle, chase, step) the lamp plays its own effect over
    the same colours (`engine` "native"); without one, or when it cannot, the look is still.
    """
    report: dict[str, list[str]] = {"clamped": [], "dropped": [], "approximated": []}
    ring = bool(lamp.model.zones)
    n = lamp.segment_count
    colours = segment_colors(stops, n, gradient=gradient, ring=ring, **options)
    slots = [(c, None) for c in colours]
    preview: dict[str, Any] = {
        "body": {"on": True, "colors": [list(c) for c in colours], "motion": {"type": "none"}}
    }
    frames: list[bytes] = []
    smooth = options.get("layout") == "smooth" or (options.get("layout") is None and (gradient or len(stops) >= 5))
    stop_rgb = [c for _, c in stops]
    if not ring:
        native = native_frames(lamp, motion, [tuple(c) for c in colours], stop_rgb, None, report, smooth=smooth)
        if native is not None:
            preview["body"]["motion"] = dict(motion or {})
            return Render(native, preview, report, None, "native")
        for (rgb, kelvin), idx in _groups(slots):
            frames.append(lamp.h6072_color_frame(rgb, kelvin, lamp.segment_mask(idx)))
        return Render(frames, preview, report, None, "static")

    # Ring + ripple (the most colourful swatch), or ring + bottom white when it is all grey.
    swatches = [c for _, c in stops]
    vivid = max(swatches, key=lambda c: pal.to_lch(c)[1])
    use_ripple = pal.to_lch(vivid)[1] > 0.04
    warm = max(swatches, key=lambda c: (c[0] - c[2], c[0] + c[1] + c[2]))
    kelvin = pal.rgb_to_kelvin(warm, 2700, 6500)
    lit = ["side", "ripple" if use_ripple else "bottom"]
    report["approximated"].append(
        "bottom light left off (the lamp lights only two of three)"
        if use_ripple
        else "ripple left off (no colourful swatch; the bottom white is used)"
    )
    ripple_rgb = floor(vivid)
    native = native_frames(
        lamp, motion, [tuple(c) for c in colours], stop_rgb, ripple_rgb if use_ripple else None, report, smooth=smooth
    )
    if native is not None:
        frames.extend(native)
        preview["body"]["motion"] = dict(motion or {})
    for zone in ("ripple", "side", "bottom"):
        if zone not in lit:
            frames.append(fr.zone_power(ZONE_IDS[zone], False))
    for zone in ("ripple", "side", "bottom"):
        if zone in lit:
            frames.append(fr.zone_power(ZONE_IDS[zone], True))
    if native is None:
        for (rgb, k), idx in _groups(slots):
            frames.append(fr.side_color(rgb, k, lamp.segment_mask(idx)))
    if use_ripple:
        frames.append(fr.ripple_color(ripple_rgb, None))
        frames.append(fr.ripple_speed(RIPPLE_SPEED))
    else:
        frames.append(fr.bottom_color_temp(kelvin))
    preview["projector"] = {
        "on": use_ripple,
        "color": list(ripple_rgb),
        "motion": {"type": "ripple", "speed": RIPPLE_SPEED},
    }
    preview["base"] = {"on": not use_ripple, "kelvin": kelvin}
    return Render(frames, preview, report, None, "native" if native is not None else "static")
