"""Encoder: a validated spec to a lamp's frames, plus the preview the card draws.

A still look is sent as colour frames (`engine` "static"). A body motion (flow, breathe,
twinkle, chase, step; wave and pulse as relatives) is encoded as the lamp's own effect by
`effects.encoder` (`engine` "native"); a motion with no native form is shown still and reported.
The H60B0 projector always has its own ripple motion.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .. import frames as fr
from ..effects import encoder
from ..lamp import LibreveeLamp, approx_rgb
from ..models import ZONE_IDS
from ..stream_engine import (
    HD_MOTIONS,
    StreamSpec,
    normalize_stream_spec,
    still_colors,
    stream_spec_fallback_frames,
)
from . import palette as pal
from .spec import ENERGY_SPEED, PART_ORDER, lit_pair, palette_rgb

Slot = tuple[pal.Rgb, int | None]  # colour and, for a white, its temperature


@dataclass
class Render:
    frames: list[bytes]
    preview: dict[str, Any]
    report: dict[str, list[str]]
    brightness_pct: int | None  # None: leave the lamp's brightness as it is
    engine: str = "static"  # "stream": 132-LED live stream; "native": lamp effect; "static": colour frames
    name: str = ""  # what the lamp calls this look while it plays natively
    stream_spec: dict[str, Any] | None = None


def _slot(entry: dict[str, Any]) -> Slot:
    if "kelvin" in entry:
        return (pal.kelvin_to_rgb(int(entry["kelvin"])), int(entry["kelvin"]))
    return (palette_rgb(entry), None)


def layout_slots(look: dict[str, Any], palette: list[dict[str, Any]], n: int) -> list[Slot]:
    """The colour of each of `n` segments (0 = top) for a look."""
    stops = [_slot(palette[i]) for i in look["colors"] if i < len(palette)] or [_slot(palette[0])]
    kind, spread = look["type"], look.get("spread", "along")
    count = (n + 1) // 2 if spread == "mirror" else n
    if kind in ("solid", "white") or len(stops) == 1:
        slots = [stops[0]] * count
    elif kind == "gradient" and spread != "alternate":
        slots = [(c, None) for c in pal.gradient([s[0] for s in stops], count)]
    elif kind == "bands" and spread != "alternate":
        slots = [stops[min(len(stops) - 1, i * len(stops) // count)] for i in range(count)]
    elif kind == "spots" and spread != "alternate":
        slots = [stops[0]] * count
        accents = stops[1:]
        for k, accent in enumerate(accents):
            slots[min(count - 1, round((k + 0.5) * count / len(accents)))] = accent
    else:  # alternate: the colours take turns
        slots = [stops[i % len(stops)] for i in range(count)]
    if spread == "mirror":
        slots = (slots + slots[::-1])[:n] if n % 2 == 0 else (slots + slots[-2::-1])[:n]
    return slots


def native_frames(
    lamp: LibreveeLamp, motion: dict[str, Any] | None, colours: list[pal.Rgb], stops: list[pal.Rgb],
    ripple: pal.Rgb | None, report: dict[str, list[str]], *, smooth: bool = True,
) -> list[bytes] | None:
    """The lamp's own effect for `motion` over a look, or None (the look is then shown still)."""
    kind = (motion or {}).get("type", "none")
    if kind in ("none", "ripple", "static"):
        return None
    native = encoder.encode(lamp.sku, motion or {}, colours, stops, ripple, smooth=smooth)
    if native is None:
        report["approximated"].append(f"{kind} motion shown still")
        return None
    report["approximated"].extend(native.approximated)
    return native.frames()


def _groups(slots: list[Slot]) -> list[tuple[Slot, list[int]]]:
    grouped: dict[Slot, list[int]] = {}
    for i, slot in enumerate(slots):
        grouped.setdefault(slot, []).append(i)
    return list(grouped.items())


def _white_kelvin(spec: dict[str, Any], look: dict[str, Any], low: int, high: int) -> int:
    entry = spec["palette"][look["colors"][0]]
    if "kelvin" in entry:
        return max(low, min(high, int(entry["kelvin"])))
    return pal.rgb_to_kelvin(palette_rgb(entry), low, high)


def h6072_white_mix(kelvin: int) -> tuple[int, int]:
    """Stock H6072 white mixer as `(warm %, cold %)` of the 2399-count channel cap.

    Piecewise-linear around 5500 K, 2000-9000 K (`docs/devices/h6072-light-controller.md`, "Dual-channel
    white PWM mixer", firmware `0x0100DD84` / `0x01002874`): below 5500 K, cold = 1559 t and
    warm = 2399 - 840 t with t = (K - 2000) / 3500; above, cold = 2399 - 840 u and warm = 1559 u with
    u = (9000 - K) / 3500. At 5500 K both channels sit at 1559 (65%), so the pair is NOT a 100% split.
    """
    k = max(2000, min(9000, kelvin))
    if k <= 5500:
        t = (k - 2000) / 3500.0
        cold, warm = 1559.0 * t, 2399.0 - 840.0 * t
    else:
        u = (9000 - k) / 3500.0
        cold, warm = 2399.0 - 840.0 * u, 1559.0 * u
    return round(warm / 2399.0 * 100), round(cold / 2399.0 * 100)


def spec_to_stream_spec(spec: dict[str, Any], *, is_h60b0: bool = False) -> StreamSpec:
    """Convert a validated AI spec into a live `StreamSpec` (132-LED H6072 or 3-zone H60B0)."""
    palette = spec.get("palette") or []
    parts = spec.get("parts") or {}
    body = parts.get("body") if isinstance(parts.get("body"), dict) else {}
    look = body.get("look") if isinstance(body.get("look"), dict) else {"type": "gradient", "colors": list(range(len(palette))), "spread": "along"}
    motion_obj = body.get("motion") if isinstance(body.get("motion"), dict) else {}
    # The H60B0 ring can be dark while its ripple and downlight play. The H6072 is one part: the look is the lamp.
    ring_off = is_h60b0 and body.get("on") is False

    if "smooth" in spec and spec["smooth"] is not None:
        smooth = bool(spec["smooth"])
    else:
        smooth = look.get("type", "gradient") != "bands"

    raw_stops = spec.get("stops")
    stops_list: list[dict[str, Any]] = []
    if isinstance(raw_stops, list) and raw_stops:
        stops_list = raw_stops
    else:
        spread = look.get("spread", "along")
        kind = look.get("type", "gradient")
        indices = [i for i in (look.get("colors") or []) if isinstance(i, int) and 0 <= i < len(palette)] or [0]
        if kind in ("solid", "white"):
            indices = indices[:1]
        rgbs = [palette_rgb(palette[i]) for i in indices] if palette else [(255, 255, 255)]
        if spread == "mirror" and len(rgbs) > 1:
            rgbs = rgbs + rgbs[-2::-1]
        elif kind == "spots" and len(rgbs) > 1:
            # Dominant base with bright accent spots interleaved along the bar
            base_c = rgbs[0]
            expanded: list[pal.Rgb] = [base_c]
            for acc in rgbs[1:]:
                expanded.extend([acc, base_c])
            rgbs = expanded
        if kind == "bands" and not smooth:
            # Crisp bands change half way between two stops, so stops in the band centres give equal bands.
            positions = [(i + 0.5) / len(rgbs) for i in range(len(rgbs))]
        else:
            positions = [i / max(1, len(rgbs) - 1) for i in range(len(rgbs))]
        stops_list = [
            {"pos": round(p, 4), "color": [c[0], c[1], c[2]]} for p, c in zip(positions, rgbs)
        ]

    m_type = str(motion_obj.get("type") or "none").strip().lower()
    if m_type in ("none", "static"):
        motion = "still"
    elif m_type == "wave":
        motion = "aurora"
    elif m_type == "pulse":
        motion = "breathe"
    elif m_type in HD_MOTIONS:
        motion = m_type
    else:
        motion = "still"

    energy = str(spec.get("energy") or "medium")
    default_speed = ENERGY_SPEED.get(energy, 50)
    speed = int(motion_obj["speed"]) if "speed" in motion_obj else default_speed
    speed = max(1, min(100, speed))

    wb = spec.get("white_blend") if isinstance(spec.get("white_blend"), dict) else {}
    warm_white = int(wb.get("warm_white") or 0)
    cold_white = int(wb.get("cold_white") or 0)
    if warm_white == 0 and cold_white == 0 and look.get("type") == "white" and palette and not ring_off:
        entry = palette[look["colors"][0]] if look.get("colors") else palette[0]
        if "kelvin" in entry and is_h60b0:
            k = max(2700, min(6500, int(entry["kelvin"])))
            ratio = (k - 2700) / float(6500 - 2700)
            warm_white = round((1.0 - ratio) * 100)
            cold_white = round(ratio * 100)
        elif "kelvin" in entry:
            warm_white, cold_white = h6072_white_mix(int(entry["kelvin"]))
            if motion in ("still", "breathe", "sound"):
                # The white channels carry these motions; RGB would only tint the white.
                stops_list = [{"pos": 0.0, "color": [0, 0, 0]}, {"pos": 1.0, "color": [0, 0, 0]}]

    if ring_off:
        # A still frame of black: the other motions add white glints even to black.
        motion = "still"
        stops_list = [{"pos": 0.0, "color": [0, 0, 0]}, {"pos": 1.0, "color": [0, 0, 0]}]

    brightness = max(1, min(100, int(spec.get("brightness_pct", 100))))
    raw_stream: dict[str, Any] = {
        "stops": stops_list,
        "smooth": smooth,
        "motion": motion,
        "speed": speed,
        "warm_white": warm_white,
        "cold_white": cold_white,
        "brightness": brightness,
    }
    if is_h60b0:
        projector = parts.get("projector") if isinstance(parts.get("projector"), dict) else {}
        base_part = parts.get("base") if isinstance(parts.get("base"), dict) else {}
        if projector.get("on") is False:
            raw_stream["ripple_color"] = [0, 0, 0]
        elif motion == "still" and palette and isinstance(projector.get("look"), dict):
            rip_rgb, rip_k = layout_slots({**projector["look"], "type": "solid"}, palette, 1)[0]
            rip_c = approx_rgb(rip_k) if rip_k else rip_rgb
            raw_stream["ripple_color"] = [rip_c[0], rip_c[1], rip_c[2]]
        # In animated modes with projector on, leave ripple_color unset so the 3-zone engine
        # animates the ceiling ripple in harmony with the side ring!
        rwb = spec.get("ripple_white_blend") if isinstance(spec.get("ripple_white_blend"), dict) else {}
        raw_stream["ripple_warm_white"] = int(rwb.get("warm_white") or 0)
        raw_stream["ripple_cold_white"] = int(rwb.get("cold_white") or 0)
        if (
            warm_white == 0
            and cold_white == 0
            and base_part.get("on")
            and isinstance(base_part.get("look"), dict)
            and palette
        ):
            bk = _white_kelvin(spec, base_part["look"], 2700, 6500)
            ratio = (bk - 2700) / 3800.0
            raw_stream["warm_white"] = round((1.0 - ratio) * 45)
            raw_stream["cold_white"] = round(ratio * 45)
        motor = spec.get("motor") if isinstance(spec.get("motor"), dict) else None
        if motor is not None:
            raw_stream["motor"] = motor
    return normalize_stream_spec(raw_stream)


def show_stream_colors(preview: dict[str, Any], stream_spec: StreamSpec, n: int) -> None:
    """Draw the body preview from the stream that is sent (its stops may differ from the palette).

    A white-only look streams black pixels and lights the white channels, so it keeps its colours.
    """
    colours = still_colors(stream_spec, n)
    if any(map(any, colours)):
        preview["body"]["colors"] = [list(c) for c in colours]


def render(spec: dict[str, Any], lamp: LibreveeLamp) -> Render:
    """Frames and preview of `spec` (already validated for this lamp's model)."""
    report: dict[str, list[str]] = {"clamped": [], "dropped": [], "approximated": []}
    palette = spec["palette"]
    parts = spec["parts"]
    n = lamp.segment_count
    body = parts["body"]
    slots = layout_slots(body["look"], palette, n)
    preview: dict[str, Any] = {
        "body": {
            "on": body["on"] if lamp.model.zones else True,
            "colors": [list(approx_rgb(k) if k else rgb) for rgb, k in slots],
            "motion": {"type": "none"},
        }
    }
    frames: list[bytes] = []
    brightness = int(spec["brightness_pct"])
    name = str(spec.get("name") or "AI look")
    motion = body["motion"]
    shades = [approx_rgb(k) if k else rgb for rgb, k in slots]
    chosen = [_slot(palette[i]) for i in body["look"]["colors"] if i < len(palette)]
    stops = [approx_rgb(k) if k else rgb for rgb, k in chosen] or shades[:1]
    smooth = body["look"]["type"] != "bands"

    if not lamp.model.zones:
        for part in PART_ORDER[1:]:
            if part in parts:
                report["dropped"].append(f"{part} (this lamp has none)")
        if lamp.supports_hd_stream:
            stream_spec = spec_to_stream_spec(spec)
            fallback = stream_spec_fallback_frames(lamp, stream_spec)
            show_stream_colors(preview, stream_spec, n)
            preview["body"]["motion"] = {"type": stream_spec.motion, "speed": stream_spec.speed}
            preview["white_blend"] = {"warm": stream_spec.warm_white, "cold": stream_spec.cold_white}
            return Render(
                fallback,
                preview,
                report,
                brightness,
                "stream",
                name,
                stream_spec=stream_spec.as_dict(),
            )
        native = native_frames(lamp, motion, shades, stops, None, report, smooth=smooth)
        if native is not None:
            preview["body"]["motion"] = motion
            return Render(native, preview, report, brightness, "native", name)
        for (rgb, kelvin), idx in _groups(slots):
            frames.append(lamp.h6072_color_frame(rgb, kelvin, lamp.segment_mask(idx)))
        return Render(frames, preview, report, brightness)

    if lamp.supports_hd_stream:
        stream_spec = spec_to_stream_spec(spec, is_h60b0=True)
        fallback = stream_spec_fallback_frames(lamp, stream_spec)
        projector = parts["projector"]
        ripple_rgb, ripple_kelvin = layout_slots({**projector["look"], "type": "solid"}, palette, 1)[0]
        ripple_rgb = approx_rgb(ripple_kelvin) if ripple_kelvin else ripple_rgb
        base_kelvin = _white_kelvin(spec, parts["base"]["look"], 2700, 6500)
        show_stream_colors(preview, stream_spec, n)
        preview["body"]["motion"] = {"type": stream_spec.motion, "speed": stream_spec.speed}
        preview["projector"] = {
            "on": projector.get("on", True),
            "color": list(stream_spec.ripple_color or ripple_rgb),
            "motion": {
                "type": stream_spec.motor_mode or "ripple",
                "speed": int(projector["motion"].get("speed", 30)),
            },
        }
        preview["base"] = {
            "on": bool(stream_spec.warm_white or stream_spec.cold_white or parts["base"].get("on")),
            "kelvin": base_kelvin,
        }
        preview["white_blend"] = {
            "warm": stream_spec.warm_white,
            "cold": stream_spec.cold_white,
            "ripple_warm": stream_spec.ripple_warm_white,
            "ripple_cold": stream_spec.ripple_cold_white,
        }
        if stream_spec.motor_mode is not None:
            preview["motor"] = {
                "mode": stream_spec.motor_mode,
                "freq_hz": stream_spec.motor_freq,
                "osc_period_s": stream_spec.motor_osc_s,
            }
        return Render(
            fallback,
            preview,
            report,
            brightness,
            "stream",
            name,
            stream_spec=stream_spec.as_dict(),
        )

    lit = lit_pair([p for p in PART_ORDER if parts.get(p, {}).get("on")])
    if set(lit) == {"projector", "base"}:  # the lamp's ripple and bottom light exclude each other
        lit = ["projector"]
        report["approximated"].append("bottom light left off (it cannot be lit with the ripple)")
    zone_of = {"body": "side", "projector": "ripple", "base": "bottom"}
    projector = parts["projector"]
    ripple_rgb, ripple_kelvin = layout_slots({**projector["look"], "type": "solid"}, palette, 1)[0]
    ripple_rgb = approx_rgb(ripple_kelvin) if ripple_kelvin else ripple_rgb
    native = None
    if "body" in lit:
        native = native_frames(lamp, motion, shades, stops, ripple_rgb, report, smooth=smooth)
    if native is not None:
        frames.extend(native)
        preview["body"]["motion"] = motion
    frames.append(fr.master_brightness(brightness))
    frames.extend(fr.zone_power(ZONE_IDS[zone_of[p]], False) for p in PART_ORDER if p not in lit)
    frames.extend(fr.zone_power(ZONE_IDS[zone_of[p]], True) for p in PART_ORDER if p in lit)

    preview["body"]["on"] = "body" in lit
    if "body" in lit and native is None:
        for (rgb, kelvin), idx in _groups(slots):
            frames.append(fr.side_color(approx_rgb(kelvin) if kelvin else rgb, kelvin, lamp.segment_mask(idx)))
    speed = int(projector["motion"].get("speed", 30))
    preview["projector"] = {
        "on": "projector" in lit,
        "color": list(ripple_rgb),
        "motion": {"type": "ripple", "speed": speed},
    }
    if "projector" in lit:
        frames.append(fr.ripple_color(ripple_rgb, ripple_kelvin))
        frames.append(fr.ripple_speed(speed))
    base_kelvin = _white_kelvin(spec, parts["base"]["look"], 2700, 6500)
    preview["base"] = {"on": "base" in lit, "kelvin": base_kelvin}
    if "base" in lit:
        frames.append(fr.bottom_color_temp(base_kelvin))
    return Render(frames, preview, report, brightness, "native" if native is not None else "static", name)


async def async_apply(lamp: LibreveeLamp, rendered: Render) -> None:
    """Play a render on the lamp. The lamp model follows the frames (`async_send_frames`)."""
    if rendered.engine == "stream" and rendered.stream_spec is not None and lamp.supports_hd_stream:
        await lamp.async_start_stream_effect(rendered.stream_spec, name=rendered.name or "AI look")
        return
    if lamp.model.zones:
        if lamp.state.power is not True:
            await lamp.async_turn_on()
    else:
        await lamp.async_turn_on(brightness_pct=rendered.brightness_pct)
    if rendered.engine == "native":
        await lamp.async_play_native(rendered.name or "Effect", rendered.frames)
    else:
        await lamp.async_send_frames(rendered.frames)


async def async_save_render(
    lamp: LibreveeLamp, name: str, rendered: Render, kind: str = "diy"
) -> None:
    """Save a rendered look (full 132-LED stream + fallback frames under diy, else frames)."""
    if rendered.stream_spec is not None and lamp.supports_hd_stream and kind == "diy":
        await lamp.async_save_stream_look(name, rendered.stream_spec, rendered.frames)
        return
    await lamp.async_save_look(name, rendered.frames, kind)


render_for_lamp = render
apply_render = async_apply
save_render = async_save_render
