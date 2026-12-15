"""Button platform for Govee LAN lamps."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .lamp import LibreveeLamp
from .lamp_entity import LampEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the lamp buttons (the heater has none)."""
    lamp = entry.runtime_data
    if isinstance(lamp, LibreveeLamp) and not lamp.model.basic:
        async_add_entities([LampRefreshScenes(lamp)])


class LampRefreshScenes(LampEntity, ButtonEntity):
    """Download the scene list again from Govee. The only thing that uses the internet."""

    _attr_icon = "mdi:cloud-download-outline"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, lamp: LibreveeLamp) -> None:
        super().__init__(lamp, "refresh_scenes", "Refresh Scenes")

    @property
    def available(self) -> bool:
        return True  # the download does not involve the lamp

    async def async_press(self) -> None:
        try:
            await self.lamp.async_refresh_scenes()
        except Exception as err:
            raise HomeAssistantError(f"Could not download the scene list: {err}") from err
