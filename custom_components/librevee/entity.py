"""Base entity and platform registration helper for Librevee devices."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SIGNAL_DEVICE_NEW, SIGNAL_DEVICE_UPDATE
from .hub import LibreveeDevice, LibreveeHub


class LibreveeEntity(Entity):
    """Shared base entity subscribed to local push updates for one heater."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: LibreveeHub, device_id: str, key: str) -> None:
        self.hub = hub
        self.device_id = device_id
        self._attr_unique_id = f"{device_id}_{key}"

    @property
    def device(self) -> LibreveeDevice:
        """Return the live device object for this entity."""
        return self.hub.devices[self.device_id]

    @property
    def available(self) -> bool:
        """Available only when connected and at least one status payload was received."""
        dev = self.hub.devices.get(self.device_id)
        return bool(dev and dev.connected and dev.has_status)

    @property
    def device_info(self) -> DeviceInfo:
        """Return Home Assistant DeviceInfo for this Govee heater."""
        dev = self.hub.devices.get(self.device_id)
        sku = dev.sku if dev and dev.sku else "H7131"
        sw_version = dev.sw_version if dev and dev.sw_version else None
        return DeviceInfo(
            identifiers={(DOMAIN, self.device_id)},
            manufacturer="Govee",
            model=sku,
            sw_version=sw_version,
            name=f"Govee {sku}",
        )

    async def async_added_to_hass(self) -> None:
        """Subscribe to push updates for this device."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{SIGNAL_DEVICE_UPDATE}_{self.device_id}",
                self._handle_update,
            )
        )

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()


def register_platform_devices(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    factory: Callable[[LibreveeHub, str], list[Entity]],
) -> None:
    """Register entities for existing and future connected heaters."""
    hub: LibreveeHub = entry.runtime_data
    added: set[str] = set()

    @callback
    def _add_for_device(device_id: str) -> None:
        if device_id in added:
            return
        added.add(device_id)
        async_add_entities(factory(hub, device_id))

    for device_id in list(hub.devices):
        _add_for_device(device_id)

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_DEVICE_NEW, _add_for_device)
    )
