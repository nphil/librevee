"""Following an ESPHome-mode lamp to a new IP address.

Three channels name candidate addresses: mDNS and DHCP discovery flows (`config_flow.py`), and a DDP
config query broadcast while a lamp is unreachable, for the case where neither was heard (the lamp
moved while Home Assistant was down, or its firmware answers no mDNS). Every candidate takes the
same path: a one-shot encrypted connection with the lamp's own key, whose device_info MAC must be
this lamp's, before the address is adopted.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
import json
import logging
from typing import Any

from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

DDP_PORT = 4048
# DDP v1 query for the JSON config (id 0xFB), no payload: what WLED and xLights send.
DDP_CONFIG_QUERY = bytes((0x42, 0, 0, 0xFB, 0, 0, 0, 0, 0, 0))
FIRST_QUERY_S = 10.0
QUERY_INTERVAL_S = 60.0
REPLY_WINDOW_S = 2.0
MAX_DATAGRAMS = 64
MAX_REPLY_BYTES = 512
# A DHCP request is seen before the lamp's API server listens, so announced addresses get retries.
PROBE_DELAYS_S = (0.0, 5.0, 20.0)
MAX_CANDIDATES = 8

_FINDER_KEY = f"{DOMAIN}_lamp_finder"
_PENDING_KEY = f"{DOMAIN}_pending_addresses"


def parse_config_reply(data: bytes) -> str | None:
    """The model of a Librevee lamp's DDP config reply, or `None` for anything else."""
    if not 10 < len(data) <= MAX_REPLY_BYTES:
        return None
    if data[0] & 0xC4 != 0x44 or data[3] != 0xFB:  # version 1, reply, config id
        return None
    try:
        config = json.loads(data[10 : 10 + int.from_bytes(data[8:10], "big")])["config"]
        if config["man"] != "Librevee":
            return None
        model = config["mod"]
    except (ValueError, TypeError, KeyError):
        return None
    return model if isinstance(model, str) else None


async def async_ddp_query(
    addresses: list[str], port: int = DDP_PORT, window: float = REPLY_WINDOW_S
) -> dict[str, str]:
    """Broadcast one config query from an ephemeral port; `{address: model}` of the lamps that answered."""
    found: dict[str, str] = {}

    class _Replies(asyncio.DatagramProtocol):
        seen = 0

        def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
            self.seen += 1
            if self.seen <= MAX_DATAGRAMS and (model := parse_config_reply(data)) is not None:
                found[addr[0]] = model

    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        _Replies, local_addr=("0.0.0.0", 0), allow_broadcast=True
    )
    try:
        for address in addresses:
            transport.sendto(DDP_CONFIG_QUERY, (address, port))
        await asyncio.sleep(window)
    finally:
        transport.close()
    return found


class LampFinder:
    """One broadcast lookup shared by every unreachable ESPHome-mode lamp."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        query: Callable[[], Awaitable[dict[str, str]]] | None = None,
        first: float = FIRST_QUERY_S,
        interval: float = QUERY_INTERVAL_S,
    ) -> None:
        self.hass = hass
        self._query = query or self._broadcast
        self._first = first
        self._interval = interval
        self._lamps: set[Any] = set()
        self._due: dict[Any, float] = {}
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    @callback
    def add(self, lamp: Any) -> None:
        self._lamps.add(lamp)

    @callback
    def remove(self, lamp: Any) -> None:
        self._lamps.discard(lamp)
        self.found(lamp)

    @callback
    def lost(self, lamp: Any) -> None:
        if lamp not in self._lamps or lamp in self._due:
            return
        self._due[lamp] = asyncio.get_running_loop().time() + self._first
        self._wake.set()
        if self._task is None or self._task.done():
            self._task = self.hass.async_create_background_task(self._run(), "librevee_lamp_finder")

    @callback
    def found(self, lamp: Any) -> None:
        if self._due.pop(lamp, None) is not None and not self._due and self._task is not None:
            self._task.cancel()
            self._task = None

    async def _broadcast(self) -> dict[str, str]:
        from homeassistant.components.network import async_get_ipv4_broadcast_addresses

        addresses = await async_get_ipv4_broadcast_addresses(self.hass)
        return await async_ddp_query([str(address) for address in addresses])

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while self._due:
            now = loop.time()
            next_due = min(self._due.values())
            if next_due > now:
                self._wake.clear()
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), next_due - now)
                continue
            ripe = [lamp for lamp, when in self._due.items() if when <= now]
            for lamp in ripe:
                self._due[lamp] = now + self._interval
            # A lamp whose API connection is up (only its controller is quiet) is not lost.
            if not any(lamp.api_lost for lamp in ripe):
                continue
            try:
                replies = await self._query()
            except OSError as err:
                _LOGGER.debug("Lamp lookup broadcast failed: %s", err)
                continue
            taken = {lamp.host for lamp in self._lamps if not lamp.api_lost}
            for lamp in list(self._due):
                if not lamp.api_lost:
                    continue
                for ip, model in replies.items():
                    if model == lamp.sku and ip not in taken:
                        lamp.offer_address(ip, retry=False)


@callback
def async_get_finder(hass: HomeAssistant) -> LampFinder:
    if (finder := hass.data.get(_FINDER_KEY)) is None:
        finder = hass.data[_FINDER_KEY] = LampFinder(hass)
    return finder


class AddressFollower:
    """Verifies candidate addresses for one lamp, one connection at a time."""

    def __init__(
        self,
        hass: HomeAssistant,
        probe: Callable[[str], Awaitable[str | None]],
        current: Callable[[], str],
        mac: Callable[[], str | None],
        adopt: Callable[[str], None],
        *,
        delays: tuple[float, ...] = PROBE_DELAYS_S,
    ) -> None:
        self.hass = hass
        self._probe = probe
        self._current = current
        self._mac = mac
        self._adopt = adopt
        self.delays = delays
        self._lock = asyncio.Lock()
        self._candidates: dict[str, asyncio.Task[None]] = {}

    @callback
    def offer(self, ip: str, *, retry: bool = True) -> None:
        if self._mac() is None or ip in self._candidates or len(self._candidates) >= MAX_CANDIDATES:
            return
        self._candidates[ip] = self.hass.async_create_background_task(
            self._verify(ip, self.delays if retry else (0.0,)), "librevee_lamp_address"
        )

    async def _verify(self, ip: str, delays: tuple[float, ...]) -> None:
        try:
            for delay in delays:
                await asyncio.sleep(delay)
                async with self._lock:
                    if ip == self._current():
                        return
                    mac = await self._probe(ip)
                    if mac == self._mac():
                        self._adopt(ip)
                        return
                if mac is not None:  # another device answered there
                    _LOGGER.debug("Lamp %s is not at %s: that device is %s", self._mac(), ip, mac)
                    return
        finally:
            self._candidates.pop(ip, None)

    async def async_stop(self) -> None:
        tasks = list(self._candidates.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._candidates.clear()


@callback
def async_offer(hass: HomeAssistant, entry_id: str, lamp: Any, ip: str) -> None:
    """Hand an announced address to the lamp, or keep it until the lamp's entry is set up."""
    if lamp is not None:
        lamp.offer_address(ip)
    else:
        hass.data.setdefault(_PENDING_KEY, {})[entry_id] = ip


@callback
def async_take_pending(hass: HomeAssistant, entry_id: str) -> str | None:
    return hass.data.get(_PENDING_KEY, {}).pop(entry_id, None)
