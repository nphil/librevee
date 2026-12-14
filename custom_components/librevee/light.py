"""Light platform for Librevee."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import LibreveeEntity, register_platform_devices
from .hub import LibreveeHub


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Librevee light entities."""
    register_platform_devices(
        hass,
        entry,
        async_add_entities,
        lambda hub, device_id: [LibreveeNightLight(hub, device_id)],
    )


class LibreveeNightLight(LibreveeEntity, LightEntity):
    """RGB night light on a Govee heater."""

    _attr_name = "Night Light"
    _attr_icon = "mdi:lightbulb-night-outline"
    _attr_supported_color_modes = {ColorMode.RGB}
    _attr_color_mode = ColorMode.RGB

    def __init__(self, hub: LibreveeHub, device_id: str) -> None:
        super().__init__(hub, device_id, "night_light")

    @property
    def is_on(self) -> bool:
        return self.device.state.night_light_on

    @property
    def brightness(self) -> int:
        pct = max(0, min(100, int(self.device.state.night_light_brightness)))
        if pct == 0:
            return 0
        return max(1, min(255, round(pct * 255 / 100)))

    @property
    def rgb_color(self) -> tuple[int, int, int]:
        return self.device.state.night_light_rgb

    async def async_turn_on(self, **kwargs: Any) -> None:
        brightness_pct: int | None = None
        if ATTR_BRIGHTNESS in kwargs:
            brightness_pct = max(
                1, min(100, round(int(kwargs[ATTR_BRIGHTNESS]) * 100 / 255))
            )

        rgb: tuple[int, int, int] | None = None
        if ATTR_RGB_COLOR in kwargs:
            r, g, b = kwargs[ATTR_RGB_COLOR]
            rgb = (int(r), int(g), int(b))

        await self.hub.async_set_night_light(
            self.device_id,
            on=True,
            brightness_pct=brightness_pct,
            rgb=rgb,
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.hub.async_set_night_light(self.device_id, on=False)
