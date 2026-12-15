"""Coarse surroundings for a look: time of day, season, weather. Nothing that identifies the house."""

from __future__ import annotations

from datetime import datetime

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .engine import Context


def build_context(hass: HomeAssistant, now: datetime | None = None) -> Context:
    now = now or dt_util.now()
    southern = hass.config.latitude < 0
    hour = now.hour
    daypart = "morning" if 5 <= hour < 10 else "day" if hour < 17 else "evening" if hour < 21 else "night"
    if hour < 5:
        daypart = "night"
    sun = hass.states.get("sun.sun")
    night = sun.state == "below_horizon" if sun else daypart == "night"
    if hour >= 22 or hour < 5:
        night = True
    month = (now.month - 1 + (6 if southern else 0)) % 12  # southern seasons are shifted by half a year
    season = ("winter", "winter", "spring", "spring", "spring", "summer", "summer", "summer", "autumn", "autumn", "autumn", "winter")[month]
    weather = next((s.state for s in hass.states.async_all("weather") if s.state not in ("unknown", "unavailable")), None)
    return Context(
        daypart="night" if night and daypart in ("evening", "night") else daypart,
        night=night,
        season=season,
        weather=weather,
        southern=southern,
        today=now.date(),
    )
