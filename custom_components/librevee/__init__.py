"""The Librevee local Govee integration: H7131 heaters (MQTT hub) and LAN lamps (H6072, H60B0, H6095)."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.event import async_call_later
from homeassistant.loader import async_get_integration

from .const import (
    CARD_ASSET_BASE,
    CARD_LIGHT_URL,
    CARD_URL,
    CONF_AI,
    CONF_DEVICE_ID,
    CONF_ENABLE_MQTT_HUB,
    CONF_ENABLE_OTA_ENDPOINT,
    CONF_ESPHOME_NOISE_PSK,
    CONF_HOST,
    CONF_LAMP_NAME,
    CONF_MIGRATION,
    CONF_MQTT_HOST,
    CONF_MQTT_PORT,
    CONF_SKU,
    CONF_TRANSPORT,
    CONF_VERSIONS,
    DEFAULT_ENABLE_MQTT_HUB,
    DEFAULT_ENABLE_OTA_ENDPOINT,
    DEFAULT_MQTT_HOST,
    DEFAULT_MQTT_PORT,
    DEFAULT_TRANSPORT,
    DOMAIN,
    TRANSPORT_ESPHOME,
)
from .ai import DATA_KEY as AI_DATA_KEY, AiManager
from .ai.providers import AiSettings
from .ai.ws_api import async_register as async_register_ai_api
from .effects.ws_api import async_register as async_register_effects_api
from .palettes import DATA_KEY as PALETTES_DATA_KEY, PaletteManager
from .palettes.ws_api import async_register as async_register_palettes_api
from .hub import LibreveeHub
from .lamp import LibreveeLamp
from .lan import async_acquire_client, async_release_client
from .looks import LooksStore
from .models import lamp_entity_specs
from .migration import (
    async_assign_entity_ids,
    apply_device_snapshot,
    apply_entity_snapshot,
    collect_govee_snapshot,
)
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

LAMP_PLATFORMS: list[Platform] = [
    Platform.LIGHT,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.NUMBER,
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
]
_LOOKS_KEY = f"{DOMAIN}_looks"
_LOOKS_LOCK_KEY = f"{DOMAIN}_looks_lock"

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up what does not depend on a config entry: room sensors, the AI looks API."""
    await async_setup_room_sensors(hass)
    hass.data[AI_DATA_KEY] = AiManager(hass)  # the rules engine works without any AI entry
    async_register_ai_api(hass)
    hass.data[PALETTES_DATA_KEY] = PaletteManager(hass)
    async_register_palettes_api(hass)
    async_register_effects_api(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Librevee from a config entry."""
    if CONF_DEVICE_ID in entry.data:
        return await _async_setup_lamp(hass, entry)
    if entry.data.get(CONF_AI):
        return _async_setup_ai(hass, entry)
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
        await _async_register_card(hass, CARD_URL)
    except Exception:
        await hub.async_stop()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a Librevee config entry."""
    if entry.data.get(CONF_AI):
        hass.data[AI_DATA_KEY].configure(None)
        return True
    if isinstance(entry.runtime_data, LibreveeLamp):
        lamp = entry.runtime_data
        unload_ok = await hass.config_entries.async_unload_platforms(entry, LAMP_PLATFORMS)
        if unload_ok:
            await lamp.async_stop()
            if lamp._client is not None:
                await async_release_client(hass)
        return unload_ok
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.async_stop()
    return unload_ok


def _async_setup_ai(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """The optional "Librevee AI" entry: gives the AI looks a model to ask."""
    hass.data[AI_DATA_KEY].configure(AiSettings.from_config({**entry.data, **entry.options}))
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    return True


async def _async_get_looks(hass: HomeAssistant) -> LooksStore:
    """The one shared looks store; concurrent lamp setups wait for the same loaded instance."""
    lock: asyncio.Lock = hass.data.setdefault(_LOOKS_LOCK_KEY, asyncio.Lock())
    async with lock:
        looks = hass.data.get(_LOOKS_KEY)
        if looks is None:
            looks = LooksStore(hass)
            await looks.async_load()
            hass.data[_LOOKS_KEY] = looks
        return looks


async def _async_setup_lamp(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up one Govee lamp (over Govee LAN UDP or encrypted Librevee ESPHome)."""
    data = entry.data
    options = dict(entry.options)
    use_esphome = (
        options.get(CONF_TRANSPORT, DEFAULT_TRANSPORT) == TRANSPORT_ESPHOME
        and bool(str(options.get(CONF_ESPHOME_NOISE_PSK, "")).strip())
    )
    client = None
    if not use_esphome:
        try:
            client = await async_acquire_client(hass)
        except OSError as err:
            raise ConfigEntryNotReady(
                f"Cannot listen on UDP port 4002 for the Govee LAN API ({err}); retrying"
            ) from err

    @callback
    def _host_changed(host: str) -> None:
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_HOST: host})

    try:
        lamp = LibreveeLamp(
            hass,
            device_id=data[CONF_DEVICE_ID],
            sku=data[CONF_SKU],
            name=data[CONF_LAMP_NAME],
            host=data[CONF_HOST],
            client=client,
            looks=await _async_get_looks(hass),
            options=options,
            versions=data.get(CONF_VERSIONS),
            on_host_changed=_host_changed,
        )
    except Exception:
        if client is not None:
            await async_release_client(hass)
        raise
    try:
        if not lamp.model.verified:
            _LOGGER.warning(
                "%s (%s) is an untested Librevee model: only power, brightness and colour are sent", lamp.name, lamp.sku
            )
        try:
            await lamp.async_start()
        except ImportError as err:
            raise ConfigEntryNotReady(
                "ESPHome API client (aioesphomeapi) is not installed; enable the ESPHome integration or restart Home Assistant"
            ) from err
        first_setup = not lamp.state.migrated
        snapshot = data.get(CONF_MIGRATION)
        if first_setup and snapshot is None:
            snapshot = collect_govee_snapshot(hass, lamp.device_id)
            if snapshot and snapshot.get("name"):
                lamp.name = snapshot["name"]
        device = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, lamp.device_id)},
            manufacturer="Govee",
            model=lamp.sku,
            name=lamp.name,
        )
        if first_setup:
            apply_device_snapshot(hass, lamp.device_id, snapshot)
        # Fixed legacy entity ids, whatever the area or other HA naming rules would generate.
        lamp.state.pending_ids = async_assign_entity_ids(
            hass,
            config_entry_id=entry.entry_id,
            lamp_device_id=lamp.device_id,
            registry_device_id=device.id,
            name=lamp.name,
            specs=lamp_entity_specs(lamp.model),
            pending=lamp.state.pending_ids,
        )
        entry.runtime_data = lamp

        async def _revert_preview(_event: Event) -> None:
            await lamp.async_shutdown()  # revert any running preview and stop 132-LED stream before HA stops

        entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _revert_preview))

        async def _lamp_options_changed(hass: HomeAssistant, entry: ConfigEntry) -> None:
            if dict(entry.options) != lamp.options:
                await hass.config_entries.async_reload(entry.entry_id)

        entry.async_on_unload(entry.add_update_listener(_lamp_options_changed))
        await hass.config_entries.async_forward_entry_setups(entry, LAMP_PLATFORMS)
        if first_setup:
            apply_entity_snapshot(hass, lamp.device_id, snapshot)
            lamp.state.migrated = True
        lamp.commit()
        await _async_register_card(hass, CARD_LIGHT_URL)
    except Exception:
        await lamp.async_stop()
        if client is not None:
            await async_release_client(hass)
        raise
    return True


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def _async_register_card(hass: HomeAssistant, url: str) -> None:
    """Serve the bundled Lovelace cards and register `url` as a storage resource."""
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
        await _async_add_resource(hass, url)
    else:

        async def _on_started(_event: Event) -> None:
            await _async_add_resource(hass, url)

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _on_started)


async def _async_add_resource(
    hass: HomeAssistant, card_url: str = CARD_URL, retries: int = 12
) -> None:
    """Create or update the Lovelace resource entry of one bundled card (`?v=<version>`)."""
    lovelace = hass.data.get("lovelace")
    resources = getattr(lovelace, "resources", None)
    mode = getattr(lovelace, "resource_mode", None) or getattr(lovelace, "mode", None)
    if resources is None or mode != "storage":
        _LOGGER.info(
            "Lovelace not in storage mode (mode=%s); add %s manually",
            mode,
            card_url,
        )
        return

    if not resources.loaded:
        if retries <= 0:
            _LOGGER.warning(
                "Lovelace resources never loaded; add %s manually", card_url
            )
            return

        async def _retry(_now) -> None:
            await _async_add_resource(hass, card_url, retries - 1)

        async_call_later(hass, 5, _retry)
        return

    try:
        integration = await async_get_integration(hass, DOMAIN)
        url = f"{card_url}?v={integration.version}"
        existing = next(
            (
                item
                for item in resources.async_items()
                if item.get("url", "").split("?")[0] == card_url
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
