"""Config flow for Librevee: the heater hub and one entry per Govee LAN lamp."""

from __future__ import annotations

import base64
import binascii
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.device_registry import format_mac

from .address import async_offer
from .ai.providers import AiSettings, create_provider
from .ai.providers.ha_conversation import BUILT_IN_AGENT, has_control
from .const import (
    AI_KIND_CONVERSATION,
    AI_KIND_OPENAI,
    AI_KIND_TASK,
    AI_UNIQUE_ID,
    CONF_AI,
    CONF_AI_API_KEY,
    CONF_AI_BASE_URL,
    CONF_AI_ENTITY,
    CONF_AI_JSON_MODE,
    CONF_AI_KIND,
    CONF_AI_LOCAL,
    CONF_AI_MODEL,
    CONF_AI_TIMEOUT,
    CONF_AI_VISION,
    DEFAULT_AI_TIMEOUT_S,
    CONF_DEVICE_ID,
    CONF_ENABLE_MQTT_HUB,
    CONF_ENABLE_OTA_ENDPOINT,
    CONF_ESPHOME_NAME,
    CONF_ESPHOME_NOISE_PSK,
    CONF_ESPHOME_PORT,
    CONF_HOST,
    CONF_LAMP_NAME,
    CONF_MAC,
    CONF_MIGRATION,
    CONF_MQTT_HOST,
    CONF_MQTT_PORT,
    CONF_POLL_INTERVAL,
    CONF_SEGMENT_COUNT,
    CONF_SKU,
    CONF_TRANSPORT,
    CONF_UDP_STREAM,
    CONF_VERSIONS,
    DEFAULT_ENABLE_MQTT_HUB,
    DEFAULT_ENABLE_OTA_ENDPOINT,
    DEFAULT_ESPHOME_PORT,
    DEFAULT_H6072_SEGMENTS,
    DEFAULT_LAMP_POLL_INTERVAL_S,
    DEFAULT_MQTT_HOST,
    DEFAULT_MQTT_PORT,
    DEFAULT_TRANSPORT,
    DEFAULT_UDP_STREAM,
    DOMAIN,
    TRANSPORT_ESPHOME,
    TRANSPORT_LAN,
)
from .esphome_transport import async_test_esphome_connection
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


def default_ai_choice(hass: Any) -> dict[str, Any]:
    """What the AI form starts with: the first AI Task entity; else the first conversation agent
    that cannot control Home Assistant (never the built-in one); else an AI Task choice left
    empty. Nothing is enabled by this."""
    tasks = sorted(hass.states.async_entity_ids("ai_task"))
    if tasks:
        return {CONF_AI_KIND: AI_KIND_TASK, CONF_AI_ENTITY: tasks[0]}
    for agent in sorted(hass.states.async_entity_ids("conversation")):
        if agent != BUILT_IN_AGENT and has_control(hass, agent) is False:
            return {CONF_AI_KIND: AI_KIND_CONVERSATION, CONF_AI_ENTITY: agent, CONF_AI_LOCAL: True}
    return {CONF_AI_KIND: AI_KIND_TASK}


UNTESTED_NOTE = (
    " This model is untested: it was added from research and no one has run it yet. "
    "Only power, brightness and colour are sent; scenes, looks and effects are off."
)


def control_warning(hass: Any, choice: dict[str, Any]) -> str:
    """A sentence for the settings form when the chosen conversation agent can control the home."""
    entity = str(choice.get(CONF_AI_ENTITY) or "")
    if choice.get(CONF_AI_KIND) == AI_KIND_CONVERSATION and has_control(hass, entity):
        return (
            f"Warning: {entity} can control Home Assistant. Pick an agent with that option switched off "
            "if you can."
        )
    return ""


def _ai_schema(defaults: dict[str, Any]) -> vol.Schema:
    def pick(key: str, fallback: Any) -> Any:
        return defaults.get(key, fallback)

    return vol.Schema(
        {
            vol.Required(CONF_AI_KIND, default=pick(CONF_AI_KIND, AI_KIND_TASK)): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[AI_KIND_TASK, AI_KIND_CONVERSATION, AI_KIND_OPENAI],
                    translation_key="ai_kind",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Optional(
                CONF_AI_ENTITY, description={"suggested_value": pick(CONF_AI_ENTITY, None)}
            ): selector.EntitySelector(selector.EntitySelectorConfig(domain=["ai_task", "conversation"])),
            vol.Optional(CONF_AI_LOCAL, default=pick(CONF_AI_LOCAL, False)): bool,
            vol.Optional(CONF_AI_TIMEOUT, default=pick(CONF_AI_TIMEOUT, DEFAULT_AI_TIMEOUT_S)): vol.All(
                vol.Coerce(int), vol.Range(min=3, max=120)
            ),
            # Advanced: an OpenAI-compatible server instead of a Home Assistant entity.
            vol.Optional(CONF_AI_BASE_URL, default=pick(CONF_AI_BASE_URL, "http://localhost:8080/v1")): str,
            vol.Optional(CONF_AI_MODEL, default=pick(CONF_AI_MODEL, "")): str,
            vol.Optional(CONF_AI_API_KEY, default=pick(CONF_AI_API_KEY, "")): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            ),
            vol.Optional(CONF_AI_JSON_MODE, default=pick(CONF_AI_JSON_MODE, "auto")): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=["auto", "json_schema", "json_object", "none"],
                    translation_key="ai_json_mode",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Optional(CONF_AI_VISION, default=pick(CONF_AI_VISION, False)): bool,
        }
    )


async def _async_check_ai(
    hass: Any, user_input: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate the AI form and make one tiny test request. Returns (options, errors)."""
    errors: dict[str, str] = {}
    data = dict(user_input)
    if data[CONF_AI_KIND] == AI_KIND_OPENAI:
        if not data.get(CONF_AI_BASE_URL, "").startswith(("http://", "https://")):
            errors[CONF_AI_BASE_URL] = "invalid_url"
        if not data.get(CONF_AI_MODEL, "").strip():
            errors[CONF_AI_MODEL] = "model_required"
    elif not data.get(CONF_AI_ENTITY):
        errors[CONF_AI_ENTITY] = "entity_required"
    elif not data[CONF_AI_ENTITY].startswith("ai_task." if data[CONF_AI_KIND] == AI_KIND_TASK else "conversation."):
        errors[CONF_AI_ENTITY] = "entity_wrong_kind"
    if errors:
        return data, errors
    provider = create_provider(hass, AiSettings.from_config(data))
    result = await provider.async_test()
    if not result["ok"]:
        errors["base"] = "ai_failed"
    elif data.get(CONF_AI_JSON_MODE) == "auto" and result.get("json_mode"):
        data[CONF_AI_JSON_MODE] = result["json_mode"]
    return data, errors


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
        entries = self._async_current_entries()
        menu = ["lamp"]
        if not any(e.unique_id == DOMAIN for e in entries):
            menu.insert(0, "hub")
        if not any(e.unique_id == AI_UNIQUE_ID for e in entries):
            menu.append("ai")
        if menu == ["lamp"]:
            return await self.async_step_lamp()
        return self.async_show_menu(step_id="user", menu_options=menu)

    # -- a lamp we already know showed up on the network: follow it, never offer anything -----

    async def async_step_zeroconf(self, discovery_info: Any) -> ConfigFlowResult:
        """An `_esphomelib._tcp` announcement (any ESPHome device on the network)."""
        mac = discovery_info.properties.get("mac")
        return self._async_follow_lamp(
            discovery_info.host,
            format_mac(mac) if mac else None,
            discovery_info.hostname.removesuffix(".").removesuffix(".local"),
        )

    async def async_step_dhcp(self, discovery_info: Any) -> ConfigFlowResult:
        """A DHCP lease for a MAC that one of our lamp devices carries."""
        return self._async_follow_lamp(discovery_info.ip, format_mac(discovery_info.macaddress), None)

    @callback
    def _async_follow_lamp(self, address: str, mac: str | None, name: str | None) -> ConfigFlowResult:
        for entry in self._async_current_entries(include_ignore=False):
            known_mac = entry.data.get(CONF_MAC)
            if CONF_DEVICE_ID not in entry.data or not known_mac or ":" in address:  # IPv4 only
                continue
            if mac == known_mac or (name and name == entry.data.get(CONF_ESPHOME_NAME)):
                lamp = getattr(entry, "runtime_data", None)
                async_offer(self.hass, entry.entry_id, lamp, address)
                return self.async_abort(reason="already_configured")
        return self.async_abort(reason="not_known_lamp")

    # -- AI looks (optional): a model the light card can ask for looks -----------------------

    async def async_step_ai(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        await self.async_set_unique_id(AI_UNIQUE_ID)
        self._abort_if_unique_id_configured()
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input, errors = await _async_check_ai(self.hass, user_input)
            if not errors:
                return self.async_create_entry(
                    title="Librevee AI", data={CONF_AI: True}, options=user_input
                )
        choice = user_input or default_ai_choice(self.hass)
        return self.async_show_form(
            step_id="ai", data_schema=_ai_schema(choice), errors=errors,
            description_placeholders={"control_warning": control_warning(self.hass, choice)},
        )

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
            device_id: f"{device.sku} ({device.ip})" + ("" if MODELS[device.sku].verified else " - untested") for device_id, device in self._discovered.items()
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
            description_placeholders={
                "sku": device.sku,
                "host": device.ip,
                "untested": UNTESTED_NOTE if not MODELS[device.sku].verified else "",
            },
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow handler."""
        if CONF_DEVICE_ID in config_entry.data:
            return LibreveeLampOptionsFlow()
        if config_entry.data.get(CONF_AI):
            return LibreveeAiOptionsFlow()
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


def _is_valid_noise_psk(psk: str) -> bool:
    try:
        raw = base64.b64decode(psk.strip(), validate=True)
    except (binascii.Error, ValueError):
        return False
    return len(raw) == 32


class LibreveeLampOptionsFlow(OptionsFlow):
    """Options of one lamp: transport (Govee LAN or encrypted ESPHome), polling, segments."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            data = dict(user_input)
            transport = data.get(CONF_TRANSPORT, DEFAULT_TRANSPORT)
            psk = str(data.get(CONF_ESPHOME_NOISE_PSK, "") or "").strip()
            data[CONF_ESPHOME_NOISE_PSK] = psk
            if transport == TRANSPORT_ESPHOME:
                if not psk:
                    errors[CONF_ESPHOME_NOISE_PSK] = "esphome_key_required"
                elif not _is_valid_noise_psk(psk):
                    errors[CONF_ESPHOME_NOISE_PSK] = "invalid_esphome_key"
                else:
                    host = str(self.config_entry.data[CONF_HOST])
                    port = int(data.get(CONF_ESPHOME_PORT, DEFAULT_ESPHOME_PORT))
                    try:
                        result = await async_test_esphome_connection(host, port, psk)
                    except ImportError:
                        errors["base"] = "esphome_missing"
                    except Exception:  # noqa: BLE001
                        errors["base"] = "esphome_cannot_connect"
                    else:
                        if not result.get("ok"):
                            errors["base"] = "esphome_missing_actions"
            if not errors:
                return self.async_create_entry(title="", data=data)

        current = user_input if user_input is not None else self.config_entry.options
        schema: dict[Any, Any] = {
            vol.Required(
                CONF_TRANSPORT,
                default=current.get(CONF_TRANSPORT, DEFAULT_TRANSPORT),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[TRANSPORT_LAN, TRANSPORT_ESPHOME],
                    translation_key="lamp_transport",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(
                CONF_POLL_INTERVAL,
                default=current.get(CONF_POLL_INTERVAL, DEFAULT_LAMP_POLL_INTERVAL_S),
            ): vol.All(vol.Coerce(int), vol.Range(min=10, max=300)),
        }
        model = MODELS[self.config_entry.data[CONF_SKU]]
        if not model.zones and not model.basic:
            schema[
                vol.Required(
                    CONF_SEGMENT_COUNT,
                    default=current.get(CONF_SEGMENT_COUNT, DEFAULT_H6072_SEGMENTS),
                )
            ] = vol.All(vol.Coerce(int), vol.Range(min=1, max=8))
        schema[
            vol.Optional(
                CONF_ESPHOME_PORT,
                default=current.get(CONF_ESPHOME_PORT, DEFAULT_ESPHOME_PORT),
            )
        ] = vol.All(vol.Coerce(int), vol.Range(min=1, max=65535))
        schema[
            vol.Optional(
                CONF_ESPHOME_NOISE_PSK,
                default=current.get(CONF_ESPHOME_NOISE_PSK, ""),
            )
        ] = selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
        )
        schema[
            vol.Optional(
                CONF_UDP_STREAM,
                default=current.get(CONF_UDP_STREAM, DEFAULT_UDP_STREAM),
            )
        ] = bool
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(schema),
            errors=errors,
        )


class LibreveeAiOptionsFlow(OptionsFlow):
    """The model behind the AI looks. Saving makes one small test request."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input, errors = await _async_check_ai(self.hass, user_input)
            if not errors:
                return self.async_create_entry(title="", data=user_input)
        current = user_input or {**self.config_entry.data, **self.config_entry.options}
        return self.async_show_form(
            step_id="init", data_schema=_ai_schema(current), errors=errors,
            description_placeholders={"control_warning": control_warning(self.hass, current)},
        )
