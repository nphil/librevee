"""Number platform for Librevee H7131 ESPHome component."""

from __future__ import annotations

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import number
from esphome.const import UNIT_MINUTE

from . import CONF_LIBREVEE_H7131_ID, LibreveeH7131, librevee_h7131_ns

DEPENDENCIES = ["librevee_h7131"]

CONF_SHUTDOWN_TIMER = "shutdown_timer"

LibreveeH7131ShutdownTimerNumber = librevee_h7131_ns.class_(
    "LibreveeH7131ShutdownTimerNumber", number.Number, cg.Component
)

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(CONF_LIBREVEE_H7131_ID): cv.use_id(LibreveeH7131),
        cv.Optional(CONF_SHUTDOWN_TIMER): number.number_schema(
            LibreveeH7131ShutdownTimerNumber,
            unit_of_measurement=UNIT_MINUTE,
            icon="mdi:timer-outline",
        ),
    }
)


async def to_code(config):
    parent = await cg.get_variable(config[CONF_LIBREVEE_H7131_ID])

    if CONF_SHUTDOWN_TIMER in config:
        var = await number.new_number(
            config[CONF_SHUTDOWN_TIMER],
            min_value=0,
            max_value=1440,
            step=1,
        )
        await cg.register_component(var, config[CONF_SHUTDOWN_TIMER])
        cg.add(var.set_parent(parent))
        cg.add(parent.set_shutdown_timer_number(var))
