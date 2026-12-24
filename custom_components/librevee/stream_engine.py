"""Live animation engine for patched Librevee lamps (132-LED H6072 and 3-zone H60B0).

Pure rendering math (`render_stream_frame`, `render_h60b0_stream_frame`,
`render_stream_preview_frames`) runs with zero I/O and scales both RGB pixels and
warm/cold white channels smoothly with `spec.brightness`.
`StreamRunner` streams frames at 35 fps on H6072 or 50 fps on H60B0 (and 0.35 s keepalives
for `still`) with seamless zero-flicker spec swapping and clean automatic teardown.
"""

from __future__ import annotations

import asyncio
import colorsys
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import lru_cache
import logging
import math
from typing import TYPE_CHECKING, Any

from . import frames as fr
from .ai import palette as pal

if TYPE_CHECKING:
    from .lamp import LibreveeLamp

_LOGGER = logging.getLogger(__name__)

Rgb = tuple[int, int, int]

HD_MOTIONS: tuple[str, ...] = (
    "still",
    "flow",
    "breathe",
    "twinkle",
    "chase",
    "step",
    "comet",
    "aurora",
    "embers",
    "rain",
    "prism",
    "sound",
)
_MOTION_ALIASES: dict[str, str] = {
    "none": "still",
    "static": "still",
    "wave": "aurora",
    "pulse": "breathe",
}

DEFAULT_FPS = 35.0
H60B0_FPS = 50.0
STILL_KEEPALIVE_S = 0.35
ACTIVE_LEASE_MS = 650
STILL_LEASE_MS = 950
# A lamp that drops out (Wi-Fi hiccup, reboot) and is back within this time gets its look back.
RESUME_WINDOW_S = 60.0
RESUME_POLL_S = 0.5
DEFAULT_NUM_PIXELS = 132
H60B0_NUM_PIXELS = 8
WHITE_CH_CAP = 2399
H60B0_WHITE_CH_CAP = 255
MAX_STOPS = 16
PREVIEW_FPS = 20
_TWO_PI = math.tau

MOTOR_MODE_NAMES: tuple[str, ...] = ("stock", "forward", "reverse", "pendulum")
MOTOR_NAME_TO_ID: dict[str, int] = {
    "stock": 0,
    "forward": 1,
    "reverse": 2,
    "pendulum": 3,
}
MOTOR_ID_TO_NAME: dict[int, str] = {v: k for k, v in MOTOR_NAME_TO_ID.items()}
_MOTOR_MODE_ALIASES: dict[str, str] = {
    "fwd": "forward",
    "rev": "reverse",
    "oscillate": "pendulum",
    "osc": "pendulum",
}
MOTOR_FREQ_MIN = 15
MOTOR_FREQ_MAX = 180
MOTOR_OSC_MIN_S = 3
MOTOR_OSC_MAX_S = 60
MOTOR_OSC_DEFAULT_S = 6


def _clamp_int(val: Any, lo: int, hi: int, default: int) -> int:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if math.isnan(num) or math.isinf(num):
        return default
    return max(lo, min(hi, round(num)))


def _clamp_float(val: Any, lo: float, hi: float, default: float) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if math.isnan(num) or math.isinf(num):
        return default
    return max(lo, min(hi, num))


def _parse_color(raw: Any) -> Rgb | None:
    if isinstance(raw, str):
        return pal.parse_hex(raw)
    if isinstance(raw, (list, tuple)) and len(raw) == 3:
        try:
            r = _clamp_int(raw[0], 0, 255, -1)
            g = _clamp_int(raw[1], 0, 255, -1)
            b = _clamp_int(raw[2], 0, 255, -1)
        except (TypeError, ValueError):
            return None
        if r < 0 or g < 0 or b < 0:
            return None
        return (r, g, b)
    if isinstance(raw, dict):
        if "hex" in raw:
            return pal.parse_hex(raw["hex"])
        if "color" in raw:
            return _parse_color(raw["color"])
        if all(k in raw for k in ("r", "g", "b")):
            return _parse_color((raw["r"], raw["g"], raw["b"]))
    return None


@dataclass(frozen=True)
class StreamStop:
    """One positioned RGB color stop along the bar (`pos` in 0.0..1.0)."""

    pos: float
    color: Rgb

    def as_dict(self) -> dict[str, Any]:
        return {
            "pos": round(self.pos, 4),
            "color": [self.color[0], self.color[1], self.color[2]],
        }


@dataclass(frozen=True)
class StreamSpec:
    """Normalized live stream specification (132-LED H6072 or 3-zone H60B0)."""

    stops: tuple[StreamStop, ...]
    smooth: bool = True
    motion: str = "still"
    speed: int = 50
    warm_white: int = 0
    cold_white: int = 0
    brightness: int = 100
    # Optional H60B0 3-zone extensions (omitted from as_dict() when unset/0 so H6072 stays identical)
    ripple_color: Rgb | None = None
    ripple_warm_white: int = 0
    ripple_cold_white: int = 0
    motor_mode: str | None = None
    motor_freq: int | None = None
    motor_osc_s: int | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "stops": [s.as_dict() for s in self.stops],
            "smooth": self.smooth,
            "motion": self.motion,
            "speed": self.speed,
            "warm_white": self.warm_white,
            "cold_white": self.cold_white,
            "brightness": self.brightness,
        }
        if self.ripple_color is not None:
            out["ripple_color"] = [
                self.ripple_color[0],
                self.ripple_color[1],
                self.ripple_color[2],
            ]
        if self.ripple_warm_white:
            out["ripple_warm_white"] = self.ripple_warm_white
        if self.ripple_cold_white:
            out["ripple_cold_white"] = self.ripple_cold_white
        if self.motor_mode is not None:
            out["motor_mode"] = self.motor_mode
        if self.motor_freq is not None:
            out["motor_freq"] = self.motor_freq
        if self.motor_osc_s is not None:
            out["motor_osc_s"] = self.motor_osc_s
        return out

    def with_brightness(self, pct: int) -> StreamSpec:
        return replace(self, brightness=max(1, min(100, int(pct))))


def _downsample_stops(stops: list[StreamStop], limit: int = MAX_STOPS) -> list[StreamStop]:
    """Keep at most `limit` stops, always preserving the start and end endpoints."""
    if len(stops) <= limit:
        return stops
    out: list[StreamStop] = []
    last = len(stops) - 1
    for i in range(limit):
        idx = round(i * last / (limit - 1))
        out.append(stops[idx])
    return out


def normalize_stream_spec(raw: dict[str, Any] | StreamSpec) -> StreamSpec:
    """Validate and normalize a raw dict (or StreamSpec) into a clean `StreamSpec`.

    Accepts `stops` (`[{"pos": 0..1, "color": [r,g,b] | "#rrggbb"}, ...]`) OR `colors`
    (`[[r,g,b], ...]` or `["#rrggbb", ...]`) as shorthand for evenly spaced stops.
    Raises `ValueError` on invalid input.
    """
    if isinstance(raw, StreamSpec):
        return normalize_stream_spec(raw.as_dict())
    if not isinstance(raw, dict):
        raise ValueError("stream spec must be an object")

    stops_out: list[StreamStop] = []
    raw_stops = raw.get("stops")
    if isinstance(raw_stops, list) and raw_stops:
        for item in raw_stops:
            if not isinstance(item, dict):
                continue
            color = _parse_color(item.get("color") if "color" in item else item.get("hex"))
            if color is None:
                continue
            pos = _clamp_float(item.get("pos", 0.0), 0.0, 1.0, 0.0)
            stops_out.append(StreamStop(pos=pos, color=color))
        stops_out.sort(key=lambda s: s.pos)
        stops_out = _downsample_stops(stops_out, MAX_STOPS)
    elif isinstance(raw.get("colors"), list) and raw["colors"]:
        colors: list[Rgb] = []
        for item in raw["colors"]:
            c = _parse_color(item)
            if c is not None:
                colors.append(c)
        if colors:
            if len(colors) > MAX_STOPS:
                last_c = len(colors) - 1
                colors = [colors[round(i * last_c / (MAX_STOPS - 1))] for i in range(MAX_STOPS)]
            denom = max(1, len(colors) - 1)
            stops_out = [StreamStop(pos=i / denom, color=c) for i, c in enumerate(colors)]

    if not stops_out:
        raise ValueError("stream spec requires at least 1 valid color stop")

    raw_motion = raw.get("motion", "still")
    if not isinstance(raw_motion, str):
        raise ValueError(f"invalid stream motion {raw_motion!r}")
    motion = raw_motion.strip().lower() or "still"
    motion = _MOTION_ALIASES.get(motion, motion)
    if motion not in HD_MOTIONS:
        raise ValueError(f"unknown stream motion {raw_motion!r}")

    smooth = bool(raw.get("smooth", True))
    speed = _clamp_int(raw.get("speed", 50), 1, 100, 50)

    white_blend = raw.get("white_blend") if isinstance(raw.get("white_blend"), dict) else {}
    ww_raw = raw["warm_white"] if "warm_white" in raw else white_blend.get("warm_white", 0)
    cw_raw = raw["cold_white"] if "cold_white" in raw else white_blend.get("cold_white", 0)
    warm_white = _clamp_int(ww_raw, 0, 100, 0)
    cold_white = _clamp_int(cw_raw, 0, 100, 0)

    bri_raw = raw["brightness"] if "brightness" in raw else raw.get("brightness_pct", 100)
    brightness = _clamp_int(bri_raw, 1, 100, 100)

    ripple_color: Rgb | None = None
    if "ripple_color" in raw and raw["ripple_color"] is not None:
        ripple_color = _parse_color(raw["ripple_color"])
        if ripple_color is None:
            raise ValueError(f"invalid ripple_color {raw['ripple_color']!r}")

    rip_wb = (
        raw.get("ripple_white_blend")
        if isinstance(raw.get("ripple_white_blend"), dict)
        else {}
    )
    rww_raw = (
        raw["ripple_warm_white"]
        if "ripple_warm_white" in raw
        else rip_wb.get("warm_white", 0)
    )
    rcw_raw = (
        raw["ripple_cold_white"]
        if "ripple_cold_white" in raw
        else rip_wb.get("cold_white", 0)
    )
    ripple_warm_white = _clamp_int(rww_raw, 0, 100, 0)
    ripple_cold_white = _clamp_int(rcw_raw, 0, 100, 0)

    motor_obj = raw.get("motor") if isinstance(raw.get("motor"), dict) else {}
    raw_motor_mode = (
        raw["motor_mode"] if "motor_mode" in raw else motor_obj.get("mode")
    )
    motor_mode: str | None = None
    if raw_motor_mode is not None:
        if isinstance(raw_motor_mode, int) and not isinstance(raw_motor_mode, bool):
            motor_mode = MOTOR_ID_TO_NAME.get(raw_motor_mode)
            if motor_mode is None:
                raise ValueError(f"unknown motor mode {raw_motor_mode!r}")
        elif isinstance(raw_motor_mode, str):
            m_clean = raw_motor_mode.strip().lower()
            m_clean = _MOTOR_MODE_ALIASES.get(m_clean, m_clean)
            if m_clean not in MOTOR_MODE_NAMES:
                raise ValueError(f"unknown motor mode {raw_motor_mode!r}")
            motor_mode = m_clean
        else:
            raise ValueError(f"invalid motor mode {raw_motor_mode!r}")

    raw_motor_freq = (
        raw["motor_freq"]
        if "motor_freq" in raw
        else (
            motor_obj["freq_hz"]
            if "freq_hz" in motor_obj
            else motor_obj.get("speed_hz")
        )
    )
    motor_freq: int | None = None
    if raw_motor_freq is not None:
        mf = _clamp_int(raw_motor_freq, 0, MOTOR_FREQ_MAX, 0)
        motor_freq = 0 if mf == 0 else max(MOTOR_FREQ_MIN, mf)

    raw_motor_osc = (
        raw["motor_osc_s"]
        if "motor_osc_s" in raw
        else motor_obj.get("osc_period_s")
    )
    motor_osc_s: int | None = None
    if raw_motor_osc is not None:
        motor_osc_s = _clamp_int(
            raw_motor_osc, MOTOR_OSC_MIN_S, MOTOR_OSC_MAX_S, MOTOR_OSC_DEFAULT_S
        )

    return StreamSpec(
        stops=tuple(stops_out),
        smooth=smooth,
        motion=motion,
        speed=speed,
        warm_white=warm_white,
        cold_white=cold_white,
        brightness=brightness,
        ripple_color=ripple_color,
        ripple_warm_white=ripple_warm_white,
        ripple_cold_white=ripple_cold_white,
        motor_mode=motor_mode,
        motor_freq=motor_freq,
        motor_osc_s=motor_osc_s,
    )


# -- Pure 132-LED + Dual-White Renderer -----------------------------------------------


def _sample_stops(stops: tuple[StreamStop, ...], u: float, smooth: bool) -> tuple[float, float, float]:
    """Sample RGB color along `stops` at normalized position `u` (0.0..1.0)."""
    n = len(stops)
    if n == 1:
        c = stops[0].color
        return float(c[0]), float(c[1]), float(c[2])
    if u <= stops[0].pos:
        c = stops[0].color
        return float(c[0]), float(c[1]), float(c[2])
    if u >= stops[-1].pos:
        c = stops[-1].color
        return float(c[0]), float(c[1]), float(c[2])
    if not smooth:
        # Crisp bands partitioned at midpoints between adjacent stop positions
        for i in range(n - 1):
            mid = 0.5 * (stops[i].pos + stops[i + 1].pos)
            if u < mid:
                c = stops[i].color
                return float(c[0]), float(c[1]), float(c[2])
        c = stops[-1].color
        return float(c[0]), float(c[1]), float(c[2])
    for i in range(n - 1):
        p0 = stops[i].pos
        p1 = stops[i + 1].pos
        if u <= p1:
            span = p1 - p0
            frac = 0.0 if span <= 1e-9 else (u - p0) / span
            c0 = stops[i].color
            c1 = stops[i + 1].color
            return (
                c0[0] + (c1[0] - c0[0]) * frac,
                c0[1] + (c1[1] - c0[1]) * frac,
                c0[2] + (c1[2] - c0[2]) * frac,
            )
    c = stops[-1].color
    return float(c[0]), float(c[1]), float(c[2])


@lru_cache(maxsize=32)
def _ramp(stops: tuple[StreamStop, ...], n: int, smooth: bool) -> tuple[tuple[float, float, float], ...]:
    """The stops laid along `n` pixels: unchanged between frames of one look, so sampled once."""
    denom = float(max(1, n - 1))
    return tuple(_sample_stops(stops, i / denom, smooth) for i in range(n))


@lru_cache(maxsize=8)
def _twinkles(n: int) -> tuple[tuple[float, float], ...]:
    """Each pixel's fixed `(phase, speed factor)` for `twinkle`."""
    return tuple(
        (_hash_unit(i * 17 + 3) * _TWO_PI, 1.2 + _hash_unit(i * 31 + 11) * 2.4) for i in range(n)
    )


def _step_u(stops: tuple[StreamStop, ...], band_pos: int, bands: int, smooth: bool) -> float:
    """Where `step` samples band `band_pos`: on its own stop when there is one band per stop, so
    unevenly spaced stops still show exactly the requested colours; else evenly across the ramp."""
    if bands == len(stops):
        return stops[band_pos].pos
    return band_pos / max(1, bands - 1) if smooth else (band_pos + 0.5) / bands


def _is_looped(stops: tuple[StreamStop, ...]) -> bool:
    if len(stops) < 2:
        return True
    c0, c1 = stops[0].color, stops[-1].color
    return (abs(c0[0] - c1[0]) + abs(c0[1] - c1[1]) + abs(c0[2] - c1[2])) <= 36


def _sample_cyclic(
    stops: tuple[StreamStop, ...], u_mod: float, smooth: bool, looped: bool
) -> tuple[float, float, float]:
    """Seamlessly sample a cyclic coordinate `u_mod` in [0, 1)."""
    u = u_mod % 1.0
    if not looped:
        u = 1.0 - abs(2.0 * u - 1.0)
    return _sample_stops(stops, u, smooth)


def _hash_unit(seed: int) -> float:
    """Deterministic pseudo-random float in [0.0, 1.0) from an integer seed."""
    x = ((seed * 2654435761) ^ (seed >> 7)) & 0xFFFFFFFF
    x = ((x ^ (x >> 16)) * 0x45D9F3B) & 0xFFFFFFFF
    x = (x ^ (x >> 16)) & 0xFFFFFFFF
    return x / 4294967296.0


def _clamp_byte(v: float) -> int:
    iv = round(v)
    if iv <= 0:
        return 0
    if iv >= 255:
        return 255
    return iv


def shift_rgb_hue(rgb: Rgb, deg: float) -> Rgb:
    """Rotate an RGB color's hue by `deg` degrees via HSV (no-op at multiples of 360)."""
    norm_deg = float(deg) % 360.0
    if norm_deg < 1e-6 or (360.0 - norm_deg) < 1e-6:
        return rgb
    h, s, v = colorsys.rgb_to_hsv(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)
    r, g, b = colorsys.hsv_to_rgb((h + norm_deg / 360.0) % 1.0, s, v)
    return (_clamp_byte(r * 255.0), _clamp_byte(g * 255.0), _clamp_byte(b * 255.0))


def shift_spec_hue(spec: StreamSpec, hue_shift_deg: float) -> StreamSpec:
    """Return a copy of `spec` with every RGB stop (and ripple_color) hue-shifted by `hue_shift_deg`."""
    norm_deg = float(hue_shift_deg) % 360.0
    if norm_deg < 1e-6 or (360.0 - norm_deg) < 1e-6:
        return spec
    shifted_stops = tuple(
        StreamStop(pos=st.pos, color=shift_rgb_hue(st.color, norm_deg)) for st in spec.stops
    )
    shifted_ripple = (
        shift_rgb_hue(spec.ripple_color, norm_deg) if spec.ripple_color is not None else None
    )
    return replace(spec, stops=shifted_stops, ripple_color=shifted_ripple)


# -- Controller limits, mirrored so the brightness slider stays honest -------------------------
# Every E0 frame is clamped twice with the same integer maths: by the ESPHome builder
# (`build_h6072_stream_payload` / `build_h60b0_stream_v2_payload` in `components/librevee_lamp/lamp_core.h`)
# and by the controller patch (`tools/controller_patch_h6072.py`, `tools/controller_patch.py` `Lcmd_e0`).
# Scaling brightness BEFORE those clamps made the slider dead wherever a clamp bit (an H60B0 white ring
# pixel reaches its cap at 20% brightness). The lamp path therefore renders at 100%, applies the clamps
# exactly as the firmware does, and only then scales by brightness: 100% is byte-identical to what the
# controller produces, and every lower setting is linear below it (so the firmware clamps never act again).
H6072_RGB_PIXEL_CAP = 490  # per-pixel R+G+B
H6072_WHITE_SUM_CAP = 3118  # warm + cold PWM (each channel is capped at WHITE_CH_CAP)
H6072_PSU_CAP_UNITS = 1024  # rgb load (rgb_total / (132 * 490)) + white load (sum / 3118), in 1/1024
H60B0_RING_PIXEL_CAP = 150  # per ring pixel R+G+B (stock Board[1] ch[0] limiter)
H60B0_RING_TOTAL_MAX = H60B0_NUM_PIXELS * H60B0_RING_PIXEL_CAP
H60B0_RIPPLE_RGB_CAP = 204  # ripple R+G+B (stock Board[1] ch[1] limiter)
H60B0_WHITE_PAIR_MAX = 255  # warm + cold of the ripple pair and of the bottom pair
H60B0_ZONE_UNIT_MAX = 512  # hybrid ripple RGB + white, in 1/512 units
H60B0_PSU_CAP_UNITS = 1024  # ring + ripple RGB + ripple white + bottom, 512-unit zones; 100% budget
H60B0_BUDGET_MIN_PCT = 100
H60B0_BUDGET_MAX_PCT = 150  # opt-in `E7` power budget


@lru_cache(maxsize=128)
def _brightness_lut(pct: int) -> bytes:
    f = pct / 100.0
    return bytes(int(v * f + 0.5) for v in range(256))


def _cap_pixel_sums(px: bytes, cap: int) -> tuple[bytearray, int]:
    """Scale each RGB pixel whose channel sum exceeds `cap` down by ratio (integer floor, as the firmware)."""
    out = bytearray(px)
    for i in range(0, len(px), 3):
        r = px[i]
        g = px[i + 1]
        b = px[i + 2]
        s = r + g + b
        if s > cap:
            out[i] = r * cap // s
            out[i + 1] = g * cap // s
            out[i + 2] = b * cap // s
    return out, sum(out)


def _limit_pair(a: int, b: int) -> tuple[int, int]:
    s = a + b
    if s > H60B0_WHITE_PAIR_MAX:
        return a * H60B0_WHITE_PAIR_MAX // s, b * H60B0_WHITE_PAIR_MAX // s
    return a, b


def h6072_controller_limits(pixels: bytes, ww: int, cw: int) -> tuple[bytes, int, int]:
    """The H6072 frame exactly as the controller outputs it: white caps, per-pixel cap, combined PSU cap."""
    w_warm = min(ww, WHITE_CH_CAP)
    w_cold = min(cw, WHITE_CH_CAP)
    w_sum = w_warm + w_cold
    if w_sum > H6072_WHITE_SUM_CAP:
        w_warm = w_warm * H6072_WHITE_SUM_CAP // w_sum
        w_cold = w_cold * H6072_WHITE_SUM_CAP // w_sum
    out, rgb_total = _cap_pixel_sums(pixels, H6072_RGB_PIXEL_CAP)
    rgb_max = max(1, len(pixels) // 3) * H6072_RGB_PIXEL_CAP
    total = (rgb_total << 10) // rgb_max + ((w_warm + w_cold) << 10) // H6072_WHITE_SUM_CAP
    if total > H6072_PSU_CAP_UNITS:
        w_warm = (w_warm << 10) // total
        w_cold = (w_cold << 10) // total
        out = out.translate(bytes((v << 10) // total for v in range(256)))
    return bytes(out), w_warm, w_cold


def h60b0_controller_limits(
    ring: bytes, ripple: Rgb, rww: int, rcw: int, bww: int, bcw: int, budget_pct: int = H60B0_BUDGET_MIN_PCT
) -> tuple[bytes, Rgb, int, int, int, int]:
    """The H60B0 frame exactly as the controller outputs it (zone caps, 512-unit zones, PSU budget)."""
    ring_c, ring_sum = _cap_pixel_sums(ring, H60B0_RING_PIXEL_CAP)
    rr, rg, rb = ripple
    rip_sum = rr + rg + rb
    if rip_sum > H60B0_RIPPLE_RGB_CAP:
        rr = rr * H60B0_RIPPLE_RGB_CAP // rip_sum
        rg = rg * H60B0_RIPPLE_RGB_CAP // rip_sum
        rb = rb * H60B0_RIPPLE_RGB_CAP // rip_sum
        rip_sum = rr + rg + rb
    rww, rcw = _limit_pair(rww, rcw)
    w_rip_rgb = (rip_sum << 9) // H60B0_RIPPLE_RGB_CAP
    w_rip_w = ((rww + rcw) << 9) // H60B0_WHITE_PAIR_MAX
    zone = w_rip_rgb + w_rip_w
    if zone > H60B0_ZONE_UNIT_MAX:
        rr = (rr << 9) // zone
        rg = (rg << 9) // zone
        rb = (rb << 9) // zone
        rip_sum = rr + rg + rb
        rww = (rww << 9) // zone
        rcw = (rcw << 9) // zone
        w_rip_rgb = (rip_sum << 9) // H60B0_RIPPLE_RGB_CAP
        w_rip_w = ((rww + rcw) << 9) // H60B0_WHITE_PAIR_MAX
    bww, bcw = _limit_pair(bww, bcw)
    pct = max(H60B0_BUDGET_MIN_PCT, min(H60B0_BUDGET_MAX_PCT, int(budget_pct)))
    psu = (pct << 10) // 100
    w_ring = (ring_sum << 9) // H60B0_RING_TOTAL_MAX
    w_bottom = ((bww + bcw) << 9) // H60B0_WHITE_PAIR_MAX
    total = w_ring + w_rip_rgb + w_rip_w + w_bottom
    if total > psu:
        ring_c = ring_c.translate(bytes(v * psu // total for v in range(256)))
        rr, rg, rb = rr * psu // total, rg * psu // total, rb * psu // total
        rww, rcw = rww * psu // total, rcw * psu // total
        bww, bcw = bww * psu // total, bcw * psu // total
    return bytes(ring_c), (rr, rg, rb), rww, rcw, bww, bcw


def render_stream_frame(
    spec: StreamSpec,
    t_s: float,
    *,
    mic_level: int = 0,
    mic_peak: int = 0,
    mic_beat: bool = False,
    num_pixels: int = DEFAULT_NUM_PIXELS,
    phase_offset: float = 0.0,
    hue_shift_deg: float = 0.0,
    limits: bool = True,
) -> tuple[bytes, int, int]:
    """Render one frame: `(pixels_rgb_bytes (num_pixels*3), ww_0_2399, cw_0_2399)`.

    `limits=True` (the lamp path) returns the bytes the controller would output at 100%, scaled linearly
    by `spec.brightness`. `limits=False` (card preview) returns the intended colours, brightness applied
    before any clamp.
    """
    if not limits:
        return _render_stream_raw(
            spec, t_s, mic_level=mic_level, mic_peak=mic_peak, mic_beat=mic_beat,
            num_pixels=num_pixels, phase_offset=phase_offset, hue_shift_deg=hue_shift_deg,
        )
    pct = spec.brightness
    pixels, ww, cw = _render_stream_raw(
        spec if pct >= 100 else replace(spec, brightness=100), t_s, mic_level=mic_level, mic_peak=mic_peak,
        mic_beat=mic_beat, num_pixels=num_pixels, phase_offset=phase_offset, hue_shift_deg=hue_shift_deg,
    )
    pixels, ww, cw = h6072_controller_limits(pixels, ww, cw)
    if pct < 100:
        f = pct / 100.0
        pixels = pixels.translate(_brightness_lut(pct))
        ww, cw = int(ww * f + 0.5), int(cw * f + 0.5)
    return pixels, ww, cw


def _render_stream_raw(
    spec: StreamSpec,
    t_s: float,
    *,
    mic_level: int = 0,
    mic_peak: int = 0,
    mic_beat: bool = False,
    num_pixels: int = DEFAULT_NUM_PIXELS,
    phase_offset: float = 0.0,
    hue_shift_deg: float = 0.0,
) -> tuple[bytes, int, int]:
    """Render one frame: `(pixels_rgb_bytes (num_pixels*3), ww_0_2399, cw_0_2399)`."""
    if hue_shift_deg:
        spec = shift_spec_hue(spec, hue_shift_deg)
    n = max(1, int(num_pixels))
    denom = float(max(1, n - 1))
    stops = spec.stops
    smooth = spec.smooth
    motion = spec.motion
    bright = max(0.01, min(1.0, spec.brightness / 100.0))
    spd = 0.15 + (spec.speed / 100.0) * 1.85
    looped = _is_looped(stops)

    t = 0.0 if (math.isnan(t_s) or math.isinf(t_s)) else float(t_s)
    po = 0.0 if (math.isnan(phase_offset) or math.isinf(phase_offset)) else float(phase_offset)
    po_rad = po * _TWO_PI

    base_ww = (spec.warm_white / 100.0) * WHITE_CH_CAP * bright
    base_cw = (spec.cold_white / 100.0) * WHITE_CH_CAP * bright
    ww_val = base_ww
    cw_val = base_cw

    buf = bytearray(n * 3)
    ramp = _ramp(stops, n, smooth)  # every pixel's own colour; most motions only shade it

    if motion == "still":
        for i, (r, g, b) in enumerate(ramp):
            off = i * 3
            buf[off] = _clamp_byte(r * bright)
            buf[off + 1] = _clamp_byte(g * bright)
            buf[off + 2] = _clamp_byte(b * bright)

    elif motion == "flow":
        phase = (t * spd * 0.25 + po) % 1.0
        for i in range(n):
            r, g, b = _sample_cyclic(stops, (i / denom) - phase, smooth, looped)
            off = i * 3
            buf[off] = _clamp_byte(r * bright)
            buf[off + 1] = _clamp_byte(g * bright)
            buf[off + 2] = _clamp_byte(b * bright)

    elif motion == "breathe":
        breath = 0.18 + 0.82 * (0.5 + 0.5 * math.cos(t * spd * 1.6 + po_rad))
        scale = bright * breath
        white_scale = 0.35 + 0.65 * breath
        ww_val = base_ww * white_scale
        cw_val = base_cw * white_scale
        for i, (r, g, b) in enumerate(ramp):
            off = i * 3
            buf[off] = _clamp_byte(r * scale)
            buf[off + 1] = _clamp_byte(g * scale)
            buf[off + 2] = _clamp_byte(b * scale)

    elif motion == "twinkle":
        for i, ((r, g, b), (phase, rate)) in enumerate(zip(ramp, _twinkles(n))):
            freq = rate * spd
            s = math.sin(t * freq + phase + po_rad)
            spark = (s * s * s * s * s * s) if s > 0.0 else 0.0
            level = 0.30 + 0.70 * spark
            # Gentle crisp white star highlight on peak twinkle
            star = 0.35 * spark
            rr = r * level * (1.0 - star) + 255.0 * star
            gg = g * level * (1.0 - star) + 255.0 * star
            bb = b * level * (1.0 - star) + 255.0 * star
            off = i * 3
            buf[off] = _clamp_byte(rr * bright)
            buf[off + 1] = _clamp_byte(gg * bright)
            buf[off + 2] = _clamp_byte(bb * bright)

    elif motion == "chase":
        pulses = 3
        head_base = (t * spd * 0.45 + po) % 1.0
        # The colour drift runs on unwrapped time: hanging it off `head_base` made the whole bar jump a
        # quarter palette every time the pulses completed a lap.
        colour_drift = ((t * spd * 0.45 + po) * 0.25) % 1.0
        # Both glow lobes end in a cliff; shift them so they reach 0 exactly at their cutoff.
        tail_edge = math.exp(-0.16 * 24.0)
        lead_edge = math.exp(-0.02 * 60.0)
        for i in range(n):
            u = i / denom
            r, g, b = _sample_cyclic(stops, u - colour_drift, smooth, looped)
            best = 0.0
            for k in range(pulses):
                center = (head_base + k / pulses) % 1.0
                # Trailing distance behind pulse center
                dist = (center - u) % 1.0
                if dist < 0.16:
                    glow = (math.exp(-dist * 24.0) - tail_edge) / (1.0 - tail_edge)
                    if glow > best:
                        best = glow
                elif dist > 0.98:
                    glow = (math.exp(-(1.0 - dist) * 60.0) - lead_edge) / (1.0 - lead_edge)
                    if glow > best:
                        best = glow
            level = 0.10 + 0.90 * best
            hot = 0.25 * (best * best * best)
            off = i * 3
            buf[off] = _clamp_byte((r * level + 255.0 * hot) * bright)
            buf[off + 1] = _clamp_byte((g * level + 255.0 * hot) * bright)
            buf[off + 2] = _clamp_byte((b * level + 255.0 * hot) * bright)

    elif motion == "step":
        bands = max(2, len(stops))
        step_idx = int(math.floor(t * spd * 1.4 + po * bands))
        for i in range(n):
            band_pos = ((i * bands) // n + step_idx) % bands
            u = _step_u(stops, band_pos, bands, smooth)
            r, g, b = _sample_stops(stops, u, smooth)
            off = i * 3
            buf[off] = _clamp_byte(r * bright)
            buf[off + 1] = _clamp_byte(g * bright)
            buf[off + 2] = _clamp_byte(b * bright)

    elif motion == "comet":
        # Smooth ping-pong bounce across 0..(n-1)
        cycle = (t * spd * 0.42 + po * 2.0) % 2.0
        head = (cycle if cycle <= 1.0 else 2.0 - cycle) * denom
        # +1 heading down the bar, -1 coming back; it flips over a short stretch at each end so the
        # tail swings across the head instead of every pixel changing level in one frame.
        swing = max(-1.0, min(1.0, math.sin(math.pi * cycle) * 6.0))
        tail_len = max(6.0, n * 0.18)
        for i, (r, g, b) in enumerate(ramp):
            d = head - i  # positive behind the head
            dist = abs(d)
            behind_w = 0.5 + 0.5 * max(-1.0, min(1.0, d * swing / 0.75))
            behind = 0.05 + 0.95 * math.exp(-dist / tail_len)
            ahead = 0.05 + 0.25 * math.exp(-dist / 2.2)  # subtle ambient glow ahead
            level = ahead + (behind - ahead) * behind_w
            rr, gg, bb = r * level, g * level, b * level
            if dist < 1.0:
                # 1-LED head with linear sub-pixel coverage: it glides between LEDs instead of hopping
                cover = 1.0 - dist
                rr += (r * 0.55 + 255.0 * 0.45 - rr) * cover
                gg += (g * 0.55 + 255.0 * 0.45 - gg) * cover
                bb += (b * 0.55 + 255.0 * 0.45 - bb) * cover
            off = i * 3
            buf[off] = _clamp_byte(rr * bright)
            buf[off + 1] = _clamp_byte(gg * bright)
            buf[off + 2] = _clamp_byte(bb * bright)

    elif motion == "aurora":
        t1 = t * spd * 0.90 + po_rad
        t2 = t * spd * 0.63 + po_rad
        t3 = t * spd * 0.41 + po_rad
        for i in range(n):
            u = i / denom
            w1 = 0.5 + 0.5 * math.sin(u * _TWO_PI * 1.5 + t1)
            w2 = 0.5 + 0.5 * math.sin(u * _TWO_PI * 2.7 - t2 + 1.3)
            w3 = 0.5 + 0.5 * math.sin(u * _TWO_PI * 0.8 + t3 + 2.6)
            cpos = u * 0.55 + w1 * 0.30 + w2 * 0.15
            r, g, b = _sample_cyclic(stops, cpos, smooth, looped)
            intensity = 0.22 + 0.78 * (0.55 * w1 + 0.45 * w2) * (0.68 + 0.32 * w3)
            off = i * 3
            buf[off] = _clamp_byte(r * intensity * bright)
            buf[off + 1] = _clamp_byte(g * intensity * bright)
            buf[off + 2] = _clamp_byte(b * intensity * bright)

    elif motion == "embers":
        # Warm low-glow gradient bed (slightly warmer near bottom index n-1) + 18 rising sparks
        ember_count = 18
        sparks: list[tuple[float, float, float, float, float]] = []
        for k in range(ember_count):
            rate = (0.14 + _hash_unit(k * 23 + 5) * 0.26) * spd
            life = (t * rate + _hash_unit(k * 41 + 19) + po) % 1.0
            # Rise from bottom (n-1) toward top (0)
            pos = (1.0 - life) * denom
            # Smooth fade in at bottom, gentle fade out near top
            fade = math.sin(life * math.pi) ** 0.75
            sr, sg, sb = _sample_stops(stops, _hash_unit(k * 53 + 7), smooth)
            sparks.append((pos, fade, sr, sg, sb))

        reds, greens, blues = [0.0] * n, [0.0] * n, [0.0] * n
        for i, (r, g, b) in enumerate(ramp):
            u = i / denom
            # Low bed brighter toward bottom (u -> 1)
            bed = 0.12 + 0.20 * (u * u)
            reds[i], greens[i], blues[i] = r * bed, g * bed, b * bed
        # A spark only reaches a few pixels: visit those instead of testing every spark on every pixel.
        for pos, fade, sr, sg, sb in sparks:
            for i in range(max(0, int(pos - 2.5) - 1), min(n, int(pos + 2.5) + 2)):
                d = i - pos
                if -2.5 <= d <= 2.5:
                    glow = math.exp(-(d * d) / 0.85) * fade
                    reds[i] += (sr * 0.85 + 255.0 * 0.15) * glow
                    greens[i] += (sg * 0.85 + 200.0 * 0.15) * glow
                    blues[i] += sb * 0.85 * glow
        for i in range(n):
            off = i * 3
            buf[off] = _clamp_byte(reds[i] * bright)
            buf[off + 1] = _clamp_byte(greens[i] * bright)
            buf[off + 2] = _clamp_byte(blues[i] * bright)

    elif motion == "rain":
        # 14 independent 1-LED droplets gliding downward (0 -> n-1) with fading trails
        drop_count = 14
        drops: list[tuple[float, float, float, float, float, float]] = []
        for k in range(drop_count):
            rate = (0.28 + _hash_unit(k * 29 + 13) * 0.38) * spd
            phase = (t * rate + _hash_unit(k * 47 + 3) + po) % 1.0
            pos = phase * (n + 12) - 4.0
            trail_len = 5.0 + _hash_unit(k * 61 + 17) * 7.0
            # Fades over the last 6 LEDs so the respawn at the top is not a pop
            amp = min(1.0, (n + 8.0 - pos) / 6.0)
            dr, dg, db = _sample_stops(stops, _hash_unit(k * 71 + 2), smooth)
            drops.append((pos, trail_len, dr, dg, db, amp))

        reds = [r * 0.10 for r, _, _ in ramp]
        greens = [g * 0.10 for _, g, _ in ramp]
        blues = [b * 0.10 for _, _, b in ramp]
        for pos, trail_len, dr, dg, db, amp in drops:
            reach = trail_len * 4.0
            for i in range(max(0, int(pos - reach) - 1), min(n, int(pos + 1.0) + 2)):
                behind = pos - i  # positive above the falling droplet head
                if -1.0 < behind <= reach:
                    # Head: 1-LED coverage tent. Trail: fills in over the LED behind the head as the
                    # head's weight falls away, so nothing steps as the droplet passes.
                    head_w = 1.0 - abs(behind) if abs(behind) < 1.0 else 0.0
                    trail = 0.78 * math.exp(-max(behind, 0.0) / trail_len) * min(1.0, max(behind, 0.0))
                    reds[i] += ((dr * 0.75 + 255.0 * 0.25) * head_w + dr * trail) * amp
                    greens[i] += ((dg * 0.75 + 255.0 * 0.25) * head_w + dg * trail) * amp
                    blues[i] += ((db * 0.75 + 255.0 * 0.25) * head_w + db * trail) * amp
        for i in range(n):
            off = i * 3
            buf[off] = _clamp_byte(reds[i] * bright)
            buf[off + 1] = _clamp_byte(greens[i] * bright)
            buf[off + 2] = _clamp_byte(blues[i] * bright)

    elif motion == "prism":
        t_shift = t * spd * 0.18 + po
        t_wave = t * spd * 1.1 + po_rad
        t_shim = t * spd * 2.1 + po_rad
        for i in range(n):
            u = i / denom
            u_shifted = u + 0.18 * math.sin(u * _TWO_PI * 2.0 + t_wave) + t_shift
            r, g, b = _sample_cyclic(stops, u_shifted, smooth, looped)
            shimmer = 0.76 + 0.24 * math.sin(u * _TWO_PI * 5.0 - t_shim)
            off = i * 3
            buf[off] = _clamp_byte(r * shimmer * bright)
            buf[off + 1] = _clamp_byte(g * shimmer * bright)
            buf[off + 2] = _clamp_byte(b * shimmer * bright)

    elif motion == "sound":
        lvl = max(0, min(255, int(mic_level)))
        pk = max(lvl, max(0, min(255, int(mic_peak))))
        beat = bool(mic_beat)
        if lvl == 0 and pk == 0 and not beat:
            # Gentle breathing idle pulse when silent
            idle = 0.20 + 0.25 * (0.5 + 0.5 * math.cos(t * spd * 1.3 + po_rad))
            ww_val = base_ww * idle
            cw_val = base_cw * idle
            for i, (r, g, b) in enumerate(ramp):
                off = i * 3
                buf[off] = _clamp_byte(r * idle * bright)
                buf[off + 1] = _clamp_byte(g * idle * bright)
                buf[off + 2] = _clamp_byte(b * idle * bright)
        else:
            lvl_f = lvl / 255.0
            pk_f = pk / 255.0
            bar_h = 0.08 + 0.92 * lvl_f
            beat_boost = 0.35 if beat else 0.0
            if beat:
                ww_val = min(float(WHITE_CH_CAP), base_ww * 1.25)
                cw_val = min(float(WHITE_CH_CAP), base_cw * 1.25)
            for i, (r, g, b) in enumerate(ramp):
                y = 1.0 - i / denom  # 0 at bottom, 1 at top
                if y <= bar_h:
                    level = 0.65 + 0.35 * (y / max(0.05, bar_h))
                    rr = r * level + 255.0 * beat_boost * 0.5
                    gg = g * level + 255.0 * beat_boost * 0.5
                    bb = b * level + 255.0 * beat_boost * 0.5
                else:
                    # Smooth falloff above crest
                    fall = math.exp(-(y - bar_h) * 20.0)
                    rr = r * (0.06 + 0.55 * fall)
                    gg = g * (0.06 + 0.55 * fall)
                    bb = b * (0.06 + 0.55 * fall)
                # Crisp peak-hold marker dot
                peak_d = abs(y - pk_f)
                if peak_d < 0.025 and pk_f > 0.05:
                    dot = 1.0 - (peak_d / 0.025)
                    rr += (r * 0.4 + 255.0 * 0.6) * dot
                    gg += (g * 0.4 + 255.0 * 0.6) * dot
                    bb += (b * 0.4 + 255.0 * 0.6) * dot
                off = i * 3
                buf[off] = _clamp_byte(rr * bright)
                buf[off + 1] = _clamp_byte(gg * bright)
                buf[off + 2] = _clamp_byte(bb * bright)

    ww_out = max(0, min(WHITE_CH_CAP, round(ww_val)))
    cw_out = max(0, min(WHITE_CH_CAP, round(cw_val)))
    return bytes(buf), ww_out, cw_out


# -- Pure H60B0 3-Zone Renderer (8-LED Ring + 5-ch Ripple + Bottom White) -------------


def _vivid_stop_color(stops: tuple[StreamStop, ...]) -> tuple[float, float, float]:
    """Pick the most colourful stop for the ceiling ripple projector."""
    best = stops[0].color
    best_chroma = -1.0
    for st in stops:
        _, chroma, _ = pal.to_lch(st.color)
        if chroma > best_chroma:
            best_chroma = chroma
            best = st.color
    return float(best[0]), float(best[1]), float(best[2])


def render_h60b0_stream_frame(
    spec: StreamSpec,
    t_s: float,
    *,
    mic_level: int = 0,
    mic_peak: int = 0,
    mic_beat: bool = False,
    phase_offset: float = 0.0,
    hue_shift_deg: float = 0.0,
    limits: bool = True,
    budget_pct: int = H60B0_BUDGET_MIN_PCT,
) -> tuple[bytes, Rgb, int, int, int, int]:
    """One H60B0 frame `(ring_24b, ripple_rgb, ripple_ww, ripple_cw, bottom_ww, bottom_cw)`.

    `limits=True` (the lamp path) returns the bytes the controller would output at 100% under the opt-in
    power budget `budget_pct` (`E7`, 100..150), scaled linearly by `spec.brightness`. `limits=False`
    (card preview) returns the intended colours, brightness applied before any clamp.
    """
    if not limits:
        return _render_h60b0_raw(
            spec, t_s, mic_level=mic_level, mic_peak=mic_peak, mic_beat=mic_beat,
            phase_offset=phase_offset, hue_shift_deg=hue_shift_deg,
        )
    pct = spec.brightness
    ring, rip, rww, rcw, bww, bcw = _render_h60b0_raw(
        spec if pct >= 100 else replace(spec, brightness=100), t_s, mic_level=mic_level, mic_peak=mic_peak,
        mic_beat=mic_beat, phase_offset=phase_offset, hue_shift_deg=hue_shift_deg,
    )
    ring, rip, rww, rcw, bww, bcw = h60b0_controller_limits(ring, rip, rww, rcw, bww, bcw, budget_pct)
    if pct < 100:
        f = pct / 100.0
        lut = _brightness_lut(pct)
        ring = ring.translate(lut)
        rip = (lut[rip[0]], lut[rip[1]], lut[rip[2]])
        rww, rcw, bww, bcw = (int(v * f + 0.5) for v in (rww, rcw, bww, bcw))
    return ring, rip, rww, rcw, bww, bcw


def _render_h60b0_raw(
    spec: StreamSpec,
    t_s: float,
    *,
    mic_level: int = 0,
    mic_peak: int = 0,
    mic_beat: bool = False,
    phase_offset: float = 0.0,
    hue_shift_deg: float = 0.0,
) -> tuple[bytes, Rgb, int, int, int, int]:
    """Render one H60B0 Patch 2 3-zone frame:
    `(ring_24b, ripple_rgb, ripple_ww, ripple_cw, bottom_ww, bottom_cw)`.

    All RGB and white outputs are 0..255 and scaled proportionally by `spec.brightness / 100.0`.
    The 8-LED side ring wraps cleanly as a closed circle while the 5-channel ceiling ripple
    projector harmonises with (or uses explicit `spec.ripple_color`) and the bottom downlight
    drives `PD1`/`PD0` warm/cold white simultaneously.
    """
    if hue_shift_deg:
        spec = shift_spec_hue(spec, hue_shift_deg)
    n = H60B0_NUM_PIXELS
    denom = float(n - 1)
    stops = spec.stops
    smooth = spec.smooth
    motion = spec.motion
    bright = max(0.01, min(1.0, spec.brightness / 100.0))
    spd = 0.15 + (spec.speed / 100.0) * 1.85
    looped = _is_looped(stops)

    t = 0.0 if (math.isnan(t_s) or math.isinf(t_s)) else float(t_s)
    po = 0.0 if (math.isnan(phase_offset) or math.isinf(phase_offset)) else float(phase_offset)
    po_rad = po * _TWO_PI

    base_bww = (spec.warm_white / 100.0) * H60B0_WHITE_CH_CAP * bright
    base_bcw = (spec.cold_white / 100.0) * H60B0_WHITE_CH_CAP * bright
    base_rww = (spec.ripple_warm_white / 100.0) * H60B0_WHITE_CH_CAP * bright
    base_rcw = (spec.ripple_cold_white / 100.0) * H60B0_WHITE_CH_CAP * bright
    bww_val, bcw_val = base_bww, base_bcw
    rww_val, rcw_val = base_rww, base_rcw

    fixed_rip = spec.ripple_color is not None
    if fixed_rip:
        assert spec.ripple_color is not None
        base_rip = (
            float(spec.ripple_color[0]),
            float(spec.ripple_color[1]),
            float(spec.ripple_color[2]),
        )
    else:
        base_rip = _vivid_stop_color(stops)
    rip_r, rip_g, rip_b = base_rip

    buf = bytearray(n * 3)

    if motion == "still":
        for i in range(n):
            r, g, b = _sample_stops(stops, i / denom, smooth)
            off = i * 3
            buf[off] = _clamp_byte(r * bright)
            buf[off + 1] = _clamp_byte(g * bright)
            buf[off + 2] = _clamp_byte(b * bright)
        rip_r, rip_g, rip_b = rip_r * bright, rip_g * bright, rip_b * bright

    elif motion == "flow":
        phase = (t * spd * 0.25 + po) % 1.0
        for i in range(n):
            r, g, b = _sample_cyclic(stops, (i / n) - phase, smooth, looped)
            off = i * 3
            buf[off] = _clamp_byte(r * bright)
            buf[off + 1] = _clamp_byte(g * bright)
            buf[off + 2] = _clamp_byte(b * bright)
        if not fixed_rip:
            rip_r, rip_g, rip_b = _sample_cyclic(stops, phase + 0.5, smooth, looped)
        shimmer = 0.85 + 0.15 * math.sin(t * spd * 1.1 + po_rad)
        rip_r, rip_g, rip_b = rip_r * shimmer * bright, rip_g * shimmer * bright, rip_b * shimmer * bright

    elif motion == "breathe":
        breath = 0.18 + 0.82 * (0.5 + 0.5 * math.cos(t * spd * 1.6 + po_rad))
        scale = bright * breath
        white_scale = 0.35 + 0.65 * breath
        bww_val = base_bww * white_scale
        bcw_val = base_bcw * white_scale
        rww_val = base_rww * white_scale
        rcw_val = base_rcw * white_scale
        for i in range(n):
            r, g, b = _sample_stops(stops, i / denom, smooth)
            off = i * 3
            buf[off] = _clamp_byte(r * scale)
            buf[off + 1] = _clamp_byte(g * scale)
            buf[off + 2] = _clamp_byte(b * scale)
        rip_breath = 0.25 + 0.75 * (0.5 + 0.5 * math.cos(t * spd * 1.6 + po_rad - 0.5))
        rip_r = base_rip[0] * rip_breath * bright
        rip_g = base_rip[1] * rip_breath * bright
        rip_b = base_rip[2] * rip_breath * bright

    elif motion == "twinkle":
        for i in range(n):
            r, g, b = _sample_stops(stops, i / denom, smooth)
            phase = _hash_unit(i * 17 + 3) * _TWO_PI
            freq = (1.3 + _hash_unit(i * 31 + 11) * 2.2) * spd
            s = math.sin(t * freq + phase + po_rad)
            spark = (s * s * s * s) if s > 0.0 else 0.0
            level = 0.30 + 0.70 * spark
            star = 0.32 * spark
            rr = r * level * (1.0 - star) + 255.0 * star
            gg = g * level * (1.0 - star) + 255.0 * star
            bb = b * level * (1.0 - star) + 255.0 * star
            off = i * 3
            buf[off] = _clamp_byte(rr * bright)
            buf[off + 1] = _clamp_byte(gg * bright)
            buf[off + 2] = _clamp_byte(bb * bright)
        if not fixed_rip:
            rip_r, rip_g, rip_b = _sample_cyclic(stops, (t * spd * 0.12 + po) % 1.0, smooth, looped)
        tw = 0.62 + 0.38 * (0.5 + 0.5 * math.sin(t * spd * 2.3 + po_rad))
        rip_r, rip_g, rip_b = rip_r * tw * bright, rip_g * tw * bright, rip_b * tw * bright

    elif motion == "chase":
        pulses = 2
        head_base = (t * spd * 0.55 + po) % 1.0
        colour_drift = ((t * spd * 0.55 + po) * 0.25) % 1.0  # unwrapped: see the H6072 chase
        tail_edge = math.exp(-0.35 * 8.5)
        lead_edge = math.exp(-0.10 * 24.0)
        for i in range(n):
            u = i / n
            r, g, b = _sample_cyclic(stops, u - colour_drift, smooth, looped)
            best = 0.0
            for k in range(pulses):
                center = (head_base + k / pulses) % 1.0
                dist = (center - u) % 1.0
                if dist < 0.35:
                    glow = (math.exp(-dist * 8.5) - tail_edge) / (1.0 - tail_edge)
                    if glow > best:
                        best = glow
                elif dist > 0.90:
                    glow = (math.exp(-(1.0 - dist) * 24.0) - lead_edge) / (1.0 - lead_edge)
                    if glow > best:
                        best = glow
            level = 0.12 + 0.88 * best
            hot = 0.22 * (best * best * best)
            off = i * 3
            buf[off] = _clamp_byte((r * level + 255.0 * hot) * bright)
            buf[off + 1] = _clamp_byte((g * level + 255.0 * hot) * bright)
            buf[off + 2] = _clamp_byte((b * level + 255.0 * hot) * bright)
        if not fixed_rip:
            rip_r, rip_g, rip_b = _sample_cyclic(stops, head_base + 0.5, smooth, looped)
        pulse = 0.55 + 0.45 * (0.5 + 0.5 * math.sin(head_base * _TWO_PI * 2.0))
        rip_r, rip_g, rip_b = rip_r * pulse * bright, rip_g * pulse * bright, rip_b * pulse * bright

    elif motion == "step":
        bands = max(2, min(n, len(stops)))
        step_idx = int(math.floor(t * spd * 1.4 + po * bands))
        for i in range(n):
            band_pos = ((i * bands) // n + step_idx) % bands
            u = _step_u(stops, band_pos, bands, smooth)
            r, g, b = _sample_stops(stops, u, smooth)
            off = i * 3
            buf[off] = _clamp_byte(r * bright)
            buf[off + 1] = _clamp_byte(g * bright)
            buf[off + 2] = _clamp_byte(b * bright)
        if not fixed_rip:
            rip_pos = _step_u(stops, (step_idx + 1) % bands, bands, smooth)
            rip_r, rip_g, rip_b = _sample_stops(stops, rip_pos, smooth)
        rip_r, rip_g, rip_b = rip_r * bright, rip_g * bright, rip_b * bright

    elif motion == "comet":
        # Continuous orbit around the 8-LED ring with bright head & smooth fading tail
        head = ((t * spd * 0.65 + po) * n) % n
        tail_len = 2.6
        for i in range(n):
            u = i / n
            r, g, b = _sample_cyclic(stops, u + (t * spd * 0.08 + po), smooth, looped)
            behind = (head - i) % n
            d_head = min(behind, n - behind)
            level = 0.08 + 0.92 * math.exp(-behind / tail_len)
            rr, gg, bb = r * level, g * level, b * level
            if d_head < 1.0:
                # 1-LED head with linear sub-pixel coverage: it glides around the ring instead of hopping
                cover = 1.0 - d_head
                rr += (r * 0.55 + 255.0 * 0.45 - rr) * cover
                gg += (g * 0.55 + 255.0 * 0.45 - gg) * cover
                bb += (b * 0.55 + 255.0 * 0.45 - bb) * cover
            off = i * 3
            buf[off] = _clamp_byte(rr * bright)
            buf[off + 1] = _clamp_byte(gg * bright)
            buf[off + 2] = _clamp_byte(bb * bright)
        # Ceiling ripple pulses softly in complementary palette hues
        if not fixed_rip:
            rip_r, rip_g, rip_b = _sample_cyclic(stops, (head / n) + 0.5, smooth, looped)
        rip_pulse = 0.55 + 0.45 * (0.5 + 0.5 * math.cos(t * spd * 2.0 + po_rad))
        rip_r = rip_r * rip_pulse * bright
        rip_g = rip_g * rip_pulse * bright
        rip_b = rip_b * rip_pulse * bright

    elif motion == "aurora":
        t1 = t * spd * 0.90 + po_rad
        t2 = t * spd * 0.63 + po_rad
        t3 = t * spd * 0.41 + po_rad
        for i in range(n):
            u = i / n
            w1 = 0.5 + 0.5 * math.sin(u * _TWO_PI + t1)
            w2 = 0.5 + 0.5 * math.sin(u * _TWO_PI * 2.0 - t2 + 1.3)
            w3 = 0.5 + 0.5 * math.sin(u * _TWO_PI + t3 + 2.6)
            cpos = u * 0.50 + w1 * 0.30 + w2 * 0.20
            r, g, b = _sample_cyclic(stops, cpos, smooth, looped)
            intensity = 0.28 + 0.72 * (0.55 * w1 + 0.45 * w2) * (0.70 + 0.30 * w3)
            off = i * 3
            buf[off] = _clamp_byte(r * intensity * bright)
            buf[off + 1] = _clamp_byte(g * intensity * bright)
            buf[off + 2] = _clamp_byte(b * intensity * bright)
        rw1 = 0.5 + 0.5 * math.sin(t1 * 0.75 + 0.9)
        rw2 = 0.5 + 0.5 * math.sin(-t2 * 0.85 + 2.1)
        if not fixed_rip:
            rip_r, rip_g, rip_b = _sample_cyclic(stops, 0.5 * rw1 + 0.5 * rw2, smooth, looped)
        rip_int = 0.45 + 0.55 * (0.6 * rw1 + 0.4 * rw2)
        rip_r, rip_g, rip_b = rip_r * rip_int * bright, rip_g * rip_int * bright, rip_b * rip_int * bright

    elif motion == "embers":
        # Warm glowing ring bed + organic flickering ember sparks + hearth ceiling glow
        for i in range(n):
            u = i / denom
            r, g, b = _sample_stops(stops, u, smooth)
            f1 = 0.5 + 0.5 * math.sin(t * spd * (2.2 + _hash_unit(i * 19 + 5) * 2.4) + _hash_unit(i * 37 + 1) * _TWO_PI + po_rad)
            f2 = 0.5 + 0.5 * math.sin(t * spd * (4.1 + _hash_unit(i * 29 + 7) * 2.0) + i * 1.7 + po_rad)
            flicker = 0.28 + 0.72 * (0.65 * f1 + 0.35 * (f2 * f2))
            spark = (f1 * f2) ** 3
            rr = r * flicker + 255.0 * 0.22 * spark
            gg = g * flicker + 190.0 * 0.22 * spark
            bb = b * flicker
            off = i * 3
            buf[off] = _clamp_byte(rr * bright)
            buf[off + 1] = _clamp_byte(gg * bright)
            buf[off + 2] = _clamp_byte(bb * bright)
        rf1 = 0.5 + 0.5 * math.sin(t * spd * 1.9 + 0.4 + po_rad)
        rf2 = 0.5 + 0.5 * math.sin(t * spd * 3.7 + 1.9 + po_rad)
        if not fixed_rip:
            rip_r, rip_g, rip_b = _sample_stops(stops, 0.3 + 0.7 * rf1, smooth)
        hearth = 0.45 + 0.55 * (0.65 * rf1 + 0.35 * rf2)
        rip_r, rip_g, rip_b = rip_r * hearth * bright, rip_g * hearth * bright, rip_b * hearth * bright

    elif motion == "rain":
        # Cool ambient ring + independent shimmering droplet glints around the 8-LED ring
        attack = 0.05  # a glint ramps up over 5% of its cycle (tens of ms) instead of popping in one frame
        for i in range(n):
            u = i / denom
            r, g, b = _sample_stops(stops, u, smooth)
            rate = (0.45 + _hash_unit(i * 23 + 9) * 0.55) * spd
            phase = (t * rate + _hash_unit(i * 47 + 3) + po) % 1.0
            drop = phase / attack if phase < attack else math.exp(-(phase - attack) * 7.0)
            rr = r * (0.18 + 0.82 * drop) + 255.0 * 0.25 * (drop * drop)
            gg = g * (0.18 + 0.82 * drop) + 255.0 * 0.25 * (drop * drop)
            bb = b * (0.18 + 0.82 * drop) + 255.0 * 0.25 * (drop * drop)
            off = i * 3
            buf[off] = _clamp_byte(rr * bright)
            buf[off + 1] = _clamp_byte(gg * bright)
            buf[off + 2] = _clamp_byte(bb * bright)
        if not fixed_rip:
            rip_r, rip_g, rip_b = _sample_cyclic(stops, (t * spd * 0.14 + po) % 1.0, smooth, looped)
        rip_glint = 0.55 + 0.45 * (0.5 + 0.5 * math.sin(t * spd * 2.1 + 0.8 + po_rad))
        rip_r = rip_r * rip_glint * bright
        rip_g = rip_g * rip_glint * bright
        rip_b = rip_b * rip_glint * bright

    elif motion == "prism":
        t_shift = t * spd * 0.22 + po
        t_wave = t * spd * 1.1 + po_rad
        t_shim = t * spd * 2.1 + po_rad
        for i in range(n):
            u = i / n
            u_shifted = u + 0.18 * math.sin(u * _TWO_PI * 2.0 + t_wave) + t_shift
            r, g, b = _sample_cyclic(stops, u_shifted, smooth, looped)
            shimmer = 0.78 + 0.22 * math.sin(u * _TWO_PI * 3.0 - t_shim)
            off = i * 3
            buf[off] = _clamp_byte(r * shimmer * bright)
            buf[off + 1] = _clamp_byte(g * shimmer * bright)
            buf[off + 2] = _clamp_byte(b * shimmer * bright)
        if not fixed_rip:
            rip_r, rip_g, rip_b = _sample_cyclic(stops, t_shift * 1.35 + 0.33, smooth, looped)
        rip_sh = 0.82 + 0.18 * math.sin(t_shim * 0.7)
        rip_r, rip_g, rip_b = rip_r * rip_sh * bright, rip_g * rip_sh * bright, rip_b * rip_sh * bright

    elif motion == "sound":
        lvl = max(0, min(255, int(mic_level)))
        pk = max(lvl, max(0, min(255, int(mic_peak))))
        beat = bool(mic_beat)
        if lvl == 0 and pk == 0 and not beat:
            idle = 0.22 + 0.25 * (0.5 + 0.5 * math.cos(t * spd * 1.3 + po_rad))
            bww_val = base_bww * idle
            bcw_val = base_bcw * idle
            rww_val = base_rww * idle
            rcw_val = base_rcw * idle
            for i in range(n):
                r, g, b = _sample_stops(stops, i / denom, smooth)
                off = i * 3
                buf[off] = _clamp_byte(r * idle * bright)
                buf[off + 1] = _clamp_byte(g * idle * bright)
                buf[off + 2] = _clamp_byte(b * idle * bright)
            rip_r = base_rip[0] * idle * bright
            rip_g = base_rip[1] * idle * bright
            rip_b = base_rip[2] * idle * bright
        else:
            lvl_f = lvl / 255.0
            pk_f = pk / 255.0
            beat_boost = 0.40 if beat else 0.0
            if beat:
                bww_val = min(float(H60B0_WHITE_CH_CAP), base_bww * 1.25)
                bcw_val = min(float(H60B0_WHITE_CH_CAP), base_bcw * 1.25)
                rww_val = min(float(H60B0_WHITE_CH_CAP), base_rww * 1.30)
                rcw_val = min(float(H60B0_WHITE_CH_CAP), base_rcw * 1.30)
            # Symmetric bloom around the 8-LED ring from bottom (0) outward
            lit_half = 0.15 + 0.85 * lvl_f
            for i in range(n):
                u = i / n
                # Distance from front of ring (0.0..1.0 symmetrically across 4 pairs)
                sym = min(i, n - i) / (n / 2.0)
                r, g, b = _sample_cyclic(stops, u + (t * spd * 0.15 + po), smooth, looped)
                if sym <= lit_half:
                    level = 0.55 + 0.45 * lvl_f
                    rr = r * level + 255.0 * beat_boost * 0.45
                    gg = g * level + 255.0 * beat_boost * 0.45
                    bb = b * level + 255.0 * beat_boost * 0.45
                else:
                    fall = math.exp(-(sym - lit_half) * 6.0)
                    rr = r * (0.10 + 0.55 * fall)
                    gg = g * (0.10 + 0.55 * fall)
                    bb = b * (0.10 + 0.55 * fall)
                if abs(sym - pk_f) < 0.18 and pk_f > 0.15:
                    dot = 1.0 - abs(sym - pk_f) / 0.18
                    rr += (r * 0.4 + 255.0 * 0.6) * dot * 0.5
                    gg += (g * 0.4 + 255.0 * 0.6) * dot * 0.5
                    bb += (b * 0.4 + 255.0 * 0.6) * dot * 0.5
                off = i * 3
                buf[off] = _clamp_byte(rr * bright)
                buf[off + 1] = _clamp_byte(gg * bright)
                buf[off + 2] = _clamp_byte(bb * bright)
            # Ceiling ripple blooms vibrantly on live audio & beats
            if not fixed_rip:
                rip_r, rip_g, rip_b = _sample_cyclic(stops, lvl_f * 0.65 + (t * spd * 0.1 + po), smooth, looped)
            rip_level = 0.25 + 0.75 * lvl_f
            rip_r = (rip_r * rip_level + 255.0 * beat_boost * 0.55) * bright
            rip_g = (rip_g * rip_level + 255.0 * beat_boost * 0.55) * bright
            rip_b = (rip_b * rip_level + 255.0 * beat_boost * 0.55) * bright

    ripple_out: Rgb = (_clamp_byte(rip_r), _clamp_byte(rip_g), _clamp_byte(rip_b))
    rww_out = max(0, min(H60B0_WHITE_CH_CAP, round(rww_val)))
    rcw_out = max(0, min(H60B0_WHITE_CH_CAP, round(rcw_val)))
    bww_out = max(0, min(H60B0_WHITE_CH_CAP, round(bww_val)))
    bcw_out = max(0, min(H60B0_WHITE_CH_CAP, round(bcw_val)))
    return bytes(buf), ripple_out, rww_out, rcw_out, bww_out, bcw_out


def _bytes_to_hex_list(rgb_bytes: bytes) -> list[str]:
    return [
        f"#{rgb_bytes[i]:02x}{rgb_bytes[i + 1]:02x}{rgb_bytes[i + 2]:02x}"
        for i in range(0, len(rgb_bytes), 3)
    ]


def _rgb_to_hex(rgb: Rgb) -> str:
    return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"


def render_stream_preview_frames(
    spec: StreamSpec, num_pixels: int = 24, *, h60b0: bool | None = None
) -> dict[str, Any]:
    """Render card SVG preview frames for a `StreamSpec` (H6072 bar or H60B0 3-zone Uplighter)."""
    norm = normalize_stream_spec(spec)
    # Render preview at full brightness so dim looks stay legible in the card SVG
    preview_spec = norm.with_brightness(100)
    use_h60b0 = bool(h60b0) if h60b0 is not None else (int(num_pixels) == H60B0_NUM_PIXELS)

    if use_h60b0:
        white_blend = {
            "warm": norm.warm_white,
            "cold": norm.cold_white,
            "ripple_warm": norm.ripple_warm_white,
            "ripple_cold": norm.ripple_cold_white,
        }
        if norm.motion == "still":
            ring, rip, _, _, _, _ = render_h60b0_stream_frame(preview_spec, 0.0, limits=False)
            return {
                "fps": PREVIEW_FPS,
                "loop_ms": 0,
                "frames": [_bytes_to_hex_list(ring)],
                "ripple": [_rgb_to_hex(rip)],
                "approximate": False,
                "white_blend": white_blend,
            }
        frame_count = 60  # 3.0 s loop at 20 fps
        loop_ms = round(frame_count * 1000 / PREVIEW_FPS)
        frames: list[list[str]] = []
        ripple_frames: list[str] = []
        for f in range(frame_count):
            t_s = f / PREVIEW_FPS
            if norm.motion == "sound":
                wave = 0.5 + 0.5 * math.sin(t_s * _TWO_PI * 1.0)
                lvl = round(45 + 175 * wave)
                pk = min(255, lvl + 35)
                beat = (f % 15) == 0
                ring, rip, _, _, _, _ = render_h60b0_stream_frame(
                    preview_spec, t_s, mic_level=lvl, mic_peak=pk, mic_beat=beat, limits=False
                )
            else:
                ring, rip, _, _, _, _ = render_h60b0_stream_frame(preview_spec, t_s, limits=False)
            frames.append(_bytes_to_hex_list(ring))
            ripple_frames.append(_rgb_to_hex(rip))
        return {
            "fps": PREVIEW_FPS,
            "loop_ms": loop_ms,
            "frames": frames,
            "ripple": ripple_frames,
            "approximate": False,
            "white_blend": white_blend,
        }

    n = max(1, min(DEFAULT_NUM_PIXELS, int(num_pixels)))
    white_blend = {"warm": norm.warm_white, "cold": norm.cold_white}

    if norm.motion == "still":
        rgb, _, _ = render_stream_frame(preview_spec, 0.0, num_pixels=n, limits=False)
        return {
            "fps": PREVIEW_FPS,
            "loop_ms": 0,
            "frames": [_bytes_to_hex_list(rgb)],
            "approximate": False,
            "white_blend": white_blend,
        }

    frame_count = 60  # 3.0 s loop at 20 fps
    loop_ms = round(frame_count * 1000 / PREVIEW_FPS)
    frames = []
    for f in range(frame_count):
        t_s = f / PREVIEW_FPS
        if norm.motion == "sound":
            # Synthetic audio envelope for visual preview on the card
            wave = 0.5 + 0.5 * math.sin(t_s * _TWO_PI * 1.0)
            lvl = round(45 + 175 * wave)
            pk = min(255, lvl + 35)
            beat = (f % 15) == 0
            rgb, _, _ = render_stream_frame(
                preview_spec, t_s, mic_level=lvl, mic_peak=pk, mic_beat=beat, num_pixels=n, limits=False
            )
        else:
            rgb, _, _ = render_stream_frame(preview_spec, t_s, num_pixels=n, limits=False)
        frames.append(_bytes_to_hex_list(rgb))

    return {
        "fps": PREVIEW_FPS,
        "loop_ms": loop_ms,
        "frames": frames,
        "approximate": False,
        "white_blend": white_blend,
    }


def still_colors(spec: StreamSpec, n: int) -> list[Rgb]:
    """The colour of each of `n` segments (0 = top) of a stream look at rest, at full brightness."""
    ramp = _ramp(spec.stops, n, spec.smooth)
    return [(_clamp_byte(r), _clamp_byte(g), _clamp_byte(b)) for r, g, b in ramp]


def stream_spec_fallback_frames(lamp: LibreveeLamp, spec: StreamSpec) -> list[bytes]:
    """Build valid 20-byte fallback frames (for storage/stock replay) representing `spec`."""
    norm = normalize_stream_spec(spec)
    n = max(1, lamp.segment_count)
    out: list[bytes] = [fr.master_brightness(norm.brightness)]

    # Group segments with identical sampled colors into single mask frames
    grouped: dict[Rgb, list[int]] = {}
    for i, rgb in enumerate(still_colors(norm, n)):
        grouped.setdefault(rgb, []).append(i)

    all_black = all(rgb == (0, 0, 0) for rgb in grouped)
    if all_black and (norm.warm_white > 0 or norm.cold_white > 0):
        ratio = norm.cold_white / max(1, norm.warm_white + norm.cold_white)
        kelvin = round(
            lamp.model.min_kelvin + ratio * (lamp.model.max_kelvin - lamp.model.min_kelvin)
        )
        if lamp.model.zones:
            out.append(fr.side_color(pal.kelvin_to_rgb(kelvin), kelvin, lamp.all_segments_mask))
        else:
            out.append(lamp.h6072_color_frame((0, 0, 0), kelvin, lamp.all_segments_mask))
    else:
        for rgb, indices in grouped.items():
            mask = lamp.segment_mask(indices)
            if lamp.model.zones:
                out.append(fr.side_color(rgb, None, mask))
            else:
                out.append(lamp.h6072_color_frame(rgb, None, mask))
    if lamp.model.zones and norm.ripple_color is not None and norm.ripple_color != (0, 0, 0):
        out.append(fr.ripple_color(norm.ripple_color, None))
    out.append(fr.gradient(norm.smooth))
    return out


# -- Live Async Stream Runner ---------------------------------------------------------


_UNSET: Any = object()


class StreamRunner:
    """Manages the live animation loop for one `LibreveeLamp` (35 fps H6072 / 50 fps H60B0)."""

    def __init__(
        self,
        lamp: LibreveeLamp,
        *,
        fps: float | None = None,
        phase_offset: float = 0.0,
        hue_shift_deg: float = 0.0,
        clock_fn: Callable[[], float] | None = None,
        mic_reader: Callable[[], tuple[int, int, bool]] | None = None,
    ) -> None:
        self._lamp = lamp
        default_fps = H60B0_FPS if lamp.model.zones else DEFAULT_FPS
        self._fps = max(1.0, float(default_fps if fps is None else fps))
        self._default_phase_offset: float = float(phase_offset)
        self._default_hue_shift_deg: float = float(hue_shift_deg)
        self._default_clock_fn: Callable[[], float] | None = clock_fn
        self._default_mic_reader: Callable[[], tuple[int, int, bool]] | None = mic_reader
        self._phase_offset: float = self._default_phase_offset
        self._hue_shift_deg: float = self._default_hue_shift_deg
        self._clock_fn: Callable[[], float] | None = self._default_clock_fn
        self._mic_reader: Callable[[], tuple[int, int, bool]] | None = self._default_mic_reader
        self._spec: StreamSpec | None = None
        self._render_spec: StreamSpec | None = None
        self._name: str | None = None
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._frame_sent = asyncio.Event()
        self._spec_gen: int = 0
        self._sent_gen: int = 0
        self._start_time: float = 0.0
        self._logged_error: bool = False

    @property
    def active_spec(self) -> StreamSpec | None:
        return self._spec

    @property
    def active_name(self) -> str | None:
        return self._name

    @property
    def active(self) -> bool:
        return self._spec is not None and self._task is not None and not self._task.done()

    @property
    def started_at(self) -> float:
        return self._start_time

    @property
    def phase_offset(self) -> float:
        return self._phase_offset

    @property
    def hue_shift_deg(self) -> float:
        return self._hue_shift_deg

    def clear_shared_mic(self) -> None:
        """Stop reading a shared sync microphone and revert to this lamp's own mic."""
        self._mic_reader = self._default_mic_reader

    async def _wait_for_gen(self, target_gen: int, timeout: float = 0.5) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while self._sent_gen < target_gen and self._task is not None and not self._task.done():
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            self._frame_sent.clear()
            if self._sent_gen >= target_gen or self._task is None or self._task.done():
                break
            try:
                await asyncio.wait_for(self._frame_sent.wait(), timeout=remaining)
            except TimeoutError:
                break

    async def async_start(
        self,
        spec: StreamSpec,
        name: str | None = None,
        *,
        phase_offset: float = _UNSET,
        hue_shift_deg: float = _UNSET,
        clock_fn: Callable[[], float] | None = _UNSET,
        mic_reader: Callable[[], tuple[int, int, bool]] | None = _UNSET,
    ) -> None:
        """Start streaming `spec`, or swap it in-place with zero dark flicker if already active."""
        norm = normalize_stream_spec(spec)
        self._phase_offset = (
            self._default_phase_offset if phase_offset is _UNSET else float(phase_offset)
        )
        self._hue_shift_deg = (
            self._default_hue_shift_deg if hue_shift_deg is _UNSET else float(hue_shift_deg)
        )
        self._clock_fn = self._default_clock_fn if clock_fn is _UNSET else clock_fn
        self._mic_reader = self._default_mic_reader if mic_reader is _UNSET else mic_reader
        self._spec = norm
        self._render_spec = shift_spec_hue(norm, self._hue_shift_deg)
        self._name = name
        self._spec_gen += 1
        target_gen = self._spec_gen
        if self._task is None or self._task.done():
            self._start_time = asyncio.get_running_loop().time()
            self._logged_error = False
            self._task = self._lamp.hass.async_create_background_task(
                self._run(), f"librevee-stream-{self._lamp.device_id}"
            )
        else:
            self._wake.set()
        await self._wait_for_gen(target_gen)

    async def async_update_brightness(self, pct: int) -> StreamSpec | None:
        """Update brightness of the active stream in-place without stopping it."""
        if self._spec is None:
            return None
        updated = self._spec.with_brightness(pct)
        self._spec = updated
        self._render_spec = shift_spec_hue(updated, self._hue_shift_deg)
        self._spec_gen += 1
        target_gen = self._spec_gen
        self._wake.set()
        await self._wait_for_gen(target_gen)
        return updated

    def _reset_sync_overrides(self) -> None:
        self._phase_offset = self._default_phase_offset
        self._hue_shift_deg = self._default_hue_shift_deg
        self._clock_fn = self._default_clock_fn
        self._mic_reader = self._default_mic_reader

    def cancel_now(self) -> bool:
        """Synchronously stop the stream task immediately (used from @callback handlers like RF)."""
        was_active = self._spec is not None or (self._task is not None and not self._task.done())
        self._spec_gen += 1
        self._spec = None
        self._render_spec = None
        self._name = None
        self._reset_sync_overrides()
        task = self._task
        self._task = None
        self._wake.set()
        if task is not None and not task.done():
            task.cancel()
        self._frame_sent.set()
        return was_active

    async def async_stop(self, *, send_stop: bool = True) -> None:
        """Stop the streaming task cleanly and optionally release the controller E0 lease."""
        was_active = self._spec is not None or (self._task is not None and not self._task.done())
        self._spec_gen += 1
        self._spec = None
        self._render_spec = None
        self._name = None
        self._reset_sync_overrides()
        task = self._task
        self._task = None
        self._wake.set()
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._frame_sent.set()
        if send_stop and was_active:
            try:
                await self._lamp._async_send_stream_stop()
            except Exception as err:  # noqa: BLE001 - swallow disconnect errors on shutdown
                _LOGGER.debug("Skipping lamp_stream_stop for %s: %s", self._lamp.name, err)

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        frame_interval = 1.0 / self._fps
        try:
            while self._spec is not None:
                spec = self._spec
                render_spec = self._render_spec or spec
                phase_offset = self._phase_offset
                clock_fn = self._clock_fn
                mic_reader = self._mic_reader
                gen = self._spec_gen
                if not self._lamp.connected:
                    self._sent_gen = max(self._sent_gen, gen)
                    self._frame_sent.set()  # nobody waits for a frame that cannot go out
                    if not await self._lamp_is_back():
                        self._give_up()
                        return
                    continue
                tick_start = loop.time()
                t_s = float(clock_fn()) if clock_fn is not None else (tick_start - self._start_time)
                if mic_reader is not None:
                    mic_lvl, mic_pk, mic_bt = mic_reader()
                else:
                    mic_lvl = self._lamp.microphone_level or 0
                    mic_pk = self._lamp.microphone_peak or 0
                    mic_bt = bool(self._lamp.microphone_beat)
                lease_ms = STILL_LEASE_MS if spec.motion == "still" else ACTIVE_LEASE_MS
                try:
                    if self._lamp.is_h60b0_stream:
                        ring_rgb, rip_rgb, r_ww, r_cw, b_ww, b_cw = render_h60b0_stream_frame(
                            render_spec,
                            t_s,
                            mic_level=mic_lvl,
                            mic_peak=mic_pk,
                            mic_beat=mic_bt,
                            phase_offset=phase_offset,
                            budget_pct=(
                                self._lamp.power_budget_pct if self._lamp.supports_power_budget else 100
                            ),
                        )
                        await self._lamp._async_send_h60b0_stream_frame(
                            ring_rgb, rip_rgb, r_ww, r_cw, b_ww, b_cw, lease_ms
                        )
                    else:
                        num_px = self._lamp.controller_num_pixels or DEFAULT_NUM_PIXELS
                        pixels, ww, cw = render_stream_frame(
                            render_spec,
                            t_s,
                            mic_level=mic_lvl,
                            mic_peak=mic_pk,
                            mic_beat=mic_bt,
                            num_pixels=num_px,
                            phase_offset=phase_offset,
                        )
                        await self._lamp._async_send_stream_frame(pixels, ww, cw, lease_ms)
                except asyncio.CancelledError:
                    raise
                except Exception as err:  # noqa: BLE001
                    if not self._lamp.connected:
                        continue
                    if not self._logged_error:
                        _LOGGER.warning(
                            "Transient 132-LED stream error on %s (will retry): %s",
                            self._lamp.name,
                            err,
                        )
                        self._logged_error = True
                    if self._spec_gen != gen:
                        continue
                    self._sent_gen = max(self._sent_gen, gen)
                    self._frame_sent.set()
                    self._wake.clear()
                    try:
                        await asyncio.wait_for(self._wake.wait(), timeout=0.25)
                    except TimeoutError:
                        pass
                    continue
                else:
                    self._logged_error = False
                    if self._spec_gen != gen:
                        # A newer spec arrived while this frame was in flight: render it immediately!
                        continue
                    self._sent_gen = max(self._sent_gen, gen)
                    self._frame_sent.set()

                if self._spec is None:
                    break
                if self._spec_gen != gen:
                    continue
                target_dt = STILL_KEEPALIVE_S if self._spec.motion == "still" else frame_interval
                elapsed = loop.time() - tick_start
                sleep_s = max(0.005, target_dt - elapsed)
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=sleep_s)
                except TimeoutError:
                    pass
        finally:
            self._frame_sent.set()
            if self._task is asyncio.current_task():
                self._task = None

    async def _lamp_is_back(self) -> bool:
        """Wait out a dropout. False when it lasts too long, or live streaming is gone for good."""
        _LOGGER.debug("Live look on %s is waiting for the lamp", self._lamp.name)
        loop = asyncio.get_running_loop()
        end = loop.time() + RESUME_WINDOW_S
        seen = False
        while loop.time() < end:
            await asyncio.sleep(RESUME_POLL_S)
            ready = self._lamp.connected and self._lamp.supports_hd_stream
            if ready and seen:
                # The lamp's own report came first: had it come back switched off, this task would be gone.
                await self._lamp._async_resume_stream(self._spec)
                return True
            seen = ready
        return False

    def _give_up(self) -> None:
        self._task = None
        self._spec = None
        self._render_spec = None
        self._name = None
        self._reset_sync_overrides()
        self._lamp._on_stream_stopped_unexpectedly()
