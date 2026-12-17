"""Button platform for Librevee H7131 ESPHome component."""

from __future__ import annotations

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import button
from esphome.const import ENTITY_CATEGORY_DIAGNOSTIC
from esphome.core import CORE

from . import CONF_FLASH_BACKUP, CONF_LIBREVEE_H7131_ID, LibreveeH7131, librevee_h7131_ns

DEPENDENCIES = ["librevee_h7131"]

LibreveeH7131FlashBackupButton = librevee_h7131_ns.class_(
    "LibreveeH7131FlashBackupButton", button.Button, cg.Component
)

CONF_START_FLASH_BACKUP = "start_flash_backup"

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(CONF_LIBREVEE_H7131_ID): cv.use_id(LibreveeH7131),
        cv.Optional(CONF_START_FLASH_BACKUP): button.button_schema(
            LibreveeH7131FlashBackupButton,
            icon="mdi:content-save-outline",
            entity_category=ENTITY_CATEGORY_DIAGNOSTIC,
        ),
    }
)


def _final_validate(config):
    hub_cfg = CORE.raw_config.get("librevee_h7131", {})
    if CONF_START_FLASH_BACKUP in config and CONF_FLASH_BACKUP not in hub_cfg:
        raise cv.Invalid("start_flash_backup needs the flash_backup: block (token) on librevee_h7131")
    return config


FINAL_VALIDATE_SCHEMA = _final_validate


async def to_code(config):
    parent = await cg.get_variable(config[CONF_LIBREVEE_H7131_ID])

    if CONF_START_FLASH_BACKUP in config:
        var = await button.new_button(config[CONF_START_FLASH_BACKUP])
        await cg.register_component(var, config[CONF_START_FLASH_BACKUP])
        cg.add(var.set_parent(parent))
