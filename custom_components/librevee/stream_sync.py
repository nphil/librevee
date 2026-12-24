"""Cross-room synchronized HD streaming and shared microphone manager for patched Librevee lamps.

Coordinates 2+ patched lamps (H6072 132-LED at 35 fps and/or H60B0 3-zone at 50 fps) from a
single monotonic master clock with `mirror`, `wave`, and `complement` modes, optional shared
hardware microphone routing (auto-enabling/restoring the mic when needed), and clean per-lamp
detachment on manual commands, RF remote presses, or physical button presses.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
import logging
import time
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .lamp import PATCH_CAP_MIC, LibreveeLamp
from .stream_engine import StreamSpec, normalize_stream_spec

_LOGGER = logging.getLogger(__name__)

DATA_KEY = "librevee_sync"
SYNC_MODES: tuple[str, ...] = ("mirror", "wave", "complement")
# A mic lamp that was offline when the group ended is switched back after it returns: wait for its
# state (patch level, mic switch) to arrive, for at most this many tries.
MIC_RESTORE_TRIES = 20
MIC_RESTORE_RETRY_S = 1.0


class SyncError(HomeAssistantError):
    """Runtime sync error carrying a stable WebSocket error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class SyncValidationError(SyncError, ServiceValidationError):
    """Input validation error carrying a stable WebSocket error code."""


def compute_sync_offsets(mode: str, index: int, count: int) -> tuple[float, float]:
    """Return `(phase_offset, hue_shift_deg)` for member `index` of `count` in `mode`."""
    n = max(1, int(count))
    if mode == "wave":
        phase = 0.0 if index == 0 else -(index / n)
        return phase, 0.0
    if mode == "complement":
        hue = (360.0 * index / n) % 360.0
        return 0.0, hue
    return 0.0, 0.0


@dataclass
class SyncGroup:
    """Active synchronized streaming group spanning 2+ lamps."""

    group_id: str
    entity_ids: list[str]
    device_ids: list[str]
    lamps: dict[str, LibreveeLamp]
    mode: str
    spec: StreamSpec
    name: str | None
    start_time: float
    clock_fn: Callable[[], float]
    mic_source_entity_id: str | None = None
    mic_source_lamp: LibreveeLamp | None = None
    auto_enabled_mic: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "group_id": self.group_id,
            "entity_ids": list(self.entity_ids),
            "mode": self.mode,
            "mic_source": self.mic_source_entity_id,
            "spec": self.spec.as_dict(),
            "name": self.name,
        }


class StreamSyncManager:
    """Manages active cross-room synchronized streaming groups across Librevee lamps."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._groups: dict[str, SyncGroup] = {}
        self._next_id: int = 1
        self._bg_tasks: set[asyncio.Task[None]] = set()
        self._lock = asyncio.Lock()
        # Lamps whose microphone Librevee switched on for a sync and could not switch off again
        # because they were offline; switched off when they come back (unless a group needs them).
        self._mic_restore: dict[str, LibreveeLamp] = {}
        self._mic_restore_tasks: dict[str, asyncio.Task[None]] = {}

    def _resolve_lamp(self, entity_id: str) -> tuple[str, LibreveeLamp]:
        entry = er.async_get(self.hass).async_get(entity_id)
        config_entry = (
            self.hass.config_entries.async_get_entry(entry.config_entry_id) if entry else None
        )
        lamp = getattr(config_entry, "runtime_data", None) if config_entry else None
        if entry is None or entry.platform != DOMAIN or not isinstance(lamp, LibreveeLamp):
            raise SyncValidationError("not_found", f"{entity_id} is not a Librevee lamp light")
        canonical_eid = lamp.primary_entity_id or entity_id
        return canonical_eid, lamp

    def _device_id_for_entity(self, entity_id: str) -> str | None:
        entry = er.async_get(self.hass).async_get(entity_id)
        config_entry = (
            self.hass.config_entries.async_get_entry(entry.config_entry_id) if entry else None
        )
        lamp = getattr(config_entry, "runtime_data", None) if config_entry else None
        return lamp.device_id if isinstance(lamp, LibreveeLamp) else None

    def group_of(self, device_id: str) -> SyncGroup | None:
        """The running group of a lamp, as a copy that later changes to the group do not touch."""
        for grp in self._groups.values():
            if device_id in grp.device_ids and len(grp.device_ids) > 1:
                return replace(
                    grp, entity_ids=list(grp.entity_ids), device_ids=list(grp.device_ids), lamps=dict(grp.lamps)
                )
        return None

    async def async_rejoin(self, group: SyncGroup) -> None:
        """Put a lamp that a preview took out back in step, unless one of the lamps shows something else now."""
        async with self._lock:
            spec = group.spec.as_dict()
            for lamp in group.lamps.values():
                running = lamp.stream_runner.active_spec
                if not lamp.connected or running is None or running.as_dict() != spec:
                    return
            try:
                await self._async_start_sync_locked(
                    group.entity_ids,
                    group.spec,
                    mode=group.mode,
                    mic_source_entity_id=group.mic_source_entity_id,
                    name=group.name,
                    clock_fn=group.clock_fn,
                )
            except HomeAssistantError as err:
                _LOGGER.debug("Lamps stay out of sync after a preview: %s", err)

    def _mic_in_use_by_other_group(
        self, mic_device_id: str, exclude_group_id: str | None = None
    ) -> bool:
        for gid, grp in self._groups.items():
            if gid == exclude_group_id:
                continue
            if grp.mic_source_lamp is not None and grp.mic_source_lamp.device_id == mic_device_id:
                return True
        return False

    async def _async_disable_mic_quietly(self, lamp: LibreveeLamp) -> None:
        if not lamp.connected:
            self._mic_restore[lamp.device_id] = lamp
            return
        try:
            await lamp.async_set_microphone(False)
        except Exception as err:  # noqa: BLE001 - best-effort cleanup on disconnect/teardown
            _LOGGER.debug("Skipping auto-mic disable for %s: %s", lamp.name, err)
            self._mic_restore[lamp.device_id] = lamp

    @callback
    def on_lamp_connected(self, lamp: LibreveeLamp) -> None:
        """A lamp came back: its microphone has to match what the syncs need, see `_async_settle_mic`."""
        device_id = lamp.device_id
        if device_id in self._mic_restore:
            self._mic_restore[device_id] = lamp  # it may have been reloaded since the sync
        elif not self._mic_in_use_by_other_group(device_id):
            return
        running = self._mic_restore_tasks.get(device_id)
        if running is not None and not running.done():
            return
        task = self.hass.async_create_background_task(
            self._async_settle_mic(device_id), f"librevee-sync-mic-{device_id}"
        )
        self._mic_restore_tasks[device_id] = task
        task.add_done_callback(lambda _t, d=device_id: self._mic_restore_tasks.pop(d, None))

    async def _async_settle_mic(self, device_id: str) -> None:
        """After a lamp came back: its microphone on if a running sync listens to it (a reboot switches
        it off), off if only a sync that has ended wanted it on."""
        for _ in range(MIC_RESTORE_TRIES):
            await asyncio.sleep(MIC_RESTORE_RETRY_S)  # first let the lamp report how it stands
            source = next(
                (
                    grp.mic_source_lamp
                    for grp in self._groups.values()
                    if grp.mic_source_lamp is not None and grp.mic_source_lamp.device_id == device_id
                ),
                None,
            )
            lamp = source or self._mic_restore.get(device_id)
            if lamp is None:
                return
            if not lamp.connected or not lamp.controller_patched or lamp.microphone_enabled is None:
                continue
            if lamp.microphone_enabled is not (source is not None):
                try:
                    await lamp.async_set_microphone(source is not None)
                except Exception as err:  # noqa: BLE001 - retried
                    _LOGGER.debug("Microphone of %s not settled: %s", lamp.name, err)
                    continue
            self._mic_restore.pop(device_id, None)
            return

    def _spawn_disable_mic(self, lamp: LibreveeLamp) -> None:
        task = self.hass.async_create_background_task(
            self._async_disable_mic_quietly(lamp),
            f"librevee-sync-mic-off-{lamp.device_id}",
        )
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def async_start_sync(
        self,
        entity_ids: Sequence[str],
        spec: dict[str, Any] | StreamSpec,
        *,
        mode: str = "mirror",
        mic_source_entity_id: str | None = None,
        name: str | None = None,
        clock_fn: Callable[[], float] | None = None,
    ) -> dict[str, Any]:
        """Start or live-update a synchronized HD stream across 2+ patched lamps."""
        async with self._lock:
            return await self._async_start_sync_locked(
                entity_ids,
                spec,
                mode=mode,
                mic_source_entity_id=mic_source_entity_id,
                name=name,
                clock_fn=clock_fn,
            )

    async def _async_start_sync_locked(
        self,
        entity_ids: Sequence[str],
        spec: dict[str, Any] | StreamSpec,
        *,
        mode: str = "mirror",
        mic_source_entity_id: str | None = None,
        name: str | None = None,
        clock_fn: Callable[[], float] | None = None,
    ) -> dict[str, Any]:
        clean_mode = str(mode or "mirror").strip().lower()
        if clean_mode not in SYNC_MODES:
            raise SyncValidationError(
                "invalid_format",
                f"Sync mode must be one of {', '.join(SYNC_MODES)}",
            )

        try:
            norm = normalize_stream_spec(spec)
        except ValueError as err:
            raise SyncValidationError("invalid_format", str(err)) from err

        resolved: list[tuple[str, LibreveeLamp]] = []
        seen_devices: set[str] = set()
        for raw_eid in entity_ids:
            eid, lamp = self._resolve_lamp(str(raw_eid))
            if lamp.device_id in seen_devices:
                continue
            seen_devices.add(lamp.device_id)
            resolved.append((eid, lamp))

        if len(resolved) < 2:
            raise SyncValidationError(
                "invalid_format",
                "Synced streaming requires at least 2 unique patched Librevee lamps",
            )

        for _eid, lamp in resolved:
            if not lamp.supports_hd_stream:
                raise SyncValidationError(
                    "unsupported_lamp",
                    f"{lamp.name} does not support live HD pixel streaming",
                )
            if not lamp.connected:
                raise SyncError(
                    "lamp_unavailable",
                    f"{lamp.name} is not answering on the network",
                )

        # Resolve shared microphone source only when the requested motion is `sound`.
        mic_eid: str | None = None
        mic_lamp: LibreveeLamp | None = None
        if norm.motion == "sound":
            if mic_source_entity_id:
                mic_eid, mic_lamp = self._resolve_lamp(str(mic_source_entity_id))
                if not mic_lamp.controller_patched or not (
                    mic_lamp.controller_patch_caps & PATCH_CAP_MIC
                ):
                    raise SyncValidationError(
                        "unsupported_lamp",
                        f"{mic_lamp.name} does not support hardware microphone input",
                    )
                if not mic_lamp.connected:
                    raise SyncError(
                        "lamp_unavailable",
                        f"{mic_lamp.name} is not answering on the network",
                    )
            else:
                for cand_eid, cand_lamp in resolved:
                    if cand_lamp.controller_patched and (
                        cand_lamp.controller_patch_caps & PATCH_CAP_MIC
                    ):
                        mic_eid, mic_lamp = cand_eid, cand_lamp
                        break
                if mic_lamp is None:
                    raise SyncValidationError(
                        "unsupported_lamp",
                        "No lamp in the sync group supports hardware microphone input",
                    )

        new_device_ids = [lamp.device_id for _eid, lamp in resolved]
        new_device_set = set(new_device_ids)

        # Switch the shared microphone on before touching any group: if the lamp refuses, the running
        # sync stays as it is (detaching first would leave its lamps streaming with no group).
        newly_enabled_mic = False
        owed_restore = False
        if mic_lamp is not None:
            owed_lamp = self._mic_restore.pop(mic_lamp.device_id, None)
            owed_restore = owed_lamp is not None
            if mic_lamp.microphone_enabled is not True:
                try:
                    await mic_lamp.async_set_microphone(True)
                except Exception:
                    if owed_lamp is not None:
                        self._spawn_disable_mic(owed_lamp)
                    raise
                newly_enabled_mic = True

        # Cleanly detach these lamps from any previous sync groups, preserving master clock
        # on in-place live updates and transferring auto-enabled mic ownership seamlessly.
        preserved_group_id: str | None = None
        preserved_start_time: float | None = None
        preserved_clock: Callable[[], float] | None = None
        inherited_auto_mic = False
        candidate_mic_releases: dict[str, LibreveeLamp] = {}

        for gid in list(self._groups):
            grp = self._groups[gid]
            if not (set(grp.device_ids) & new_device_set):
                continue
            if grp.device_ids == new_device_ids:
                preserved_group_id = grp.group_id
                preserved_start_time = grp.start_time
                preserved_clock = grp.clock_fn
            remaining_eids: list[str] = []
            remaining_devs: list[str] = []
            remaining_lamps: dict[str, LibreveeLamp] = {}
            for e, d in zip(grp.entity_ids, grp.device_ids):
                if d not in new_device_set:
                    remaining_eids.append(e)
                    remaining_devs.append(d)
                    remaining_lamps[e] = grp.lamps[e]
            if len(remaining_devs) < 2:
                self._groups.pop(gid, None)
                for rem_lamp in remaining_lamps.values():
                    rem_lamp.stream_runner.clear_shared_mic()
                if grp.auto_enabled_mic and grp.mic_source_lamp is not None:
                    if mic_lamp is not None and grp.mic_source_lamp.device_id == mic_lamp.device_id:
                        inherited_auto_mic = True
                    else:
                        candidate_mic_releases[grp.mic_source_lamp.device_id] = grp.mic_source_lamp
            else:
                grp.entity_ids = remaining_eids
                grp.device_ids = remaining_devs
                grp.lamps = remaining_lamps

        for mic_dev_id, old_mic_lamp in candidate_mic_releases.items():
            if not self._mic_in_use_by_other_group(mic_dev_id):
                await self._async_disable_mic_quietly(old_mic_lamp)

        # A microphone left on by an earlier sync (owed restore) is now this group's to switch off.
        auto_enabled_mic = inherited_auto_mic or newly_enabled_mic or owed_restore

        mic_reader: Callable[[], tuple[int, int, bool]] | None = None
        if mic_lamp is not None:
            src_lamp = mic_lamp

            def _read_mic() -> tuple[int, int, bool]:
                if not src_lamp.connected:
                    return (0, 0, False)
                return (
                    src_lamp.microphone_level or 0,
                    src_lamp.microphone_peak or 0,
                    bool(src_lamp.microphone_beat),
                )

            mic_reader = _read_mic

        if clock_fn is not None:
            active_clock = clock_fn
            t0 = time.monotonic()
        elif preserved_clock is not None and preserved_start_time is not None:
            active_clock = preserved_clock
            t0 = preserved_start_time
        else:
            t0 = time.monotonic()

            def _master_clock(start: float = t0) -> float:
                return time.monotonic() - start

            active_clock = _master_clock

        if preserved_group_id is not None:
            group_id = preserved_group_id
        else:
            group_id = f"sync_{self._next_id}"
            self._next_id += 1

        clean_name = (name or "").strip()[:60] or None
        group = SyncGroup(
            group_id=group_id,
            entity_ids=[eid for eid, _lamp in resolved],
            device_ids=new_device_ids,
            lamps={eid: lamp for eid, lamp in resolved},
            mode=clean_mode,
            spec=norm,
            name=clean_name,
            start_time=t0,
            clock_fn=active_clock,
            mic_source_entity_id=mic_eid,
            mic_source_lamp=mic_lamp,
            auto_enabled_mic=auto_enabled_mic,
        )
        self._groups[group_id] = group

        count = len(resolved)
        tasks = []
        for idx, (_eid, lamp) in enumerate(resolved):
            phase_offset, hue_shift_deg = compute_sync_offsets(clean_mode, idx, count)
            tasks.append(
                lamp.async_start_stream_effect(
                    norm,
                    name=clean_name,
                    phase_offset=phase_offset,
                    hue_shift_deg=hue_shift_deg,
                    clock_fn=active_clock,
                    mic_reader=mic_reader,
                    _from_sync=True,
                )
            )

        try:
            await asyncio.gather(*tasks)
        except Exception:
            self._groups.pop(group_id, None)
            for _eid, lamp in resolved:
                lamp.stream_runner.clear_shared_mic()
            await asyncio.gather(
                *(
                    lamp.async_stop_stream_effect(send_stop=True, _from_sync=True)
                    for _eid, lamp in resolved
                    if lamp.stream_runner.active
                ),
                return_exceptions=True,
            )
            if (
                auto_enabled_mic
                and mic_lamp is not None
                and not self._mic_in_use_by_other_group(mic_lamp.device_id)
            ):
                await self._async_disable_mic_quietly(mic_lamp)
            raise

        # Reconcile any synchronous mid-start detach/disconnect callbacks that fired during gather.
        if self._groups.get(group_id) is not group:
            for _eid, lamp in resolved:
                lamp.stream_runner.clear_shared_mic()
        else:
            active_devs = set(group.device_ids)
            for _eid, lamp in resolved:
                if lamp.device_id not in active_devs:
                    lamp.stream_runner.clear_shared_mic()
            if group.mic_source_lamp is None:
                for rem_lamp in group.lamps.values():
                    rem_lamp.stream_runner.clear_shared_mic()

        return group.as_dict()

    def _detach_sync_core(
        self, entity_id: str, *, device_id: str | None = None
    ) -> tuple[LibreveeLamp | None, list[LibreveeLamp]]:
        """Synchronously detach one lamp from its sync group; return `(lamp, mics_to_disable)`."""
        target_dev = device_id or self._device_id_for_entity(entity_id)
        detached_lamp: LibreveeLamp | None = None
        mics_to_disable: list[LibreveeLamp] = []

        for gid in list(self._groups):
            grp = self._groups[gid]
            match_idx: int | None = None
            for idx, (e, d) in enumerate(zip(grp.entity_ids, grp.device_ids)):
                if e == entity_id or d == entity_id or (target_dev is not None and d == target_dev):
                    match_idx = idx
                    break
            if match_idx is None:
                continue

            removed_eid = grp.entity_ids.pop(match_idx)
            removed_dev = grp.device_ids.pop(match_idx)
            detached_lamp = grp.lamps.pop(removed_eid, None)
            if detached_lamp is not None:
                detached_lamp.stream_runner.clear_shared_mic()

            # A last lamp that moves to the sound keeps the group's microphone until its look ends.
            listening = grp.spec.motion == "sound" and grp.mic_source_lamp is not None
            if len(grp.device_ids) < (1 if listening else 2):
                self._groups.pop(gid, None)
                # Remaining single lamp stays smoothly running on its own; clear any shared mic.
                for rem_lamp in grp.lamps.values():
                    rem_lamp.stream_runner.clear_shared_mic()
                if grp.auto_enabled_mic and grp.mic_source_lamp is not None:
                    if not self._mic_in_use_by_other_group(grp.mic_source_lamp.device_id):
                        mics_to_disable.append(grp.mic_source_lamp)
            else:
                # 2+ lamps still synced: if the detached lamp was the mic source, keep reading
                # while it remains connected, or release gracefully if disconnected.
                if (
                    grp.mic_source_lamp is not None
                    and grp.mic_source_lamp.device_id == removed_dev
                    and not grp.mic_source_lamp.connected
                ):
                    if grp.auto_enabled_mic:
                        self._mic_restore[grp.mic_source_lamp.device_id] = grp.mic_source_lamp
                    grp.auto_enabled_mic = False
                    grp.mic_source_lamp = None
                    grp.mic_source_entity_id = None
                    for rem_lamp in grp.lamps.values():
                        rem_lamp.stream_runner.clear_shared_mic()
                    if len(grp.device_ids) < 2:
                        self._groups.pop(gid, None)
            break

        return detached_lamp, mics_to_disable

    @callback
    def detach_lamp_now(self, entity_id: str, *, device_id: str | None = None) -> bool:
        """Synchronously detach one lamp (used from @callback handlers like RF/buttons)."""
        detached_lamp, mics_to_disable = self._detach_sync_core(entity_id, device_id=device_id)
        for mic_lamp in mics_to_disable:
            self._spawn_disable_mic(mic_lamp)
        return detached_lamp is not None

    def _drop_mic_source(self, device_id: str) -> list[LibreveeLamp]:
        """Stop every group reading this lamp's microphone; return the lamp if a sync had switched it on."""
        owed: list[LibreveeLamp] = []
        for gid, grp in list(self._groups.items()):
            if grp.mic_source_lamp is not None and grp.mic_source_lamp.device_id == device_id:
                if grp.auto_enabled_mic:
                    owed.append(grp.mic_source_lamp)
                grp.auto_enabled_mic = False
                grp.mic_source_lamp = None
                grp.mic_source_entity_id = None
                for rem_lamp in grp.lamps.values():
                    rem_lamp.stream_runner.clear_shared_mic()
                if len(grp.device_ids) < 2:
                    self._groups.pop(gid, None)
        return owed

    async def async_release_lamp(self, lamp: LibreveeLamp) -> None:
        """Before a lamp is unloaded: leave its group and give back a microphone a sync switched on."""
        async with self._lock:
            _detached, owed = self._detach_sync_core(
                lamp.primary_entity_id or lamp.device_id, device_id=lamp.device_id
            )
            owed += self._drop_mic_source(lamp.device_id)
            if owed or lamp.device_id in self._mic_restore:
                self._mic_restore.pop(lamp.device_id, None)
                await self._async_disable_mic_quietly(lamp)

    async def async_detach_lamp(
        self,
        entity_id: str,
        *,
        send_stop: bool = False,
        device_id: str | None = None,
    ) -> bool:
        """Detach one lamp from its sync group, optionally stopping its stream and releasing mic."""
        async with self._lock:
            detached_lamp, mics_to_disable = self._detach_sync_core(entity_id, device_id=device_id)
            if send_stop and detached_lamp is not None:
                await detached_lamp.async_stop_stream_effect(send_stop=True, _from_sync=True)
            for mic_lamp in mics_to_disable:
                await self._async_disable_mic_quietly(mic_lamp)
            return detached_lamp is not None

    async def async_stop_sync(self, entity_id: str | None = None) -> dict[str, Any]:
        """Stop the sync group containing `entity_id`, or all active sync groups if `None`."""
        async with self._lock:
            target_dev = self._device_id_for_entity(entity_id) if entity_id else None
            removed: list[SyncGroup] = []
            for gid in list(self._groups):
                grp = self._groups[gid]
                if entity_id is None or (
                    entity_id in grp.entity_ids
                    or entity_id in grp.device_ids
                    or (target_dev is not None and target_dev in grp.device_ids)
                ):
                    removed.append(self._groups.pop(gid))

            if not removed:
                return {"stopped": False, "stopped_groups": []}

            lamps_to_stop: dict[str, LibreveeLamp] = {}
            mics_to_disable: dict[str, LibreveeLamp] = {}
            for grp in removed:
                for lamp in grp.lamps.values():
                    lamps_to_stop[lamp.device_id] = lamp
                if grp.auto_enabled_mic and grp.mic_source_lamp is not None:
                    if not self._mic_in_use_by_other_group(grp.mic_source_lamp.device_id):
                        mics_to_disable[grp.mic_source_lamp.device_id] = grp.mic_source_lamp

            await asyncio.gather(
                *(
                    lamp.async_stop_stream_effect(send_stop=True, _from_sync=True)
                    for lamp in lamps_to_stop.values()
                ),
                return_exceptions=True,
            )
            for mic_lamp in mics_to_disable.values():
                await self._async_disable_mic_quietly(mic_lamp)

            return {
                "stopped": True,
                "stopped_groups": [grp.group_id for grp in removed],
            }

    def status(self, entity_id: str | None = None) -> dict[str, Any]:
        """Return `{active: bool, groups: [...]}` for one lamp or all active sync groups."""
        if entity_id is None:
            groups = list(self._groups.values())
        else:
            target_dev = self._device_id_for_entity(entity_id)
            groups = [
                grp
                for grp in self._groups.values()
                if entity_id in grp.entity_ids
                or entity_id in grp.device_ids
                or (target_dev is not None and target_dev in grp.device_ids)
            ]
        groups = [grp for grp in groups if len(grp.device_ids) > 1]  # not a last lamp keeping the microphone
        return {
            "active": bool(groups),
            "groups": [grp.as_dict() for grp in groups],
        }
