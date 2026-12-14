"""Config flow for Librevee."""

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
    CONF_ENABLE_MQTT_HUB,
    CONF_ENABLE_OTA_ENDPOINT,
    CONF_MQTT_HOST,
    CONF_MQTT_PORT,
    DEFAULT_ENABLE_MQTT_HUB,
    DEFAULT_ENABLE_OTA_ENDPOINT,
    DEFAULT_MQTT_HOST,
    DEFAULT_MQTT_PORT,
    DOMAIN,
)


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

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial configuration step."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()

        if user_input is not None:
            return self.async_create_entry(
                title="Librevee",
                data={},
                options=user_input,
            )

        return self.async_show_form(
            step_id="user",
            data_schema=_build_schema({}),
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow handler."""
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
