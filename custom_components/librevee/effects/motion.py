"""Motions for looks that have only colours (palettes, AI specs): how the card draws them.

The lamp itself shows such a look still until the native effect encoder exists, so everything
made here is `approximate`. Pure functions of time, no randomness the card could not repeat.
"""

from __future__ import annotations

from math import cos, pi, sin

from .sim import FPS, MAX_FRAMES, MAX_TICKS, Rgb

MOTIONS = ("flow", "breathe", "twinkle", "wave", "pulse")


def _scale(c: Rgb, k: float) -> Rgb:
    return (round(c[0] * k), round(c[1] * k), round(c[2] * k))


def _mix(a: Rgb, b: Rgb, f: float) -> Rgb:
    return (round(a[0] + (b[0] - a[0]) * f), round(a[1] + (b[1] - a[1]) * f), round(a[2] + (b[2] - a[2]) * f))


def _hash(i: int, k: int) -> float:
    x = (i * 7919 + k * 104729 + 12345) & 0x7FFFFFFF
    x = (x ^ (x >> 7)) * 2654435761 & 0x7FFFFFFF
    return (x % 1000) / 999


def period_s(speed: int) -> float:
    """Seconds for one cycle: 10 s at speed 0 down to 3 s at speed 100."""
    return 10 - 7 * max(0, min(100, speed)) / 100


def frames_for(base: list[Rgb], motion: str, *, speed: int = 30, depth: int = 50, reverse: bool = False) -> list[list[Rgb]]:
    """One seamless loop of `base` (colour per segment, 0 = top) moving as `motion`."""
    n = len(base)
    count = max(2, min(MAX_FRAMES, round(period_s(speed) * FPS)))
    d = max(0, min(100, depth)) / 100
    sign = -1 if reverse else 1
    out: list[list[Rgb]] = []
    for f in range(count):
        ph = f / count
        if motion == "flow":
            shift = sign * ph * n
            frame = []
            for i in range(n):
                p = (i - shift) % n
                lo = int(p)
                frame.append(_mix(base[lo % n], base[(lo + 1) % n], p - lo))
        elif motion == "breathe":
            k = 1 - d * 0.5 * (1 - cos(2 * pi * ph))
            frame = [_scale(c, k) for c in base]
        elif motion == "pulse":
            k = 1 - d * (1 - max(0.0, sin(2 * pi * ph)) ** 3)
            frame = [_scale(c, k) for c in base]
        elif motion == "wave":
            frame = [_scale(c, 1 - d * 0.5 * (1 - cos(2 * pi * (ph * sign - i / n)))) for i, c in enumerate(base)]
        else:  # twinkle: each segment dips at its own moment
            frame = []
            for i, c in enumerate(base):
                at = _hash(i, 1)
                dist = min(abs(ph - at), 1 - abs(ph - at))
                frame.append(_scale(c, 1 - d * max(0.0, 1 - dist * 6)))
        out.append(frame)
    return out


def loop_ticks(speed: int) -> int:
    return min(MAX_TICKS, round(period_s(speed) / 0.02))
