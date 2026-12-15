"""Librevee ESPHome external component for the Govee H6072 "Lyra" floor lamp's Wi-Fi module.

Runs on the RTL8720CF (LibreTiny) and talks to the lamp controller over the UART frame
documented in docs/devices/h6072-wifi.md. Stage 1 (default) listens and answers only what the
stock firmware answers. Stage 2 (`lan_api: true`) adds the Govee LAN UDP API so the Librevee
Home Assistant integration works against this firmware unchanged.
"""

from __future__ import annotations

import re

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import socket, time as time_, uart
from esphome.const import CONF_ID, CONF_PORT, CONF_TIME_ID
from esphome.core import TimePeriod

CODEOWNERS = ["@nphil"]
DEPENDENCIES = ["uart", "network"]
AUTO_LOAD = ["socket", "sha256", "binary_sensor", "text_sensor", "button"]
MULTI_CONF = False

CONF_LIBREVEE_LAMP_ID = "librevee_lamp_id"
CONF_BOOT_HANDSHAKE = "boot_handshake"
CONF_ANSWER_REQUESTS = "answer_requests"
CONF_LINK_TIMEOUT = "link_timeout"
CONF_STATE_POLL_INTERVAL = "state_poll_interval"
CONF_EXPECTED_SKU = "expected_sku"
CONF_WIFI_VERSION_HARD = "wifi_version_hard"
CONF_WIFI_VERSION_SOFT = "wifi_version_soft"
CONF_LOG_PAYLOADS = "log_payloads"
CONF_LAN_API = "lan_api"
CONF_RAZER_IDLE_TIMEOUT = "razer_idle_timeout"
CONF_FLASH_BACKUP = "flash_backup"
CONF_WINDOW = "window"
CONF_TOKEN = "token"

librevee_lamp_ns = cg.esphome_ns.namespace("librevee_lamp")
LibreveeLamp = librevee_lamp_ns.class_("LibreveeLamp", cg.Component, uart.UARTDevice)

def _match(pattern: str, msg: str):
    compiled = re.compile(pattern)

    def validator(value):
        value = cv.string_strict(value)
        if compiled.fullmatch(value) is None:
            raise cv.Invalid(msg)
        return value

    return validator


_VERSION = _match(r"[0-9]\.[0-9]{2}\.[0-9]{2}", "use the 7-character form 1.02.00")

FLASH_BACKUP_SCHEMA = cv.Schema(
    {
        # The token is part of the download URL, so it is limited to URL-safe characters.
        cv.Required(CONF_TOKEN): _match(
            r"[A-Za-z0-9_-]{16,64}", "16 to 64 characters of A-Z a-z 0-9 _ -"
        ),
        cv.Optional(CONF_PORT, default=8099): cv.port,
        cv.Optional(CONF_WINDOW, default="10min"): cv.All(
            cv.positive_time_period_milliseconds,
            cv.Range(min=TimePeriod(minutes=1), max=TimePeriod(minutes=60)),
        ),
    }
)


def _poll_interval(value):
    if value.total_milliseconds == 0:
        return value
    return cv.Range(min=TimePeriod(seconds=5), max=TimePeriod(hours=1))(value)


def _consume_sockets(config):
    if config[CONF_LAN_API]:
        socket.consume_sockets(2, "librevee_lamp", socket.SocketType.UDP)(config)
    if CONF_FLASH_BACKUP in config:
        socket.consume_sockets(1, "librevee_lamp_backup", socket.SocketType.TCP_LISTEN)(config)
        socket.consume_sockets(1, "librevee_lamp_backup_client", socket.SocketType.TCP)(config)
    return config


def _check_options(config):
    if config[CONF_LAN_API] and not config[CONF_BOOT_HANDSHAKE]:
        raise cv.Invalid(
            f"{CONF_LAN_API} needs {CONF_BOOT_HANDSHAKE}: the controller identity and state "
            "are read through it before any write is accepted"
        )
    return config


CONFIG_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(LibreveeLamp),
            # false: send nothing at boot (fully passive together with answer_requests: false).
            cv.Optional(CONF_BOOT_HANDSHAKE, default=True): cv.boolean,
            # Answer the controller's own requests (ping, versions, link state, clock, service).
            cv.Optional(CONF_ANSWER_REQUESTS, default=True): cv.boolean,
            # Link is "lost" when a read we sent stays unanswered this long.
            cv.Optional(CONF_LINK_TIMEOUT, default="30s"): cv.All(
                cv.positive_time_period_milliseconds,
                cv.Range(min=TimePeriod(seconds=5), max=TimePeriod(minutes=10)),
            ),
            # 0s = never poll after boot (read only on boot). Needed when the controller does
            # not push its state on local changes (open question, see docs).
            cv.Optional(CONF_STATE_POLL_INTERVAL, default="0s"): cv.All(
                cv.positive_time_period_milliseconds, _poll_interval
            ),
            cv.Optional(CONF_EXPECTED_SKU, default="H6072"): _match(
                r"[A-Za-z0-9]{1,8}", "1 to 8 letters or digits"
            ),
            # What the controller and LAN scans are told about this Wi-Fi software.
            cv.Optional(CONF_WIFI_VERSION_HARD, default="1.02.00"): _VERSION,
            cv.Optional(CONF_WIFI_VERSION_SOFT, default="9.00.01"): _VERSION,
            # Private: logs up to 48 payload bytes of every frame at INFO. For bench captures only.
            cv.Optional(CONF_LOG_PAYLOADS, default=False): cv.boolean,
            # Stage 2. Off by default.
            cv.Optional(CONF_LAN_API, default=False): cv.boolean,
            cv.Optional(CONF_RAZER_IDLE_TIMEOUT, default="10s"): cv.All(
                cv.positive_time_period_milliseconds,
                cv.Range(min=TimePeriod(seconds=2), max=TimePeriod(minutes=2)),
            ),
            cv.Optional(CONF_TIME_ID): cv.use_id(time_.RealTimeClock),
            cv.Optional(CONF_FLASH_BACKUP): FLASH_BACKUP_SCHEMA,
        }
    )
    .extend(cv.COMPONENT_SCHEMA)
    .extend(uart.UART_DEVICE_SCHEMA),
    _check_options,
    _consume_sockets,
)

FINAL_VALIDATE_SCHEMA = uart.final_validate_device_schema(
    "librevee_lamp",
    baud_rate=115200,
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

    cg.add(var.set_boot_handshake(config[CONF_BOOT_HANDSHAKE]))
    cg.add(var.set_answer_requests(config[CONF_ANSWER_REQUESTS]))
    cg.add(var.set_link_timeout_ms(config[CONF_LINK_TIMEOUT]))
    cg.add(var.set_state_poll_ms(config[CONF_STATE_POLL_INTERVAL]))
    cg.add(var.set_expected_sku(config[CONF_EXPECTED_SKU]))
    cg.add(var.set_wifi_versions(config[CONF_WIFI_VERSION_HARD], config[CONF_WIFI_VERSION_SOFT]))
    cg.add(var.set_log_payloads(config[CONF_LOG_PAYLOADS]))
    cg.add(var.set_lan_api(config[CONF_LAN_API]))
    cg.add(var.set_razer_lease_ms(config[CONF_RAZER_IDLE_TIMEOUT]))

    if CONF_TIME_ID in config:
        clock = await cg.get_variable(config[CONF_TIME_ID])
        cg.add(var.set_time(clock))

    if CONF_FLASH_BACKUP in config:
        fb = config[CONF_FLASH_BACKUP]
        cg.add(var.set_flash_backup(fb[CONF_TOKEN], fb[CONF_PORT], fb[CONF_WINDOW]))
