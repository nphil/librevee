"""Sensor platform for Librevee H7131 ESPHome component."""

from __future__ import annotations

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import sensor
from esphome.const import (
    CONF_TEMPERATURE,
    DEVICE_CLASS_TEMPERATURE,
    ENTITY_CATEGORY_DIAGNOSTIC,
    STATE_CLASS_MEASUREMENT,
    UNIT_CELSIUS,
    UNIT_MINUTE,
)

from . import CONF_LIBREVEE_H7131_ID, LibreveeH7131

DEPENDENCIES = ["librevee_h7131"]

CONF_CUTOFF_REMAINING = "cutoff_remaining"
CONF_WARNINGS_RAW = "warnings_raw"

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(CONF_LIBREVEE_H7131_ID): cv.use_id(LibreveeH7131),
        cv.Optional(CONF_TEMPERATURE): sensor.sensor_schema(
            unit_of_measurement=UNIT_CELSIUS,
            accuracy_decimals=1,
            device_class=DEVICE_CLASS_TEMPERATURE,
            state_class=STATE_CLASS_MEASUREMENT,
        ),
        cv.Optional(CONF_CUTOFF_REMAINING): sensor.sensor_schema(
            unit_of_measurement=UNIT_MINUTE,
            accuracy_decimals=0,
            icon="mdi:timer-sand",
            entity_category=ENTITY_CATEGORY_DIAGNOSTIC,
        ),
        cv.Optional(CONF_WARNINGS_RAW): sensor.sensor_schema(
            accuracy_decimals=0,
            icon="mdi:alert-octagram-outline",
            entity_category=ENTITY_CATEGORY_DIAGNOSTIC,
        ),
    }
)


async def to_code(config):
    parent = await cg.get_variable(config[CONF_LIBREVEE_H7131_ID])

    if CONF_TEMPERATURE in config:
        var = await sensor.new_sensor(config[CONF_TEMPERATURE])
        cg.add(parent.set_temperature_sensor(var))

    if CONF_CUTOFF_REMAINING in config:
        var = await sensor.new_sensor(config[CONF_CUTOFF_REMAINING])
        cg.add(parent.set_cutoff_remaining_sensor(var))

    if CONF_WARNINGS_RAW in config:
        var = await sensor.new_sensor(config[CONF_WARNINGS_RAW])
        cg.add(parent.set_warnings_raw_sensor(var))
