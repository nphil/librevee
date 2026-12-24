"""Address-clash guard and mDNS keeper for Realtek LibreTiny devices (see ip_guard.h)."""

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import text_sensor
from esphome.const import CONF_ID, ENTITY_CATEGORY_DIAGNOSTIC, Platform

DEPENDENCIES = ["wifi"]
AUTO_LOAD = ["text_sensor"]

ip_guard_ns = cg.esphome_ns.namespace("librevee_ip_guard")
IpGuard = ip_guard_ns.class_("IpGuard", cg.Component)

CONF_STATUS = "status"

CONFIG_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(IpGuard),
            cv.Optional(CONF_STATUS): text_sensor.text_sensor_schema(
                entity_category=ENTITY_CATEGORY_DIAGNOSTIC, icon="mdi:lan-check"
            ),
        }
    ).extend(cv.COMPONENT_SCHEMA),
    cv.only_on([Platform.RTL87XX]),
)


async def to_code(config):
    # The SDK's blocking DHCP wait is bounded by wrapping it (ip_guard.cpp).
    cg.add_build_flag("-Wl,--wrap=LwIP_DHCP")
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    if status := config.get(CONF_STATUS):
        cg.add(var.set_status_sensor(await text_sensor.new_text_sensor(status)))
