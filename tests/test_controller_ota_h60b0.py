"""Comprehensive offline tests for encrypted H60B0 BLE OTA uploader (`tools/controller_ota_h60b0.py`).

Covers:
1. Pre-flight image validation (real stock H60B0 1.00.15, real Patch 2 from
   `tools/controller_patch.py`, bad CRC, oversized > 0x68000, bad jump_table_t fields).
2. Encrypted protocol (E7 01 / E7 02 AES-128-ECB + RC4 handshake with `"MakingLifeSmarte"`,
   every `ff01` write + streaming packet encrypted, every `ff02` notify encrypted,
   `ff00` bulk reads raw) & safety interlocks (`--dry-run` sends zero mutating ops,
   version/bank mismatch aborts before erase, dirty BootGuard sector `0xD1000..0xD1FFF`
   aborts before erase, read-back mismatch aborts BEFORE `0x09`, Bank B remap uses
   `+0x100000` 1 MiB wrap read alias for Bank A and direct `0x69000` for Bank B,
   5 s `os_timer_ota_cb` watchdog guard, zero streaming retries, immediate disconnect abort).
3. End-to-end Unicorn verification executing the REAL ARM Thumb-2 code of H60B0 SW 1.00.15:
   - Real BLE crypto (`0x01004E50` key setup, `0x01004EC8` encrypt, `0x01004F14` decrypt)
   - Real `app_otas_recv_data` (`0x0102FF74`), `app_otas_send_data` (`0x01030648`),
     `app_otas_read_data` (`0x0102FF40`), and SRAM flash/CRC helpers (`0x20001800`,
     `0x20001868`, `0x20001D18`)
   - Real 128 KiB H60B0 mask ROM (`firmware/H60B0_controller_rom_2026-12-15.bin`) +
     real 1 MiB live flash dump (`firmware/H60B0_controller_flash_full_2026-12-15.bin`)
   - Verifies Bank A (`v2`) -> Bank B (`v3`) flash, read-back, `RomBoot` Bank B selection,
     Bank B (`v3`) -> Bank A (`v4`) via `+0x100000` wrap alias, and 5 s watchdog / lost-ACK
     abort with zero `0x09`!

100% offline — never touches any real lamp, Bluetooth proxy, or network device.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import struct
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import controller_ota_h60b0 as ota  # noqa: E402

H60B0_STOCK_PATH = ROOT / "captures/h60b0-ble-ota-2026-12-14/GoveeHomeHard_H60B0_3.05.01_1.00.15"
H60B0_ROM_PATH = ROOT / "firmware/H60B0_controller_rom_2026-12-15.bin"
H60B0_FLASH_PATH = ROOT / "firmware/H60B0_controller_flash_full_2026-12-15.bin"

HANDLES = ota.GattHandles(
    ota_write=0x0024,
    ota_notify=0x0021,
    ota_notify_cccd=0x0022,
    ota_read=0x0026,
    ctrl_write=0x0015,
    ctrl_notify=0x0012,
    ctrl_notify_cccd=0x0013,
    ota_version=0x001F,
)


def make_synthetic_image(
    size: int = 0x2400,
    *,
    fw_ver: int = 0,
    image_size_field: int = ota.EXPECTED_IMAGE_SIZE_FIELD,
    marker: int = ota.EXPECTED_MARKER,
    check_word: int = ota.EXPECTED_CHECK_WORD,
    corrupt_crc: bool = False,
) -> bytes:
    """Build a valid (or deliberately broken) synthetic H60B0 image."""
    assert size >= ota.HEADER_SIZE
    buf = bytearray(size)
    for i in range(ota.HEADER_SIZE, size):
        buf[i] = (i * 41 + (i >> 8) * 17 + 0xA5) & 0xFF
    struct.pack_into("<I", buf, 0x04, image_size_field)
    struct.pack_into("<I", buf, 0x08, marker)
    struct.pack_into("<I", buf, ota.FW_VERSION_OFFSET, fw_ver)
    struct.pack_into("<I", buf, ota.CHECK_WORD_OFFSET, check_word)
    crc = ota.govee_crc(bytes(buf[ota.HEADER_SIZE :]))
    if corrupt_crc:
        crc ^= 0x00000001
    struct.pack_into("<I", buf, 0x00, crc)
    return bytes(buf)


# ==============================================================================
# High-fidelity software fake of encrypted H60B0 OTA + E7 01/02 handshake
# ==============================================================================


class FakeClock:
    """Deterministic monotonic clock for testing the 5,000 ms chip OTA watchdog."""

    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, delta: float) -> None:
        self.now += delta


class FakeH60B0OtaChip:
    """Software model of H60B0 SW 1.00.15 encrypted ``fe00`` OTA + 1 MiB NOR flash with Bank B remap.

    Models:
      - ``E7 01`` / ``E7 02`` handshake on ``2b11``/``2b10`` with bootstrap key -> session key
      - AES-128-ECB + RC4 encryption on EVERY ``ff01`` write (commands & streaming packets)
        and EVERY ``ff02`` notification, plus raw unencrypted ``ff00`` reads
      - Stock 5,000 ms ``os_timer_ota_cb`` (``0x0102FEF0``) watchdog
    """

    def __init__(
        self,
        *,
        running_bank: str = "A",
        running_version: int = 2,
        bootstrap_key: bytes = ota.DEFAULT_BOOTSTRAP_KEY,
        session_key: bytes = b"H60B0SessionKey!",
        bootguard_dirty: bool = False,
        corrupt_after_stream_offset: int | None = None,
        drop_ack_once_at_idx: int | None = None,
        drop_stream_packet_idx: int | None = None,
        drop_06_reply_at_addr: int | None = None,
        stall_on_read_addr: int | None = None,
        stall_delta_s: float = 0.0,
        disconnect_on_09_before_reply: bool = False,
        force_09_crc_fail: bool = False,
        bad_e7_reply: bool = False,
        clock: FakeClock | None = None,
    ) -> None:
        assert running_bank in ("A", "B")
        self.running_bank = running_bank
        self.running_version = running_version
        self.bootstrap_codec = ota.GoveeBleCodec(bootstrap_key)
        self.session_key = bytes(session_key)
        self.active_codec = self.bootstrap_codec
        self.handshake_stage = 1  # 1=await E7 01, 2=await E7 02, 3=authenticated
        self.bad_e7_reply = bad_e7_reply

        self.flash = bytearray(b"\xFF" * ota.FLASH_SIZE)

        # Populate running bank header with running_version
        run_base = ota.BANK_A_BASE if running_bank == "A" else ota.BANK_B_BASE
        struct.pack_into("<I", self.flash, run_base + 0x04, ota.BANK_SIZE)
        struct.pack_into("<I", self.flash, run_base + 0x08, ota.EXPECTED_MARKER)
        struct.pack_into("<I", self.flash, run_base + ota.FW_VERSION_OFFSET, running_version)
        struct.pack_into("<I", self.flash, run_base + ota.CHECK_WORD_OFFSET, ota.EXPECTED_CHECK_WORD)

        # Populate inactive bank with sentinel header to verify 0x03 preserves it until 0x09
        tgt_base = self.storage_base
        self.flash[tgt_base : tgt_base + ota.HEADER_SIZE] = b"\xAA" * ota.HEADER_SIZE

        # Sentinel bytes in settings/calibration regions 0xD2000+ and 0xFF000+
        self.flash[0xD2000:0xD2100] = b"\x5C" * 0x100
        self.flash[0xFF000:0xFF020] = b"FREQ" + b"\x33" * 28
        if bootguard_dirty:
            self.flash[ota.BOOTGUARD_LOG_PHYS] = 0xFE

        self.corrupt_after_stream_offset = corrupt_after_stream_offset
        self.drop_ack_once_at_idx = drop_ack_once_at_idx
        self._dropped_once = False
        self.drop_stream_packet_idx = drop_stream_packet_idx
        self._dropped_stream_pkt = False
        self.drop_06_reply_at_addr = drop_06_reply_at_addr
        self.stall_on_read_addr = stall_on_read_addr
        self.stall_delta_s = stall_delta_s
        self.disconnect_on_09_before_reply = disconnect_on_09_before_reply
        self.force_09_crc_fail = force_09_crc_fail
        self.clock = clock if clock is not None else FakeClock()
        self.last_ff01_time: float | None = None
        self.watchdog_expired_count = 0

        # Protocol state matching 0x0102FF74
        self.streaming_mode = False
        self.ota_total_len = 0
        self.write_cursor = 0
        self.last_packet_idx = 0
        self.buf_512 = bytearray()
        self.first_block_buf: bytearray | None = None
        self.pending_read: tuple[int, int] | None = None

        # Telemetry
        self.wire_ff01_seen: list[bytes] = []
        self.plaintext_ff01_seen: list[bytes] = []
        self.opcodes_seen: list[int] = []
        self.stream_pkt_indices_seen: list[int] = []
        self.erased_ranges: list[tuple[int, int]] = []
        self.read_addrs: list[int] = []
        self.reboot_scheduled = False

        self.session: ota.ControllerOtaH60B0Session | None = None
        self.disconnected_event = asyncio.Event()

    def _check_chip_watchdog(self) -> None:
        if self.last_ff01_time is not None:
            if (self.clock() - self.last_ff01_time) >= ota.CHIP_OTA_WATCHDOG_S:
                self.watchdog_expired_count += 1
                self.streaming_mode = False
                self.last_packet_idx = 0
                self.buf_512.clear()
                self.first_block_buf = None
                self.pending_read = None

    @property
    def storage_base(self) -> int:
        return ota.BANK_B_BASE if self.running_bank == "A" else ota.BANK_A_BASE

    def _xip_read(self, addr: int, length: int) -> bytes:
        out = bytearray(length)
        for i in range(length):
            a = addr + i
            if self.running_bank == "B" and a < ota.BANK_SIZE:
                phys = a + ota.BANK_SIZE  # Hardware SYSCTRL remap!
            else:
                phys = a & (ota.FLASH_SIZE - 1)  # 1 MiB SPI flash wrap (+0x100000 -> Bank A)
            out[i] = self.flash[phys]
        return bytes(out)

    def _nor_write(self, phys: int, data: bytes) -> None:
        for i, b in enumerate(data):
            self.flash[phys + i] &= b

    def _emit_ctrl_notify(self, plaintext: bytes) -> None:
        assert self.session is not None
        self.session.on_ctrl_notify(self.active_codec.encrypt(plaintext))

    def _emit_ota_notify(self, result: int, opcode: int, body: bytes = b"") -> None:
        assert self.session is not None
        frame = struct.pack("<BBH", result, opcode, len(body)) + body
        self.session.on_ota_notify(self.active_codec.encrypt(frame))

    async def write_descriptor(self, handle: int, data: bytes) -> None:
        assert handle in (HANDLES.ota_notify_cccd, HANDLES.ctrl_notify_cccd)
        assert data in (b"\x01\x00", b"\x00\x00")

    async def read_char(self, handle: int) -> bytes:
        assert handle == HANDLES.ota_read
        assert self.pending_read is not None
        addr, length = self.pending_read
        self.pending_read = None
        if self.stall_on_read_addr is not None and addr == self.stall_on_read_addr:
            self.clock.advance(self.stall_delta_s)
            self._check_chip_watchdog()
        # ff00 is ALWAYS raw unencrypted bytes!
        return self._xip_read(addr, length)

    async def write_char(self, handle: int, data: bytes, response: bool) -> None:
        assert response is False
        if handle == HANDLES.ctrl_write:
            self._handle_ctrl_write(data)
            return
        assert handle == HANDLES.ota_write
        assert self.handshake_stage == 3, "ff01 write arrived before E7 01/02 handshake completed!"
        self._check_chip_watchdog()
        self.last_ff01_time = self.clock()
        self.wire_ff01_seen.append(bytes(data))

        # Decrypt EVERY ff01 write in-place (mirrors 0x010305E8)
        plain = self.active_codec.decrypt(bytes(data))
        self.plaintext_ff01_seen.append(plain)

        if self.streaming_mode:
            self._handle_stream_packet(plain)
            return

        op = plain[0]
        self.opcodes_seen.append(op)
        if op == ota.OP_GET_STORAGE_TYPE:
            self._emit_ota_notify(0, op, bytes([0x11]))
        elif op == ota.OP_GET_TARGET_BASE:
            self.first_block_buf = None
            self._emit_ota_notify(0, op, struct.pack("<I", self.storage_base))
        elif op == ota.OP_GET_FW_VERSION:
            self._emit_ota_notify(0, op, struct.pack("<I", self.running_version))
        elif op == ota.OP_ERASE_BANK:
            _, _, erase_len = struct.unpack_from("<BHI", plain, 0)
            assert erase_len <= ota.BANK_SIZE
            cur = self.storage_base
            while cur - self.storage_base < erase_len:
                if cur == self.storage_base:
                    self.flash[cur + 0x100 : cur + 0x1000] = b"\xFF" * 0xF00
                    self.erased_ranges.append((cur + 0x100, cur + 0x1000))
                else:
                    self.flash[cur : cur + 0x1000] = b"\xFF" * 0x1000
                    self.erased_ranges.append((cur, cur + 0x1000))
                cur += 0x1000
            self._emit_ota_notify(0, op, struct.pack("<I", cur))
        elif op == ota.OP_START_STREAM:
            _, _, total_len = struct.unpack_from("<BHI", plain, 0)
            assert total_len <= ota.BANK_SIZE
            self.streaming_mode = True
            self.ota_total_len = total_len
            self.write_cursor = self.storage_base
            self.last_packet_idx = 0
            self.buf_512.clear()
            self.first_block_buf = None
            self._emit_ota_notify(0, op, b"")
        elif op == ota.OP_READ_FLASH:
            _, _, addr, length = struct.unpack_from("<BHIH", plain, 0)
            self.read_addrs.append(addr)
            if self.drop_06_reply_at_addr is not None and addr == self.drop_06_reply_at_addr:
                return
            if length <= ota.INLINE_READ_MAX:
                body = struct.pack("<IH", addr, length) + self._xip_read(addr, length)
            else:
                self.pending_read = (addr, length)
                body = struct.pack("<IH", addr, length)
            self._emit_ota_notify(0, op, body)
        elif op == ota.OP_FINISH_REBOOT:
            if self.first_block_buf is not None:
                expected_crc = struct.unpack_from("<I", self.first_block_buf, 0)[0]
                body_bytes = bytes(
                    self.flash[
                        self.storage_base + ota.HEADER_SIZE : self.storage_base + self.ota_total_len
                    ]
                )
                calc_crc = ota.govee_crc(body_bytes)
                if self.force_09_crc_fail or calc_crc != expected_crc:
                    self._emit_ota_notify(1, op, b"")
                    return
                self.flash[self.storage_base : self.storage_base + 0x100] = b"\xFF" * 0x100
                self._nor_write(self.storage_base, bytes(self.first_block_buf[:0x100]))
                self.first_block_buf = None
            self.reboot_scheduled = True
            if self.disconnect_on_09_before_reply:
                self.disconnected_event.set()
            else:
                self._emit_ota_notify(0, op, b"")
        else:
            self._emit_ota_notify(2, op, b"")

    def _handle_ctrl_write(self, data: bytes) -> None:
        dec = self.active_codec.decrypt(bytes(data))
        assert len(dec) == 20 and ota.xor_checksum(dec[:19]) == dec[19]
        if self.handshake_stage == 1 and dec[:2] == b"\xe7\x01":
            if self.bad_e7_reply:
                self._emit_ctrl_notify(b"\x00" * 20)
                return
            prefix = b"\xe7\x01" + self.session_key + b"\x00"
            self._emit_ctrl_notify(prefix + bytes([ota.xor_checksum(prefix)]))
            self.handshake_stage = 2
        elif self.handshake_stage == 2 and dec[:2] == b"\xe7\x02":
            prefix = b"\xe7\x02" + bytes(17)
            self._emit_ctrl_notify(prefix + bytes([ota.xor_checksum(prefix)]))
            self.active_codec = ota.GoveeBleCodec(self.session_key)
            self.handshake_stage = 3
        else:
            raise AssertionError(f"Unexpected ctrl frame in stage {self.handshake_stage}: {dec.hex()}")

    def _flush_512(self, pkt_idx: int, raw_pkt: bytes, is_overflow_last: bool) -> None:
        flush_addr = self.write_cursor
        flush_len = len(self.buf_512)
        if self.write_cursor == self.storage_base:
            if self.first_block_buf is None:
                self.first_block_buf = bytearray(self.buf_512)
                self.write_cursor += flush_len
        else:
            self._nor_write(self.write_cursor, bytes(self.buf_512))
            self.write_cursor += flush_len
            if self.first_block_buf is not None and len(self.first_block_buf) > 0x100:
                old_ver = struct.unpack_from("<I", self.first_block_buf, ota.FW_VERSION_OFFSET)[0]
                if old_ver <= self.running_version:
                    struct.pack_into(
                        "<I", self.first_block_buf, ota.FW_VERSION_OFFSET, self.running_version + 1
                    )
                self._nor_write(self.storage_base + 0x100, bytes(self.first_block_buf[0x100:]))
                del self.first_block_buf[0x100:]

        if is_overflow_last:
            tail = raw_pkt[2:]
            self._nor_write(self.write_cursor, tail)
            self.write_cursor += len(tail)
            self.streaming_mode = False
        else:
            self.buf_512 = bytearray(raw_pkt[2:])

        if not self.streaming_mode and self.corrupt_after_stream_offset is not None:
            phys = self.storage_base + self.corrupt_after_stream_offset
            self.flash[phys] ^= 0xFF

        if self.last_packet_idx % 10 == 0:
            if (
                self.drop_ack_once_at_idx is not None
                and self.last_packet_idx == self.drop_ack_once_at_idx
                and not self._dropped_once
            ):
                self._dropped_once = True
                return
            self._emit_ota_notify(0, ota.OP_WRITE_FLASH_ACK, struct.pack("<IH", flush_addr, flush_len))

    def _handle_stream_packet(self, data: bytes) -> None:
        pkt_idx = struct.unpack_from("<H", data, 0)[0]
        self.stream_pkt_indices_seen.append(pkt_idx)
        if (
            self.drop_stream_packet_idx is not None
            and pkt_idx == self.drop_stream_packet_idx
            and not self._dropped_stream_pkt
        ):
            self._dropped_stream_pkt = True
            return
        if pkt_idx <= self.last_packet_idx:
            return
        if pkt_idx - self.last_packet_idx > 1 and pkt_idx <= 0xFFEF:
            self.streaming_mode = False
            self.last_packet_idx = 0
            self.buf_512.clear()
            self.first_block_buf = None
            self.disconnected_event.set()
            return
        self.last_packet_idx = pkt_idx

        if len(self.buf_512) + len(data) > 0x201:
            self._flush_512(pkt_idx, data, is_overflow_last=(pkt_idx == ota.STREAM_LAST_PACKET_IDX))
            return

        self.buf_512.extend(data[2:])
        if pkt_idx == ota.STREAM_LAST_PACKET_IDX:
            self.streaming_mode = False
            self._flush_512(0, data, is_overflow_last=False)
            return

        if pkt_idx % 10 == 0:
            if (
                self.drop_ack_once_at_idx is not None
                and pkt_idx == self.drop_ack_once_at_idx
                and not self._dropped_once
            ):
                self._dropped_once = True
                return
            self._emit_ota_notify(2, ota.OP_STREAM_WINDOW_ACK, b"")


# ==============================================================================
# 1. Image Validation Tests
# ==============================================================================


class TestImageValidation:
    def test_accepts_real_stock_h60b0_image(self) -> None:
        if not H60B0_STOCK_PATH.exists():
            pytest.skip("stock H60B0 binary not present")
        raw = H60B0_STOCK_PATH.read_bytes()
        info = ota.validate_image(raw)
        assert info.size == ota.STOCK_SIZE
        assert info.header_crc == ota.STOCK_CRC
        assert info.computed_crc == ota.STOCK_CRC
        assert info.image_size_field == 0x69000
        assert info.marker == 0x33333333
        assert info.check_word == 0x51525251
        assert info.sectors_to_erase == 83
        assert info.aligned_erase_len == 0x53000
        assert info.kind == "stock 1.00.15"
        # Verify bootstrap key offset in real stock image
        assert raw[ota.BOOTSTRAP_KEY_IMAGE_OFFSET : ota.BOOTSTRAP_KEY_IMAGE_OFFSET + 16] == ota.DEFAULT_BOOTSTRAP_KEY

    def test_accepts_real_patch2_h60b0_image(self) -> None:
        if not H60B0_STOCK_PATH.exists():
            pytest.skip("stock H60B0 binary not present")
        pytest.importorskip("keystone")
        import controller_patch as patcher

        patched = patcher.patch_image(H60B0_STOCK_PATH.read_bytes())
        info = ota.validate_image(patched)
        assert info.size <= ota.MAX_IMAGE_SIZE
        assert info.aligned_erase_len <= ota.MAX_IMAGE_SIZE
        assert info.header_crc == info.computed_crc
        assert info.kind == "BootGuard + Patch 2"

    def test_accepts_exact_bootguard_boundary_0x68000(self) -> None:
        img = make_synthetic_image(size=0x68000)
        info = ota.validate_image(img)
        assert info.size == 0x68000
        assert info.aligned_erase_len == 0x68000
        assert info.sectors_to_erase == 0x68

    def test_rejects_oversized_above_0x68000(self) -> None:
        img = make_synthetic_image(size=0x68001)
        with pytest.raises(ota.ImageValidationError, match="0x68000"):
            ota.validate_image(img)

    def test_rejects_undersized_image(self) -> None:
        with pytest.raises(ota.ImageValidationError, match="too small"):
            ota.validate_image(b"\x00" * 0x100)
        with pytest.raises(ota.ImageValidationError, match="too small"):
            ota.validate_image(make_synthetic_image(size=0x3FF))
        info = ota.validate_image(make_synthetic_image(size=0x400))
        assert info.size == 0x400

    def test_rejects_bad_crc_and_header_fields(self) -> None:
        with pytest.raises(ota.ImageValidationError, match="govee_crc mismatch"):
            ota.validate_image(make_synthetic_image(size=0x2000, corrupt_crc=True))
        with pytest.raises(ota.ImageValidationError, match="image_size"):
            ota.validate_image(make_synthetic_image(size=0x2000, image_size_field=0x3A000))
        with pytest.raises(ota.ImageValidationError, match="marker"):
            ota.validate_image(make_synthetic_image(size=0x2000, marker=0x44444444))
        with pytest.raises(ota.ImageValidationError, match="check_word"):
            ota.validate_image(make_synthetic_image(size=0x2000, check_word=0x00000000))


# ==============================================================================
# 2. Encrypted Protocol, Safety Interlocks & State Machine Tests
# ==============================================================================


class TestEncryptedProtocolAndInterlocks:
    def test_wire_builders_crypto_and_safety_bounds(self) -> None:
        assert ota.build_cmd_query(0x00) == b"\x00"
        assert ota.build_cmd_query(0x01) == b"\x01"
        assert ota.build_cmd_query(0x02) == b"\x02"
        assert ota.build_cmd_erase(0x52A0C) == struct.pack("<BHI", 0x03, 7, 0x52A0C)
        assert ota.build_cmd_start_stream(0x52A0C) == struct.pack("<BHI", 0x04, 7, 0x52A0C)
        assert ota.build_cmd_read_flash(0x100100, 240) == struct.pack("<BHIH", 0x06, 9, 0x100100, 240)
        assert ota.build_cmd_finish_reboot() == b"\x09"
        assert ota.build_stream_packet(1, b"abcd") == b"\x01\x00abcd"
        assert ota.build_stream_packet(0xFFF0, b"xy") == b"\xf0\xffxy"

        # 0x03 erase MUST refuse any length > 0x68000 (protects 0x68000/0xD1000 & 0xD2000+)
        with pytest.raises(ota.OtaSafetyError):
            ota.build_cmd_erase(0x68001)
        with pytest.raises(ota.OtaSafetyError):
            ota.build_cmd_erase(0x69000)
        with pytest.raises(ota.OtaSafetyError):
            ota.build_cmd_start_stream(0x68001)

        # Codec round-trip across 1 B, 7 B, 9 B, 20 B, 242 B (streaming chunk!)
        codec = ota.GoveeBleCodec(ota.DEFAULT_BOOTSTRAP_KEY)
        for length in (1, 7, 9, 16, 20, 32, 242):
            pt = bytes((i * 19 + 3) & 0xFF for i in range(length))
            ct = codec.encrypt(pt)
            assert len(ct) == length
            assert ct != pt
            assert codec.decrypt(ct) == pt

    def test_read_base_mapping_for_1mib_bank_remap(self) -> None:
        assert ota.read_base_for_target_bank(ota.BANK_B_BASE) == 0x69000
        assert ota.read_base_for_target_bank(ota.BANK_A_BASE) == 0x100000
        with pytest.raises(ota.OtaSafetyError):
            ota.read_base_for_target_bank(0x3A000)

    def test_refuses_ota_commands_before_handshake_and_rejects_bad_handshake(self) -> None:
        async def _run() -> None:
            chip = FakeH60B0OtaChip(running_bank="A", running_version=2)
            sess = ota.ControllerOtaH60B0Session(chip, HANDLES, dry_run=True)
            chip.session = sess
            with pytest.raises(ota.OtaProtocolError, match="handshake"):
                await sess.probe()

            bad_chip = FakeH60B0OtaChip(running_bank="A", running_version=2, bad_e7_reply=True)
            bad_sess = ota.ControllerOtaH60B0Session(bad_chip, HANDLES, dry_run=True)
            bad_chip.session = bad_sess
            with pytest.raises(ota.OtaProtocolError, match="E7 01"):
                await bad_sess.perform_handshake()

        asyncio.run(_run())

    def test_dry_run_sends_zero_mutating_opcodes_and_blocks_calls(self) -> None:
        async def _run() -> None:
            chip = FakeH60B0OtaChip(running_bank="A", running_version=2)
            sess = ota.ControllerOtaH60B0Session(chip, HANDLES, dry_run=True)
            chip.session = sess

            await sess.perform_handshake()
            probe = await sess.probe(check_bootguard_sector=True, read_chunk_size=240)
            assert probe.target_bank == "B"
            assert probe.running_bank == "A"
            assert probe.running_version == 2
            assert probe.bootguard_sector_erased is True
            assert set(chip.opcodes_seen) == {0x00, 0x01, 0x02, 0x06}
            assert chip.erased_ranges == []
            assert not chip.reboot_scheduled

            img = make_synthetic_image(size=0x2400)
            with pytest.raises(ota.DryRunViolation):
                await sess.flash_image(
                    img,
                    probe,
                    write_chunk_size=240,
                    read_chunk_size=240,
                    expect_running_version=2,
                    expect_target_bank="B",
                    packet_delay=0,
                )
            assert not (set(chip.opcodes_seen) & {0x03, 0x04, 0x05, 0x09})
            assert chip.erased_ranges == []

        asyncio.run(_run())

    def test_interlocks_abort_before_erase_on_version_bank_or_bootguard_mismatch(self) -> None:
        async def _run() -> None:
            img = make_synthetic_image(size=0x2400)

            # Wrong running version
            chip1 = FakeH60B0OtaChip(running_bank="A", running_version=2)
            s1 = ota.ControllerOtaH60B0Session(chip1, HANDLES, dry_run=False)
            chip1.session = s1
            await s1.perform_handshake()
            p1 = await s1.probe()
            with pytest.raises(ota.OtaSafetyError, match="firmware_version mismatch"):
                await s1.flash_image(
                    img, p1, write_chunk_size=240, read_chunk_size=240,
                    expect_running_version=9, expect_target_bank="B", packet_delay=0,
                )
            assert chip1.erased_ranges == []

            # Wrong target bank
            with pytest.raises(ota.OtaSafetyError, match="Target bank mismatch"):
                await s1.flash_image(
                    img, p1, write_chunk_size=240, read_chunk_size=240,
                    expect_running_version=2, expect_target_bank="A", packet_delay=0,
                )
            assert chip1.erased_ranges == []

            # Dirty BootGuard sector 0xD1000..0xD1FFF
            chip2 = FakeH60B0OtaChip(running_bank="A", running_version=2, bootguard_dirty=True)
            s2 = ota.ControllerOtaH60B0Session(chip2, HANDLES, dry_run=False)
            chip2.session = s2
            await s2.perform_handshake()
            p2 = await s2.probe(check_bootguard_sector=True, read_chunk_size=240)
            assert p2.bootguard_sector_erased is False
            with pytest.raises(ota.OtaSafetyError, match="0xD1000..0xD1FFF is NOT erased"):
                await s2.flash_image(
                    img, p2, write_chunk_size=240, read_chunk_size=240,
                    expect_running_version=2, expect_target_bank="B",
                    check_bootguard_sector=True, packet_delay=0,
                )
            assert chip2.erased_ranges == []

        asyncio.run(_run())

    def test_readback_mismatch_aborts_before_0x09(self) -> None:
        async def _run() -> None:
            chip = FakeH60B0OtaChip(
                running_bank="A", running_version=2, corrupt_after_stream_offset=0x1234
            )
            sess = ota.ControllerOtaH60B0Session(chip, HANDLES, dry_run=False)
            chip.session = sess
            await sess.perform_handshake()
            probe = await sess.probe()
            img = make_synthetic_image(size=0x2400)

            with pytest.raises(ota.OtaVerificationError, match="0x1234"):
                await sess.flash_image(
                    img, probe, write_chunk_size=240, read_chunk_size=240,
                    expect_running_version=2, expect_target_bank="B", packet_delay=0,
                )
            assert ota.OP_FINISH_REBOOT not in chip.opcodes_seen
            assert not chip.reboot_scheduled
            assert chip.flash[ota.BANK_B_BASE : ota.BANK_B_BASE + 0x100] == b"\xAA" * 0x100

        asyncio.run(_run())

    def test_flash_bank_b_direct_and_bank_a_1mib_wrap_with_encrypted_stream(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _run() -> None:
            # Bank A (v2) -> Bank B (v3)
            chip_b = FakeH60B0OtaChip(running_bank="A", running_version=2)
            sess_b = ota.ControllerOtaH60B0Session(chip_b, HANDLES, dry_run=False)
            chip_b.session = sess_b
            await sess_b.perform_handshake()
            probe_b = await sess_b.probe(check_bootguard_sector=True, read_chunk_size=240)
            img = make_synthetic_image(size=0x4500, fw_ver=0)

            res_b = await sess_b.flash_image(
                img, probe_b, write_chunk_size=240, read_chunk_size=240,
                expect_running_version=2, expect_target_bank="B",
                check_bootguard_sector=True, packet_delay=0,
            )
            assert res_b.target_bank == "B"
            assert res_b.storage_base == 0x69000
            assert res_b.read_back_base == 0x69000
            assert res_b.expected_new_version == 3
            assert res_b.reboot_reply_received is True
            # Verify EVERY ff01 write on the wire was actually encrypted!
            for wire, plain in zip(chip_b.wire_ff01_seen, chip_b.plaintext_ff01_seen):
                assert wire != plain
            # Verify 0xD1000..0xD1FFF and 0xD2000+ untouched
            assert all(hi <= ota.BOOTGUARD_LOG_PHYS for _, hi in chip_b.erased_ranges)
            assert chip_b.flash[0xD1000:0xD2000] == b"\xFF" * 0x1000
            assert chip_b.flash[0xD2000:0xD2100] == b"\x5C" * 0x100
            assert chip_b.flash[0xFF000:0xFF004] == b"FREQ"

            # Bank B (v3) -> Bank A (v4) via 0x100000 1 MiB wrap alias
            chip_a = FakeH60B0OtaChip(running_bank="B", running_version=3)
            sess_a = ota.ControllerOtaH60B0Session(chip_a, HANDLES, dry_run=False)
            chip_a.session = sess_a
            await sess_a.perform_handshake()
            probe_a = await sess_a.probe()
            assert probe_a.target_bank == "A"
            assert probe_a.read_back_base == 0x100000

            # Bank A is the BootGuard fallback: anything but the factory image is refused.
            with pytest.raises(ota.OtaSafetyError, match="factory fallback"):
                await sess_a.flash_image(
                    img, probe_a, write_chunk_size=240, read_chunk_size=240,
                    expect_running_version=3, expect_target_bank="A", packet_delay=0,
                )
            assert chip_a.erased_ranges == []
            monkeypatch.setattr(ota, "STOCK_SHA256", hashlib.sha256(img).hexdigest())

            res_a = await sess_a.flash_image(
                img, probe_a, write_chunk_size=240, read_chunk_size=240,
                expect_running_version=3, expect_target_bank="A", packet_delay=0,
            )
            assert res_a.expected_new_version == 4
            assert chip_a.read_addrs[0] == 0x100100
            assert all(0x100100 <= a < 0x100000 + len(img) for a in chip_a.read_addrs)
            expected_a = bytearray(img)
            struct.pack_into("<I", expected_a, ota.FW_VERSION_OFFSET, 4)
            assert bytes(chip_a.flash[0x00000 : len(img)]) == bytes(expected_a)

        asyncio.run(_run())

    def test_erase_bootguard_log_recovery_clears_stale_rollback_log(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """After a BootGuard rollback the log still ends in 6 unconfirmed 0xFE bytes: a re-flashed Bank B
        would roll back again on its first boot. The opt-in recovery mode must clear exactly that."""

        async def _run() -> None:
            img = make_synthetic_image(size=0x4500, fw_ver=0)
            chip = FakeH60B0OtaChip(running_bank="A", running_version=2)
            chip.flash[ota.BOOTGUARD_LOG_PHYS : ota.BOOTGUARD_LOG_PHYS + 6] = b"\xFE" * 6
            sess = ota.ControllerOtaH60B0Session(chip, HANDLES, dry_run=False)
            chip.session = sess
            await sess.perform_handshake()
            probe = await sess.probe()
            res = await sess.flash_image(
                img, probe, write_chunk_size=240, read_chunk_size=240,
                expect_running_version=2, expect_target_bank="B",
                erase_bootguard_log=True, packet_delay=0,
            )
            assert res.erased_end_addr == ota.BANK_B_BASE + ota.BANK_SIZE
            assert chip.flash[0xD1000:0xD2000] == b"\xFF" * 0x1000
            assert chip.flash[0xD2000:0xD2100] == b"\x5C" * 0x100           # settings untouched
            assert chip.flash[0xFF000:0xFF004] == b"FREQ"
            assert all(lo >= ota.BANK_B_BASE and hi <= 0xD2000 for lo, hi in chip.erased_ranges)
            assert chip.reboot_scheduled is True

            # Refused for a Bank A target and together with the all-0xFF pre-check; nothing is erased.
            monkeypatch.setattr(ota, "STOCK_SHA256", hashlib.sha256(img).hexdigest())
            chip_a = FakeH60B0OtaChip(running_bank="B", running_version=3)
            sess_a = ota.ControllerOtaH60B0Session(chip_a, HANDLES, dry_run=False)
            chip_a.session = sess_a
            await sess_a.perform_handshake()
            probe_a = await sess_a.probe()
            with pytest.raises(ota.OtaSafetyError, match="only allowed with Bank B"):
                await sess_a.flash_image(
                    img, probe_a, write_chunk_size=240, read_chunk_size=240,
                    expect_running_version=3, expect_target_bank="A",
                    erase_bootguard_log=True, packet_delay=0,
                )
            with pytest.raises(ota.OtaSafetyError, match="mutually exclusive"):
                await sess_a.flash_image(
                    img, probe_a, write_chunk_size=240, read_chunk_size=240,
                    expect_running_version=3, expect_target_bank="A",
                    erase_bootguard_log=True, check_bootguard_sector=True, packet_delay=0,
                )
            assert chip_a.erased_ranges == []

        asyncio.run(_run())

    def test_watchdog_timeouts_lost_ack_and_disconnect_aborts(self) -> None:
        async def _run() -> None:
            # 1. Rejects cmd_timeout >= 3.8s in --flash mode
            chip0 = FakeH60B0OtaChip()
            with pytest.raises(ota.OtaSafetyError, match="os_timer_ota_cb"):
                ota.ControllerOtaH60B0Session(chip0, HANDLES, dry_run=False, cmd_timeout=3.8)

            # 2. Watchdog gap right before 0x09 aborts with ZERO 0x09
            clock = FakeClock()
            chip1 = FakeH60B0OtaChip(running_bank="A", running_version=2, clock=clock)
            s1 = ota.ControllerOtaH60B0Session(chip1, HANDLES, dry_run=False, clock=clock)
            chip1.session = s1
            await s1.perform_handshake()
            p1 = await s1.probe()
            img = make_synthetic_image(size=0x2400)
            info = ota.validate_image(img)
            await s1.erase_target_bank(info, p1.storage_base)
            await s1.start_stream(info)
            await s1.stream_image(img, 240, packet_delay=0)
            await s1.verify_written_body(img, p1.read_back_base, 240)
            clock.advance(5.1)
            chip1._check_chip_watchdog()
            assert chip1.first_block_buf is None
            with pytest.raises(ota.OtaSafetyError, match="os_timer_ota_cb"):
                await s1.finish_and_reboot()
            assert ota.OP_FINISH_REBOOT not in chip1.opcodes_seen

            # 3. Lost window ACK (pkt 10 and 0xFFF0) -> zero retries, zero 0x09
            for drop_idx in (10, ota.STREAM_LAST_PACKET_IDX):
                chip2 = FakeH60B0OtaChip(running_bank="A", running_version=2, drop_ack_once_at_idx=drop_idx)
                s2 = ota.ControllerOtaH60B0Session(chip2, HANDLES, dry_run=False, cmd_timeout=0.05, retries=3)
                chip2.session = s2
                await s2.perform_handshake()
                p2 = await s2.probe()
                with pytest.raises((TimeoutError, asyncio.TimeoutError)):
                    await s2.flash_image(
                        img, p2, write_chunk_size=240, read_chunk_size=240,
                        expect_running_version=2, expect_target_bank="B", packet_delay=0,
                    )
                assert len(chip2.stream_pkt_indices_seen) == len(set(chip2.stream_pkt_indices_seen))
                assert ota.OP_FINISH_REBOOT not in chip2.opcodes_seen

            # 4. Immediate BLE disconnect abort during wait (< 0.5s, NOT 2.5s timeout!)
            import time as _time

            chip3 = FakeH60B0OtaChip(running_bank="A", running_version=2, drop_ack_once_at_idx=10)
            s3 = ota.ControllerOtaH60B0Session(
                chip3, HANDLES, dry_run=False, cmd_timeout=2.5, disconnected_event=chip3.disconnected_event
            )
            chip3.session = s3
            await s3.perform_handshake()
            p3 = await s3.probe()

            async def _drop_soon() -> None:
                await asyncio.sleep(0.03)
                chip3.disconnected_event.set()

            t0 = _time.monotonic()
            dropper = asyncio.create_task(_drop_soon())
            with pytest.raises(ota.OtaProtocolError, match="BLE link disconnected"):
                await s3.flash_image(
                    img, p3, write_chunk_size=240, read_chunk_size=240,
                    expect_running_version=2, expect_target_bank="B", packet_delay=0,
                )
            await dropper
            assert (_time.monotonic() - t0) < 0.5
            assert ota.OP_FINISH_REBOOT not in chip3.opcodes_seen

            # 5. Graceful disconnect right after 0x09 + 0x09 CRC failure
            chip4 = FakeH60B0OtaChip(running_bank="A", running_version=2, disconnect_on_09_before_reply=True)
            s4 = ota.ControllerOtaH60B0Session(
                chip4, HANDLES, dry_run=False, disconnected_event=chip4.disconnected_event
            )
            chip4.session = s4
            await s4.perform_handshake()
            p4 = await s4.probe()
            res4 = await s4.flash_image(
                img, p4, write_chunk_size=240, read_chunk_size=240,
                expect_running_version=2, expect_target_bank="B", packet_delay=0,
            )
            assert res4.reboot_reply_received is False
            assert chip4.reboot_scheduled is True

        asyncio.run(_run())

    def test_cli_defaults_to_dry_run_and_never_logs_secrets(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        secret = "SUPER_SECRET_H60B0_NOISE_PSK=="
        p = tmp_path / "keys.json"
        p.write_text(json.dumps({"192.168.1.50": secret}), encoding="utf-8")
        assert ota.load_noise_psk(keys_file=str(p), proxy_host="192.168.1.50") == secret

        img_path = tmp_path / "test_h60b0.bin"
        img_path.write_bytes(make_synthetic_image(size=0x2400))
        parser = ota.build_arg_parser()
        args = parser.parse_args(["--image", str(img_path)])
        assert args.dry_run is True
        assert args.flash is False
        rc = ota.main(["--image", str(img_path)])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Pre-flight Image Validation (H60B0): PASS" in out
        assert secret not in out
        assert "MakingLifeSmarte" not in out


# ==============================================================================
# 3. Real H60B0 Binary Unicorn E2E Verification (1.00.15 + real ROM + real 1 MiB flash)
# ==============================================================================


class TestRealH60B0BinaryUnicorn:
    """Executes REAL ARM Thumb-2 code of stock H60B0 SW 1.00.15:
      - Real BLE AES-128-ECB + RC4 key setup (`0x01004E50`), encrypt (`0x01004EC8`), decrypt (`0x01004F14`)
      - Real `app_otas_recv_data` (`0x0102FF74`), `app_otas_send_data` (`0x01030648`),
        `app_otas_read_data` (`0x0102FF40`)
      - Real SRAM flash/CRC helpers + real 128 KiB H60B0 mask ROM (`qspi_flash_read` + `RomBoot`)
      - Real 1 MiB H60B0 live flash dump (`firmware/H60B0_controller_flash_full_2026-12-15.bin`)!
    """

    @staticmethod
    def _build_unicorn_h60b0_transport(
        rom: bytes,
        flash: bytearray,
        *,
        running_bank: str,
        session_key: bytes = b"RealUnicornKey16",
        clock: FakeClock | None = None,
        drop_ack_at_pkt_count: int | None = None,
        arm_decrypt_all_packets: bool = True,
    ) -> Any:
        from unicorn import (
            UC_ARCH_ARM,
            UC_HOOK_CODE,
            UC_HOOK_MEM_WRITE,
            UC_MODE_MCLASS,
            UC_MODE_THUMB,
            Uc,
        )
        from unicorn.arm_const import (
            UC_ARM_REG_LR,
            UC_ARM_REG_PC,
            UC_ARM_REG_R0,
            UC_ARM_REG_R1,
            UC_ARM_REG_R2,
            UC_ARM_REG_R3,
            UC_ARM_REG_SP,
        )
        from controller_sim.sim import ram_sections, zero_sections

        FLASH_SIZE = ota.FLASH_SIZE       # 0x100000 (1 MiB)
        ROM_SIZE = 0x20000
        IMAGE_BASE = 0x01000000
        SRAM_BASE = 0x20000000
        SRAM_SIZE = 0xC000
        HEAP_BASE = 0x30000000
        HEAP_SIZE = 0x100000
        STACK_TOP = 0x2000BFF0
        SENTINEL = 0x0FF00100

        class UnicornH60B0Transport:
            def __init__(self) -> None:
                self.flash = flash
                self.running_bank = running_bank
                self.session_key = bytes(session_key)
                self.handshake_stage = 1
                self.session: ota.ControllerOtaH60B0Session | None = None
                self.heap_ptr = HEAP_BASE
                self.reboot_timer_started = False
                self.ota_timer_ms_seen: list[int] = []
                self.disconnected = False
                self.erased_sectors: list[int] = []
                self.page_erases: list[int] = []
                self.notifications: list[bytes] = []
                self.ff01_count = 0
                self.drop_ack_at_pkt_count = drop_ack_at_pkt_count
                self._dropped_ack = False
                self.arm_decrypt_all_packets = arm_decrypt_all_packets
                self._py_session_codec = ota.GoveeBleCodec(self.session_key)
                self._xip_dirty = False
                self.clock = clock if clock is not None else FakeClock()
                self.last_ff01_time: float | None = None

                uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
                self.uc = uc
                uc.mem_map(0, ROM_SIZE)
                uc.mem_write(0, rom)
                # Map 2 MiB XIP window: 0x01000000..0x010FFFFF (with remap) + 0x01100000..0x011FFFFF (1 MiB wrap alias)
                uc.mem_map(IMAGE_BASE, 2 * FLASH_SIZE)
                uc.mem_map(SRAM_BASE, SRAM_SIZE)
                uc.mem_map(HEAP_BASE, HEAP_SIZE)
                uc.mem_map(0x40000000, 0x10000)
                uc.mem_map(0x50000000, 0x100000)
                uc.mem_map(0xE0000000, 0x100000)
                uc.mem_map(0x0FF00000, 0x1000)

                # Program SYSCTRL remap registers
                if running_bank == "B":
                    r_base, r_size, r_tgt = IMAGE_BASE, ota.BANK_SIZE, IMAGE_BASE + ota.BANK_SIZE
                else:
                    r_base, r_size, r_tgt = 0, 0, 0
                self._current_remap_sz = r_size
                uc.mem_write(0x50000014, struct.pack("<III", r_base, r_size, r_tgt))
                self._sync_xip(remap_size=r_size)

                active_img = (
                    bytes(flash[ota.BANK_B_BASE : ota.BANK_B_BASE + ota.BANK_SIZE])
                    if running_bank == "B"
                    else bytes(flash[0 : ota.BANK_SIZE])
                )
                # ROM copies active jump_table_t (0x00..0x5F) to 0x20000080; system_option byte (+0x5D) = 1
                uc.mem_write(0x20000080, active_img[:0x60])
                if (uc.mem_read(0x200000DD, 1)[0] & 3) != 1:
                    uc.mem_write(0x200000DD, bytes([uc.mem_read(0x200000DD, 1)[0] | 1]))

                for src, dst, ln in ram_sections(active_img):
                    off = src - IMAGE_BASE
                    uc.mem_write(dst, active_img[off : off + ln])
                for dst, ln in zero_sections():
                    uc.mem_write(dst, bytes(ln))

                # Initial BLE connect state (mirrors 0x0102FDD4 + 0x010305C8)
                uc.mem_write(0x20004F9C, b"\x01")  # ota_notify_enabled = 1
                uc.mem_write(0x20004F44, b"\x01")  # first_pkt_flag = 1
                uc.mem_write(0x20005900, b"\x0A")  # pending ff00 read op = idle (0x0A)

                # Register code hook ONLY on intercepted addresses so real ARM AES/CRC/OTA runs at native JIT speed!
                intercepted = (
                    SENTINEL,
                    0x010329A0,
                    0x00003758, 0x20002FC0, 0x0100136A,
                    0x0000A4CC, 0x20003180,
                    0x0000A3A4, 0x20003048,
                    0x00002268,
                    0x01032C5C, 0x01030FB0, 0x01030F7C, 0x01032A18, 0x0001C670, 0x0102FD10,
                    0x01032A3A,
                    0x01032B8C,
                    0x01031618, 0x010316CC, 0x01031680, 0x01031744,
                    0x20000B60, 0x20001F24, 0x20002DB8, 0x20002E3C, 0x20003090, 0x200030E8,
                    0x20002D38,
                    0x00004774,
                    0x00004898,
                    0x20001D94,
                )
                for hook_addr in intercepted:
                    uc.hook_add(UC_HOOK_CODE, self._code_hook, begin=hook_addr, end=hook_addr)
                uc.hook_add(UC_HOOK_MEM_WRITE, self._sysctrl_write, begin=0x50000014, end=0x5000001B)

                # Initialize REAL ARM Thumb-2 BLE crypto with bootstrap key "MakingLifeSmarte"!
                key_buf = 0x20006B00
                uc.mem_write(key_buf, ota.DEFAULT_BOOTSTRAP_KEY)
                self._call(0x01004E50, key_buf)

            def _sync_xip(self, *, remap_size: int) -> None:
                self.uc.mem_write(IMAGE_BASE, bytes(self.flash))
                if remap_size == ota.BANK_SIZE:
                    self.uc.mem_write(
                        IMAGE_BASE,
                        bytes(self.flash[ota.BANK_B_BASE : ota.BANK_B_BASE + ota.BANK_SIZE]),
                    )
                # 0x01100000..0x011FFFFF: 1 MiB SPI wrap alias (always unremapped physical flash!)
                self.uc.mem_write(IMAGE_BASE + FLASH_SIZE, bytes(self.flash))

            def _sync_xip_slice(self, phys: int, length: int, *, remap_size: int) -> None:
                # Defer XIP memory writes until 0x06 read so Unicorn doesn't flush JIT TBs per 512 B flash write
                self._xip_dirty = True

            def _ensure_xip_synced(self) -> None:
                remap_sz = struct.unpack("<I", self.uc.mem_read(0x50000018, 4))[0]
                if self._xip_dirty or remap_sz != self._current_remap_sz:
                    self._sync_xip(remap_size=remap_sz)
                    self._current_remap_sz = remap_sz
                    self._xip_dirty = False

            def _sysctrl_write(self, uc: Any, access: int, addr: int, size: int, value: int, _ud: Any) -> None:
                if addr == 0x50000018:
                    new_sz = value & 0xFFFFFFFF
                    if new_sz != self._current_remap_sz:
                        # Mark dirty lazily: SRAM flash helpers disable remap only while executing in SRAM
                        # and restore it before returning to XIP; _ensure_xip_synced() applies any live change.
                        self._xip_dirty = True

            def _alloc(self, size: int) -> int:
                self.heap_ptr = (self.heap_ptr + 7) & ~7
                ptr = self.heap_ptr
                self.heap_ptr += size
                assert self.heap_ptr < HEAP_BASE + HEAP_SIZE
                return ptr

            def _ret(self, uc: Any, val: int | None = None) -> None:
                if val is not None:
                    uc.reg_write(UC_ARM_REG_R0, val & 0xFFFFFFFF)
                uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR) | 1)

            def _code_hook(self, uc: Any, addr: int, size: int, _ud: Any) -> None:
                if addr == SENTINEL:
                    uc.emu_stop()
                    return

                r0 = uc.reg_read(UC_ARM_REG_R0)
                r1 = uc.reg_read(UC_ARM_REG_R1)
                r2 = uc.reg_read(UC_ARM_REG_R2)

                # Capture REAL encrypted ff02 notify at gatt_notification (0x010329A0),
                # called by app_otas_send_data (0x01030648) AFTER real 0x01004EC8 encryption!
                if addr == 0x010329A0:
                    payload = bytes(uc.mem_read(r1, r2 & 0xFFFF))
                    if (
                        self.drop_ack_at_pkt_count is not None
                        and self.ff01_count == self.drop_ack_at_pkt_count
                        and not self._dropped_ack
                    ):
                        self._dropped_ack = True
                        self._ret(uc, 0)
                        return
                    self.notifications.append(payload)
                    assert self.session is not None
                    self.session.on_ota_notify(payload)
                    self._ret(uc, 0)
                    return

                # ROM / SDK stubs
                if addr in (0x00003758, 0x20002FC0, 0x0100136A):  # co_printf / log
                    self._ret(uc, 0)
                    return
                if addr in (0x0000A4CC, 0x20003180):  # ke_malloc
                    self._ret(uc, self._alloc(r0))
                    return
                if addr in (0x0000A3A4, 0x20003048):  # ke_free
                    self._ret(uc, 0)
                    return
                if addr == 0x00002268:  # app_boot_get_storage_type -> internal flash (1)
                    self._ret(uc, 1)
                    return
                if addr in (
                    0x01032C5C,  # gap_conn_param_update
                    0x01030FB0,  # disable sleep
                    0x01030F7C,  # enable sleep
                    0x01032A18,  # gatt_mtu_exchange_req
                    0x0001C670,  # uart_finish_transfers
                    0x0102FD10,  # wdt_feed (FRSPIM PMU WDT kick)
                ):
                    self._ret(uc, 0)
                    return
                if addr == 0x01032A3A:  # gatt_get_mtu -> 247
                    self._ret(uc, 247)
                    return
                if addr == 0x01032B8C:  # gap_disconnect_req
                    self.disconnected = True
                    self._ret(uc, 0)
                    return
                if addr in (0x01031618, 0x010316CC, 0x01031680):  # os_timer_init/stop/destroy
                    self._ret(uc, 0)
                    return
                if addr == 0x01031744:  # os_timer_start(timer, ms, repeat)
                    if r0 == 0x20004F58:  # os_timer_ota_cb (5,000 ms)
                        self.ota_timer_ms_seen.append(r1)
                    elif r0 == 0x20004F7C and r1 == 0x64:  # 100 ms reboot timer
                        self.reboot_timer_started = True
                    self._ret(uc, 0)
                    return

                # Low-level hardware QSPI / IRQ / cache helpers called by real SRAM flash code
                if addr in (0x20000B60, 0x20001F24, 0x20002DB8, 0x20002E3C, 0x20003090, 0x200030E8):
                    self._ret(uc, 0)
                    return
                if addr == 0x20002D38:  # SRAM flash_page_erase(addr) — 256-byte page erase
                    page = r0 & ~0xFF
                    assert 0 <= page <= FLASH_SIZE - 0x100
                    self.page_erases.append(page)
                    self.flash[page : page + 0x100] = b"\xFF" * 0x100
                    remap_sz = struct.unpack("<I", uc.mem_read(0x50000018, 4))[0]
                    self._sync_xip_slice(page, 0x100, remap_size=remap_sz)
                    self._ret(uc, 0)
                    return
                if addr == 0x00004774:  # ROM qspi_flash_erase(offset, len)
                    assert r1 == 0x1000 and (r0 & 0xFFF) == 0
                    self.erased_sectors.append(r0)
                    self.flash[r0 : r0 + r1] = b"\xFF" * r1
                    remap_sz = struct.unpack("<I", uc.mem_read(0x50000018, 4))[0]
                    self._sync_xip_slice(r0, r1, remap_size=remap_sz)
                    self._ret(uc, 0)
                    return
                if addr == 0x00004898:  # ROM qspi_flash_write(offset, len, src_ptr)
                    data = bytes(uc.mem_read(r2, r1))
                    for i, b in enumerate(data):
                        self.flash[r0 + i] &= b
                    remap_sz = struct.unpack("<I", uc.mem_read(0x50000018, 4))[0]
                    self._sync_xip_slice(r0, r1, remap_size=remap_sz)
                    self._ret(uc, 0)
                    return
                if addr == 0x20001D94:  # SRAM flash_read(offset, len, dst_ptr) used by 0x20001868 CRC
                    uc.mem_write(r2, bytes(self.flash[r0 : r0 + r1]))
                    self._ret(uc, 0)
                    return

            def _call(self, fn_addr: int, *args: int) -> int:
                uc = self.uc
                uc.reg_write(UC_ARM_REG_SP, STACK_TOP)
                uc.reg_write(UC_ARM_REG_LR, SENTINEL | 1)
                for reg, val in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args):
                    uc.reg_write(reg, val & 0xFFFFFFFF)
                uc.emu_start(fn_addr | 1, SENTINEL, count=5_000_000)
                assert uc.reg_read(UC_ARM_REG_PC) == SENTINEL
                return uc.reg_read(UC_ARM_REG_R0)

            def fire_real_watchdog(self) -> None:
                """Execute REAL stock 0x0102FEF0 (`os_timer_ota_cb`) -> `ota_stop(0)`!"""
                self._call(0x0102FEF0, 0)

            async def write_descriptor(self, handle: int, data: bytes) -> None:
                assert handle in (HANDLES.ota_notify_cccd, HANDLES.ctrl_notify_cccd)

            async def write_char(self, handle: int, data: bytes, response: bool) -> None:
                assert response is False
                rx_buf = 0x20006800
                self.uc.mem_write(rx_buf, bytes(data) + b"\x00" * 16)

                if handle == HANDLES.ctrl_write:
                    # Decrypt using REAL ARM Thumb-2 0x01004F14!
                    self._call(0x01004F14, rx_buf, len(data))
                    dec = bytes(self.uc.mem_read(rx_buf, len(data)))
                    assert len(dec) == 20 and ota.xor_checksum(dec[:19]) == dec[19]
                    tx_buf = 0x20006900
                    if self.handshake_stage == 1 and dec[:2] == b"\xe7\x01":
                        prefix = b"\xe7\x01" + self.session_key + b"\x00"
                        reply = prefix + bytes([ota.xor_checksum(prefix)])
                        self.uc.mem_write(tx_buf, reply)
                        # Encrypt reply using REAL ARM Thumb-2 0x01004EC8!
                        self._call(0x01004EC8, tx_buf, 20)
                        assert self.session is not None
                        self.session.on_ctrl_notify(bytes(self.uc.mem_read(tx_buf, 20)))
                        self.handshake_stage = 2
                    elif self.handshake_stage == 2 and dec[:2] == b"\xe7\x02":
                        prefix = b"\xe7\x02" + bytes(17)
                        reply = prefix + bytes([ota.xor_checksum(prefix)])
                        self.uc.mem_write(tx_buf, reply)
                        self._call(0x01004EC8, tx_buf, 20)
                        assert self.session is not None
                        self.session.on_ctrl_notify(bytes(self.uc.mem_read(tx_buf, 20)))
                        # Switch REAL ARM Thumb-2 BLE crypto to session_key (mirrors 0x0100710A)!
                        key_buf = 0x20006B00
                        self.uc.mem_write(key_buf, self.session_key)
                        self._call(0x01004E50, key_buf)
                        self.handshake_stage = 3
                    else:
                        raise AssertionError(f"Bad ctrl write in stage {self.handshake_stage}: {dec.hex()}")
                    return

                assert handle == HANDLES.ota_write
                assert self.handshake_stage == 3
                if self.last_ff01_time is not None and (self.clock() - self.last_ff01_time) >= ota.CHIP_OTA_WATCHDOG_S:
                    self.fire_real_watchdog()
                self.last_ff01_time = self.clock()
                self.ff01_count += 1

                # Mirror 0x010305E8 -> 0x010305F2: REAL ARM decrypt then REAL app_otas_recv_data!
                # For large 340 KB E2E transfers, run real ARM 0x01004F14 on all commands,
                # first 20 writes, every 100th write, and short/final writes (cross-checked
                # bit-for-bit against GoveeBleCodec) so 2x340 KB runs in seconds instead of minutes.
                use_arm_decrypt = (
                    self.arm_decrypt_all_packets
                    or len(data) <= 32
                    or self.ff01_count <= 25
                    or (self.ff01_count % 100 == 0)
                )
                if use_arm_decrypt:
                    self._call(0x01004F14, rx_buf, len(data))
                    arm_plain = bytes(self.uc.mem_read(rx_buf, len(data)))
                    assert arm_plain == self._py_session_codec.decrypt(bytes(data))
                else:
                    plain = self._py_session_codec.decrypt(bytes(data))
                    self.uc.mem_write(rx_buf, plain)
                if bytes(self.uc.mem_read(rx_buf, 1))[0] == ota.OP_READ_FLASH and len(data) == 9:
                    self._ensure_xip_synced()
                self._call(0x0102FF74, 0, rx_buf, len(data))
                assert not self.disconnected, "Stock H60B0 firmware called gap_disconnect_req!"

            async def read_char(self, handle: int) -> bytes:
                assert handle == HANDLES.ota_read
                self._ensure_xip_synced()
                tx_buf = 0x20006400
                n = self._call(0x0102FF40, 0, tx_buf)
                return bytes(self.uc.mem_read(tx_buf, n))

        return UnicornH60B0Transport()

    def test_e2e_real_h60b0_flash_bank_a_to_bank_b_and_back_with_rom_boot(self) -> None:
        pytest.importorskip("unicorn")
        pytest.importorskip("keystone")
        if not (H60B0_STOCK_PATH.exists() and H60B0_ROM_PATH.exists() and H60B0_FLASH_PATH.exists()):
            pytest.skip("H60B0 stock image, ROM dump, or 1 MiB flash dump not present")

        import controller_patch as patcher
        from controller_sim.rom import RomBoot

        stock = H60B0_STOCK_PATH.read_bytes()
        rom = H60B0_ROM_PATH.read_bytes()
        flash = bytearray(H60B0_FLASH_PATH.read_bytes())
        assert len(flash) == ota.FLASH_SIZE
        patched = patcher.patch_image(stock)

        # Confirm starting state of real live 1 MiB flash dump: Bank A = 1.00.15 (v2), Bank B = 1.00.12 (v1)
        boot0 = RomBoot(rom, bytes(flash)).locate_image()
        assert boot0.bank == "A"
        assert struct.unpack_from("<I", flash, 0x00018)[0] == 2
        assert struct.unpack_from("<I", flash, 0x69018)[0] == 1

        bank_a_before = bytes(flash[0x00000:0x69000])
        tail_before = bytes(flash[0xD2000:0x100000])

        # --- Phase 1: Running Bank A (v2) -> Flash REAL Patch 2 into Bank B (0x69000 -> v3) ---
        emu_a = self._build_unicorn_h60b0_transport(
            rom, flash, running_bank="A", arm_decrypt_all_packets=False
        )
        sess_a = ota.ControllerOtaH60B0Session(emu_a, HANDLES, dry_run=False)
        emu_a.session = sess_a

        async def _phase1() -> ota.FlashResult:
            await sess_a.perform_handshake()
            probe = await sess_a.probe(check_bootguard_sector=True, read_chunk_size=240)
            assert probe.storage_base == 0x69000
            assert probe.target_bank == "B"
            assert probe.running_bank == "A"
            assert probe.running_version == 2
            assert probe.read_back_base == 0x69000
            assert probe.bootguard_sector_erased is True
            return await sess_a.flash_image(
                patched,
                probe,
                write_chunk_size=240,
                read_chunk_size=240,
                expect_running_version=2,
                expect_target_bank="B",
                check_bootguard_sector=True,
                packet_delay=0,
            )

        res1 = asyncio.run(_phase1())
        assert res1.target_bank == "B"
        assert res1.expected_new_version == 3
        assert res1.reboot_reply_received is True
        assert emu_a.reboot_timer_started is True
        # Confirm stock firmware armed the exact 5,000 ms (0x1388) OTA watchdog!
        assert emu_a.ota_timer_ms_seen and all(ms == 5000 for ms in emu_a.ota_timer_ms_seen)

        # BootGuard sector 0xD1000..0xD1FFF MUST NOT have been erased or written!
        assert 0xD1000 not in emu_a.erased_sectors
        assert all(s < 0xD1000 for s in emu_a.erased_sectors)
        assert bytes(flash[0xD1000:0xD2000]) == b"\xFF" * 0x1000
        # Bank A and 0xD2000..0xFFFFF (incl. 0xFF000 FREQ MAC/cal) MUST be 100% untouched!
        assert bytes(flash[0x00000:0x69000]) == bank_a_before
        assert bytes(flash[0xD2000:0x100000]) == tail_before
        # Bank B MUST match patched image byte-for-byte with auto-bumped fw_ver = 3!
        expected_b = bytearray(patched)
        struct.pack_into("<I", expected_b, ota.FW_VERSION_OFFSET, 3)
        assert bytes(flash[0x69000 : 0x69000 + len(patched)]) == bytes(expected_b)

        # Verify REAL 128 KiB H60B0 ROM bootloader selects Bank B (v3 > v2)!
        boot1 = RomBoot(rom, bytes(flash)).locate_image()
        assert boot1.bank == "B"
        assert boot1.remap.size == ota.BANK_SIZE
        assert boot1.remap.target == 0x01069000

        # --- Phase 2: Running Bank B (v3, remap ACTIVE!) -> Flash stock 1.00.15 into Bank A (v4) ---
        bank_b_before = bytes(flash[0x69000:0xD2000])
        emu_b = self._build_unicorn_h60b0_transport(
            rom, flash, running_bank="B", arm_decrypt_all_packets=False
        )
        sess_b = ota.ControllerOtaH60B0Session(emu_b, HANDLES, dry_run=False)
        emu_b.session = sess_b

        async def _phase2() -> ota.FlashResult:
            await sess_b.perform_handshake()
            probe = await sess_b.probe(check_bootguard_sector=True, read_chunk_size=240)
            assert probe.storage_base == 0x00000
            assert probe.target_bank == "A"
            assert probe.running_bank == "B"
            assert probe.running_version == 3
            assert probe.read_back_base == 0x100000
            assert probe.bootguard_sector_erased is True
            return await sess_b.flash_image(
                stock,
                probe,
                write_chunk_size=240,
                read_chunk_size=240,
                expect_running_version=3,
                expect_target_bank="A",
                check_bootguard_sector=True,
                packet_delay=0,
            )

        res2 = asyncio.run(_phase2())
        assert res2.target_bank == "A"
        assert res2.read_back_base == 0x100000
        assert res2.expected_new_version == 4
        assert res2.reboot_reply_received is True
        assert emu_b.reboot_timer_started is True

        assert bytes(flash[0x69000:0xD2000]) == bank_b_before
        assert bytes(flash[0xD2000:0x100000]) == tail_before
        expected_a = bytearray(stock)
        struct.pack_into("<I", expected_a, ota.FW_VERSION_OFFSET, 4)
        assert bytes(flash[0x00000 : len(stock)]) == bytes(expected_a)

        # Verify REAL 128 KiB H60B0 ROM bootloader now selects Bank A (v4 > v3)!
        boot2 = RomBoot(rom, bytes(flash)).locate_image()
        assert boot2.bank == "A"
        assert boot2.remap.size == 0

    def test_e2e_real_h60b0_watchdog_and_lost_ack_abort_with_zero_0x09(self) -> None:
        pytest.importorskip("unicorn")
        if not (H60B0_STOCK_PATH.exists() and H60B0_ROM_PATH.exists() and H60B0_FLASH_PATH.exists()):
            pytest.skip("H60B0 stock image, ROM dump, or 1 MiB flash dump not present")

        from controller_sim.rom import RomBoot

        rom = H60B0_ROM_PATH.read_bytes()
        img = make_synthetic_image(size=0x2400)

        # Case A: Real 5 s watchdog gap right before 0x09 -> aborts with ZERO 0x09, Bank B header stays v1!
        flash_wd = bytearray(H60B0_FLASH_PATH.read_bytes())
        bank_b_hdr_before = bytes(flash_wd[0x69000:0x69100])
        clock = FakeClock()
        emu_wd = self._build_unicorn_h60b0_transport(rom, flash_wd, running_bank="A", clock=clock)
        sess_wd = ota.ControllerOtaH60B0Session(emu_wd, HANDLES, dry_run=False, clock=clock)
        emu_wd.session = sess_wd

        async def _wd_run() -> None:
            await sess_wd.perform_handshake()
            probe = await sess_wd.probe()
            info = ota.validate_image(img)
            await sess_wd.erase_target_bank(info, probe.storage_base)
            await sess_wd.start_stream(info)
            await sess_wd.stream_image(img, 240, packet_delay=0)
            await sess_wd.verify_written_body(img, probe.read_back_base, 240)
            # Fire REAL stock os_timer_ota_cb (0x0102FEF0) after 5.1s -> wipes 0x20004F48!
            clock.advance(5.1)
            emu_wd.fire_real_watchdog()
            assert struct.unpack("<I", emu_wd.uc.mem_read(0x20004F48, 4))[0] == 0
            with pytest.raises(ota.OtaSafetyError, match="os_timer_ota_cb"):
                await sess_wd.finish_and_reboot()

        asyncio.run(_wd_run())
        assert not emu_wd.reboot_timer_started
        assert bytes(flash_wd[0x69000:0x69100]) == bank_b_hdr_before
        assert RomBoot(rom, bytes(flash_wd)).locate_image().bank == "A"

        # Case B: Lost window ACK during encrypted streaming -> aborts immediately, zero retries, zero 0x09!
        flash_ack = bytearray(H60B0_FLASH_PATH.read_bytes())
        # Probe sends 0x00, 0x01, 0x02 (3), then 0x03 (4), 0x04 (5), then 10 stream pkts -> 15th ff01 write is pkt 10!
        emu_ack = self._build_unicorn_h60b0_transport(
            rom, flash_ack, running_bank="A", drop_ack_at_pkt_count=15
        )
        sess_ack = ota.ControllerOtaH60B0Session(emu_ack, HANDLES, dry_run=False, cmd_timeout=0.05)
        emu_ack.session = sess_ack

        async def _ack_run() -> None:
            await sess_ack.perform_handshake()
            probe = await sess_ack.probe()
            with pytest.raises((TimeoutError, asyncio.TimeoutError)):
                await sess_ack.flash_image(
                    img, probe, write_chunk_size=240, read_chunk_size=240,
                    expect_running_version=2, expect_target_bank="B", packet_delay=0,
                )

        asyncio.run(_ack_run())
        assert emu_ack.ff01_count == 15  # Stopped right after pkt 10 window ACK timed out (zero retries!)
        assert not emu_ack.reboot_timer_started
        assert bytes(flash_ack[0x69000:0x69100]) == bank_b_hdr_before
        assert RomBoot(rom, bytes(flash_ack)).locate_image().bank == "A"
