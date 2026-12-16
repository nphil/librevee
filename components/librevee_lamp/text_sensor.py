"""Text sensor platform for the Librevee lamp component (diagnostics only)."""

from __future__ import annotations

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import text_sensor
from esphome.const import ENTITY_CATEGORY_DIAGNOSTIC, ENTITY_CATEGORY_NONE

from . import CONF_LIBREVEE_LAMP_ID, LibreveeLamp, require_options

DEPENDENCIES = ["librevee_lamp"]

CONF_CONTROLLER_VERSION = "controller_version"
CONF_DEVICE_ID = "device_id"
CONF_REPORTED_LIGHT_STATE = "reported_light_state"
CONF_STATE_JSON = "state_json"
CONF_PT_REPLY = "pt_reply"
CONF_LINK_STATS = "link_stats"
CONF_FLASH_BACKUP_STATUS = "flash_backup_status"
CONF_BOOT_GUARD_STATUS = "boot_guard_status"
CONF_CONTROLLER_PATCH = "controller_patch"
CONF_RF_EVENT = "rf_event"
CONF_BUTTON_EVENT = "button_event"
CONF_RF_REMOTE_KEY = "rf_remote_key"


def _schema(icon, category=ENTITY_CATEGORY_DIAGNOSTIC):
    return text_sensor.text_sensor_schema(icon=icon, entity_category=category)


CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(CONF_LIBREVEE_LAMP_ID): cv.use_id(LibreveeLamp),
        cv.Optional(CONF_CONTROLLER_VERSION): _schema("mdi:chip"),
        cv.Optional(CONF_DEVICE_ID): _schema("mdi:identifier"),
        cv.Optional(CONF_REPORTED_LIGHT_STATE): _schema("mdi:lightbulb-question-outline"),
        cv.Optional(CONF_STATE_JSON): _schema("mdi:code-json"),
        cv.Optional(CONF_PT_REPLY): _schema("mdi:message-reply-text-outline"),
        cv.Optional(CONF_LINK_STATS): _schema("mdi:counter"),
        cv.Optional(CONF_FLASH_BACKUP_STATUS): _schema("mdi:content-save-outline"),
        cv.Optional(CONF_BOOT_GUARD_STATUS): _schema("mdi:shield-refresh-outline"),
        cv.Optional(CONF_CONTROLLER_PATCH): _schema("mdi:chip"),
        cv.Optional(CONF_RF_EVENT): _schema("mdi:remote", ENTITY_CATEGORY_NONE),
        cv.Optional(CONF_BUTTON_EVENT): _schema("mdi:gesture-tap-button", ENTITY_CATEGORY_NONE),
        cv.Optional(CONF_RF_REMOTE_KEY): _schema("mdi:remote", ENTITY_CATEGORY_NONE),
    }
)


def _final_validate(config):
    require_options(config, patched=(CONF_RF_EVENT, CONF_BUTTON_EVENT, CONF_RF_REMOTE_KEY))
    return config


FINAL_VALIDATE_SCHEMA = _final_validate


async def to_code(config):
    parent = await cg.get_variable(config[CONF_LIBREVEE_LAMP_ID])
    mapping = (
        (CONF_CONTROLLER_VERSION, "set_controller_version_text_sensor"),
        (CONF_DEVICE_ID, "set_device_id_text_sensor"),
        (CONF_REPORTED_LIGHT_STATE, "set_light_state_text_sensor"),
        (CONF_STATE_JSON, "set_state_json_text_sensor"),
        (CONF_PT_REPLY, "set_pt_reply_text_sensor"),
        (CONF_LINK_STATS, "set_link_stats_text_sensor"),
        (CONF_FLASH_BACKUP_STATUS, "set_flash_backup_text_sensor"),
        (CONF_BOOT_GUARD_STATUS, "set_boot_guard_text_sensor"),
        (CONF_CONTROLLER_PATCH, "set_controller_patch_text_sensor"),
        (CONF_RF_EVENT, "set_rf_event_text_sensor"),
        (CONF_BUTTON_EVENT, "set_button_event_text_sensor"),
        (CONF_RF_REMOTE_KEY, "set_rf_remote_key_text_sensor"),
    )
    for key, setter in mapping:
        if key in config:
            var = await text_sensor.new_text_sensor(config[key])
            cg.add(getattr(parent, setter)(var))
