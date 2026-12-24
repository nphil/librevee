"""Librevee ESPHome external component for the Govee H7131 Space Heater."""

from __future__ import annotations

import re

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import light, socket, uart
from esphome.const import CONF_COLOR, CONF_EFFECT, CONF_ID, CONF_PORT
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
    "button",
    "socket",
    "sha256",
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
CONF_NIGHT_LIGHT_ID = "night_light_id"
CONF_LIGHT_BUTTON_LOOKS = "light_button_looks"
CONF_DDP = "ddp"
CONF_DDP_PORT = "ddp_port"
CONF_DDP_LEASE = "ddp_lease"
CONF_FLASH_BACKUP = "flash_backup"
CONF_TOKEN = "token"
CONF_WINDOW = "window"

librevee_h7131_ns = cg.esphome_ns.namespace("librevee_h7131")
LibreveeH7131 = librevee_h7131_ns.class_("LibreveeH7131", cg.Component, uart.UARTDevice)

AutoResponseProfile = librevee_h7131_ns.enum("AutoResponseProfile")
AUTO_RESPONSE_PROFILES = {
    "gentle": AutoResponseProfile.AUTO_PROFILE_GENTLE,
    "balanced": AutoResponseProfile.AUTO_PROFILE_BALANCED,
    "fast": AutoResponseProfile.AUTO_PROFILE_FAST,
}

_TOKEN_RE = re.compile(r"[A-Za-z0-9_~.-]{8,64}")


def _validate_token(value):
    value = cv.string_strict(value)
    if _TOKEN_RE.fullmatch(value) is None:
        raise cv.Invalid("token must be 8 to 64 URL-safe characters (A-Z, a-z, 0-9, _, -, ., ~)")
    return value


FLASH_BACKUP_SCHEMA = cv.Schema(
    {
        cv.Required(CONF_TOKEN): _validate_token,
        cv.Optional(CONF_PORT, default=8099): cv.port,
        cv.Optional(CONF_WINDOW, default="10min"): cv.All(
            cv.positive_time_period_milliseconds,
            cv.Range(min=TimePeriod(minutes=1), max=TimePeriod(minutes=30)),
        ),
    }
)


def _validate_color(value):
    value = cv.string_strict(value)
    if re.fullmatch(r"#[0-9A-Fa-f]{6}", value) is None or int(value[1:], 16) == 0:
        raise cv.Invalid('color must look like "#FF9329" (and not be black)')
    return int(value[1:], 16)


LIGHT_LOOK_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.Optional(CONF_COLOR): _validate_color,
            cv.Optional(CONF_EFFECT): cv.string_strict,
        }
    ),
    cv.has_at_least_one_key(CONF_COLOR, CONF_EFFECT),
)


def _check_options(config):
    for key, used in ((CONF_DDP, config[CONF_DDP]), (CONF_LIGHT_BUTTON_LOOKS, config.get(CONF_LIGHT_BUTTON_LOOKS))):
        if used and CONF_NIGHT_LIGHT_ID not in config:
            raise cv.Invalid(f"{key} requires {CONF_NIGHT_LIGHT_ID} to be configured")
    return config


def _consume_sockets(config):
    if config[CONF_DDP]:
        socket.consume_sockets(1, "librevee_h7131_ddp", socket.SocketType.UDP)(config)
    if CONF_FLASH_BACKUP in config:
        socket.consume_sockets(1, "librevee_h7131_backup", socket.SocketType.TCP_LISTEN)(config)
        socket.consume_sockets(1, "librevee_h7131_backup_client", socket.SocketType.TCP)(config)
    return config


CONFIG_SCHEMA = cv.All(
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
            cv.Optional(CONF_NIGHT_LIGHT_ID): cv.use_id(light.LightState),
            # Gives the heater's light button its functions; see esphome/librevee-h7131.yaml.
            cv.Optional(CONF_LIGHT_BUTTON_LOOKS): cv.ensure_list(LIGHT_LOOK_SCHEMA),
            cv.Optional(CONF_DDP, default=False): cv.boolean,
            cv.Optional(CONF_DDP_PORT, default=4048): cv.port,
            cv.Optional(CONF_DDP_LEASE, default="2500ms"): cv.All(
                cv.positive_time_period_milliseconds,
                cv.Range(min=TimePeriod(milliseconds=250), max=TimePeriod(seconds=30)),
            ),
            cv.Optional(CONF_FLASH_BACKUP): FLASH_BACKUP_SCHEMA,
        }
    )
    .extend(cv.COMPONENT_SCHEMA)
    .extend(uart.UART_DEVICE_SCHEMA),
    _check_options,
    _consume_sockets,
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

    if CONF_NIGHT_LIGHT_ID in config:
        nl = await cg.get_variable(config[CONF_NIGHT_LIGHT_ID])
        cg.add(var.set_night_light(nl))
    for look in config.get(CONF_LIGHT_BUTTON_LOOKS, []):
        cg.add(var.add_light_button_look(look.get(CONF_COLOR, 0), look.get(CONF_EFFECT, cg.nullptr)))

    cg.add(var.set_ddp_enabled(config[CONF_DDP]))
    cg.add(var.set_ddp_port(config[CONF_DDP_PORT]))
    cg.add(var.set_ddp_lease_ms(config[CONF_DDP_LEASE]))

    if CONF_FLASH_BACKUP in config:
        fb = config[CONF_FLASH_BACKUP]
        cg.add_define("USE_LIBREVEE_H7131_FLASH_BACKUP")
        cg.add(var.configure_flash_backup(fb[CONF_TOKEN], fb[CONF_PORT], fb[CONF_WINDOW]))
