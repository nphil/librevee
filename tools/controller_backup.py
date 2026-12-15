#!/usr/bin/env python3
"""Read-only Bluetooth flash and ROM backup tool for Freqchip Govee light controllers.

Connects through an existing Home Assistant ESPHome Bluetooth proxy (via
``aioesphomeapi``), holds at most one active BLE connection, and releases it on
exit. Reads flash (OTA opcode ``0x06``) or memory/boot ROM (OTA opcode ``0x08``)
twice per chunk and compares both reads byte-for-byte before accepting a chunk.

Safety invariant:
    Every GATT write passes through ``ReadOnlyGattGate``, which hard-allows only:
    - CCCD enable/disable (``01 00`` / ``00 00``) on notify descriptors
    - Govee session handshake frames (``E7 01`` / ``E7 02``, encrypted mode only)
    - Read-only Freqchip OTA opcodes ``0x00``, ``0x01``, ``0x02``, ``0x06``, ``0x08``
    Write, erase (``0x03``), transfer start (``0x04``), chunk write (``0x05``),
    RAM write (``0x07``), finish/reboot (``0x09``), and all lamp control commands
    are structurally rejected with ``ReadOnlyViolation`` before reaching BLE.

Transport modes (verified offline from stock controller images):
    - ``plain`` (H6072 Lyra, HW 3.02.00 / SW 2.04.10): ``fe00`` OTA commands and
      ``ff02`` notifications are unencrypted; no ``E7`` session handshake.
    - ``encrypted`` (H60B0 Uplighter, HW 3.05.01 / SW 1.00.15): ``E7 01``/``E7 02``
      session handshake on ``2b11``/``2b10``, then AES-128-ECB + RC4 on ``ff01``
      writes and ``ff02`` notifications. ``ff00`` bulk reads are always raw bytes.

Examples (using ``~/.cache/venvs/ctrl-backup/bin/python``):
    python tools/controller_backup.py --proxy-host 192.168.1.50 --noise-psk-env PROXY_PSK \\
        --mac AA:BB:CC:DD:EE:FF --mode plain --region probe

    python tools/controller_backup.py --proxy-host 192.168.1.50 --noise-psk-env PROXY_PSK \\
        --mac AA:BB:CC:DD:EE:FF --mode plain --region flash --size 0x80000 \\
        --out firmware/H6072_controller_flash_full_2026-12-15.bin
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import secrets
import struct
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

# --- GATT UUIDs (lowercase canonical 128-bit strings) ---

GOVEE_CTRL_SERVICE_UUID = "00010203-0405-0607-0809-0a0b0c0d1910"
GOVEE_CTRL_NOTIFY_UUID = "00010203-0405-0607-0809-0a0b0c0d2b10"
GOVEE_CTRL_WRITE_UUID = "00010203-0405-0607-0809-0a0b0c0d2b11"

OTA_SERVICE_UUID = "02f00000-0000-0000-0000-00000000fe00"
OTA_READ_UUID = "02f00000-0000-0000-0000-00000000ff00"
OTA_WRITE_UUID = "02f00000-0000-0000-0000-00000000ff01"
OTA_NOTIFY_UUID = "02f00000-0000-0000-0000-00000000ff02"
OTA_VERSION_UUID = "02f00000-0000-0000-0000-00000000ff03"

CCCD_UUID = "00002902-0000-1000-8000-00805f9b34fb"

# --- Strict read-only allow-lists ---

OP_GET_STORAGE_TYPE = 0x00
OP_GET_TARGET_BASE = 0x01
OP_GET_FW_VERSION = 0x02
OP_READ_FLASH = 0x06
OP_READ_MEMORY = 0x08

ALLOWED_OTA_READ_OPCODES: frozenset[int] = frozenset(
    {
        OP_GET_STORAGE_TYPE,
        OP_GET_TARGET_BASE,
        OP_GET_FW_VERSION,
        OP_READ_FLASH,
        OP_READ_MEMORY,
    }
)
ALLOWED_HANDSHAKE_PREFIXES: tuple[bytes, ...] = (b"\xe7\x01", b"\xe7\x02")
ALLOWED_CCCD_VALUES: tuple[bytes, ...] = (b"\x01\x00", b"\x00\x00")

MAX_CHUNK_SIZE = 512
INLINE_READ_MAX = 10  # Firmware returns data inline in ff02 when length + 10 <= 20
DEFAULT_FLASH_SIZE = 0x80000
DEFAULT_ROM_SIZE = 0x20000
DEFAULT_CHUNK_LARGE = 480
DEFAULT_CHUNK_SMALL = 240


class ReadOnlyViolation(RuntimeError):
    """Raised whenever code attempts to build or send a non-read-only BLE write."""


class BackupError(RuntimeError):
    """Raised on protocol, verification, or transport failures during backup."""


# --- Validation & packet builders (read-only by construction) ---


def xor_checksum(data: bytes) -> int:
    acc = 0
    for b in data:
        acc ^= b
    return acc


def build_handshake_frame(subcmd: int, filler: bytes | None = None) -> bytes:
    """Build a 20-byte Govee ``E7 01`` or ``E7 02`` handshake frame."""
    if subcmd not in (0x01, 0x02):
        raise ReadOnlyViolation(f"Handshake subcommand 0x{subcmd:02X} is not allowed")
    body = secrets.token_bytes(17) if filler is None else bytes(filler)
    if len(body) != 17:
        raise ValueError(f"Handshake filler must be 17 bytes, got {len(body)}")
    prefix = bytes([0xE7, subcmd]) + body
    frame = prefix + bytes([xor_checksum(prefix)])
    validate_handshake_frame(frame)
    return frame


def validate_handshake_frame(frame: bytes) -> None:
    if not isinstance(frame, (bytes, bytearray)):
        raise ReadOnlyViolation("Handshake frame must be bytes")
    if len(frame) != 20:
        raise ReadOnlyViolation(f"Handshake frame must be 20 bytes, got {len(frame)}")
    if bytes(frame[:2]) not in ALLOWED_HANDSHAKE_PREFIXES:
        raise ReadOnlyViolation(
            f"Control write prefix {bytes(frame[:2]).hex()} is blocked; only E7 01 / E7 02 allowed"
        )
    expected = xor_checksum(bytes(frame[:19]))
    if frame[19] != expected:
        raise ReadOnlyViolation(
            f"Handshake XOR mismatch: got 0x{frame[19]:02X}, expected 0x{expected:02X}"
        )


def validate_cccd_write(value: bytes) -> None:
    if not isinstance(value, (bytes, bytearray)) or bytes(value) not in ALLOWED_CCCD_VALUES:
        raise ReadOnlyViolation(
            f"CCCD write {bytes(value).hex() if isinstance(value, (bytes, bytearray)) else value!r} "
            "is blocked; only 0100 or 0000 allowed"
        )


def build_ota_query(opcode: int) -> bytes:
    """Build a 1-byte read-only metadata query (``0x00``, ``0x01``, or ``0x02``)."""
    if opcode not in (OP_GET_STORAGE_TYPE, OP_GET_TARGET_BASE, OP_GET_FW_VERSION):
        raise ReadOnlyViolation(f"OTA query opcode 0x{opcode:02X} is not allowed")
    cmd = bytes([opcode])
    validate_ota_command(cmd)
    return cmd


def build_ota_read(opcode: int, address: int, length: int) -> bytes:
    """Build a 9-byte read-only flash (``0x06``) or memory (``0x08``) read command."""
    if opcode not in (OP_READ_FLASH, OP_READ_MEMORY):
        raise ReadOnlyViolation(f"OTA read opcode 0x{opcode:02X} is not allowed")
    if not (0 <= address <= 0xFFFFFFFF):
        raise ValueError(f"Address out of u32 range: {address:#x}")
    if not (1 <= length <= MAX_CHUNK_SIZE):
        raise ValueError(f"Read length must be 1..{MAX_CHUNK_SIZE}, got {length}")
    cmd = struct.pack("<BHIH", opcode, 9, address, length)
    validate_ota_command(cmd)
    return cmd


def validate_ota_command(payload: bytes) -> None:
    """Reject every non-read-only OTA command before encryption or transmission."""
    if not isinstance(payload, (bytes, bytearray)) or len(payload) == 0:
        raise ReadOnlyViolation("Empty OTA command is not allowed")
    opcode = payload[0]
    if opcode not in ALLOWED_OTA_READ_OPCODES:
        raise ReadOnlyViolation(
            f"OTA opcode 0x{opcode:02X} is BLOCKED (read-only allow-list: "
            f"{sorted(hex(x) for x in ALLOWED_OTA_READ_OPCODES)})"
        )
    if opcode in (OP_GET_STORAGE_TYPE, OP_GET_TARGET_BASE, OP_GET_FW_VERSION):
        if len(payload) != 1:
            raise ReadOnlyViolation(
                f"OTA metadata opcode 0x{opcode:02X} must be 1 byte, got {len(payload)}"
            )
        return
    # OP_READ_FLASH (0x06) or OP_READ_MEMORY (0x08)
    if len(payload) != 9:
        raise ReadOnlyViolation(
            f"OTA read opcode 0x{opcode:02X} must be 9 bytes, got {len(payload)}"
        )
    _, pkt_len, _addr, read_len = struct.unpack("<BHIH", payload)
    if pkt_len != 9:
        raise ReadOnlyViolation(f"OTA read packet length field must be 9, got {pkt_len}")
    if not (1 <= read_len <= MAX_CHUNK_SIZE):
        raise ReadOnlyViolation(
            f"OTA read length must be 1..{MAX_CHUNK_SIZE}, got {read_len}"
        )


# --- Govee AES-128-ECB + RC4 BLE codec (encrypted mode, H60B0) ---


def _rc4_xor(key: bytes, data: bytes) -> bytes:
    if not data:
        return b""
    s = list(range(256))
    j = 0
    klen = len(key)
    for i in range(256):
        j = (j + s[i] + key[i % klen]) & 0xFF
        s[i], s[j] = s[j], s[i]
    out = bytearray(len(data))
    i = 0
    j = 0
    for idx, b in enumerate(data):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
        out[idx] = b ^ s[(s[i] + s[j]) & 0xFF]
    return bytes(out)


class GoveeBleCodec:
    """Govee BLE codec: AES-128-ECB on full 16-byte blocks, RC4 on trailing bytes."""

    def __init__(self, key: bytes) -> None:
        if len(key) != 16:
            raise ValueError(f"Govee BLE key must be 16 bytes, got {len(key)}")
        self._key = bytes(key)

    @property
    def key(self) -> bytes:
        return self._key

    def _aes_ecb(self, data: bytes, encrypt: bool) -> bytes:
        if not data:
            return b""
        try:
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        except ImportError:
            from Crypto.Cipher import AES  # type: ignore[import-not-found]

            cipher = AES.new(self._key, AES.MODE_ECB)
            return cipher.encrypt(data) if encrypt else cipher.decrypt(data)
        cipher = Cipher(algorithms.AES(self._key), modes.ECB())
        ctx = cipher.encryptor() if encrypt else cipher.decryptor()
        return ctx.update(data) + ctx.finalize()

    def encrypt(self, plaintext: bytes) -> bytes:
        split = (len(plaintext) // 16) * 16
        head = self._aes_ecb(plaintext[:split], encrypt=True)
        tail = _rc4_xor(self._key, plaintext[split:])
        return head + tail

    def decrypt(self, ciphertext: bytes) -> bytes:
        split = (len(ciphertext) // 16) * 16
        head = self._aes_ecb(ciphertext[:split], encrypt=False)
        tail = _rc4_xor(self._key, ciphertext[split:])
        return head + tail


# --- Transport abstraction & hard read-only gate ---


class RawBleTransport(Protocol):
    """Minimal BLE transport surface used by the backup engine and unit tests."""

    async def write_char(self, handle: int, data: bytes, response: bool) -> None: ...

    async def write_descriptor(self, handle: int, data: bytes) -> None: ...

    async def read_char(self, handle: int) -> bytes: ...


@dataclass(frozen=True)
class GattHandles:
    ota_write: int
    ota_notify: int
    ota_notify_cccd: int | None
    ota_read: int
    ota_version: int | None
    ctrl_write: int | None = None
    ctrl_notify: int | None = None
    ctrl_notify_cccd: int | None = None


class ReadOnlyGattGate:
    """Single write chokepoint enforcing the strict read-only BLE allow-list."""

    def __init__(
        self,
        transport: RawBleTransport,
        handles: GattHandles,
        mode: str,
        codec: GoveeBleCodec | None = None,
    ) -> None:
        if mode not in ("plain", "encrypted"):
            raise ValueError(f"Mode must be 'plain' or 'encrypted', got {mode!r}")
        if mode == "encrypted" and codec is None:
            raise ValueError("Encrypted mode requires a bootstrap GoveeBleCodec")
        if mode == "plain" and codec is not None:
            raise ValueError("Plain mode must not be configured with a codec")
        self._transport = transport
        self._handles = handles
        self._mode = mode
        self._codec = codec
        self._allowed_cccds = frozenset(
            h for h in (handles.ota_notify_cccd, handles.ctrl_notify_cccd) if h is not None
        )

    @property
    def mode(self) -> str:
        return self._mode

    def set_session_key(self, session_key: bytes) -> None:
        if self._mode != "encrypted":
            raise ReadOnlyViolation("Session key update is only valid in encrypted mode")
        self._codec = GoveeBleCodec(session_key)

    def decode_notify(self, data: bytes) -> bytes:
        if self._mode == "encrypted":
            assert self._codec is not None
            return self._codec.decrypt(bytes(data))
        return bytes(data)

    async def set_cccd(self, handle: int, enable: bool) -> None:
        if handle not in self._allowed_cccds:
            raise ReadOnlyViolation(f"Descriptor handle 0x{handle:04X} is not an allowed CCCD")
        value = b"\x01\x00" if enable else b"\x00\x00"
        validate_cccd_write(value)
        await self._transport.write_descriptor(handle, value)

    async def send_handshake(self, plaintext_frame: bytes) -> None:
        if self._mode != "encrypted":
            raise ReadOnlyViolation("Handshake frames are only used in encrypted mode")
        if self._handles.ctrl_write is None:
            raise BackupError("Control write handle (2b11) was not discovered")
        validate_handshake_frame(plaintext_frame)
        assert self._codec is not None
        wire = self._codec.encrypt(plaintext_frame)
        await self._transport.write_char(self._handles.ctrl_write, wire, response=False)

    async def send_ota_read_command(self, plaintext_cmd: bytes) -> None:
        validate_ota_command(plaintext_cmd)
        if self._mode == "encrypted":
            assert self._codec is not None
            wire = self._codec.encrypt(plaintext_cmd)
        else:
            wire = bytes(plaintext_cmd)
        await self._transport.write_char(self._handles.ota_write, wire, response=False)

    async def read_ota_data(self) -> bytes:
        """Read ``ff00`` bulk data (always raw bytes on both H6072 and H60B0)."""
        return bytes(await self._transport.read_char(self._handles.ota_read))

    async def read_ota_version(self) -> bytes | None:
        if self._handles.ota_version is None:
            return None
        return bytes(await self._transport.read_char(self._handles.ota_version))


# --- Core read-only backup protocol engine ---


def choose_chunk_size(mtu: int, requested: int) -> int:
    """Pick a safe chunk size <= MAX_CHUNK_SIZE that fits in one ATT Read when possible."""
    if requested > 0:
        if not (1 <= requested <= MAX_CHUNK_SIZE):
            raise ValueError(f"--chunk-size must be 1..{MAX_CHUNK_SIZE}, got {requested}")
        return requested
    if mtu >= DEFAULT_CHUNK_LARGE + 5:
        return DEFAULT_CHUNK_LARGE
    if mtu > 3:
        # Stay inside a single ATT Read Response (MTU - 1) so ff00 never needs Read Blob
        # (firmware resets the pending ff00 read opcode to 0x0A after one read callback).
        aligned = ((mtu - 3) // 16) * 16
        return max(16, min(DEFAULT_CHUNK_SMALL, aligned))
    return 16


def parse_ota_notify(payload: bytes) -> tuple[int, int, bytes]:
    """Parse decrypted ``ff02`` notification: ``result:u8, opcode:u8, len:u16le, data``."""
    if len(payload) < 4:
        raise BackupError(f"Short OTA notify ({len(payload)} bytes): {payload.hex()}")
    result, opcode, body_len = struct.unpack_from("<BBH", payload, 0)
    body = payload[4 : 4 + body_len]
    if len(body) != body_len:
        raise BackupError(
            f"Truncated OTA notify: header claims {body_len} bytes, got {len(body)}"
        )
    return result, opcode, body


class ControllerBackupSession:
    """Drives read-only probes and double-read verified flash/ROM dumps."""

    def __init__(
        self,
        gate: ReadOnlyGattGate,
        cmd_timeout: float = 5.0,
        retries: int = 3,
    ) -> None:
        self.gate = gate
        self.cmd_timeout = cmd_timeout
        self.retries = max(1, retries)
        self._ctrl_queue: asyncio.Queue[bytes] = asyncio.Queue()
        self._ota_queue: asyncio.Queue[bytes] = asyncio.Queue()

    def on_ctrl_notify(self, data: bytes) -> None:
        self._ctrl_queue.put_nowait(bytes(data))

    def on_ota_notify(self, data: bytes) -> None:
        self._ota_queue.put_nowait(bytes(data))

    @staticmethod
    def _drain(queue: asyncio.Queue[bytes]) -> None:
        while not queue.empty():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    async def perform_handshake(self) -> bytes:
        """Run ``E7 01`` / ``E7 02`` handshake in encrypted mode and switch to session key."""
        if self.gate.mode != "encrypted":
            raise ReadOnlyViolation("perform_handshake is only valid in encrypted mode")
        self._drain(self._ctrl_queue)

        await self.gate.send_handshake(build_handshake_frame(0x01))
        raw1 = await asyncio.wait_for(self._ctrl_queue.get(), timeout=self.cmd_timeout)
        dec1 = self.gate.decode_notify(raw1)
        if len(dec1) != 20 or dec1[:2] != b"\xe7\x01" or xor_checksum(dec1[:19]) != dec1[19]:
            raise BackupError(f"Invalid E7 01 reply: {dec1.hex()}")
        session_key = dec1[2:18]

        await self.gate.send_handshake(build_handshake_frame(0x02))
        raw2 = await asyncio.wait_for(self._ctrl_queue.get(), timeout=self.cmd_timeout)
        dec2 = self.gate.decode_notify(raw2)
        if len(dec2) != 20 or dec2[:2] != b"\xe7\x02" or xor_checksum(dec2[:19]) != dec2[19]:
            raise BackupError(f"Invalid E7 02 reply: {dec2.hex()}")

        self.gate.set_session_key(session_key)
        return session_key

    async def query_u8(self, opcode: int) -> int:
        body = await self._send_ota_expect(build_ota_query(opcode), opcode)
        if len(body) < 1:
            raise BackupError(f"Short reply for opcode 0x{opcode:02X}: {body.hex()}")
        return body[0]

    async def query_u32(self, opcode: int) -> int:
        body = await self._send_ota_expect(build_ota_query(opcode), opcode)
        if len(body) < 4:
            raise BackupError(f"Short u32 reply for opcode 0x{opcode:02X}: {body.hex()}")
        return struct.unpack_from("<I", body, 0)[0]

    async def _send_ota_expect(self, cmd: bytes, expected_op: int) -> bytes:
        self._drain(self._ota_queue)
        await self.gate.send_ota_read_command(cmd)
        deadline = time.monotonic() + self.cmd_timeout
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError(f"Timed out waiting for OTA notify opcode 0x{expected_op:02X}")
            raw = await asyncio.wait_for(self._ota_queue.get(), timeout=rem)
            dec = self.gate.decode_notify(raw)
            result, op, body = parse_ota_notify(dec)
            if op != expected_op:
                continue
            if result != 0:
                raise BackupError(f"OTA opcode 0x{op:02X} returned error result 0x{result:02X}")
            return body

    async def read_chunk_once(self, opcode: int, address: int, length: int) -> bytes:
        cmd = build_ota_read(opcode, address, length)
        body = await self._send_ota_expect(cmd, opcode)
        if len(body) < 6:
            raise BackupError(f"Short read header for 0x{address:X}: {body.hex()}")
        resp_addr, resp_len = struct.unpack_from("<IH", body, 0)
        if resp_addr != address or resp_len != length:
            raise BackupError(
                f"Read ack mismatch: asked ({address:#x}, {length}), "
                f"got ({resp_addr:#x}, {resp_len})"
            )
        if length <= INLINE_READ_MAX:
            data = body[6:]
        else:
            data = await self.gate.read_ota_data()
        if len(data) != length:
            raise BackupError(
                f"Chunk length mismatch at {address:#x}: expected {length}, got {len(data)}"
            )
        return data

    async def read_chunk_verified(self, opcode: int, address: int, length: int) -> bytes:
        """Read ``length`` bytes twice and require an exact byte-for-byte match."""
        last_err: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                first = await self.read_chunk_once(opcode, address, length)
                second = await self.read_chunk_once(opcode, address, length)
                if first == second:
                    return first
                last_err = BackupError(
                    f"Double-read mismatch at {address:#x} (len {length}, attempt {attempt})"
                )
            except (TimeoutError, asyncio.TimeoutError, BackupError) as exc:
                last_err = exc
            if attempt < self.retries:
                await asyncio.sleep(0.1 * attempt)
        assert last_err is not None
        raise last_err

    async def read_region(
        self,
        opcode: int,
        start: int,
        size: int,
        chunk_size: int,
        out_path: Path,
        resume: bool = False,
        progress_cb: Callable[[int, int, float], None] | None = None,
    ) -> str:
        """Read ``size`` bytes from ``start`` with double-read verification; return SHA-256."""
        if opcode not in (OP_READ_FLASH, OP_READ_MEMORY):
            raise ReadOnlyViolation(f"Region read opcode 0x{opcode:02X} is not allowed")
        part_path = out_path.with_suffix(out_path.suffix + ".part")
        done = 0
        if resume and part_path.exists():
            done = part_path.stat().st_size
            if done > size:
                raise BackupError(
                    f"Partial file {part_path} ({done} B) is larger than requested size ({size} B)"
                )
        else:
            part_path.parent.mkdir(parents=True, exist_ok=True)
            part_path.write_bytes(b"")

        t0 = time.monotonic()
        mode = "ab" if (resume and done > 0) else "wb"
        with part_path.open(mode) as fh:
            offset = done
            while offset < size:
                n = min(chunk_size, size - offset)
                chunk = await self.read_chunk_verified(opcode, start + offset, n)
                fh.write(chunk)
                fh.flush()
                offset += n
                if progress_cb is not None:
                    progress_cb(offset, size, time.monotonic() - t0)

        part_path.replace(out_path)
        digest = hashlib.sha256(out_path.read_bytes()).hexdigest()
        return digest

    async def probe(self) -> dict[str, Any]:
        """Run non-destructive read-only metadata and boundary checks."""
        storage = await self.query_u8(OP_GET_STORAGE_TYPE)
        target_base = await self.query_u32(OP_GET_TARGET_BASE)
        fw_ver = await self.query_u32(OP_GET_FW_VERSION)
        head_0 = await self.read_chunk_verified(OP_READ_FLASH, 0x000000, 16)
        head_512k = await self.read_chunk_verified(OP_READ_FLASH, 0x080000, 16)
        rom_0 = await self.read_chunk_verified(OP_READ_MEMORY, 0x00000000, 16)
        version_char = await self.gate.read_ota_version()
        return {
            "storage_type": storage,
            "inactive_bank_base": target_base,
            "running_fw_version_counter": fw_ver,
            "flash_0x000000_16b": head_0.hex(),
            "flash_0x080000_16b": head_512k.hex(),
            "flash_wraps_at_512k": head_0 == head_512k,
            "rom_0x00000000_16b": rom_0.hex(),
            "ff03_version_raw": version_char.hex() if version_char is not None else None,
        }


# --- ESPHome Bluetooth proxy adapter (aioesphomeapi) ---


def mac_to_int(mac: str) -> int:
    clean = mac.replace(":", "").replace("-", "").strip()
    if len(clean) != 12:
        raise ValueError(f"Invalid MAC address: {mac!r}")
    return int(clean, 16)


def parse_int_auto(text: str) -> int:
    return int(text, 0)


def load_bootstrap_key(args: argparse.Namespace) -> bytes | None:
    if args.mode == "plain":
        return None
    if args.key_hex:
        return bytes.fromhex(args.key_hex.strip())
    if args.key_env:
        val = os.environ.get(args.key_env, "").strip()
        if not val:
            raise ValueError(f"Environment variable {args.key_env} is empty or unset")
        return bytes.fromhex(val)
    if args.key_from_image:
        path_str, off_str = args.key_from_image.rsplit(":", 1)
        offset = int(off_str, 0)
        data = Path(path_str).read_bytes()
        key = data[offset : offset + 16]
        if len(key) != 16:
            raise ValueError(f"Could not read 16 key bytes at {offset:#x} from {path_str}")
        return key
    raise ValueError(
        "Encrypted mode requires --key-hex, --key-env, or --key-from-image PATH:OFFSET"
    )


class EspHomeBleTransport:
    """Wraps a single aioesphomeapi BLE connection for ReadOnlyGattGate."""

    def __init__(self, client: Any, address_int: int, timeout: float = 15.0) -> None:
        self._client = client
        self._addr = address_int
        self._timeout = timeout

    async def write_char(self, handle: int, data: bytes, response: bool) -> None:
        await self._client.bluetooth_gatt_write(
            self._addr, handle, data, response=response, timeout=self._timeout
        )

    async def write_descriptor(self, handle: int, data: bytes) -> None:
        await self._client.bluetooth_gatt_write_descriptor(
            self._addr, handle, data, timeout=self._timeout, wait_for_response=True
        )

    async def read_char(self, handle: int) -> bytes:
        return bytes(
            await self._client.bluetooth_gatt_read(self._addr, handle, timeout=self._timeout)
        )


def resolve_gatt_handles(services_resp: Any, mode: str) -> GattHandles:
    """Locate required GATT handles by canonical UUID from ESPHome service discovery."""
    ota_write = ota_notify = ota_notify_cccd = ota_read = ota_version = None
    ctrl_write = ctrl_notify = ctrl_notify_cccd = None

    for svc in services_resp.services:
        suuid = svc.uuid.lower()
        for ch in svc.characteristics:
            cuuid = ch.uuid.lower()
            cccd = next(
                (d.handle for d in ch.descriptors if d.uuid.lower() == CCCD_UUID),
                None,
            )
            if suuid == OTA_SERVICE_UUID:
                if cuuid == OTA_WRITE_UUID:
                    ota_write = ch.handle
                elif cuuid == OTA_NOTIFY_UUID:
                    ota_notify = ch.handle
                    ota_notify_cccd = cccd
                elif cuuid == OTA_READ_UUID:
                    ota_read = ch.handle
                elif cuuid == OTA_VERSION_UUID:
                    ota_version = ch.handle
            elif suuid == GOVEE_CTRL_SERVICE_UUID:
                if cuuid == GOVEE_CTRL_WRITE_UUID:
                    ctrl_write = ch.handle
                elif cuuid == GOVEE_CTRL_NOTIFY_UUID:
                    ctrl_notify = ch.handle
                    ctrl_notify_cccd = cccd

    missing = []
    if ota_write is None:
        missing.append("ff01 (OTA write)")
    if ota_notify is None:
        missing.append("ff02 (OTA notify)")
    if ota_read is None:
        missing.append("ff00 (OTA read)")
    if mode == "encrypted":
        if ctrl_write is None:
            missing.append("2b11 (Govee ctrl write)")
        if ctrl_notify is None:
            missing.append("2b10 (Govee ctrl notify)")
    if missing:
        raise BackupError("Missing required GATT characteristics: " + ", ".join(missing))

    assert ota_write is not None and ota_notify is not None and ota_read is not None
    return GattHandles(
        ota_write=ota_write,
        ota_notify=ota_notify,
        ota_notify_cccd=ota_notify_cccd,
        ota_read=ota_read,
        ota_version=ota_version,
        ctrl_write=ctrl_write,
        ctrl_notify=ctrl_notify,
        ctrl_notify_cccd=ctrl_notify_cccd,
    )


async def discover_address_type(
    client: Any, target_addr_int: int, timeout: float
) -> tuple[int, int]:
    """Passively observe proxy advertisements to get the lamp's address_type and RSSI."""
    loop = asyncio.get_running_loop()
    found: asyncio.Future[tuple[int, int]] = loop.create_future()

    def on_raw_ads(resp: Any) -> None:
        if found.done():
            return
        for ad in resp.advertisements:
            if ad.address == target_addr_int:
                found.set_result((int(ad.address_type), int(ad.rssi)))
                return

    unsub = client.subscribe_bluetooth_le_raw_advertisements(on_raw_ads)
    try:
        return await asyncio.wait_for(found, timeout=timeout)
    finally:
        unsub()


async def run_backup(args: argparse.Namespace) -> int:
    from aioesphomeapi import APIClient

    noise_psk = args.noise_psk
    if not noise_psk and args.noise_psk_env:
        noise_psk = os.environ.get(args.noise_psk_env, "").strip() or None

    bootstrap_key = load_bootstrap_key(args)
    codec = GoveeBleCodec(bootstrap_key) if bootstrap_key is not None else None
    addr_int = mac_to_int(args.mac)

    client = APIClient(
        address=args.proxy_host,
        port=args.proxy_port,
        password=args.password or "",
        noise_psk=noise_psk,
    )
    print(f"Connecting to ESPHome proxy {args.proxy_host}:{args.proxy_port}...")
    await client.connect(login=True)

    connected = False
    unsub_ads: Callable[[], None] | None = None
    unsub_conn: Callable[[], None] | None = None
    stop_notifiers: list[Callable[[], Any]] = []
    negotiated_mtu = 23
    disconnected_event = asyncio.Event()

    try:
        info = await client.device_info()
        feature_flags = int(getattr(info, "bluetooth_proxy_feature_flags", 0))
        print(f"Proxy: {info.name} (BLE feature flags: 0x{feature_flags:X})")

        # ESPHome's BluetoothProxy routes ALL BLE responses (connect, services,
        # read, notify, disconnect) exclusively to the API client currently
        # subscribed to BLE advertisements (`api_connection_`). Keep this
        # subscription active until after `bluetooth_device_disconnect`.
        loop = asyncio.get_running_loop()
        ad_found: asyncio.Future[tuple[int, int]] = loop.create_future()

        def on_raw_ads(resp: Any) -> None:
            if ad_found.done():
                return
            for ad in resp.advertisements:
                if ad.address == addr_int:
                    ad_found.set_result((int(ad.address_type), int(ad.rssi)))
                    return

        unsub_ads = client.subscribe_bluetooth_le_raw_advertisements(on_raw_ads)

        if args.address_type is not None:
            addr_type = int(args.address_type)
        else:
            print(f"Listening passively for {args.mac} (up to {args.scan_timeout:.0f}s)...")
            addr_type, rssi = await asyncio.wait_for(ad_found, timeout=args.scan_timeout)
            print(f"Observed {args.mac}: address_type={addr_type}, RSSI={rssi} dBm")

        def on_conn_state(is_connected: bool, mtu: int, error: int) -> None:
            nonlocal connected, negotiated_mtu
            connected = is_connected
            if mtu:
                negotiated_mtu = mtu
            if not is_connected:
                disconnected_event.set()
            if error:
                print(f"[BLE state] connected={is_connected} mtu={mtu} error={error}")

        print(f"Opening one active BLE connection to {args.mac} (type={addr_type})...")
        unsub_conn = await client.bluetooth_device_connect(
            addr_int,
            on_bluetooth_connection_state=on_conn_state,
            timeout=args.connect_timeout,
            feature_flags=feature_flags,
            has_cache=False,
            address_type=addr_type,
        )
        connected = True
        print(f"Connected to {args.mac}, negotiated MTU={negotiated_mtu}")

        services = await client.bluetooth_gatt_get_services(addr_int)
        handles = resolve_gatt_handles(services, args.mode)
        print(
            f"Discovered OTA handles: ff01=0x{handles.ota_write:04X}, "
            f"ff02=0x{handles.ota_notify:04X} (cccd={handles.ota_notify_cccd}), "
            f"ff00=0x{handles.ota_read:04X}"
        )

        transport = EspHomeBleTransport(client, addr_int, timeout=max(10.0, args.cmd_timeout * 2))
        gate = ReadOnlyGattGate(transport, handles, mode=args.mode, codec=codec)
        session = ControllerBackupSession(gate, cmd_timeout=args.cmd_timeout, retries=args.retries)

        if args.mode == "encrypted":
            assert handles.ctrl_notify is not None
            stop_ctrl, _ = await client.bluetooth_gatt_start_notify(
                addr_int,
                handles.ctrl_notify,
                lambda _h, data: session.on_ctrl_notify(bytes(data)),
            )
            stop_notifiers.append(stop_ctrl)
            if handles.ctrl_notify_cccd is not None:
                await gate.set_cccd(handles.ctrl_notify_cccd, True)
            await session.perform_handshake()
            print("Govee E7 01 / E7 02 session handshake complete.")

        stop_ota, _ = await client.bluetooth_gatt_start_notify(
            addr_int,
            handles.ota_notify,
            lambda _h, data: session.on_ota_notify(bytes(data)),
        )
        stop_notifiers.append(stop_ota)
        if handles.ota_notify_cccd is not None:
            await gate.set_cccd(handles.ota_notify_cccd, True)

        if args.region == "probe":
            result = await session.probe()
            print("\n=== Read-only probe result ===")
            for k, v in result.items():
                val_str = f"0x{v:X} ({v})" if isinstance(v, int) and not isinstance(v, bool) else str(v)
                print(f"  {k}: {val_str}")
            return 0

        if not args.out:
            raise ValueError("--out PATH is required for --region flash or --region rom")

        chunk_size = choose_chunk_size(negotiated_mtu, args.chunk_size)
        opcode = OP_READ_FLASH if args.region == "flash" else OP_READ_MEMORY
        default_size = DEFAULT_FLASH_SIZE if args.region == "flash" else DEFAULT_ROM_SIZE
        size = args.size if args.size is not None else default_size
        start = args.start
        total_chunks = (size + chunk_size - 1) // chunk_size
        print(
            f"Starting read-only {args.region} backup: start=0x{start:X}, size=0x{size:X} "
            f"({size} bytes), chunk={chunk_size} B ({total_chunks} chunks, double-read verified)"
        )

        last_report = 0

        def on_progress(done_bytes: int, total_bytes: int, elapsed: float) -> None:
            nonlocal last_report
            if done_bytes == total_bytes or done_bytes - last_report >= 16384:
                pct = (done_bytes * 100.0) / total_bytes
                rate = done_bytes / elapsed if elapsed > 0 else 0.0
                eta = (total_bytes - done_bytes) / rate if rate > 0 else 0.0
                print(
                    f"  {done_bytes}/{total_bytes} bytes ({pct:5.1f}%) "
                    f"elapsed={elapsed:5.1f}s rate={rate:6.0f} B/s eta={eta:5.1f}s"
                )
                last_report = done_bytes

        out_path = Path(args.out)
        sha256 = await session.read_region(
            opcode=opcode,
            start=start,
            size=size,
            chunk_size=chunk_size,
            out_path=out_path,
            resume=args.resume,
            progress_cb=on_progress,
        )
        print(f"Saved {out_path} ({size} bytes), SHA-256: {sha256}")
        return 0
    finally:
        for stop_fn in reversed(stop_notifiers):
            try:
                if connected:
                    await stop_fn()
            except Exception:
                pass
        if unsub_conn is not None:
            try:
                unsub_conn()
            except Exception:
                pass
        if connected:
            try:
                print(f"Releasing BLE connection to {args.mac}...")
                await client.bluetooth_device_disconnect(addr_int, timeout=10.0)
            except Exception as exc:
                print(f"Warning: BLE disconnect returned {exc}")
        if unsub_ads is not None:
            try:
                unsub_ads()
            except Exception:
                pass
        try:
            await client.disconnect()
        except Exception:
            pass


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Read-only Freqchip Govee light-controller flash/ROM backup over ESPHome BLE proxy"
    )
    p.add_argument("--proxy-host", required=True, help="ESPHome Bluetooth proxy hostname or IP")
    p.add_argument("--proxy-port", type=int, default=6053, help="ESPHome API port (default: 6053)")
    p.add_argument("--noise-psk", default=None, help="ESPHome API encryption key (base64)")
    p.add_argument(
        "--noise-psk-env",
        default=None,
        help="Environment variable holding the ESPHome API encryption key",
    )
    p.add_argument("--password", default="", help="Optional legacy ESPHome API password")
    p.add_argument("--mac", required=True, help="Target lamp Bluetooth MAC address")
    p.add_argument(
        "--address-type",
        type=int,
        choices=(0, 1),
        default=None,
        help="BLE address type (0=public, 1=random); auto-discovered from ads if omitted",
    )
    p.add_argument(
        "--mode",
        required=True,
        choices=("plain", "encrypted"),
        help="OTA link mode: 'plain' for H6072, 'encrypted' for H60B0",
    )
    p.add_argument("--key-hex", default=None, help="16-byte bootstrap key hex (encrypted mode)")
    p.add_argument("--key-env", default=None, help="Env var holding 16-byte bootstrap key hex")
    p.add_argument(
        "--key-from-image",
        default=None,
        help="Read 16-byte bootstrap key from PATH:HEX_OFFSET (encrypted mode)",
    )
    p.add_argument(
        "--region",
        choices=("probe", "flash", "rom"),
        default="probe",
        help="Operation: 'probe' (read-only metadata), 'flash' (0x06), or 'rom' (0x08)",
    )
    p.add_argument("--start", type=parse_int_auto, default=0, help="Start address (default: 0)")
    p.add_argument(
        "--size",
        type=parse_int_auto,
        default=None,
        help="Bytes to read (default: 0x80000 for flash, 0x20000 for rom)",
    )
    p.add_argument(
        "--chunk-size",
        type=int,
        default=0,
        help="Bytes per read (0 = auto from negotiated MTU; max 512)",
    )
    p.add_argument("--out", default=None, help="Output file path for flash/rom backup")
    p.add_argument("--resume", action="store_true", help="Resume from an existing .part file")
    p.add_argument("--retries", type=int, default=3, help="Retries per chunk (default: 3)")
    p.add_argument("--scan-timeout", type=float, default=15.0, help="Passive ad scan timeout (s)")
    p.add_argument("--connect-timeout", type=float, default=20.0, help="BLE connect timeout (s)")
    p.add_argument("--cmd-timeout", type=float, default=5.0, help="Per-command timeout (s)")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    return asyncio.run(run_backup(args))


if __name__ == "__main__":
    raise SystemExit(main())
