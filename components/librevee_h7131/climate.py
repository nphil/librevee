"""Climate platform for Librevee H7131 ESPHome component."""

from __future__ import annotations

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import climate, sensor
from esphome.const import CONF_ID

from . import CONF_LIBREVEE_H7131_ID, LibreveeH7131, librevee_h7131_ns

DEPENDENCIES = ["librevee_h7131"]

CONF_EXTERNAL_TEMPERATURE_SENSOR = "external_temperature_sensor"

LibreveeH7131Climate = librevee_h7131_ns.class_(
    "LibreveeH7131Climate", climate.Climate, cg.Component
)

CONFIG_SCHEMA = (
    climate.climate_schema(LibreveeH7131Climate)
    .extend(
        {
            cv.GenerateID(CONF_LIBREVEE_H7131_ID): cv.use_id(LibreveeH7131),
            cv.Optional(CONF_EXTERNAL_TEMPERATURE_SENSOR): cv.use_id(sensor.Sensor),
        }
    )
    .extend(cv.COMPONENT_SCHEMA)
)


async def to_code(config):
    parent = await cg.get_variable(config[CONF_LIBREVEE_H7131_ID])
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    await climate.register_climate(var, config)
    cg.add(var.set_parent(parent))
    cg.add(parent.set_climate(var))

    if CONF_EXTERNAL_TEMPERATURE_SENSOR in config:
        ext_sensor = await cg.get_variable(config[CONF_EXTERNAL_TEMPERATURE_SENSOR])
        cg.add(var.set_external_temperature_sensor(ext_sensor))
