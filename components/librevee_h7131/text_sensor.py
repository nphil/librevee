"""Text sensor platform for Librevee H7131 ESPHome component."""

from __future__ import annotations

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import text_sensor
from esphome.const import ENTITY_CATEGORY_DIAGNOSTIC

from . import CONF_LIBREVEE_H7131_ID, LibreveeH7131

DEPENDENCIES = ["librevee_h7131"]

CONF_MCU_FIRMWARE_VERSION = "mcu_firmware_version"
CONF_FLASH_BACKUP_STATUS = "flash_backup_status"
CONF_NIGHT_LIGHT_CUSTOM = "night_light_custom"

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(CONF_LIBREVEE_H7131_ID): cv.use_id(LibreveeH7131),
        cv.Optional(CONF_MCU_FIRMWARE_VERSION): text_sensor.text_sensor_schema(
            icon="mdi:chip",
            entity_category=ENTITY_CATEGORY_DIAGNOSTIC,
        ),
        cv.Optional(CONF_FLASH_BACKUP_STATUS): text_sensor.text_sensor_schema(
            icon="mdi:content-save-outline",
            entity_category=ENTITY_CATEGORY_DIAGNOSTIC,
        ),
        cv.Optional(CONF_NIGHT_LIGHT_CUSTOM): text_sensor.text_sensor_schema(
            icon="mdi:palette-outline",
            entity_category=ENTITY_CATEGORY_DIAGNOSTIC,
        ),
    }
)


async def to_code(config):
    parent = await cg.get_variable(config[CONF_LIBREVEE_H7131_ID])

    if CONF_MCU_FIRMWARE_VERSION in config:
        var = await text_sensor.new_text_sensor(config[CONF_MCU_FIRMWARE_VERSION])
        cg.add(parent.set_mcu_firmware_version_text_sensor(var))

    if CONF_FLASH_BACKUP_STATUS in config:
        var = await text_sensor.new_text_sensor(config[CONF_FLASH_BACKUP_STATUS])
        cg.add(parent.set_flash_backup_status_text_sensor(var))

    if CONF_NIGHT_LIGHT_CUSTOM in config:
        var = await text_sensor.new_text_sensor(config[CONF_NIGHT_LIGHT_CUSTOM])
        cg.add(parent.set_night_light_custom_text_sensor(var))
