"""Sensor platform for the Librevee lamp component: microphone level from a patched controller."""

from __future__ import annotations

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import sensor
from esphome.const import ENTITY_CATEGORY_NONE, STATE_CLASS_MEASUREMENT

from . import CONF_LIBREVEE_LAMP_ID, LibreveeLamp, require_options

DEPENDENCIES = ["librevee_lamp"]

CONF_MICROPHONE_LEVEL = "microphone_level"
CONF_MICROPHONE_PEAK = "microphone_peak"


def _schema(icon):
    # Raw controller units 0..255 (the scale on real music is not verified, see docs).
    return sensor.sensor_schema(
        icon=icon,
        accuracy_decimals=0,
        state_class=STATE_CLASS_MEASUREMENT,
        entity_category=ENTITY_CATEGORY_NONE,
    )


CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(CONF_LIBREVEE_LAMP_ID): cv.use_id(LibreveeLamp),
        cv.Optional(CONF_MICROPHONE_LEVEL): _schema("mdi:microphone"),
        cv.Optional(CONF_MICROPHONE_PEAK): _schema("mdi:microphone-variant"),
    }
)


def _final_validate(config):
    require_options(config, patched=(CONF_MICROPHONE_LEVEL, CONF_MICROPHONE_PEAK))
    return config


FINAL_VALIDATE_SCHEMA = _final_validate


async def to_code(config):
    parent = await cg.get_variable(config[CONF_LIBREVEE_LAMP_ID])
    for key, setter in (
        (CONF_MICROPHONE_LEVEL, "set_microphone_level_sensor"),
        (CONF_MICROPHONE_PEAK, "set_microphone_peak_sensor"),
    ):
        if key in config:
            var = await sensor.new_sensor(config[key])
            cg.add(getattr(parent, setter)(var))
