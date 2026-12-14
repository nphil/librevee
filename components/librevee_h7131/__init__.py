"""Librevee ESPHome external component for the Govee H7131 Space Heater."""

from __future__ import annotations

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import uart
from esphome.const import CONF_ID
from esphome.core import TimePeriod

CODEOWNERS = ["@nphil"]
DEPENDENCIES = ["uart"]
AUTO_LOAD = [
    "climate",
    "switch",
    "number",
    "sensor",
    "binary_sensor",
    "text_sensor",
    "event",
]
MULTI_CONF = False

CONF_LIBREVEE_H7131_ID = "librevee_h7131_id"
CONF_STATUS_INTERVAL = "status_interval"
CONF_HEARTBEAT_INTERVAL = "heartbeat_interval"
CONF_WIFI_LED = "wifi_led"
CONF_TX_SPACING = "tx_spacing"
CONF_AUTO_RESPONSE_PROFILE = "auto_response_profile"
CONF_AUTO_HYSTERESIS = "auto_hysteresis"
CONF_AUTO_STAGE_HOLD = "auto_stage_hold"

librevee_h7131_ns = cg.esphome_ns.namespace("librevee_h7131")
LibreveeH7131 = librevee_h7131_ns.class_("LibreveeH7131", cg.Component, uart.UARTDevice)

AutoResponseProfile = librevee_h7131_ns.enum("AutoResponseProfile")
AUTO_RESPONSE_PROFILES = {
    "gentle": AutoResponseProfile.AUTO_PROFILE_GENTLE,
    "balanced": AutoResponseProfile.AUTO_PROFILE_BALANCED,
    "fast": AutoResponseProfile.AUTO_PROFILE_FAST,
}

CONFIG_SCHEMA = (
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(LibreveeH7131),
            # Faults and the room temperature are only as fresh as this poll.
            cv.Optional(CONF_STATUS_INTERVAL, default="5s"): cv.All(
                cv.positive_time_period_milliseconds,
                cv.Range(min=TimePeriod(seconds=1), max=TimePeriod(seconds=30)),
            ),
            cv.Optional(CONF_HEARTBEAT_INTERVAL, default="1s"): cv.positive_time_period_milliseconds,
            cv.Optional(CONF_WIFI_LED, default=True): cv.boolean,
            cv.Optional(CONF_TX_SPACING, default="150ms"): cv.All(
                cv.positive_time_period_milliseconds,
                # Kept short so the confirmation polls for OFF and mode changes are answered
                # before a repeat is due, and safety frames never starve the periodic polls.
                cv.Range(min=TimePeriod(milliseconds=150), max=TimePeriod(milliseconds=300)),
            ),
            cv.Optional(CONF_AUTO_RESPONSE_PROFILE, default="balanced"): cv.enum(
                AUTO_RESPONSE_PROFILES, lower=True
            ),
            cv.Optional(CONF_AUTO_HYSTERESIS, default=0.5): cv.float_range(min=0.1, max=3.0),
            cv.Optional(CONF_AUTO_STAGE_HOLD, default="30s"): cv.positive_time_period_milliseconds,
        }
    )
    .extend(cv.COMPONENT_SCHEMA)
    .extend(uart.UART_DEVICE_SCHEMA)
)

FINAL_VALIDATE_SCHEMA = uart.final_validate_device_schema(
    "librevee_h7131",
    baud_rate=9600,
    require_tx=True,
    require_rx=True,
    data_bits=8,
    parity="NONE",
    stop_bits=1,
)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    await uart.register_uart_device(var, config)

    cg.add(var.set_status_interval_ms(config[CONF_STATUS_INTERVAL]))
    cg.add(var.set_heartbeat_interval_ms(config[CONF_HEARTBEAT_INTERVAL]))
    cg.add(var.set_wifi_led_sync(config[CONF_WIFI_LED]))
    cg.add(var.set_tx_spacing_ms(config[CONF_TX_SPACING]))
    cg.add(var.set_auto_response_profile(config[CONF_AUTO_RESPONSE_PROFILE]))
    cg.add(var.set_auto_hysteresis_c(config[CONF_AUTO_HYSTERESIS]))
    cg.add(var.set_auto_stage_hold_ms(config[CONF_AUTO_STAGE_HOLD]))
