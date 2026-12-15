"""Draw a decoded native effect as a loop of colours, the way the lamp's firmware plays it.

Everything here follows `docs/devices/effect-format.md` section 5. That playback model is read
from firmware code and is not checked against a camera, so every result that moves is marked
`approximate`: the colours are the scene's own, the timing and the exact motion are our best
reading. A scene with nothing moving (steady colours) is exact.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil, gcd
from typing import Iterable

from .codec import Effect, Ripple

Rgb = tuple[int, int, int]

LOGICAL = 10  # the firmware renders every effect on at most 10 logical segments
TICK_S = 0.02  # all firmware time values count ticks of 20 ms
FPS = 20
MAX_TICKS = 500  # a loop is at most 10 s
MAX_FRAMES = MAX_TICKS * 2 // 5  # 200 frames at 20 fps
_MAX_RAMP = 6000


@dataclass
class Loop:
    """Frames of one loop. Each frame has a colour per output segment (0 = top)."""

    frames: list[list[Rgb]]
    ripple: list[Rgb] | None  # one colour per frame (H60B0 projector), when the scene has one
    loop_ticks: int
    approximate: bool

    @property
    def loop_ms(self) -> int:
        return round(len(self.frames) * 1000 / FPS)


# -- brightness over time ----------------------------------------------------------------


def _ramp_ticks(ramp: int, diff: int) -> int:
    if diff <= 0 or ramp == 0xFF:
        return 0
    if ramp >= 0xC9:
        return ceil(diff / (ramp - 199))
    return min(_MAX_RAMP, diff * max(1, 201 - ramp))


def _timeline(entries: list[bytes]) -> list[tuple[int, int, int]]:
    """Brightness as pieces `(ticks, from, to)` that play one after another and loop."""
    pieces: list[tuple[int, int, int]] = []
    for hi, lo, shape, ramp, hold_a, hold_b in (tuple(e[:6]) for e in entries):
        down = _ramp_ticks(ramp, abs(hi - lo))
        if shape == 0:
            pieces += [(hold_a, hi, hi), (down, hi, lo), (hold_b, lo, lo)]
        elif shape == 1:
            pieces += [(hold_a, hi, hi), (down, hi, lo), (hold_b, lo, lo), (down, lo, hi)]
        elif shape == 2:
            pieces += [(down, lo, hi), (hold_a, hi, hi)]
        else:
            pieces += [(down, lo, hi), (hold_a, hi, hi), (down, hi, lo), (hold_b, lo, lo)]
    return [p for p in pieces if p[0] > 0]


def _level(pieces: list[tuple[int, int, int]], fallback: int, t: float) -> float:
    total = sum(p[0] for p in pieces)
    if total == 0:
        return fallback / 255
    t %= total
    for ticks, a, b in pieces:
        if t < ticks:
            return (a + (b - a) * t / ticks) / 255
        t -= ticks
    return pieces[-1][2] / 255


# -- colour motion -----------------------------------------------------------------------


def _fade(p1: int) -> tuple[int, int] | None:
    """`(wait, fade)` ticks around a colour change, or None when the colours never change."""
    if p1 == 0:
        return None
    if p1 == 0xFF:
        return (0, 0)
    if p1 >= 0xF6:
        return (0, ceil(255 / (((p1 + 12) & 0xFF) or 1)))
    return (0xF5 - p1, 255)


def _lerp(a: Rgb, b: Rgb, f: float) -> Rgb:
    return (round(a[0] + (b[0] - a[0]) * f), round(a[1] + (b[1] - a[1]) * f), round(a[2] + (b[2] - a[2]) * f))


class _Layer:
    def __init__(self, e: Effect) -> None:
        self.e = e
        self.k = len(e.colours)
        self.w = e.width or LOGICAL
        self.start = min(e.start, LOGICAL - 1)
        self.span = max(1, e.hdr[3])
        self.motion = e.motion
        self.reverse = bool(e.pre[0] >> 6)
        self.dwell = max(1, e.dwell)
        self.fade = _fade(e.fade) if self.k > 1 else None
        wait, fade = self.fade or (0, 0)
        self.cycle = self.dwell + wait + fade
        self.lum = _timeline(e.entries) if e.lum_mode != 2 else []
        self.lum0 = e.entries[0][0] if e.entries else 255
        self.prio = e.b6

    # one movement counter, see section 5.5: B0 high nibble on, low nibble mode, B1+1 steps, B2 rate
    @staticmethod
    def _move(b: bytes, t: float, size: int) -> int:
        if not b[0] >> 4 or size <= 1:
            return 0
        interval = 0xFF - b[2] + 1
        n = int(t // interval) * (b[1] + 1)
        if (b[0] & 15) & 1:  # odd modes bounce
            n %= 2 * (size - 1)
            return n if n < size else 2 * (size - 1) - n
        return n % size

    def periods(self) -> list[int]:
        out = []
        if self.fade is not None:
            out.append(self.k * self.cycle)
        total = sum(p[0] for p in self.lum)
        if total:
            out.append(total)
        for b, size in ((self.e.f_in, self.w), (self.e.f_out, LOGICAL)):
            if b[0] >> 4 and size > 1:  # updates until the position repeats (a multiple is safe)
                updates = 2 * (size - 1) if (b[0] & 15) & 1 else size
                out.append((0xFF - b[2] + 1) * updates)
        return out

    def _pattern(self, step: int, pos: float) -> Rgb:
        cols = self.e.colours
        k = self.k
        if self.motion == 0:
            return cols[step % k]
        if self.motion == 1:
            return cols[(int(pos) + step) % k]
        if self.motion == 2:
            return cols[(int(pos) // self.span + step) % k]
        p = pos / self.span + step  # 3: blocks with smooth blends
        i = int(p // 1)
        return _lerp(cols[i % k], cols[(i + 1) % k], p - i)

    def colour(self, pos: float, t: float) -> Rgb:
        if self.k == 0:
            return (0, 0, 0)
        if self.fade is None:
            return self._pattern(0, pos)
        wait, fade = self.fade
        step, into = divmod(t, self.cycle)
        step = int(step)
        frac = 0.0 if fade == 0 else min(1.0, max(0.0, (into - self.dwell - wait) / fade))
        if self.reverse:
            step = -step
        nxt = step - 1 if self.reverse else step + 1
        a, b = self._pattern(step, pos), self._pattern(nxt, pos)
        return a if frac == 0 else _lerp(a, b, frac)

    def led(self, i: int, t: float) -> tuple[Rgb, int] | None:
        """Colour of logical LED `i` at tick `t`, or None when this layer does not light it."""
        shift = self._move(self.e.f_out, t, LOGICAL)
        j = i - (self.start + shift)
        if (self.e.f_out[0] >> 4) and not (self.e.f_out[0] & 15) & 1:
            j %= LOGICAL  # sweeping modes wrap around the strip
        if not 0 <= j < self.w:
            return None
        inner = self._move(self.e.f_in, t, self.w)
        pos = (j + inner) % self.w if self.e.f_in[0] >> 4 else j
        base = self.colour(pos, t)
        if self.e.lum_mode == 2:
            x = pos / max(1, self.w - 1)
            ease = x ** (1 + self.e.easing)
            hi, lo = self.e.entries[0][0], self.e.entries[0][1]
            level = (hi + (lo - hi) * ease) / 255
        else:
            level = _level(self.lum, self.lum0, t)
        return (round(base[0] * level), round(base[1] * level), round(base[2] * level)), self.prio


def _merge(layers: list[_Layer], t: float) -> list[Rgb]:
    out: list[Rgb] = []
    for i in range(LOGICAL):
        lit = [x for layer in layers if (x := layer.led(i, t)) is not None]
        if not lit:
            out.append((0, 0, 0))
            continue
        top = max(prio for _, prio in lit)
        r = g = b = 0
        for (c, prio) in lit:
            if prio == top:
                r, g, b = r + c[0], g + c[1], b + c[2]
        out.append((min(255, r), min(255, g), min(255, b)))
    return out


def resample(colours: list[Rgb], n: int) -> list[Rgb]:
    """Average the logical LEDs that fall on each of `n` output segments."""
    if n == len(colours):
        return list(colours)
    out: list[Rgb] = []
    size = len(colours) / n
    for k in range(n):
        lo, hi = k * size, (k + 1) * size
        acc = [0.0, 0.0, 0.0]
        weight = 0.0
        i = int(lo)
        while i < hi and i < len(colours):
            w = min(hi, i + 1) - max(lo, i)
            if w > 0:
                for c in range(3):
                    acc[c] += colours[i][c] * w
                weight += w
            i += 1
        out.append((round(acc[0] / weight), round(acc[1] / weight), round(acc[2] / weight)))
    return out


def _lcm(values: Iterable[int]) -> int:
    out = 1
    for v in values:
        out = out * v // gcd(out, v)
        if out > MAX_TICKS:
            return MAX_TICKS + 1
    return out


def render_effects(effects: list[Effect], ripples: list[Ripple] | None, segments: int) -> Loop:
    """A loop of at most 10 s at 20 frames per second for these layers."""
    layers = [_Layer(e) for e in effects]
    periods = [p for layer in layers for p in layer.periods()]
    animated = bool(periods)
    loop = _lcm(periods) if periods else 0
    seamless = loop <= MAX_TICKS
    ticks = min(loop, MAX_TICKS)
    n = max(1, min(MAX_FRAMES, round(ticks / 2.5))) if animated else 1
    frames = []
    for f in range(n):
        t = f * ticks / n if animated else 0.0
        frames.append(resample(_merge(layers, t), segments))
    ripple = _ripple(layers, ripples, ticks, n) if ripples is not None else None
    return Loop(frames, ripple, ticks, approximate=animated or bool(ripples) or not seamless)


def _ripple(layers: list[_Layer], ripples: list[Ripple], ticks: int, n: int) -> list[Rgb] | None:
    """The projector colour per frame. Its own palette if it has one, else the first layer's."""
    own = next((r.colours for r in ripples if r.colours), None)
    colours = [tuple(c) for c in own] if own else (layers[0].e.colours if layers else [])
    if not colours:
        return None
    if len(colours) == 1:
        return [colours[0]] * n
    # no timing is known for the projector: step through its colours evenly over the loop
    return [_lerp(colours[(k := int(f * len(colours) / n)) % len(colours)], colours[(k + 1) % len(colours)], f * len(colours) / n - k) for f in range(n)]
