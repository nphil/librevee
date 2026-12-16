"""Librevee ESPHome external component for the Govee H6072 "Lyra" floor lamp and the H60B0 uplighter.

Runs on the lamp's Wi-Fi chip (RTL8720CF / RTL8720CM, LibreTiny) and talks to the lamp controller
over the UART frame documented in docs/devices/h6072-wifi.md and h60b0-wifi.md. Stage 1 (default)
listens and answers only what the stock firmware answers. Stage 2 (`lan_api: true`) adds the Govee
LAN UDP API so the Librevee Home Assistant integration works against this firmware unchanged.
`model: h60b0` adds the uplighter's zones and, with `probe_patched_controller`, the patched
controller's direct frames and microphone level (docs/devices/custom-controller-firmware.md).
"""

from __future__ import annotations

import re

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import ota, socket, time as time_, uart
from esphome import automation
import esphome.final_validate as fv
from esphome.const import CONF_ID, CONF_PORT, CONF_TIME_ID
from esphome.helpers import cpp_string_escape
from esphome.core import CORE, CoroPriority, TimePeriod, coroutine_with_priority

CODEOWNERS = ["@nphil"]
DEPENDENCIES = ["uart", "network"]
AUTO_LOAD = ["socket", "sha256", "binary_sensor", "text_sensor", "button", "sensor", "switch"]
MULTI_CONF = False

CONF_LIBREVEE_LAMP_ID = "librevee_lamp_id"
CONF_BOOT_HANDSHAKE = "boot_handshake"
CONF_ANSWER_REQUESTS = "answer_requests"
CONF_LINK_TIMEOUT = "link_timeout"
CONF_STATE_POLL_INTERVAL = "state_poll_interval"
CONF_MODEL = "model"
CONF_WIFI_VERSION_HARD = "wifi_version_hard"
CONF_WIFI_VERSION_SOFT = "wifi_version_soft"
CONF_PROBE_PATCHED_CONTROLLER = "probe_patched_controller"
CONF_RAZER_DIRECT = "razer_direct"
CONF_STREAM_LEASE = "stream_lease"
CONF_FAST_BAUD = "fast_baud"
CONF_RING = "ring"
CONF_RIPPLE_A = "ripple_a"
CONF_RIPPLE_B = "ripple_b"
CONF_WARM = "warm"
CONF_COLD = "cold"
CONF_PIXELS_B64 = "pixels_b64"
CONF_WW = "ww"
CONF_CW = "cw"
CONF_LEASE_MS = "lease_ms"
CONF_RIPPLE_R = "ripple_r"
CONF_RIPPLE_G = "ripple_g"
CONF_RIPPLE_B = "ripple_b"
CONF_RIPPLE_WW = "ripple_ww"
CONF_RIPPLE_CW = "ripple_cw"
CONF_BOTTOM_WW = "bottom_ww"
CONF_BOTTOM_CW = "bottom_cw"
CONF_MODE = "mode"
CONF_FREQ_HZ = "freq_hz"
CONF_OSC_PERIOD_S = "osc_period_s"
CONF_PERCENT = "percent"

MODELS = ("h6072", "h60b0")
CONF_LOG_PAYLOADS = "log_payloads"
CONF_LAN_API = "lan_api"
CONF_DDP = "ddp"
CONF_DDP_PORT = "ddp_port"
CONF_DDP_REVERSE = "ddp_reverse"
CONF_RAZER_IDLE_TIMEOUT = "razer_idle_timeout"
CONF_FLASH_BACKUP = "flash_backup"
CONF_WINDOW = "window"
CONF_TOKEN = "token"
CONF_BOOT_GUARD = "boot_guard"
CONF_MAX_FAILED_BOOTS = "max_failed_boots"
CONF_CONFIRM_AFTER = "confirm_after"
CONF_REQUIRE_WIFI = "require_wifi"
CONF_PRESERVE_FALLBACK_ON_OTA = "preserve_fallback_on_ota"
CONF_POWER = "power"
CONF_VALUE = "value"
CONF_R = "r"
CONF_G = "g"
CONF_B = "b"
CONF_KELVIN = "kelvin"
CONF_COMMANDS = "commands"
CONF_PT = "pt"

librevee_lamp_ns = cg.esphome_ns.namespace("librevee_lamp")
core_ns = librevee_lamp_ns.namespace("core")
LanApiMode = core_ns.enum("LanApiMode", is_class=True)
LAN_API_MODES = {
    "off": LanApiMode.DISABLED,
    "stream_only": LanApiMode.STREAM_ONLY,
    "full": LanApiMode.FULL,
}
LibreveeLamp = librevee_lamp_ns.class_("LibreveeLamp", cg.Component, uart.UARTDevice)
BootGuardComponent = librevee_lamp_ns.class_("BootGuardComponent", cg.Component)
StreamAction = librevee_lamp_ns.class_("StreamAction", automation.Action, cg.Parented.template(LibreveeLamp))
StreamStopAction = librevee_lamp_ns.class_("StreamStopAction", automation.Action, cg.Parented.template(LibreveeLamp))
StreamH6072Action = librevee_lamp_ns.class_("StreamH6072Action", automation.Action, cg.Parented.template(LibreveeLamp))
StreamH60B0Action = librevee_lamp_ns.class_("StreamH60B0Action", automation.Action, cg.Parented.template(LibreveeLamp))
SetMotorAction = librevee_lamp_ns.class_("SetMotorAction", automation.Action, cg.Parented.template(LibreveeLamp))
SetPowerBudgetAction = librevee_lamp_ns.class_(
    "SetPowerBudgetAction", automation.Action, cg.Parented.template(LibreveeLamp)
)
TurnAction = librevee_lamp_ns.class_("TurnAction", automation.Action, cg.Parented.template(LibreveeLamp))
BrightnessAction = librevee_lamp_ns.class_("BrightnessAction", automation.Action, cg.Parented.template(LibreveeLamp))
ColorWcAction = librevee_lamp_ns.class_("ColorWcAction", automation.Action, cg.Parented.template(LibreveeLamp))
PtRealAction = librevee_lamp_ns.class_("PtRealAction", automation.Action, cg.Parented.template(LibreveeLamp))
RazerAction = librevee_lamp_ns.class_("RazerAction", automation.Action, cg.Parented.template(LibreveeLamp))
RequestStateAction = librevee_lamp_ns.class_(
    "RequestStateAction", automation.Action, cg.Parented.template(LibreveeLamp)
)


def _validate_lan_api(value):
    if isinstance(value, bool):
        return "full" if value else "off"
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("false", "no", "0", "off"):
            return "off"
        if v in ("true", "yes", "1", "full"):
            return "full"
        if v in ("stream_only", "stream"):
            return "stream_only"
    raise cv.Invalid("lan_api must be off/false, stream_only, or full/true")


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

BOOT_GUARD_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.declare_id(BootGuardComponent),
        # Boots in a row that never reached `confirm_after` before this slot's header is invalidated and the
        # lamp restarts into the stock firmware. ESPHome's own safe mode counts 10 by default and goes first.
        cv.Optional(CONF_MAX_FAILED_BOOTS, default=12): cv.int_range(min=2, max=20),
        # A boot is healthy after the main loop has run this long.
        cv.Optional(CONF_CONFIRM_AFTER, default="2min"): cv.All(
            cv.positive_time_period_milliseconds,
            cv.Range(min=TimePeriod(seconds=30), max=TimePeriod(minutes=30)),
        ),
        # Also wait for Wi-Fi before confirming. Off: a router outage must never roll the lamp back.
        cv.Optional(CONF_REQUIRE_WIFI, default=False): cv.boolean,
        # Re-validate the previous working slot after an ESPHome OTA completes (only on serial-selecting
        # bootloaders when the new build has a strictly higher serial), preserving A/B rollback across updates.
        cv.Optional(CONF_PRESERVE_FALLBACK_ON_OTA, default=True): cv.boolean,
    }
)


def _poll_interval(value):
    if value.total_milliseconds == 0:
        return value
    return cv.Range(min=TimePeriod(seconds=5), max=TimePeriod(hours=1))(value)


def _consume_sockets(config):
    if config[CONF_LAN_API] != "off":
        socket.consume_sockets(2, "librevee_lamp", socket.SocketType.UDP)(config)
    if config[CONF_DDP]:
        socket.consume_sockets(1, "librevee_lamp_ddp", socket.SocketType.UDP)(config)
    if CONF_FLASH_BACKUP in config:
        socket.consume_sockets(1, "librevee_lamp_backup", socket.SocketType.TCP_LISTEN)(config)
        socket.consume_sockets(1, "librevee_lamp_backup_client", socket.SocketType.TCP)(config)
    return config


def _check_options(config):
    if config[CONF_FAST_BAUD] > 115200 and not config[CONF_PROBE_PATCHED_CONTROLLER]:
        raise cv.Invalid(
            f"{CONF_FAST_BAUD} needs {CONF_PROBE_PATCHED_CONTROLLER}: true (E4 baud switch is a patched-controller feature)"
        )
    if config[CONF_LAN_API] != "off" and not config[CONF_BOOT_HANDSHAKE]:
        raise cv.Invalid(
            f"{CONF_LAN_API} needs {CONF_BOOT_HANDSHAKE}: the controller identity and state "
            "are read through it before any write is accepted"
        )
    if config[CONF_LAN_API] != "off" and config[CONF_DDP_PORT] in (4001, 4003):
        raise cv.Invalid(
            f"{CONF_DDP_PORT} ({config[CONF_DDP_PORT]}) collides with {CONF_LAN_API} UDP ports 4001/4003"
        )
    if CONF_BOOT_GUARD in config and not CORE.is_rtl87xx:
        raise cv.Invalid(f"{CONF_BOOT_GUARD} needs an AmebaZ2 board (rtl87xx: RTL8720CF / RTL8720CM)")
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
            # Which lamp this board sits in: sets the white range, razer colour limit, boot order and
            # zones. The controller must report the matching SKU before any write is accepted.
            cv.Optional(CONF_MODEL, default="h6072"): cv.one_of(*MODELS, lower=True),
            # What the controller and LAN scans are told about this Wi-Fi software. The hardware
            # version defaults to the lamp's own (1.02.00 H6072, 1.04.01 H60B0).
            cv.Optional(CONF_WIFI_VERSION_HARD): _VERSION,
            cv.Optional(CONF_WIFI_VERSION_SOFT, default="9.00.01"): _VERSION,
            # Send E3 at link-up; E-commands (direct frames, microphone, fast baud, RF events) are
            # used only if the controller answers as a patched one (protocol >= 2). Safe on stock
            # controllers (drops unknown E3 silently; declares stock after 5 s).
            cv.Optional(CONF_PROBE_PATCHED_CONTROLLER, default=False): cv.boolean,
            # On a patched controller, LAN razer packets drive the LEDs through E0 direct frames.
            cv.Optional(CONF_RAZER_DIRECT, default=True): cv.boolean,
            # Lease carried by each direct frame; the lamp returns to its own effect after this long
            # without a new frame. The controller caps it at 1 s.
            cv.Optional(CONF_STREAM_LEASE, default="300ms"): cv.All(
                cv.positive_time_period_milliseconds,
                cv.Range(min=TimePeriod(milliseconds=50), max=TimePeriod(milliseconds=1000)),
            ),
            # Optional on-demand UART0 fast baud during active E0 streaming (E4; patched controller
            # only). 0 or 115200 keeps UART0 at 115200. Automatically reverts to 115200 when idle.
            cv.Optional(CONF_FAST_BAUD, default=0): cv.one_of(0, 115200, 230400, 460800, 921600, int=True),
            # Private: logs up to 48 payload bytes of every frame at INFO. For bench captures only.
            cv.Optional(CONF_LOG_PAYLOADS, default=False): cv.boolean,
            # Stage 2. Off by default. Accepts off/false, stream_only, or full/true.
            cv.Optional(CONF_LAN_API, default="off"): _validate_lan_api,
            # Direct DDP (Distributed Display Protocol, UDP :4048) receiver for WLED, Hyperion,
            # SignalRGB, LedFX and xLights streaming without going through Home Assistant.
            cv.Optional(CONF_DDP, default=False): cv.boolean,
            cv.Optional(CONF_DDP_PORT, default=4048): cv.int_range(min=1024, max=65535),
            # Defaults to true on H6072 (pixel 0 = top of bar) and false on H60B0.
            cv.Optional(CONF_DDP_REVERSE): cv.boolean,
            cv.Optional(CONF_RAZER_IDLE_TIMEOUT, default="10s"): cv.All(
                cv.positive_time_period_milliseconds,
                cv.Range(min=TimePeriod(seconds=2), max=TimePeriod(minutes=2)),
            ),
            cv.Optional(CONF_TIME_ID): cv.use_id(time_.RealTimeClock),
            cv.Optional(CONF_FLASH_BACKUP): FLASH_BACKUP_SCHEMA,
            # Default OFF. Roll back to the stock firmware after repeated unhealthy boots (docs/devices/esphome-lamps.md).
            cv.Optional(CONF_BOOT_GUARD): BOOT_GUARD_SCHEMA,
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


@coroutine_with_priority(CoroPriority.PREFERENCES)
async def to_code(config):
    # Register BootGuard BEFORE safe_mode (CoroPriority.APPLICATION) so safe mode can never
    # deadlock BootGuard during a crash loop or manual power-cycle rollback. BootGuard only
    # confirms healthy boots once LibreveeLamp::setup() (after safe_mode) calls set_normal_boot().
    guard = None
    if CONF_BOOT_GUARD in config:
        bg = config[CONF_BOOT_GUARD]
        guard = cg.new_Pvariable(bg[CONF_ID])
        await cg.register_component(guard, bg)
        cg.add(guard.set_profile(cg.RawExpression(f'esphome::librevee_lamp::core::profile_by_name("{config[CONF_MODEL]}")')))
        cg.add(guard.set_max_failed(bg[CONF_MAX_FAILED_BOOTS]))
        cg.add(guard.set_confirm_after_ms(bg[CONF_CONFIRM_AFTER]))
        cg.add(guard.set_require_wifi(bg[CONF_REQUIRE_WIFI]))
        cg.add(guard.set_preserve_fallback_on_ota(bg[CONF_PRESERVE_FALLBACK_ON_OTA]))
        if bg[CONF_PRESERVE_FALLBACK_ON_OTA]:
            ota.request_ota_state_listeners()

    await cg.past_safe_mode()

    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    await uart.register_uart_device(var, config)

    cg.add(var.set_boot_handshake(config[CONF_BOOT_HANDSHAKE]))
    cg.add(var.set_answer_requests(config[CONF_ANSWER_REQUESTS]))
    cg.add(var.set_link_timeout_ms(config[CONF_LINK_TIMEOUT]))
    cg.add(var.set_state_poll_ms(config[CONF_STATE_POLL_INTERVAL]))
    cg.add(var.set_profile(cg.RawExpression(f'esphome::librevee_lamp::core::profile_by_name("{config[CONF_MODEL]}")')))
    if CONF_WIFI_VERSION_HARD in config:
        cg.add(var.set_wifi_hard(config[CONF_WIFI_VERSION_HARD]))
    cg.add(var.set_wifi_soft(config[CONF_WIFI_VERSION_SOFT]))
    cg.add(var.set_log_payloads(config[CONF_LOG_PAYLOADS]))
    cg.add(var.set_lan_api_mode(LAN_API_MODES[config[CONF_LAN_API]]))
    ddp_reverse = config.get(CONF_DDP_REVERSE, config[CONF_MODEL] == "h6072")
    cg.add(var.set_ddp_enabled(config[CONF_DDP]))
    cg.add(var.set_ddp_port(config[CONF_DDP_PORT]))
    cg.add(var.set_ddp_reverse(ddp_reverse))
    cg.add(var.set_razer_lease_ms(config[CONF_RAZER_IDLE_TIMEOUT]))
    cg.add(var.set_probe_patched_controller(config[CONF_PROBE_PATCHED_CONTROLLER]))
    cg.add(var.set_razer_direct(config[CONF_RAZER_DIRECT]))
    cg.add(var.set_stream_lease_ms(config[CONF_STREAM_LEASE]))
    cg.add(var.set_fast_baud(config[CONF_FAST_BAUD]))

    if CONF_TIME_ID in config:
        clock = await cg.get_variable(config[CONF_TIME_ID])
        cg.add(var.set_time(clock))

    if CONF_FLASH_BACKUP in config:
        fb = config[CONF_FLASH_BACKUP]
        cg.add(var.set_flash_backup(fb[CONF_TOKEN], fb[CONF_PORT], fb[CONF_WINDOW]))

    if guard is not None:
        cg.add(var.set_boot_guard(guard))


STREAM_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.use_id(LibreveeLamp),
        # 24 bytes: ring pixel 1..8 as R, G, B. A list, or a lambda returning std::vector<int32_t>
        # (an API action variable of type `int[]` fits as it is).
        cv.Required(CONF_RING): cv.templatable(cv.All(cv.ensure_list(cv.uint8_t), cv.Length(min=24, max=24))),
        cv.Optional(CONF_RIPPLE_A, default=0): cv.templatable(cv.uint8_t),
        cv.Optional(CONF_RIPPLE_B, default=0): cv.templatable(cv.uint8_t),
        cv.Optional(CONF_WARM, default=0): cv.templatable(cv.uint8_t),
        cv.Optional(CONF_COLD, default=0): cv.templatable(cv.uint8_t),
    }
)


@automation.register_action("librevee_lamp.stream", StreamAction, STREAM_SCHEMA, synchronous=True)
async def stream_to_code(config, action_id, template_arg, args):
    var = cg.new_Pvariable(action_id, template_arg)
    await cg.register_parented(var, config[CONF_ID])
    ring = config[CONF_RING]
    if cg.is_template(ring):
        ring = await cg.templatable(ring, args, cg.std_vector.template(cg.int32))
    else:
        ring = cg.RawExpression("std::vector<int32_t>{" + ", ".join(str(v) for v in ring) + "}")
    cg.add(var.set_ring(ring))
    for key in (CONF_RIPPLE_A, CONF_RIPPLE_B, CONF_WARM, CONF_COLD):
        cg.add(getattr(var, f"set_{key}")(await cg.templatable(config[key], args, cg.int32)))
    return var


@automation.register_action(
    "librevee_lamp.stream_stop",
    StreamStopAction,
    cv.Schema({cv.GenerateID(): cv.use_id(LibreveeLamp)}),
    synchronous=True,
)
async def stream_stop_to_code(config, action_id, template_arg, args):
    var = cg.new_Pvariable(action_id, template_arg)
    await cg.register_parented(var, config[CONF_ID])
    return var


STREAM_H6072_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.use_id(LibreveeLamp),
        cv.Required(CONF_PIXELS_B64): cv.templatable(cv.string),
        cv.Optional(CONF_WW, default=0): cv.templatable(cv.int_range(min=0, max=2399)),
        cv.Optional(CONF_CW, default=0): cv.templatable(cv.int_range(min=0, max=2399)),
        cv.Optional(CONF_LEASE_MS, default=-1): cv.templatable(cv.int_range(min=-1, max=1000)),
    }
)


@automation.register_action("librevee_lamp.stream_h6072", StreamH6072Action, STREAM_H6072_SCHEMA, synchronous=True)
async def stream_h6072_to_code(config, action_id, template_arg, args):
    var = cg.new_Pvariable(action_id, template_arg)
    await cg.register_parented(var, config[CONF_ID])
    cg.add(var.set_pixels_b64(await cg.templatable(config[CONF_PIXELS_B64], args, cg.std_string)))
    for key in (CONF_WW, CONF_CW, CONF_LEASE_MS):
        cg.add(getattr(var, f"set_{key}")(await cg.templatable(config[key], args, cg.int32)))
    return var


STREAM_H60B0_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.use_id(LibreveeLamp),
        cv.Required(CONF_PIXELS_B64): cv.templatable(cv.string),
        cv.Optional(CONF_RIPPLE_R, default=0): cv.templatable(cv.int_range(min=0, max=255)),
        cv.Optional(CONF_RIPPLE_G, default=0): cv.templatable(cv.int_range(min=0, max=255)),
        cv.Optional(CONF_RIPPLE_B, default=0): cv.templatable(cv.int_range(min=0, max=255)),
        cv.Optional(CONF_RIPPLE_WW, default=0): cv.templatable(cv.int_range(min=0, max=255)),
        cv.Optional(CONF_RIPPLE_CW, default=0): cv.templatable(cv.int_range(min=0, max=255)),
        cv.Optional(CONF_BOTTOM_WW, default=0): cv.templatable(cv.int_range(min=0, max=255)),
        cv.Optional(CONF_BOTTOM_CW, default=0): cv.templatable(cv.int_range(min=0, max=255)),
        cv.Optional(CONF_LEASE_MS, default=-1): cv.templatable(cv.int_range(min=-1, max=1000)),
    }
)


@automation.register_action("librevee_lamp.stream_h60b0", StreamH60B0Action, STREAM_H60B0_SCHEMA, synchronous=True)
async def stream_h60b0_to_code(config, action_id, template_arg, args):
    var = cg.new_Pvariable(action_id, template_arg)
    await cg.register_parented(var, config[CONF_ID])
    cg.add(var.set_pixels_b64(await cg.templatable(config[CONF_PIXELS_B64], args, cg.std_string)))
    for key in (
        CONF_RIPPLE_R,
        CONF_RIPPLE_G,
        CONF_RIPPLE_B,
        CONF_RIPPLE_WW,
        CONF_RIPPLE_CW,
        CONF_BOTTOM_WW,
        CONF_BOTTOM_CW,
        CONF_LEASE_MS,
    ):
        cg.add(getattr(var, f"set_{key}")(await cg.templatable(config[key], args, cg.int32)))
    return var


SET_MOTOR_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.use_id(LibreveeLamp),
        cv.Required(CONF_MODE): cv.templatable(cv.int_range(min=0, max=3)),
        cv.Optional(CONF_FREQ_HZ, default=0): cv.templatable(cv.int_range(min=0, max=180)),
        cv.Optional(CONF_OSC_PERIOD_S, default=10): cv.templatable(cv.int_range(min=0, max=60)),
    }
)


@automation.register_action("librevee_lamp.set_motor", SetMotorAction, SET_MOTOR_SCHEMA, synchronous=True)
async def set_motor_to_code(config, action_id, template_arg, args):
    var = cg.new_Pvariable(action_id, template_arg)
    await cg.register_parented(var, config[CONF_ID])
    for key in (CONF_MODE, CONF_FREQ_HZ, CONF_OSC_PERIOD_S):
        cg.add(getattr(var, f"set_{key}")(await cg.templatable(config[key], args, cg.int32)))
    return var


SET_POWER_BUDGET_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.use_id(LibreveeLamp),
        cv.Required(CONF_PERCENT): cv.templatable(cv.int_range(min=100, max=150)),
    }
)


@automation.register_action(
    "librevee_lamp.set_power_budget", SetPowerBudgetAction, SET_POWER_BUDGET_SCHEMA, synchronous=True
)
async def set_power_budget_to_code(config, action_id, template_arg, args):
    var = cg.new_Pvariable(action_id, template_arg)
    await cg.register_parented(var, config[CONF_ID])
    cg.add(var.set_percent(await cg.templatable(config[CONF_PERCENT], args, cg.int32)))
    return var


@automation.register_action(
    "librevee_lamp.turn",
    TurnAction,
    cv.Schema({cv.GenerateID(): cv.use_id(LibreveeLamp), cv.Required(CONF_POWER): cv.templatable(cv.boolean)}),
    synchronous=True,
)
async def turn_to_code(config, action_id, template_arg, args):
    var = cg.new_Pvariable(action_id, template_arg)
    await cg.register_parented(var, config[CONF_ID])
    cg.add(var.set_on(await cg.templatable(config[CONF_POWER], args, cg.bool_)))
    return var


@automation.register_action(
    "librevee_lamp.brightness",
    BrightnessAction,
    cv.Schema(
        {cv.GenerateID(): cv.use_id(LibreveeLamp), cv.Required(CONF_VALUE): cv.templatable(cv.int_range(min=1, max=100))}
    ),
    synchronous=True,
)
async def brightness_to_code(config, action_id, template_arg, args):
    var = cg.new_Pvariable(action_id, template_arg)
    await cg.register_parented(var, config[CONF_ID])
    cg.add(var.set_value(await cg.templatable(config[CONF_VALUE], args, cg.int32)))
    return var


@automation.register_action(
    "librevee_lamp.colorwc",
    ColorWcAction,
    cv.Schema(
        {
            cv.GenerateID(): cv.use_id(LibreveeLamp),
            cv.Optional(CONF_R, default=0): cv.templatable(cv.int_range(min=0, max=255)),
            cv.Optional(CONF_G, default=0): cv.templatable(cv.int_range(min=0, max=255)),
            cv.Optional(CONF_B, default=0): cv.templatable(cv.int_range(min=0, max=255)),
            cv.Optional(CONF_KELVIN, default=0): cv.templatable(cv.int_range(min=0, max=9000)),
        }
    ),
    synchronous=True,
)
async def colorwc_to_code(config, action_id, template_arg, args):
    var = cg.new_Pvariable(action_id, template_arg)
    await cg.register_parented(var, config[CONF_ID])
    for key in (CONF_R, CONF_G, CONF_B, CONF_KELVIN):
        cg.add(getattr(var, f"set_{key}")(await cg.templatable(config[key], args, cg.int32)))
    return var


@automation.register_action(
    "librevee_lamp.pt_real",
    PtRealAction,
    cv.Schema(
        {
            cv.GenerateID(): cv.use_id(LibreveeLamp),
            cv.Required(CONF_COMMANDS): cv.templatable(cv.ensure_list(cv.string)),
        }
    ),
    synchronous=True,
)
async def pt_real_to_code(config, action_id, template_arg, args):
    var = cg.new_Pvariable(action_id, template_arg)
    await cg.register_parented(var, config[CONF_ID])
    cmds = config[CONF_COMMANDS]
    if cg.is_template(cmds):
        cmds = await cg.templatable(cmds, args, cg.std_vector.template(cg.std_string))
    else:
        quoted = ", ".join(cpp_string_escape(c) for c in cmds)
        cmds = cg.RawExpression(f"std::vector<std::string>{{{quoted}}}")
    cg.add(var.set_commands(cmds))
    return var


@automation.register_action(
    "librevee_lamp.razer",
    RazerAction,
    cv.Schema({cv.GenerateID(): cv.use_id(LibreveeLamp), cv.Required(CONF_PT): cv.templatable(cv.string)}),
    synchronous=True,
)
async def razer_to_code(config, action_id, template_arg, args):
    var = cg.new_Pvariable(action_id, template_arg)
    await cg.register_parented(var, config[CONF_ID])
    cg.add(var.set_pt(await cg.templatable(config[CONF_PT], args, cg.std_string)))
    return var


@automation.register_action(
    "librevee_lamp.request_state",
    RequestStateAction,
    cv.Schema({cv.GenerateID(): cv.use_id(LibreveeLamp)}),
    synchronous=True,
)
async def request_state_to_code(config, action_id, template_arg, args):
    var = cg.new_Pvariable(action_id, template_arg)
    await cg.register_parented(var, config[CONF_ID])
    return var


def require_options(config, *, zones: tuple[str, ...] = (), patched: tuple[str, ...] = ()):
    """Final-validate helper for the platforms: zone entities need `model: h60b0`, microphone
    entities need `probe_patched_controller: true` (nothing else can ever produce their data)."""
    lamp = fv.full_config.get().get("librevee_lamp") or {}
    for key in zones:
        if key in config and lamp.get(CONF_MODEL) != "h60b0":
            raise cv.Invalid(f"{key} needs librevee_lamp model: h60b0")
    for key in patched:
        if key in config and not lamp.get(CONF_PROBE_PATCHED_CONTROLLER):
            raise cv.Invalid(f"{key} needs librevee_lamp probe_patched_controller: true")
