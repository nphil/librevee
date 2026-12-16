"""End-to-end asyncio tests for LibreveeHub, entities, OTA view, and card registration."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import web

from homeassistant.components.climate import HVACAction, HVACMode, SWING_OFF, SWING_ON
from homeassistant.components.light import ATTR_BRIGHTNESS, ATTR_RGB_COLOR
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import EntityCategory

from custom_components.librevee import _async_add_resource
from custom_components.librevee.binary_sensor import LibreveeConnectedSensor
from custom_components.librevee.climate import LibreveeHeaterClimate
from custom_components.librevee.const import (
    CARD_URL,
    DOMAIN,
    MODE_AUTO,
    MODE_FAN_ONLY,
    SIGNAL_DEVICE_NEW,
    SIGNAL_DEVICE_UPDATE,
)
from custom_components.librevee.hub import (
    MAX_OTA_BODY_BYTES,
    LibreveeHub,
    LibreveeOtaView,
    _SessionRefused,
)
from custom_components.librevee.light import LibreveeNightLight
from custom_components.librevee.protocol import (
    MQTT_CONNACK,
    MQTT_PINGRESP,
    MQTT_PUBACK,
    MQTT_PUBLISH,
    MQTT_SUBACK,
    build_mqtt_publish,
    parse_mqtt_string,
    read_mqtt_packet,
)
from custom_components.librevee.sensor import _SENSORS, LibreveeSensor
from custom_components.librevee.switch import (
    LibreveeAutoStopSwitch,
    LibreveeChildLockSwitch,
    LibreveeOscillationSwitch,
    LibreveePowerSwitch,
)
from tests.test_protocol import (
    LIVE_H7131_STATUS,
    build_qcloud_connect_packet,
    build_subscribe_packet,
)


def _ota_request(hass: Any, body: bytes, content_length: int | None = None) -> Any:
    """A POST /ota request whose body streams in 4 KiB pieces, as aiohttp delivers it."""

    async def iter_chunked(size: int) -> Any:
        for i in range(0, len(body), size):
            yield body[i : i + size]

    req = MagicMock(spec=web.Request)
    req.app = {"hass": hass}
    req.content_length = content_length
    req.content = SimpleNamespace(iter_chunked=iter_chunked)
    return req


class _FakeHttp:
    def __init__(self) -> None:
        self.views: list[Any] = []

    def register_view(self, view: Any) -> None:
        self.views.append(view)


class _FakeHass:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.http = _FakeHttp()


class _FakeResources:
    def __init__(self, items: list[dict[str, Any]] | None = None) -> None:
        self.loaded = True
        self._items = list(items or [])
        self.created: list[dict[str, Any]] = []
        self.updated: list[tuple[str, dict[str, Any]]] = []

    def async_items(self) -> list[dict[str, Any]]:
        return list(self._items)

    async def async_create_item(self, item: dict[str, Any]) -> None:
        self.created.append(item)
        self._items.append({"id": f"id_{len(self._items) + 1}", **item})

    async def async_update_item(self, item_id: str, data: dict[str, Any]) -> None:
        self.updated.append((item_id, data))
        for existing in self._items:
            if existing["id"] == item_id:
                existing.update(data)


async def _read_published_json(
    reader: asyncio.StreamReader, *, timeout: float = 2.0
) -> tuple[str, dict[str, Any]]:
    pkt = await asyncio.wait_for(read_mqtt_packet(reader), timeout=timeout)
    assert pkt is not None
    ptype, flags, data = pkt
    assert ptype == MQTT_PUBLISH, f"Expected PUBLISH, got type={ptype}"
    qos = (flags >> 1) & 0x03
    topic, pos = parse_mqtt_string(data, 0)
    if qos > 0:
        pos += 2
    payload = json.loads(data[pos:].decode("utf-8"))
    return topic, payload


class TestLibreveeHubEndToEnd(unittest.IsolatedAsyncioTestCase):
    """End-to-end TCP tests simulating a real Govee H7131 heater."""

    async def test_full_lifecycle_commands_entities_and_disconnect(self) -> None:
        hass = _FakeHass()
        signals: list[tuple[str, tuple[Any, ...]]] = []

        def _capture_signal(_hass: Any, signal: str, *args: Any) -> None:
            signals.append((signal, args))

        hub = LibreveeHub(
            hass,  # type: ignore[arg-type]
            enable_mqtt_hub=True,
            mqtt_host="127.0.0.1",
            mqtt_port=0,
            enable_ota_endpoint=True,
            poll_interval=0.25,
            refresh_delay=0.05,
        )

        with patch(
            "custom_components.librevee.hub.async_dispatcher_send",
            side_effect=_capture_signal,
        ):
            await hub.async_start()
            try:
                self.assertIsNotNone(hub.bound_port)
                self.assertEqual(len(hass.http.views), 2)

                reader, writer = await asyncio.open_connection(
                    "127.0.0.1", hub.bound_port
                )
                dev_hash = "0123456789abcdef0123456789abcdef"
                gd_topic = f"GD/{dev_hash}"
                ga_topic = f"GA/{dev_hash}"

                # 1. Send CONNECT with 12-byte Tencent qcloud rem_len quirk + SUBSCRIBE back-to-back
                connect_pkt = build_qcloud_connect_packet(
                    client_id=gd_topic,
                    will_topic=f"LWT/{gd_topic}",
                    will_msg='{"status":"offline"}',
                    username=f"{gd_topic};21010406;ab12c;2147483647",
                    undercount=12,
                )
                sub_pkt = build_subscribe_packet(1, gd_topic, qos=0)
                writer.write(connect_pkt + sub_pkt)
                await writer.drain()

                # Expect CONNACK, SUBACK, and initial status query on GD/<hash>
                pkt_connack = await asyncio.wait_for(read_mqtt_packet(reader), 2.0)
                assert pkt_connack is not None
                self.assertEqual(pkt_connack[0], MQTT_CONNACK)
                self.assertEqual(pkt_connack[2], b"\x00\x00")

                pkt_suback = await asyncio.wait_for(read_mqtt_packet(reader), 2.0)
                assert pkt_suback is not None
                self.assertEqual(pkt_suback[0], MQTT_SUBACK)

                topic, status_req = await _read_published_json(reader)
                self.assertEqual(topic, gd_topic)
                self.assertEqual(status_req["msg"]["cmd"], "status")
                self.assertEqual(status_req["msg"]["accountTopic"], ga_topic)

                # 2. Send LWT online (QoS 1) and PINGREQ
                writer.write(
                    build_mqtt_publish(
                        f"LWT/{gd_topic}", b'{"status":"online"}', qos=1, pkt_id=42
                    )
                )
                writer.write(b"\xc0\x00")  # PINGREQ
                await writer.drain()

                pkt_puback = await asyncio.wait_for(read_mqtt_packet(reader), 2.0)
                assert pkt_puback is not None
                self.assertEqual(pkt_puback[0], MQTT_PUBACK)
                self.assertEqual(struct.unpack("!H", pkt_puback[2])[0], 42)

                pkt_ping = await asyncio.wait_for(read_mqtt_packet(reader), 2.0)
                assert pkt_ping is not None
                self.assertEqual(pkt_ping[0], MQTT_PINGRESP)

                # 3. Publish live captured status JSON on GA/<hash>
                writer.write(
                    build_mqtt_publish(
                        ga_topic,
                        json.dumps(LIVE_H7131_STATUS).encode("utf-8"),
                        qos=0,
                    )
                )
                await writer.drain()

                dev_id = "A5:3F:60:74:F4:2E:4D:C2"
                for _ in range(40):
                    if dev_id in hub.devices and hub.devices[dev_id].has_status:
                        break
                    await asyncio.sleep(0.02)

                self.assertIn(dev_id, hub.devices)
                dev = hub.devices[dev_id]
                self.assertTrue(dev.connected)
                self.assertTrue(dev.has_status)
                self.assertIn((SIGNAL_DEVICE_NEW, (dev_id,)), signals)

                # 4. Verify all HA entities reflect decoded state & availability
                climate = LibreveeHeaterClimate(hub, dev_id)
                sw_power = LibreveePowerSwitch(hub, dev_id)
                sw_osc = LibreveeOscillationSwitch(hub, dev_id)
                sw_lock = LibreveeChildLockSwitch(hub, dev_id)
                sw_stop = LibreveeAutoStopSwitch(hub, dev_id)
                night_light = LibreveeNightLight(hub, dev_id)
                connected_bs = LibreveeConnectedSensor(hub, dev_id)
                sensors = {
                    spec.key: LibreveeSensor(hub, dev_id, spec) for spec in _SENSORS
                }

                # DeviceInfo checks
                # HA 2026.12 hands out a dataclass and flags item access; older HA a dict
                dinfo = climate.device_info
                info = (lambda key: dinfo[key]) if isinstance(dinfo, dict) else (lambda key: getattr(dinfo, key))
                self.assertEqual(info("identifiers"), {(DOMAIN, dev_id)})
                self.assertEqual(info("manufacturer"), "Govee")
                self.assertEqual(info("model"), "H7131")
                self.assertEqual(info("sw_version"), "1.00.30")
                self.assertEqual(info("name"), "Govee H7131")

                # Entity state checks
                self.assertTrue(climate.available)
                temp_unit = getattr(
                    climate, "native_temperature_unit", None
                ) or climate.temperature_unit
                cur_temp = (
                    climate.native_current_temperature
                    if hasattr(climate, "native_current_temperature")
                    else climate.current_temperature
                )
                tgt_temp = (
                    climate.native_target_temperature
                    if hasattr(climate, "native_target_temperature")
                    else climate.target_temperature
                )
                self.assertEqual(temp_unit, UnitOfTemperature.FAHRENHEIT)
                self.assertEqual(climate.min_temp, 41)
                self.assertEqual(climate.max_temp, 86)
                self.assertEqual(climate.target_temperature_step, 1)
                self.assertEqual(climate.hvac_mode, HVACMode.OFF)
                self.assertEqual(climate.hvac_action, HVACAction.OFF)
                self.assertEqual(climate.preset_mode, "Auto")
                self.assertEqual(climate.swing_mode, SWING_ON)
                self.assertAlmostEqual(cur_temp or 0.0, 66.92)
                self.assertAlmostEqual(tgt_temp or 0.0, 69.80)

                self.assertIsNone(sw_power.name)
                self.assertFalse(sw_power.is_on)
                self.assertTrue(sw_osc.is_on)
                self.assertFalse(sw_lock.is_on)
                self.assertTrue(sw_stop.is_on)

                self.assertFalse(night_light.is_on)
                self.assertEqual(night_light.rgb_color, (0, 0, 255))
                self.assertEqual(night_light.brightness, 3)

                self.assertAlmostEqual(sensors["temperature"].native_value, 66.92)
                self.assertEqual(sensors["mode"].native_value, "auto")
                self.assertEqual(sensors["firmware_version"].native_value, "1.00.30")
                self.assertEqual(
                    sensors["firmware_version"].entity_category,
                    EntityCategory.DIAGNOSTIC,
                )

                self.assertTrue(connected_bs.available)
                self.assertTrue(connected_bs.is_on)
                self.assertEqual(connected_bs.entity_category, EntityCategory.DIAGNOSTIC)

                # 5. Send entity write commands and verify wire payloads + delayed refresh
                await sw_power.async_turn_on()
                _, msg_turn = await _read_published_json(reader)
                self.assertEqual(msg_turn["msg"]["cmd"], "turn")
                self.assertEqual(msg_turn["msg"]["data"], {"val": 1})

                # Delayed status refresh should follow (~0.05s)
                _, msg_refresh = await _read_published_json(reader, timeout=1.0)
                self.assertEqual(msg_refresh["msg"]["cmd"], "status")

                # Climate preset -> High (0x3A 0x05 0x01 0x03)
                await climate.async_set_preset_mode("High")
                _, msg_high = await _read_published_json(reader)
                self.assertEqual(msg_high["msg"]["cmd"], "ptReal")
                frame_high = base64.b64decode(msg_high["msg"]["data"]["command"][0])
                self.assertEqual(frame_high[:4], bytes((0x3A, 0x05, 0x01, 0x03)))

                # Night light on with brightness=50% and RGB=(255, 128, 0)
                await night_light.async_turn_on(
                    **{ATTR_BRIGHTNESS: 128, ATTR_RGB_COLOR: (255, 128, 0)}
                )
                rx_frames: list[bytes] = []
                while len(rx_frames) < 3:
                    _, m = await _read_published_json(reader)
                    if m["msg"]["cmd"] == "ptReal":
                        rx_frames.append(base64.b64decode(m["msg"]["data"]["command"][0]))
                self.assertEqual(rx_frames[0][:5], bytes((0x3A, 0x1B, 0x01, 0x01, 1)))
                self.assertEqual(rx_frames[1][:5], bytes((0x3A, 0x1B, 0x01, 0x02, 50)))
                self.assertEqual(
                    rx_frames[2][:7], bytes((0x3A, 0x1B, 0x05, 0x0D, 255, 128, 0))
                )

                # Climate temperature while off uses 0x33 without forcing power on
                await climate.async_set_temperature(**{ATTR_TEMPERATURE: 72})
                while True:
                    _, m = await _read_published_json(reader)
                    if m["msg"]["cmd"] == "ptReal":
                        frame_temp = base64.b64decode(m["msg"]["data"]["command"][0])
                        self.assertEqual(frame_temp[:4], bytes((0x33, 0x05, 0x03, 0x01)))
                        self.assertEqual(
                            ((frame_temp[4] << 8) | frame_temp[5]) & 0x7FFF, 7200
                        )
                        break

                # Verify climate hvac_action HEATING vs IDLE when on in Auto mode
                dev.state.power = True
                self.assertEqual(climate.hvac_mode, HVACMode.HEAT)
                self.assertEqual(climate.hvac_action, HVACAction.HEATING)
                dev.state.current_temp_f = 71.0
                self.assertEqual(climate.hvac_action, HVACAction.IDLE)
                dev.state.mode = "fan_only"
                self.assertEqual(climate.hvac_mode, HVACMode.FAN_ONLY)
                self.assertEqual(climate.hvac_action, HVACAction.FAN)

                # Swing off command
                await climate.async_set_swing_mode(SWING_OFF)
                while True:
                    _, m = await _read_published_json(reader)
                    if m["msg"]["cmd"] == "ptReal":
                        frame_osc = base64.b64decode(m["msg"]["data"]["command"][0])
                        self.assertEqual(frame_osc[:4], bytes((0x33, 0x1F, 0x01, 0)))
                        break

                # 6. Verify periodic status poll fires while connected
                saw_poll = False
                for _ in range(5):
                    _, m = await _read_published_json(reader, timeout=1.0)
                    if m["msg"]["cmd"] == "status":
                        saw_poll = True
                        break
                self.assertTrue(saw_poll)

                # 7. Disconnect heater: Connected stays available=True (is_on=False),
                #    all other entities flip to available=False!
                writer.close()
                await writer.wait_closed()
                for _ in range(40):
                    if not dev.connected:
                        break
                    await asyncio.sleep(0.02)

                self.assertFalse(dev.connected)
                self.assertTrue(connected_bs.available)
                self.assertFalse(connected_bs.is_on)
                self.assertFalse(climate.available)
                self.assertFalse(sw_power.available)
                self.assertFalse(sw_osc.available)
                self.assertFalse(sw_lock.available)
                self.assertFalse(sw_stop.available)
                self.assertFalse(night_light.available)
                for sensor in sensors.values():
                    self.assertFalse(sensor.available)
                self.assertIn((f"{SIGNAL_DEVICE_UPDATE}_{dev_id}", ()), signals)
            finally:
                await hub.async_stop()

    async def test_card_only_esphome_mode_does_not_open_mqtt_port(self) -> None:
        hass = _FakeHass()
        hub = LibreveeHub(
            hass,  # type: ignore[arg-type]
            enable_mqtt_hub=False,
            mqtt_port=18883,
            enable_ota_endpoint=False,
        )
        await hub.async_start()
        try:
            self.assertIsNone(hub.bound_port)
            self.assertEqual(len(hass.http.views), 0)
        finally:
            await hub.async_stop()

    async def test_ota_view_default_and_staged_ota(self) -> None:
        hass = _FakeHass()
        hub = LibreveeHub(
            hass,  # type: ignore[arg-type]
            enable_mqtt_hub=False,
            enable_ota_endpoint=True,
        )
        await hub.async_start()
        try:
            view = LibreveeOtaView()
            req = _ota_request(
                hass,
                json.dumps(
                    {
                        "sku": "H7131",
                        "wifiVersionHard": "1.02.00",
                        "wifiVersionSoft": "1.00.30",
                    }
                ).encode(),
            )
            resp = await view.post(req)
            self.assertEqual(resp.status, 200)
            body = json.loads(resp.text)
            self.assertEqual(
                body,
                {
                    "checkVersion": {
                        "sku": "H7131",
                        "versionHard": "1.02.00",
                        "versionSoft": "1.00.30",
                        "needUpdate": False,
                    },
                    "message": "success",
                    "status": 200,
                },
            )

            # Stage an optional local OTA and verify it offers update only to target version
            with tempfile.TemporaryDirectory() as td:
                fw_file = Path(td) / "H7131_TEST.bin"
                fw_file.write_bytes(b"fake-firmware-payload")
                staged = hub.stage_ota(
                    sku="H7131",
                    version_soft="1.00.31",
                    fw_path=fw_file,
                    download_url="http://govee-local.nateshome.net/ota/firmware/H7131_TEST.bin",
                    target_current_soft="1.00.30",
                )
                self.assertEqual(hub.get_staged_ota_bytes("H7131_TEST.bin"), b"fake-firmware-payload")

                resp2 = await view.post(req)
                body2 = json.loads(resp2.text)
                self.assertTrue(body2["checkVersion"]["needUpdate"])
                self.assertEqual(body2["checkVersion"]["versionSoft"], "1.00.31")
                self.assertEqual(body2["checkVersion"]["md5"], staged.md5_16)
                self.assertEqual(body2["checkVersion"]["size"], len(b"fake-firmware-payload"))

                hub.clear_staged_ota()
                self.assertIsNone(hub.get_staged_ota_bytes("H7131_TEST.bin"))
                resp3 = await view.post(req)
                self.assertFalse(json.loads(resp3.text)["checkVersion"]["needUpdate"])
        finally:
            await hub.async_stop()

    async def test_ota_view_refuses_a_body_bigger_than_the_cap(self) -> None:
        hass = _FakeHass()
        hub = LibreveeHub(hass, enable_mqtt_hub=False, enable_ota_endpoint=True)  # type: ignore[arg-type]
        await hub.async_start()
        try:
            view = LibreveeOtaView()
            big = b'{"sku":"' + b"A" * (MAX_OTA_BODY_BYTES + 10) + b'"}'
            # honest Content-Length: refused before any body is read
            resp = await view.post(_ota_request(hass, big, content_length=len(big)))
            self.assertEqual(resp.status, 413)
            # no Content-Length (chunked): refused once the stream passes the cap
            resp = await view.post(_ota_request(hass, big))
            self.assertEqual(resp.status, 413)
            # a normal check still works afterwards
            ok = await view.post(_ota_request(hass, b'{"sku":"H7131"}'))
            self.assertEqual(ok.status, 200)
        finally:
            await hub.async_stop()

    async def test_power_off_is_not_repeated_when_heater_already_off(self) -> None:
        hub = LibreveeHub(_FakeHass(), enable_mqtt_hub=False)  # type: ignore[arg-type]
        dev = hub.seed_device("dev1")
        dev.ga_topic = "GA/0123456789abcdef0123456789abcdef"
        dev.state.has_status = True
        dev.state.power = False
        hub._publish_to_device = AsyncMock(return_value=True)  # type: ignore[method-assign]

        await hub.async_set_power("dev1", False)
        hub._publish_to_device.assert_not_awaited()

        # ON then OFF before the heater reports back: the OFF must still go out.
        await hub.async_set_power("dev1", True)
        await hub.async_set_power("dev1", False)
        self.assertEqual(hub._publish_to_device.await_count, 2)

        dev.power_on_sent = float("-inf")
        dev.state.power = True
        await hub.async_set_power("dev1", False)
        self.assertEqual(hub._publish_to_device.await_count, 3)

    async def test_heat_never_starts_by_surprise(self) -> None:
        hub = LibreveeHub(_FakeHass(), enable_mqtt_hub=False)  # type: ignore[arg-type]
        dev = hub.seed_device("dev1")
        dev.ga_topic = "GA/0123456789abcdef0123456789abcdef"
        dev.state.has_status = True
        hub.async_send_ptreal = AsyncMock(return_value=True)  # type: ignore[method-assign]

        # Auto Stop is only reported in Auto mode. Until then it must be sent as "on",
        # or switching to Auto would stop the heater from stopping at its target.
        await hub.async_set_mode("dev1", MODE_AUTO, power_on=True)
        frame = base64.b64decode(hub.async_send_ptreal.await_args.args[1][0])
        self.assertEqual(frame[:4], bytes((0x3A, 0x05, 0x03, 0x01)))

        # Running fan-only: a new target or an Auto Stop change would switch to heating.
        dev.state.power = True
        dev.state.mode = MODE_FAN_ONLY
        hub.async_send_ptreal.reset_mock()
        with self.assertRaises(ServiceValidationError):
            await LibreveeHeaterClimate(hub, "dev1").async_set_temperature(
                **{ATTR_TEMPERATURE: 72}
            )
        with self.assertRaises(ServiceValidationError):
            await LibreveeAutoStopSwitch(hub, "dev1").async_turn_off()
        hub.async_send_ptreal.assert_not_awaited()

    async def test_lovelace_resource_registration_updates_in_place(self) -> None:
        resources = _FakeResources()
        hass = _FakeHass()
        hass.data["lovelace"] = SimpleNamespace(
            resource_mode="storage", resources=resources
        )
        fake_integration = SimpleNamespace(version="0.1.0")

        with patch(
            "custom_components.librevee.async_get_integration",
            AsyncMock(return_value=fake_integration),
        ):
            # 1. First call creates the resource
            await _async_add_resource(hass)  # type: ignore[arg-type]
            self.assertEqual(len(resources.created), 1)
            self.assertEqual(
                resources.created[0],
                {"res_type": "module", "url": f"{CARD_URL}?v=0.1.0"},
            )

            # 2. Second call with same version does nothing
            await _async_add_resource(hass)  # type: ignore[arg-type]
            self.assertEqual(len(resources.created), 1)
            self.assertEqual(len(resources.updated), 0)

        # 3. Version bump updates existing entry in place without duplicating
        fake_integration_v2 = SimpleNamespace(version="0.2.0")
        with patch(
            "custom_components.librevee.async_get_integration",
            AsyncMock(return_value=fake_integration_v2),
        ):
            await _async_add_resource(hass)  # type: ignore[arg-type]
            self.assertEqual(len(resources.created), 1)
            self.assertEqual(len(resources.updated), 1)
            self.assertEqual(
                resources.updated[0],
                ("id_1", {"url": f"{CARD_URL}?v=0.2.0"}),
            )


class TestBrokerSessions(unittest.TestCase):
    """The broker has no passwords: an established heater session must not be taken over."""

    DEVICE = "A5:3F:60:74:F4:2E:4D:C2"

    def setUp(self) -> None:
        self.hub = LibreveeHub(_FakeHass(), enable_mqtt_hub=False)  # type: ignore[arg-type]
        patcher = patch("custom_components.librevee.hub.async_dispatcher_send")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _writer(self) -> MagicMock:
        writer = MagicMock()
        writer.is_closing.return_value = False
        return writer

    def _status(self, writer: MagicMock, ip: str, device: str | None = None) -> str | None:
        payload = json.dumps({"device": device or self.DEVICE, "sku": "H7131", "state": {"onOff": 1}})
        return self.hub._handle_ga_publish(
            payload_bytes=payload.encode(),
            writer=writer,
            peer_ip=ip,
            client_id="c",
            topic_hash="h",
            gd_topic="GD/h",
            ga_topic="GA/h",
            current_device_id=None,
        )

    def test_another_address_cannot_take_a_live_session(self) -> None:
        heater, intruder = self._writer(), self._writer()
        self._status(heater, "192.0.2.10")
        with self.assertRaises(_SessionRefused):
            self._status(intruder, "192.0.2.99")
        heater.close.assert_not_called()
        self.assertIs(self.hub.devices[self.DEVICE].writer, heater)
        self.assertEqual(self.hub.devices[self.DEVICE].device_ip, "192.0.2.10")

    def test_same_address_reconnects_and_a_silent_session_can_move(self) -> None:
        first, second, third = self._writer(), self._writer(), self._writer()
        self._status(first, "192.0.2.10")
        self._status(second, "192.0.2.10")  # the heater came back: the old socket is dropped
        first.close.assert_called_once()
        self.hub.devices[self.DEVICE].last_seen -= 1000  # silent for longer than the client timeout
        self._status(third, "192.0.2.20")  # it has a new address
        self.assertIs(self.hub.devices[self.DEVICE].writer, third)

    def test_unknown_device_ids_are_capped(self) -> None:
        writer = self._writer()
        for i in range(40):
            self._status(writer, "192.0.2.50", device=f"dev-{i}")
        self.assertEqual(len(self.hub.devices), 16)


if __name__ == "__main__":
    unittest.main()
