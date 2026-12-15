"""A fake Govee lamp that speaks the LAN API over loopback UDP, for tests."""

from __future__ import annotations

import asyncio
import base64
import json
import socket
import time
from typing import Any

from custom_components.librevee.lan import LanClient


def free_ports(count: int) -> list[int]:
    socks = []
    for _ in range(count):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        socks.append(s)
    ports = [s.getsockname()[1] for s in socks]
    for s in socks:
        s.close()
    return ports


class Ports:
    def __init__(self) -> None:
        self.scan, self.listen, self.command = free_ports(3)

    def client(self) -> LanClient:
        return LanClient(
            scan_port=self.scan,
            listen_port=self.listen,
            command_port=self.command,
            multicast_group=None,
            bind_host="127.0.0.1",
        )


class FakeLamp(asyncio.DatagramProtocol):
    """Listens on `<ip>:<command>` and `<ip>:<scan>`; records every message with its time."""

    def __init__(
        self,
        ports: Ports,
        *,
        ip: str = "127.0.0.1",
        device_id: str = "AA:BB:CC:DD:EE:FF:00:11",
        sku: str = "H6072",
        reply_to: str = "source",  # or "listen": answer devStatus to port 4002 like the real lamp
    ) -> None:
        self.ports = ports
        self.ip = ip
        self.device_id = device_id
        self.sku = sku
        self.reply_to = reply_to
        self.answer = True
        self.status: dict[str, Any] = {
            "onOff": 1,
            "brightness": 80,
            "color": {"r": 10, "g": 20, "b": 30},
            "colorTemInKelvin": 0,
        }
        self.received: list[tuple[float, dict[str, Any]]] = []
        self._transports: list[asyncio.DatagramTransport] = []

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        for port in (self.ports.command, self.ports.scan):
            transport, _ = await loop.create_datagram_endpoint(
                lambda: self, local_addr=(self.ip, port)
            )
            self._transports.append(transport)

    def stop(self) -> None:
        for t in self._transports:
            t.close()
        self._transports = []

    def connection_made(self, transport: Any) -> None:
        pass

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        msg = json.loads(data)["msg"]
        self.received.append((time.monotonic(), msg))
        if not self.answer:
            return
        target = addr if self.reply_to == "source" else (addr[0], self.ports.listen)
        if msg["cmd"] == "scan":
            self._reply(
                "scan",
                {
                    "ip": self.ip,
                    "device": self.device_id,
                    "sku": self.sku,
                    "bleVersionHard": "3.02.00",
                    "bleVersionSoft": "2.04.10",
                    "wifiVersionHard": "1.02.00",
                    "wifiVersionSoft": "2.06.02",
                },
                (addr[0], self.ports.listen),
            )
        elif msg["cmd"] == "devStatus":
            self._reply("devStatus", self.status, target)

    def _reply(self, cmd: str, data: dict[str, Any], target: tuple[str, int]) -> None:
        payload = json.dumps({"msg": {"cmd": cmd, "data": data}}).encode()
        self._transports[0].sendto(payload, target)

    # -- inspection -------------------------------------------------------------------

    def commands(self, cmd: str) -> list[tuple[float, dict[str, Any]]]:
        return [(t, m) for t, m in self.received if m["cmd"] == cmd]

    def frames(self) -> list[bytes]:
        """All frames received, in order, across ptReal messages."""
        out: list[bytes] = []
        for _, msg in self.commands("ptReal"):
            out.extend(base64.b64decode(c) for c in msg["data"]["command"])
        return out

    def actuations(self) -> list[dict[str, Any]]:
        """Messages that change the lamp (everything but scan and devStatus)."""
        return [m for _, m in self.received if m["cmd"] not in ("scan", "devStatus")]


async def until(predicate, timeout: float = 3.0) -> bool:
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return predicate()
