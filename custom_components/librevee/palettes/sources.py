"""Palette sources: turn each source's own format into the one normalised item the card shows.

Item: {id, title, colors: [#hex], stops?: [{pos, hex}], tags, source, attribution} (plus
`likes`/`added` for Color Hunt). `stops` is present for continuous gradients only.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from ..ai import palette as pal

WLED_URL = "https://wled.github.io/wled-web-tools/cpt_city_selection.json"
COLORHUNT_URL = "https://colorhunt.co/php/feed.php"
WLED_CLASSES = ("gradient", "striped", "thematic", "colorful", "pastel", "monochrome")
COLORHUNT_TAGS = (
    "neon", "pastel", "vintage", "retro", "gold", "dark", "warm", "cold", "summer", "fall",
    "winter", "spring", "nature", "night", "space", "rainbow", "gradient", "sunset", "sky",
    "sea", "christmas", "halloween",
)  # fmt: skip

_LIFX_FILE = Path(__file__).with_name("lifx.json")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "palette"


def _clean_name(value: Any, fallback: str) -> str:
    text = value if isinstance(value, str) else ""
    return " ".join(text.split())[:60] or fallback


def parse_wled(data: Any) -> list[dict[str, Any]]:
    """The cpt-city selection: `[{name, author, colors: [pos0-255, "rrggbb", ...], class}]`."""
    items: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    if not isinstance(data, list):
        raise ValueError("unexpected WLED palette file")
    for raw in data:
        try:
            flat = raw["colors"]
            stops = []
            for pos, hexa in zip(flat[0::2], flat[1::2]):
                rgb = pal.parse_hex(str(hexa))
                if rgb is None or not 0 <= int(pos) <= 255:
                    raise ValueError("bad stop")
                stops.append({"pos": round(int(pos) / 255, 4), "hex": pal.to_hex(rgb)})
        except (KeyError, TypeError, ValueError, IndexError, OverflowError):
            continue
        if len(stops) < 2:
            continue
        title = _clean_name(raw.get("name"), "Palette")
        slug = _slug(title)
        seen[slug] = seen.get(slug, 0) + 1
        author = _clean_name(raw.get("author"), "")
        klass = raw.get("class") if raw.get("class") in WLED_CLASSES else ""
        items.append(
            {
                "id": f"wled:{slug}" + (f"-{seen[slug]}" if seen[slug] > 1 else ""),
                "title": title,
                "colors": [s["hex"] for s in stops],
                "stops": stops,
                "tags": [klass] if klass else [],
                "source": "wled",
                "attribution": f"{author or 'unknown'}, cpt-city, free to use",
                "author": author,
            }
        )
    return items


def parse_colorhunt(data: Any, tag: str = "") -> list[dict[str, Any]]:
    """The feed: `[{code: "<4 x rrggbb>", likes: "123", date: "2 hours"}]`."""
    if not isinstance(data, list):
        raise ValueError("unexpected Color Hunt feed")
    items = []
    for raw in data:
        code = raw.get("code") if isinstance(raw, dict) else None
        if not isinstance(code, str) or not re.fullmatch(r"[0-9a-fA-F]{24}", code):
            continue
        code = code.lower()
        colors = [f"#{code[i : i + 6]}" for i in range(0, 24, 6)]
        likes = str(raw.get("likes", "")).replace(",", "")
        items.append(
            {
                "id": f"colorhunt:{code}",
                "title": f"Color Hunt {code[:6]}",
                "colors": colors,
                "tags": [tag] if tag else [],
                "source": "colorhunt",
                "attribution": "Color Hunt, public property, colorhunt.co",
                "likes": int(likes) if likes.isdecimal() else 0,  # isdigit() also takes "²"
                "added": str(raw.get("date", ""))[:20],
            }
        )
    return items


def load_lifx() -> list[dict[str, Any]]:
    """The bundled LIFX mood themes (MIT, see the file's `attribution`). Blocking: read once."""
    data = json.loads(_LIFX_FILE.read_text(encoding="utf-8"))
    items = []
    for name, colors in data["themes"].items():
        valid = [pal.to_hex(c) for c in (pal.parse_hex(h) for h in colors) if c]
        items.append(
            {
                "id": f"lifx:{_slug(name)}",
                "title": name,
                "colors": valid,
                "tags": ["theme"],
                "source": "lifx",
                "attribution": data["attribution"],
            }
        )
    return items
