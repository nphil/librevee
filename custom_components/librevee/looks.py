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
    """`{device_id: {kind: {name: [hex frame, ...]}}}` in `.storage/librevee.looks`,
    with optional `"streams": {device_id: {name: spec_dict}}` for 132-LED stream looks."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, STORE_VERSION, "librevee.looks")
        self._looks: dict[str, dict[str, dict[str, list[str]]]] = {}
        self._streams: dict[str, dict[str, dict[str, Any]]] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load()
        self._looks = (data or {}).get("looks", {})
        raw_streams = (data or {}).get("streams")
        self._streams = raw_streams if isinstance(raw_streams, dict) else {}

    async def _async_persist(self) -> None:
        payload: dict[str, Any] = {"looks": self._looks}
        if self._streams:
            payload["streams"] = self._streams
        await self._store.async_save(payload)

    def names(self, device_id: str, kind: str) -> list[str]:
        return list(self._looks.get(device_id, {}).get(kind, {}))

    def frames(self, device_id: str, kind: str, name: str) -> list[bytes] | None:
        hexes = self._looks.get(device_id, {}).get(kind, {}).get(name)
        if hexes is None:
            return None
        # An H60B0 look saved with the old `02` upload is replayed as the `5a` upload.
        return upgrade_stream([bytes.fromhex(h) for h in hexes])

    def stream(self, device_id: str, name: str) -> dict[str, Any] | None:
        spec = self._streams.get(device_id, {}).get(name)
        if not isinstance(spec, dict):
            return None
        return dict(spec)

    def _validate_frames(self, frames: list[bytes]) -> list[str]:
        if not frames:
            raise ValueError("a look needs at least one frame")
        if any(len(f) != 20 for f in frames):
            raise ValueError("every frame must be 20 bytes")
        return [parse_frame(f.hex()).hex() for f in frames]

    def _validate_name(self, name: str) -> str:
        clean = name.strip()
        if not clean or clean == "None":
            raise ValueError("a look needs a name (and not 'None')")
        return clean

    async def async_save(
        self, device_id: str, kind: str, name: str, frames: list[bytes]
    ) -> None:
        if kind not in KINDS:
            raise ValueError(f"unknown look kind {kind!r}")
        clean = self._validate_name(name)
        checked = self._validate_frames(frames)
        self._looks.setdefault(device_id, {}).setdefault(kind, {})[clean] = checked
        if kind == KIND_DIY:
            dev_streams = self._streams.get(device_id)
            if dev_streams and clean in dev_streams:
                del dev_streams[clean]
                if not dev_streams:
                    del self._streams[device_id]
        await self._async_persist()

    async def async_save_stream(
        self,
        device_id: str,
        name: str,
        spec_dict: dict[str, Any],
        fallback_frames: list[bytes],
    ) -> None:
        """Save a 132-LED stream look under `diy` together with 20-byte fallback frames."""
        clean = self._validate_name(name)
        checked = self._validate_frames(fallback_frames)
        self._looks.setdefault(device_id, {}).setdefault(KIND_DIY, {})[clean] = checked
        self._streams.setdefault(device_id, {})[clean] = dict(spec_dict)
        await self._async_persist()

    async def async_delete(self, device_id: str, kind: str, name: str) -> bool:
        kind_looks = self._looks.get(device_id, {}).get(kind, {})
        if name not in kind_looks:
            return False
        del kind_looks[name]
        if kind == KIND_DIY:
            dev_streams = self._streams.get(device_id)
            if dev_streams and name in dev_streams:
                del dev_streams[name]
                if not dev_streams:
                    del self._streams[device_id]
        await self._async_persist()
        return True

    async def async_rename(self, device_id: str, kind: str, name: str, new_name: str) -> bool:
        """Rename a look in place (order kept). False if `name` does not exist."""
        kind_looks = self._looks.get(device_id, {}).get(kind, {})
        if name not in kind_looks:
            return False
        new_clean = self._validate_name(new_name)
        if new_clean != name and new_clean in kind_looks:
            raise ValueError(f"a {kind} look named {new_clean!r} already exists")
        self._looks[device_id][kind] = {
            (new_clean if key == name else key): value for key, value in kind_looks.items()
        }
        if kind == KIND_DIY:
            dev_streams = self._streams.get(device_id)
            if dev_streams and name in dev_streams:
                self._streams[device_id] = {
                    (new_clean if key == name else key): value for key, value in dev_streams.items()
                }
        await self._async_persist()
        return True
