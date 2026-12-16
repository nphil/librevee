"""Binary sensor platform for Librevee."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import TRANSPORT_ESPHOME

from .entity import LibreveeEntity, register_platform_devices
from .hub import LibreveeHub
from .lamp import LibreveeLamp
from .lamp_entity import LampEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Librevee binary sensor entities."""
    if isinstance(entry.runtime_data, LibreveeLamp):
        async_add_entities([LampConnectedSensor(entry.runtime_data)])
        return
    register_platform_devices(
        hass,
        entry,
        async_add_entities,
        lambda hub, device_id: [LibreveeConnectedSensor(hub, device_id)],
    )


class LibreveeConnectedSensor(LibreveeEntity, BinarySensorEntity):
    """Connectivity binary sensor that stays available even when disconnected."""

    _attr_name = "Connected"
    _attr_icon = "mdi:lan-connect"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, hub: LibreveeHub, device_id: str) -> None:
        super().__init__(hub, device_id, "connected")

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        dev = self.hub.devices.get(self.device_id)
        return bool(dev and dev.connected)


class LampConnectedSensor(LampEntity, BinarySensorEntity):
    """Whether the lamp answers on the LAN. Stays available while it does not."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, lamp: LibreveeLamp) -> None:
        super().__init__(lamp, "connected", "Connected")

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self.lamp.connected

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs: dict[str, Any] = {
            "host": self.lamp.host,
            "transport": self.lamp.transport_mode,
        }
        if self.lamp.transport_mode == TRANSPORT_ESPHOME:
            attrs["udp_stream"] = self.lamp.udp_stream_enabled
        return attrs
