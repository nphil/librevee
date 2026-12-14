"""Unit tests for Librevee Govee H7131 and MQTT protocol codecs."""

from __future__ import annotations

import asyncio
import base64
import struct
import unittest

from custom_components.librevee.const import (
    MODE_AUTO,
    MODE_FAN_ONLY,
    MODE_HIGH,
    MODE_LOW,
    MODE_MEDIUM,
)
from custom_components.librevee.protocol import (
    MQTT_CONNECT,
    MQTT_SUBSCRIBE,
    HeaterState,
    apply_status_payload,
    build_frame,
    build_mqtt_publish,
    build_ptreal_command,
    build_status_query,
    build_turn_command,
    cmd_child_lock,
    cmd_mode_auto,
    cmd_mode_fan_only,
    cmd_mode_heat,
    cmd_night_light_brightness,
    cmd_night_light_power,
    cmd_night_light_rgb,
    cmd_oscillation,
    decode_op_frame,
    encode_rem_len,
    extract_device_hash,
    parse_mqtt_connect,
    read_mqtt_packet,
    verify_frame,
)

LIVE_H7131_STATUS = {
    "proType": 2,
    "sku": "H7131",
    "device": "A5:3F:60:74:F4:2E:4D:C2",
    "softVersion": "1.00.30",
    "wifiSoftVersion": "1.00.30",
    "cmd": "status",
    "type": 0,
    "transaction": "1234567890",
    "pactType": 1,
    "pactCode": 1,
    "state": {
        "onOff": 0,
        "sta": {"stc": "01_1_52_170", "setTem": 6980, "curTem": 6692},
        "result": 1,
    },
    "op": {
        "command": [
            "qhICAAAAAAAAAAAAAAAAAAAAALo=",
            "qhMAARQAAANHAYYbvB7cHOgAAP4=",
            "qhMBAAgAAANLAIYdTB7cHOgAABk=",
            "qhEAAAAAAAAAAAAAAAAAAAAAALs=",
            "qgUDAZtEhhtEHtwc6AAAAAAAAJ0=",
            "qhYBBwAWAAAAAAAAAAAAAAAAAKw=",
            "qghWmVQ4waQAAAAAAAAAAAAAAGQ=",
            "qhkFoAAAAAAAAAAAAAAAAAAAABY=",
            "qhoAAZtEAQL4dQAAAAAAAAAAAOA=",
            "qhsBAAEAAAAAAAAAAAAAAAAAALE=",
            "qhsFDQAA/wAAAAAAAAAAAAAAAEY=",
            "qh4BAgAAAAAAAAAAAAAAAAAAALc=",
            "qh8BAAAAAAAAAAAAAAAAAAAAALQ=",
            "qhcAAAAAAAAAAAAAAAAAAAAAAL0=",
            "qiMAAH1VAAA3vAAAAAAAAAAAACo=",
        ]
    },
}


def _mqtt_str(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("!H", len(raw)) + raw


def build_qcloud_connect_packet(
    *,
    client_id: str,
    will_topic: str,
    will_msg: str,
    username: str,
    password: str | None = None,
    undercount: int = 12,
) -> bytes:
    """Build an MQTT 3.1 CONNECT packet reproducing qcloud's rem_len under-count."""
    conn_flags = 0x02 | 0x04 | 0x80  # CleanSession + Will + Username
    if password is not None:
        conn_flags |= 0x40
    body = (
        _mqtt_str("MQIsdp")
        + bytes((3, conn_flags))
        + struct.pack("!H", 60)
        + _mqtt_str(client_id)
        + _mqtt_str(will_topic)
        + _mqtt_str(will_msg)
        + _mqtt_str(username)
    )
    if password is not None:
        body += _mqtt_str(password)
    declared_len = len(body) - undercount
    return b"\x10" + encode_rem_len(declared_len) + body


def build_subscribe_packet(pkt_id: int, topic: str, qos: int = 0) -> bytes:
    body = struct.pack("!H", pkt_id) + _mqtt_str(topic) + bytes((qos,))
    return b"\x82" + encode_rem_len(len(body)) + body


class TestProtocolFrames(unittest.TestCase):
    """Test Govee 20-byte frame encoding and decoding."""

    def test_build_and_verify_frame(self) -> None:
        frame = build_frame((0x33, 0x1F, 0x01, 0x01))
        self.assertEqual(len(frame), 20)
        self.assertTrue(verify_frame(frame))
        self.assertEqual(frame[0:4], bytes((0x33, 0x1F, 0x01, 0x01)))
        self.assertEqual(frame[4:19], bytes(15))
        self.assertEqual(frame[19], 0x33 ^ 0x1F ^ 0x01 ^ 0x01)

        bad = bytearray(frame)
        bad[19] ^= 0xFF
        self.assertFalse(verify_frame(bytes(bad)))
        self.assertFalse(verify_frame(b"\xaa\x05"))

        with self.assertRaises(ValueError):
            build_frame([0] * 20)

    def test_decode_live_captured_h7131_status(self) -> None:
        state = HeaterState()
        updated = apply_status_payload(LIVE_H7131_STATUS, state)
        self.assertTrue(updated)
        self.assertTrue(state.has_status)
        self.assertEqual(state.sku, "H7131")
        self.assertEqual(state.device_id, "A5:3F:60:74:F4:2E:4D:C2")
        self.assertEqual(state.sw_version, "1.00.30")
        self.assertEqual(state.wifi_sw_version, "1.00.30")
        self.assertFalse(state.power)
        self.assertAlmostEqual(state.current_temp_f or 0.0, 66.92)
        self.assertAlmostEqual(state.target_temp_f or 0.0, 69.80)
        self.assertEqual(state.mode, MODE_AUTO)
        self.assertTrue(state.auto_stop)
        self.assertTrue(state.display_f)
        self.assertTrue(state.oscillation)
        self.assertFalse(state.child_lock)
        self.assertFalse(state.night_light_on)
        self.assertEqual(state.night_light_brightness, 1)
        self.assertEqual(state.night_light_rgb, (0, 0, 255))
        self.assertTrue(state.display_on)

    def test_decode_all_modes_and_controls(self) -> None:
        state = HeaterState()
        self.assertTrue(decode_op_frame(build_frame((0xAA, 0x05, 0x09)), state))
        self.assertEqual(state.mode, MODE_FAN_ONLY)

        for level, expected in ((1, MODE_LOW), (2, MODE_MEDIUM), (3, MODE_HIGH)):
            self.assertTrue(
                decode_op_frame(build_frame((0xAA, 0x05, 0x01, level)), state)
            )
            self.assertEqual(state.mode, expected)

        # Auto mode with Celsius flag (high bit 0), auto_stop=False, 72.00°F
        u16 = 7200
        self.assertTrue(
            decode_op_frame(
                build_frame((0xAA, 0x05, 0x03, 0x00, (u16 >> 8) & 0xFF, u16 & 0xFF)),
                state,
            )
        )
        self.assertEqual(state.mode, MODE_AUTO)
        self.assertFalse(state.auto_stop)
        self.assertFalse(state.display_f)
        self.assertAlmostEqual(state.target_temp_f or 0.0, 72.0)

        # Oscillation off, child lock on
        self.assertTrue(decode_op_frame(build_frame((0xAA, 0x1F, 0x00, 0x01)), state))
        self.assertFalse(state.oscillation)
        self.assertTrue(state.child_lock)

        # Night light on, brightness 75%, RGB warm amber
        self.assertTrue(
            decode_op_frame(build_frame((0xAA, 0x1B, 0x01, 0x01, 75)), state)
        )
        self.assertTrue(state.night_light_on)
        self.assertEqual(state.night_light_brightness, 75)

        self.assertTrue(
            decode_op_frame(
                build_frame((0xAA, 0x1B, 0x05, 0x0D, 255, 160, 40)), state
            )
        )
        self.assertEqual(state.night_light_rgb, (255, 160, 40))

        # Display off
        self.assertTrue(decode_op_frame(build_frame((0xAA, 0x16, 0x00)), state))
        self.assertFalse(state.display_on)

    def test_command_frame_encoders(self) -> None:
        raw_fan = base64.b64decode(cmd_mode_fan_only(power_on=True))
        self.assertTrue(verify_frame(raw_fan))
        self.assertEqual(raw_fan[:3], bytes((0x3A, 0x05, 0x09)))

        for level in (1, 2, 3):
            raw = base64.b64decode(cmd_mode_heat(level, power_on=True))
            self.assertTrue(verify_frame(raw))
            self.assertEqual(raw[:4], bytes((0x3A, 0x05, 0x01, level)))

        with self.assertRaises(ValueError):
            cmd_mode_heat(4)

        # Auto 70°F, auto_stop=True, display_f=True, power_on=False (0x33)
        raw_auto = base64.b64decode(
            cmd_mode_auto(70.0, auto_stop=True, display_f=True, power_on=False)
        )
        self.assertTrue(verify_frame(raw_auto))
        self.assertEqual(raw_auto[:4], bytes((0x33, 0x05, 0x03, 0x01)))
        u16 = (raw_auto[4] << 8) | raw_auto[5]
        self.assertTrue(bool(u16 & 0x8000))
        self.assertEqual(u16 & 0x7FFF, 7000)

        # Clamping bounds 41..86°F
        raw_low = base64.b64decode(cmd_mode_auto(20.0, power_on=True))
        self.assertEqual(raw_low[0], 0x3A)
        self.assertEqual((((raw_low[4] << 8) | raw_low[5]) & 0x7FFF), 4100)
        raw_hi = base64.b64decode(cmd_mode_auto(120.0, power_on=True))
        self.assertEqual((((raw_hi[4] << 8) | raw_hi[5]) & 0x7FFF), 8600)

        self.assertEqual(
            base64.b64decode(cmd_oscillation(True))[:4], bytes((0x33, 0x1F, 0x01, 1))
        )
        self.assertEqual(
            base64.b64decode(cmd_child_lock(True))[:4], bytes((0x33, 0x1F, 0x02, 1))
        )
        self.assertEqual(
            base64.b64decode(cmd_night_light_power(True))[:5],
            bytes((0x3A, 0x1B, 0x01, 0x01, 1)),
        )
        self.assertEqual(
            base64.b64decode(cmd_night_light_brightness(0))[:5],
            bytes((0x3A, 0x1B, 0x01, 0x02, 1)),
        )
        self.assertEqual(
            base64.b64decode(cmd_night_light_brightness(150))[:5],
            bytes((0x3A, 0x1B, 0x01, 0x02, 100)),
        )
        self.assertEqual(
            base64.b64decode(cmd_night_light_rgb(10, 200, 300))[:7],
            bytes((0x3A, 0x1B, 0x05, 0x0D, 10, 200, 255)),
        )

    def test_command_envelopes_and_hash_extraction(self) -> None:
        ga = "GA/0123456789abcdef0123456789abcdef"
        st = build_status_query(ga, transaction="tx1")
        self.assertEqual(st["msg"]["cmd"], "status")
        self.assertEqual(st["msg"]["type"], 0)
        self.assertEqual(st["msg"]["data"], {})
        self.assertEqual(st["msg"]["accountTopic"], ga)

        turn = build_turn_command(ga, True, transaction="tx2")
        self.assertEqual(turn["msg"]["cmd"], "turn")
        self.assertEqual(turn["msg"]["type"], 1)
        self.assertEqual(turn["msg"]["data"], {"val": 1})

        frame = cmd_oscillation(True)
        pt = build_ptreal_command(ga, [frame], transaction="tx3")
        self.assertEqual(pt["msg"]["cmd"], "ptReal")
        self.assertEqual(pt["msg"]["data"], {"command": [frame]})

        self.assertEqual(
            extract_device_hash(
                "GD/0123456789abcdef0123456789abcdef;21010406;ab12c;2147483647"
            ),
            "0123456789abcdef0123456789abcdef",
        )
        self.assertEqual(
            extract_device_hash("LWT/GD/0123456789abcdef0123456789abcdef"),
            "0123456789abcdef0123456789abcdef",
        )
        self.assertIsNone(extract_device_hash("unrelated/topic"))

    def test_mqtt_rem_len_and_publish(self) -> None:
        self.assertEqual(encode_rem_len(0), b"\x00")
        self.assertEqual(encode_rem_len(127), b"\x7f")
        self.assertEqual(encode_rem_len(128), b"\x80\x01")
        self.assertEqual(encode_rem_len(16384), b"\x80\x80\x01")
        pkt = build_mqtt_publish("GD/test", b"{}", qos=0)
        self.assertEqual(pkt[0], 0x30)


class TestMqttConnectQcloudQuirk(unittest.IsolatedAsyncioTestCase):
    """Test handling of Tencent qcloud SDK's CONNECT rem_len under-count."""

    async def test_qcloud_12_byte_undercount_keeps_stream_aligned(self) -> None:
        dev_hash = "0123456789abcdef0123456789abcdef"
        username = f"GD/{dev_hash};21010406;ab12c;2147483647"
        connect_raw = build_qcloud_connect_packet(
            client_id=f"GD/{dev_hash}",
            will_topic=f"LWT/GD/{dev_hash}",
            will_msg='{"status":"offline"}',
            username=username,
            undercount=12,
        )
        sub_raw = build_subscribe_packet(1, f"GD/{dev_hash}", qos=0)

        reader = asyncio.StreamReader()
        reader.feed_data(connect_raw + sub_raw)
        reader.feed_eof()

        pkt1 = await read_mqtt_packet(reader)
        self.assertIsNotNone(pkt1)
        ptype1, _, data1 = pkt1  # type: ignore[misc]
        self.assertEqual(ptype1, MQTT_CONNECT)

        conn = await parse_mqtt_connect(data1, reader)
        self.assertEqual(conn.protocol_name, "MQIsdp")
        self.assertEqual(conn.protocol_level, 3)
        self.assertEqual(conn.keepalive, 60)
        self.assertEqual(conn.username, username)
        self.assertEqual(conn.will_topic, f"LWT/GD/{dev_hash}")
        self.assertEqual(conn.extra_bytes_consumed, 12)

        # Next packet on stream MUST be the intact SUBSCRIBE packet!
        pkt2 = await read_mqtt_packet(reader)
        self.assertIsNotNone(pkt2)
        ptype2, _, data2 = pkt2  # type: ignore[misc]
        self.assertEqual(ptype2, MQTT_SUBSCRIBE)
        self.assertEqual(struct.unpack("!H", data2[:2])[0], 1)

    async def test_qcloud_undercount_with_password(self) -> None:
        dev_hash = "fedcba9876543210fedcba9876543210"
        username = f"GD/{dev_hash};21010406;xyz99;2147483647"
        connect_raw = build_qcloud_connect_packet(
            client_id=f"GD/{dev_hash}",
            will_topic=f"LWT/GD/{dev_hash}",
            will_msg="offline",
            username=username,
            password="secret-password",
            undercount=12,
        )
        sub_raw = build_subscribe_packet(7, f"GD/{dev_hash}", qos=0)

        reader = asyncio.StreamReader()
        reader.feed_data(connect_raw + sub_raw)
        reader.feed_eof()

        pkt1 = await read_mqtt_packet(reader)
        assert pkt1 is not None
        conn = await parse_mqtt_connect(pkt1[2], reader)
        self.assertEqual(conn.username, username)
        self.assertTrue(conn.has_password)
        self.assertEqual(conn.extra_bytes_consumed, 12)

        pkt2 = await read_mqtt_packet(reader)
        assert pkt2 is not None
        self.assertEqual(pkt2[0], MQTT_SUBSCRIBE)
        self.assertEqual(struct.unpack("!H", pkt2[2][:2])[0], 7)


if __name__ == "__main__":
    unittest.main()
