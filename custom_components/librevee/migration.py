"""Take over names, areas and user-set entity names/icons from the old `govee` integration."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import DOMAIN, GOVEE_DOMAIN

_LOGGER = logging.getLogger(__name__)


def collect_govee_snapshot(hass: HomeAssistant, device_id: str) -> dict[str, Any] | None:
    """Read what the user customised on the old `govee` device with the same identifier.

    The result is plain data so it can be stored in the config entry: the old device may be
    removed before Librevee creates its own entities.
    """
    dev_reg = dr.async_get(hass)
    old = dev_reg.async_get_device(identifiers={(GOVEE_DOMAIN, device_id)})
    if old is None:
        return None
    ent_reg = er.async_get(hass)
    entries = er.async_entries_for_device(ent_reg, old.id, include_disabled_entities=True)
    lights = [e.entity_id.split(".", 1)[1] for e in entries if e.domain == "light"]
    base = min(lights, key=len) if lights else None
    custom: list[dict[str, Any]] = []
    if base is not None:
        for entry in entries:
            if entry.name is None and entry.icon is None:
                continue
            object_id = entry.entity_id.split(".", 1)[1]
            if object_id == base:
                suffix = ""
            elif object_id.startswith(f"{base}_"):
                suffix = object_id[len(base) + 1 :]
            else:
                continue
            custom.append(
                {"domain": entry.domain, "suffix": suffix, "name": entry.name, "icon": entry.icon}
            )
    return {
        "name": old.name_by_user or old.name,
        "area_id": old.area_id,
        "entities": custom,
    }


def apply_device_snapshot(
    hass: HomeAssistant, device_id: str, snapshot: dict[str, Any] | None
) -> None:
    """Give a freshly created Librevee device the old device's area."""
    if not snapshot or not snapshot.get("area_id"):
        return
    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_device(identifiers={(DOMAIN, device_id)})
    if device is not None and device.area_id is None:
        dev_reg.async_update_device(device.id, area_id=snapshot["area_id"])


def apply_entity_snapshot(
    hass: HomeAssistant, device_id: str, snapshot: dict[str, Any] | None
) -> int:
    """Copy user-set names and icons to the matching new entities; returns how many."""
    if not snapshot:
        return 0
    ent_reg = er.async_get(hass)
    copied = 0
    for item in snapshot.get("entities", []):
        key = item["suffix"] or "light"
        entity_id = ent_reg.async_get_entity_id(item["domain"], DOMAIN, f"{device_id}_{key}")
        if entity_id is None:
            continue
        changes: dict[str, Any] = {}
        if item.get("name") is not None:
            changes["name"] = item["name"]
        if item.get("icon") is not None:
            changes["icon"] = item["icon"]
        if changes:
            ent_reg.async_update_entity(entity_id, **changes)
            copied += 1
    return copied
