"""The Librevee local Govee integration: H7131 heaters (MQTT hub) and LAN lamps (H6072, H60B0, H6095)."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import (
    CoreState,
    Event,
    HomeAssistant,
    ServiceCall,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import (
    ConfigEntryNotReady,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    service as ha_service,
)
import voluptuous as vol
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
    CONF_ESPHOME_NAME,
    CONF_ESPHOME_NOISE_PSK,
    CONF_HOST,
    CONF_MAC,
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
from .address import async_take_pending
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
from .stream_sync import DATA_KEY as SYNC_DATA_KEY, SYNC_MODES, StreamSyncManager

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


_SYNC_STREAM_SERVICE = "sync_stream"
_STOP_SYNC_STREAM_SERVICE = "stop_sync_stream"
_SPEC_FIELDS = (
    "stops",
    "colors",
    "smooth",
    "motion",
    "speed",
    "warm_white",
    "cold_white",
    "brightness",
    "brightness_pct",
    "white_blend",
    "ripple_color",
    "ripple_warm_white",
    "ripple_cold_white",
    "ripple_white_blend",
    "motor",
    "motor_mode",
    "motor_freq",
    "motor_osc_s",
)

_SYNC_STREAM_SCHEMA = vol.Schema(
    {
        vol.Optional("entity_id"): cv.entity_ids,
        vol.Optional("entity_ids"): cv.entity_ids,
        vol.Optional("spec"): dict,
        vol.Optional("mode", default="mirror"): vol.In(SYNC_MODES),
        vol.Optional("mic_source"): vol.Any(None, cv.entity_id),
        vol.Optional("mic_source_entity_id"): vol.Any(None, cv.entity_id),
        vol.Optional("name"): vol.Any(None, vol.All(str, vol.Length(max=60))),
    },
    extra=vol.ALLOW_EXTRA,
)

_STOP_SYNC_STREAM_SCHEMA = vol.Schema(
    {
        vol.Optional("entity_id"): cv.entity_ids,
        vol.Optional("entity_ids"): cv.entity_ids,
    },
    extra=vol.ALLOW_EXTRA,
)


async def _async_extract_sync_entity_ids(
    hass: HomeAssistant, call: ServiceCall
) -> list[str]:
    """Extract target entity IDs from HA Target picker (area/device/entity/group) + explicit fields."""
    explicit: list[str] = []
    for key in ("entity_ids", "entity_id"):
        raw = call.data.get(key)
        if isinstance(raw, str):
            explicit.append(raw)
        elif isinstance(raw, (list, tuple)):
            explicit.extend(str(e) for e in raw)

    extracted = await ha_service.async_extract_entity_ids(call)
    has_indirect_target = any(
        call.data.get(k) for k in ("area_id", "device_id", "floor_id", "label_id")
    )
    ent_reg = er.async_get(hass)

    def _is_librevee_lamp_light(eid: str) -> bool:
        ent = ent_reg.async_get(eid)
        if ent is None or ent.domain != "light" or ent.platform != DOMAIN:
            return False
        cfg = (
            hass.config_entries.async_get_entry(ent.config_entry_id)
            if ent.config_entry_id
            else None
        )
        return isinstance(getattr(cfg, "runtime_data", None), LibreveeLamp)

    entity_ids: list[str] = []
    seen: set[str] = set()
    for eid in explicit:
        # If an explicit entity_id was a HA light group expanded into members, prefer its members.
        if eid not in extracted and extracted and not _is_librevee_lamp_light(eid):
            st = hass.states.get(eid)
            if st is not None and "entity_id" in st.attributes:
                continue
        if eid not in seen:
            seen.add(eid)
            entity_ids.append(eid)

    for eid in sorted(extracted):
        if eid in seen:
            continue
        if has_indirect_target and not _is_librevee_lamp_light(eid):
            continue
        seen.add(eid)
        entity_ids.append(eid)

    return entity_ids


async def _async_check_control(hass: HomeAssistant, call: ServiceCall, entity_ids: list[str]) -> None:
    """A call made by a user needs control of every lamp it names (what a light service checks).
    Calls from automations and scripts carry no user and are trusted, as in Home Assistant itself."""
    if call.context.user_id is None:
        return
    user = await hass.auth.async_get_user(call.context.user_id)
    if user is None:
        raise UnknownUser(context=call.context)
    for entity_id in entity_ids:
        if not user.permissions.check_entity(entity_id, POLICY_CONTROL):
            raise Unauthorized(context=call.context, entity_id=entity_id, permission=POLICY_CONTROL)


def _async_register_sync_services(hass: HomeAssistant) -> None:
    """Register domain-level cross-room sync streaming services."""

    async def _handle_sync_stream(call: ServiceCall) -> dict:
        mgr: StreamSyncManager = hass.data[SYNC_DATA_KEY]
        entity_ids = await _async_extract_sync_entity_ids(hass, call)
        if not entity_ids:
            raise ServiceValidationError(
                "Provide at least 2 lamp entities in entity_id, entity_ids, or target"
            )
        mic_source = call.data.get("mic_source") or call.data.get("mic_source_entity_id")
        await _async_check_control(hass, call, [*entity_ids, *filter(None, [mic_source])])
        raw_spec = call.data.get("spec")
        if raw_spec is None:
            raw_spec = {k: call.data[k] for k in _SPEC_FIELDS if k in call.data}
        return await mgr.async_start_sync(
            entity_ids,
            raw_spec,
            mode=call.data.get("mode", "mirror"),
            mic_source_entity_id=mic_source,
            name=call.data.get("name"),
        )

    async def _handle_stop_sync_stream(call: ServiceCall) -> dict:
        mgr: StreamSyncManager = hass.data[SYNC_DATA_KEY]
        entity_ids = await _async_extract_sync_entity_ids(hass, call)
        if not entity_ids:  # no target means every sync group: the caller must control all its lamps
            await _async_check_control(
                hass, call, [e for g in mgr.status()["groups"] for e in g["entity_ids"]]
            )
            return await mgr.async_stop_sync(None)
        await _async_check_control(hass, call, entity_ids)
        stopped_groups: list[str] = []
        for eid in entity_ids:
            res = await mgr.async_stop_sync(eid)
            stopped_groups.extend(res["stopped_groups"])
        return {"stopped": bool(stopped_groups), "stopped_groups": stopped_groups}

    if not hass.services.has_service(DOMAIN, _SYNC_STREAM_SERVICE):
        hass.services.async_register(
            DOMAIN,
            _SYNC_STREAM_SERVICE,
            _handle_sync_stream,
            schema=_SYNC_STREAM_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )
    if not hass.services.has_service(DOMAIN, _STOP_SYNC_STREAM_SERVICE):
        hass.services.async_register(
            DOMAIN,
            _STOP_SYNC_STREAM_SERVICE,
            _handle_stop_sync_stream,
            schema=_STOP_SYNC_STREAM_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up what does not depend on a config entry: room sensors, AI looks, sync manager."""
    await async_setup_room_sensors(hass)
    hass.data[AI_DATA_KEY] = AiManager(hass)  # the rules engine works without any AI entry
    async_register_ai_api(hass)
    hass.data[PALETTES_DATA_KEY] = PaletteManager(hass)
    async_register_palettes_api(hass)
    sync_mgr = StreamSyncManager(hass)
    hass.data[SYNC_DATA_KEY] = sync_mgr

    async def _stop_sync_on_shutdown(_event: Event) -> None:
        await sync_mgr.async_stop_sync(None)

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _stop_sync_on_shutdown)
    _async_register_sync_services(hass)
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


def _mac_connections(entry: ConfigEntry) -> set[tuple[str, str]]:
    """The device-registry MAC that lets Home Assistant's DHCP discovery report this lamp's address.

    Only where every config entry has its own devices: on older Home Assistant a shared MAC would
    merge the lamp's device with the ESPHome integration's.
    """
    if not (mac := entry.data.get(CONF_MAC)) or not hasattr(dr.DeviceRegistry, "async_get_devices"):
        return set()
    return {(dr.CONNECTION_NETWORK_MAC, mac)}


def _mac_from_esphome_entry(hass: HomeAssistant, host: str, noise_psk: str) -> str | None:
    """The lamp's MAC from Home Assistant's own ESPHome entry for it (same address and key), if any.

    Librevee learns the MAC on its first connection. This covers a lamp that is already lost when a
    version that can follow it starts for the first time.
    """
    for entry in hass.config_entries.async_entries("esphome"):
        if entry.unique_id and entry.data.get(CONF_HOST) == host and entry.data.get("noise_psk") == noise_psk:
            return dr.format_mac(entry.unique_id)
    return None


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

    @callback
    def _identity_learnt(mac: str, name: str) -> None:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_MAC: mac, CONF_ESPHOME_NAME: name}
        )
        if connections := _mac_connections(entry):
            dev_reg = dr.async_get(hass)
            for device in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
                dev_reg.async_update_device(device.id, new_connections=device.connections | connections)

    @callback
    def _versions_learnt(versions: dict[str, str]) -> None:
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_VERSIONS: versions})
        dev_reg = dr.async_get(hass)
        for device in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
            dev_reg.async_update_device(
                device.id, sw_version=versions.get("wifi_sw") or None, hw_version=versions.get("wifi_hw") or None
            )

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
            on_versions=_versions_learnt,
            on_host_changed=_host_changed,
            mac=data.get(CONF_MAC)
            or (use_esphome and _mac_from_esphome_entry(hass, data[CONF_HOST], options[CONF_ESPHOME_NOISE_PSK].strip()))
            or None,
            esphome_name=data.get(CONF_ESPHOME_NAME),
            on_identity=_identity_learnt,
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
            connections=_mac_connections(entry),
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
        if address := async_take_pending(hass, entry.entry_id):
            lamp.offer_address(address)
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
