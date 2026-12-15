"""Saved looks (DIY and snapshot): named lists of raw frames, stored locally."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .frames import parse_frame, upgrade_stream

STORE_VERSION = 1
KIND_DIY = "diy"
KIND_SNAPSHOT = "snapshot"
KIND_NATIVE = "native"  # not saved: the effect the AI or a palette last played (state only)
KINDS = (KIND_DIY, KIND_SNAPSHOT)


class LooksStore:
    """`{device_id: {kind: {name: [hex frame, ...]}}}` in `.storage/librevee.looks`."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, STORE_VERSION, "librevee.looks")
        self._looks: dict[str, dict[str, dict[str, list[str]]]] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load()
        self._looks = (data or {}).get("looks", {})

    def names(self, device_id: str, kind: str) -> list[str]:
        return list(self._looks.get(device_id, {}).get(kind, {}))

    def frames(self, device_id: str, kind: str, name: str) -> list[bytes] | None:
        hexes = self._looks.get(device_id, {}).get(kind, {}).get(name)
        if hexes is None:
            return None
        # An H60B0 look saved with the old `02` upload is replayed as the `5a` upload.
        return upgrade_stream([bytes.fromhex(h) for h in hexes])

    async def async_save(
        self, device_id: str, kind: str, name: str, frames: list[bytes]
    ) -> None:
        if kind not in KINDS:
            raise ValueError(f"unknown look kind {kind!r}")
        name = name.strip()
        if not name or name == "None":
            raise ValueError("a look needs a name (and not 'None')")
        if not frames:
            raise ValueError("a look needs at least one frame")
        if any(len(f) != 20 for f in frames):
            raise ValueError("every frame must be 20 bytes")
        checked = [parse_frame(f.hex()).hex() for f in frames]
        self._looks.setdefault(device_id, {}).setdefault(kind, {})[name] = checked
        await self._store.async_save({"looks": self._looks})

    async def async_delete(self, device_id: str, kind: str, name: str) -> bool:
        kind_looks = self._looks.get(device_id, {}).get(kind, {})
        if name not in kind_looks:
            return False
        del kind_looks[name]
        await self._store.async_save({"looks": self._looks})
        return True

    async def async_rename(self, device_id: str, kind: str, name: str, new_name: str) -> bool:
        """Rename a look in place (order kept). False if `name` does not exist."""
        kind_looks = self._looks.get(device_id, {}).get(kind, {})
        if name not in kind_looks:
            return False
        new_name = new_name.strip()
        if not new_name or new_name == "None":
            raise ValueError("a look needs a name (and not 'None')")
        if new_name != name and new_name in kind_looks:
            raise ValueError(f"a {kind} look named {new_name!r} already exists")
        self._looks[device_id][kind] = {
            (new_name if key == name else key): value for key, value in kind_looks.items()
        }
        await self._store.async_save({"looks": self._looks})
        return True
