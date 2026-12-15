"""Number platform for Govee LAN lamps (ripple flow, music sensitivity)."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .lamp import LibreveeLamp
from .lamp_entity import LampEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the lamp numbers (the heater has none)."""
    lamp = entry.runtime_data
    if not isinstance(lamp, LibreveeLamp) or lamp.model.basic:
        return
    entities: list[NumberEntity] = [LampMusicSensitivity(lamp)]
    if lamp.model.zones:
        entities.append(LampRippleFlow(lamp))
    async_add_entities(entities)


class _Percent(LampEntity, NumberEntity):
    _attr_assumed_state = True
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = "%"
    _attr_mode = NumberMode.SLIDER


class LampRippleFlow(_Percent):
    """Speed of the H60B0 ripple (0 stops it). Last value set; the lamp cannot report it."""

    _attr_icon = "mdi:waves"

    def __init__(self, lamp: LibreveeLamp) -> None:
        super().__init__(lamp, "ripple_flow", "Ripple Flow")

    @property
    def native_value(self) -> float:
        return self.lamp.state.ripple_speed

    async def async_set_native_value(self, value: float) -> None:
        await self.lamp.async_set_ripple_speed(int(value))


class LampMusicSensitivity(_Percent):
    """Music sensitivity (frame not yet verified on hardware)."""

    _attr_icon = "mdi:microphone"

    def __init__(self, lamp: LibreveeLamp) -> None:
        super().__init__(lamp, "music_sensitivity", "Music Sensitivity")

    @property
    def native_value(self) -> float:
        return self.lamp.state.music_sensitivity

    async def async_set_native_value(self, value: float) -> None:
        await self.lamp.async_set_music(sensitivity=int(value))
