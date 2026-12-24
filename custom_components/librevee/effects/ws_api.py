"""WebSocket: `librevee/effects/frames`, `librevee/preview/*`, `librevee/stream/*` and `librevee/microphone/subscribe`."""

from __future__ import annotations

import asyncio
from typing import Any

import voluptuous as vol

from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from ..ai import AiError
from ..ai.ws_api import _authorized_lamp, _fail, authorize_entities
from ..looks import KIND_DIY
from ..palettes.ws_api import _HEX, _STOP
from ..preview import DEFAULT_SECONDS, MAX_SECONDS
from ..stream_engine import HD_MOTIONS, normalize_stream_spec
from ..stream_sync import DATA_KEY as SYNC_DATA_KEY, SYNC_MODES, StreamSyncManager, SyncError
from .items import frames_result_for, prepare_apply
from .encoder import NATIVE_MOTIONS

# The lamp reports level, peak and beat one after the other: this gathers them into one message.
MIC_GATHER_S = 0.05

ITEM_TYPES = ("scene", "look", "palette", "spec", "active", "stream")
_ITEM_MOTIONS = tuple(dict.fromkeys(("static", "none", *NATIVE_MOTIONS, *HD_MOTIONS)))

ITEM = vol.Schema(
    {
        vol.Required("type"): vol.In(ITEM_TYPES),
        vol.Optional("name"): vol.All(str, vol.Length(max=80)),
        vol.Optional("kind"): vol.In(("snapshot", "diy")),
        vol.Exclusive("colors", "palette"): vol.All([_HEX], vol.Length(min=1, max=32)),
        vol.Exclusive("stops", "palette"): vol.All([_STOP], vol.Length(min=2, max=32)),
        vol.Optional("motion", default="static"): vol.In(_ITEM_MOTIONS),
        vol.Optional("speed"): vol.All(int, vol.Range(min=0, max=100)),
        vol.Optional("depth"): vol.All(int, vol.Range(min=0, max=100)),
        vol.Optional("dir"): vol.In(("cw", "ccw", "up", "down")),
        vol.Optional("layout"): vol.Any(None, vol.In(("bands", "smooth"))),
        vol.Optional("reverse"): bool,
        vol.Optional("mirror"): bool,
        vol.Optional("rotate"): vol.All(int, vol.Range(min=-8, max=8)),
        vol.Optional("boost_saturation"): bool,
        vol.Optional("warm_white"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
        vol.Optional("cold_white"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
        vol.Optional("ripple_warm_white"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
        vol.Optional("ripple_cold_white"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
        vol.Optional("spec"): dict,
    }
)


def _sync_manager(hass: HomeAssistant) -> StreamSyncManager:
    mgr = hass.data.get(SYNC_DATA_KEY)
    if mgr is None:
        mgr = StreamSyncManager(hass)
        hass.data[SYNC_DATA_KEY] = mgr
    return mgr


@callback
def async_register(hass: HomeAssistant) -> None:
    for handler in (
        ws_frames,
        ws_preview_start,
        ws_preview_keep,
        ws_preview_stop,
        ws_stream_apply,
        ws_stream_save,
        ws_stream_stop,
        ws_stream_sync,
        ws_stream_sync_stop,
        ws_stream_sync_status,
        ws_microphone,
    ):
        websocket_api.async_register_command(hass, handler)


@websocket_api.websocket_command(
    {vol.Required("type"): "librevee/effects/frames", vol.Required("entity_id"): cv.entity_id, vol.Required("item"): ITEM}
)
@websocket_api.async_response
async def ws_frames(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    try:
        lamp = _authorized_lamp(hass, connection, msg["entity_id"], POLICY_READ)
        res = frames_result_for(hass, lamp, msg["item"])
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command(
    {vol.Required("type"): "librevee/microphone/subscribe", vol.Required("entity_id"): cv.entity_id}
)
@callback
def ws_microphone(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """The live sound level of a lamp's microphone, for as long as the card shows its meter."""
    try:
        lamp = _authorized_lamp(hass, connection, msg["entity_id"], POLICY_READ)
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    latest: dict[str, Any] = {}
    timer: asyncio.TimerHandle | None = None

    @callback
    def send() -> None:
        nonlocal timer
        timer = None
        connection.send_message(websocket_api.event_message(msg["id"], latest))

    @callback
    def changed(levels: dict[str, Any]) -> None:
        nonlocal latest, timer
        latest = levels
        if timer is None:
            timer = hass.loop.call_later(MIC_GATHER_S, send)

    # By signal, not through the lamp object: that is replaced when the entry reloads.
    unsubscribe = async_dispatcher_connect(hass, lamp.mic_signal, changed)

    @callback
    def stop() -> None:
        unsubscribe()
        if timer is not None:
            timer.cancel()

    connection.subscriptions[msg["id"]] = stop
    connection.send_result(msg["id"])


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
        lamp = _authorized_lamp(hass, connection, msg["entity_id"])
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
        lamp = _authorized_lamp(hass, connection, msg["entity_id"])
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
        lamp = _authorized_lamp(hass, connection, msg["entity_id"])
        _check(lamp, msg)
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], {"stopped": await lamp.preview.async_stop(msg.get("preview_id"))})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "librevee/stream/apply",
        vol.Required("entity_id"): cv.entity_id,
        vol.Required("spec"): dict,
        vol.Optional("name"): vol.Any(None, vol.All(str, vol.Length(max=60))),
    }
)
@websocket_api.async_response
async def ws_stream_apply(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Start or live-update the 132-LED + dual-white stream on a patched lamp."""
    try:
        lamp = _authorized_lamp(hass, connection, msg["entity_id"])
        if not lamp.supports_hd_stream:
            raise AiError("unsupported_lamp", f"{lamp.name} does not support live HD pixel streaming")
        if not lamp.connected:
            raise AiError("lamp_unavailable", "the lamp is not answering on the network")
        try:
            spec = normalize_stream_spec(msg["spec"])
        except ValueError as err:
            raise AiError("invalid_format", str(err)) from err
        try:
            norm = await lamp.async_start_stream_effect(spec, name=msg.get("name"))
        except HomeAssistantError as err:
            raise AiError("invalid_format", str(err)) from err
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], {"applied": True, "spec": norm.as_dict()})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "librevee/stream/save",
        vol.Required("entity_id"): cv.entity_id,
        vol.Required("name"): vol.All(str, vol.Length(min=1, max=60)),
        vol.Required("spec"): dict,
    }
)
@websocket_api.async_response
async def ws_stream_save(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Save a 132-LED `StreamSpec` as a named DIY look (with 8-segment fallback frames)."""
    try:
        lamp = _authorized_lamp(hass, connection, msg["entity_id"])
        try:
            norm = normalize_stream_spec(msg["spec"])
        except ValueError as err:
            raise AiError("invalid_format", str(err)) from err
        clean_name = msg["name"].strip()[:60]
        if not clean_name or clean_name == "None":
            raise AiError("invalid_format", "a look needs a name (and not 'None')")
        try:
            await lamp.async_save_stream_look(clean_name, norm)
        except HomeAssistantError as err:
            raise AiError("invalid_format", str(err)) from err
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    connection.send_result(
        msg["id"],
        {
            "saved": True,
            "name": clean_name,
            "looks": lamp.looks_by_kind(),
            "spec": norm.as_dict(),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "librevee/stream/stop",
        vol.Required("entity_id"): cv.entity_id,
    }
)
@websocket_api.async_response
async def ws_stream_stop(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Stop the active 132-LED stream cleanly."""
    try:
        lamp = _authorized_lamp(hass, connection, msg["entity_id"])
        await lamp.async_stop_stream_effect(send_stop=True)
    except AiError as err:
        _fail(connection, msg["id"], err)
        return
    connection.send_result(msg["id"], {"stopped": True})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "librevee/stream/sync",
        vol.Required("entity_ids"): vol.All([cv.entity_id], vol.Length(min=2)),
        vol.Required("spec"): dict,
        vol.Optional("mode", default="mirror"): vol.In(SYNC_MODES),
        vol.Optional("mic_source"): vol.Any(None, cv.entity_id),
        vol.Optional("name"): vol.Any(None, vol.All(str, vol.Length(max=60))),
    }
)
@websocket_api.async_response
async def ws_stream_sync(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Start or live-update a synchronized HD stream across 2+ patched Librevee lamps."""
    # before the try: `Unauthorized` is a `HomeAssistantError` and must not become "invalid_format"
    authorize_entities(hass, connection, [*msg["entity_ids"], *filter(None, [msg.get("mic_source")])])
    try:
        res = await _sync_manager(hass).async_start_sync(
            msg["entity_ids"],
            msg["spec"],
            mode=msg["mode"],
            mic_source_entity_id=msg.get("mic_source"),
            name=msg.get("name"),
        )
    except SyncError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "invalid_format", str(err))
        return
    connection.send_result(msg["id"], {"synced": True, **res})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "librevee/stream/sync_stop",
        vol.Optional("entity_id"): vol.Any(None, cv.entity_id),
    }
)
@websocket_api.async_response
async def ws_stream_sync_stop(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Stop the active sync group containing `entity_id` (or all active sync groups)."""
    mgr = _sync_manager(hass)
    if msg.get("entity_id"):
        authorize_entities(hass, connection, [msg["entity_id"]])
    else:  # "all groups": the caller must control every lamp in them
        authorize_entities(hass, connection, [e for g in mgr.status()["groups"] for e in g["entity_ids"]])
    try:
        res = await _sync_manager(hass).async_stop_sync(msg.get("entity_id"))
    except SyncError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "invalid_format", str(err))
        return
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "librevee/stream/sync_status",
        vol.Optional("entity_id"): vol.Any(None, cv.entity_id),
    }
)
@callback
def ws_stream_sync_status(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return active cross-room sync group status."""
    status = _sync_manager(hass).status(msg.get("entity_id"))
    if msg.get("entity_id"):
        authorize_entities(hass, connection, [msg["entity_id"]], POLICY_READ)
    else:  # only the groups made of lamps the caller may read
        groups = [
            g
            for g in status["groups"]
            if all(connection.user.permissions.check_entity(e, POLICY_READ) for e in g["entity_ids"])
        ]
        status = {"active": bool(groups), "groups": groups}
    connection.send_result(msg["id"], status)


def _check(lamp, msg: dict[str, Any]) -> None:
    """A `preview_id` that is not the running preview means it already ended (or was replaced)."""
    if msg.get("preview_id") and msg["preview_id"] != lamp.preview.preview_id:
        raise AiError("not_found", "that preview is no longer running")
