"""Binary sensor platform for the Librevee H6072 lamp component."""

from __future__ import annotations

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import binary_sensor
from esphome.const import DEVICE_CLASS_CONNECTIVITY, ENTITY_CATEGORY_DIAGNOSTIC

from . import CONF_LIBREVEE_LAMP_ID, LibreveeLamp

DEPENDENCIES = ["librevee_lamp"]

CONF_CONTROLLER_LINK_OK = "controller_link_ok"

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(CONF_LIBREVEE_LAMP_ID): cv.use_id(LibreveeLamp),
        cv.Optional(CONF_CONTROLLER_LINK_OK): binary_sensor.binary_sensor_schema(
            device_class=DEVICE_CLASS_CONNECTIVITY,
            entity_category=ENTITY_CATEGORY_DIAGNOSTIC,
            icon="mdi:lan-connect",
        ),
    }
)


async def to_code(config):
    parent = await cg.get_variable(config[CONF_LIBREVEE_LAMP_ID])
    if CONF_CONTROLLER_LINK_OK in config:
        var = await binary_sensor.new_binary_sensor(config[CONF_CONTROLLER_LINK_OK])
        cg.add(parent.set_link_ok_binary_sensor(var))
