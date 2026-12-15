"""Native effect encoder: a look with a motion to the lamp's own effect format.

The lamp renders effects itself (no Wi-Fi traffic while it plays). This module turns
the colours of a look plus a motion (`flow`, `breathe`, `twinkle`, `chase`, `step`, and `wave`/
`pulse` as close relatives) into the effect layers of `docs/devices/effect-format.md` §3 and §5:

* H6072: `a3` stream opcode `02` + effect block.
* H60B0: `a3` stream opcode `5a` + effect block (zone section on every layer) + ripple block,
  at most 5 layers because the ripple block needs one entry per layer.

Both are selected with the custom code `0x0192`. Frame bytes are built in `frames.py`.
Timing is derived from the firmware (ticks of 20 ms), not measured; the hardware check is the
authority. `encode` returns None when a motion has no native form: the caller then plays the
look still.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from math import ceil
from typing import Any

from .. import frames as fr
from . import codec
from .sim import LOGICAL, Rgb, _ramp_ticks, resample

NATIVE_MOTIONS = ("flow", "breathe", "twinkle", "wave", "pulse", "chase", "step")
# Motions shown as a close relative, with the words the user sees in the report.
RELATIVES = {"wave": ("flow", "wave shown as flow"), "pulse": ("breathe", "pulse shown as breathe")}

TICKS_PER_S = 50  # firmware tick = 20 ms
MIN_PERIOD_S = 3.0  # speed 100: nothing changes faster than this (photosensitivity rule)
MAX_PERIOD_S = 10.0  # speed 0
MAX_LAYERS = {"H6072": 10, "H60B0": 5}  # H60B0: one ripple entry per layer, 1..5
FLOW_COLOURS = {"H6072": 10, "H60B0": 5}  # colour blocks across the strip for `flow`
CHASE_WIDTH = 3  # LEDs lit by the moving highlight
CHASE_BASE_LEVEL = 64  # brightness (0..255) of the colour the highlight runs over
MIN_RAMP_TICKS = 25  # a fade is never shorter than 0.5 s
MIN_HOLD_TICKS = 10
MIN_DELTA, MAX_DELTA = 150, 235  # brightness swing at depth 0 / 100 (lowest level 0x69 / 0x14): always clearly visible


@dataclass
class Native:
    """An effect ready to send: stream opcode and payload, plus what was approximated."""

    opcode: int
    data: bytes
    approximated: list[str] = field(default_factory=list)

    def frames(self) -> list[bytes]:
        return fr.native_frames(self.opcode, self.data)


def period_ticks(speed: int) -> int:
    """Ticks of one cycle: 10 s at speed 0 down to 3 s at speed 100."""
    s = max(0, min(100, speed)) / 100
    return round((MAX_PERIOD_S - (MAX_PERIOD_S - MIN_PERIOD_S) * s) * TICKS_PER_S)


def _ramp_byte(delta: int, ticks: int) -> int:
    """Brightness ramp byte (doc §5.2) that covers `delta` levels in about `ticks` ticks."""
    ticks = max(1, ticks)
    if 2 * delta >= 3 * ticks:  # about two or more levels per tick
        return min(0xFE, 199 + round(delta / ticks))
    return max(1, min(0xC8, 201 - max(1, round(ticks / max(1, delta)))))  # `0xc8` = one level per tick, `0xc7` = one per 2


def _envelope(delta: int, ramp_ticks: int, hold_hi: int, hold_lo: int) -> bytes:
    """`hi=255` down to `255 - delta` and back, with the given holds (shape 1)."""
    return codec.breathe(255, 255 - delta, _ramp_byte(delta, ramp_ticks), min(255, hold_hi), min(255, hold_lo))


def _delta(depth: int) -> int:
    """Levels a brightness swing drops by: depth 0..100 maps to 150..235 (hardware: 235 reads clearly)."""
    return MIN_DELTA + round((MAX_DELTA - MIN_DELTA) * max(0, min(100, depth)) / 100)


def _breathe_entry(period: int, depth: int) -> bytes:
    """One brightness swing that takes about `period` ticks."""
    delta = _delta(depth)
    ramp = max(MIN_RAMP_TICKS, round(period * 0.4))
    real = _ramp_ticks(_ramp_byte(delta, ramp), delta)  # the ramp byte has coarse steps
    hold = max(MIN_HOLD_TICKS, (period - 2 * real) // 2)
    return _envelope(delta, ramp, hold, hold)


def _runs(logical: list[Rgb]) -> list[tuple[int, int, Rgb]]:
    """`(start, width, colour)` for each run of equal colours."""
    out: list[tuple[int, int, Rgb]] = []
    for i, c in enumerate(logical):
        if out and out[-1][2] == c:
            s, w, _ = out[-1]
            out[-1] = (s, w + 1, c)
        else:
            out.append((i, 1, c))
    return out


def _bands(logical: list[Rgb], count: int) -> list[tuple[int, int, Rgb]]:
    """`count` equal bands, each with the average colour of its LEDs."""
    out: list[tuple[int, int, Rgb]] = []
    for b in range(count):
        lo, hi = b * len(logical) // count, (b + 1) * len(logical) // count
        part = logical[lo:hi]
        avg = tuple(round(sum(c[k] for c in part) / len(part)) for k in range(3))
        out.append((lo, hi - lo, avg))  # type: ignore[arg-type]
    return out


def _fit(logical: list[Rgb], limit: int) -> list[tuple[int, int, Rgb]]:
    runs = _runs(logical)
    return runs if len(runs) <= limit else _bands(logical, limit)


def _layers(sku: str, motion: str, logical: list[Rgb], stops: list[Rgb], *, speed: int, depth: int,
            reverse: bool, smooth: bool) -> list[codec.Effect] | None:
    period = period_ticks(speed)
    limit = MAX_LAYERS[sku]
    zones = codec.EXT_BOTH if sku == "H60B0" else None

    if motion == "flow":
        k = FLOW_COLOURS[sku]
        colours = resample(logical, k)
        return [codec.make_effect(
            colours, motion=3 if smooth else 2, reverse=reverse, fade=0xFF, span=LOGICAL // k,
            dwell=max(1, min(255, round(period / k))), ext=zones,
        )]
    if motion == "breathe":
        entry = _breathe_entry(period, depth)
        return [codec.make_effect([c], width=w, start=s, entries=[entry], ext=zones)
                for s, w, c in _fit(logical, limit)]
    if motion == "twinkle":
        delta = _delta(depth)
        scale = period / 300
        layers = []
        for i, (s, w, c) in enumerate(_bands(logical, limit)):
            ramp = max(MIN_RAMP_TICKS, round(40 * scale))
            hold_hi = max(MIN_HOLD_TICKS, round((20 + i * 37 % 90) * scale))
            hold_lo = max(MIN_HOLD_TICKS, round((10 + i * 53 % 120) * scale))
            layers.append(codec.make_effect(
                [c], width=w, start=s, entries=[_envelope(delta, ramp, hold_hi, hold_lo)], ext=zones))
        return layers
    if motion == "step":
        colours = stops[:16] or logical[:1]
        return [codec.make_effect(
            colours, motion=0, fade=0xFF, dwell=max(10, min(255, round(period / len(colours)))), ext=zones)]
    if motion == "chase":
        base = codec.make_effect([stops[0]], entries=[codec.steady(CHASE_BASE_LEVEL)], ext=zones)
        glow = stops[1] if len(stops) > 1 else tuple(min(255, c + (255 - c) // 2) for c in stops[0])
        per_step = max(1, round(period / LOGICAL))
        window = codec.make_effect(
            [glow], width=CHASE_WIDTH, move_out=(0x10, 0, max(0, 255 - (per_step - 1))), priority=1, ext=zones)
        return [base, window]
    return None


def encode(sku: str, motion: dict[str, Any], colours: list[Rgb], stops: list[Rgb], ripple: Rgb | None = None,
           *, smooth: bool = True) -> Native | None:
    """Native effect of `motion` over a look, or None when the motion has no native form.

    `colours`: the colour of each body segment (top first); `stops`: the palette colours in order;
    `ripple`: the H60B0 projector colour (None: the ripple block just repeats the first colour).
    """
    kind = str(motion.get("type") or "none")
    notes: list[str] = []
    if kind in RELATIVES:
        kind, note = RELATIVES[kind]
        notes.append(note)
    if sku not in MAX_LAYERS or kind not in NATIVE_MOTIONS or not colours or not stops:
        return None
    reverse = motion.get("dir") in ("ccw", "up")
    if kind == "chase" and reverse:
        notes.append("chase direction is not selectable on the lamp")
    speed = int(motion.get("speed", 30))
    depth = int(motion.get("depth", 50))
    logical = resample(list(colours), LOGICAL)
    effects = _layers(sku, kind, logical, list(stops), speed=speed, depth=depth, reverse=reverse, smooth=smooth)
    if not effects:
        return None
    if sku == "H6072":
        scene: Any = codec.SceneH6072(effects)
        errors = codec.validate_h6072(scene)
        opcode, data = fr.OP_SCENE, codec.encode_block(effects)
    else:
        rip = ripple if ripple is not None else stops[0]
        ripples = [codec.make_ripple(colours=[rip]) for _ in effects]
        scene = codec.SceneH60B0(effects, ripples)
        errors = codec.validate_h60b0(scene)
        opcode, data = fr.OP_SCENE_ZONES, codec.h60b0_wire_5a(scene)
    if errors or ceil((3 + len(data)) / fr.SCENE_PART_LEN) > 254:
        return None
    return Native(opcode, data, notes)
