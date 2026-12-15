"""Govee LAN API transport (UDP): discovery, per-lamp paced send queue, status polling.

Ports: scan is sent to the multicast group `239.255.255.250:4001` (and unicast to known
IPs), replies come to `4002`, commands go to `<lamp ip>:4003`. A lamp drops messages that
arrive too close together, so every lamp has its own queue: at most 12 frames per `ptReal`
message and at least 150 ms between any two messages.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable, Iterable
from dataclasses import dataclass
import json
import logging
import socket
from typing import TYPE_CHECKING, Any

from .frames import frames_to_b64

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

MULTICAST_GROUP = "239.255.255.250"
SCAN_PORT = 4001
LISTEN_PORT = 4002
COMMAND_PORT = 4003

MAX_FRAMES_PER_MESSAGE = 12
MIN_MESSAGE_INTERVAL_S = 0.15
DEFAULT_POLL_INTERVAL_S = 30.0
POST_COMMAND_STATUS_DELAY_S = 1.0
MAX_MISSED_POLLS = 3

SCAN_MESSAGE = {"msg": {"cmd": "scan", "data": {"account_topic": "reserve"}}}


@dataclass(frozen=True)
class LanDevice:
    """One lamp as it answered a `scan`."""

    ip: str
    device_id: str
    sku: str
    ble_hw: str = ""
    ble_sw: str = ""
    wifi_hw: str = ""
    wifi_sw: str = ""

    @property
    def versions(self) -> dict[str, str]:
        return {
            "ble_hw": self.ble_hw,
            "ble_sw": self.ble_sw,
            "wifi_hw": self.wifi_hw,
            "wifi_sw": self.wifi_sw,
        }


def message(cmd: str, data: dict[str, Any]) -> dict[str, Any]:
    return {"msg": {"cmd": cmd, "data": data}}


def msg_turn(on: bool) -> dict[str, Any]:
    return message("turn", {"value": 1 if on else 0})


def msg_brightness(pct: int) -> dict[str, Any]:
    return message("brightness", {"value": max(1, min(100, int(pct)))})


def msg_color(rgb: tuple[int, int, int], kelvin: int | None) -> dict[str, Any]:
    """`colorwc`: RGB (kelvin 0) or white (RGB zeroed): sending both makes the lamp pick one."""
    if kelvin:
        r = g = b = 0
    else:
        r, g, b = rgb
        kelvin = 0
    return message(
        "colorwc", {"color": {"r": int(r), "g": int(g), "b": int(b)}, "colorTemInKelvin": int(kelvin)}
    )


def msg_status() -> dict[str, Any]:
    return message("devStatus", {})


def msg_ptreal(frames: list[bytes]) -> dict[str, Any]:
    return message("ptReal", {"command": frames_to_b64(frames)})


def _parse_scan(data: dict[str, Any], source_ip: str) -> LanDevice | None:
    device_id = data.get("device")
    sku = data.get("sku")
    if not device_id or not sku:
        return None
    return LanDevice(
        ip=str(data.get("ip") or source_ip),
        device_id=str(device_id),
        sku=str(sku),
        ble_hw=str(data.get("bleVersionHard", "")),
        ble_sw=str(data.get("bleVersionSoft", "")),
        wifi_hw=str(data.get("wifiVersionHard", "")),
        wifi_sw=str(data.get("wifiVersionSoft", "")),
    )


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, handler: Callable[[bytes, tuple[str, int]], None]) -> None:
        self._handler = handler

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self._handler(data, addr)

    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("UDP error: %s", exc)


class LanClient:
    """Shared UDP sockets: one receive socket on 4002 and one private send socket.

    Replies are accepted on either, so it works whether a lamp answers to port 4002 or to
    the sender's port. Ports and multicast are parameters so tests can run on loopback.
    """

    def __init__(
        self,
        *,
        scan_port: int = SCAN_PORT,
        listen_port: int = LISTEN_PORT,
        command_port: int = COMMAND_PORT,
        multicast_group: str | None = MULTICAST_GROUP,
        interfaces: Iterable[str] = (),
        bind_host: str = "",
    ) -> None:
        self.scan_port = scan_port
        self.listen_port = listen_port
        self.command_port = command_port
        self.multicast_group = multicast_group
        self.interfaces = tuple(interfaces)
        self._bind_host = bind_host
        self._send_transport: asyncio.DatagramTransport | None = None
        self._listen_transport: asyncio.DatagramTransport | None = None
        self._lamps: dict[str, LanLamp] = {}
        self._scan_listeners: list[Callable[[LanDevice], None]] = []

    @property
    def started(self) -> bool:
        return self._send_transport is not None

    async def async_start(self) -> None:
        if self.started:
            return
        loop = asyncio.get_running_loop()
        send_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        send_sock.setblocking(False)
        send_sock.bind((self._bind_host, 0))
        self._send_transport, _ = await loop.create_datagram_endpoint(
            lambda: _Protocol(self._on_datagram), sock=send_sock
        )
        listen_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            listen_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                listen_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            listen_sock.setblocking(False)
            listen_sock.bind((self._bind_host, self.listen_port))
            self._join_multicast(listen_sock)
            self._listen_transport, _ = await loop.create_datagram_endpoint(
                lambda: _Protocol(self._on_datagram), sock=listen_sock
            )
        except OSError as err:
            listen_sock.close()
            _LOGGER.warning(
                "Cannot listen on UDP %s (%s); lamp replies only arrive on the private socket",
                self.listen_port,
                err,
            )

    def _join_multicast(self, sock: socket.socket) -> None:
        if not self.multicast_group:
            return
        for iface in self.interfaces or ("0.0.0.0",):
            try:
                mreq = socket.inet_aton(self.multicast_group) + socket.inet_aton(iface)
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            except OSError as err:
                _LOGGER.debug("Cannot join multicast on %s: %s", iface, err)

    async def async_stop(self) -> None:
        for lamp in list(self._lamps.values()):
            await lamp.async_stop()
        for transport in (self._send_transport, self._listen_transport):
            if transport is not None:
                transport.close()
        self._send_transport = self._listen_transport = None

    # -- registry of lamps ---------------------------------------------------------------

    def register(self, lamp: LanLamp) -> None:
        self._lamps[lamp.ip] = lamp

    def unregister(self, lamp: LanLamp) -> None:
        if self._lamps.get(lamp.ip) is lamp:
            del self._lamps[lamp.ip]

    # -- sending -------------------------------------------------------------------------

    def send(self, ip: str, payload: dict[str, Any], port: int | None = None) -> None:
        if self._send_transport is None:
            raise RuntimeError("LAN client not started")
        data = json.dumps(payload, separators=(",", ":")).encode()
        self._send_transport.sendto(data, (ip, port or self.command_port))

    def _send_scan(self, targets: Iterable[str]) -> None:
        if self._send_transport is None:
            raise RuntimeError("LAN client not started")
        data = json.dumps(SCAN_MESSAGE, separators=(",", ":")).encode()
        for ip in targets:
            self._send_transport.sendto(data, (ip, self.scan_port))
        if self.multicast_group:
            sock = self._send_transport.get_extra_info("socket")
            for iface in self.interfaces or (None,):
                try:
                    if iface is not None and sock is not None:
                        sock.setsockopt(
                            socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(iface)
                        )
                    self._send_transport.sendto(data, (self.multicast_group, self.scan_port))
                except OSError as err:
                    _LOGGER.debug("Multicast scan via %s failed: %s", iface, err)

    async def async_scan(
        self, timeout: float = 3.0, targets: Iterable[str] = ()
    ) -> dict[str, LanDevice]:
        """Multicast scan plus unicast to `targets`; returns the lamps heard, by device id."""
        targets = tuple(targets)
        found: dict[str, LanDevice] = {}

        def _heard(device: LanDevice) -> None:
            found[device.device_id] = device

        self._scan_listeners.append(_heard)
        try:
            self._send_scan(targets)
            await asyncio.sleep(timeout / 2)
            self._send_scan(targets)
            await asyncio.sleep(timeout / 2)
        finally:
            self._scan_listeners.remove(_heard)
        return found

    # -- receiving -----------------------------------------------------------------------

    def _on_datagram(self, raw: bytes, addr: tuple[str, int]) -> None:
        try:
            obj = json.loads(raw)
            msg = obj["msg"]
            cmd = msg["cmd"]
            data = msg.get("data") or {}
        except (ValueError, KeyError, TypeError):
            return
        if not isinstance(data, dict):
            return
        lamp = self._lamps.get(addr[0])
        if cmd == "scan":
            device = _parse_scan(data, addr[0])
            if device is None:
                return
            if lamp is not None:
                lamp.note_seen(device)
            for listener in list(self._scan_listeners):
                listener(device)
        elif cmd == "devStatus" and lamp is not None:
            lamp.handle_status(data)


@dataclass
class _Item:
    kind: str  # "msg" | "frames" | "status"
    payload: Any
    key: str | None = None
    started: bool = False


class LanLamp:
    """One lamp: paced send queue, devStatus polling and connectivity tracking."""

    def __init__(
        self,
        client: LanClient,
        ip: str,
        *,
        poll_interval: float = DEFAULT_POLL_INTERVAL_S,
        min_interval: float = MIN_MESSAGE_INTERVAL_S,
        max_frames: int = MAX_FRAMES_PER_MESSAGE,
        max_missed_polls: int = MAX_MISSED_POLLS,
        post_command_status_delay: float = POST_COMMAND_STATUS_DELAY_S,
        on_status: Callable[[dict[str, Any]], None] | None = None,
        on_connected: Callable[[bool], None] | None = None,
        on_seen: Callable[[LanDevice], None] | None = None,
    ) -> None:
        self._client = client
        self._ip = ip
        self.poll_interval = poll_interval
        self._min_interval = min_interval
        self._max_frames = max_frames
        self._max_missed = max_missed_polls
        self._post_delay = post_command_status_delay
        self._on_status = on_status
        self._on_connected = on_connected
        self._on_seen = on_seen
        self.connected = False
        self.last_command_at: float | None = None
        self._queue: list[_Item] = []
        self._wake = asyncio.Event()
        self._last_sent = float("-inf")
        self._pending_status = False
        self._missed = 0
        self._status_timer: asyncio.TimerHandle | None = None
        self._first_reply = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []

    @property
    def ip(self) -> str:
        return self._ip

    def set_ip(self, ip: str) -> None:
        self._client.unregister(self)
        self._ip = ip
        self._client.register(self)

    def start(self) -> None:
        self._client.register(self)
        self._tasks = [
            asyncio.create_task(self._sender(), name=f"librevee-lan-send-{self._ip}"),
            asyncio.create_task(self._poller(), name=f"librevee-lan-poll-{self._ip}"),
        ]

    async def async_stop(self) -> None:
        self._client.unregister(self)
        if self._status_timer is not None:
            self._status_timer.cancel()
            self._status_timer = None
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._tasks = []

    async def async_wait_first_reply(self, timeout: float) -> bool:
        try:
            await asyncio.wait_for(self._first_reply.wait(), timeout)
        except TimeoutError:
            return False
        return True

    # -- queueing ------------------------------------------------------------------------

    def send_message(self, payload: dict[str, Any], key: str | None = None) -> None:
        """Queue a JSON message. A newer message with the same `key` replaces a queued one (and queues last)."""
        self._enqueue(_Item("msg", payload, key))

    def send_frames(self, frames: list[bytes], key: str | None = None) -> None:
        """Queue frames as one job, split into messages of at most 12 frames."""
        if frames:
            self._enqueue(_Item("frames", list(frames), key))

    def request_status(self) -> None:
        self._enqueue(_Item("status", None, "devStatus"))

    def _enqueue(self, item: _Item) -> None:
        if item.key is not None:
            for queued in self._queue:
                if queued.key == item.key and not queued.started:
                    if item.kind == "status":
                        return
                    # the newer one goes to the END, so the last thing asked is the last applied
                    self._queue.remove(queued)
                    break
        self._queue.append(item)
        self._wake.set()

    async def _sender(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            if not self._queue:
                self._wake.clear()
                await self._wake.wait()
                continue
            delay = self._last_sent + self._min_interval - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
                continue  # the queue may have changed while waiting
            item = self._queue[0]
            if item.kind == "frames":
                chunk = item.payload[: self._max_frames]
                item.payload = item.payload[self._max_frames :]
                item.started = True
                payload = msg_ptreal(chunk)
                if not item.payload:
                    self._queue.pop(0)
            else:
                self._queue.pop(0)
                payload = msg_status() if item.kind == "status" else item.payload
            self._last_sent = loop.time()
            try:
                self._client.send(self._ip, payload)
            except OSError as err:
                _LOGGER.debug("Send to %s failed: %s", self._ip, err)
            if item.kind == "status":
                self._pending_status = True
            else:
                self.last_command_at = self._last_sent
                self._arm_post_command_status(loop)

    def _arm_post_command_status(self, loop: asyncio.AbstractEventLoop) -> None:
        if self._status_timer is not None:
            self._status_timer.cancel()
        self._status_timer = loop.call_later(self._post_delay, self.request_status)

    # -- status and connectivity -----------------------------------------------------------

    async def _poller(self) -> None:
        self.request_status()
        while True:
            await asyncio.sleep(self.poll_interval)
            if self._pending_status:
                self._missed += 1
                if self._missed >= self._max_missed:
                    self._set_connected(False)
            self.request_status()

    def _set_connected(self, connected: bool) -> None:
        if connected == self.connected:
            return
        self.connected = connected
        if self._on_connected is not None:
            self._on_connected(connected)

    def handle_status(self, data: dict[str, Any]) -> None:
        self._pending_status = False
        self._missed = 0
        self._first_reply.set()
        self._set_connected(True)
        if self._on_status is not None:
            self._on_status(data)

    def note_seen(self, device: LanDevice) -> None:
        """A scan reply from this lamp: it is alive, and its versions may have changed."""
        self._first_reply.set()
        self._set_connected(True)
        if self._on_seen is not None:
            self._on_seen(device)


def decode_command_frames(payload: dict[str, Any]) -> list[bytes]:
    """Frames of a `ptReal` message (used by tests and diagnostics)."""
    return [base64.b64decode(c) for c in payload["msg"]["data"]["command"]]


DATA_LAN = "librevee_lan_client"


async def async_acquire_client(hass: HomeAssistant) -> LanClient:
    """The one shared UDP client of this Home Assistant (port 4002 can only be shared this way)."""
    shared = hass.data.get(DATA_LAN)
    if shared is None:
        interfaces: list[str] = []
        try:
            from homeassistant.components.network import async_get_enabled_source_ips

            interfaces = [
                str(ip) for ip in await async_get_enabled_source_ips(hass) if ip.version == 4
            ]
        except Exception:  # noqa: BLE001 - the network integration is optional here
            _LOGGER.debug("Network adapters unknown; using the default interface")
        shared = hass.data[DATA_LAN] = [LanClient(interfaces=interfaces), 0]
    shared[1] += 1
    await shared[0].async_start()
    return shared[0]


async def async_release_client(hass: HomeAssistant) -> None:
    shared = hass.data.get(DATA_LAN)
    if shared is None:
        return
    shared[1] -= 1
    if shared[1] <= 0:
        del hass.data[DATA_LAN]
        await shared[0].async_stop()
