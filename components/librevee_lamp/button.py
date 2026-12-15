"""Button platform for the Librevee H6072 lamp component: opens the flash backup window."""

from __future__ import annotations

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import button
from esphome.const import ENTITY_CATEGORY_CONFIG

from . import CONF_FLASH_BACKUP, CONF_LIBREVEE_LAMP_ID, LibreveeLamp, librevee_lamp_ns

DEPENDENCIES = ["librevee_lamp"]

FlashBackupButton = librevee_lamp_ns.class_("FlashBackupButton", button.Button)

CONF_START_FLASH_BACKUP = "start_flash_backup"

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(CONF_LIBREVEE_LAMP_ID): cv.use_id(LibreveeLamp),
        cv.Optional(CONF_START_FLASH_BACKUP): button.button_schema(
            FlashBackupButton,
            entity_category=ENTITY_CATEGORY_CONFIG,
            icon="mdi:content-save-outline",
        ),
    }
)


def _final_validate(config):
    from esphome.core import CORE

    if CONF_START_FLASH_BACKUP in config and CONF_FLASH_BACKUP not in CORE.raw_config.get("librevee_lamp", {}):
        raise cv.Invalid("start_flash_backup needs the flash_backup: block (token) on librevee_lamp")
    return config


FINAL_VALIDATE_SCHEMA = _final_validate


async def to_code(config):
    parent = await cg.get_variable(config[CONF_LIBREVEE_LAMP_ID])
    if CONF_START_FLASH_BACKUP in config:
        var = await button.new_button(config[CONF_START_FLASH_BACKUP])
        await cg.register_parented(var, parent)
