"""WebSocket commands of the AI looks (`librevee/ai/*`). Shapes are documented in docs/ai-effects.md."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import config_validation as cv, entity_registry as er

from ..const import (
    CONF_AI_API_KEY,
    CONF_AI_BASE_URL,
    CONF_AI_ENTITY,
    CONF_AI_JSON_MODE,
    CONF_AI_KIND,
    CONF_AI_LOCAL,
    CONF_AI_MODEL,
    CONF_AI_TIMEOUT,
    CONF_AI_VISION,
    DOMAIN,
)
from ..lamp import LibreveeLamp
from . import DATA_KEY, MODES, AiError, AiManager
from .engine import WILDNESS
from .providers import AiSettings, create_provider


def _manager(hass: HomeAssistant) -> AiManager:
    return hass.data[DATA_KEY]


def _lamp_of(hass: HomeAssistant, entity_id: str) -> LibreveeLamp:
    entry = er.async_get(hass).async_get(entity_id)
    config_entry = hass.config_entries.async_get_entry(entry.config_entry_id) if entry else None
    lamp = getattr(config_entry, "runtime_data", None) if config_entry else None
    if entry is None or entry.platform != DOMAIN or not isinstance(lamp, LibreveeLamp):
        raise AiError("not_found", f"{entity_id} is not a Librevee lamp light")
    return lamp


def _lamp(hass: HomeAssistant, entity_id: str) -> LibreveeLamp:
    lamp = _lamp_of(hass, entity_id)
    if lamp.model.basic:
        raise AiError("unsupported_lamp", f"{lamp.sku} is an untested model: only power, brightness and colour work")
    return lamp


def _authorize(connection: websocket_api.ActiveConnection, lamp: LibreveeLamp, entity_id: str, policy: str) -> None:
    """The calling user needs `policy` on the lamp's light entity, as for the light's own services."""
    target = lamp.primary_entity_id or entity_id
    if not connection.user.permissions.check_entity(target, policy):
        raise Unauthorized(entity_id=target, permission=policy)


def _authorized_lamp(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    entity_id: str,
    policy: str = POLICY_CONTROL,
) -> LibreveeLamp:
    lamp = _lamp(hass, entity_id)
    _authorize(connection, lamp, entity_id, policy)
    return lamp


def authorize_entities(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    entity_ids: list[str],
    policy: str = POLICY_CONTROL,
) -> None:
    """Check `policy` on every named lamp (any model); names that are no lamp are left to the caller's own error."""
    for entity_id in entity_ids:
        try:
            lamp = _lamp_of(hass, entity_id)
        except AiError:
            continue
        _authorize(connection, lamp, entity_id, policy)


def _fail(connection: websocket_api.ActiveConnection, msg_id: int, err: AiError) -> None:
    connection.send_error(msg_id, err.code, str(err))


@callback
def async_register(hass: HomeAssistant) -> None:
    for handler in (ws_status, ws_themes, ws_generate, ws_apply, ws_save, ws_revert, ws_cancel, ws_provider_test):
        websocket_api.async_register_command(hass, handler)


@websocket_api.websocket_command({vol.Required("type"): "librevee/ai/status"})
@callback
def ws_status(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    connection.send_result(msg["id"], _manager(hass).status())


@websocket_api.websocket_command(
    {vol.Required("type"): "librevee/ai/themes", vol.Required("entity_id"): cv.entity_id}
)
@websocket_api.async_response
async def ws_themes(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    try:
        lamp = _authorized_lamp(hass, connection, msg["entity_id"], POLICY_READ)
        themes = await _manager(hass).async_themes(lamp)
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], {"themes": themes})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "librevee/ai/generate",
        vol.Required("entity_id"): cv.entity_id,
        vol.Optional("entity_ids", default=[]): [cv.entity_id],
        vol.Optional("request_id"): vol.All(str, vol.Length(max=64)),
        vol.Optional("mode", default="surprise"): vol.In(MODES),
        vol.Optional("prompt"): vol.Any(None, vol.All(str, vol.Length(max=300))),
        vol.Optional("theme"): vol.Any(None, str),
        vol.Optional("wildness", default="balanced"): vol.In(WILDNESS),
        vol.Optional("seed"): vol.Any(None, vol.All(int, vol.Range(min=0, max=2**31 - 1))),
        vol.Optional("base_spec"): vol.Any(None, dict),
        vol.Optional("refine"): vol.Any(None, vol.All(str, vol.Length(max=200))),
        vol.Optional("lock", default=[]): [vol.All(int, vol.Range(min=0, max=5))],
        vol.Optional("image"): vol.Any(None, str, dict),
        vol.Optional("use_ai", default="auto"): vol.In(("auto", "never", "always")),
        vol.Optional("pair", default="same"): vol.In(("same", "complement", "echo")),
        vol.Optional("apply", default=True): bool,
    }
)
@websocket_api.async_response
async def ws_generate(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    try:
        ids = [msg["entity_id"], *(e for e in msg["entity_ids"] if e != msg["entity_id"])]
        lamps = {entity_id: _authorized_lamp(hass, connection, entity_id) for entity_id in ids}
        result = await _manager(hass).async_generate(lamps, msg)
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "librevee/ai/apply",
        vol.Required("entity_id"): cv.entity_id,
        vol.Optional("entity_ids", default=[]): [cv.entity_id],
        vol.Required("spec"): dict,
        vol.Optional("pair", default="same"): vol.In(("same", "complement", "echo")),
    }
)
@websocket_api.async_response
async def ws_apply(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    try:
        ids = [msg["entity_id"], *(e for e in msg["entity_ids"] if e != msg["entity_id"])]
        lamps = {entity_id: _authorized_lamp(hass, connection, entity_id) for entity_id in ids}
        result = await _manager(hass).async_apply_spec(lamps, msg)
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "librevee/ai/save",
        vol.Required("entity_id"): cv.entity_id,
        vol.Required("name"): vol.All(str, vol.Length(max=60)),
        vol.Required("spec"): dict,
        vol.Optional("kind", default="snapshot"): vol.In(("snapshot", "diy")),
    }
)
@websocket_api.async_response
async def ws_save(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    try:
        lamp = _authorized_lamp(hass, connection, msg["entity_id"])
        result = await _manager(hass).async_save_spec(lamp, msg["name"], msg["spec"], msg["kind"])
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {vol.Required("type"): "librevee/ai/revert", vol.Required("undo_token"): str}
)
@websocket_api.async_response
async def ws_revert(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    try:
        undo = _manager(hass)._undo.get(msg["undo_token"])
        for lamp, *_rest in undo.lamps if undo is not None else ():
            _authorize(connection, lamp, "", POLICY_CONTROL)
        await _manager(hass).async_revert(msg["undo_token"])
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], {"reverted": True})


@websocket_api.websocket_command(
    {vol.Required("type"): "librevee/ai/cancel", vol.Required("request_id"): str}
)
@callback
def ws_cancel(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    connection.send_result(msg["id"], {"cancelled": _manager(hass).cancel(msg["request_id"])})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "librevee/ai/provider/test",
        vol.Required(CONF_AI_KIND): vol.In(("ai_task", "conversation", "openai")),
        vol.Optional(CONF_AI_BASE_URL, default=""): str,
        vol.Optional(CONF_AI_MODEL, default=""): str,
        vol.Optional(CONF_AI_API_KEY, default=""): str,
        vol.Optional(CONF_AI_ENTITY, default=""): str,
        vol.Optional(CONF_AI_TIMEOUT, default=25): vol.All(int, vol.Range(min=3, max=120)),
        vol.Optional(CONF_AI_JSON_MODE, default="auto"): vol.In(("auto", "json_schema", "json_object", "none")),
        vol.Optional(CONF_AI_VISION, default=False): bool,
        vol.Optional(CONF_AI_LOCAL, default=False): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_provider_test(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    provider = create_provider(hass, AiSettings.from_config(msg))
    connection.send_result(msg["id"], await provider.async_test())
