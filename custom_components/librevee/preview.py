"""A temporary preview: play something on the lamp, then put the lamp back as it was.

One `LampPreview` per lamp (`lamp.preview`). It keeps the lamp's state from before the FIRST
preview, so a second preview replaces the first one without losing the way back. The revert is
a timer in Home Assistant, so it happens even when the browser that asked has closed.

A preview ends in one of four ways:

* the time runs out, or `stop`: the lamp is put back (`LibreveeLamp.async_restore`);
* `keep`: what plays stays;
* the user changes anything (a light, a select, a service, a switch, the power button on the
  lamp): that change stays and nothing is put back;
* Home Assistant stops or the lamp entry unloads: put back first.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
import logging
from typing import TYPE_CHECKING, Any
import uuid

from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

if TYPE_CHECKING:
    from .lamp import LampState, LibreveeLamp
    from .stream_sync import SyncGroup

_LOGGER = logging.getLogger(__name__)

DEFAULT_SECONDS = 20
MAX_SECONDS = 120
POWER_GRACE_S = 5.0  # after our own commands, a lamp report that disagrees is not a user


@dataclass
class _Session:
    preview_id: str
    name: str
    until: datetime
    snapshot: LampState
    applied_at: float
    motor: tuple[str, int, int] | None = None
    sync: SyncGroup | None = None  # the synced group the preview took the lamp out of


class LampPreview:
    def __init__(self, lamp: LibreveeLamp) -> None:
        self._lamp = lamp
        self._session: _Session | None = None
        self._cancel: CALLBACK_TYPE | None = None
        self._playing = 0  # > 0 while the preview itself is changing the lamp
        # Starts and reverts one after the other: a second start while the first is still being sent
        # would otherwise remember the first preview as the state to go back to.
        self._lock = asyncio.Lock()

    @property
    def active(self) -> bool:
        return self._session is not None

    @property
    def preview_id(self) -> str | None:
        return self._session.preview_id if self._session else None

    @property
    def info(self) -> dict[str, Any] | None:
        """For the light's `preview` attribute."""
        s = self._session
        return None if s is None else {"name": s.name, "until": s.until.isoformat()}

    # -- start, keep, stop ---------------------------------------------------------------

    async def async_start(
        self, name: str, play: Callable[[], Awaitable[None]], seconds: int = DEFAULT_SECONDS
    ) -> tuple[str, str]:
        """Play an item and arm the revert. Returns `(preview_id, until)`.

        `play` must already have checked everything that can be refused. The state from before
        the first preview is kept: a new preview replaces a running one."""
        from .lamp import LampState

        seconds = max(1, min(MAX_SECONDS, int(seconds)))
        lamp = self._lamp
        async with self._lock:
            before = self._session
            if before is not None:
                snapshot, motor, sync = before.snapshot, before.motor, before.sync
            else:
                snapshot = LampState.from_dict(lamp.state.as_dict())
                motor = (
                    (lamp.motor_mode, lamp.motor_freq_hz, lamp.motor_osc_period_s)
                    if lamp.supports_motor_control
                    else None
                )
                sync_mgr = lamp.hass.data.get("librevee_sync")
                sync = sync_mgr.group_of(lamp.device_id) if sync_mgr is not None else None
            self._playing += 1
            try:
                await play()
            finally:
                self._playing -= 1
            self._disarm()
            session = _Session(
                uuid.uuid4().hex,
                name,
                dt_util.utcnow() + timedelta(seconds=seconds),
                snapshot,
                lamp.hass.loop.time(),
                motor,
                sync,
            )
            self._session = session
            self._cancel = async_call_later(lamp.hass, seconds, partial(self._expired, session.preview_id))
            lamp.commit()
            return session.preview_id, session.until.isoformat()

    async def async_keep(self) -> bool:
        if self._session is None:
            return False
        self._disarm()
        self._session = None
        self._lamp.commit()
        return True

    async def async_stop(self, preview_id: str | None = None) -> bool:
        """Put the lamp back now (only if `preview_id` still runs, when given). False when there was
        nothing to put back."""
        async with self._lock:
            session = self._session
            if session is None or (preview_id is not None and preview_id != session.preview_id):
                return False
            self._disarm()
            self._session = None
            self._playing += 1
            try:
                await self._lamp.async_restore(session.snapshot, motor=session.motor)
                if session.sync is not None:
                    await self._lamp.hass.data["librevee_sync"].async_rejoin(session.sync)
            finally:
                self._playing -= 1
            return True

    async def async_shutdown(self) -> None:
        """Home Assistant is stopping or the entry unloads: revert, and let the commands go out."""
        if await self.async_stop():
            await self._lamp.drain()

    # -- what ends it without a revert -----------------------------------------------------

    def user_changed(self) -> None:
        """A change that did not come from the preview: keep it, forget the way back."""
        if self._session is not None and not self._playing:
            self._disarm()
            self._session = None

    def lamp_reported_power(self, on: bool) -> None:
        """The lamp says it is on/off. A difference from what we set, some time after our own
        commands, is someone using the lamp's own button or the Govee app."""
        s = self._session
        if s is None or self._playing:
            return
        if self._lamp.state.power is not on and self._lamp.hass.loop.time() - s.applied_at > POWER_GRACE_S:
            self.user_changed()

    # -- timer -----------------------------------------------------------------------------

    def _disarm(self) -> None:
        if self._cancel is not None:
            self._cancel()
            self._cancel = None

    @callback
    def _expired(self, preview_id: str, _now: datetime) -> None:
        self._lamp.hass.async_create_task(self.async_stop(preview_id), "librevee preview revert")
