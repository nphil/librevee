"""Switch platform for Librevee."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import MODE_AUTO
from .entity import LibreveeEntity, register_platform_devices
from .hub import LibreveeHub
from .lamp import LibreveeLamp
from .lamp_entity import LampEntity
from .models import ZONE_NAMES, ZONES


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Librevee switch entities."""
    if isinstance(entry.runtime_data, LibreveeLamp):
        lamp = entry.runtime_data
        if lamp.model.basic:
            return
        entities: list[SwitchEntity] = [LampMusicSwitch(lamp), LampGradientSwitch(lamp)]
        if lamp.model.zones:
            entities.extend(LampZoneSwitch(lamp, zone) for zone in ZONES)
        async_add_entities(entities)
        return
    register_platform_devices(
        hass,
        entry,
        async_add_entities,
        lambda hub, device_id: [
            LibreveePowerSwitch(hub, device_id),
            LibreveeOscillationSwitch(hub, device_id),
            LibreveeChildLockSwitch(hub, device_id),
            LibreveeAutoStopSwitch(hub, device_id),
        ],
    )


class LibreveePowerSwitch(LibreveeEntity, SwitchEntity):
    """Primary power switch (adopts the device name cleanly)."""

    _attr_name = None
    _attr_icon = "mdi:power"

    def __init__(self, hub: LibreveeHub, device_id: str) -> None:
        super().__init__(hub, device_id, "power")

    @property
    def is_on(self) -> bool:
        return self.device.state.power

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.hub.async_set_power(self.device_id, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.hub.async_set_power(self.device_id, False)


class LibreveeOscillationSwitch(LibreveeEntity, SwitchEntity):
    """Oscillation (swing) toggle switch."""

    _attr_name = "Oscillation"
    _attr_icon = "mdi:oscillate"

    def __init__(self, hub: LibreveeHub, device_id: str) -> None:
        super().__init__(hub, device_id, "oscillation")

    @property
    def is_on(self) -> bool:
        return self.device.state.oscillation

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.hub.async_set_oscillation(self.device_id, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.hub.async_set_oscillation(self.device_id, False)


class LibreveeChildLockSwitch(LibreveeEntity, SwitchEntity):
    """Hardware button child lock toggle switch."""

    _attr_name = "Child Lock"
    _attr_icon = "mdi:lock-outline"

    def __init__(self, hub: LibreveeHub, device_id: str) -> None:
        super().__init__(hub, device_id, "child_lock")

    @property
    def is_on(self) -> bool:
        return self.device.state.child_lock

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.hub.async_set_child_lock(self.device_id, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.hub.async_set_child_lock(self.device_id, False)


class LibreveeAutoStopSwitch(LibreveeEntity, SwitchEntity):
    """Auto-stop thermostat toggle switch."""

    _attr_name = "Auto Stop"
    _attr_icon = "mdi:thermostat-auto"

    def __init__(self, hub: LibreveeHub, device_id: str) -> None:
        super().__init__(hub, device_id, "auto_stop")

    @property
    def is_on(self) -> bool:
        return self.device.state.auto_stop

    async def _async_set(self, enabled: bool) -> None:
        st = self.device.state
        if st.power and st.mode != MODE_AUTO:
            # Auto Stop only exists inside an Auto-mode command, which would switch a
            # running heater to Auto (and start heating from fan-only).
            raise ServiceValidationError(
                "Auto Stop can only be changed while the heater is in Auto mode or off."
            )
        await self.hub.async_set_auto_stop(self.device_id, enabled)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)


class LampZoneSwitch(LampEntity, SwitchEntity):
    """On/off of one H60B0 zone. Same state as the zone's light."""

    def __init__(self, lamp: LibreveeLamp, zone: str) -> None:
        super().__init__(lamp, f"{zone}_light", f"{ZONE_NAMES[zone]} Light")
        self.zone = zone

    @property
    def assumed_state(self) -> bool:
        return not self.lamp.has_live_zones

    @property
    def is_on(self) -> bool | None:
        return self.lamp.zone_is_on(self.zone)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.lamp.async_zone_set(self.zone, on=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.lamp.async_zone_set(self.zone, on=False)


class LampMusicSwitch(LampEntity, SwitchEntity):
    """Music mode on/off."""

    _attr_assumed_state = True
    _attr_icon = "mdi:music"

    def __init__(self, lamp: LibreveeLamp) -> None:
        super().__init__(lamp, "music_mode", "Music Mode")

    @property
    def is_on(self) -> bool:
        return self.lamp.state.music_on

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.lamp.async_set_music(on=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.lamp.async_set_music(on=False)


class LampGradientSwitch(LampEntity, SwitchEntity):
    """Smooth colour blending across segments (`33 A3 <0|1>`)."""

    _attr_assumed_state = True
    _attr_icon = "mdi:gradient-horizontal"

    def __init__(self, lamp: LibreveeLamp) -> None:
        super().__init__(lamp, "gradient", "Gradient")

    @property
    def is_on(self) -> bool | None:
        return self.lamp.state.gradient

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.lamp.async_set_gradient(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.lamp.async_set_gradient(False)
