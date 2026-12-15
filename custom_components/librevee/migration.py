"""Take over names, areas and user-set entity names/icons from the old `govee` integration."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.util import slugify

from .const import DOMAIN, GOVEE_DOMAIN

_LOGGER = logging.getLogger(__name__)


def find_device(hass: HomeAssistant, domain: str, identifier: str) -> dr.DeviceEntry | None:
    """The device an integration registered under `identifier`.

    Newer Home Assistant only looks devices up per config entry (identifiers are no longer
    unique across entries); older versions only have the global lookup.
    """
    dev_reg = dr.async_get(hass)
    if not hasattr(dev_reg, "async_get_device_by_identifier"):
        return dev_reg.async_get_device(identifiers={(domain, identifier)})
    for entry in hass.config_entries.async_entries(domain):
        device = dev_reg.async_get_device_by_identifier((domain, identifier), entry.entry_id)
        if device is not None:
            return device
    return None


def collect_govee_snapshot(hass: HomeAssistant, device_id: str) -> dict[str, Any] | None:
    """Read what the user customised on the old `govee` device with the same identifier.

    The result is plain data so it can be stored in the config entry: the old device may be
    removed before Librevee creates its own entities.
    """
    old = find_device(hass, GOVEE_DOMAIN, device_id)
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
    device = find_device(hass, DOMAIN, device_id)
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


def async_assign_entity_ids(
    hass: HomeAssistant,
    *,
    config_entry_id: str,
    lamp_device_id: str,
    registry_device_id: str,
    name: str,
    specs: list[tuple[str, str, str]],
    pending: dict[str, str],
) -> dict[str, str]:
    """Give the lamp's entities their legacy ids: `<domain>.<name slug>[_<suffix>]`.

    HA may add the area (or a `_2`) to a generated id, which would break every automation that
    uses the old ids, so the registry entries are created here with the wanted ids before the
    platforms add their entities. Only entries created now, or still waiting from an earlier run
    (`pending`), are touched: an id the user changed later is theirs. An id held by something
    else is NOT worked around; it is reported (log and Repairs) and retried on the next setup.

    Returns the ids still waiting (unique id -> wanted entity id).
    """
    ent_reg = er.async_get(hass)
    base = slugify(name)
    waiting: dict[str, str] = {}
    for domain, key, suffix in specs:
        unique_id = f"{lamp_device_id}_{key}"
        wanted = f"{domain}.{base}_{suffix}" if suffix else f"{domain}.{base}"
        existing_id = ent_reg.async_get_entity_id(domain, DOMAIN, unique_id)
        if existing_id is not None and unique_id not in pending:
            continue
        if existing_id is None:
            entry = ent_reg.async_get_or_create(
                domain,
                DOMAIN,
                unique_id,
                config_entry=hass.config_entries.async_get_entry(config_entry_id),
                device_id=registry_device_id,
                suggested_object_id=wanted.split(".", 1)[1],
            )
        else:
            entry = ent_reg.async_get(existing_id)
        if entry is None or entry.entity_id == wanted:
            continue
        if ent_reg.async_get(wanted) is None and hass.states.get(wanted) is None:
            ent_reg.async_update_entity(entry.entity_id, new_entity_id=wanted)
        else:
            waiting[unique_id] = wanted
            _LOGGER.warning(
                "Entity id %s is already used by something else; %s stays %s until it is free",
                wanted,
                unique_id,
                entry.entity_id,
            )
    issue_id = f"entity_ids_taken_{lamp_device_id}"
    if waiting:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="entity_ids_taken",
            translation_placeholders={
                "name": name,
                "ids": ", ".join(sorted(waiting.values())),
            },
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
    return waiting
