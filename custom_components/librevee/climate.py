"""Climate platform for Librevee."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    SWING_OFF,
    SWING_ON,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    MAX_TEMP_F,
    MIN_TEMP_F,
    MODE_AUTO,
    MODE_FAN_ONLY,
    MODE_TO_PRESET,
    PRESET_MODES,
    PRESET_TO_MODE,
    TEMP_STEP_F,
)
from .entity import LibreveeEntity, register_platform_devices
from .hub import LibreveeHub


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Librevee climate entities."""
    register_platform_devices(
        hass,
        entry,
        async_add_entities,
        lambda hub, device_id: [LibreveeHeaterClimate(hub, device_id)],
    )


_HAS_NATIVE_CLIMATE_TEMPS = hasattr(ClimateEntity, "native_temperature_unit")


class LibreveeHeaterClimate(LibreveeEntity, ClimateEntity):
    """Thermostat and mode control for a Govee space heater."""

    _attr_name = None
    _attr_icon = "mdi:radiator"
    if _HAS_NATIVE_CLIMATE_TEMPS:
        _attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT
    else:
        _attr_temperature_unit = UnitOfTemperature.FAHRENHEIT
    _attr_min_temp = MIN_TEMP_F
    _attr_max_temp = MAX_TEMP_F
    _attr_target_temperature_step = TEMP_STEP_F
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.FAN_ONLY]
    _attr_preset_modes = list(PRESET_MODES)
    _attr_swing_modes = [SWING_OFF, SWING_ON]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.SWING_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, hub: LibreveeHub, device_id: str) -> None:
        super().__init__(hub, device_id, "climate")

    if _HAS_NATIVE_CLIMATE_TEMPS:

        @property
        def native_current_temperature(self) -> float | None:
            return self.device.state.current_temp_f

        @property
        def native_target_temperature(self) -> float | None:
            return self.device.state.target_temp_f

    else:

        @property
        def current_temperature(self) -> float | None:
            return self.device.state.current_temp_f

        @property
        def target_temperature(self) -> float | None:
            return self.device.state.target_temp_f

    @property
    def hvac_mode(self) -> HVACMode:
        st = self.device.state
        if not st.power:
            return HVACMode.OFF
        if st.mode == MODE_FAN_ONLY:
            return HVACMode.FAN_ONLY
        return HVACMode.HEAT

    @property
    def hvac_action(self) -> HVACAction:
        st = self.device.state
        if not st.power:
            return HVACAction.OFF
        if st.mode == MODE_FAN_ONLY:
            return HVACAction.FAN
        if (
            st.mode == MODE_AUTO
            and st.auto_stop
            and st.current_temp_f is not None
            and st.target_temp_f is not None
            and st.current_temp_f >= st.target_temp_f
        ):
            return HVACAction.IDLE
        return HVACAction.HEATING

    @property
    def preset_mode(self) -> str | None:
        mode = self.device.state.mode
        return MODE_TO_PRESET.get(mode) if mode else None

    @property
    def swing_mode(self) -> str:
        return SWING_ON if self.device.state.oscillation else SWING_OFF

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            await self.hub.async_set_power(self.device_id, False)
            return
        if hvac_mode == HVACMode.FAN_ONLY:
            await self.hub.async_set_mode(self.device_id, MODE_FAN_ONLY, power_on=True)
            return
        if hvac_mode == HVACMode.HEAT:
            st = self.device.state
            if st.mode in (None, MODE_FAN_ONLY):
                await self.hub.async_set_mode(self.device_id, MODE_AUTO, power_on=True)
            else:
                await self.hub.async_set_power(self.device_id, True)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        mode = PRESET_TO_MODE.get(preset_mode)
        if mode is None:
            return
        await self.hub.async_set_mode(self.device_id, mode, power_on=True)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temp = kwargs.get(ATTR_TEMPERATURE)
        if temp is None:
            return
        st = self.device.state
        req_hvac = kwargs.get(ATTR_HVAC_MODE)
        if req_hvac is not None and req_hvac != HVACMode.HEAT:
            # The heater only accepts a target inside an Auto-mode command.
            await self.async_set_hvac_mode(req_hvac)
            return
        if req_hvac is None and st.power and st.mode == MODE_FAN_ONLY:
            raise ServiceValidationError(
                "The heater is in fan-only mode. Changing the target temperature "
                "would start heating, so pick a heat mode first."
            )
        power_on = req_hvac == HVACMode.HEAT or bool(
            st.power and st.mode != MODE_AUTO
        )
        await self.hub.async_set_auto_temp(
            self.device_id,
            float(temp),
            power_on=power_on,
        )

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        await self.hub.async_set_oscillation(self.device_id, swing_mode == SWING_ON)

    async def async_turn_on(self) -> None:
        await self.hub.async_set_power(self.device_id, True)

    async def async_turn_off(self) -> None:
        await self.hub.async_set_power(self.device_id, False)
