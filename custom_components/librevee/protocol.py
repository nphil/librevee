"""Pure-Python Govee local MQTT and H7131 ptReal protocol codec."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Sequence
from dataclasses import dataclass, field
import re
import struct
import time
from typing import Any

from .const import (
    MAX_TEMP_F,
    MIN_TEMP_F,
    MODE_AUTO,
    MODE_FAN_ONLY,
    MODE_HIGH,
    MODE_LOW,
    MODE_MEDIUM,
)

_TOPIC_HASH_RE = re.compile(r"(?:^|/)(?:GD|GA)/([0-9a-fA-F]{16,64})(?:$|;)")

# Largest MQTT packet the broker accepts; heater traffic is a few hundred bytes.
MAX_PACKET_LENGTH = 1 << 20

FRAME_LENGTH = 20

# MQTT packet types
MQTT_CONNECT = 1
MQTT_CONNACK = 2
MQTT_PUBLISH = 3
MQTT_PUBACK = 4
MQTT_PUBREC = 5
MQTT_PUBREL = 6
MQTT_PUBCOMP = 7
MQTT_SUBSCRIBE = 8
MQTT_SUBACK = 9
MQTT_UNSUBSCRIBE = 10
MQTT_UNSUBACK = 11
MQTT_PINGREQ = 12
MQTT_PINGRESP = 13
MQTT_DISCONNECT = 14


# ---------------------------------------------------------------------------
# 20-byte Govee ptReal / op.command frame codec
# ---------------------------------------------------------------------------


def build_frame(payload: Sequence[int]) -> bytes:
    """Build a 20-byte Govee frame padded with 0x00 and trailing XOR checksum."""
    if len(payload) > FRAME_LENGTH - 1:
        raise ValueError(f"Frame payload too long ({len(payload)} > {FRAME_LENGTH - 1})")
    buf = bytearray(FRAME_LENGTH)
    for idx, val in enumerate(payload):
        buf[idx] = val & 0xFF
    xor = 0
    for b in buf[:-1]:
        xor ^= b
    buf[-1] = xor
    return bytes(buf)


def verify_frame(frame: bytes) -> bool:
    """Return True if frame is 20 bytes and its trailing XOR checksum matches."""
    if len(frame) != FRAME_LENGTH:
        return False
    xor = 0
    for b in frame[:-1]:
        xor ^= b
    return xor == frame[-1]


def encode_frame_b64(payload: Sequence[int]) -> str:
    """Build and base64-encode a 20-byte Govee command frame."""
    return base64.b64encode(build_frame(payload)).decode("ascii")


def cmd_mode_fan_only(*, power_on: bool = True) -> str:
    """Encode Fan Only mode command (0x3A switches mode & turns on; 0x33 keeps power)."""
    lead = 0x3A if power_on else 0x33
    return encode_frame_b64((lead, 0x05, 0x09))


def cmd_mode_heat(level: int, *, power_on: bool = True) -> str:
    """Encode Low (1), Medium (2), or High (3) heat mode command."""
    if level not in (1, 2, 3):
        raise ValueError(f"Heat level must be 1, 2, or 3 (got {level})")
    lead = 0x3A if power_on else 0x33
    return encode_frame_b64((lead, 0x05, 0x01, level))


def cmd_mode_auto(
    temp_f: float,
    *,
    auto_stop: bool = True,
    display_f: bool = True,
    power_on: bool = False,
) -> str:
    """Encode Auto thermostat mode command with target temperature in °F (41..86)."""
    clamped = max(float(MIN_TEMP_F), min(float(MAX_TEMP_F), float(temp_f)))
    u16 = (0x8000 if display_f else 0) | int(round(clamped * 100))
    lead = 0x3A if power_on else 0x33
    return encode_frame_b64(
        (
            lead,
            0x05,
            0x03,
            1 if auto_stop else 0,
            (u16 >> 8) & 0xFF,
            u16 & 0xFF,
        )
    )


def cmd_oscillation(enabled: bool) -> str:
    """Encode oscillation on/off command."""
    return encode_frame_b64((0x33, 0x1F, 0x01, 1 if enabled else 0))


def cmd_child_lock(enabled: bool) -> str:
    """Encode child lock on/off command."""
    return encode_frame_b64((0x33, 0x1F, 0x02, 1 if enabled else 0))


def cmd_night_light_power(enabled: bool) -> str:
    """Encode night light power on/off command."""
    return encode_frame_b64((0x3A, 0x1B, 0x01, 0x01, 1 if enabled else 0))


def cmd_night_light_brightness(pct: int) -> str:
    """Encode night light brightness (1..100%) command."""
    clamped = max(1, min(100, int(pct)))
    return encode_frame_b64((0x3A, 0x1B, 0x01, 0x02, clamped))


def cmd_night_light_rgb(r: int, g: int, b: int) -> str:
    """Encode night light RGB color command."""
    return encode_frame_b64(
        (
            0x3A,
            0x1B,
            0x05,
            0x0D,
            max(0, min(255, int(r))),
            max(0, min(255, int(g))),
            max(0, min(255, int(b))),
        )
    )


# ---------------------------------------------------------------------------
# Govee MQTT JSON command envelopes
# ---------------------------------------------------------------------------


_last_transaction_ms = 0


def make_transaction_id() -> str:
    """Return a strictly increasing string transaction identifier."""
    global _last_transaction_ms
    _last_transaction_ms = max(int(time.time() * 1000), _last_transaction_ms + 1)
    return f"u_{_last_transaction_ms}"


def build_command_envelope(
    account_topic: str,
    cmd: str,
    data: dict[str, Any],
    *,
    cmd_type: int = 1,
    transaction: str | None = None,
) -> dict[str, Any]:
    """Build the standard Govee MQTT command wrapper sent to GD/<hash>."""
    return {
        "msg": {
            "accountTopic": account_topic,
            "cmd": cmd,
            "cmdVersion": 0,
            "data": data,
            "transaction": transaction or make_transaction_id(),
            "type": cmd_type,
        }
    }


def build_status_query(
    account_topic: str, *, transaction: str | None = None
) -> dict[str, Any]:
    """Build a status query command."""
    return build_command_envelope(
        account_topic, "status", {}, cmd_type=0, transaction=transaction
    )


def build_turn_command(
    account_topic: str, on: bool, *, transaction: str | None = None
) -> dict[str, Any]:
    """Build a power turn on/off command."""
    return build_command_envelope(
        account_topic,
        "turn",
        {"val": 1 if on else 0},
        cmd_type=1,
        transaction=transaction,
    )


def build_ptreal_command(
    account_topic: str, frames: list[str], *, transaction: str | None = None
) -> dict[str, Any]:
    """Build a ptReal command carrying one or more base64-encoded 20-byte frames."""
    return build_command_envelope(
        account_topic,
        "ptReal",
        {"command": frames},
        cmd_type=1,
        transaction=transaction,
    )


# ---------------------------------------------------------------------------
# Status model & decoder
# ---------------------------------------------------------------------------


@dataclass
class HeaterState:
    """Decoded hardware state for a Govee heater."""

    has_status: bool = False
    sku: str = "H7131"
    device_id: str = ""
    sw_version: str = ""
    wifi_sw_version: str = ""
    power: bool = False
    current_temp_f: float | None = None
    target_temp_f: float | None = None
    display_f: bool = True
    mode: str | None = None
    # Only reported while the heater is in Auto mode. Until then assume it is on, so a
    # switch to Auto never silently disables "stop heating at the target".
    auto_stop: bool = True
    oscillation: bool = False
    child_lock: bool = False
    night_light_on: bool = False
    night_light_brightness: int = 100
    night_light_rgb: tuple[int, int, int] = (255, 255, 255)
    display_on: bool = True
    raw_status: dict[str, Any] = field(default_factory=dict)


def decode_op_frame(frame: bytes, state: HeaterState) -> bool:
    """Decode a single 20-byte 0xAA status frame into state.

    Returns True if the frame was valid and recognized.
    """
    if not verify_frame(frame) or frame[0] != 0xAA:
        return False

    cmd = frame[1]
    if cmd == 0x05:
        sub = frame[2]
        if sub == 0x09:
            state.mode = MODE_FAN_ONLY
            return True
        if sub == 0x01:
            level_map = {1: MODE_LOW, 2: MODE_MEDIUM, 3: MODE_HIGH}
            if frame[3] in level_map:
                state.mode = level_map[frame[3]]
                return True
            return False
        if sub == 0x03:
            state.mode = MODE_AUTO
            state.auto_stop = frame[3] == 1
            hi = frame[4]
            lo = frame[5]
            state.display_f = bool(hi & 0x80)
            state.target_temp_f = (((hi << 8) | lo) & 0x7FFF) / 100.0
            return True
        return False

    if cmd == 0x1F:
        state.oscillation = frame[2] == 1
        state.child_lock = frame[3] == 1
        return True

    if cmd == 0x1B:
        sub = frame[2]
        if sub == 0x01:
            state.night_light_on = frame[3] == 1
            if 1 <= frame[4] <= 100:
                state.night_light_brightness = frame[4]
            return True
        if sub == 0x05 and frame[3] == 0x0D:
            state.night_light_rgb = (frame[4], frame[5], frame[6])
            return True
        return False

    if cmd == 0x16:
        state.display_on = frame[2] == 1
        return True

    return False


def apply_status_payload(payload: dict[str, Any], state: HeaterState) -> bool:
    """Apply a JSON message published on GA/<hash> to HeaterState.

    Returns True if the payload contained device status information.
    """
    if not isinstance(payload, dict):
        return False

    sku = payload.get("sku")
    if isinstance(sku, str) and sku:
        state.sku = sku

    dev_id = payload.get("device")
    if isinstance(dev_id, str) and dev_id:
        state.device_id = dev_id

    sw = payload.get("softVersion")
    if isinstance(sw, str) and sw:
        state.sw_version = sw

    wifi_sw = payload.get("wifiSoftVersion")
    if isinstance(wifi_sw, str) and wifi_sw:
        state.wifi_sw_version = wifi_sw

    updated = False

    st = payload.get("state")
    if isinstance(st, dict):
        if "onOff" in st and st["onOff"] is not None:
            state.power = bool(int(st["onOff"]))
            updated = True
        sta = st.get("sta")
        if isinstance(sta, dict):
            if "curTem" in sta and sta["curTem"] is not None:
                state.current_temp_f = int(sta["curTem"]) / 100.0
                updated = True
            if "setTem" in sta and sta["setTem"] is not None:
                state.target_temp_f = int(sta["setTem"]) / 100.0
                updated = True

    op = payload.get("op")
    if isinstance(op, dict):
        cmds = op.get("command")
        if isinstance(cmds, list):
            for entry in cmds:
                if not isinstance(entry, str):
                    continue
                try:
                    raw = base64.b64decode(entry)
                except Exception:  # noqa: BLE001
                    continue
                if decode_op_frame(raw, state):
                    updated = True

    if updated or payload.get("cmd") == "status":
        state.has_status = True
        state.raw_status = payload
        return True

    return False


# ---------------------------------------------------------------------------
# Minimal MQTT 3.1 / 3.1.1 wire codec (with Tencent qcloud CONNECT quirk)
# ---------------------------------------------------------------------------


def extract_device_hash(value: str | None) -> str | None:
    """Extract the 32-hex Govee topic hash from a username, will, or topic."""
    if not value:
        return None
    match = _TOPIC_HASH_RE.search(value)
    return match.group(1) if match else None


def encode_rem_len(n: int) -> bytes:
    """Encode an MQTT Remaining Length variable byte integer."""
    if n < 0:
        raise ValueError("Remaining length cannot be negative")
    out = bytearray()
    while True:
        byte = n % 128
        n //= 128
        if n > 0:
            byte |= 0x80
        out.append(byte)
        if n == 0:
            break
    return bytes(out)


def parse_mqtt_string(buf: bytes, pos: int) -> tuple[str, int]:
    """Decode a length-prefixed UTF-8 MQTT string starting at pos."""
    if pos + 2 > len(buf):
        raise ValueError("Truncated MQTT string length")
    slen = struct.unpack("!H", buf[pos : pos + 2])[0]
    pos += 2
    if pos + slen > len(buf):
        raise ValueError(f"Truncated MQTT string body (need {slen}, have {len(buf) - pos})")
    text = buf[pos : pos + slen].decode("utf-8", errors="replace")
    return text, pos + slen


def build_mqtt_connack(return_code: int = 0, session_present: int = 0) -> bytes:
    """Build a CONNACK packet."""
    return bytes((0x20, 0x02, session_present & 0x01, return_code & 0xFF))


def build_mqtt_publish(
    topic: str, payload: bytes, qos: int = 0, pkt_id: int = 1
) -> bytes:
    """Build a PUBLISH packet."""
    t_bytes = topic.encode("utf-8")
    body = struct.pack("!H", len(t_bytes)) + t_bytes
    header = 0x30 | ((qos & 0x03) << 1)
    if qos > 0:
        body += struct.pack("!H", pkt_id & 0xFFFF)
    body += payload
    return bytes((header,)) + encode_rem_len(len(body)) + body


def build_mqtt_puback(pkt_id: int) -> bytes:
    """Build a PUBACK packet."""
    return b"\x40\x02" + struct.pack("!H", pkt_id & 0xFFFF)


def build_mqtt_pubrec(pkt_id: int) -> bytes:
    """Build a PUBREC packet."""
    return b"\x50\x02" + struct.pack("!H", pkt_id & 0xFFFF)


def build_mqtt_pubcomp(pkt_id: int) -> bytes:
    """Build a PUBCOMP packet."""
    return b"\x70\x02" + struct.pack("!H", pkt_id & 0xFFFF)


def build_mqtt_suback(pkt_id: int, granted_qos: Sequence[int]) -> bytes:
    """Build a SUBACK packet."""
    body = struct.pack("!H", pkt_id & 0xFFFF) + bytes(q & 0xFF for q in granted_qos)
    return b"\x90" + encode_rem_len(len(body)) + body


def build_mqtt_unsuback(pkt_id: int) -> bytes:
    """Build an UNSUBACK packet."""
    return b"\xb0\x02" + struct.pack("!H", pkt_id & 0xFFFF)


def build_mqtt_pingresp() -> bytes:
    """Build a PINGRESP packet."""
    return b"\xd0\x00"


@dataclass
class MqttConnectPacket:
    """Parsed MQTT CONNECT packet."""

    protocol_name: str
    protocol_level: int
    connect_flags: int
    keepalive: int
    client_id: str
    will_topic: str | None = None
    will_message: str | None = None
    username: str | None = None
    has_password: bool = False
    extra_bytes_consumed: int = 0


async def read_mqtt_packet(
    reader: asyncio.StreamReader,
) -> tuple[int, int, bytes] | None:
    """Read one MQTT fixed header + remaining payload from an asyncio stream.

    Returns (packet_type, flags, payload) or None on clean EOF.
    """
    first = await reader.read(1)
    if not first:
        return None
    header = first[0]
    ptype = (header >> 4) & 0x0F
    flags = header & 0x0F

    mult = 1
    rem_len = 0
    for _ in range(4):
        b_raw = await reader.read(1)
        if not b_raw:
            return None
        b = b_raw[0]
        rem_len += (b & 0x7F) * mult
        if not (b & 0x80):
            break
        mult *= 128
    else:
        raise ValueError("Malformed MQTT remaining length (>4 bytes)")

    if rem_len > MAX_PACKET_LENGTH:
        raise ValueError(f"MQTT packet too large ({rem_len} bytes)")

    payload = await reader.readexactly(rem_len) if rem_len > 0 else b""
    return ptype, flags, payload


async def parse_mqtt_connect(
    data: bytes, reader: asyncio.StreamReader
) -> MqttConnectPacket:
    """Parse an MQTT CONNECT payload, handling Tencent qcloud's rem_len under-count.

    On Govee H7131 (qcloud SDK), CONNECT's rem_len is 12 bytes shorter than the
    actual payload because the username string's declared length extends past
    rem_len. We detect any overrun on username (and password if present) and
    consume the trailing bytes directly from reader before returning so the
    stream stays aligned for the next MQTT packet.
    """
    extra_consumed = 0

    async def _ensure(needed: int) -> None:
        nonlocal data, extra_consumed
        if needed > len(data):
            extra = needed - len(data)
            data += await reader.readexactly(extra)
            extra_consumed += extra

    pos = 0
    protocol_name, pos = parse_mqtt_string(data, pos)
    await _ensure(pos + 4)
    protocol_level = data[pos]
    connect_flags = data[pos + 1]
    keepalive = struct.unpack("!H", data[pos + 2 : pos + 4])[0]
    pos += 4

    await _ensure(pos + 2)
    cid_len = struct.unpack("!H", data[pos : pos + 2])[0]
    await _ensure(pos + 2 + cid_len)
    client_id, pos = parse_mqtt_string(data, pos)

    will_topic: str | None = None
    will_message: str | None = None
    if connect_flags & 0x04:
        await _ensure(pos + 2)
        wt_len = struct.unpack("!H", data[pos : pos + 2])[0]
        await _ensure(pos + 2 + wt_len)
        will_topic, pos = parse_mqtt_string(data, pos)

        await _ensure(pos + 2)
        wm_len = struct.unpack("!H", data[pos : pos + 2])[0]
        await _ensure(pos + 2 + wm_len)
        will_message, pos = parse_mqtt_string(data, pos)

    username: str | None = None
    if connect_flags & 0x80:
        await _ensure(pos + 2)
        ulen = struct.unpack("!H", data[pos : pos + 2])[0]
        await _ensure(pos + 2 + ulen)
        username, pos = parse_mqtt_string(data, pos)

    has_password = bool(connect_flags & 0x40)
    if has_password:
        await _ensure(pos + 2)
        plen = struct.unpack("!H", data[pos : pos + 2])[0]
        await _ensure(pos + 2 + plen)
        _, pos = parse_mqtt_string(data, pos)

    return MqttConnectPacket(
        protocol_name=protocol_name,
        protocol_level=protocol_level,
        connect_flags=connect_flags,
        keepalive=keepalive,
        client_id=client_id,
        will_topic=will_topic,
        will_message=will_message,
        username=username,
        has_password=has_password,
        extra_bytes_consumed=extra_consumed,
    )
