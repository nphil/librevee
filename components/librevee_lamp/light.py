"""Native ESPHome light platform for standalone Librevee lamp users (RGB + colour temperature)."""

from __future__ import annotations

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import light
from esphome.const import CONF_OUTPUT_ID

from . import CONF_LIBREVEE_LAMP_ID, LibreveeLamp, librevee_lamp_ns

DEPENDENCIES = ["librevee_lamp"]

LampLightOutput = librevee_lamp_ns.class_(
    "LampLightOutput", light.LightOutput, cg.Parented.template(LibreveeLamp)
)

CONFIG_SCHEMA = light.LIGHT_SCHEMA.extend(
    {
        cv.GenerateID(CONF_OUTPUT_ID): cv.declare_id(LampLightOutput),
        cv.GenerateID(CONF_LIBREVEE_LAMP_ID): cv.use_id(LibreveeLamp),
    }
)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_OUTPUT_ID])
    await cg.register_parented(var, config[CONF_LIBREVEE_LAMP_ID])
    await light.register_light(var, config)
