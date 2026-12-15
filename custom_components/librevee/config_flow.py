"""Config flow for Librevee: the heater hub and one entry per Govee LAN lamp."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback

from .const import (
    CONF_DEVICE_ID,
    CONF_ENABLE_MQTT_HUB,
    CONF_ENABLE_OTA_ENDPOINT,
    CONF_HOST,
    CONF_LAMP_NAME,
    CONF_MIGRATION,
    CONF_MQTT_HOST,
    CONF_MQTT_PORT,
    CONF_POLL_INTERVAL,
    CONF_SEGMENT_COUNT,
    CONF_SKU,
    CONF_VERSIONS,
    DEFAULT_ENABLE_MQTT_HUB,
    DEFAULT_ENABLE_OTA_ENDPOINT,
    DEFAULT_H6072_SEGMENTS,
    DEFAULT_LAMP_POLL_INTERVAL_S,
    DEFAULT_MQTT_HOST,
    DEFAULT_MQTT_PORT,
    DOMAIN,
)
from .lan import LanDevice, async_acquire_client, async_release_client
from .migration import collect_govee_snapshot
from .models import MODELS

MANUAL = "manual"
SCAN_TIMEOUT_S = 3.0


def _build_schema(defaults: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_ENABLE_MQTT_HUB,
                default=defaults.get(CONF_ENABLE_MQTT_HUB, DEFAULT_ENABLE_MQTT_HUB),
            ): bool,
            vol.Required(
                CONF_MQTT_HOST,
                default=defaults.get(CONF_MQTT_HOST, DEFAULT_MQTT_HOST),
            ): str,
            vol.Required(
                CONF_MQTT_PORT,
                default=defaults.get(CONF_MQTT_PORT, DEFAULT_MQTT_PORT),
            ): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
            vol.Required(
                CONF_ENABLE_OTA_ENDPOINT,
                default=defaults.get(
                    CONF_ENABLE_OTA_ENDPOINT, DEFAULT_ENABLE_OTA_ENDPOINT
                ),
            ): bool,
        }
    )


class LibreveeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Librevee."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered: dict[str, LanDevice] = {}
        self._device: LanDevice | None = None
        self._migration: dict[str, Any] | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose what to add. Without a heater hub yet, offer both."""
        if any(e.unique_id == DOMAIN for e in self._async_current_entries()):
            return await self.async_step_lamp()
        return self.async_show_menu(step_id="user", menu_options=["hub", "lamp"])

    # -- heater hub (unchanged behaviour) ------------------------------------------------

    async def async_step_hub(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial configuration step of the heater hub."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()

        if user_input is not None:
            return self.async_create_entry(
                title="Librevee",
                data={},
                options=user_input,
            )

        return self.async_show_form(
            step_id="hub",
            data_schema=_build_schema({}),
        )

    # -- Govee LAN lamps -----------------------------------------------------------------

    async def _async_scan(self, targets: tuple[str, ...] = ()) -> dict[str, LanDevice]:
        client = await async_acquire_client(self.hass)
        try:
            found = await client.async_scan(SCAN_TIMEOUT_S, targets)
        finally:
            await async_release_client(self.hass)
        return {d.device_id: d for d in found.values() if d.sku in MODELS}

    async def async_step_lamp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a lamp found on the network, or choose to type its IP address."""
        if user_input is not None:
            choice = user_input["device"]
            if choice == MANUAL:
                return await self.async_step_ip()
            self._device = self._discovered[choice]
            return await self.async_step_name()

        configured = {e.unique_id for e in self._async_current_entries()}
        try:
            scanned = await self._async_scan()
        except OSError:
            return self.async_abort(reason="cannot_listen")
        self._discovered = {
            device_id: device for device_id, device in scanned.items() if device_id not in configured
        }
        options = {
            device_id: f"{device.sku} ({device.ip})" for device_id, device in self._discovered.items()
        }
        options[MANUAL] = "Enter an IP address"
        return self.async_show_form(
            step_id="lamp",
            data_schema=vol.Schema({vol.Required("device"): vol.In(options)}),
        )

    async def async_step_ip(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask the lamp at an IP address who it is."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            try:
                found = await self._async_scan((host,))
            except OSError:
                found = None
                errors["base"] = "cannot_listen"
            device = next((d for d in (found or {}).values() if d.ip == host), None)
            if device is None:
                errors.setdefault("base", "cannot_connect")
            else:
                self._device = device
                return await self.async_step_name()
        return self.async_show_form(
            step_id="ip",
            data_schema=vol.Schema({vol.Required(CONF_HOST): str}),
            errors=errors,
        )

    async def async_step_name(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Name the lamp (the old `govee` name is offered when that device still exists)."""
        device = self._device
        assert device is not None
        await self.async_set_unique_id(device.device_id)
        self._abort_if_unique_id_configured()
        if self._migration is None:
            self._migration = collect_govee_snapshot(self.hass, device.device_id) or {}
        default = self._migration.get("name") or f"Govee {device.sku}"
        if user_input is not None:
            name = user_input[CONF_LAMP_NAME].strip() or default
            return self.async_create_entry(
                title=name,
                data={
                    CONF_HOST: device.ip,
                    CONF_DEVICE_ID: device.device_id,
                    CONF_SKU: device.sku,
                    CONF_LAMP_NAME: name,
                    CONF_VERSIONS: device.versions,
                    CONF_MIGRATION: self._migration or None,
                },
            )
        return self.async_show_form(
            step_id="name",
            data_schema=vol.Schema({vol.Required(CONF_LAMP_NAME, default=default): str}),
            description_placeholders={"sku": device.sku, "host": device.ip},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow handler."""
        if CONF_DEVICE_ID in config_entry.data:
            return LibreveeLampOptionsFlow()
        return LibreveeOptionsFlow()


class LibreveeOptionsFlow(OptionsFlow):
    """Handle Librevee options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage Librevee hub options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        current = {**self.config_entry.data, **self.config_entry.options}
        return self.async_show_form(
            step_id="init",
            data_schema=_build_schema(current),
        )


class LibreveeLampOptionsFlow(OptionsFlow):
    """Options of one lamp: how often to ask for its state, and the H6072 segment count."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        current = self.config_entry.options
        schema: dict[Any, Any] = {
            vol.Required(
                CONF_POLL_INTERVAL,
                default=current.get(CONF_POLL_INTERVAL, DEFAULT_LAMP_POLL_INTERVAL_S),
            ): vol.All(vol.Coerce(int), vol.Range(min=10, max=300))
        }
        if not MODELS[self.config_entry.data[CONF_SKU]].zones:
            schema[
                vol.Required(
                    CONF_SEGMENT_COUNT,
                    default=current.get(CONF_SEGMENT_COUNT, DEFAULT_H6072_SEGMENTS),
                )
            ] = vol.All(vol.Coerce(int), vol.Range(min=1, max=8))
        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema))
