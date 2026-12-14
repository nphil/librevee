"""Binary sensor platform for Librevee H7131 ESPHome component."""

from __future__ import annotations

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import binary_sensor
from esphome.const import (
    DEVICE_CLASS_CONNECTIVITY,
    DEVICE_CLASS_PROBLEM,
    DEVICE_CLASS_RUNNING,
    ENTITY_CATEGORY_DIAGNOSTIC,
)

from . import CONF_LIBREVEE_H7131_ID, LibreveeH7131

DEPENDENCIES = ["librevee_h7131"]

CONF_MCU_CONNECTED = "mcu_connected"
CONF_APPLIANCE_RUNNING = "appliance_running"
CONF_DISPLAY_TEMPORARILY_AWAKE = "display_temporarily_awake"
CONF_OVERHEAT = "overheat"
CONF_TIP_OVER = "tip_over"
CONF_SENSOR_FAULT = "sensor_fault"
CONF_AUTO_SHUTDOWN_24H = "auto_shutdown_24h"
CONF_SAFETY_GUARD_FLAG = "safety_guard_flag"
CONF_CONTROL_INHIBITED = "control_inhibited"

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(CONF_LIBREVEE_H7131_ID): cv.use_id(LibreveeH7131),
        cv.Optional(CONF_MCU_CONNECTED): binary_sensor.binary_sensor_schema(
            device_class=DEVICE_CLASS_CONNECTIVITY,
            entity_category=ENTITY_CATEGORY_DIAGNOSTIC,
        ),
        cv.Optional(CONF_APPLIANCE_RUNNING): binary_sensor.binary_sensor_schema(
            device_class=DEVICE_CLASS_RUNNING,
        ),
        cv.Optional(CONF_DISPLAY_TEMPORARILY_AWAKE): binary_sensor.binary_sensor_schema(
            entity_category=ENTITY_CATEGORY_DIAGNOSTIC,
            icon="mdi:monitor-eye",
        ),
        cv.Optional(CONF_OVERHEAT): binary_sensor.binary_sensor_schema(
            device_class=DEVICE_CLASS_PROBLEM,
            icon="mdi:thermometer-alert",
        ),
        cv.Optional(CONF_TIP_OVER): binary_sensor.binary_sensor_schema(
            device_class=DEVICE_CLASS_PROBLEM,
            icon="mdi:angle-acute",
        ),
        cv.Optional(CONF_SENSOR_FAULT): binary_sensor.binary_sensor_schema(
            device_class=DEVICE_CLASS_PROBLEM,
            icon="mdi:thermometer-off",
        ),
        cv.Optional(CONF_AUTO_SHUTDOWN_24H): binary_sensor.binary_sensor_schema(
            device_class=DEVICE_CLASS_PROBLEM,
            icon="mdi:timer-alert-outline",
        ),
        cv.Optional(CONF_SAFETY_GUARD_FLAG): binary_sensor.binary_sensor_schema(
            device_class=DEVICE_CLASS_PROBLEM,
            entity_category=ENTITY_CATEGORY_DIAGNOSTIC,
            icon="mdi:shield-alert-outline",
        ),
        cv.Optional(CONF_CONTROL_INHIBITED): binary_sensor.binary_sensor_schema(
            device_class=DEVICE_CLASS_PROBLEM,
            icon="mdi:shield-lock-outline",
        ),
    }
)


async def to_code(config):
    parent = await cg.get_variable(config[CONF_LIBREVEE_H7131_ID])

    mapping = (
        (CONF_MCU_CONNECTED, "set_mcu_connected_binary_sensor"),
        (CONF_APPLIANCE_RUNNING, "set_appliance_running_binary_sensor"),
        (CONF_DISPLAY_TEMPORARILY_AWAKE, "set_display_temporarily_awake_binary_sensor"),
        (CONF_OVERHEAT, "set_overheat_binary_sensor"),
        (CONF_TIP_OVER, "set_tip_over_binary_sensor"),
        (CONF_SENSOR_FAULT, "set_sensor_fault_binary_sensor"),
        (CONF_AUTO_SHUTDOWN_24H, "set_auto_shutdown_24h_binary_sensor"),
        (CONF_SAFETY_GUARD_FLAG, "set_safety_guard_flag_binary_sensor"),
        (CONF_CONTROL_INHIBITED, "set_control_inhibited_binary_sensor"),
    )

    for key, setter in mapping:
        if key in config:
            var = await binary_sensor.new_binary_sensor(config[key])
            cg.add(getattr(parent, setter)(var))
