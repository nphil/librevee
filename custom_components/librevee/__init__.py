"""The Librevee local Govee heater integration."""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import CoreState, Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.event import async_call_later
from homeassistant.loader import async_get_integration

from .const import (
    CARD_ASSET_BASE,
    CARD_URL,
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
from .hub import LibreveeHub
from .room_sensor import async_setup_room_sensors

_LOGGER = logging.getLogger(__name__)
_STATIC_PATH_KEY = f"{DOMAIN}_static_path_registered"

PLATFORMS: list[Platform] = [
    Platform.CLIMATE,
    Platform.SWITCH,
    Platform.LIGHT,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up what does not depend on a config entry: room sensors for ESPHome heaters."""
    await async_setup_room_sensors(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Librevee from a config entry."""
    cfg = {**entry.data, **entry.options}
    hub = LibreveeHub(
        hass,
        enable_mqtt_hub=bool(cfg.get(CONF_ENABLE_MQTT_HUB, DEFAULT_ENABLE_MQTT_HUB)),
        mqtt_host=str(cfg.get(CONF_MQTT_HOST, DEFAULT_MQTT_HOST)),
        mqtt_port=int(cfg.get(CONF_MQTT_PORT, DEFAULT_MQTT_PORT)),
        enable_ota_endpoint=bool(
            cfg.get(CONF_ENABLE_OTA_ENDPOINT, DEFAULT_ENABLE_OTA_ENDPOINT)
        ),
    )
    try:
        await hub.async_start()
    except OSError as err:
        await hub.async_stop()
        raise ConfigEntryNotReady(
            f"Cannot start Librevee hub on {hub.mqtt_host}:{hub.mqtt_port}: {err}"
        ) from err
    try:
        entry.runtime_data = hub

        dev_reg = dr.async_get(hass)
        for dev_entry in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
            for domain, ident in dev_entry.identifiers:
                if domain == DOMAIN:
                    hub.seed_device(ident, sku=dev_entry.model or "H7131")

        async def _on_stop(_event: Event) -> None:
            await hub.async_stop()

        entry.async_on_unload(
            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _on_stop)
        )
        entry.async_on_unload(entry.add_update_listener(_async_reload_entry))

        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        await _async_register_card(hass)
    except Exception:
        await hub.async_stop()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a Librevee config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.async_stop()
    return unload_ok


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def _async_register_card(hass: HomeAssistant) -> None:
    """Serve the bundled Lovelace card and register it as a storage resource."""
    if not hass.data.get(_STATIC_PATH_KEY):
        hass.data[_STATIC_PATH_KEY] = True
        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(
                    CARD_ASSET_BASE,
                    str(Path(__file__).parent / "www"),
                    cache_headers=False,
                )
            ]
        )

    if hass.state is CoreState.running:
        await _async_add_resource(hass)
    else:

        async def _on_started(_event: Event) -> None:
            await _async_add_resource(hass)

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _on_started)


async def _async_add_resource(hass: HomeAssistant, retries: int = 12) -> None:
    """Create or update the Lovelace resource entry for librevee-heater-card."""
    lovelace = hass.data.get("lovelace")
    resources = getattr(lovelace, "resources", None)
    mode = getattr(lovelace, "resource_mode", None) or getattr(lovelace, "mode", None)
    if resources is None or mode != "storage":
        _LOGGER.info(
            "Lovelace not in storage mode (mode=%s); add %s manually",
            mode,
            CARD_URL,
        )
        return

    if not resources.loaded:
        if retries <= 0:
            _LOGGER.warning(
                "Lovelace resources never loaded; add %s manually", CARD_URL
            )
            return

        async def _retry(_now) -> None:
            await _async_add_resource(hass, retries - 1)

        async_call_later(hass, 5, _retry)
        return

    try:
        integration = await async_get_integration(hass, DOMAIN)
        url = f"{CARD_URL}?v={integration.version}"
        existing = next(
            (
                item
                for item in resources.async_items()
                if item.get("url", "").split("?")[0] == CARD_URL
            ),
            None,
        )
        if existing is None:
            await resources.async_create_item({"res_type": "module", "url": url})
            _LOGGER.info("Registered Librevee card resource %s", url)
        elif existing["url"] != url:
            await resources.async_update_item(existing["id"], {"url": url})
            _LOGGER.info("Updated Librevee card resource to %s", url)
    except Exception:  # noqa: BLE001 - optional UI resource must never break hub setup
        _LOGGER.exception("Could not register Librevee card resource")
