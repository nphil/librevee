"""Switch platform for the Librevee lamp component: H60B0 zones and the patched controller's microphone."""

from __future__ import annotations

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import switch

from . import CONF_LIBREVEE_LAMP_ID, LibreveeLamp, librevee_lamp_ns, require_options

DEPENDENCIES = ["librevee_lamp"]

CONF_ZONE_RIPPLE = "zone_ripple"
CONF_ZONE_SIDE = "zone_side"
CONF_ZONE_BOTTOM = "zone_bottom"
CONF_MICROPHONE = "microphone"
CONF_GRADIENT = "gradient"

ZoneSwitch = librevee_lamp_ns.class_("ZoneSwitch", switch.Switch, cg.Parented.template(LibreveeLamp))
MicrophoneSwitch = librevee_lamp_ns.class_(
    "MicrophoneSwitch", switch.Switch, cg.Parented.template(LibreveeLamp)
)
GradientSwitch = librevee_lamp_ns.class_(
    "GradientSwitch", switch.Switch, cg.Parented.template(LibreveeLamp)
)

# Zone ids of `33 30 zone on`, the same ids the Librevee integration uses.
ZONES = ((CONF_ZONE_RIPPLE, 1, "mdi:circle-double"), (CONF_ZONE_SIDE, 2, "mdi:circle-outline"), (CONF_ZONE_BOTTOM, 3, "mdi:arrow-down-circle-outline"))

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(CONF_LIBREVEE_LAMP_ID): cv.use_id(LibreveeLamp),
        **{
            cv.Optional(key): switch.switch_schema(ZoneSwitch, icon=icon, default_restore_mode="DISABLED")
            for key, _, icon in ZONES
        },
        cv.Optional(CONF_MICROPHONE): switch.switch_schema(
            MicrophoneSwitch, icon="mdi:microphone", default_restore_mode="DISABLED"
        ),
        cv.Optional(CONF_GRADIENT): switch.switch_schema(
            GradientSwitch, icon="mdi:gradient-horizontal", default_restore_mode="DISABLED"
        ),
    }
)


def _final_validate(config):
    require_options(config, zones=(CONF_ZONE_RIPPLE, CONF_ZONE_SIDE, CONF_ZONE_BOTTOM), patched=(CONF_MICROPHONE,))
    return config


FINAL_VALIDATE_SCHEMA = _final_validate


async def to_code(config):
    parent = await cg.get_variable(config[CONF_LIBREVEE_LAMP_ID])
    for key, zone, _ in ZONES:
        if key in config:
            var = await switch.new_switch(config[key])
            await cg.register_parented(var, config[CONF_LIBREVEE_LAMP_ID])
            cg.add(var.set_zone(zone))
            cg.add(parent.set_zone_switch(zone, var))
    if CONF_MICROPHONE in config:
        var = await switch.new_switch(config[CONF_MICROPHONE])
        await cg.register_parented(var, config[CONF_LIBREVEE_LAMP_ID])
        cg.add(parent.set_microphone_switch(var))
    if CONF_GRADIENT in config:
        var = await switch.new_switch(config[CONF_GRADIENT])
        await cg.register_parented(var, config[CONF_LIBREVEE_LAMP_ID])
        cg.add(parent.set_gradient_switch(var))
