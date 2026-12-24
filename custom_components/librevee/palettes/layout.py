"""A palette (swatches or a gradient) spread over a lamp's segments and zones, as still frames.

Rules follow docs/palette-sources.md section 8: gradients are sampled in OKLab, swatches become
bands (4 or fewer) or a smooth gradient (5 or more), the H60B0 side ring is a closed loop, the
ripple takes the most colourful swatch and the bottom light a white.
"""

from __future__ import annotations

from typing import Any

from .. import frames as fr
from ..ai import palette as pal
from ..ai.render import Render, _groups, native_frames, show_stream_colors
from ..lamp import LibreveeLamp
from ..models import ZONE_IDS
from ..stream_engine import (
    HD_MOTIONS,
    MAX_STOPS as STREAM_MAX_STOPS,
    StreamSpec,
    normalize_stream_spec,
    stream_spec_fallback_frames,
)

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


def palette_to_stream_spec(
    stops: list[Stop],
    *,
    gradient: bool,
    motion: dict[str, Any] | None = None,
    layout: str | None = None,
    reverse: bool = False,
    mirror: bool = False,
    rotate: int = 0,
    boost_saturation: bool = False,
    warm_white: int = 0,
    cold_white: int = 0,
    ripple_color: pal.Rgb | None = None,
    ripple_warm_white: int = 0,
    ripple_cold_white: int = 0,
    motor_mode: str | None = None,
    motor_freq: int | None = None,
    motor_osc_s: int | None = None,
    brightness: int = 100,
) -> StreamSpec:
    """Convert a palette (up to 16 stops with true positions) into a live `StreamSpec`."""
    smooth = layout == "smooth" or (layout is None and (gradient or len(stops) >= 5))
    crisp_bands = not smooth and not gradient
    # Downsample to at most 16 stops while preserving first/last endpoints and true positions
    work: list[Stop]
    if len(stops) <= STREAM_MAX_STOPS:
        work = [(min(1.0, max(0.0, float(p))), c) for p, c in stops]
    else:
        work = [(i / (STREAM_MAX_STOPS - 1), sample(stops, i / (STREAM_MAX_STOPS - 1))) for i in range(STREAM_MAX_STOPS)]
    if crisp_bands:
        # Crisp bands change half way between two stops, so stops in the band centres give equal bands.
        work = [((i + 0.5) / len(work), c) for i, (_, c) in enumerate(work)]

    if mirror and len(work) > 1:
        half = [(p * 0.5, c) for p, c in work]
        # A last stop short of the end has its own counterpart in the other half.
        back = [(1.0 - p * 0.5, c) for p, c in reversed(work[:-1] if work[-1][0] >= 1.0 else work)]
        combined = half + back
        if len(combined) > STREAM_MAX_STOPS:
            work = [(i / (STREAM_MAX_STOPS - 1), sample(combined, i / (STREAM_MAX_STOPS - 1))) for i in range(STREAM_MAX_STOPS)]
        else:
            work = combined

    if reverse:
        work = [(1.0 - p, c) for p, c in reversed(work)]

    if rotate and (rotate % 8):
        shift = (rotate % 8) / 8.0
        # Wrap the colour curve round the bar: each stop moves on by `shift`; the stretch that leaves
        # the far end re-enters at the near end (so the ramp survives and the seam is where the
        # palette's own ends meet). Room is kept for the two edge stops.
        if len(work) > STREAM_MAX_STOPS - 2:
            work = [(i / (STREAM_MAX_STOPS - 3), sample(work, i / (STREAM_MAX_STOPS - 3))) for i in range(STREAM_MAX_STOPS - 2)]
        moved = sorted(
            ((((p + shift) % 1.0) if p + shift > 1.0 else p + shift, p + shift > 1.0, c) for p, c in work),
            key=lambda item: (item[0], 0 if item[1] else 1),
        )
        seam = 1.0 - shift
        if crisp_bands:
            # The band starting at the seam moves to the top, the one ending there to the bottom.
            def off(stop: Stop) -> float:
                return round(abs(stop[0] - seam), 6)

            top, bottom = min(reversed(work), key=off)[1], min(work, key=off)[1]
        else:
            top = bottom = sample(work, seam)
        work = [(p, c) for p, _, c in moved]
        if work[0][0] > 0.0:
            work.insert(0, (0.0, top))
        if work[-1][0] < 1.0:
            work.append((1.0, bottom))

    formatted_stops: list[dict[str, Any]] = []
    for pos, rgb in work:
        c = boost(rgb) if boost_saturation else rgb
        c = floor(c)
        formatted_stops.append({"pos": round(pos, 4), "color": [c[0], c[1], c[2]]})

    m_raw = str((motion or {}).get("type") or "still").strip().lower()
    if m_raw in ("static", "none"):
        m_type = "still"
    elif m_raw == "wave":
        m_type = "aurora"
    elif m_raw == "pulse":
        m_type = "breathe"
    elif m_raw in HD_MOTIONS:
        m_type = m_raw
    else:
        m_type = "still"
    speed = max(1, min(100, int((motion or {}).get("speed", 50))))
    raw_spec: dict[str, Any] = {
        "stops": formatted_stops,
        "smooth": smooth,
        "motion": m_type,
        "speed": speed,
        "warm_white": max(0, min(100, int(warm_white))),
        "cold_white": max(0, min(100, int(cold_white))),
        "brightness": max(1, min(100, int(brightness))),
    }
    if ripple_color is not None:
        raw_spec["ripple_color"] = [ripple_color[0], ripple_color[1], ripple_color[2]]
    if ripple_warm_white:
        raw_spec["ripple_warm_white"] = max(0, min(100, int(ripple_warm_white)))
    if ripple_cold_white:
        raw_spec["ripple_cold_white"] = max(0, min(100, int(ripple_cold_white)))
    if motor_mode is not None:
        raw_spec["motor_mode"] = motor_mode
    if motor_freq is not None:
        raw_spec["motor_freq"] = motor_freq
    if motor_osc_s is not None:
        raw_spec["motor_osc_s"] = motor_osc_s
    return normalize_stream_spec(raw_spec)


def render_palette(
    lamp: LibreveeLamp, stops: list[Stop], *, gradient: bool, motion: dict[str, Any] | None = None, **options: Any
) -> Render:
    """Frames and preview that paint `stops` on `lamp`. Brightness is left as it is.

    With a `motion` (flow, breathe, twinkle, chase, step) the lamp plays its own effect over
    the same colours (`engine` "native"); without one, or when it cannot, the look is still.
    On patched H6072/H60B0 lamps, preserves up to 16 stops and supports all 12 `HD_MOTIONS` + white blend.
    """
    report: dict[str, list[str]] = {"clamped": [], "dropped": [], "approximated": []}
    warm_white = int(options.pop("warm_white", 0) or 0)
    cold_white = int(options.pop("cold_white", 0) or 0)
    ripple_warm_white = int(options.pop("ripple_warm_white", 0) or 0)
    ripple_cold_white = int(options.pop("ripple_cold_white", 0) or 0)
    ripple_color_opt = options.pop("ripple_color", None)
    motor_mode_opt = options.pop("motor_mode", None)
    motor_freq_opt = options.pop("motor_freq", None)
    motor_osc_opt = options.pop("motor_osc_s", None)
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
        if lamp.supports_hd_stream:
            stream_spec = palette_to_stream_spec(
                stops,
                gradient=gradient,
                motion=motion,
                layout=options.get("layout"),
                reverse=bool(options.get("reverse", False)),
                mirror=bool(options.get("mirror", False)),
                rotate=int(options.get("rotate", 0) or 0),
                boost_saturation=bool(options.get("boost_saturation", False)),
                warm_white=warm_white,
                cold_white=cold_white,
                brightness=lamp.state.brightness,
            )
            fallback = stream_spec_fallback_frames(lamp, stream_spec)
            show_stream_colors(preview, stream_spec, n)
            preview["body"]["motion"] = {"type": stream_spec.motion, "speed": stream_spec.speed}
            preview["white_blend"] = {"warm": stream_spec.warm_white, "cold": stream_spec.cold_white}
            return Render(
                fallback,
                preview,
                report,
                None,
                "stream",
                stream_spec=stream_spec.as_dict(),
            )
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
    ripple_rgb = floor(vivid)

    if lamp.supports_hd_stream:
        # Patched H60B0: drive 8-LED ring + harmonious ceiling ripple + optional white blend via E0 stream!
        m_raw = str((motion or {}).get("type") or "still").strip().lower()
        is_still = m_raw in ("static", "none", "still", "")
        chosen_ripple: pal.Rgb | None = None
        if isinstance(ripple_color_opt, (list, tuple)) and len(ripple_color_opt) == 3:
            chosen_ripple = (int(ripple_color_opt[0]), int(ripple_color_opt[1]), int(ripple_color_opt[2]))
        elif is_still and use_ripple:
            chosen_ripple = ripple_rgb
        elif not use_ripple:
            chosen_ripple = (0, 0, 0)
        # If no colourful swatch and no explicit white requested, give a gentle bottom white glow
        eff_ww = warm_white
        eff_cw = cold_white
        if not use_ripple and eff_ww == 0 and eff_cw == 0:
            ratio = (kelvin - 2700) / 3800.0
            eff_ww = round((1.0 - ratio) * 60)
            eff_cw = round(ratio * 60)
        stream_spec = palette_to_stream_spec(
            stops,
            gradient=gradient,
            motion=motion,
            layout=options.get("layout"),
            reverse=bool(options.get("reverse", False)),
            mirror=bool(options.get("mirror", False)),
            rotate=int(options.get("rotate", 0) or 0),
            boost_saturation=bool(options.get("boost_saturation", False)),
            warm_white=eff_ww,
            cold_white=eff_cw,
            ripple_color=chosen_ripple,
            ripple_warm_white=ripple_warm_white,
            ripple_cold_white=ripple_cold_white,
            motor_mode=motor_mode_opt,
            motor_freq=motor_freq_opt,
            motor_osc_s=motor_osc_opt,
            brightness=lamp.state.brightness,
        )
        fallback = stream_spec_fallback_frames(lamp, stream_spec)
        show_stream_colors(preview, stream_spec, n)
        preview["body"]["motion"] = {"type": stream_spec.motion, "speed": stream_spec.speed}
        preview["projector"] = {
            "on": use_ripple or ripple_warm_white > 0 or ripple_cold_white > 0,
            "color": list(chosen_ripple or ripple_rgb),
            "motion": {"type": stream_spec.motor_mode or "ripple", "speed": RIPPLE_SPEED},
        }
        preview["base"] = {"on": bool(eff_ww or eff_cw), "kelvin": kelvin}
        preview["white_blend"] = {
            "warm": stream_spec.warm_white,
            "cold": stream_spec.cold_white,
            "ripple_warm": stream_spec.ripple_warm_white,
            "ripple_cold": stream_spec.ripple_cold_white,
        }
        return Render(
            fallback,
            preview,
            report,
            None,
            "stream",
            stream_spec=stream_spec.as_dict(),
        )

    lit = ["side", "ripple" if use_ripple else "bottom"]
    report["approximated"].append(
        "bottom light left off (the lamp lights only two of three)"
        if use_ripple
        else "ripple left off (no colourful swatch; the bottom white is used)"
    )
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
