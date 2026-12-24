#!/usr/bin/env python3
"""Safety-first encrypted BLE OTA uploader for the H60B0 Uplighter light controller (Freqchip FR801xH).

Connects through an existing Home Assistant ESPHome Bluetooth proxy (via
``aioesphomeapi``), completes the Govee ``E7 01`` / ``E7 02`` session handshake on
``1910`` (``2b11`` write / ``2b10`` notify) using the bootstrap key
(``"MakingLifeSmarte"``), and drives the encrypted ``fe00`` OTA GATT service
(``ff00`` raw read / ``ff01`` encrypted write-without-response / ``ff02`` encrypted notify).

Defaults to ``--dry-run`` (image validation + live read-only probe only).
Requires ``--flash``, ``--expect-running-version``, and ``--expect-target-bank``
to perform any erase, write, or reboot.

Wire protocol verified directly from disassembly of stock H60B0 HW 3.05.01 / SW 1.00.15
(``app_otas_recv_data`` @ ``0x0102FF74``, GATT wrapper @ ``0x0103052C``,
``app_otas_send_data`` @ ``0x01030648``, ``app_otas_read_data`` @ ``0x0102FF40``,
AES-128-ECB + RC4 codec @ ``0x01004EC8`` / ``0x01004F14``):
  - Transport encryption:
      * ``E7 01`` / ``E7 02`` 20-byte XOR-checksummed handshake on ``2b11`` / ``2b10``
        starting with 16-byte bootstrap key ``"MakingLifeSmarte"`` (image offset ``0x45A7B``);
        ``E7 01`` reply carries the 16-byte session key in bytes ``[2:18]``, activated
        immediately after the ``E7 02`` reply (``0x0100710A``).
      * EVERY ``ff01`` write (both commands ``0x00..0x09`` AND all streaming packets!)
        is encrypted in-place with AES-128-ECB on full 16-byte blocks + fresh-S-box RC4
        on trailing ``len % 16`` bytes (decrypted at ``0x010305E8`` before ``app_otas_recv_data``).
      * EVERY ``ff02`` notification is encrypted with the same session codec (``0x01030654``).
      * ``ff00`` bulk reads are ALWAYS raw unencrypted bytes (``0x01030592`` -> ``0x0102FF40``).
  - Decrypted ``fe00`` OTA opcodes:
      * ``0x00`` (1 B): Get storage type -> ``ff02`` ``00 00 01 00 <u8>``
      * ``0x01`` (1 B): Get target storage base -> ``ff02`` ``00 01 04 00 <u32le>``
          (``0x69000`` = target Bank B when Bank A is running;
           ``0x00000`` = target Bank A when Bank B is running)
      * ``0x02`` (1 B): Get running ``jump_table_t.firmware_version`` -> ``ff02`` ``00 02 04 00 <u32le>``
      * ``0x03`` (7 B, ``<BHI``: ``03, 7, erase_len``): Bulk-erase ``erase_len`` bytes
          starting at ``storage_base`` (<= ``0x69000``). Sector 0 erases only pages
          ``+0x100..+0xFFF`` (keeping ``+0x000..+0x0FF`` header intact until ``0x09``);
          subsequent sectors are 4 KiB erases. Reply: ``00 03 04 00 <end_addr:u32le>``.
      * ``0x04`` (7 B, ``<BHI``: ``04, 7, total_len``): Enter Govee streaming write mode
          (sets ``ota_total_len = total_len``, ``write_cursor = storage_base``).
          Reply: ``00 04 00 00``.
      * Streaming packets (encrypted on ``ff01`` while streaming mode is active):
          plaintext ``<H(packet_idx) + payload`` (1..240 B per packet).
          ``packet_idx`` increments strictly ``1, 2, ..., N-1``, final packet ``0xFFF0``.
          Controller buffers into a 512 B RAM buffer, holds the first 256 B header in RAM
          (auto-bumping ``firmware_version`` at ``+0x18`` to ``running_ver + 1`` when
          ``<= running_ver``), writes ``0x100..total_len`` to flash, and emits an encrypted
          ``ff02`` ACK every 10th packet (``00 05 06 00 <addr:u32> <len:u16>`` on flush or
          ``02 0B 00 00`` non-flush) plus ``00 05 06 00 ...`` on ``0xFFF0``.
      * ``0x06`` (9 B, ``<BHIH``: ``06, 9, addr, len``): Read flash via XIP.
          Used BEFORE ``0x09`` to read back 100% of ``image[0x100:]`` directly from
          ``0x69000 + offset`` (target Bank B) or via the 1 MiB flash-wrap alias
          ``0x100000 + offset`` (target Bank A while Bank B remap is active).
      * ``0x09`` (1 B): On-chip ``govee_crc`` verify over ``[storage_base+0x100 .. +total_len]``;
          if valid, erases page ``storage_base+0x000`` (256 B), commits the buffered 256 B
          header, replies ``00 09 00 00``, and schedules ``SYSRESETREQ`` in 100 ms.
          (Note: on CRC failure, H60B0 ``0x010304EC`` replies ``01 09 00 00`` AND still
          triggers the 100 ms reboot timer; never send ``0x09`` without 100% ``0x06`` verify!)
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import struct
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

# --- H60B0 BLE crypto bootstrap key (verified at offset 0x45A7B of H60B0 1.00.15) ---

DEFAULT_BOOTSTRAP_KEY = b"MakingLifeSmarte"
BOOTSTRAP_KEY_IMAGE_OFFSET = 0x45A7B

# --- H60B0 flash & header geometry (1 MiB NOR flash) ---

FLASH_SIZE = 0x100000              # 1 MiB internal SPI NOR flash (verified via dump & 0x20001D46)
BANK_SIZE = 0x69000                # 430,080 B per bank (jump_table_t.image_size)
BANK_A_BASE = 0x00000
BANK_B_BASE = 0x69000
BANK_A_REMAP_READ_ALIAS = 0x100000  # 1 MiB SPI wrap bypasses SYSCTRL 0x01000000..0x01068FFF remap

SECTOR_SIZE = 0x1000
HEADER_SIZE = 0x100
MIN_IMAGE_SIZE = 0x400             # >= 1024 B guarantees >= 2 x 512 B flushes in 0x010302E0
BOOTGUARD_LOG_OFFSET = 0x68000     # last 4 KiB sector inside a bank
BOOTGUARD_LOG_PHYS = 0xD1000       # physical Bank B BootGuard log sector (0x69000 + 0x68000)
BOOTGUARD_LOG_SIZE = 0x1000
MAX_IMAGE_SIZE = BOOTGUARD_LOG_OFFSET  # strictly <= 0x68000 (425,984 B)

# Stock 0x0102FEF0 (`os_timer_ota_cb`) fires after 5,000 ms (0x1388 ms @ 0x0102FE66 / 0x01030008)
# without an ff01 write and wipes `first_block_buf` (0x20004F48) + `streaming_mode` (0x20004F78).
# If `0x09` were ever sent after that timer fired, stock skips CRC & header commit and reboots
# into OLD header + NEW body! Keep active-session timeouts & gaps strictly < 3.8 s.
CHIP_OTA_WATCHDOG_S = 5.0
ACTIVE_SESSION_GAP_LIMIT_S = 3.8
DEFAULT_CMD_TIMEOUT_S = 2.5
ACTIVE_TRANSPORT_TIMEOUT_S = 3.5

EXPECTED_IMAGE_SIZE_FIELD = 0x69000
EXPECTED_MARKER = 0x33333333
EXPECTED_CHECK_WORD = 0x51525251
CHECK_WORD_OFFSET = 0x58
FW_VERSION_OFFSET = 0x18

STOCK_SIZE = 0x52A0C
STOCK_CRC = 0xE49531FE
# The official 1.00.15 file. Compared by hash because the vendor CRC misses most byte changes.
STOCK_SHA256 = "39fdc8b3edd8a24445b90a910e5d44062ffb4ec1231ae8274d848a01ce8e1234"
PATCH2_HOOK_SITE_OFF = 0x02D3CE
PATCH2_BOOTGUARD_E3_SIGNATURE = bytes([2, 4, 0x7F, 0xE8, 0x03])
PATCH2_LEGACY_E3_SIGNATURE = bytes([2, 2, 0x07, 0xE8, 0x03])

# --- Freqchip / Govee H60B0 fe00 OTA opcodes ---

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
    """Base error for H60B0 BLE OTA operations."""


class ImageValidationError(OtaError):
    """Raised when the firmware image fails pre-flight validation."""


class OtaSafetyError(OtaError):
    """Raised when a live safety interlock disagrees or is violated."""


class DryRunViolation(OtaSafetyError):
    """Raised if any mutating OTA command is attempted while dry_run=True."""


class OtaProtocolError(OtaError):
    """Raised on malformed, unexpected, or error OTA replies or handshake failure."""


class OtaVerificationError(OtaError):
    """Raised when pre-reboot flash read-back mismatches the image."""


# --- Govee AES-128-ECB + RC4 BLE codec (verified @ 0x01004E50 / 0x01004EC8 / 0x01004F14) ---


def xor_checksum(data: bytes) -> int:
    acc = 0
    for b in data:
        acc ^= b
    return acc


def build_handshake_frame(subcmd: int, filler: bytes | None = None) -> bytes:
    """Build a 20-byte Govee ``E7 01`` or ``E7 02`` handshake frame."""
    if subcmd not in (0x01, 0x02):
        raise ValueError(f"Handshake subcommand must be 0x01 or 0x02, got 0x{subcmd:02X}")
    body = secrets.token_bytes(17) if filler is None else bytes(filler)
    if len(body) != 17:
        raise ValueError(f"Handshake filler must be 17 bytes, got {len(body)}")
    prefix = bytes([0xE7, subcmd]) + body
    return prefix + bytes([xor_checksum(prefix)])


def _rc4_xor(key: bytes, data: bytes) -> bytes:
    """RC4 with a fresh S-box copy per call (matches ``0x01004DD4``)."""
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


# --- Pure-Python AES-128-ECB fallback (used only when neither cryptography nor pycryptodome is installed) ---

_AES_SBOX = (
    0x63,0x7C,0x77,0x7B,0xF2,0x6B,0x6F,0xC5,0x30,0x01,0x67,0x2B,0xFE,0xD7,0xAB,0x76,
    0xCA,0x82,0xC9,0x7D,0xFA,0x59,0x47,0xF0,0xAD,0xD4,0xA2,0xAF,0x9C,0xA4,0x72,0xC0,
    0xB7,0xFD,0x93,0x26,0x36,0x3F,0xF7,0xCC,0x34,0xA5,0xE5,0xF1,0x71,0xD8,0x31,0x15,
    0x04,0xC7,0x23,0xC3,0x18,0x96,0x05,0x9A,0x07,0x12,0x80,0xE2,0xEB,0x27,0xB2,0x75,
    0x09,0x83,0x2C,0x1A,0x1B,0x6E,0x5A,0xA0,0x52,0x3B,0xD6,0xB3,0x29,0xE3,0x2F,0x84,
    0x53,0xD1,0x00,0xED,0x20,0xFC,0xB1,0x5B,0x6A,0xCB,0xBE,0x39,0x4A,0x4C,0x58,0xCF,
    0xD0,0xEF,0xAA,0xFB,0x43,0x4D,0x33,0x85,0x45,0xF9,0x02,0x7F,0x50,0x3C,0x9F,0xA8,
    0x51,0xA3,0x40,0x8F,0x92,0x9D,0x38,0xF5,0xBC,0xB6,0xDA,0x21,0x10,0xFF,0xF3,0xD2,
    0xCD,0x0C,0x13,0xEC,0x5F,0x97,0x44,0x17,0xC4,0xA7,0x7E,0x3D,0x64,0x5D,0x19,0x73,
    0x60,0x81,0x4F,0xDC,0x22,0x2A,0x90,0x88,0x46,0xEE,0xB8,0x14,0xDE,0x5E,0x0B,0xDB,
    0xE0,0x32,0x3A,0x0A,0x49,0x06,0x24,0x5C,0xC2,0xD3,0xAC,0x62,0x91,0x95,0xE4,0x79,
    0xE7,0xC8,0x37,0x6D,0x8D,0xD5,0x4E,0xA9,0x6C,0x56,0xF4,0xEA,0x65,0x7A,0xAE,0x08,
    0xBA,0x78,0x25,0x2E,0x1C,0xA6,0xB4,0xC6,0xE8,0xDD,0x74,0x1F,0x4B,0xBD,0x8B,0x8A,
    0x70,0x3E,0xB5,0x66,0x48,0x03,0xF6,0x0E,0x61,0x35,0x57,0xB9,0x86,0xC1,0x1D,0x9E,
    0xE1,0xF8,0x98,0x11,0x69,0xD9,0x8E,0x94,0x9B,0x1E,0x87,0xE9,0xCE,0x55,0x28,0xDF,
    0x8C,0xA1,0x89,0x0D,0xBF,0xE6,0x42,0x68,0x41,0x99,0x2D,0x0F,0xB0,0x54,0xBB,0x16,
)
_AES_INV_SBOX = tuple(_AES_SBOX.index(i) for i in range(256))
_AES_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _xtime(a: int) -> int:
    return ((a << 1) ^ 0x1B) & 0xFF if (a & 0x80) else (a << 1)


def _gf_mul(a: int, b: int) -> int:
    r = 0
    for _ in range(8):
        if b & 1:
            r ^= a
        a = _xtime(a)
        b >>= 1
    return r


def _aes128_expand_key(key: bytes) -> list[list[int]]:
    rk = [list(key[i : i + 4]) for i in range(0, 16, 4)]
    for r in range(10):
        t = rk[-1][1:] + rk[-1][:1]
        t = [_AES_SBOX[b] for b in t]
        t[0] ^= _AES_RCON[r]
        rk.append([rk[-4][i] ^ t[i] for i in range(4)])
        for _ in range(3):
            rk.append([rk[-4][i] ^ rk[-1][i] for i in range(4)])
    return [[b for w in rk[4 * i : 4 * i + 4] for b in w] for i in range(11)]


def _aes128_ecb_pure(rks: list[list[int]], data: bytes, encrypt: bool) -> bytes:
    sbox = _AES_SBOX
    inv_sbox = _AES_INV_SBOX
    out = bytearray(len(data))
    for off in range(0, len(data), 16):
        s = list(data[off : off + 16])
        if encrypt:
            rk0 = rks[0]
            s = [s[i] ^ rk0[i] for i in range(16)]
            for rnd in range(1, 11):
                s = [
                    sbox[s[0]], sbox[s[5]], sbox[s[10]], sbox[s[15]],
                    sbox[s[4]], sbox[s[9]], sbox[s[14]], sbox[s[3]],
                    sbox[s[8]], sbox[s[13]], sbox[s[2]], sbox[s[7]],
                    sbox[s[12]], sbox[s[1]], sbox[s[6]], sbox[s[11]],
                ]
                if rnd < 10:
                    for c in (0, 4, 8, 12):
                        a0, a1, a2, a3 = s[c], s[c + 1], s[c + 2], s[c + 3]
                        t = a0 ^ a1 ^ a2 ^ a3
                        x0 = a0 ^ a1
                        x1 = a1 ^ a2
                        x2 = a2 ^ a3
                        x3 = a3 ^ a0
                        s[c] = a0 ^ t ^ (((x0 << 1) ^ 0x1B) & 0xFF if x0 & 0x80 else x0 << 1)
                        s[c + 1] = a1 ^ t ^ (((x1 << 1) ^ 0x1B) & 0xFF if x1 & 0x80 else x1 << 1)
                        s[c + 2] = a2 ^ t ^ (((x2 << 1) ^ 0x1B) & 0xFF if x2 & 0x80 else x2 << 1)
                        s[c + 3] = a3 ^ t ^ (((x3 << 1) ^ 0x1B) & 0xFF if x3 & 0x80 else x3 << 1)
                rk = rks[rnd]
                s = [s[i] ^ rk[i] for i in range(16)]
        else:
            rk10 = rks[10]
            s = [s[i] ^ rk10[i] for i in range(16)]
            for rnd in range(9, -1, -1):
                rk = rks[rnd]
                s = [
                    inv_sbox[s[0]] ^ rk[0], inv_sbox[s[13]] ^ rk[1], inv_sbox[s[10]] ^ rk[2], inv_sbox[s[7]] ^ rk[3],
                    inv_sbox[s[4]] ^ rk[4], inv_sbox[s[1]] ^ rk[5], inv_sbox[s[14]] ^ rk[6], inv_sbox[s[11]] ^ rk[7],
                    inv_sbox[s[8]] ^ rk[8], inv_sbox[s[5]] ^ rk[9], inv_sbox[s[2]] ^ rk[10], inv_sbox[s[15]] ^ rk[11],
                    inv_sbox[s[12]] ^ rk[12], inv_sbox[s[9]] ^ rk[13], inv_sbox[s[6]] ^ rk[14], inv_sbox[s[3]] ^ rk[15],
                ]
                if rnd > 0:
                    for c in (0, 4, 8, 12):
                        a0, a1, a2, a3 = s[c], s[c + 1], s[c + 2], s[c + 3]
                        s[c] = _gf_mul(a0, 14) ^ _gf_mul(a1, 11) ^ _gf_mul(a2, 13) ^ _gf_mul(a3, 9)
                        s[c + 1] = _gf_mul(a0, 9) ^ _gf_mul(a1, 14) ^ _gf_mul(a2, 11) ^ _gf_mul(a3, 13)
                        s[c + 2] = _gf_mul(a0, 13) ^ _gf_mul(a1, 9) ^ _gf_mul(a2, 14) ^ _gf_mul(a3, 11)
                        s[c + 3] = _gf_mul(a0, 11) ^ _gf_mul(a1, 13) ^ _gf_mul(a2, 9) ^ _gf_mul(a3, 14)
        out[off : off + 16] = bytes(s)
    return bytes(out)


class GoveeBleCodec:
    """Govee H60B0 BLE codec: AES-128-ECB on full 16-byte blocks, RC4 on trailing bytes.

    Matches ``0x01004EC8`` (encrypt) and ``0x01004F14`` (decrypt) for any packet length
    (1 B, 7 B, 9 B, 20 B, 242 B streaming writes, etc.).
    """

    def __init__(self, key: bytes) -> None:
        if len(key) != 16:
            raise ValueError(f"Govee BLE key must be 16 bytes, got {len(key)}")
        self._key = bytes(key)
        self._pure_rks: list[list[int]] | None = None

    @property
    def key(self) -> bytes:
        return self._key

    def _aes_ecb(self, data: bytes, encrypt: bool) -> bytes:
        if not data:
            return b""
        try:
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

            cipher = Cipher(algorithms.AES(self._key), modes.ECB())
            ctx = cipher.encryptor() if encrypt else cipher.decryptor()
            return ctx.update(data) + ctx.finalize()
        except ImportError:
            try:
                from Crypto.Cipher import AES  # type: ignore[import-not-found]

                cipher = AES.new(self._key, AES.MODE_ECB)
                return cipher.encrypt(data) if encrypt else cipher.decrypt(data)
            except ImportError:
                if self._pure_rks is None:
                    self._pure_rks = _aes128_expand_key(self._key)
                return _aes128_ecb_pure(self._pure_rks, data, encrypt)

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


# --- Checksum & Image Validation ---


PARTIAL_BANK_A_WARNING = (
    "\n!!! Bank A (the factory fallback) may be half written. Run this flash again until it verifies, "
    "before anything else: the boot ROM does not check images, and a BootGuard rollback would start it."
)


def govee_crc(data: bytes) -> int:
    """Exact H60B0 ``jump_table_t`` checksum over ``image[0x100:]``.

    Matches SRAM ``0x2000183C`` / ``tools/controller_sim/sim.py:govee_crc`` bit-for-bit.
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
    """Identify whether ``data`` looks like stock 1.00.15, BootGuard + Patch 2, Patch 2, or custom."""
    if len(data) == STOCK_SIZE and header_crc == STOCK_CRC:
        return "stock 1.00.15"
    if len(data) > STOCK_SIZE and PATCH2_BOOTGUARD_E3_SIGNATURE in data[STOCK_SIZE:]:
        return "BootGuard + Patch 2"
    if len(data) > STOCK_SIZE and PATCH2_LEGACY_E3_SIGNATURE in data[STOCK_SIZE:]:
        return "Patch 2"
    return "custom H60B0 image"


def validate_image(data: bytes) -> ImageInfo:
    """Validate an H60B0 controller image strictly before any BLE interaction."""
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
            f"({MAX_IMAGE_SIZE} B) to stay strictly below BootGuard sector 0x68000/0xD1000"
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


# --- Wire format builders & parsers (verified against 0x0102FF74) ---


def build_cmd_query(opcode: int) -> bytes:
    """Build a 1-byte read-only metadata query (``0x00``, ``0x01``, ``0x02``)."""
    if opcode not in (OP_GET_STORAGE_TYPE, OP_GET_TARGET_BASE, OP_GET_FW_VERSION):
        raise ValueError(f"Unsupported query opcode 0x{opcode:02X}")
    return bytes([opcode])


def build_cmd_erase(erase_len: int, *, include_bootguard_log: bool = False) -> bytes:
    """Build 7-byte ``0x03`` bulk-erase command: ``<BHI(0x03, 7, erase_len)``.

    Strictly rejects ``erase_len > MAX_IMAGE_SIZE`` so ``0x68000`` / ``0xD1000``
    (BootGuard log) and ``0xD2000+`` (settings/calibration) can never be erased. Only the
    explicit recovery mode (``include_bootguard_log=True``, whole inactive Bank B) may go up
    to ``BANK_SIZE`` (``0x69000``), which still ends at ``0xD1FFF`` and never reaches ``0xD2000``.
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
    """Build one plaintext Govee streaming packet: ``<H(packet_idx) + payload``.

    Caller encrypts with the active session ``GoveeBleCodec`` before writing to ``ff01``.
    """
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
    """Parse decrypted ``ff02`` notification: ``result:u8, opcode:u8, body_len:u16le, body``."""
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

    - Target Bank B (``storage_base == 0x69000``, Bank A running, remap OFF):
      direct ``0x69000``.
    - Target Bank A (``storage_base == 0x00000``, Bank B running, remap ON):
      ``0x100000`` 1 MiB flash-wrap alias so reads bypass the ``0x01000000..0x01068FFF``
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


# --- Transport abstraction & Encrypted H60B0 OTA Session ---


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
    ctrl_write: int
    ctrl_notify: int
    ctrl_notify_cccd: int | None = None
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


class ControllerOtaH60B0Session:
    """Drives encrypted H60B0 ``E7 01/02`` handshake, ``fe00`` probe, safety interlocks,
    erase, encrypted stream, read-back verify, and ``0x09`` reboot."""

    def __init__(
        self,
        transport: RawBleTransport,
        handles: GattHandles,
        *,
        bootstrap_key: bytes = DEFAULT_BOOTSTRAP_KEY,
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
        self._codec = GoveeBleCodec(bootstrap_key)
        self._handshake_complete = False
        self.dry_run = dry_run
        self.cmd_timeout = cmd_timeout
        self.erase_timeout = erase_timeout
        self.retries = max(1, retries)
        self._disconnected_event = disconnected_event
        self._clock = clock
        self._last_ff01_mono: float | None = None
        self._ota_session_active: bool = False
        self._ctrl_queue: asyncio.Queue[bytes] = asyncio.Queue()
        self._ota_queue: asyncio.Queue[bytes] = asyncio.Queue()

    @property
    def handshake_complete(self) -> bool:
        return self._handshake_complete

    def on_ctrl_notify(self, data: bytes) -> None:
        self._ctrl_queue.put_nowait(bytes(data))

    def on_ota_notify(self, data: bytes) -> None:
        self._ota_queue.put_nowait(bytes(data))

    @staticmethod
    def _drain_queue(queue: asyncio.Queue[bytes]) -> None:
        while not queue.empty():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    def _require_flash_enabled(self, action: str) -> None:
        if self.dry_run:
            raise DryRunViolation(f"Blocked mutating OTA action '{action}' in --dry-run mode")

    def _require_handshake(self, action: str) -> None:
        if not self._handshake_complete:
            raise OtaProtocolError(
                f"Cannot execute '{action}' before E7 01 / E7 02 session handshake completes"
            )

    def _assert_connected(self, desc: str) -> None:
        if self._disconnected_event is not None and self._disconnected_event.is_set():
            raise OtaProtocolError(f"BLE link disconnected ({desc})")

    def _assert_watchdog_fresh(self, action: str) -> None:
        """Abort before any active-OTA write/0x09 if >= 3.8 s elapsed since last ff01 write.

        Protects against stock firmware's 5,000 ms ``os_timer_ota_cb`` (``0x0102FEF0``)
        wiping ``first_block_buf`` (``0x20004F48``), which would otherwise make ``0x09``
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

    async def set_ctrl_notify_cccd(self, enable: bool) -> None:
        if self._handles.ctrl_notify_cccd is not None:
            value = b"\x01\x00" if enable else b"\x00\x00"
            await self._transport.write_descriptor(self._handles.ctrl_notify_cccd, value)

    async def set_ota_notify_cccd(self, enable: bool) -> None:
        if self._handles.ota_notify_cccd is not None:
            value = b"\x01\x00" if enable else b"\x00\x00"
            await self._transport.write_descriptor(self._handles.ota_notify_cccd, value)

    async def _wait_queue(
        self, queue: asyncio.Queue[bytes], timeout: float, desc: str
    ) -> bytes:
        self._assert_connected(f"waiting for {desc}")
        if self._disconnected_event is None:
            return await asyncio.wait_for(queue.get(), timeout=timeout)
        get_task = asyncio.create_task(queue.get())
        disc_task = asyncio.create_task(self._disconnected_event.wait())
        done, pending = await asyncio.wait(
            {get_task, disc_task},
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if not done:
            raise TimeoutError(f"Timed out waiting for BLE notify ({desc})")
        if disc_task in done and get_task not in done:
            raise OtaProtocolError(f"BLE link disconnected while waiting for {desc}")
        return get_task.result()

    async def perform_handshake(self) -> None:
        """Run ``E7 01`` / ``E7 02`` handshake on ``2b11``/``2b10`` and switch to session key.

        Never returns or logs the raw session key material.
        """
        self._assert_connected("before E7 handshake")
        self._drain_queue(self._ctrl_queue)

        # Step 1: E7 01 encrypted with bootstrap key -> chip replies E7 01 <16-byte session key> ...
        frame1 = build_handshake_frame(0x01)
        await self._transport.write_char(
            self._handles.ctrl_write, self._codec.encrypt(frame1), response=False
        )
        raw1 = await self._wait_queue(self._ctrl_queue, self.cmd_timeout, "E7 01 reply")
        dec1 = self._codec.decrypt(raw1)
        if len(dec1) != 20 or dec1[:2] != b"\xe7\x01" or xor_checksum(dec1[:19]) != dec1[19]:
            raise OtaProtocolError("Invalid E7 01 handshake reply (bad prefix or XOR checksum)")
        session_key = dec1[2:18]

        # Step 2: E7 02 encrypted with bootstrap key -> chip replies E7 02 and switches to session key
        frame2 = build_handshake_frame(0x02)
        await self._transport.write_char(
            self._handles.ctrl_write, self._codec.encrypt(frame2), response=False
        )
        raw2 = await self._wait_queue(self._ctrl_queue, self.cmd_timeout, "E7 02 reply")
        dec2 = self._codec.decrypt(raw2)
        if len(dec2) != 20 or dec2[:2] != b"\xe7\x02" or xor_checksum(dec2[:19]) != dec2[19]:
            raise OtaProtocolError("Invalid E7 02 handshake reply (bad prefix or XOR checksum)")

        self._codec = GoveeBleCodec(session_key)
        self._handshake_complete = True

    async def _write_ff01(self, plaintext: bytes, *, action: str = "ff01 write") -> None:
        self._require_handshake(action)
        self._assert_connected(action)
        self._assert_watchdog_fresh(action)
        wire = self._codec.encrypt(plaintext)
        await self._transport.write_char(self._handles.ota_write, wire, response=False)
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
            raw = await self._wait_queue(self._ota_queue, rem, desc)
            dec = self._codec.decrypt(raw)
            result, op, body = parse_ota_notify(dec)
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
        self._drain_queue(self._ota_queue)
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
        """Read ``length`` bytes from flash via encrypted ``0x06`` + raw ``ff00`` bulk read.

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
                    # ff00 bulk read is ALWAYS raw unencrypted bytes (0x0102FF40)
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
        """Run read-only live probe (``0x00``, ``0x01``, ``0x02``, optional ``0x06`` on 0xD1000)."""
        storage_type = await self.query_storage_type()
        storage_base = await self.query_storage_base()
        fw_ver = await self.query_fw_version()
        target_bank, running_bank = storage_base_to_banks(storage_base)
        read_back_base = read_base_for_target_bank(storage_base)

        bg_erased: bool | None = None
        bg_non_ff = 0
        bg_first_off: int | None = None
        if check_bootguard_sector:
            # Physical 0xD1000..0xD1FFF lies outside the 0x00000..0x68FFF remap window,
            # so 0x06 reads physical 0xD1000 directly regardless of active bank.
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
                    f"Physical BootGuard log sector 0xD1000..0xD1FFF is NOT erased "
                    f"({probe.bootguard_non_ff_count} non-0xFF bytes, first at "
                    f"+{probe.bootguard_first_non_ff_offset:#x}). Aborting before erase."
                )

    async def erase_target_bank(
        self, image_info: ImageInfo, storage_base: int, *, include_bootguard_log: bool = False
    ) -> int:
        """Send encrypted ``0x03`` to erase exactly the sectors needed for ``image_info.size``.

        ``include_bootguard_log=True`` (recovery after a BootGuard rollback only) erases the
        whole target bank so the stale boot log at ``storage_base + 0x68000`` is cleared too.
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
        """Send encrypted ``0x04`` to enter Govee streaming mode and arm the 5 s watchdog guard."""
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
        """Stream ``image`` in encrypted Govee ``packet_idx`` packets with windowed ``ff02`` ACKs.

        Streaming windows are NEVER retried on timeout or disconnect: if the chip dropped
        out of streaming mode (e.g. via ``OTA_ADDR_ERROR`` or the 5 s watchdog), re-sending
        streaming packets in command mode could interpret ``pkt_idx & 0xFF == 0x09`` as a
        finish/reboot command. Aborting cleanly before ``0x09`` leaves the old 256-byte
        header untouched so a fresh run is safe.
        """
        self._require_flash_enabled("stream write")
        schedule = build_stream_schedule(image, chunk_size)
        total_bytes = len(image)
        t0 = self._clock()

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

            self._drain_queue(self._ota_queue)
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
        """Send encrypted ``0x09`` to trigger on-chip CRC check, header commit, and 100 ms reboot.

        Strictly refuses to send ``0x09`` if ``>= 3.8 s`` elapsed since the last ``ff01``
        write (guarding against the chip's 5.0 s ``os_timer_ota_cb`` wiping ``first_block_buf``).

        Returns True if the ``00 09 00 00`` success notification was received, or False
        if the BLE link closed AFTER ``0x09`` was transmitted (chip already rebooted).
        Raises ``OtaProtocolError`` if the chip reports a non-zero result (e.g. CRC fail).
        """
        self._require_flash_enabled("0x09 finish/reboot")
        self._assert_connected("before 0x09")
        self._assert_watchdog_fresh("0x09 finish/reboot")
        self._drain_queue(self._ota_queue)
        await self._write_ff01(build_cmd_finish_reboot(), action="0x09 finish/reboot")

        try:
            result, _op, body = await self._wait_notify(
                lambda _r, o, _b: o == OP_FINISH_REBOOT,
                self.cmd_timeout,
                "0x09 finish/reboot reply",
            )
        except OtaProtocolError:
            if self._disconnected_event is not None and self._disconnected_event.is_set():
                while not self._ota_queue.empty():
                    raw = self._ota_queue.get_nowait()
                    dec = self._codec.decrypt(raw)
                    res, op, b = parse_ota_notify(dec)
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
        self._require_handshake("flash_image")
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

        # 1. Erase target bank sectors (only ceil(len(image)/4096) sectors; never 0x68000/0xD1000,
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
                    "BootGuard log sector 0xD1000..0xD1FFF is not all 0xFF after erase; not streaming"
                )

        # 2. Enter streaming mode (0x04)
        await self.start_stream(info)

        # 3. Stream encrypted image chunks (1..N-1, final 0xFFF0)
        packets_sent = await self.stream_image(
            image,
            write_chunk_size,
            packet_delay=packet_delay,
            progress_cb=progress_cb,
        )

        # 4. Full 0x06 read-back verification BEFORE 0x09 (uses +0x100000 alias for Bank A!)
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


def load_bootstrap_key(
    *,
    key_hex: str | None = None,
    key_env: str | None = None,
    key_from_image: str | None = None,
) -> bytes:
    """Resolve the 16-byte H60B0 BLE bootstrap key without ever printing or logging it."""
    if key_hex:
        key = bytes.fromhex(key_hex.strip())
        if len(key) != 16:
            raise ValueError(f"--key-hex must decode to 16 bytes, got {len(key)}")
        return key
    if key_env:
        val = os.environ.get(key_env, "").strip()
        if not val:
            raise ValueError(f"Environment variable {key_env} is empty or unset")
        key = bytes.fromhex(val)
        if len(key) != 16:
            raise ValueError(f"{key_env} must decode to 16 bytes, got {len(key)}")
        return key
    if key_from_image:
        path_str, off_str = key_from_image.rsplit(":", 1)
        offset = int(off_str, 0)
        data = Path(path_str).read_bytes()
        key = data[offset : offset + 16]
        if len(key) != 16:
            raise ValueError(f"Could not read 16 key bytes at {offset:#x} from {path_str}")
        return key
    return DEFAULT_BOOTSTRAP_KEY


def load_noise_psk(
    *,
    noise_psk: str | None = None,
    noise_psk_env: str | None = None,
    keys_file: str | None = None,
    proxy_host: str | None = None,
) -> str | None:
    """Resolve ESPHome API noise PSK without ever printing or logging it."""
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
    """Wraps a single aioesphomeapi BLE connection for ControllerOtaH60B0Session."""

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
    """Locate required H60B0 ``1910`` control and ``fe00`` OTA GATT handles by canonical UUID."""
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
    if ctrl_write is None:
        missing.append("2b11 (Govee ctrl write)")
    if ctrl_notify is None:
        missing.append("2b10 (Govee ctrl notify)")
    if missing:
        raise OtaProtocolError("Missing required H60B0 GATT characteristics: " + ", ".join(missing))

    assert (
        ota_write is not None
        and ota_notify is not None
        and ota_read is not None
        and ctrl_write is not None
        and ctrl_notify is not None
    )
    return GattHandles(
        ota_write=ota_write,
        ota_notify=ota_notify,
        ota_notify_cccd=ota_notify_cccd,
        ota_read=ota_read,
        ctrl_write=ctrl_write,
        ctrl_notify=ctrl_notify,
        ctrl_notify_cccd=ctrl_notify_cccd,
        ota_version=ota_version,
    )


def print_image_summary(path: Path, info: ImageInfo) -> None:
    headroom = MAX_IMAGE_SIZE - info.size
    print("=== Pre-flight Image Validation (H60B0): PASS ===")
    print(f"  file:             {path}")
    print(f"  kind:             {info.kind}")
    print(f"  size:             {info.size} bytes ({info.size:#x}, {headroom} B headroom before 0x68000)")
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
    bootstrap_key = load_bootstrap_key(
        key_hex=args.key_hex,
        key_env=args.key_env,
        key_from_image=args.key_from_image,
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
    stop_notifiers: list[Callable[[], Any]] = []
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
            f"Discovered H60B0 handles: 2b11=0x{handles.ctrl_write:04X}, "
            f"2b10=0x{handles.ctrl_notify:04X}, ff01=0x{handles.ota_write:04X}, "
            f"ff02=0x{handles.ota_notify:04X}, ff00=0x{handles.ota_read:04X}"
        )

        # Keep transport timeout strictly <= 3.5 s during active OTA so no single BLE call
        # can silently outlive stock firmware's 5.0 s os_timer_ota_cb watchdog.
        transport_timeout = min(ACTIVE_TRANSPORT_TIMEOUT_S, max(1.0, args.cmd_timeout + 0.5))
        transport = EspHomeBleTransport(client, addr_int, timeout=transport_timeout)
        session = ControllerOtaH60B0Session(
            transport,
            handles,
            bootstrap_key=bootstrap_key,
            dry_run=dry_run,
            cmd_timeout=args.cmd_timeout,
            erase_timeout=args.erase_timeout,
            retries=args.retries,
            disconnected_event=disconnected_event,
        )

        # Subscribe to 2b10 and complete E7 01 / E7 02 encrypted session handshake
        stop_ctrl, _ = await client.bluetooth_gatt_start_notify(
            addr_int,
            handles.ctrl_notify,
            lambda _h, data: session.on_ctrl_notify(bytes(data)),
        )
        stop_notifiers.append(stop_ctrl)
        await session.set_ctrl_notify_cccd(True)
        await session.perform_handshake()
        print("Govee E7 01 / E7 02 encrypted session handshake complete.")

        # Subscribe to ff02 OTA notifications
        stop_ota, _ = await client.bluetooth_gatt_start_notify(
            addr_int,
            handles.ota_notify,
            lambda _h, data: session.on_ota_notify(bytes(data)),
        )
        stop_notifiers.append(stop_ota)
        await session.set_ota_notify_cccd(True)

        write_chunk = choose_write_chunk_size(negotiated_mtu, args.write_chunk_size)
        read_chunk = choose_read_chunk_size(negotiated_mtu, args.read_chunk_size)

        probe = await session.probe(
            check_bootguard_sector=args.check_bootguard_sector,
            read_chunk_size=read_chunk,
        )
        print("\n=== Live Chip Probe (H60B0) ===")
        print(f"  storage_type (0x00):   0x{probe.storage_type:02X}")
        print(
            f"  storage_base (0x01):   {probe.storage_base:#010x} "
            f"(target Bank {probe.target_bank}, running Bank {probe.running_bank})"
        )
        print(f"  running_version (0x02): {probe.running_version}")
        print(f"  read_back_base (0x06): {probe.read_back_base:#010x}")
        if probe.bootguard_sector_checked:
            print(
                f"  BootGuard 0xD1000:     "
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
                f"  Would stream {info.size} bytes in {n_packets} encrypted packets ({write_chunk} B/pkt), "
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
        print("\n=== OTA FLASH COMPLETE (H60B0) ===")
        print(f"  target bank:            Bank {result.target_bank} ({result.storage_base:#x})")
        print(f"  erased up to:           {result.erased_end_addr:#x}")
        print(f"  streamed:               {result.bytes_written} B ({result.packets_sent} encrypted packets)")
        print(
            f"  pre-reboot verified:    {result.bytes_verified} B at "
            f"{result.read_back_base + HEADER_SIZE:#x} (100% match)"
        )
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
        description="Safety-first encrypted BLE OTA uploader for H60B0 Uplighter controller over ESPHome proxy"
    )
    p.add_argument("--image", required=True, help="Path to H60B0 controller .bin image")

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
        help="Explicitly perform erase, encrypted stream write, 0x06 read-back verify, and 0x09 reboot",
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
    p.add_argument("--mac", default=None, help="Target H60B0 controller Bluetooth MAC address")
    p.add_argument(
        "--address-type",
        type=int,
        choices=(0, 1),
        default=None,
        help="BLE address type (0=public, 1=random); auto-discovered from ads if omitted",
    )

    p.add_argument("--key-hex", default=None, help="Override 16-byte BLE bootstrap key (hex)")
    p.add_argument("--key-env", default=None, help="Env var holding 16-byte BLE bootstrap key (hex)")
    p.add_argument(
        "--key-from-image",
        default=None,
        help="Read 16-byte BLE bootstrap key from PATH:HEX_OFFSET",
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
        help="Verify physical 0xD1000..0xD1FFF (BootGuard log sector) is all 0xFF before flashing",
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
