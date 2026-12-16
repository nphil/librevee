"""WebSocket commands of the palette gallery (`librevee/palettes/*`)."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv

from ..ai import DATA_KEY as AI_KEY, AiError
from ..ai.ws_api import _authorized_lamp, _fail
from ..effects import encoder
from ..stream_engine import HD_MOTIONS
from . import DATA_KEY, SOURCES

_PALETTE_MOTIONS = tuple(dict.fromkeys(("static", *encoder.NATIVE_MOTIONS, *HD_MOTIONS)))

_HEX = vol.All(str, vol.Length(min=1, max=9))
_STOP = vol.Schema({vol.Required("pos"): vol.All(vol.Coerce(float), vol.Range(min=0, max=1)), vol.Required("hex"): _HEX})


@callback
def async_register(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_search)
    websocket_api.async_register_command(hass, ws_apply)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "librevee/palettes/search",
        vol.Required("source"): vol.In(SOURCES),
        vol.Optional("sort"): vol.Any(None, str),
        vol.Optional("query"): vol.Any(None, vol.All(str, vol.Length(max=80))),
        vol.Optional("tag"): vol.Any(None, vol.All(str, vol.Length(max=30))),
        vol.Optional("page", default=0): vol.All(int, vol.Range(min=0, max=1000)),
    }
)
@websocket_api.async_response
async def ws_search(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    try:
        result = await hass.data[DATA_KEY].async_search(
            source=msg["source"], sort=msg.get("sort"), query=msg.get("query"), tag=msg.get("tag"), page=msg["page"]
        )
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    vol.All(
        vol.Schema({
            vol.Required("type"): "librevee/palettes/apply",
            vol.Required("entity_id"): cv.entity_id,
            vol.Exclusive("colors", "palette"): vol.All([_HEX], vol.Length(min=1, max=32)),
            vol.Exclusive("stops", "palette"): vol.All([_STOP], vol.Length(min=2, max=32)),
            vol.Optional("name"): vol.All(str, vol.Length(max=80)),
            vol.Optional("motion", default="static"): vol.In(_PALETTE_MOTIONS),
            vol.Optional("speed"): vol.All(int, vol.Range(min=0, max=100)),
            vol.Optional("depth"): vol.All(int, vol.Range(min=0, max=100)),
            vol.Optional("dir"): vol.In(("cw", "ccw", "up", "down")),
            vol.Optional("layout"): vol.Any(None, vol.In(("bands", "smooth"))),
            vol.Optional("reverse", default=False): bool,
            vol.Optional("mirror", default=False): bool,
            vol.Optional("rotate", default=0): vol.All(int, vol.Range(min=-8, max=8)),
            vol.Optional("boost_saturation", default=False): bool,
            vol.Optional("warm_white", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
            vol.Optional("cold_white", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
            vol.Optional("ripple_warm_white", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
            vol.Optional("ripple_cold_white", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
        }),
        cv.has_at_least_one_key("colors", "stops"),
    )
)
@websocket_api.async_response
async def ws_apply(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    try:
        lamp = _authorized_lamp(hass, connection, msg["entity_id"])
        result = await hass.data[DATA_KEY].async_apply(lamp, hass.data[AI_KEY], msg)
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], result)
