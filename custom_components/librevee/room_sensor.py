"""Room temperature for ESPHome Librevee heaters.

A Home Assistant temperature sensor can be linked to an ESPHome heater, so its Auto mode
regulates to the room instead of to the heater's own sensor (which reads several degrees
warm while heating). The link is a heater setting: it is stored here, set from the card
editor through the WebSocket commands below, and applies to every dashboard.

Every new reading of the linked sensor is sent to the heater with the ESPHome action
``set_room_temperature`` (defined in esphome/librevee-h7131.yaml), in °C. An unusable
reading, or removing the link, sends NaN, which makes the heater use its own sensor. Only
real changes are sent (no keep-alive), so the firmware can still spot a sensor that stopped
reporting while it heats; it also ignores the room value while Home Assistant is not
connected, and the value is sent again whenever the heater comes back.
"""

from __future__ import annotations

from collections.abc import Callable
import logging
import math
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    EVENT_HOMEASSISTANT_STARTED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.core import CoreState, Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

ESPHOME_DOMAIN = "esphome"
ESPHOME_ACTION = "set_room_temperature"
STORAGE_KEY = f"{DOMAIN}.room_sensors"
STORAGE_VERSION = 1
DATA_KEY = f"{DOMAIN}_room_sensors"

REASON_NOT_ESPHOME = "not_esphome"
REASON_NO_ACTION = "no_action"


def room_temperature_c(state: State | None) -> float:
    """The reading in °C, or NaN when it cannot be used."""
    if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
        return math.nan
    try:
        value = float(state.state)
    except ValueError:
        return math.nan
    unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
    if not math.isfinite(value) or unit not in TemperatureConverter.VALID_UNITS:
        return math.nan
    return TemperatureConverter.convert(value, unit, UnitOfTemperature.CELSIUS)


class RoomSensorLinks:
    """Links between ESPHome heater climates and room temperature sensors."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        # Entity registry ids (stable across renames): climate -> sensor.
        self._links: dict[str, str] = {}
        self._unsubs: list[Callable[[], None]] = []
        self._warned: set[str] = set()

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self._links = dict(data.get("links", {}))
        self._track()
        if self.hass.state is CoreState.running:
            self._push_all()
        else:
            # A plain lambda would run in a worker thread; _push_all must run on the event loop.
            self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, callback(lambda _e: self._push_all()))

        @callback
        def _registry_updated(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
            if event.data["action"] == "remove" or "entity_id" in event.data.get("changes", {}):
                self._track()

        self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, _registry_updated)

    # -- lookups ---------------------------------------------------------------------

    def _entity_id(self, registry_id: str) -> str | None:
        entry = er.async_get(self.hass).async_get(registry_id)
        return entry.entity_id if entry else None

    def action_for(self, climate_entity_id: str) -> tuple[str | None, str | None]:
        """The ESPHome service name for this heater, or (None, reason)."""
        entry = er.async_get(self.hass).async_get(climate_entity_id)
        if entry is None or entry.platform != ESPHOME_DOMAIN or entry.config_entry_id is None:
            return None, REASON_NOT_ESPHOME
        config_entry = self.hass.config_entries.async_get_entry(entry.config_entry_id)
        device_name = config_entry.data.get("device_name") if config_entry else None
        if not device_name:
            return None, REASON_NOT_ESPHOME
        service = f"{device_name.replace('-', '_')}_{ESPHOME_ACTION}"
        if not self.hass.services.has_service(ESPHOME_DOMAIN, service):
            return None, REASON_NO_ACTION
        return service, None

    def get(self, climate_entity_id: str) -> dict[str, Any]:
        registry = er.async_get(self.hass)
        climate = registry.async_get(climate_entity_id)
        sensor_id = self._links.get(climate.id) if climate else None
        _service, reason = self.action_for(climate_entity_id)
        return {
            "entity_id": climate_entity_id,
            "sensor_entity_id": self._entity_id(sensor_id) if sensor_id else None,
            "supported": reason is None,
            "reason": reason,
        }

    # -- changes ---------------------------------------------------------------------

    async def async_set(self, climate_entity_id: str, sensor_entity_id: str | None) -> dict[str, Any]:
        registry = er.async_get(self.hass)
        climate = registry.async_get(climate_entity_id)
        if climate is None:
            raise HomeAssistantError(f"{climate_entity_id} is not a known entity")
        if sensor_entity_id is None:
            self._links.pop(climate.id, None)
        else:
            sensor = registry.async_get(sensor_entity_id)
            if sensor is None or sensor.domain != "sensor":
                raise HomeAssistantError(f"{sensor_entity_id} is not a known sensor")
            _service, reason = self.action_for(climate_entity_id)
            if reason == REASON_NOT_ESPHOME:
                raise HomeAssistantError("Only heaters running the Librevee ESPHome firmware can use a room sensor")
            if reason == REASON_NO_ACTION:
                raise HomeAssistantError(
                    "The heater is offline, or its ESPHome YAML lacks the set_room_temperature action"
                )
            self._links[climate.id] = sensor.id
        await self._store.async_save({"links": self._links})
        self._track()
        self._push(climate_entity_id, sensor_entity_id)
        return self.get(climate_entity_id)

    @callback
    def _track(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs = []
        for climate_id, sensor_id in list(self._links.items()):
            climate_eid = self._entity_id(climate_id)
            sensor_eid = self._entity_id(sensor_id)
            if climate_eid is None or sensor_eid is None:
                # The heater or the sensor was deleted: forget the link.
                self._links.pop(climate_id)
                self.hass.async_create_task(self._store.async_save({"links": self._links}))
                if climate_eid is not None:
                    self._push(climate_eid, None)
                continue

            @callback
            def _changed(
                event: Event[EventStateChangedData], climate_eid: str = climate_eid, sensor_eid: str = sensor_eid
            ) -> None:
                old, new = event.data["old_state"], event.data["new_state"]
                if event.data["entity_id"] == sensor_eid:
                    # A new reading, not just an attribute update.
                    if old is None or new is None or old.state != new.state:
                        self._push(climate_eid, sensor_eid)
                elif new is not None and new.state != STATE_UNAVAILABLE and (
                    old is None or old.state == STATE_UNAVAILABLE
                ):
                    # The heater (re)connected: it ignores the room value until it gets a new one.
                    self._push(climate_eid, sensor_eid)

            self._unsubs.append(async_track_state_change_event(self.hass, [climate_eid, sensor_eid], _changed))

    @callback
    def _push_all(self) -> None:
        for climate_id, sensor_id in self._links.items():
            climate_eid = self._entity_id(climate_id)
            if climate_eid is not None:
                self._push(climate_eid, self._entity_id(sensor_id))

    @callback
    def _push(self, climate_eid: str, sensor_eid: str | None) -> None:
        service, _reason = self.action_for(climate_eid)
        if service is None:
            return  # offline: sent again when the heater comes back
        value = room_temperature_c(self.hass.states.get(sensor_eid)) if sensor_eid else math.nan
        self.hass.async_create_task(self._send(climate_eid, service, value))

    async def _send(self, climate_eid: str, service: str, value: float) -> None:
        try:
            await self.hass.services.async_call(
                ESPHOME_DOMAIN, service, {"temperature": value}, blocking=True
            )
        except HomeAssistantError as err:
            if climate_eid not in self._warned:
                self._warned.add(climate_eid)
                _LOGGER.warning("Could not send the room temperature to %s: %s", climate_eid, err)
            return
        self._warned.discard(climate_eid)


async def async_setup_room_sensors(hass: HomeAssistant) -> None:
    """Load the links and register the WebSocket commands."""
    links = RoomSensorLinks(hass)
    hass.data[DATA_KEY] = links
    await links.async_load()
    websocket_api.async_register_command(hass, ws_get_room_sensor)
    websocket_api.async_register_command(hass, ws_set_room_sensor)


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/room_sensor/get", vol.Required("entity_id"): str}
)
@callback
def ws_get_room_sensor(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Which room sensor a heater uses, and whether it can use one."""
    connection.send_result(msg["id"], hass.data[DATA_KEY].get(msg["entity_id"]))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/room_sensor/set",
        vol.Required("entity_id"): str,
        vol.Required("sensor_entity_id"): vol.Any(None, str),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_set_room_sensor(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Link a room sensor to a heater (None: use the heater's own sensor)."""
    try:
        result = await hass.data[DATA_KEY].async_set(msg["entity_id"], msg["sensor_entity_id"] or None)
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "invalid", str(err))
        return
    connection.send_result(msg["id"], result)
