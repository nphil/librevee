"""Switch platform for Librevee H7131 ESPHome component."""

from __future__ import annotations

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import switch
from esphome.const import ENTITY_CATEGORY_CONFIG

from . import CONF_LIBREVEE_H7131_ID, LibreveeH7131, librevee_h7131_ns

DEPENDENCIES = ["librevee_h7131"]

CONF_CHILD_LOCK = "child_lock"
CONF_DISPLAY_SLEEP = "display_sleep"
CONF_OSCILLATION = "oscillation"

LibreveeH7131Switch = librevee_h7131_ns.class_(
    "LibreveeH7131Switch", switch.Switch, cg.Component
)
SwitchKind = librevee_h7131_ns.enum("SwitchKind")

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(CONF_LIBREVEE_H7131_ID): cv.use_id(LibreveeH7131),
        cv.Optional(CONF_CHILD_LOCK): switch.switch_schema(
            LibreveeH7131Switch,
            icon="mdi:lock",
            entity_category=ENTITY_CATEGORY_CONFIG,
        ),
        cv.Optional(CONF_DISPLAY_SLEEP): switch.switch_schema(
            LibreveeH7131Switch,
            icon="mdi:sleep",
            entity_category=ENTITY_CATEGORY_CONFIG,
        ),
        cv.Optional(CONF_OSCILLATION): switch.switch_schema(
            LibreveeH7131Switch,
            icon="mdi:oscillate",
        ),
    }
)


async def to_code(config):
    parent = await cg.get_variable(config[CONF_LIBREVEE_H7131_ID])

    if CONF_CHILD_LOCK in config:
        var = await switch.new_switch(config[CONF_CHILD_LOCK])
        await cg.register_component(var, config[CONF_CHILD_LOCK])
        cg.add(var.set_parent(parent))
        cg.add(var.set_kind(SwitchKind.SWITCH_CHILD_LOCK))
        cg.add(parent.set_child_lock_switch(var))

    if CONF_DISPLAY_SLEEP in config:
        var = await switch.new_switch(config[CONF_DISPLAY_SLEEP])
        await cg.register_component(var, config[CONF_DISPLAY_SLEEP])
        cg.add(var.set_parent(parent))
        cg.add(var.set_kind(SwitchKind.SWITCH_DISPLAY_SLEEP))
        cg.add(parent.set_display_sleep_switch(var))

    if CONF_OSCILLATION in config:
        var = await switch.new_switch(config[CONF_OSCILLATION])
        await cg.register_component(var, config[CONF_OSCILLATION])
        cg.add(var.set_parent(parent))
        cg.add(var.set_kind(SwitchKind.SWITCH_OSCILLATION))
        cg.add(parent.set_oscillation_switch(var))
