"""The effect spec (v1), what each lamp can do, and the validator that keeps both honest.

A spec is plain JSON-able data. `derive_spec` builds one from a palette plus a few choices (what
the rules engine and the model output both produce); `validate_spec` is the single gate every spec
passes before it can reach a lamp: it clamps to what the lamp can show and reports what it changed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import palette as pal

SPEC_VERSION = 1
LAYOUTS = ("gradient", "bands", "spots", "solid")
ENERGIES = ("calm", "medium", "lively")
LOOK_TYPES = ("solid", "gradient", "bands", "spots", "white")
SPREADS = ("along", "mirror", "alternate", "random")
MOTIONS = ("none", "flow", "breathe", "twinkle", "wave", "pulse", "chase", "step", "ripple")
HD_ONLY_MOTIONS = ("comet", "aurora", "embers", "rain", "prism", "sound")
# What a model may ask for: `wave` and `pulse` exist only as close relatives of these.
MODEL_MOTIONS = ("none", "flow", "breathe", "twinkle", "chase", "step")
HD_MODEL_MOTIONS = (*MODEL_MOTIONS, *HD_ONLY_MOTIONS)
BODY_MOTIONS = ("none", "flow", "breathe", "twinkle", "wave", "pulse", "chase", "step")
ALL_HD_MOTIONS = (*BODY_MOTIONS, *HD_ONLY_MOTIONS)
ALL_MOTIONS = (*MOTIONS, *HD_ONLY_MOTIONS)
NIGHT_MAX_COLD_WHITE = 20
DIRECTIONS = ("cw", "ccw", "up", "down")
PART_ORDER = ("body", "projector", "base")
ROLES = ("dominant", "secondary", "accent", "highlight")
MIN_BRIGHTNESS = 5  # the look must stay visible
H60B0_HD_MIN_BRIGHTNESS = 2  # patched H60B0 2% night-light floor
NIGHT_BRIGHTNESS = 40  # at night nothing is blinding
NIGHT_MAX_KELVIN = 4000
MOTOR_MODES = ("stock", "forward", "reverse", "pendulum")
_MOTOR_MODE_ALIASES = {"fwd": "forward", "rev": "reverse", "oscillate": "pendulum", "osc": "pendulum"}
MOTOR_FREQ_MIN = 15
MOTOR_FREQ_MAX = 180
MOTOR_OSC_MIN_S = 3
MOTOR_OSC_MAX_S = 60
MOTOR_OSC_DEFAULT_S = 6
# Lit parts of an H60B0 may be any two of three. Preferred pairs, best first.
PAIR_PREFERENCE = (("body", "projector"), ("body", "base"), ("projector", "base"))
RIPPLE_SPEED = {"calm": 12, "medium": 30, "lively": 55}
ENERGY_SPEED = {"calm": 28, "medium": 50, "lively": 76}  # body motion when the spec names no speed


@dataclass(frozen=True)
class PartCaps:
    motions: tuple[str, ...]
    min_kelvin: int
    max_kelvin: int
    rgb: bool


CAPABILITIES: dict[str, dict[str, PartCaps]] = {
    "H6072": {"body": PartCaps(BODY_MOTIONS, 2000, 9000, True)},
    "H60B0": {
        "body": PartCaps(BODY_MOTIONS, 2700, 6500, True),
        "projector": PartCaps(("none", "ripple"), 2700, 6500, True),
        "base": PartCaps(("none",), 2700, 6500, False),
    },
}

COLOR_NAMES = {
    "red": "#e8343c", "orange": "#ff8a1f", "amber": "#ffb000", "yellow": "#ffd91a",
    "lime": "#a6e22e", "green": "#2fbf5a", "teal": "#1fb5a6", "cyan": "#22d3ee",
    "blue": "#2f6df0", "navy": "#1a2a78", "indigo": "#4b3bc4", "purple": "#8e44d9",
    "violet": "#8a5cf5", "magenta": "#e03ab4", "pink": "#ff6fa8", "rose": "#ff5d8f",
    "coral": "#ff7a5c", "gold": "#ffc233", "white": "#fff4e6", "warm white": "#ffb06a",
    "cool white": "#dbe8ff", "peach": "#ffb08a", "mint": "#7ee8b5", "lavender": "#b9a5f5",
}


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _int(value: object, default: int) -> int:
    try:
        return int(round(float(value)))  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default


def lit_pair(wanted: list[str]) -> list[str]:
    """The parts that may stay lit: at most two, by preference (`body` + `projector` first)."""
    if len(wanted) <= 2:
        return wanted
    for pair in PAIR_PREFERENCE:
        if all(p in wanted for p in pair):
            return list(pair)
    return wanted[:2]


def palette_rgb(entry: dict[str, Any]) -> pal.Rgb:
    if "hex" in entry:
        return pal.parse_hex(entry["hex"]) or (255, 255, 255)
    return pal.kelvin_to_rgb(int(entry["kelvin"]))


def _entry(value: object) -> dict[str, Any] | None:
    """One palette entry from a hex string, a colour name or an object; else None."""
    if isinstance(value, str):
        text = value.strip()
        rgb = pal.parse_hex(text) or pal.parse_hex(COLOR_NAMES.get(text.lower(), ""))
        return {"hex": pal.to_hex(rgb)} if rgb else None
    if isinstance(value, dict):
        if "hex" in value:
            rgb = pal.parse_hex(value["hex"])
            if rgb:
                return {"hex": pal.to_hex(rgb)}
        if "kelvin" in value:
            return {"kelvin": _int(value["kelvin"], 2700)}
    return None


def _assign_roles(entries: list[dict[str, Any]]) -> None:
    for i, entry in enumerate(entries):
        entry["role"] = ROLES[i] if i < len(ROLES) else "accent"


def _warm_index(entries: list[dict[str, Any]]) -> int:
    """The palette entry best suited to a white light: the least saturated, then the warmest."""

    def key(i: int) -> tuple[float, float]:
        _, chroma, hue = pal.to_lch(palette_rgb(entries[i]))
        warmth = abs(((hue - 60 + 180) % 360) - 180)  # distance from orange
        return (round(chroma, 2), warmth)

    return min(range(len(entries)), key=key)


def _parse_stop_color(value: object) -> list[int] | None:
    if isinstance(value, str):
        rgb = pal.parse_hex(value) or pal.parse_hex(COLOR_NAMES.get(value.strip().lower(), ""))
        return [rgb[0], rgb[1], rgb[2]] if rgb else None
    if isinstance(value, (list, tuple)) and len(value) == 3:
        return [
            int(_clamp(_int(value[0], 0), 0, 255)),
            int(_clamp(_int(value[1], 0), 0, 255)),
            int(_clamp(_int(value[2], 0), 0, 255)),
        ]
    return None


def clean_stops(raw_stops: object, limit: int = 16) -> list[dict[str, Any]]:
    if not isinstance(raw_stops, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_stops:
        if not isinstance(item, dict):
            continue
        color = _parse_stop_color(item.get("color") if "color" in item else item.get("hex"))
        if color is None:
            continue
        try:
            pos = float(item.get("pos", 0.0))
        except (TypeError, ValueError):
            pos = 0.0
        out.append({"pos": round(_clamp(pos, 0.0, 1.0), 4), "color": color})
    out.sort(key=lambda s: s["pos"])
    if len(out) > limit:
        last = len(out) - 1
        out = [out[round(i * last / (limit - 1))] for i in range(limit)]
    return out


def _clean_motor(raw: object) -> tuple[dict[str, Any] | None, bool]:
    """Validate optional H60B0 Patch 2 motor spec `{mode, freq_hz, osc_period_s}`."""
    if not isinstance(raw, dict):
        return None, False
    clamped = False
    raw_mode = raw.get("mode")
    if isinstance(raw_mode, str):
        m = _MOTOR_MODE_ALIASES.get(raw_mode.strip().lower(), raw_mode.strip().lower())
    elif isinstance(raw_mode, int) and not isinstance(raw_mode, bool):
        m = MOTOR_MODES[raw_mode] if 0 <= raw_mode < len(MOTOR_MODES) else ""
    else:
        m = ""
    if m not in MOTOR_MODES:
        m = "stock"
        clamped = True
    raw_freq = raw.get("freq_hz") if "freq_hz" in raw else raw.get("speed_hz")
    freq_in = _int(raw_freq, 0 if m == "stock" else 40)
    if freq_in <= 0:
        freq = 0
        if freq_in < 0:
            clamped = True
    else:
        freq = int(_clamp(freq_in, MOTOR_FREQ_MIN, MOTOR_FREQ_MAX))
        if freq != freq_in:
            clamped = True
    osc_in = _int(raw.get("osc_period_s"), MOTOR_OSC_DEFAULT_S)
    osc = int(_clamp(osc_in, MOTOR_OSC_MIN_S, MOTOR_OSC_MAX_S))
    if osc != osc_in:
        clamped = True
    return {"mode": m, "freq_hz": freq, "osc_period_s": osc}, clamped


def derive_spec(
    *,
    name: str,
    reason: str,
    entries: list[dict[str, Any]],
    layout: str,
    energy: str,
    brightness_pct: int,
    sku: str,
    theme: str | None = None,
    tags: list[str] | None = None,
    motion: str = "none",
    hd: bool = False,
    white_blend: dict[str, int] | None = None,
    ripple_white_blend: dict[str, int] | None = None,
    motor: dict[str, Any] | None = None,
    stops: list[dict[str, Any]] | None = None,
    smooth: bool | None = None,
    speed: int | None = None,
) -> dict[str, Any]:
    """A full spec from the few things a person (or a small model) decides.

    Roles, which lamp part shows what and which two of the three H60B0 parts are lit are decided
    here in code, so a model cannot get them wrong.
    """
    entries = [dict(e) for e in entries][:6]
    _assign_roles(entries)
    indices = list(range(len(entries)))
    caps = CAPABILITIES.get(sku, CAPABILITIES["H6072"])
    look_type = layout if layout in LOOK_TYPES else "gradient"
    colours = indices if look_type != "solid" else [0]
    body_motions = ALL_HD_MOTIONS if hd else caps["body"].motions
    body_motion_type = motion if motion in body_motions else "none"
    body_motion: dict[str, Any] = {"type": body_motion_type}
    if body_motion_type != "none" and speed is not None:
        body_motion["speed"] = int(_clamp(speed, 1, 100))
    parts: dict[str, Any] = {
        "body": {
            "on": True,
            "look": {"type": look_type, "colors": colours, "spread": "along"},
            "motion": body_motion,
        }
    }
    if "projector" in caps:
        accent = indices[-1] if len(indices) > 1 else 0
        if hd and sku == "H60B0":
            # Patched H60B0 blends all 3 zones simultaneously via 35-byte E0 streaming.
            has_bottom_white = bool(
                white_blend
                and (
                    _int(white_blend.get("warm_white"), 0) > 0
                    or _int(white_blend.get("cold_white"), 0) > 0
                )
            )
            parts["projector"] = {
                "on": True,
                "look": {"type": "solid", "colors": [accent]},
                "motion": {"type": "ripple", "speed": RIPPLE_SPEED.get(energy, 30)},
            }
            parts["base"] = {
                "on": has_bottom_white or energy == "calm",
                "look": {"type": "white", "colors": [_warm_index(entries)]},
                "motion": {"type": "none"},
            }
        else:
            parts["projector"] = {
                "on": energy != "calm",
                "look": {"type": "solid", "colors": [accent]},
                "motion": {"type": "ripple", "speed": RIPPLE_SPEED.get(energy, 30)},
            }
            parts["base"] = {
                "on": energy == "calm",
                "look": {"type": "white", "colors": [_warm_index(entries)]},
                "motion": {"type": "none"},
            }
    out: dict[str, Any] = {
        "v": SPEC_VERSION,
        "name": name,
        "reason": reason,
        "tags": tags or [],
        "theme": theme,
        "energy": energy,
        "palette": entries,
        "brightness_pct": brightness_pct,
        "parts": parts,
        "stages": None,
    }
    if hd:
        if white_blend is not None:
            out["white_blend"] = {
                "warm_white": int(_clamp(_int(white_blend.get("warm_white"), 0), 0, 100)),
                "cold_white": int(_clamp(_int(white_blend.get("cold_white"), 0), 0, 100)),
            }
        if sku == "H60B0":
            if ripple_white_blend is not None:
                out["ripple_white_blend"] = {
                    "warm_white": int(_clamp(_int(ripple_white_blend.get("warm_white"), 0), 0, 100)),
                    "cold_white": int(_clamp(_int(ripple_white_blend.get("cold_white"), 0), 0, 100)),
                }
            if motor is not None:
                clean_m, _ = _clean_motor(motor)
                if clean_m is not None:
                    out["motor"] = clean_m
        if stops:
            cleaned = clean_stops(stops)
            if cleaned:
                out["stops"] = cleaned
        if smooth is not None:
            out["smooth"] = bool(smooth)
    return out


def validate_spec(
    raw: object, sku: str, *, night: bool = False, night_ceiling: int = NIGHT_BRIGHTNESS, hd: bool = False
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Clamp any spec to what `sku` can show. Returns the clean spec and a report.

    `night` limits a look being made now (warmer, at most `night_ceiling` percent). A look the user
    already holds or picked is played without it.

    Raises ValueError only when nothing usable is left (not an object, no colours).
    """
    if not isinstance(raw, dict):
        raise ValueError("spec must be an object")
    caps = CAPABILITIES.get(sku)
    if caps is None:
        raise ValueError(f"unsupported lamp {sku}")
    report: dict[str, list[str]] = {"clamped": [], "dropped": [], "approximated": []}

    low = max(c.min_kelvin for c in caps.values())
    high = min(c.max_kelvin for c in caps.values())
    if night:
        high = min(high, NIGHT_MAX_KELVIN)
    entries: list[dict[str, Any]] = []
    for value in raw.get("palette") or []:
        entry = _entry(value)
        if entry is None:
            report["dropped"].append("palette colour")
            continue
        if "kelvin" in entry:
            wanted = entry["kelvin"]
            entry["kelvin"] = int(_clamp(wanted, low, max(low, high)))
            if entry["kelvin"] != wanted:
                report["clamped"].append("kelvin")
        entries.append(entry)
    if not entries:
        raise ValueError("spec has no usable colours")
    if len(entries) > 6:
        report["dropped"].append("extra palette colours")
        entries = entries[:6]
    _assign_roles(entries)

    brightness = _int(raw.get("brightness_pct"), 80)
    min_bri = H60B0_HD_MIN_BRIGHTNESS if (hd and sku == "H60B0") else MIN_BRIGHTNESS
    clean_brightness = int(_clamp(brightness, min_bri, night_ceiling if night else 100))
    if clean_brightness != brightness:
        report["clamped"].append("brightness_pct")

    raw_parts = raw.get("parts") if isinstance(raw.get("parts"), dict) else {}
    energy = raw.get("energy") if raw.get("energy") in ENERGIES else "medium"
    parts: dict[str, Any] = {}
    for name, part_caps in caps.items():
        part = raw_parts.get(name)
        if not isinstance(part, dict):
            if name != "body":  # a part the spec does not mention stays dark (the body is added below)
                parts[name] = {
                    "on": False,
                    "look": {"type": "white" if name == "base" else "solid", "colors": [0], "spread": "along"},
                    "motion": {"type": "none"},
                }
            continue
        look = part.get("look") if isinstance(part.get("look"), dict) else {}
        look_type = look.get("type") if look.get("type") in LOOK_TYPES else "gradient"
        if name == "base":
            look_type = "white"
        colours = [
            i for i in (look.get("colors") or []) if isinstance(i, int) and 0 <= i < len(entries)
        ] or [0]
        if look_type in ("solid", "white"):
            colours = colours[:1]
        spread = look.get("spread") if look.get("spread") in SPREADS else "along"
        motion = part.get("motion") if isinstance(part.get("motion"), dict) else {}
        m_type = motion.get("type") if motion.get("type") in ALL_MOTIONS else "none"
        allowed_motions = ALL_HD_MOTIONS if (hd and name == "body") else part_caps.motions
        if m_type not in allowed_motions:
            if m_type != "none":
                report["approximated"].append(f"{name} motion {m_type} shown still")
            m_type = "none"
        clean_motion: dict[str, Any] = {"type": m_type}
        if m_type != "none":
            clean_motion["speed"] = int(_clamp(_int(motion.get("speed"), ENERGY_SPEED[energy]), 0, 100))
            if motion.get("dir") in DIRECTIONS:
                clean_motion["dir"] = motion["dir"]
            clean_motion["depth"] = int(_clamp(_int(motion.get("depth"), 50), 0, 100))
        parts[name] = {
            "on": bool(part.get("on", True)),
            "look": {"type": look_type, "colors": colours, "spread": spread},
            "motion": clean_motion,
        }
    for name in raw_parts:
        if name in PART_ORDER and name not in caps:
            report["dropped"].append(f"{name} (this lamp has none)")
    if "body" not in parts:
        parts["body"] = {
            "on": True,
            "look": {"type": "gradient", "colors": list(range(len(entries))), "spread": "along"},
            "motion": {"type": "none"},
        }
    if len(caps) > 1 and not (hd and sku == "H60B0"):
        lit = [p for p in PART_ORDER if parts.get(p, {}).get("on")]
        keep = lit_pair(lit)
        for p in lit:
            if p not in keep:
                parts[p]["on"] = False
                report["dropped"].append(f"{p} (only two of three parts can be lit)")

    spec: dict[str, Any] = {
        "v": SPEC_VERSION,
        "name": str(raw.get("name") or "").strip()[:40] or "Untitled look",
        "reason": str(raw.get("reason") or "").strip()[:140],
        "tags": [str(t)[:24] for t in (raw.get("tags") or []) if isinstance(t, str)][:6],
        "theme": raw.get("theme") if isinstance(raw.get("theme"), str) else None,
        "energy": energy,
        "palette": entries,
        "brightness_pct": clean_brightness,
        "parts": parts,
        "stages": None,
    }
    if hd:
        raw_wb = raw.get("white_blend")
        if isinstance(raw_wb, dict):
            ww_in = _int(raw_wb.get("warm_white"), 0)
            cw_in = _int(raw_wb.get("cold_white"), 0)
            ww = int(_clamp(ww_in, 0, 100))
            cw_cap = NIGHT_MAX_COLD_WHITE if night else 100
            cw = int(_clamp(cw_in, 0, cw_cap))
            if ww != ww_in or cw != cw_in:
                report["clamped"].append("white_blend")
            spec["white_blend"] = {"warm_white": ww, "cold_white": cw}
        if sku == "H60B0":
            raw_rwb = raw.get("ripple_white_blend")
            if isinstance(raw_rwb, dict):
                rww_in = _int(raw_rwb.get("warm_white"), 0)
                rcw_in = _int(raw_rwb.get("cold_white"), 0)
                rww = int(_clamp(rww_in, 0, 100))
                rcw_cap = NIGHT_MAX_COLD_WHITE if night else 100
                rcw = int(_clamp(rcw_in, 0, rcw_cap))
                if rww != rww_in or rcw != rcw_in:
                    report["clamped"].append("ripple_white_blend")
                spec["ripple_white_blend"] = {"warm_white": rww, "cold_white": rcw}
            if isinstance(raw.get("motor"), dict):
                clean_m, m_clamped = _clean_motor(raw["motor"])
                if clean_m is not None:
                    spec["motor"] = clean_m
                    if m_clamped:
                        report["clamped"].append("motor")
        if "stops" in raw and isinstance(raw.get("stops"), list):
            cleaned_stops = clean_stops(raw["stops"])
            if cleaned_stops:
                spec["stops"] = cleaned_stops
        if "smooth" in raw and raw["smooth"] is not None:
            spec["smooth"] = bool(raw["smooth"])
    else:
        raw_wb = raw.get("white_blend")
        if isinstance(raw_wb, dict) and (
            _int(raw_wb.get("warm_white"), 0) > 0 or _int(raw_wb.get("cold_white"), 0) > 0
        ):
            report["dropped"].append("white_blend (this lamp cannot blend RGB and white)")
        raw_rwb = raw.get("ripple_white_blend")
        if isinstance(raw_rwb, dict) and (
            _int(raw_rwb.get("warm_white"), 0) > 0 or _int(raw_rwb.get("cold_white"), 0) > 0
        ):
            report["dropped"].append("ripple_white_blend (requires patched H60B0 firmware)")
        raw_m = raw.get("motor")
        if isinstance(raw_m, dict) and str(raw_m.get("mode") or "stock").lower() != "stock":
            report["dropped"].append("motor (requires patched H60B0 firmware)")
    return spec, report


# -- what the language model is asked for ---------------------------------------------------


def llm_schema(*, hd: bool = False, sku: str = "H6072") -> dict[str, Any]:
    """JSON schema of the small structure a model fills in (everything else is derived)."""
    if not hd:
        return {
            "type": "object",
            "properties": {
                "name": {"type": "string", "maxLength": 40},
                "reason": {"type": "string", "maxLength": 90},
                "palette": {
                    "type": "array",
                    "items": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$"},
                    "minItems": 2,
                    "maxItems": 5,
                },
                "layout": {"type": "string", "enum": list(LAYOUTS)},
                "energy": {"type": "string", "enum": list(ENERGIES)},
                "motion": {"type": "string", "enum": list(MODEL_MOTIONS)},
                "brightness_pct": {"type": "integer", "minimum": MIN_BRIGHTNESS, "maximum": 100},
            },
            "required": ["name", "reason", "palette", "layout", "energy", "motion", "brightness_pct"],
            "additionalProperties": False,
        }
    props: dict[str, Any] = {
        "name": {"type": "string", "maxLength": 40},
        "reason": {"type": "string", "maxLength": 90},
        "palette": {
            "type": "array",
            "items": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$"},
            "minItems": 2,
            "maxItems": 5,
        },
        "layout": {"type": "string", "enum": list(LAYOUTS)},
        "energy": {"type": "string", "enum": list(ENERGIES)},
        "motion": {"type": "string", "enum": list(HD_MODEL_MOTIONS)},
        "brightness_pct": {
            "type": "integer",
            "minimum": H60B0_HD_MIN_BRIGHTNESS if sku == "H60B0" else MIN_BRIGHTNESS,
            "maximum": 100,
        },
        "white_blend": {
            "type": "object",
            "properties": {
                "warm_white": {"type": "integer", "minimum": 0, "maximum": 100},
                "cold_white": {"type": "integer", "minimum": 0, "maximum": 100},
            },
            "required": ["warm_white", "cold_white"],
            "additionalProperties": False,
        },
        "stops": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "pos": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                    "color": {
                        "type": "array",
                        "items": {"type": "integer", "minimum": 0, "maximum": 255},
                        "minItems": 3,
                        "maxItems": 3,
                    },
                },
                "required": ["pos", "color"],
                "additionalProperties": False,
            },
            "minItems": 0,
            "maxItems": 12,
        },
        "smooth": {"type": "boolean"},
    }
    required = [
        "name",
        "reason",
        "palette",
        "layout",
        "energy",
        "motion",
        "brightness_pct",
        "white_blend",
        "stops",
        "smooth",
    ]
    if sku == "H60B0":
        props["ripple_white_blend"] = {
            "type": "object",
            "properties": {
                "warm_white": {"type": "integer", "minimum": 0, "maximum": 100},
                "cold_white": {"type": "integer", "minimum": 0, "maximum": 100},
            },
            "required": ["warm_white", "cold_white"],
            "additionalProperties": False,
        }
        props["motor"] = {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": list(MOTOR_MODES)},
                "freq_hz": {"type": "integer", "minimum": 0, "maximum": MOTOR_FREQ_MAX},
                "osc_period_s": {
                    "type": "integer",
                    "minimum": MOTOR_OSC_MIN_S,
                    "maximum": MOTOR_OSC_MAX_S,
                },
            },
            "required": ["mode", "freq_hz", "osc_period_s"],
            "additionalProperties": False,
        }
        required.extend(["ripple_white_blend", "motor"])
    return {
        "type": "object",
        "properties": props,
        "required": required,
        "additionalProperties": False,
    }


def spec_from_model(
    raw: object, sku: str, *, theme: str | None = None, night: bool = False,
    night_ceiling: int = NIGHT_BRIGHTNESS, hd: bool = False
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Model output (already parsed JSON) to a validated spec. Raises ValueError if unusable."""
    if not isinstance(raw, dict):
        raise ValueError("model output is not an object")
    palette = raw.get("palette")
    if isinstance(palette, str):
        palette = palette.replace(";", ",").split(",")
    if not isinstance(palette, list):
        raise ValueError("model gave no palette")
    entries = [e for e in (_entry(c) for c in palette) if e]
    if not entries:
        raise ValueError("model gave no usable colours")
    layout, energy, motion_word = (
        str(raw.get(key) or "").strip().lower() for key in ("layout", "energy", "motion")
    )
    layout = layout if layout in LAYOUTS else "gradient"
    energy = energy if energy in ENERGIES else "medium"
    white_blend = raw.get("white_blend") if isinstance(raw.get("white_blend"), dict) else None
    ripple_white_blend = (
        raw.get("ripple_white_blend") if isinstance(raw.get("ripple_white_blend"), dict) else None
    )
    motor = raw.get("motor") if isinstance(raw.get("motor"), dict) else None
    stops = raw.get("stops") if isinstance(raw.get("stops"), list) else None
    smooth = raw.get("smooth") if "smooth" in raw and raw["smooth"] is not None else None
    speed = _int(raw.get("speed"), 50) if "speed" in raw else None
    spec = derive_spec(
        name=str(raw.get("name") or "").strip()[:40] or "Untitled look",
        reason=str(raw.get("reason") or "").strip()[:90],
        entries=entries,
        layout=layout,
        energy=energy,
        brightness_pct=_int(raw.get("brightness_pct"), 80),
        sku=sku,
        theme=theme,
        motion=motion_word or "none",
        hd=hd,
        white_blend=white_blend if hd else None,
        ripple_white_blend=ripple_white_blend if (hd and sku == "H60B0") else None,
        motor=motor if (hd and sku == "H60B0") else None,
        stops=stops if hd else None,
        smooth=smooth if hd else None,
        speed=speed if hd else None,
    )
    return validate_spec(spec, sku, night=night, night_ceiling=night_ceiling, hd=hd)
