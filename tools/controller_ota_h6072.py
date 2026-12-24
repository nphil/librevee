#!/usr/bin/env python3
"""Safety-first BLE OTA uploader for the H6072 Lyra light controller (Freqchip FR801xH).

Connects through an existing Home Assistant ESPHome Bluetooth proxy (via
``aioesphomeapi``) using the plain unencrypted ``fe00`` OTA GATT service
(``ff00`` read / ``ff01`` write-without-response / ``ff02`` notify).

Defaults to ``--dry-run`` (image validation + live read-only probe only).
Requires ``--flash``, ``--expect-running-version``, and ``--expect-target-bank``
to perform any erase, write, or reboot.

Wire protocol verified directly from disassembly of stock H6072 SW 2.04.10
``app_otas_recv_data`` (``0x01000574``):
  - ``0x00`` (1 B): Get storage type -> ``ff02`` ``00 00 01 00 <u8>``
  - ``0x01`` (1 B): Get target storage base -> ``ff02`` ``00 01 04 00 <u32le>``
      (``0x3A000`` = target Bank B when Bank A is running;
       ``0x00000`` = target Bank A when Bank B is running)
  - ``0x02`` (1 B): Get running ``jump_table_t.firmware_version`` -> ``ff02`` ``00 02 04 00 <u32le>``
  - ``0x03`` (7 B, ``<BHI``: ``03, 7, erase_len``): Bulk-erase ``erase_len`` bytes
      starting at ``storage_base`` (<= ``0x3A000``). Sector 0 erases only pages
      ``+0x100..+0xFFF`` (keeping ``+0x000..+0x0FF`` header intact until ``0x09``);
      subsequent sectors are 4 KiB erases. Reply: ``00 03 04 00 <end_addr:u32le>``.
  - ``0x04`` (7 B, ``<BHI``: ``04, 7, total_len``): Enter Govee streaming write mode
      (sets ``ota_total_len = total_len``, ``write_cursor = storage_base``).
      Reply: ``00 04 00 00``.
  - Streaming packets (while streaming mode is active):
      ``<H`` ``packet_idx`` + payload bytes (1..240 B per packet).
      ``packet_idx`` increments strictly ``1, 2, ..., N-1``, with the final packet
      using ``packet_idx = 0xFFF0``. The controller buffers into a 512 B RAM buffer,
      holds the first 256 B header in RAM (auto-bumping ``firmware_version`` at
      ``+0x18`` to ``running_ver + 1`` when ``<= running_ver``), writes all bytes
      ``0x100..total_len`` to flash, and emits an ``ff02`` ACK every 10th packet
      (``00 05 06 00 <addr:u32> <len:u16>`` on flush or ``02 0B 00 00`` non-flush)
      plus ``00 05 06 00 ...`` on ``0xFFF0`` (which also exits streaming mode).
  - ``0x06`` (9 B, ``<BHIH``: ``06, 9, addr, len``): Read flash via XIP.
      Used BEFORE ``0x09`` to read back 100% of ``image[0x100:]`` directly from
      ``0x3A000 + offset`` (target Bank B) or via the 512 KiB flash-wrap alias
      ``0x80000 + offset`` (target Bank A while Bank B remap is active).
  - ``0x09`` (1 B): On-chip ``govee_crc`` verify over ``[storage_base+0x100 .. +total_len]``;
      if valid, erases page ``storage_base+0x000`` (256 B), commits the buffered
      256 B header, replies ``00 09 00 00``, and schedules ``SYSRESETREQ`` in 100 ms.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import struct
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

# --- GATT UUIDs (lowercase canonical 128-bit strings) ---

OTA_SERVICE_UUID = "02f00000-0000-0000-0000-00000000fe00"
OTA_READ_UUID = "02f00000-0000-0000-0000-00000000ff00"
OTA_WRITE_UUID = "02f00000-0000-0000-0000-00000000ff01"
OTA_NOTIFY_UUID = "02f00000-0000-0000-0000-00000000ff02"
OTA_VERSION_UUID = "02f00000-0000-0000-0000-00000000ff03"
CCCD_UUID = "00002902-0000-1000-8000-00805f9b34fb"

# --- H6072 flash & header geometry ---

BANK_SIZE = 0x3A000
BANK_A_BASE = 0x00000
BANK_B_BASE = 0x3A000
BANK_A_REMAP_READ_ALIAS = 0x80000  # 512 KiB wrap bypasses SYSCTRL 0x01000000..0x01039FFF remap

SECTOR_SIZE = 0x1000
HEADER_SIZE = 0x100
MIN_IMAGE_SIZE = 0x400             # >= 1024 B guarantees >= 2 x 512 B flushes in stock 0x010008A8
BOOTGUARD_LOG_OFFSET = 0x39000     # last 4 KiB sector inside a bank
BOOTGUARD_LOG_PHYS = 0x73000       # physical Bank B BootGuard log sector (0x3A000 + 0x39000)
BOOTGUARD_LOG_SIZE = 0x1000
MAX_IMAGE_SIZE = BOOTGUARD_LOG_OFFSET  # strictly <= 0x39000 (233,472 B)

# Stock 0x010004F0 (`os_timer_ota_cb`) fires after 5,000 ms (0x1388 ms) without an ff01
# write and wipes `first_block_buf` (0x20004054) + `streaming_mode` (0x20004084).
# If `0x09` were ever sent after that timer fired, stock skips CRC & header commit and
# reboots into OLD header + NEW body! Keep active-session timeouts & gaps strictly < 5.0 s.
CHIP_OTA_WATCHDOG_S = 5.0
ACTIVE_SESSION_GAP_LIMIT_S = 3.8
DEFAULT_CMD_TIMEOUT_S = 2.5
ACTIVE_TRANSPORT_TIMEOUT_S = 3.5

EXPECTED_IMAGE_SIZE_FIELD = 0x3A000
EXPECTED_MARKER = 0x33333333
EXPECTED_CHECK_WORD = 0x51525251
CHECK_WORD_OFFSET = 0x58
FW_VERSION_OFFSET = 0x18

STOCK_SIZE = 0x35694
STOCK_CRC = 0x7C94E3FE
# The official 2.04.10 file. Compared by hash because the vendor CRC misses most byte changes.
STOCK_SHA256 = "73f4d9302f666d825f788135afeca5d607cac2a01af99ba2d4560ec7b0a122fe"
PATCH2_BRIGHTNESS_OFF = 0x00E32A
# `movne r4, #3` (v7: 3 % floor) or `movne r4, #2` (v3: 2 % floor); stock is `#0x1e`
PATCH2_BRIGHTNESS_BYTES = (b"\x03\x24", b"\x02\x24")
PATCH2_UART_RX_OFF = 0x00B400
PATCH2_UART_RX_STOCK = bytes.fromhex("302c2860ab80ac71")
PATCH2_E3_SIGNATURE = bytes([2, 3, 0x1F, 0xE8, 0x03, 132])

# --- Freqchip / Govee H6072 fe00 OTA opcodes ---

OP_GET_STORAGE_TYPE = 0x00
OP_GET_TARGET_BASE = 0x01
OP_GET_FW_VERSION = 0x02
OP_ERASE_BANK = 0x03
OP_START_STREAM = 0x04
OP_WRITE_FLASH_ACK = 0x05
OP_READ_FLASH = 0x06
OP_FINISH_REBOOT = 0x09
OP_STREAM_WINDOW_ACK = 0x0B

STREAM_LAST_PACKET_IDX = 0xFFF0
STREAM_MAX_NORMAL_IDX = 0xFFEF
STREAM_ACK_WINDOW = 10

MAX_WRITE_CHUNK = 240  # <= 242 for ATT MTU 247 AND guarantees first_block_len > 0x100
MAX_READ_CHUNK = 512
DEFAULT_READ_CHUNK_LARGE = 480
DEFAULT_READ_CHUNK_SMALL = 240
INLINE_READ_MAX = 10   # Firmware returns data inline in ff02 when length + 10 <= 20


# --- Exceptions ---


class OtaError(RuntimeError):
    """Base error for H6072 BLE OTA operations."""


class ImageValidationError(OtaError):
    """Raised when the firmware image fails pre-flight validation."""


class OtaSafetyError(OtaError):
    """Raised when a live safety interlock disagrees or is violated."""


class DryRunViolation(OtaSafetyError):
    """Raised if any mutating OTA command is attempted while dry_run=True."""


class OtaProtocolError(OtaError):
    """Raised on malformed, unexpected, or error OTA replies."""


class OtaVerificationError(OtaError):
    """Raised when pre-reboot flash read-back mismatches the image."""


# --- Checksum & Image Validation ---


PARTIAL_BANK_A_WARNING = (
    "\n!!! Bank A (the factory fallback) may be half written. Run this flash again until it verifies, "
    "before anything else: the boot ROM does not check images, and a BootGuard rollback would start it."
)


def govee_crc(data: bytes) -> int:
    """Exact H6072 ``jump_table_t`` checksum over ``image[0x100:]``.

    Matches SRAM ``0x20000C8C`` / ``tools/controller_sim/sim.py:govee_crc`` bit-for-bit.
    """
    table = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0xEDB88320 if (c & 1) else (c >> 1)
        table.append(c)
    crc = 0
    for b in data:
        q = int(crc / 256) if crc < 0x80000000 else -int((0x100000000 - crc) / 256)
        crc = (table[(q ^ b) & 0xFF] ^ (crc << 8)) & 0xFFFFFFFF
    return crc


@dataclass(frozen=True)
class ImageInfo:
    size: int
    sha256: str
    header_crc: int
    computed_crc: int
    image_size_field: int
    marker: int
    firmware_version: int
    check_word: int
    sectors_to_erase: int
    aligned_erase_len: int
    kind: str


def classify_image(data: bytes, header_crc: int) -> str:
    """Identify whether ``data`` looks like stock 2.04.10, BootGuard + Patch 2, or custom."""
    if len(data) == STOCK_SIZE and header_crc == STOCK_CRC:
        return "stock 2.04.10"
    if (
        len(data) > STOCK_SIZE
        and data[PATCH2_BRIGHTNESS_OFF : PATCH2_BRIGHTNESS_OFF + 2] in PATCH2_BRIGHTNESS_BYTES
        and data[PATCH2_UART_RX_OFF : PATCH2_UART_RX_OFF + 8] != PATCH2_UART_RX_STOCK
        and PATCH2_E3_SIGNATURE in data[STOCK_SIZE:]
    ):
        return "BootGuard + Patch 2"
    return "custom H6072 image"


def validate_image(data: bytes) -> ImageInfo:
    """Validate an H6072 controller image strictly before any BLE interaction."""
    if not isinstance(data, (bytes, bytearray)):
        raise ImageValidationError("Image data must be bytes")
    raw = bytes(data)
    size = len(raw)
    if size < MIN_IMAGE_SIZE:
        raise ImageValidationError(
            f"Image too small ({size} B = {size:#x}); must be >= {MIN_IMAGE_SIZE:#x} B "
            f"({MIN_IMAGE_SIZE} B) so stock OTA always performs >= 2 flushes"
        )
    if size > MAX_IMAGE_SIZE:
        raise ImageValidationError(
            f"Image too large ({size} B = {size:#x}); must be <= {MAX_IMAGE_SIZE:#x} "
            f"({MAX_IMAGE_SIZE} B) to stay strictly below BootGuard sector 0x39000..0x39FFF"
        )

    header_crc = struct.unpack_from("<I", raw, 0x00)[0]
    image_size_field = struct.unpack_from("<I", raw, 0x04)[0]
    marker = struct.unpack_from("<I", raw, 0x08)[0]
    firmware_version = struct.unpack_from("<I", raw, FW_VERSION_OFFSET)[0]
    check_word = struct.unpack_from("<I", raw, CHECK_WORD_OFFSET)[0]

    if image_size_field != EXPECTED_IMAGE_SIZE_FIELD:
        raise ImageValidationError(
            f"jump_table_t.image_size (+0x04) is {image_size_field:#010x}, "
            f"expected {EXPECTED_IMAGE_SIZE_FIELD:#010x}"
        )
    if marker != EXPECTED_MARKER:
        raise ImageValidationError(
            f"jump_table_t marker (+0x08) is {marker:#010x}, expected {EXPECTED_MARKER:#010x}"
        )
    if check_word != EXPECTED_CHECK_WORD:
        raise ImageValidationError(
            f"jump_table_t check_word (+0x58) is {check_word:#010x}, "
            f"expected {EXPECTED_CHECK_WORD:#010x}"
        )

    computed_crc = govee_crc(raw[HEADER_SIZE:])
    if header_crc != computed_crc:
        raise ImageValidationError(
            f"govee_crc mismatch: header (+0x00) {header_crc:#010x} != computed {computed_crc:#010x}"
        )

    sectors = (size + SECTOR_SIZE - 1) // SECTOR_SIZE
    aligned = sectors * SECTOR_SIZE
    if aligned > MAX_IMAGE_SIZE:
        raise ImageValidationError(
            f"Aligned erase length {aligned:#x} exceeds BootGuard boundary {MAX_IMAGE_SIZE:#x}"
        )

    return ImageInfo(
        size=size,
        sha256=hashlib.sha256(raw).hexdigest(),
        header_crc=header_crc,
        computed_crc=computed_crc,
        image_size_field=image_size_field,
        marker=marker,
        firmware_version=firmware_version,
        check_word=check_word,
        sectors_to_erase=sectors,
        aligned_erase_len=aligned,
        kind=classify_image(raw, header_crc),
    )


# --- Wire format builders & parsers (verified against 0x01000574) ---


def build_cmd_query(opcode: int) -> bytes:
    """Build a 1-byte read-only metadata query (``0x00``, ``0x01``, ``0x02``)."""
    if opcode not in (OP_GET_STORAGE_TYPE, OP_GET_TARGET_BASE, OP_GET_FW_VERSION):
        raise ValueError(f"Unsupported query opcode 0x{opcode:02X}")
    return bytes([opcode])


def build_cmd_erase(erase_len: int, *, include_bootguard_log: bool = False) -> bytes:
    """Build 7-byte ``0x03`` bulk-erase command: ``<BHI(0x03, 7, erase_len)``.

    Strictly rejects ``erase_len > MAX_IMAGE_SIZE`` so ``0x39000`` / ``0x73000``
    (BootGuard log) and ``0x74000+`` (settings) can never be erased. Only the explicit
    recovery mode (``include_bootguard_log=True``, whole inactive Bank B) may go up to
    ``BANK_SIZE`` (``0x3A000``), which still ends at ``0x73FFF`` and never reaches ``0x74000``.
    """
    limit = BANK_SIZE if include_bootguard_log else MAX_IMAGE_SIZE
    if not (1 <= erase_len <= limit):
        raise OtaSafetyError(
            f"Refusing to build 0x03 erase with length {erase_len:#x}; "
            f"must be in 1..{limit:#x}"
        )
    return struct.pack("<BHI", OP_ERASE_BANK, 7, erase_len)


def build_cmd_start_stream(total_len: int) -> bytes:
    """Build 7-byte ``0x04`` start-streaming command: ``<BHI(0x04, 7, total_len)``."""
    if not (MIN_IMAGE_SIZE <= total_len <= MAX_IMAGE_SIZE):
        raise OtaSafetyError(
            f"Refusing to build 0x04 start-stream with total_len {total_len:#x}; "
            f"must be in {MIN_IMAGE_SIZE:#x}..{MAX_IMAGE_SIZE:#x}"
        )
    return struct.pack("<BHI", OP_START_STREAM, 7, total_len)


def build_stream_packet(packet_idx: int, payload: bytes) -> bytes:
    """Build one Govee streaming data packet: ``<H(packet_idx) + payload``."""
    if not ((1 <= packet_idx <= STREAM_MAX_NORMAL_IDX) or packet_idx == STREAM_LAST_PACKET_IDX):
        raise ValueError(f"Invalid stream packet_idx 0x{packet_idx:04X}")
    if not (1 <= len(payload) <= MAX_WRITE_CHUNK):
        raise ValueError(
            f"Stream payload must be 1..{MAX_WRITE_CHUNK} bytes, got {len(payload)}"
        )
    return struct.pack("<H", packet_idx) + bytes(payload)


def build_cmd_read_flash(address: int, length: int) -> bytes:
    """Build 9-byte ``0x06`` flash read command: ``<BHIH(0x06, 9, address, length)``."""
    if not (0 <= address <= 0xFFFFFFFF):
        raise ValueError(f"Flash address out of u32 range: {address:#x}")
    if not (1 <= length <= MAX_READ_CHUNK):
        raise ValueError(f"Flash read length must be 1..{MAX_READ_CHUNK}, got {length}")
    return struct.pack("<BHIH", OP_READ_FLASH, 9, address, length)


def build_cmd_finish_reboot() -> bytes:
    """Build 1-byte ``0x09`` OTA finish/CRC-verify/commit-header/reboot command."""
    return bytes([OP_FINISH_REBOOT])


def parse_ota_notify(payload: bytes) -> tuple[int, int, bytes]:
    """Parse ``ff02`` notification: ``result:u8, opcode:u8, body_len:u16le, body``."""
    if len(payload) < 4:
        raise OtaProtocolError(f"Short OTA notify ({len(payload)} bytes): {payload.hex()}")
    result, opcode, body_len = struct.unpack_from("<BBH", payload, 0)
    body = payload[4 : 4 + body_len]
    if len(body) != body_len:
        raise OtaProtocolError(
            f"Truncated OTA notify: header claims {body_len} bytes, got {len(body)}"
        )
    return result, opcode, body


def choose_write_chunk_size(mtu: int, requested: int = 0) -> int:
    """Pick a safe streaming payload size fitting inside one ATT Write Command.

    Packet on ``ff01`` is ``2 B (packet_idx) + payload``, which must fit inside
    ``MTU - 3`` (max 244 B at MTU 247 -> max 242 B payload). Capped at 240 B so
    ``first_block_len = (511 // chunk) * chunk`` is always ``> 0x100``.
    """
    max_for_mtu = max(1, min(MAX_WRITE_CHUNK, mtu - 5)) if mtu > 5 else 16
    if requested > 0:
        if not (1 <= requested <= MAX_WRITE_CHUNK):
            raise ValueError(f"--write-chunk-size must be 1..{MAX_WRITE_CHUNK}, got {requested}")
        if mtu > 5 and requested > mtu - 5:
            raise ValueError(
                f"--write-chunk-size {requested} exceeds ATT MTU {mtu} limit ({mtu - 5})"
            )
        return requested
    if max_for_mtu >= 16:
        return (max_for_mtu // 16) * 16
    return max_for_mtu


def choose_read_chunk_size(mtu: int, requested: int = 0) -> int:
    """Pick a safe ``0x06`` read chunk size fitting in one ATT Read Response."""
    if requested > 0:
        if not (1 <= requested <= MAX_READ_CHUNK):
            raise ValueError(f"--read-chunk-size must be 1..{MAX_READ_CHUNK}, got {requested}")
        return requested
    if mtu >= DEFAULT_READ_CHUNK_LARGE + 5:
        return DEFAULT_READ_CHUNK_LARGE
    if mtu > 3:
        aligned = ((mtu - 3) // 16) * 16
        return max(16, min(DEFAULT_READ_CHUNK_SMALL, aligned))
    return 16


def storage_base_to_banks(storage_base: int) -> tuple[str, str]:
    """Return ``(target_bank, running_bank)`` for ``0x01`` storage base."""
    if storage_base == BANK_B_BASE:
        return ("B", "A")
    if storage_base == BANK_A_BASE:
        return ("A", "B")
    raise OtaSafetyError(
        f"Unexpected OTA storage base {storage_base:#010x}; "
        f"expected {BANK_A_BASE:#010x} (Bank A) or {BANK_B_BASE:#010x} (Bank B)"
    )


def read_base_for_target_bank(storage_base: int) -> int:
    """Return the ``0x06`` XIP read address for physical bytes of the target bank.

    - Target Bank B (``storage_base == 0x3A000``, Bank A running, remap OFF):
      direct ``0x3A000``.
    - Target Bank A (``storage_base == 0x00000``, Bank B running, remap ON):
      ``0x80000`` flash-wrap alias so reads bypass the ``0x01000000..0x01039FFF``
      hardware remap window and read physical Bank A!
    """
    if storage_base == BANK_B_BASE:
        return BANK_B_BASE
    if storage_base == BANK_A_BASE:
        return BANK_A_REMAP_READ_ALIAS
    raise OtaSafetyError(
        f"Cannot compute read-back base for unknown storage_base {storage_base:#010x}"
    )


def build_stream_schedule(image: bytes, chunk_size: int) -> list[tuple[int, bytes, bool]]:
    """Split ``image`` into ``(packet_idx, payload, expect_ack)`` entries.

    ``packet_idx`` is ``1, 2, ..., N-1`` and ``0xFFF0`` on the final chunk.
    ``expect_ack`` is True whenever ``packet_idx % 10 == 0`` (including ``0xFFF0``).
    """
    if not (1 <= chunk_size <= MAX_WRITE_CHUNK):
        raise ValueError(f"chunk_size must be 1..{MAX_WRITE_CHUNK}, got {chunk_size}")
    chunks = [image[i : i + chunk_size] for i in range(0, len(image), chunk_size)]
    if len(chunks) < 2:
        raise ImageValidationError("Image must span at least 2 stream packets")
    if len(chunks) - 1 > STREAM_MAX_NORMAL_IDX:
        raise ImageValidationError(
            f"Chunk count {len(chunks)} exceeds max stream index {STREAM_MAX_NORMAL_IDX}"
        )
    schedule: list[tuple[int, bytes, bool]] = []
    for i, chunk in enumerate(chunks):
        is_last = i == len(chunks) - 1
        pkt_idx = STREAM_LAST_PACKET_IDX if is_last else (i + 1)
        expect_ack = is_last or (pkt_idx % STREAM_ACK_WINDOW == 0)
        schedule.append((pkt_idx, chunk, expect_ack))
    return schedule


# --- Transport abstraction & OTA Session ---


class RawBleTransport(Protocol):
    """Minimal BLE transport surface used by the OTA engine and unit tests."""

    async def write_char(self, handle: int, data: bytes, response: bool) -> None: ...

    async def write_descriptor(self, handle: int, data: bytes) -> None: ...

    async def read_char(self, handle: int) -> bytes: ...


@dataclass(frozen=True)
class GattHandles:
    ota_write: int
    ota_notify: int
    ota_notify_cccd: int | None
    ota_read: int
    ota_version: int | None = None


@dataclass(frozen=True)
class ProbeResult:
    storage_type: int
    storage_base: int
    target_bank: str
    running_bank: str
    running_version: int
    read_back_base: int
    bootguard_sector_checked: bool = False
    bootguard_sector_erased: bool | None = None
    bootguard_non_ff_count: int = 0
    bootguard_first_non_ff_offset: int | None = None


@dataclass(frozen=True)
class FlashResult:
    target_bank: str
    storage_base: int
    read_back_base: int
    erased_end_addr: int
    bytes_written: int
    packets_sent: int
    bytes_verified: int
    previous_running_version: int
    expected_new_version: int
    reboot_reply_received: bool


class ControllerOtaSession:
    """Drives H6072 ``fe00`` probe, safety interlocks, erase, stream, read-back, and reboot."""

    def __init__(
        self,
        transport: RawBleTransport,
        handles: GattHandles,
        *,
        dry_run: bool = True,
        cmd_timeout: float = DEFAULT_CMD_TIMEOUT_S,
        erase_timeout: float = 25.0,
        retries: int = 3,
        disconnected_event: asyncio.Event | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if cmd_timeout <= 0:
            raise ValueError(f"cmd_timeout must be > 0, got {cmd_timeout}")
        if not dry_run and cmd_timeout >= ACTIVE_SESSION_GAP_LIMIT_S:
            raise OtaSafetyError(
                f"cmd_timeout={cmd_timeout:.2f}s must be < {ACTIVE_SESSION_GAP_LIMIT_S:.1f}s "
                f"in --flash mode to stay strictly below chip's 5.0s os_timer_ota_cb watchdog"
            )
        self._transport = transport
        self._handles = handles
        self.dry_run = dry_run
        self.cmd_timeout = cmd_timeout
        self.erase_timeout = erase_timeout
        self.retries = max(1, retries)
        self._disconnected_event = disconnected_event
        self._clock = clock
        self._last_ff01_mono: float | None = None
        self._ota_session_active: bool = False
        self._ota_queue: asyncio.Queue[bytes] = asyncio.Queue()

    def on_ota_notify(self, data: bytes) -> None:
        self._ota_queue.put_nowait(bytes(data))

    def _drain(self) -> None:
        while not self._ota_queue.empty():
            try:
                self._ota_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    def _require_flash_enabled(self, action: str) -> None:
        if self.dry_run:
            raise DryRunViolation(f"Blocked mutating OTA action '{action}' in --dry-run mode")

    def _assert_connected(self, desc: str) -> None:
        if self._disconnected_event is not None and self._disconnected_event.is_set():
            raise OtaProtocolError(f"BLE link disconnected ({desc})")

    def _assert_watchdog_fresh(self, action: str) -> None:
        """Abort before any active-OTA write/0x09 if >= 3.8 s elapsed since last ff01 write.

        Protects against stock firmware's 5,000 ms ``os_timer_ota_cb`` (``0x010004F0``)
        wiping ``first_block_buf`` (``0x20004054``), which would otherwise make ``0x09``
        skip CRC/header commit and reboot into OLD header + NEW body.
        """
        if not self._ota_session_active:
            return
        if self._last_ff01_mono is None:
            raise OtaSafetyError(
                f"Internal watchdog state error before '{action}': no ff01 timestamp recorded"
            )
        elapsed = self._clock() - self._last_ff01_mono
        if elapsed >= ACTIVE_SESSION_GAP_LIMIT_S:
            raise OtaSafetyError(
                f"Aborted before '{action}': {elapsed:.2f}s elapsed since last ff01 write "
                f"(>= {ACTIVE_SESSION_GAP_LIMIT_S:.1f}s guard for chip's 5.0s os_timer_ota_cb "
                f"watchdog; first_block_buf may have been wiped). Refusing to send 0x09!"
            )

    async def set_notify_cccd(self, enable: bool) -> None:
        if self._handles.ota_notify_cccd is not None:
            value = b"\x01\x00" if enable else b"\x00\x00"
            await self._transport.write_descriptor(self._handles.ota_notify_cccd, value)

    async def _write_ff01(self, data: bytes, *, action: str = "ff01 write") -> None:
        self._assert_connected(action)
        self._assert_watchdog_fresh(action)
        await self._transport.write_char(self._handles.ota_write, data, response=False)
        self._last_ff01_mono = self._clock()

    async def _wait_notify(
        self,
        predicate: Callable[[int, int, bytes], bool],
        timeout: float,
        desc: str,
    ) -> tuple[int, int, bytes]:
        deadline = self._clock() + timeout
        while True:
            self._assert_connected(f"waiting for {desc}")
            rem = deadline - self._clock()
            if rem <= 0:
                raise TimeoutError(f"Timed out waiting for OTA notify ({desc})")

            if self._disconnected_event is None:
                raw = await asyncio.wait_for(self._ota_queue.get(), timeout=rem)
            else:
                get_task = asyncio.create_task(self._ota_queue.get())
                disc_task = asyncio.create_task(self._disconnected_event.wait())
                done, pending = await asyncio.wait(
                    {get_task, disc_task},
                    timeout=rem,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
                if not done:
                    raise TimeoutError(f"Timed out waiting for OTA notify ({desc})")
                if disc_task in done and get_task not in done:
                    raise OtaProtocolError(f"BLE link disconnected while waiting for {desc}")
                raw = get_task.result()

            result, op, body = parse_ota_notify(raw)
            if predicate(result, op, body):
                return result, op, body

    async def _send_and_expect(
        self,
        cmd: bytes,
        expected_op: int,
        *,
        timeout: float | None = None,
        allow_nonzero_result: bool = False,
    ) -> tuple[int, bytes]:
        self._drain()
        await self._write_ff01(cmd, action=f"opcode 0x{expected_op:02X}")
        result, op, body = await self._wait_notify(
            lambda _res, o, _b: o == expected_op,
            timeout if timeout is not None else self.cmd_timeout,
            f"opcode 0x{expected_op:02X}",
        )
        if not allow_nonzero_result and result != 0:
            raise OtaProtocolError(
                f"OTA opcode 0x{op:02X} returned error result 0x{result:02X} (body={body.hex()})"
            )
        return result, body

    async def query_storage_type(self) -> int:
        _, body = await self._send_and_expect(
            build_cmd_query(OP_GET_STORAGE_TYPE), OP_GET_STORAGE_TYPE
        )
        if len(body) < 1:
            raise OtaProtocolError(f"Short 0x00 storage_type reply: {body.hex()}")
        return body[0]

    async def query_storage_base(self) -> int:
        _, body = await self._send_and_expect(
            build_cmd_query(OP_GET_TARGET_BASE), OP_GET_TARGET_BASE
        )
        if len(body) < 4:
            raise OtaProtocolError(f"Short 0x01 storage_base reply: {body.hex()}")
        return struct.unpack_from("<I", body, 0)[0]

    async def query_fw_version(self) -> int:
        _, body = await self._send_and_expect(
            build_cmd_query(OP_GET_FW_VERSION), OP_GET_FW_VERSION
        )
        if len(body) < 4:
            raise OtaProtocolError(f"Short 0x02 fw_version reply: {body.hex()}")
        return struct.unpack_from("<I", body, 0)[0]

    async def read_flash_chunk(self, address: int, length: int) -> bytes:
        """Read ``length`` bytes from flash via ``0x06``.

        During an active OTA session (after ``0x04``), retries are strictly disabled and
        any timeout or ``>= 3.8 s`` watchdog gap aborts immediately without sending ``0x09``.
        """
        cmd = build_cmd_read_flash(address, length)
        max_attempts = 1 if self._ota_session_active else self.retries
        last_err: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                self._assert_watchdog_fresh(f"0x06 read at {address:#x}")
                _, body = await self._send_and_expect(cmd, OP_READ_FLASH)
                if len(body) < 6:
                    raise OtaProtocolError(f"Short 0x06 reply header at {address:#x}: {body.hex()}")
                resp_addr, resp_len = struct.unpack_from("<IH", body, 0)
                if resp_addr != address or resp_len != length:
                    raise OtaProtocolError(
                        f"0x06 ack mismatch: asked ({address:#x}, {length}), "
                        f"got ({resp_addr:#x}, {resp_len})"
                    )
                if length <= INLINE_READ_MAX:
                    data = body[6:]
                else:
                    self._assert_connected(f"0x06 ff00 read at {address:#x}")
                    data = bytes(await self._transport.read_char(self._handles.ota_read))
                if len(data) != length:
                    raise OtaProtocolError(
                        f"0x06 data length mismatch at {address:#x}: expected {length}, got {len(data)}"
                    )
                self._assert_watchdog_fresh(f"0x06 read complete at {address:#x}")
                return data
            except (TimeoutError, asyncio.TimeoutError, OtaProtocolError) as exc:
                last_err = exc
                if self._ota_session_active:
                    raise
                if self._disconnected_event is not None and self._disconnected_event.is_set():
                    raise
                if attempt < max_attempts:
                    await asyncio.sleep(0.05 * attempt)
        assert last_err is not None
        raise last_err

    async def read_flash_range(
        self,
        start_addr: int,
        length: int,
        chunk_size: int,
        progress_cb: Callable[[str, int, int, float], None] | None = None,
        phase_label: str = "verify",
    ) -> bytes:
        out = bytearray()
        t0 = self._clock()
        offset = 0
        while offset < length:
            n = min(chunk_size, length - offset)
            chunk = await self.read_flash_chunk(start_addr + offset, n)
            out.extend(chunk)
            offset += n
            if progress_cb is not None:
                progress_cb(phase_label, offset, length, self._clock() - t0)
        return bytes(out)

    async def probe(
        self,
        *,
        check_bootguard_sector: bool = False,
        read_chunk_size: int = DEFAULT_READ_CHUNK_SMALL,
    ) -> ProbeResult:
        """Run read-only live probe (``0x00``, ``0x01``, ``0x02``, optional ``0x06`` on 0x73000)."""
        storage_type = await self.query_storage_type()
        storage_base = await self.query_storage_base()
        fw_ver = await self.query_fw_version()
        target_bank, running_bank = storage_base_to_banks(storage_base)
        read_back_base = read_base_for_target_bank(storage_base)

        bg_erased: bool | None = None
        bg_non_ff = 0
        bg_first_off: int | None = None
        if check_bootguard_sector:
            # Physical 0x73000..0x73FFF lies outside the 0x00000..0x39FFF remap window,
            # so 0x06 reads physical 0x73000 directly regardless of active bank.
            sector = await self.read_flash_range(
                BOOTGUARD_LOG_PHYS, BOOTGUARD_LOG_SIZE, read_chunk_size, phase_label="bootguard-check"
            )
            non_ff_indices = [i for i, b in enumerate(sector) if b != 0xFF]
            bg_non_ff = len(non_ff_indices)
            bg_first_off = non_ff_indices[0] if non_ff_indices else None
            bg_erased = bg_non_ff == 0

        return ProbeResult(
            storage_type=storage_type,
            storage_base=storage_base,
            target_bank=target_bank,
            running_bank=running_bank,
            running_version=fw_ver,
            read_back_base=read_back_base,
            bootguard_sector_checked=check_bootguard_sector,
            bootguard_sector_erased=bg_erased,
            bootguard_non_ff_count=bg_non_ff,
            bootguard_first_non_ff_offset=bg_first_off,
        )

    @staticmethod
    def check_interlocks(
        probe: ProbeResult,
        image: ImageInfo,
        *,
        expect_running_version: int | None,
        expect_target_bank: str | None,
        check_bootguard_sector: bool = False,
        require_expectations: bool = False,
    ) -> None:
        """Enforce mandatory safety interlocks before any erase or write."""
        # Re-validate bank geometry
        storage_base_to_banks(probe.storage_base)

        if require_expectations:
            if expect_running_version is None:
                raise OtaSafetyError("--expect-running-version is mandatory for --flash")
            if expect_target_bank is None:
                raise OtaSafetyError("--expect-target-bank A|B is mandatory for --flash")

        if expect_running_version is not None and probe.running_version != expect_running_version:
            raise OtaSafetyError(
                f"Running firmware_version mismatch: chip reports {probe.running_version}, "
                f"expected {expect_running_version}. Aborting before erase."
            )

        if expect_target_bank is not None:
            want = expect_target_bank.strip().upper()
            if want not in ("A", "B"):
                raise OtaSafetyError(f"Invalid --expect-target-bank {expect_target_bank!r}")
            if probe.target_bank != want:
                raise OtaSafetyError(
                    f"Target bank mismatch: chip storage_base={probe.storage_base:#x} "
                    f"(target Bank {probe.target_bank}, running Bank {probe.running_bank}), "
                    f"expected target Bank {want}. Aborting before erase."
                )

        # BootGuard only works in Bank B and rolls back into Bank A, so Bank A must stay factory.
        if probe.target_bank == "A" and image.sha256 != STOCK_SHA256:
            raise OtaSafetyError(
                "Bank A holds the factory fallback: only the unmodified factory image may be written "
                f"there, this one is {image.kind!r}. Flash the factory image to Bank A first; the chip "
                "then runs Bank A and the next flash targets Bank B. Aborting before erase."
            )

        if check_bootguard_sector:
            if not probe.bootguard_sector_checked:
                raise OtaSafetyError("BootGuard sector check was requested but not executed")
            if not probe.bootguard_sector_erased:
                raise OtaSafetyError(
                    f"Physical BootGuard log sector 0x73000..0x73FFF is NOT erased "
                    f"({probe.bootguard_non_ff_count} non-0xFF bytes, first at "
                    f"+{probe.bootguard_first_non_ff_offset:#x}). Aborting before erase."
                )

    async def erase_target_bank(
        self, image_info: ImageInfo, storage_base: int, *, include_bootguard_log: bool = False
    ) -> int:
        """Send ``0x03`` to erase exactly the sectors needed for ``image_info.size``.

        ``include_bootguard_log=True`` (recovery after a BootGuard rollback only) erases the
        whole target bank so the stale boot log at ``storage_base + 0x39000`` is cleared too.
        """
        self._require_flash_enabled("0x03 erase")
        if include_bootguard_log:
            if storage_base != BANK_B_BASE:
                raise OtaSafetyError("Erasing the BootGuard log is only allowed with Bank B as target")
            erase_len = BANK_SIZE
            expected_end = storage_base + BANK_SIZE
        else:
            erase_len = image_info.size
            expected_end = storage_base + image_info.aligned_erase_len
        cmd = build_cmd_erase(erase_len, include_bootguard_log=include_bootguard_log)
        _, body = await self._send_and_expect(
            cmd, OP_ERASE_BANK, timeout=self.erase_timeout
        )
        if len(body) < 4:
            raise OtaProtocolError(f"Short 0x03 erase reply: {body.hex()}")
        end_addr = struct.unpack_from("<I", body, 0)[0]
        if end_addr != expected_end:
            raise OtaProtocolError(
                f"0x03 erase end address mismatch: got {end_addr:#x}, expected {expected_end:#x}"
            )
        return end_addr

    async def start_stream(self, image_info: ImageInfo) -> None:
        """Send ``0x04`` to enter Govee streaming write mode and arm the 5 s watchdog guard."""
        self._require_flash_enabled("0x04 start-stream")
        cmd = build_cmd_start_stream(image_info.size)
        await self._send_and_expect(cmd, OP_START_STREAM)
        self._ota_session_active = True

    async def stream_image(
        self,
        image: bytes,
        chunk_size: int,
        *,
        packet_delay: float = 0.015,
        progress_cb: Callable[[str, int, int, float], None] | None = None,
    ) -> int:
        """Stream ``image`` in Govee ``packet_idx`` packets with windowed ``ff02`` ACKs.

        Streaming windows are NEVER retried on timeout or disconnect: if the chip dropped
        out of streaming mode (e.g. via ``OTA_ADDR_ERROR`` or the 5 s watchdog), re-sending
        raw ``<H(pkt_idx)`` bytes in command mode could have ``pkt_idx & 0xFF == 0x09``
        (e.g. ``pkt_idx = 265/521/777``) or ``0x0B`` (``pkt_idx = 11``). Aborting cleanly
        before ``0x09`` leaves the old 256-byte header untouched so a fresh run is safe.
        """
        self._require_flash_enabled("stream write")
        schedule = build_stream_schedule(image, chunk_size)
        total_bytes = len(image)
        t0 = self._clock()

        # Group into ACK-terminated windows (each window ends on idx % 10 == 0 or 0xFFF0)
        windows: list[list[tuple[int, bytes, bool]]] = []
        current: list[tuple[int, bytes, bool]] = []
        for entry in schedule:
            current.append(entry)
            if entry[2]:
                windows.append(current)
                current = []
        if current:
            windows.append(current)

        bytes_sent = 0
        packets_sent = 0
        for window in windows:
            last_idx = window[-1][0]
            is_final = last_idx == STREAM_LAST_PACKET_IDX
            win_bytes = sum(len(p) for _, p, _ in window)

            self._drain()
            for pkt_idx, payload, _ in window:
                pkt = build_stream_packet(pkt_idx, payload)
                await self._write_ff01(pkt, action=f"stream packet 0x{pkt_idx:04X}")
                if packet_delay > 0:
                    await asyncio.sleep(packet_delay)

            if is_final:
                result, op, body = await self._wait_notify(
                    lambda _r, o, _b: o == OP_WRITE_FLASH_ACK,
                    self.cmd_timeout,
                    "final stream packet 0xFFF0 ACK (0x05)",
                )
                if result != 0:
                    raise OtaProtocolError(
                        f"Final 0x05 ACK error result=0x{result:02X} body={body.hex()}"
                    )
            else:
                result, op, body = await self._wait_notify(
                    lambda _r, o, _b: o in (OP_WRITE_FLASH_ACK, OP_STREAM_WINDOW_ACK),
                    self.cmd_timeout,
                    f"stream window ACK (packet_idx={last_idx})",
                )
                if op == OP_WRITE_FLASH_ACK:
                    if result != 0:
                        raise OtaProtocolError(
                            f"Stream 0x05 ACK error at packet {last_idx}: res=0x{result:02X}"
                        )
                elif op == OP_STREAM_WINDOW_ACK:
                    if result != 2:
                        raise OtaProtocolError(
                            f"Unexpected 0x0B window ACK result=0x{result:02X} at packet {last_idx}"
                        )

            bytes_sent += win_bytes
            packets_sent += len(window)
            if progress_cb is not None:
                progress_cb("write", bytes_sent, total_bytes, self._clock() - t0)

        return packets_sent

    async def verify_written_body(
        self,
        image: bytes,
        read_back_base: int,
        chunk_size: int,
        *,
        progress_cb: Callable[[str, int, int, float], None] | None = None,
    ) -> int:
        """Read back 100% of ``image[0x100:]`` via ``0x06`` BEFORE ``0x09``.

        Note: bytes ``0x00..0xFF`` (the 256-byte header) are held in controller RAM
        and intentionally NOT written to flash until ``0x09`` passes on-chip CRC.
        """
        expected = image[HEADER_SIZE:]
        actual = await self.read_flash_range(
            read_back_base + HEADER_SIZE,
            len(expected),
            chunk_size,
            progress_cb=progress_cb,
            phase_label="verify",
        )
        if actual != expected:
            first_diff = next(i for i, (a, b) in enumerate(zip(actual, expected)) if a != b)
            img_off = HEADER_SIZE + first_diff
            exp_slice = expected[first_diff : first_diff + 16].hex()
            got_slice = actual[first_diff : first_diff + 16].hex()
            raise OtaVerificationError(
                f"Pre-reboot flash read-back MISMATCH at image offset {img_off:#x} "
                f"(read addr {read_back_base + img_off:#x}): expected {exp_slice}, got {got_slice}. "
                f"Refusing to send 0x09!"
            )
        return len(expected)

    async def finish_and_reboot(self) -> bool:
        """Send ``0x09`` to trigger on-chip CRC check, header commit, and 100 ms reboot.

        Strictly refuses to send ``0x09`` if ``>= 3.8 s`` elapsed since the last ``ff01``
        write (guarding against the chip's 5.0 s ``os_timer_ota_cb`` wiping ``first_block_buf``).

        Returns True if the ``00 09 00 00`` success notification was received, or False
        if the BLE link closed AFTER ``0x09`` was transmitted (chip already rebooted).
        Raises ``OtaProtocolError`` if the chip reports a non-zero result (e.g. CRC fail).
        """
        self._require_flash_enabled("0x09 finish/reboot")
        self._assert_connected("before 0x09")
        self._assert_watchdog_fresh("0x09 finish/reboot")
        self._drain()
        await self._write_ff01(build_cmd_finish_reboot(), action="0x09 finish/reboot")

        try:
            result, _op, body = await self._wait_notify(
                lambda _r, o, _b: o == OP_FINISH_REBOOT,
                self.cmd_timeout,
                "0x09 finish/reboot reply",
            )
        except OtaProtocolError:
            # If the BLE link closed right after 0x09 was sent, check if a 0x09 reply
            # arrived right before disconnect; otherwise treat fast reboot disconnect cleanly.
            if self._disconnected_event is not None and self._disconnected_event.is_set():
                while not self._ota_queue.empty():
                    raw = self._ota_queue.get_nowait()
                    res, op, b = parse_ota_notify(raw)
                    if op == OP_FINISH_REBOOT:
                        if res != 0:
                            raise OtaProtocolError(
                                f"Controller reported 0x09 failure result=0x{res:02X} (body={b.hex()})"
                            )
                        self._ota_session_active = False
                        return True
                self._ota_session_active = False
                return False
            raise

        if result != 0:
            raise OtaProtocolError(
                f"Controller reported 0x09 CRC/commit failure: result=0x{result:02X} "
                f"(body={body.hex()})"
            )
        self._ota_session_active = False
        return True

    async def flash_image(
        self,
        image: bytes,
        probe: ProbeResult,
        *,
        write_chunk_size: int,
        read_chunk_size: int,
        expect_running_version: int | None,
        expect_target_bank: str | None,
        check_bootguard_sector: bool = False,
        erase_bootguard_log: bool = False,
        packet_delay: float = 0.015,
        progress_cb: Callable[[str, int, int, float], None] | None = None,
    ) -> FlashResult:
        """Execute full verified flash sequence: interlock -> erase -> stream -> verify -> reboot."""
        self._require_flash_enabled("flash_image")
        info = validate_image(image)
        if erase_bootguard_log and check_bootguard_sector:
            raise OtaSafetyError("--erase-bootguard-log and --check-bootguard-sector are mutually exclusive")
        self.check_interlocks(
            probe,
            info,
            expect_running_version=expect_running_version,
            expect_target_bank=expect_target_bank,
            check_bootguard_sector=check_bootguard_sector,
            require_expectations=True,
        )

        # 1. Erase target bank sectors (only ceil(len(image)/4096) sectors; never 0x39000/0x73000,
        #    unless the explicit BootGuard-log recovery mode erases the whole inactive Bank B)
        erased_end = await self.erase_target_bank(
            info, probe.storage_base, include_bootguard_log=erase_bootguard_log
        )
        if erase_bootguard_log:
            sector = await self.read_flash_range(
                BOOTGUARD_LOG_PHYS, BOOTGUARD_LOG_SIZE, read_chunk_size, phase_label="bootguard-erase-check"
            )
            if any(b != 0xFF for b in sector):
                raise OtaVerificationError(
                    "BootGuard log sector 0x73000..0x73FFF is not all 0xFF after erase; not streaming"
                )

        # 2. Enter streaming mode (0x04)
        await self.start_stream(info)

        # 3. Stream image chunks (1..N-1, final 0xFFF0)
        packets_sent = await self.stream_image(
            image,
            write_chunk_size,
            packet_delay=packet_delay,
            progress_cb=progress_cb,
        )

        # 4. Full 0x06 read-back verification BEFORE 0x09 (uses +0x80000 alias for Bank A!)
        bytes_verified = await self.verify_written_body(
            image,
            probe.read_back_base,
            read_chunk_size,
            progress_cb=progress_cb,
        )

        # 5. Send 0x09 ONLY after 100% read-back match
        reboot_reply = await self.finish_and_reboot()

        expected_new_ver = (
            info.firmware_version
            if info.firmware_version > probe.running_version
            else probe.running_version + 1
        )
        return FlashResult(
            target_bank=probe.target_bank,
            storage_base=probe.storage_base,
            read_back_base=probe.read_back_base,
            erased_end_addr=erased_end,
            bytes_written=info.size,
            packets_sent=packets_sent,
            bytes_verified=bytes_verified,
            previous_running_version=probe.running_version,
            expected_new_version=expected_new_ver,
            reboot_reply_received=reboot_reply,
        )


# --- ESPHome Bluetooth proxy helpers ---


def mac_to_int(mac: str) -> int:
    clean = mac.replace(":", "").replace("-", "").strip()
    if len(clean) != 12:
        raise ValueError(f"Invalid MAC address: {mac!r}")
    return int(clean, 16)


def parse_int_auto(text: str) -> int:
    return int(text, 0)


def load_noise_psk(
    *,
    noise_psk: str | None = None,
    noise_psk_env: str | None = None,
    keys_file: str | None = None,
    proxy_host: str | None = None,
) -> str | None:
    """Resolve ESPHome API noise PSK without ever printing or logging it.

    ``keys_file`` accepts:
      - JSON dict (looks up ``proxy_host``, ``"noise_psk"``, ``"psk"``, or ``"PROXY_PSK"``)
      - ``KEY=VALUE`` lines (looks up ``PROXY_PSK``, ``NOISE_PSK``, ``ESPHOME_NOISE_PSK``)
      - Plain single-line base64 PSK file
    """
    if noise_psk:
        return noise_psk.strip()
    if noise_psk_env:
        val = os.environ.get(noise_psk_env, "").strip()
        if not val:
            raise ValueError(f"Environment variable {noise_psk_env} is empty or unset")
        return val
    if keys_file:
        text = Path(keys_file).read_text(encoding="utf-8").strip()
        if not text:
            raise ValueError(f"Keys file {keys_file} is empty")
        if text.startswith("{"):
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                candidates = [
                    k
                    for k in (proxy_host, "noise_psk", "psk", "PROXY_PSK", "NOISE_PSK")
                    if k and k in parsed
                ]
                if candidates:
                    val = str(parsed[candidates[0]]).strip()
                    if val:
                        return val
                raise ValueError(f"No matching noise PSK key found in JSON keys file {keys_file}")
        kv: dict[str, str] = {}
        plain_lines: list[str] = []
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            # Distinguish KEY=VALUE from a plain base64 PSK whose trailing padding contains '='
            if "=" in line.rstrip("="):
                k, v = line.split("=", 1)
                kv[k.strip()] = v.strip().strip('"').strip("'")
            elif ":" in line and not line.endswith(":"):
                k, v = line.split(":", 1)
                kv[k.strip()] = v.strip().strip('"').strip("'")
            else:
                plain_lines.append(line)
        for key_name in ("PROXY_PSK", "NOISE_PSK", "ESPHOME_NOISE_PSK", "noise_psk"):
            if key_name in kv and kv[key_name]:
                return kv[key_name]
        if proxy_host and proxy_host in kv and kv[proxy_host]:
            return kv[proxy_host]
        if len(plain_lines) == 1:
            return plain_lines[0]
        raise ValueError(f"Could not extract noise PSK from {keys_file}")
    return None


class EspHomeBleTransport:
    """Wraps a single aioesphomeapi BLE connection for ControllerOtaSession."""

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


def resolve_gatt_handles(services_resp: Any) -> GattHandles:
    """Locate plain ``fe00`` OTA GATT handles by canonical UUID."""
    ota_write = ota_notify = ota_notify_cccd = ota_read = ota_version = None
    for svc in services_resp.services:
        if svc.uuid.lower() != OTA_SERVICE_UUID:
            continue
        for ch in svc.characteristics:
            cuuid = ch.uuid.lower()
            cccd = next(
                (d.handle for d in ch.descriptors if d.uuid.lower() == CCCD_UUID),
                None,
            )
            if cuuid == OTA_WRITE_UUID:
                ota_write = ch.handle
            elif cuuid == OTA_NOTIFY_UUID:
                ota_notify = ch.handle
                ota_notify_cccd = cccd
            elif cuuid == OTA_READ_UUID:
                ota_read = ch.handle
            elif cuuid == OTA_VERSION_UUID:
                ota_version = ch.handle

    missing = []
    if ota_write is None:
        missing.append("ff01 (OTA write)")
    if ota_notify is None:
        missing.append("ff02 (OTA notify)")
    if ota_read is None:
        missing.append("ff00 (OTA read)")
    if missing:
        raise OtaProtocolError("Missing required fe00 GATT characteristics: " + ", ".join(missing))

    assert ota_write is not None and ota_notify is not None and ota_read is not None
    return GattHandles(
        ota_write=ota_write,
        ota_notify=ota_notify,
        ota_notify_cccd=ota_notify_cccd,
        ota_read=ota_read,
        ota_version=ota_version,
    )


def print_image_summary(path: Path, info: ImageInfo) -> None:
    headroom = MAX_IMAGE_SIZE - info.size
    print("=== Pre-flight Image Validation: PASS ===")
    print(f"  file:             {path}")
    print(f"  kind:             {info.kind}")
    print(f"  size:             {info.size} bytes ({info.size:#x}, {headroom} B headroom before 0x39000)")
    print(f"  sectors to erase: {info.sectors_to_erase} x 4 KiB ({info.aligned_erase_len:#x} B)")
    print(f"  sha256:           {info.sha256}")
    print(f"  govee_crc:        {info.header_crc:#010x} (verified)")
    print(f"  image_size (+04): {info.image_size_field:#010x}")
    print(f"  marker (+08):     {info.marker:#010x}")
    print(f"  fw_version (+18): {info.firmware_version} ({info.firmware_version:#010x})")
    print(f"  check_word (+58): {info.check_word:#010x}")


async def run_ota(args: argparse.Namespace) -> int:
    image_path = Path(args.image)
    image_bytes = image_path.read_bytes()
    info = validate_image(image_bytes)
    print_image_summary(image_path, info)

    dry_run = not args.flash
    if args.erase_bootguard_log and args.check_bootguard_sector:
        raise OtaSafetyError("--erase-bootguard-log and --check-bootguard-sector are mutually exclusive")
    if not dry_run:
        if not args.proxy_host or not args.mac:
            raise ValueError("--flash requires --proxy-host and --mac")
        if args.expect_running_version is None or args.expect_target_bank is None:
            raise OtaSafetyError(
                "--flash requires both --expect-running-version and --expect-target-bank A|B"
            )
    elif not args.proxy_host and not args.mac:
        print("\nDry-run (offline image validation only; pass --proxy-host and --mac to also probe chip).")
        return 0
    elif not args.proxy_host or not args.mac:
        raise ValueError("Pass both --proxy-host and --mac for live chip probe")

    from aioesphomeapi import APIClient

    noise_psk = load_noise_psk(
        noise_psk=args.noise_psk,
        noise_psk_env=args.noise_psk_env,
        keys_file=args.keys_file,
        proxy_host=args.proxy_host,
    )
    addr_int = mac_to_int(args.mac)

    client = APIClient(
        address=args.proxy_host,
        port=args.proxy_port,
        password=args.password or "",
        noise_psk=noise_psk,
    )
    print(f"\nConnecting to ESPHome proxy {args.proxy_host}:{args.proxy_port}...")
    await client.connect(login=True)

    connected = False
    unsub_ads: Callable[[], None] | None = None
    unsub_conn: Callable[[], None] | None = None
    stop_notify: Callable[[], Any] | None = None
    negotiated_mtu = 23
    disconnected_event = asyncio.Event()

    try:
        device_info = await client.device_info()
        feature_flags = int(getattr(device_info, "bluetooth_proxy_feature_flags", 0))
        print(f"Proxy: {device_info.name} (BLE feature flags: 0x{feature_flags:X})")

        # Keep BLE advertisement subscription active until AFTER bluetooth_device_disconnect
        # so ESPHome's BluetoothProxy keeps routing GATT notifications to this client.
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

        print(f"Connecting over BLE to {args.mac} (type={addr_type})...")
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
        handles = resolve_gatt_handles(services)
        print(
            f"Discovered fe00 handles: ff01=0x{handles.ota_write:04X}, "
            f"ff02=0x{handles.ota_notify:04X} (cccd={handles.ota_notify_cccd}), "
            f"ff00=0x{handles.ota_read:04X}"
        )

        # Keep transport timeout strictly <= 3.5 s during active OTA so no single BLE call
        # can silently outlive stock firmware's 5.0 s os_timer_ota_cb watchdog.
        transport_timeout = min(ACTIVE_TRANSPORT_TIMEOUT_S, max(1.0, args.cmd_timeout + 0.5))
        transport = EspHomeBleTransport(client, addr_int, timeout=transport_timeout)
        session = ControllerOtaSession(
            transport,
            handles,
            dry_run=dry_run,
            cmd_timeout=args.cmd_timeout,
            erase_timeout=args.erase_timeout,
            retries=args.retries,
            disconnected_event=disconnected_event,
        )

        stop_notify, _ = await client.bluetooth_gatt_start_notify(
            addr_int,
            handles.ota_notify,
            lambda _h, data: session.on_ota_notify(bytes(data)),
        )
        # aioesphomeapi's bluetooth_gatt_start_notify only registers ESP-IDF local GATTC
        # notify; H6072 requires writing 01 00 to CCCD 0x2902 (0x01000258) to enable ff02.
        await session.set_notify_cccd(True)

        write_chunk = choose_write_chunk_size(negotiated_mtu, args.write_chunk_size)
        read_chunk = choose_read_chunk_size(negotiated_mtu, args.read_chunk_size)

        probe = await session.probe(
            check_bootguard_sector=args.check_bootguard_sector,
            read_chunk_size=read_chunk,
        )
        print("\n=== Live Chip Probe ===")
        print(f"  storage_type (0x00):   0x{probe.storage_type:02X}")
        print(f"  storage_base (0x01):   {probe.storage_base:#010x} (target Bank {probe.target_bank}, running Bank {probe.running_bank})")
        print(f"  running_version (0x02): {probe.running_version}")
        print(f"  read_back_base (0x06): {probe.read_back_base:#010x}")
        if probe.bootguard_sector_checked:
            print(
                f"  BootGuard 0x73000:     "
                f"{'ERASED (all 0xFF)' if probe.bootguard_sector_erased else f'DIRTY ({probe.bootguard_non_ff_count} non-0xFF bytes)'}"
            )

        session.check_interlocks(
            probe,
            info,
            expect_running_version=args.expect_running_version,
            expect_target_bank=args.expect_target_bank,
            check_bootguard_sector=args.check_bootguard_sector,
            require_expectations=not dry_run,
        )
        print("Safety interlocks: PASS")

        if dry_run:
            n_packets = len(build_stream_schedule(image_bytes, write_chunk))
            expected_ver = (
                info.firmware_version
                if info.firmware_version > probe.running_version
                else probe.running_version + 1
            )
            print("\n=== DRY-RUN ONLY (zero erase/write/reboot commands sent) ===")
            if args.erase_bootguard_log:
                print(
                    f"  Would erase the WHOLE inactive Bank B {probe.storage_base:#x}.."
                    f"{probe.storage_base + BANK_SIZE:#x} including the BootGuard log "
                    f"({probe.storage_base + BOOTGUARD_LOG_OFFSET:#x}), then check it reads all 0xFF"
                )
            else:
                print(
                    f"  Would erase {info.sectors_to_erase} sectors at "
                    f"{probe.storage_base:#x}..{probe.storage_base + info.aligned_erase_len:#x} "
                    f"(leaving {probe.storage_base + BOOTGUARD_LOG_OFFSET:#x} untouched)"
                )
            print(
                f"  Would stream {info.size} bytes in {n_packets} packets ({write_chunk} B/pkt), "
                f"verify {info.size - HEADER_SIZE} bytes via 0x06 at "
                f"{probe.read_back_base + HEADER_SIZE:#x}, then send 0x09 (new fw_version={expected_ver})."
            )
            print("  Re-run with --flash, --expect-running-version, and --expect-target-bank to apply.")
            return 0

        last_phase = ""
        last_reported = 0

        def on_progress(phase: str, done_bytes: int, total_bytes: int, elapsed: float) -> None:
            nonlocal last_phase, last_reported
            if phase != last_phase:
                last_phase = phase
                last_reported = 0
            if done_bytes == total_bytes or done_bytes - last_reported >= 16384:
                pct = (done_bytes * 100.0) / total_bytes
                rate = done_bytes / elapsed if elapsed > 0 else 0.0
                print(
                    f"  [{phase:6s}] {done_bytes}/{total_bytes} B ({pct:5.1f}%) "
                    f"elapsed={elapsed:5.1f}s rate={rate:6.0f} B/s",
                    flush=True,
                )
                last_reported = done_bytes

        print(
            f"\n=== FLASHING Target Bank {probe.target_bank} ({probe.storage_base:#x}) ===",
            flush=True,
        )
        try:
            result = await session.flash_image(
                image_bytes,
                probe,
                write_chunk_size=write_chunk,
                read_chunk_size=read_chunk,
                expect_running_version=args.expect_running_version,
                expect_target_bank=args.expect_target_bank,
                check_bootguard_sector=args.check_bootguard_sector,
                erase_bootguard_log=args.erase_bootguard_log,
                packet_delay=args.packet_delay,
                progress_cb=on_progress,
            )
        except BaseException:
            if probe.target_bank == "A":
                print(PARTIAL_BANK_A_WARNING, flush=True)
            raise
        print("\n=== OTA FLASH COMPLETE ===")
        print(f"  target bank:            Bank {result.target_bank} ({result.storage_base:#x})")
        print(f"  erased up to:           {result.erased_end_addr:#x}")
        print(f"  streamed:               {result.bytes_written} B ({result.packets_sent} packets)")
        print(f"  pre-reboot verified:    {result.bytes_verified} B at {result.read_back_base + HEADER_SIZE:#x} (100% match)")
        print(f"  0x09 reply received:    {result.reboot_reply_received}")
        print(
            f"  firmware_version:       {result.previous_running_version} -> "
            f"{result.expected_new_version} (expected after reboot)"
        )
        if not result.reboot_reply_received:
            print(
                "  NOTE: BLE link closed right after 0x09 (normal if chip rebooted fast). "
                "Run a --dry-run probe to confirm the new running version."
            )
        return 0
    finally:
        if stop_notify is not None:
            try:
                if connected:
                    await stop_notify()
            except Exception:
                pass
        if unsub_conn is not None:
            try:
                unsub_conn()
            except Exception:
                pass
        if connected:
            try:
                await client.bluetooth_device_disconnect(addr_int, timeout=10.0)
            except Exception:
                pass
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
        description="Safety-first BLE OTA uploader for H6072 Lyra controller (plain fe00 over ESPHome proxy)"
    )
    p.add_argument("--image", required=True, help="Path to H6072 controller .bin image")

    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Validate image + run read-only probe only (default; zero erase/write/reboot)",
    )
    mode.add_argument(
        "--flash",
        action="store_true",
        default=False,
        help="Explicitly perform erase, stream write, 0x06 read-back verify, and 0x09 reboot",
    )

    p.add_argument("--proxy-host", default=None, help="ESPHome Bluetooth proxy hostname or IP")
    p.add_argument("--proxy-port", type=int, default=6053, help="ESPHome API port (default: 6053)")
    p.add_argument("--noise-psk", default=None, help="ESPHome API encryption key (base64)")
    p.add_argument("--noise-psk-env", default=None, help="Env var holding ESPHome API encryption key")
    p.add_argument(
        "--keys-file",
        default=None,
        help="File containing ESPHome API noise PSK (plain, KEY=VALUE, or JSON; never logged)",
    )
    p.add_argument("--password", default="", help="Optional legacy ESPHome API password")
    p.add_argument("--mac", default=None, help="Target H6072 controller Bluetooth MAC address")
    p.add_argument(
        "--address-type",
        type=int,
        choices=(0, 1),
        default=None,
        help="BLE address type (0=public, 1=random); auto-discovered from ads if omitted",
    )

    p.add_argument(
        "--expect-running-version",
        type=parse_int_auto,
        default=None,
        help="Mandatory for --flash: abort if live 0x02 firmware_version != N",
    )
    p.add_argument(
        "--expect-target-bank",
        choices=("A", "B", "a", "b"),
        default=None,
        help="Mandatory for --flash: abort if live 0x01 target bank != A|B",
    )
    p.add_argument(
        "--check-bootguard-sector",
        action="store_true",
        help="Verify physical 0x73000..0x73FFF (BootGuard log sector) is all 0xFF before flashing",
    )
    p.add_argument(
        "--erase-bootguard-log",
        action="store_true",
        help=(
            "Recovery after a BootGuard rollback only: erase the whole inactive Bank B including its "
            "boot log (a re-flashed image otherwise rolls back again on its first boot). Bank B target only"
        ),
    )

    p.add_argument(
        "--write-chunk-size",
        type=int,
        default=0,
        help=f"Payload bytes per streaming packet (0 = auto from MTU, max {MAX_WRITE_CHUNK})",
    )
    p.add_argument(
        "--read-chunk-size",
        type=int,
        default=0,
        help=f"Bytes per 0x06 read-back chunk (0 = auto from MTU, max {MAX_READ_CHUNK})",
    )
    p.add_argument(
        "--packet-delay",
        type=float,
        default=0.015,
        help="Delay in seconds between streaming packets inside a 10-packet window (default: 0.015)",
    )
    p.add_argument("--retries", type=int, default=3, help="Retries on transient timeout (default: 3)")
    p.add_argument("--scan-timeout", type=float, default=15.0, help="Passive ad scan timeout (s)")
    p.add_argument("--connect-timeout", type=float, default=20.0, help="BLE connect timeout (s)")
    p.add_argument(
        "--cmd-timeout",
        type=float,
        default=DEFAULT_CMD_TIMEOUT_S,
        help=f"Per-command timeout in seconds (default: {DEFAULT_CMD_TIMEOUT_S}; must be < {ACTIVE_SESSION_GAP_LIMIT_S} in --flash)",
    )
    p.add_argument("--erase-timeout", type=float, default=25.0, help="0x03 bulk-erase timeout (s)")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    return asyncio.run(run_ota(args))


if __name__ == "__main__":
    raise SystemExit(main())
