"""Night light output for the H7131, with the stock firmware's limits (see night_light_duty)."""

from __future__ import annotations

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import light, output
from esphome.const import CONF_BLUE, CONF_GREEN, CONF_OUTPUT_ID, CONF_RED

from . import librevee_h7131_ns

DEPENDENCIES = ["librevee_h7131"]

LibreveeH7131NightLight = librevee_h7131_ns.class_("LibreveeH7131NightLight", light.LightOutput)

CONFIG_SCHEMA = light.RGB_LIGHT_SCHEMA.extend(
    {
        cv.GenerateID(CONF_OUTPUT_ID): cv.declare_id(LibreveeH7131NightLight),
        cv.Required(CONF_RED): cv.use_id(output.FloatOutput),
        cv.Required(CONF_GREEN): cv.use_id(output.FloatOutput),
        cv.Required(CONF_BLUE): cv.use_id(output.FloatOutput),
    }
)


async def to_code(config):
    cg.add_define("USE_LIBREVEE_H7131_NIGHT_LIGHT")
    var = cg.new_Pvariable(config[CONF_OUTPUT_ID])
    await light.register_light(var, config)
    for key, setter in ((CONF_RED, var.set_red), (CONF_GREEN, var.set_green), (CONF_BLUE, var.set_blue)):
        cg.add(setter(await cg.get_variable(config[key])))
