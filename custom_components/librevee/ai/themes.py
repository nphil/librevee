"""Themes: named occasions, moods and seasons with their palettes, scene hints and date windows.

The data lives in `themes.json` (read once, in the executor). Dates of moveable holidays come from
the small tables below; a year that is not listed simply has no window, never a wrong one.
"""

from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
from typing import Any

THEMES_FILE = Path(__file__).with_name("themes.json")

# Start dates (hand-entered; extend when the list runs out). Hanukkah: the evening of the first candle.
TABLES: dict[str, dict[int, str]] = {
    "diwali": {2025: "10-20", 2026: "11-08", 2027: "10-29", 2028: "10-17", 2029: "11-05", 2030: "10-26"},
    "hanukkah": {2026: "12-04", 2027: "12-24", 2028: "12-12", 2029: "12-01", 2030: "12-20"},
    "lunarnewyear": {2026: "02-17", 2027: "02-06", 2028: "01-26", 2029: "02-13", 2030: "02-03"},
    "holi": {2026: "03-04", 2027: "03-22", 2028: "03-11", 2029: "03-01", 2030: "03-20"},
}

_cache: list[dict[str, Any]] | None = None


def load_themes() -> list[dict[str, Any]]:
    """All themes. Blocking file read on first use: call from the executor."""
    global _cache
    if _cache is None:
        _cache = json.loads(THEMES_FILE.read_text(encoding="utf-8"))
    return _cache


def get_theme(theme_id: str) -> dict[str, Any] | None:
    return next((t for t in load_themes() if t["id"] == theme_id), None)


def easter(year: int) -> date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return date(year, month, day)


def _event_date(when: dict[str, Any], year: int) -> date | None:
    if "fixed" in when:
        month, day = (int(x) for x in when["fixed"].split("-"))
        return date(year, month, day)
    if when.get("easter"):
        return easter(year)
    if "table" in when:
        md = TABLES.get(when["table"], {}).get(year)
        if md is None:
            return None
        month, day = (int(x) for x in md.split("-"))
        return date(year, month, day)
    if "nth_weekday" in when:
        month, nth, weekday = when["nth_weekday"]
        first = date(year, month, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (nth - 1))
    return None


def window(theme: dict[str, Any], today: date, *, southern: bool = False) -> dict[str, Any] | None:
    """`{from, to, days_left}` while `today` is inside the theme's window, else None.

    `days_left` counts to the event (negative once it has passed); seasons count to their end.
    """
    when = theme.get("when")
    if not when:
        return None
    if "months" in when:
        months = {((m - 1 + (6 if southern else 0)) % 12) + 1 for m in when["months"]}
        if today.month not in months:
            return None
        end = today
        while (end + timedelta(days=1)).month in months and (end - today).days < 100:
            end += timedelta(days=1)
        start = today
        while (start - timedelta(days=1)).month in months and (today - start).days < 100:
            start -= timedelta(days=1)
        return {"from": start.isoformat(), "to": end.isoformat(), "days_left": (end - today).days}
    for year in (today.year - 1, today.year, today.year + 1):
        event = _event_date(when, year)
        if event is None:
            continue
        start = event - timedelta(days=int(when.get("lead", 0)))
        end = event + timedelta(days=int(when.get("tail", 0)))
        if start <= today <= end:
            return {"from": start.isoformat(), "to": end.isoformat(), "days_left": (event - today).days}
    return None


def swatch(theme: dict[str, Any]) -> list[str]:
    return [c for c in theme["palettes"][0]["colors"]][:4]


def match_prompt(text: str) -> dict[str, Any] | None:
    """The theme whose name or keywords occur in `text` (the longest keyword wins), else None."""
    text = text.lower()
    best: tuple[int, dict[str, Any]] | None = None
    for theme in load_themes():
        for word in (theme["name"].lower(), *theme["keywords"]):
            if word in text and (best is None or len(word) > best[0]):
                best = (len(word), theme)
    return best[1] if best else None


def scene_names(theme: dict[str, Any], scenes: list[Any]) -> list[str]:
    """Names of the lamp's catalogue scenes that fit the theme (by `scene_keywords`)."""
    words = [w.lower() for w in theme.get("scene_keywords", [])]
    out = []
    for scene in scenes:
        label = scene.name.replace("\xa0", " ").lower()
        if any(w in label for w in words):
            out.append(scene.name)
    return out
