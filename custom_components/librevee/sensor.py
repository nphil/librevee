"""Sensor platform for Librevee."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import VALID_MODES
from .entity import LibreveeEntity, register_platform_devices
from .hub import LibreveeDevice, LibreveeHub
from .lamp import LibreveeLamp
from .lamp_entity import LampEntity


@dataclass(frozen=True)
class _SensorSpec:
    key: str
    name: str
    value_fn: Callable[[LibreveeDevice], Any]
    icon: str | None = None
    device_class: SensorDeviceClass | None = None
    state_class: SensorStateClass | None = None
    unit: str | None = None
    options: list[str] | None = None
    category: EntityCategory | None = None


_SENSORS: tuple[_SensorSpec, ...] = (
    _SensorSpec(
        key="temperature",
        name="Temperature",
        value_fn=lambda d: d.state.current_temp_f,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        unit=UnitOfTemperature.FAHRENHEIT,
    ),
    _SensorSpec(
        key="mode",
        name="Mode",
        value_fn=lambda d: d.state.mode,
        icon="mdi:heat-wave",
        device_class=SensorDeviceClass.ENUM,
        options=list(VALID_MODES),
    ),
    _SensorSpec(
        key="firmware_version",
        name="Firmware Version",
        value_fn=lambda d: d.state.sw_version or None,
        icon="mdi:chip",
        category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Librevee sensor entities."""
    if isinstance(entry.runtime_data, LibreveeLamp):
        lamp = entry.runtime_data
        async_add_entities(
            [
                LampFirmwareSensor(lamp, "wifi_firmware", "Wi-Fi Firmware", "wifi_sw", "wifi_hw"),
                LampFirmwareSensor(
                    lamp, "controller_firmware", "Controller Firmware", "ble_sw", "ble_hw"
                ),
            ]
        )
        return
    register_platform_devices(
        hass,
        entry,
        async_add_entities,
        lambda hub, device_id: [
            LibreveeSensor(hub, device_id, spec) for spec in _SENSORS
        ],
    )


class LibreveeSensor(LibreveeEntity, SensorEntity):
    """Sensor exposing decoded heater telemetry and diagnostic fields."""

    def __init__(
        self, hub: LibreveeHub, device_id: str, spec: _SensorSpec
    ) -> None:
        super().__init__(hub, device_id, spec.key)
        self._spec = spec
        self._attr_name = spec.name
        if spec.icon is not None:
            self._attr_icon = spec.icon
        self._attr_device_class = spec.device_class
        self._attr_state_class = spec.state_class
        self._attr_native_unit_of_measurement = spec.unit
        self._attr_options = spec.options
        self._attr_entity_category = spec.category

    @property
    def native_value(self) -> Any:
        return self._spec.value_fn(self.device)


class LampFirmwareSensor(LampEntity, SensorEntity):
    """Firmware version a lamp reported in its LAN scan reply."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:chip"

    def __init__(
        self, lamp: LibreveeLamp, key: str, name: str, soft: str, hard: str
    ) -> None:
        super().__init__(lamp, key, name)
        self._soft = soft
        self._hard = hard

    @property
    def native_value(self) -> str | None:
        return self.lamp.versions.get(self._soft) or None

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        return {"hardware_version": self.lamp.versions.get(self._hard) or None}
