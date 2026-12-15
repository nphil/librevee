"""Base entity for Govee LAN lamps."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .lamp import LibreveeLamp


class LampEntity(Entity):
    """Entity of one lamp. Unavailable while the lamp does not answer on the LAN."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, lamp: LibreveeLamp, key: str, name: str | None) -> None:
        self.lamp = lamp
        self._attr_unique_id = f"{lamp.device_id}_{key}"
        self._attr_name = name

    @property
    def available(self) -> bool:
        return self.lamp.connected

    @property
    def device_info(self) -> DeviceInfo:
        versions = self.lamp.versions
        return DeviceInfo(
            identifiers={(DOMAIN, self.lamp.device_id)},
            manufacturer="Govee",
            model=self.lamp.sku,
            name=self.lamp.name,
            sw_version=versions.get("wifi_sw") or None,
            hw_version=versions.get("wifi_hw") or None,
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, self.lamp.signal, self._handle_lamp_update)
        )

    @callback
    def _handle_lamp_update(self) -> None:
        self.async_write_ha_state()
