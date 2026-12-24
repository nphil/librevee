"""Tests for the encrypted ESPHome lamp transport, fast UDP streaming bypass, and options flow."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import json
import socket
import time
from types import MappingProxyType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntries, ConfigEntry

from custom_components.librevee import frames as fr
from custom_components.librevee.config_flow import LibreveeLampOptionsFlow
from custom_components.librevee.const import (
    CONF_DEVICE_ID,
    CONF_ESPHOME_NOISE_PSK,
    CONF_ESPHOME_PORT,
    CONF_HOST,
    CONF_LAMP_NAME,
    CONF_POLL_INTERVAL,
    CONF_SEGMENT_COUNT,
    CONF_SKU,
    CONF_TRANSPORT,
    CONF_UDP_STREAM,
    TRANSPORT_ESPHOME,
    TRANSPORT_LAN,
)
from custom_components.librevee.esphome_transport import (
    EsphomeLampTransport,
    async_test_esphome_connection,
)
from custom_components.librevee.lamp import LibreveeLamp
from custom_components.librevee.lan import message
from custom_components.librevee.looks import LooksStore

from .lamp_harness import LampTestCase

VALID_PSK = base64.b64encode(bytes(range(32))).decode("ascii")
DEVICE_ID = "AA:BB:CC:DD:EE:FF:00:11"


@dataclass
class _FakeEntity:
    key: int
    object_id: str


@dataclass
class _FakeService:
    key: int
    name: str


@dataclass
class _FakeState:
    key: int
    state: Any
    missing_state: bool = False


class _FakeApiClient:
    """In-memory stand-in for `aioesphomeapi.APIClient`."""

    def __init__(
        self,
        host: str,
        port: int,
        password: str,
        *,
        noise_psk: str = "",
        services: list[str] | None = None,
        fail_connect: Exception | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.noise_psk = noise_psk
        self.connected = False
        self.disconnected = False
        self.fail_connect = fail_connect
        self.on_state: Any = None
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._service_names = (
            services
            if services is not None
            else [
                "lamp_turn",
                "lamp_brightness",
                "lamp_colorwc",
                "lamp_pt_real",
                "lamp_razer",
                "lamp_request_state",
            ]
        )

    async def connect(self, login: bool = False) -> None:
        if self.fail_connect is not None:
            raise self.fail_connect
        self.connected = True

    async def disconnect(self, force: bool = False) -> None:
        self.connected = False
        self.disconnected = True

    async def device_info(self) -> Any:
        return SimpleNamespace(
            name="librevee-h6072",
            esphome_version="2026.11.3",
            model="generic-rtl8720cf-2mb-896k",
        )

    async def list_entities_services(self) -> tuple[list[_FakeEntity], list[_FakeService]]:
        entities = [
            _FakeEntity(1, "lamp_state_json"),
            _FakeEntity(2, "controller_pt_reply"),
            _FakeEntity(3, "controller_version"),
            _FakeEntity(4, "device_id"),
            _FakeEntity(5, "controller_link_ok"),
        ]
        services = [_FakeService(10 + idx, name) for idx, name in enumerate(self._service_names)]
        return entities, services

    def subscribe_states(self, on_state: Any) -> None:
        self.on_state = on_state

    async def execute_service(self, service: _FakeService, data: dict[str, Any]) -> None:
        self.calls.append((service.name, dict(data)))

    def push_state(self, key: int, value: Any) -> None:
        assert self.on_state is not None
        self.on_state(_FakeState(key, value))


class _FakeReconnect:
    def __init__(self, *, client: _FakeApiClient, on_connect: Any, on_disconnect: Any, **_: Any) -> None:
        self.client = client
        self.on_connect = on_connect
        self.on_disconnect = on_disconnect
        self.stopped = False

    async def start(self) -> None:
        await self.client.connect(login=True)
        await self.on_connect()
        self.client.push_state(5, True)
        self.client.push_state(4, DEVICE_ID)
        self.client.push_state(3, "H6072 BLE hw 3.02.00 sw 2.04.10")
        self.client.push_state(
            1,
            json.dumps(
                {
                    "onOff": 0,
                    "brightness": 40,
                    "color": {"r": 255, "g": 200, "b": 100},
                    "colorTemInKelvin": 0,
                }
            ),
        )

    async def stop(self) -> None:
        self.stopped = True
        await self.on_disconnect(True)


class TestEsphomeLampTransport(LampTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.hass.config_entries = ConfigEntries(self.hass, {})
        self.clients: list[_FakeApiClient] = []

    def _client_factory(self, *args: Any, **kwargs: Any) -> _FakeApiClient:
        client = _FakeApiClient(*args, **kwargs)
        self.clients.append(client)
        return client

    async def _make_esphome_lamp(
        self,
        *,
        udp_stream: bool = True,
        udp_port: int = 4003,
        min_interval: float | None = 0.01,  # None: the transport's own default pacing
    ) -> tuple[LibreveeLamp, _FakeApiClient]:
        looks = LooksStore(self.hass)
        await looks.async_load()
        lamp = LibreveeLamp(
            self.hass,
            device_id=DEVICE_ID,
            sku="H6072",
            name="Dining Room Lamp",
            host="127.0.0.1",
            client=None,  # proves zero UDP port-4002 dependency!
            looks=looks,
            options={
                CONF_TRANSPORT: TRANSPORT_ESPHOME,
                CONF_ESPHOME_PORT: 6053,
                CONF_ESPHOME_NOISE_PSK: VALID_PSK,
                CONF_UDP_STREAM: udp_stream,
            },
            auto_fetch_scenes=False,
            esphome_kwargs={
                **({} if min_interval is None else {"min_interval": min_interval}),
                "udp_port": udp_port,
                "client_factory": self._client_factory,
                "reconnect_factory": _FakeReconnect,
            },
        )
        await lamp.async_start(first_reply_timeout=2.0)
        await self.hass.async_block_till_done()
        assert len(self.clients) == 1
        return lamp, self.clients[0]

    async def test_connect_instant_push_and_versions(self) -> None:
        lamp, client = await self._make_esphome_lamp()
        try:
            self.assertEqual(lamp.transport_mode, TRANSPORT_ESPHOME)
            self.assertTrue(lamp.connected)
            self.assertIs(lamp.state.power, False)
            self.assertEqual(lamp.state.brightness, 40)
            self.assertEqual(lamp.state.rgb, (255, 200, 100))
            self.assertEqual(lamp.versions["wifi_sw"], "ESPHome 2026.11.3")
            self.assertEqual(lamp.versions["ble_hw"], "3.02.00")
            self.assertEqual(lamp.versions["ble_sw"], "2.04.10")

            # Instant push update matching the exact flat JSON emitted by `librevee_lamp` firmware
            client.push_state(
                1,
                json.dumps(
                    {
                        "onOff": 1,
                        "brightness": 85,
                        "r": 255,
                        "g": 200,
                        "b": 150,
                        "kelvin": 3200,
                        "mode": 15,
                        "pt": "uwEAsgAI",
                    }
                ),
            )
            self.assertIs(lamp.state.power, True)
            self.assertEqual(lamp.state.brightness, 85)
            self.assertEqual(lamp.state.kelvin, 3200)

            # RGB flat push update (kelvin=0)
            client.push_state(
                1,
                json.dumps(
                    {
                        "onOff": 1,
                        "brightness": 60,
                        "r": 12,
                        "g": 34,
                        "b": 56,
                        "kelvin": 0,
                        "mode": 15,
                    }
                ),
            )
            self.assertEqual(lamp.state.brightness, 60)
            self.assertEqual(lamp.state.rgb, (12, 34, 56))
            self.assertIsNone(lamp.state.kelvin)

            # Controller PT reply read-back
            client.push_state(2, "Y29udHJvbGxlcl9yZXBseQ==")
            assert isinstance(lamp._lan, EsphomeLampTransport)
            self.assertEqual(lamp._lan.last_pt_reply, "Y29udHJvbGxlcl9yZXBseQ==")

            # Controller UART link drop marks the lamp unavailable; recovery restores it
            client.push_state(5, False)
            self.assertFalse(lamp.connected)
            client.push_state(5, True)
            self.assertTrue(lamp.connected)

            # Device ID mismatch pauses writes and marks disconnected
            client.push_state(4, "FF:FF:FF:FF:FF:FF:FF:FF")
            self.assertFalse(lamp.connected)
            client.push_state(4, DEVICE_ID)
            self.assertTrue(lamp.connected)
        finally:
            await lamp.async_stop()

    async def test_commands_and_frame_chunking(self) -> None:
        lamp, client = await self._make_esphome_lamp()
        try:
            client.calls.clear()
            await lamp.async_turn_on(brightness_pct=75, rgb=(10, 20, 30))
            await lamp.drain(2.0)
            self.assertEqual(
                client.calls,
                [
                    ("lamp_turn", {"power": True}),
                    ("lamp_brightness", {"value": 75}),
                    ("lamp_colorwc", {"r": 10, "g": 20, "b": 30, "kelvin": 0}),
                ],
            )

            # 15 frames must split into 12 + 3 across two `lamp_pt_real` service calls
            client.calls.clear()
            frames = [fr.gradient(bool(i % 2)) for i in range(15)]
            await lamp.async_send_frames(frames)
            await lamp.drain(2.0)
            self.assertEqual(len(client.calls), 2)
            self.assertEqual(client.calls[0][0], "lamp_pt_real")
            self.assertEqual(len(client.calls[0][1]["commands"]), 12)
            self.assertEqual(len(client.calls[1][1]["commands"]), 3)

            client.calls.clear()
            await lamp.async_turn_off()
            await lamp.drain(2.0)
            self.assertEqual(client.calls, [("lamp_turn", {"power": False})])
        finally:
            await lamp.async_stop()

    async def test_commands_queued_while_the_lamp_is_away_expire_and_state_resyncs(self) -> None:
        lamp, client = await self._make_esphome_lamp()
        try:
            client.push_state(5, False)
            self.assertFalse(lamp.connected)
            client.calls.clear()
            with patch("custom_components.librevee.esphome_transport.QUEUE_TTL_S", 0.2):
                await lamp.async_turn_on(brightness_pct=75, rgb=(10, 20, 30))
                self.assertIs(lamp.state.power, True)  # optimistic, until the lamp says otherwise
                await asyncio.sleep(0.4)
                client.push_state(5, True)  # the lamp is back
                await lamp.drain(2.0)
            names = [name for name, _ in client.calls]
            self.assertNotIn("lamp_turn", names)
            self.assertNotIn("lamp_brightness", names)
            self.assertNotIn("lamp_colorwc", names)
            self.assertIn("lamp_request_state", names)  # it asked the lamp instead
            client.push_state(1, json.dumps({"onOff": 0, "brightness": 40, "color": {"r": 255, "g": 200, "b": 100}, "colorTemInKelvin": 0}))
            self.assertIs(lamp.state.power, False)
            self.assertEqual(lamp.state.brightness, 40)
        finally:
            await lamp.async_stop()

    async def test_a_started_batch_is_never_expired(self) -> None:
        lamp, client = await self._make_esphome_lamp(min_interval=0.3)
        try:
            client.calls.clear()
            with patch("custom_components.librevee.esphome_transport.QUEUE_TTL_S", 0.5):
                await lamp.async_send_frames([fr.gradient(bool(i % 2)) for i in range(30)])
                await lamp.drain(4.0)
            self.assertEqual(sum(len(c["commands"]) for n, c in client.calls if n == "lamp_pt_real"), 30)
        finally:
            await lamp.async_stop()

    async def test_a_refused_action_reaches_the_caller_and_warns_once(self) -> None:
        from homeassistant.exceptions import HomeAssistantError

        lamp, client = await self._make_esphome_lamp()
        try:

            async def refuse(service: Any, data: dict[str, Any]) -> None:
                raise OSError("link reset")

            client.execute_service = refuse
            with self.assertLogs("custom_components.librevee.esphome_transport", "WARNING") as logs:
                for _ in range(2):
                    with self.assertRaisesRegex(HomeAssistantError, "did not take the command"):
                        await lamp.async_turn_on(brightness_pct=50)
            self.assertEqual(len([r for r in logs.records if "action lamp_" in r.getMessage()]), 1)
        finally:
            await lamp.async_stop()

    async def test_light_on_with_brightness_and_colour_is_out_within_the_budget(self) -> None:
        """Measured: three commands used to leave 0/150/300 ms apart; now 0/40/80 ms."""
        lamp, client = await self._make_esphome_lamp(min_interval=None)
        try:
            sent: list[float] = []
            real = client.execute_service

            async def stamped(service: Any, data: dict[str, Any]) -> None:
                sent.append(time.monotonic())
                await real(service, data)

            client.execute_service = stamped
            client.calls.clear()
            await asyncio.sleep(0.2)  # let the transport's idle clock settle
            start = time.monotonic()
            await lamp.async_turn_on(brightness_pct=75, rgb=(10, 20, 30))
            self.assertEqual([n for n, _ in client.calls], ["lamp_turn", "lamp_brightness", "lamp_colorwc"])
            self.assertLess(sent[0] - start, 0.1)  # no dead time before the first command
            self.assertLess(sent[-1] - start, 0.25)  # was about 0.30 s
        finally:
            await lamp.async_stop()

    async def test_razer_fast_udp_bypass_and_tcp_fallback(self) -> None:
        # Bind an ephemeral loopback UDP receiver to verify direct UDP streaming
        rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rx.bind(("127.0.0.1", 0))
        rx.settimeout(1.0)
        port = rx.getsockname()[1]
        try:
            lamp, client = await self._make_esphome_lamp(udp_stream=True, udp_port=port)
            try:
                client.calls.clear()
                razer_msg = message("razer", {"pt": "uwAB/wAA"})
                lamp._lan.send_message(razer_msg)
                raw, _ = rx.recvfrom(4096)
                self.assertEqual(json.loads(raw.decode()), razer_msg)
                # Fast UDP path must NOT clog the TCP API queue
                self.assertEqual(client.calls, [])
            finally:
                await lamp.async_stop()
        finally:
            rx.close()

        # When udp_stream=False, `razer` routes over the encrypted ESPHome API action
        self.clients.clear()
        lamp_tcp, client_tcp = await self._make_esphome_lamp(udp_stream=False)
        try:
            client_tcp.calls.clear()
            lamp_tcp._lan.send_message(message("razer", {"pt": "uwAB/wAA"}))
            await lamp_tcp.drain(2.0)
            self.assertEqual(client_tcp.calls, [("lamp_razer", {"pt": "uwAB/wAA"})])
        finally:
            await lamp_tcp.async_stop()

    async def test_one_shot_connection_check(self) -> None:
        ok = await async_test_esphome_connection(
            "127.0.0.1", 6053, VALID_PSK, client_factory=self._client_factory
        )
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["missing_services"], [])

        missing = await async_test_esphome_connection(
            "127.0.0.1",
            6053,
            VALID_PSK,
            client_factory=lambda *a, **kw: _FakeApiClient(*a, services=["lamp_turn"], **kw),
        )
        self.assertFalse(missing["ok"])
        self.assertIn("lamp_pt_real", missing["missing_services"])

    async def test_options_flow_switches_transport_with_validation(self) -> None:
        entry = ConfigEntry(
            version=1,
            minor_version=1,
            domain="librevee",
            title="Dining Room Lamp",
            data={
                CONF_HOST: "192.168.1.11",
                CONF_DEVICE_ID: DEVICE_ID,
                CONF_SKU: "H6072",
                CONF_LAMP_NAME: "Dining Room Lamp",
            },
            source="user",
            unique_id=DEVICE_ID,
            options={},
            discovery_keys=MappingProxyType({}),
            subentries_data=None,
        )
        self.hass.config_entries._entries[entry.entry_id] = entry
        flow = LibreveeLampOptionsFlow()
        flow.hass = self.hass
        flow.handler = entry.entry_id

        # Initial form renders cleanly
        res = await flow.async_step_init()
        self.assertEqual(res["type"], "form")

        # Missing PSK in ESPHome mode is rejected
        res = await flow.async_step_init(
            {
                CONF_TRANSPORT: TRANSPORT_ESPHOME,
                CONF_POLL_INTERVAL: 30,
                CONF_SEGMENT_COUNT: 8,
                CONF_ESPHOME_PORT: 6053,
                CONF_ESPHOME_NOISE_PSK: "",
                CONF_UDP_STREAM: True,
            }
        )
        self.assertEqual(res["errors"][CONF_ESPHOME_NOISE_PSK], "esphome_key_required")

        # Malformed PSK is rejected before hitting the network
        res = await flow.async_step_init(
            {
                CONF_TRANSPORT: TRANSPORT_ESPHOME,
                CONF_POLL_INTERVAL: 30,
                CONF_SEGMENT_COUNT: 8,
                CONF_ESPHOME_PORT: 6053,
                CONF_ESPHOME_NOISE_PSK: "not-a-valid-key",
                CONF_UDP_STREAM: True,
            }
        )
        self.assertEqual(res["errors"][CONF_ESPHOME_NOISE_PSK], "invalid_esphome_key")

        # Valid PSK + passing check succeeds
        with patch(
            "custom_components.librevee.config_flow.async_test_esphome_connection",
            new=AsyncMock(return_value={"ok": True, "missing_services": []}),
        ):
            res = await flow.async_step_init(
                {
                    CONF_TRANSPORT: TRANSPORT_ESPHOME,
                    CONF_POLL_INTERVAL: 30,
                    CONF_SEGMENT_COUNT: 8,
                    CONF_ESPHOME_PORT: 6053,
                    CONF_ESPHOME_NOISE_PSK: VALID_PSK,
                    CONF_UDP_STREAM: True,
                }
            )
        self.assertEqual(res["type"], "create_entry")
        self.assertEqual(res["data"][CONF_TRANSPORT], TRANSPORT_ESPHOME)
        self.assertTrue(res["data"][CONF_UDP_STREAM])

        # Switching back to Govee LAN needs no ESPHome connection check
        res = await flow.async_step_init(
            {
                CONF_TRANSPORT: TRANSPORT_LAN,
                CONF_POLL_INTERVAL: 30,
                CONF_SEGMENT_COUNT: 8,
                CONF_ESPHOME_PORT: 6053,
                CONF_ESPHOME_NOISE_PSK: "",
                CONF_UDP_STREAM: True,
            }
        )
        self.assertEqual(res["type"], "create_entry")
        self.assertEqual(res["data"][CONF_TRANSPORT], TRANSPORT_LAN)


class _NewStateApiClient(_FakeApiClient):
    """Firmware whose `state_json` leaves the patch keys to the `controller_patch` sensor."""

    async def list_entities_services(self) -> tuple[list[_FakeEntity], list[_FakeService]]:
        entities, services = await super().list_entities_services()
        return [*entities, _FakeEntity(6, "controller_patch")], services


class TestControllerPatchSensor(LampTestCase):
    """The patched-controller state survives it moving from `state_json` to its own sensor."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.clients: list[_NewStateApiClient] = []

    def _client_factory(self, *args: Any, **kwargs: Any) -> _NewStateApiClient:
        self.clients.append(_NewStateApiClient(*args, **kwargs))
        return self.clients[-1]

    async def _lamp(self) -> tuple[LibreveeLamp, _NewStateApiClient]:
        looks = LooksStore(self.hass)
        await looks.async_load()
        lamp = LibreveeLamp(
            self.hass,
            device_id=DEVICE_ID,
            sku="H60B0",
            name="Uplighter",
            host="127.0.0.1",
            looks=looks,
            options={CONF_TRANSPORT: TRANSPORT_ESPHOME, CONF_ESPHOME_NOISE_PSK: VALID_PSK},
            auto_fetch_scenes=False,
            esphome_kwargs={"client_factory": self._client_factory, "reconnect_factory": _FakeReconnect},
        )
        self._lamps.append(lamp)
        await lamp.async_start(first_reply_timeout=1.0)
        await self.hass.async_block_till_done()
        return lamp, self.clients[0]

    PATCH = "patched proto 2 id 4 caps 0x7F px 8 lease 1000 ms baud 115200 | stream 0"
    STATE = {"onOff": 1, "brightness": 40, "motor": {"mode": 2, "freq_hz": 60}, "power_budget": 120}

    async def test_patch_sensor_and_state_arrive_in_either_order(self) -> None:
        for sensor_first in (True, False):
            with self.subTest(sensor_first=sensor_first):
                lamp, client = await self._lamp()
                pushes = [(6, self.PATCH), (1, json.dumps(self.STATE))]
                for key, value in pushes if sensor_first else pushes[::-1]:
                    client.push_state(key, value)
                self.assertTrue(lamp.supports_hd_stream and lamp.supports_motor_control)
                self.assertEqual((lamp.controller_patch_id, lamp.motor_freq_hz), (4, 60))
                self.assertEqual(lamp.power_budget_pct, 120)
                # A later status without those keys keeps what the sensor said.
                client.push_state(1, json.dumps({"onOff": 0, "brightness": 40}))
                self.assertTrue(lamp.supports_hd_stream)
                client.push_state(6, "stock (no E3 answer): E-commands off")
                self.assertFalse(lamp.controller_patched)
                await lamp.async_stop()
                self._lamps.clear()
                self.clients.clear()

    async def test_microphone_switch_state_survives_a_status_before_the_patch_sensor(self) -> None:
        lamp, client = await self._lamp()
        lamp.microphone_enabled = True  # the switch state arrives first
        client.push_state(1, json.dumps({"onOff": 1, "brightness": 40}))
        client.push_state(6, self.PATCH)
        self.assertIs(lamp.microphone_enabled, True)
