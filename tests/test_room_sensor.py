"""Room sensor links for ESPHome heaters, run against a real Home Assistant core."""

from __future__ import annotations

import math
from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import Any
import unittest

from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    EVENT_HOMEASSISTANT_STARTED,
    STATE_UNAVAILABLE,
    UnitOfTemperature,
)
from homeassistant.core import CoreState, HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    label_registry as lr,
)

from custom_components.librevee.room_sensor import (
    REASON_NO_ACTION,
    REASON_NOT_ESPHOME,
    RoomSensorLinks,
    room_temperature_c,
)

from .lamp_harness import load_registries

CLIMATE = "climate.plant_room_spacey"
ROOM = "sensor.plant_room_smart_temperature"
ACTION = "plant_room_spacey_set_room_temperature"
F = {ATTR_UNIT_OF_MEASUREMENT: UnitOfTemperature.FAHRENHEIT}


class RoomSensorTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        hass = HomeAssistant(self._tmp.name)
        await load_registries(hass)
        hass.set_state(CoreState.running)
        self.hass = hass

        self.sent: list[float] = []

        async def _action(call: ServiceCall) -> None:
            self.sent.append(call.data["temperature"])

        hass.services.async_register("esphome", ACTION, _action)
        self.esphome_entry = SimpleNamespace(
            entry_id="esphome-entry", domain="esphome", disabled_by=None, data={"device_name": "plant-room-spacey"}
        )
        entries = {"esphome-entry": self.esphome_entry}
        # Only the lookup room_sensor.py does; the ESPHome entry itself is not set up.
        hass.config_entries = SimpleNamespace(async_get_entry=entries.get)  # type: ignore[assignment]

        registry = er.async_get(hass)
        self.climate_entry = registry.async_get_or_create(
            "climate", "esphome", "heater-climate", suggested_object_id="plant_room_spacey"
        )
        registry.async_update_entity(CLIMATE, config_entry_id="esphome-entry")
        registry.async_get_or_create("sensor", "zha", "room-temp", suggested_object_id="plant_room_smart_temperature")
        registry.async_get_or_create("climate", "librevee", "stock-heater", suggested_object_id="space_heater")
        hass.states.async_set(CLIMATE, "heat_cool")
        hass.states.async_set(ROOM, "66.2", F)

        self.links = RoomSensorLinks(hass)
        await self.links.async_load()

    async def asyncTearDown(self) -> None:
        await self.hass.async_stop(force=True)
        self._tmp.cleanup()

    async def _settle(self) -> None:
        await self.hass.async_block_till_done()

    async def test_readings_are_sent_in_celsius_on_change_only(self) -> None:
        result = await self.links.async_set(CLIMATE, ROOM)
        await self._settle()
        self.assertEqual(result["sensor_entity_id"], ROOM)
        self.assertTrue(result["supported"])
        self.assertEqual(len(self.sent), 1)
        self.assertAlmostEqual(self.sent[0], 19.0, places=3)  # 66.2 °F

        self.hass.states.async_set(ROOM, "66.2", {**F, "battery": 90})  # attribute only
        await self._settle()
        self.assertEqual(len(self.sent), 1)

        self.hass.states.async_set(ROOM, "68.0", F)
        await self._settle()
        self.assertAlmostEqual(self.sent[-1], 20.0, places=3)

        self.hass.states.async_set(ROOM, STATE_UNAVAILABLE)
        await self._settle()
        self.assertTrue(math.isnan(self.sent[-1]))

    async def test_heater_reconnect_resends_the_reading(self) -> None:
        await self.links.async_set(CLIMATE, ROOM)
        await self._settle()
        self.hass.states.async_set(CLIMATE, STATE_UNAVAILABLE)
        await self._settle()
        self.assertEqual(len(self.sent), 1)
        self.hass.states.async_set(CLIMATE, "heat_cool")
        await self._settle()
        self.assertEqual(len(self.sent), 2)
        self.assertAlmostEqual(self.sent[-1], 19.0, places=3)

    async def test_clearing_returns_the_heater_to_its_own_sensor(self) -> None:
        await self.links.async_set(CLIMATE, ROOM)
        await self.links.async_set(CLIMATE, None)
        await self._settle()
        self.assertTrue(math.isnan(self.sent[-1]))
        self.assertIsNone(self.links.get(CLIMATE)["sensor_entity_id"])
        count = len(self.sent)
        self.hass.states.async_set(ROOM, "70.0", F)
        await self._settle()
        self.assertEqual(len(self.sent), count)

    async def test_only_esphome_heaters_with_the_action(self) -> None:
        stock = "climate.space_heater"
        self.assertEqual(self.links.get(stock)["reason"], REASON_NOT_ESPHOME)
        with self.assertRaises(HomeAssistantError):
            await self.links.async_set(stock, ROOM)

        self.hass.services.async_remove("esphome", ACTION)
        self.assertEqual(self.links.get(CLIMATE)["reason"], REASON_NO_ACTION)
        with self.assertRaises(HomeAssistantError):
            await self.links.async_set(CLIMATE, ROOM)

    async def test_link_survives_restart_and_rename(self) -> None:
        await self.links.async_set(CLIMATE, ROOM)
        await self._settle()
        registry = er.async_get(self.hass)
        registry.async_update_entity(ROOM, new_entity_id="sensor.plant_room_temperature")
        await self._settle()

        reloaded = RoomSensorLinks(self.hass)
        await reloaded.async_load()
        self.assertEqual(reloaded.get(CLIMATE)["sensor_entity_id"], "sensor.plant_room_temperature")

    async def test_link_loaded_during_startup_is_sent_once_started(self) -> None:
        await self.links.async_set(CLIMATE, ROOM)
        await self._settle()
        count = len(self.sent)
        self.hass.set_state(CoreState.starting)
        booting = RoomSensorLinks(self.hass)
        await booting.async_load()
        await self._settle()
        self.assertEqual(len(self.sent), count)  # nothing before Home Assistant has started

        self.hass.set_state(CoreState.running)
        self.hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await self._settle()
        self.assertEqual(len(self.sent), count + 1)
        self.assertAlmostEqual(self.sent[-1], 19.0, places=3)

    def test_unusable_readings_become_nan(self) -> None:
        def state(value: str, attrs: dict[str, Any]) -> Any:
            return SimpleNamespace(state=value, attributes=attrs)

        self.assertTrue(math.isnan(room_temperature_c(None)))
        self.assertTrue(math.isnan(room_temperature_c(state("abc", F))))
        self.assertTrue(math.isnan(room_temperature_c(state("21", {ATTR_UNIT_OF_MEASUREMENT: "%"}))))
        self.assertAlmostEqual(room_temperature_c(state("21.5", {ATTR_UNIT_OF_MEASUREMENT: "°C"})), 21.5)


if __name__ == "__main__":
    unittest.main()
