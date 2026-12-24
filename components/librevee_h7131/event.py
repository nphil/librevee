"""Event platform for Librevee H7131 ESPHome component."""

from __future__ import annotations

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import event

from . import CONF_LIBREVEE_H7131_ID, LibreveeH7131, librevee_h7131_ns

DEPENDENCIES = ["librevee_h7131"]

CONF_PANEL_INTERACTION = "panel_interaction"
CONF_LIGHT_BUTTON = "light_button"

LibreveeH7131Event = librevee_h7131_ns.class_(
    "LibreveeH7131Event", event.Event, cg.Component
)

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(CONF_LIBREVEE_H7131_ID): cv.use_id(LibreveeH7131),
        cv.Optional(CONF_PANEL_INTERACTION): event.event_schema(
            LibreveeH7131Event,
            device_class="button",
            icon="mdi:gesture-tap-button",
        ),
        cv.Optional(CONF_LIGHT_BUTTON): event.event_schema(
            LibreveeH7131Event,
            device_class="button",
            icon="mdi:lightbulb-outline",
        ),
    }
)


async def to_code(config):
    parent = await cg.get_variable(config[CONF_LIBREVEE_H7131_ID])

    if CONF_PANEL_INTERACTION in config:
        var = await event.new_event(config[CONF_PANEL_INTERACTION], event_types=["pressed"])
        await cg.register_component(var, config[CONF_PANEL_INTERACTION])
        cg.add(parent.set_panel_interaction_event(var))

    if CONF_LIGHT_BUTTON in config:
        var = await event.new_event(
            config[CONF_LIGHT_BUTTON], event_types=["pressed", "double_pressed", "triple_pressed"]
        )
        await cg.register_component(var, config[CONF_LIGHT_BUTTON])
        cg.add(parent.set_light_button_event(var))
