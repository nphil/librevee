"""An ESPHome-mode lamp that gets a new IP address is followed there: mDNS, DHCP and the DDP lookup,
through real config-entry set-up, against fake lamps on a fake ESPHome network."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import functools
import json
import socket
from types import MappingProxyType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntries, ConfigEntry
from homeassistant.helpers import device_registry as dr

from custom_components.librevee import _async_setup_lamp, address
from custom_components.librevee.address import DDP_CONFIG_QUERY, LampFinder, async_ddp_query, parse_config_reply
from custom_components.librevee.config_flow import LibreveeConfigFlow
from custom_components.librevee.const import (
    CONF_DEVICE_ID,
    CONF_ESPHOME_NAME,
    CONF_ESPHOME_NOISE_PSK,
    CONF_HOST,
    CONF_LAMP_NAME,
    CONF_MAC,
    CONF_SKU,
    CONF_TRANSPORT,
    CONF_VERSIONS,
    DOMAIN,
    TRANSPORT_ESPHOME,
)
from custom_components.librevee.lamp import LibreveeLamp

from .fake_lamp import until
from .lamp_harness import LampTestCase
from .test_esphome_lamp_transport import VALID_PSK, _FakeApiClient, _FakeReconnect

DEVICE_ID = "AA:BB:CC:DD:EE:FF:00:11"
MAC = "aa:bb:cc:00:00:01"
OTHER_MAC = "aa:bb:cc:00:00:02"
OLD_IP = "192.0.2.10"
NEW_IP = "192.0.2.20"


@dataclass
class _Device:
    mac: str = MAC
    device_id: str = DEVICE_ID


class _Network:
    """Which ESPHome device listens at which address, and every connection made to them."""

    def __init__(self) -> None:
        self.devices: dict[str, _Device] = {}
        self.log: list[tuple[str, str]] = []  # ("open" | "close", ip)
        self.reconnects: list[_Reconnect] = []

    def client(self, host: str, port: int, password: str, **kwargs: Any) -> _Client:
        return _Client(self, host, port, password, noise_psk=kwargs["noise_psk"])

    def reconnect(self, **kwargs: Any) -> _Reconnect:
        reconnect = _Reconnect(**kwargs)
        self.reconnects.append(reconnect)
        return reconnect

    def opened(self) -> list[str]:
        return [ip for event, ip in self.log if event == "open"]


class _Client(_FakeApiClient):
    def __init__(self, net: _Network, host: str, port: int, password: str, *, noise_psk: str) -> None:
        super().__init__(host, port, password, noise_psk=noise_psk)
        self.net = net

    async def connect(self, login: bool = False) -> None:
        if self.host not in self.net.devices:
            raise OSError("no route to host")
        self.connected = True
        self.net.log.append(("open", self.host))

    async def disconnect(self, force: bool = False) -> None:
        if self.connected:
            self.net.log.append(("close", self.host))
        await super().disconnect(force)

    async def device_info(self) -> Any:
        mac = self.net.devices[self.host].mac
        return SimpleNamespace(name="librevee-h6072", mac_address=mac.upper(), esphome_version="1", model="")


class _Reconnect(_FakeReconnect):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.on_connect_error = kwargs["on_connect_error"]

    async def start(self) -> None:
        try:
            await self.client.connect(login=True)
        except OSError as err:
            await self.on_connect_error(err)
            return
        device = self.client.net.devices[self.client.host]
        await self.on_connect()
        if self.client.connected:
            self.client.push_state(4, device.device_id)
            self.client.push_state(5, True)
            self.client.push_state(1, json.dumps({"onOff": 0, "brightness": 40}))


class TestLampAddress(LampTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.hass.config_entries = ConfigEntries(self.hass, {})
        self.net = _Network()
        self.queries = 0
        self.replies: dict[str, str] = {}
        self.entries: list[ConfigEntry] = []
        fake_api = SimpleNamespace(APIClient=self.net.client, ReconnectLogic=self.net.reconnect)
        for patcher in (
            patch(
                "custom_components.librevee.esphome_transport._import_aioesphomeapi",
                return_value=fake_api,
            ),
            patch("custom_components.librevee._async_register_card", new=AsyncMock()),
            patch.object(ConfigEntries, "async_forward_entry_setups", new=AsyncMock()),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self._finder(self._query)

    async def asyncTearDown(self) -> None:
        for entry in self.entries:
            if (lamp := getattr(entry, "runtime_data", None)) is not None:
                await lamp.async_stop()
        await super().asyncTearDown()

    def _finder(self, query: Any) -> None:
        """A lookup that runs fast enough for a test."""
        self.finder = LampFinder(self.hass, query=query, first=0.05, interval=0.05)
        self.hass.data[address._FINDER_KEY] = self.finder

    async def _query(self) -> dict[str, str]:
        self.queries += 1
        return dict(self.replies)

    def _entry(self, **data: Any) -> ConfigEntry:
        entry = ConfigEntry(
            version=1,
            minor_version=1,
            domain=DOMAIN,
            title="Lamp",
            data={
                CONF_HOST: OLD_IP,
                CONF_DEVICE_ID: DEVICE_ID,
                CONF_SKU: "H6072",
                CONF_LAMP_NAME: "Lamp",
                **data,
            },
            source="user",
            unique_id=DEVICE_ID,
            options={CONF_TRANSPORT: TRANSPORT_ESPHOME, CONF_ESPHOME_NOISE_PSK: VALID_PSK},
            discovery_keys=MappingProxyType({}),
            subentries_data=None,
        )
        self.hass.config_entries._entries[entry.entry_id] = entry
        self.entries.append(entry)
        return entry

    async def _setup(self, entry: ConfigEntry) -> LibreveeLamp:
        quick = functools.partialmethod(LibreveeLamp.async_start, first_reply_timeout=0.05)
        with patch.object(LibreveeLamp, "async_start", quick):
            self.assertTrue(await _async_setup_lamp(self.hass, entry))
        return entry.runtime_data

    async def _flow(self, step: str, info: Any) -> str:
        flow = LibreveeConfigFlow()
        flow.hass = self.hass
        flow.handler = DOMAIN
        flow.context = {"source": step}
        result = await getattr(flow, f"async_step_{step}")(info)
        self.assertEqual(result["type"], "abort")  # never a new "discovered" tile
        return result["reason"]

    def _zeroconf(self, ip: str, mac: str = MAC) -> Any:
        return SimpleNamespace(
            host=ip, hostname="librevee-h6072.local.", properties={"mac": mac.replace(":", "")}
        )

    async def _moved(self, lamp: LibreveeLamp, entry: ConfigEntry, ip: str) -> None:
        self.assertTrue(await until(lambda: lamp.host == ip and lamp.connected), (lamp.host, self.net.log))
        self.assertEqual(entry.data[CONF_HOST], ip)

    async def test_identity_is_backfilled_and_links_the_device_for_dhcp(self) -> None:
        self.net.devices[OLD_IP] = _Device()
        entry = self._entry()
        lamp = await self._setup(entry)
        self.assertTrue(await until(lambda: entry.data.get(CONF_MAC) == MAC))
        self.assertEqual(entry.data[CONF_ESPHOME_NAME], "librevee-h6072")
        device = dr.async_entries_for_config_entry(dr.async_get(self.hass), entry.entry_id)[0]
        self.assertIn((dr.CONNECTION_NETWORK_MAC, MAC), device.connections)
        self.assertTrue(lamp.connected)

    async def test_a_moved_lamp_is_followed_on_an_mdns_announcement(self) -> None:
        self.net.devices[NEW_IP] = _Device()
        entry = self._entry(**{CONF_MAC: MAC})
        lamp = await self._setup(entry)
        self.assertEqual(await self._flow("zeroconf", self._zeroconf(NEW_IP)), "already_configured")
        await self._moved(lamp, entry, NEW_IP)
        # The device page, made while the lamp was away, shows the firmware it turned out to run.
        device = dr.async_entries_for_config_entry(dr.async_get(self.hass), entry.entry_id)[0]
        self.assertEqual(device.sw_version, "ESPHome 1")
        self.assertEqual(entry.data[CONF_VERSIONS]["wifi_sw"], "ESPHome 1")
        # The check connection is closed again before the lamp's own one is opened.
        self.assertEqual(self.net.log, [("open", NEW_IP), ("close", NEW_IP), ("open", NEW_IP)])
        self.assertIs(entry.runtime_data, lamp)

    async def test_a_dhcp_lease_moves_a_lamp_whose_link_still_looks_up(self) -> None:
        self.net.devices[OLD_IP] = _Device()
        entry = self._entry()
        lamp = await self._setup(entry)
        self.assertTrue(await until(lambda: entry.data.get(CONF_MAC) == MAC))
        self.net.devices = {NEW_IP: _Device()}  # moved; the old link is half-open
        info = SimpleNamespace(ip=NEW_IP, macaddress=MAC.replace(":", ""), hostname="")
        self.assertEqual(await self._flow("dhcp", info), "already_configured")
        await self._moved(lamp, entry, NEW_IP)

    async def test_unknown_devices_are_left_alone(self) -> None:
        self._entry(**{CONF_MAC: MAC})
        info = SimpleNamespace(ip=NEW_IP, macaddress=OTHER_MAC.replace(":", ""), hostname="")
        self.assertEqual(await self._flow("dhcp", info), "not_known_lamp")
        self.assertEqual(await self._flow("zeroconf", self._zeroconf(NEW_IP, OTHER_MAC)), "not_known_lamp")

    async def test_an_address_announced_during_set_up_is_not_lost(self) -> None:
        self.net.devices[NEW_IP] = _Device()
        entry = self._entry(**{CONF_MAC: MAC})
        await self._flow("zeroconf", self._zeroconf(NEW_IP))
        lamp = await self._setup(entry)
        await self._moved(lamp, entry, NEW_IP)

    async def test_another_device_at_an_announced_or_stored_address_is_refused(self) -> None:
        self.net.devices[OLD_IP] = _Device(mac=OTHER_MAC)  # the old address went to another box
        self.net.devices[NEW_IP] = _Device(mac=OTHER_MAC)
        entry = self._entry(**{CONF_MAC: MAC})
        lamp = await self._setup(entry)
        self.assertFalse(lamp.connected)
        lamp.offer_address(NEW_IP)
        self.assertTrue(await until(lambda: ("close", NEW_IP) in self.net.log))
        await asyncio.sleep(0.05)
        self.assertEqual((lamp.host, entry.data[CONF_HOST], lamp.connected), (OLD_IP, OLD_IP, False))

    async def test_a_false_announcement_does_not_lose_the_stored_address(self) -> None:
        entry = self._entry(**{CONF_MAC: MAC})
        lamp = await self._setup(entry)
        lamp._follower.delays = (0.0, 0.01)
        reconnect = self.net.reconnects[-1]
        lamp.offer_address(NEW_IP)  # nothing there
        await asyncio.sleep(0.1)
        self.assertEqual(lamp.host, OLD_IP)
        self.assertFalse(reconnect.stopped)

    async def test_a_move_made_while_home_assistant_was_off_is_found_by_the_lookup(self) -> None:
        self.net.devices[NEW_IP] = _Device()
        self.replies = {NEW_IP: "H6072"}
        entry = self._entry(**{CONF_MAC: MAC})
        lamp = await self._setup(entry)  # nothing announces anything
        await self._moved(lamp, entry, NEW_IP)
        queries = self.queries
        await asyncio.sleep(0.2)
        self.assertEqual(self.queries, queries)  # nothing is broadcast while connected

    async def test_a_lamp_lost_before_its_mac_was_learnt_is_found_through_the_esphome_entry(self) -> None:
        """First start of a version that can follow lamps, with the lamp already at another address."""

        def esphome_entry(host: str, mac: str) -> None:
            native = ConfigEntry(
                version=1,
                minor_version=1,
                domain="esphome",
                title="Native",
                data={"host": host, "noise_psk": VALID_PSK},
                source="user",
                unique_id=mac,
                options={},
                discovery_keys=MappingProxyType({}),
                subentries_data=None,
            )
            self.hass.config_entries._entries[native.entry_id] = native

        esphome_entry("192.0.2.30", OTHER_MAC)  # another device that shares the key
        esphome_entry(OLD_IP, MAC)
        self.net.devices[NEW_IP] = _Device()
        self.replies = {NEW_IP: "H6072"}
        entry = self._entry()
        lamp = await self._setup(entry)
        await self._moved(lamp, entry, NEW_IP)
        self.assertEqual(entry.data[CONF_MAC], MAC)

    async def test_the_lookup_picks_the_right_one_of_two_lamps_of_a_model(self) -> None:
        other = "192.0.2.30"
        self.net.devices = {other: _Device(mac=OTHER_MAC, device_id="11:22"), NEW_IP: _Device()}
        self.replies = {other: "H6072", NEW_IP: "H6072", "192.0.2.40": "H60B0"}
        entry = self._entry(**{CONF_MAC: MAC})
        lamp = await self._setup(entry)
        await self._moved(lamp, entry, NEW_IP)
        self.assertNotIn("192.0.2.40", self.net.opened())

    async def test_unload_ends_the_search(self) -> None:
        self.replies = {NEW_IP: "H6072"}
        entry = self._entry(**{CONF_MAC: MAC})
        lamp = await self._setup(entry)
        lamp.offer_address(NEW_IP)
        await lamp.async_stop()
        del entry.runtime_data
        queries = self.queries
        self.net.devices[NEW_IP] = _Device()
        await asyncio.sleep(0.2)
        self.assertEqual((self.queries, lamp.host, self.net.opened()), (queries, OLD_IP, []))


class TestDdpLookup(LampTestCase):
    async def test_broadcast_query_and_reply(self) -> None:
        loop = asyncio.get_running_loop()
        reply_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        reply_socket.bind(("127.0.0.7", 0))
        self.addCleanup(reply_socket.close)
        body = json.dumps({"config": {"man": "Librevee", "mod": "H60B0", "ports": []}}).encode()
        reply = bytes((0x45, 0, 0, 0xFB, 0, 0, 0, 0)) + len(body).to_bytes(2, "big") + body
        queries: list[bytes] = []

        class _Lamp(asyncio.DatagramProtocol):
            def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
                queries.append(data)
                reply_socket.sendto(b"garbage", addr)
                reply_socket.sendto(reply, addr)

        transport, _ = await loop.create_datagram_endpoint(_Lamp, local_addr=("0.0.0.0", 0))
        self.addCleanup(transport.close)
        port = transport.get_extra_info("sockname")[1]
        found = await async_ddp_query(["127.255.255.255"], port, window=0.2)
        self.assertEqual(queries, [DDP_CONFIG_QUERY])
        self.assertEqual(found, {"127.0.0.7": "H60B0"})

    async def test_only_librevee_config_replies_count(self) -> None:
        def reply(flags: int, ident: int, body: bytes) -> bytes:
            return bytes((flags, 0, 0, ident, 0, 0, 0, 0)) + len(body).to_bytes(2, "big") + body

        wled = b'{"config":{"man":"WLED","mod":"H6072"}}'
        ours = b'{"config":{"man":"Librevee","mod":"H6072"}}'
        self.assertEqual(parse_config_reply(reply(0x45, 0xFB, ours)), "H6072")
        for packet in (
            reply(0x45, 0xFB, wled),
            reply(0x45, 0xFA, ours),  # status, not config
            reply(0x42, 0xFB, ours),  # a query, not a reply
            reply(0x45, 0xFB, b"[1]"),
            reply(0x45, 0xFB, b"{"),
            b"\x45\x00",
        ):
            self.assertIsNone(parse_config_reply(packet), packet)
