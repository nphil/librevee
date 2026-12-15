"""Colour maths for the effect generator: sRGB <-> OKLab/OKLCH, gradients and white temperatures.

Pure Python, no dependencies. OKLab is used because equal steps look equal, so a gradient or a
"same lightness, other hue" shift behaves the way a person expects.
"""

from __future__ import annotations

import math
import re

from homeassistant.util.color import color_temperature_to_rgb

Rgb = tuple[int, int, int]
Lab = tuple[float, float, float]

_HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")
_HEX3 = re.compile(r"^#?([0-9a-fA-F]{3})$")


def parse_hex(value: object) -> Rgb | None:
    """`#RRGGBB` (or `#RGB`, `RRGGBB`) to a tuple, else None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if m := _HEX.match(text):
        h = m.group(1)
    elif m := _HEX3.match(text):
        h = "".join(c * 2 for c in m.group(1))
    else:
        return None
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def to_hex(rgb: Rgb) -> str:
    return "#{:02x}{:02x}{:02x}".format(*(max(0, min(255, int(c))) for c in rgb))


def _lin(c: float) -> float:
    c /= 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _gamma(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return 255.0 * (12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055)


def rgb_to_oklab(rgb: Rgb) -> Lab:
    r, g, b = (_lin(c) for c in rgb)
    l = math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
    m = math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
    s = math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
    return (
        0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
        1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
        0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s,
    )


def oklab_to_rgb(lab: Lab) -> Rgb:
    big_l, a, b = lab
    l = (big_l + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m = (big_l - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s = (big_l - 0.0894841775 * a - 1.2914855480 * b) ** 3
    r = 4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    bl = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    return (round(_gamma(r)), round(_gamma(g)), round(_gamma(bl)))


def to_lch(rgb: Rgb) -> tuple[float, float, float]:
    """(lightness 0-1, chroma 0-~0.37, hue degrees 0-360)."""
    big_l, a, b = rgb_to_oklab(rgb)
    return big_l, math.hypot(a, b), math.degrees(math.atan2(b, a)) % 360.0


def from_lch(lightness: float, chroma: float, hue: float) -> Rgb:
    """Colour at this lightness/hue; chroma is reduced until the colour fits the sRGB gamut."""
    lightness = max(0.0, min(1.0, lightness))
    h = math.radians(hue % 360.0)
    c = max(0.0, chroma)
    for _ in range(24):
        lab = (lightness, c * math.cos(h), c * math.sin(h))
        l = lab[0] + 0.3963377774 * lab[1] + 0.2158037573 * lab[2]
        m = lab[0] - 0.1055613458 * lab[1] - 0.0638541728 * lab[2]
        s = lab[0] - 0.0894841775 * lab[1] - 1.2914855480 * lab[2]
        lin = (
            4.0767416621 * l**3 - 3.3077115913 * m**3 + 0.2309699292 * s**3,
            -1.2684380046 * l**3 + 2.6097574011 * m**3 - 0.3413193965 * s**3,
            -0.0041960863 * l**3 - 0.7034186147 * m**3 + 1.7076147010 * s**3,
        )
        if all(-0.001 <= v <= 1.001 for v in lin):
            return oklab_to_rgb(lab)
        c *= 0.92
    return oklab_to_rgb((lightness, 0.0, 0.0))


def distance(a: Rgb, b: Rgb) -> float:
    """Perceptual distance (OKLab Euclidean); about 0.02 is just noticeable."""
    la, lb = rgb_to_oklab(a), rgb_to_oklab(b)
    return math.dist(la, lb)


def mix(a: Rgb, b: Rgb, t: float) -> Rgb:
    la, lb = rgb_to_oklab(a), rgb_to_oklab(b)
    return oklab_to_rgb(tuple(x + (y - x) * t for x, y in zip(la, lb)))  # type: ignore[arg-type]


def gradient(stops: list[Rgb], n: int) -> list[Rgb]:
    """`n` colours spread evenly along the stops."""
    if n <= 0:
        return []
    if len(stops) == 1:
        return [stops[0]] * n
    if n == 1:
        return [stops[0]]
    out: list[Rgb] = []
    for i in range(n):
        pos = i * (len(stops) - 1) / (n - 1)
        k = min(int(pos), len(stops) - 2)
        out.append(mix(stops[k], stops[k + 1], pos - k))
    return out


def rotate_hue(rgb: Rgb, degrees: float) -> Rgb:
    lightness, chroma, hue = to_lch(rgb)
    if chroma < 0.015:  # greys have no hue to rotate
        return rgb
    return from_lch(lightness, chroma, hue + degrees)


def kelvin_to_rgb(kelvin: int) -> Rgb:
    """RGB look of a white temperature (the same approximation the lamp entities use)."""
    r, g, b = color_temperature_to_rgb(kelvin)
    return (round(r), round(g), round(b))


def rgb_to_kelvin(rgb: Rgb, low: int, high: int) -> int:
    """Nearest white temperature to a colour, within the lamp's range (for white-only lights)."""
    best, best_d = low, math.inf
    for k in range(low, high + 1, 100):
        d = distance(rgb, kelvin_to_rgb(k))
        if d < best_d:
            best, best_d = k, d
    return best
