"""WebSocket: `librevee/effects/frames`, a loop of colours the card draws for an item."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv

from ..ai import AiError
from ..ai.ws_api import _fail, _lamp
from ..palettes.ws_api import _HEX, _STOP
from ..preview import DEFAULT_SECONDS, MAX_SECONDS
from .items import loop_for, prepare_apply, result
from .encoder import NATIVE_MOTIONS

ITEM_TYPES = ("scene", "look", "palette", "spec", "active")

ITEM = vol.Schema(
    {
        vol.Required("type"): vol.In(ITEM_TYPES),
        vol.Optional("name"): vol.All(str, vol.Length(max=80)),
        vol.Optional("kind"): vol.In(("snapshot", "diy")),
        vol.Exclusive("colors", "palette"): vol.All([_HEX], vol.Length(min=1, max=32)),
        vol.Exclusive("stops", "palette"): vol.All([_STOP], vol.Length(min=2, max=32)),
        vol.Optional("motion", default="static"): vol.In(("static", "none", *NATIVE_MOTIONS)),
        vol.Optional("speed"): vol.All(int, vol.Range(min=0, max=100)),
        vol.Optional("depth"): vol.All(int, vol.Range(min=0, max=100)),
        vol.Optional("dir"): vol.In(("cw", "ccw", "up", "down")),
        vol.Optional("layout"): vol.Any(None, vol.In(("bands", "smooth"))),
        vol.Optional("reverse"): bool,
        vol.Optional("mirror"): bool,
        vol.Optional("rotate"): vol.All(int, vol.Range(min=-8, max=8)),
        vol.Optional("boost_saturation"): bool,
        vol.Optional("spec"): dict,
    }
)


@callback
def async_register(hass: HomeAssistant) -> None:
    for handler in (ws_frames, ws_preview_start, ws_preview_keep, ws_preview_stop):
        websocket_api.async_register_command(hass, handler)


@websocket_api.websocket_command(
    {vol.Required("type"): "librevee/effects/frames", vol.Required("entity_id"): cv.entity_id, vol.Required("item"): ITEM}
)
@websocket_api.async_response
async def ws_frames(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    try:
        lamp = _lamp(hass, msg["entity_id"])
        loop = loop_for(hass, lamp, msg["item"])
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], result(loop))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "librevee/preview/start",
        vol.Required("entity_id"): cv.entity_id,
        vol.Required("item"): ITEM,
        vol.Optional("seconds", default=DEFAULT_SECONDS): vol.All(vol.Coerce(int), vol.Range(min=1, max=MAX_SECONDS)),
    }
)
@websocket_api.async_response
async def ws_preview_start(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Play an item for a while, then put the lamp back. A second start keeps the first way back."""
    try:
        lamp = _lamp(hass, msg["entity_id"])
        if not lamp.connected:
            raise AiError("lamp_unavailable", "the lamp is not answering on the network")
        name, play = prepare_apply(hass, lamp, msg["item"])
        preview_id, until = await lamp.preview.async_start(name, play, msg["seconds"])
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], {"preview_id": preview_id, "until": until})


@websocket_api.websocket_command(
    {vol.Required("type"): "librevee/preview/keep", vol.Required("entity_id"): cv.entity_id, vol.Optional("preview_id"): str}
)
@websocket_api.async_response
async def ws_preview_keep(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Cancel the revert: what plays now is the lamp's state."""
    try:
        lamp = _lamp(hass, msg["entity_id"])
        _check(lamp, msg)
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], {"kept": await lamp.preview.async_keep()})


@websocket_api.websocket_command(
    {vol.Required("type"): "librevee/preview/stop", vol.Required("entity_id"): cv.entity_id, vol.Optional("preview_id"): str}
)
@websocket_api.async_response
async def ws_preview_stop(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Put the lamp back now."""
    try:
        lamp = _lamp(hass, msg["entity_id"])
        _check(lamp, msg)
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], {"stopped": await lamp.preview.async_stop()})


def _check(lamp, msg: dict[str, Any]) -> None:
    """A `preview_id` that is not the running preview means it already ended (or was replaced)."""
    if msg.get("preview_id") and msg["preview_id"] != lamp.preview.preview_id:
        raise AiError("not_found", "that preview is no longer running")
