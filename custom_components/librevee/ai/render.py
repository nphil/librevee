"""Static encoder: a validated spec to a lamp's native frames, plus the preview the card draws.

Only still looks are encoded. Motion types other than the H60B0 ripple are shown still (the
validator already reports that); a native animation encoder is a later step.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .. import frames as fr
from ..lamp import LibreveeLamp, approx_rgb
from ..models import ZONE_IDS
from . import palette as pal
from .spec import PART_ORDER, lit_pair, palette_rgb

Slot = tuple[pal.Rgb, int | None]  # colour and, for a white, its temperature


@dataclass
class Render:
    frames: list[bytes]
    preview: dict[str, Any]
    report: dict[str, list[str]]
    brightness_pct: int | None  # None: leave the lamp's brightness as it is
    engine: str = "static"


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

    if not lamp.model.zones:
        for name in PART_ORDER[1:]:
            if name in parts:
                report["dropped"].append(f"{name} (this lamp has none)")
        for (rgb, kelvin), idx in _groups(slots):
            frames.append(lamp.h6072_color_frame(rgb, kelvin, lamp.segment_mask(idx)))
        return Render(frames, preview, report, brightness)

    lit = lit_pair([p for p in PART_ORDER if parts.get(p, {}).get("on")])
    if set(lit) == {"projector", "base"}:  # the lamp's ripple and bottom light exclude each other
        lit = ["projector"]
        report["approximated"].append("bottom light left off (it cannot be lit with the ripple)")
    zone_of = {"body": "side", "projector": "ripple", "base": "bottom"}
    frames.append(fr.master_brightness(brightness))
    frames.extend(fr.zone_power(ZONE_IDS[zone_of[p]], False) for p in PART_ORDER if p not in lit)
    frames.extend(fr.zone_power(ZONE_IDS[zone_of[p]], True) for p in PART_ORDER if p in lit)

    preview["body"]["on"] = "body" in lit
    if "body" in lit:
        for (rgb, kelvin), idx in _groups(slots):
            frames.append(fr.side_color(approx_rgb(kelvin) if kelvin else rgb, kelvin, lamp.segment_mask(idx)))
    projector = parts["projector"]
    rgb, kelvin = layout_slots({**projector["look"], "type": "solid"}, palette, 1)[0]
    speed = int(projector["motion"].get("speed", 30))
    preview["projector"] = {
        "on": "projector" in lit,
        "color": list(approx_rgb(kelvin) if kelvin else rgb),
        "motion": {"type": "ripple", "speed": speed},
    }
    if "projector" in lit:
        frames.append(fr.ripple_color(approx_rgb(kelvin) if kelvin else rgb, kelvin))
        frames.append(fr.ripple_speed(speed))
    base_kelvin = _white_kelvin(spec, parts["base"]["look"], 2700, 6500)
    preview["base"] = {"on": "base" in lit, "kelvin": base_kelvin}
    if "base" in lit:
        frames.append(fr.bottom_color_temp(base_kelvin))
    return Render(frames, preview, report, brightness)


async def async_apply(lamp: LibreveeLamp, rendered: Render) -> None:
    """Play a render on the lamp. The lamp model follows the frames (`async_send_frames`)."""
    if lamp.model.zones:
        if lamp.state.power is not True:
            await lamp.async_turn_on()
    else:
        await lamp.async_turn_on(brightness_pct=rendered.brightness_pct)
    await lamp.async_send_frames(rendered.frames)
