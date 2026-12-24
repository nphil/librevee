"""Comprehensive offline tests for H6072 BLE OTA uploader (`tools/controller_ota_h6072.py`).

Covers:
1. Pre-flight image validation (real stock 2.04.10, BootGuard + Patch 2, bad CRC,
   oversized > 0x39000, bad jump_table_t fields).
2. Wire format & state machine safety interlocks (`--dry-run` sends zero mutating ops,
   version/bank mismatch aborts before erase, dirty BootGuard sector aborts before erase,
   read-back mismatch aborts BEFORE `0x09`, Bank B remap uses `+0x80000` read alias for
   Bank A and direct `0x3A000` for Bank B, `0x73000..0x73FFF` never erased).
3. End-to-end Unicorn verification executing the REAL stock H6072 SW 2.04.10
   `app_otas_recv_data` (`0x01000574`), `app_otas_read_data` (`0x01000540`), SRAM flash/CRC
   helpers, and real 128 KiB FR801xH mask ROM (`qspi_flash_read` + `RomBoot`).
   (Unicorn-only tests cleanly skip in venvs without `unicorn`.)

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

import controller_ota_h6072 as ota  # noqa: E402

H6072_STOCK_PATH = ROOT / "firmware/H6072_controller_HW3.02.00_SW2.04.10.bin"
H6072_ROM_PATH = ROOT / "firmware/H6072_controller_rom_2026-12-15.bin"

HANDLES = ota.GattHandles(
    ota_write=0x0024,
    ota_notify=0x0021,
    ota_notify_cccd=0x0022,
    ota_read=0x0026,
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
    """Build a valid (or deliberately broken) synthetic H6072 image."""
    assert size >= ota.HEADER_SIZE
    buf = bytearray(size)
    # Deterministic non-trivial body bytes
    for i in range(ota.HEADER_SIZE, size):
        buf[i] = (i * 37 + (i >> 8) * 13 + 0x5A) & 0xFF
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
# High-fidelity software fake of stock H6072 `app_otas_recv_data` (0x01000574)
# ==============================================================================


class FakeClock:
    """Deterministic monotonic clock for testing the 5,000 ms chip OTA watchdog."""

    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, delta: float) -> None:
        self.now += delta


class FakeH6072OtaChip:
    """Software model of H6072 SW 2.04.10 ``fe00`` OTA + 512 KiB NOR flash with Bank B remap.

    Models stock firmware's 5,000 ms ``os_timer_ota_cb`` (``0x010004F0``) watchdog:
    any ``>= 5.0 s`` gap between ``ff01`` writes clears ``streaming_mode``,
    ``last_packet_idx``, ``buf_512``, and ``first_block_buf``.
    """

    def __init__(
        self,
        *,
        running_bank: str = "A",
        running_version: int = 4,
        bootguard_dirty: bool = False,
        corrupt_after_stream_offset: int | None = None,
        drop_ack_once_at_idx: int | None = None,
        drop_stream_packet_idx: int | None = None,
        drop_06_reply_at_addr: int | None = None,
        stall_on_read_addr: int | None = None,
        stall_delta_s: float = 0.0,
        disconnect_on_09_before_reply: bool = False,
        force_09_crc_fail: bool = False,
        clock: FakeClock | None = None,
    ) -> None:
        assert running_bank in ("A", "B")
        self.running_bank = running_bank
        self.running_version = running_version
        self.flash = bytearray(b"\xFF" * 0x80000)

        # Populate running bank header with running_version
        run_base = ota.BANK_A_BASE if running_bank == "A" else ota.BANK_B_BASE
        struct.pack_into("<I", self.flash, run_base + 0x04, ota.BANK_SIZE)
        struct.pack_into("<I", self.flash, run_base + 0x08, ota.EXPECTED_MARKER)
        struct.pack_into("<I", self.flash, run_base + ota.FW_VERSION_OFFSET, running_version)
        struct.pack_into("<I", self.flash, run_base + ota.CHECK_WORD_OFFSET, ota.EXPECTED_CHECK_WORD)

        # Populate inactive bank with an old sentinel header so we can verify 0x03 keeps it intact
        tgt_base = self.storage_base
        self.flash[tgt_base : tgt_base + ota.HEADER_SIZE] = b"\xAA" * ota.HEADER_SIZE

        # Sentinel bytes in settings region 0x74000..0x7FFFF
        self.flash[0x74000:0x74100] = b"\x5C" * 0x100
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

        # Protocol state matching 0x01000574
        self.streaming_mode = False
        self.ota_total_len = 0
        self.write_cursor = 0
        self.last_packet_idx = 0
        self.buf_512 = bytearray()
        self.first_block_buf: bytearray | None = None
        self.pending_read: tuple[int, int] | None = None

        # Telemetry for assertions
        self.commands_seen: list[bytes] = []
        self.opcodes_seen: list[int] = []
        self.stream_pkt_indices_seen: list[int] = []
        self.erased_ranges: list[tuple[int, int]] = []
        self.read_addrs: list[int] = []
        self.reboot_scheduled = False

        self.session: ota.ControllerOtaSession | None = None
        self.disconnected_event = asyncio.Event()

    def _check_chip_watchdog(self) -> None:
        """Mirror stock 0x010004F0 os_timer_ota_cb (5,000 ms timeout)."""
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
                phys = a & 0x7FFFF  # 512 KiB SPI flash wrap (+0x80000 -> physical Bank A)
            out[i] = self.flash[phys]
        return bytes(out)

    def _nor_write(self, phys: int, data: bytes) -> None:
        for i, b in enumerate(data):
            self.flash[phys + i] &= b  # Enforce real NOR 1->0 bit-clear

    def _emit_notify(self, result: int, opcode: int, body: bytes = b"") -> None:
        assert self.session is not None
        frame = struct.pack("<BBH", result, opcode, len(body)) + body
        self.session.on_ota_notify(frame)

    async def write_descriptor(self, handle: int, data: bytes) -> None:
        assert handle == HANDLES.ota_notify_cccd
        assert data in (b"\x01\x00", b"\x00\x00")

    async def read_char(self, handle: int) -> bytes:
        assert handle == HANDLES.ota_read
        assert self.pending_read is not None
        addr, length = self.pending_read
        self.pending_read = None
        if self.stall_on_read_addr is not None and addr == self.stall_on_read_addr:
            self.clock.advance(self.stall_delta_s)
            self._check_chip_watchdog()
        return self._xip_read(addr, length)

    async def write_char(self, handle: int, data: bytes, response: bool) -> None:
        assert handle == HANDLES.ota_write
        assert response is False
        self._check_chip_watchdog()
        self.last_ff01_time = self.clock()
        self.commands_seen.append(bytes(data))

        if self.streaming_mode:
            self._handle_stream_packet(data)
            return

        op = data[0]
        self.opcodes_seen.append(op)
        if op == ota.OP_GET_STORAGE_TYPE:
            self._emit_notify(0, op, bytes([0x11]))
        elif op == ota.OP_GET_TARGET_BASE:
            self.first_block_buf = None
            self._emit_notify(0, op, struct.pack("<I", self.storage_base))
        elif op == ota.OP_GET_FW_VERSION:
            self._emit_notify(0, op, struct.pack("<I", self.running_version))
        elif op == ota.OP_ERASE_BANK:
            _, _, erase_len = struct.unpack_from("<BHI", data, 0)
            assert erase_len <= ota.BANK_SIZE
            cur = self.storage_base
            while cur - self.storage_base < erase_len:
                if cur == self.storage_base:
                    # Sector 0: leaves +0x000..+0x0FF untouched; erases +0x100..+0xFFF
                    self.flash[cur + 0x100 : cur + 0x1000] = b"\xFF" * 0xF00
                    self.erased_ranges.append((cur + 0x100, cur + 0x1000))
                else:
                    self.flash[cur : cur + 0x1000] = b"\xFF" * 0x1000
                    self.erased_ranges.append((cur, cur + 0x1000))
                cur += 0x1000
            self._emit_notify(0, op, struct.pack("<I", cur))
        elif op == ota.OP_START_STREAM:
            _, _, total_len = struct.unpack_from("<BHI", data, 0)
            assert total_len <= ota.BANK_SIZE
            self.streaming_mode = True
            self.ota_total_len = total_len
            self.write_cursor = self.storage_base
            self.last_packet_idx = 0
            self.buf_512.clear()
            self.first_block_buf = None
            self._emit_notify(0, op, b"")
        elif op == ota.OP_READ_FLASH:
            _, _, addr, length = struct.unpack_from("<BHIH", data, 0)
            self.read_addrs.append(addr)
            if self.drop_06_reply_at_addr is not None and addr == self.drop_06_reply_at_addr:
                return
            if length <= ota.INLINE_READ_MAX:
                body = struct.pack("<IH", addr, length) + self._xip_read(addr, length)
            else:
                self.pending_read = (addr, length)
                body = struct.pack("<IH", addr, length)
            self._emit_notify(0, op, body)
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
                    self._emit_notify(1, op, b"")
                    return
                # Erase page 0 (256 B) and commit buffered header
                self.flash[self.storage_base : self.storage_base + 0x100] = b"\xFF" * 0x100
                self._nor_write(self.storage_base, bytes(self.first_block_buf[:0x100]))
                self.first_block_buf = None
            self.reboot_scheduled = True
            if self.disconnect_on_09_before_reply:
                self.disconnected_event.set()
            else:
                self._emit_notify(0, op, b"")
        else:
            self._emit_notify(2, op, b"")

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
            self._emit_notify(0, ota.OP_WRITE_FLASH_ACK, struct.pack("<IH", flush_addr, flush_len))

    def _handle_stream_packet(self, data: bytes) -> None:
        pkt_idx = struct.unpack_from("<H", data, 0)[0]
        self.stream_pkt_indices_seen.append(pkt_idx)
        # Simulate BLE dropping one packet in flight before the controller receives it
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
            # Mirror stock 0x0100064C: ota_stop(1) (OTA_ADDR_ERROR) + gap_disconnect_req!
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
            self._emit_notify(2, ota.OP_STREAM_WINDOW_ACK, b"")


# ==============================================================================
# 1. Image Validation Tests
# ==============================================================================


class TestImageValidation:
    def test_accepts_real_stock_image(self) -> None:
        if not H6072_STOCK_PATH.exists():
            pytest.skip("stock H6072 binary not present")
        raw = H6072_STOCK_PATH.read_bytes()
        info = ota.validate_image(raw)
        assert info.size == ota.STOCK_SIZE
        assert info.header_crc == ota.STOCK_CRC
        assert info.computed_crc == ota.STOCK_CRC
        assert info.image_size_field == 0x3A000
        assert info.marker == 0x33333333
        assert info.check_word == 0x51525251
        assert info.sectors_to_erase == 54
        assert info.aligned_erase_len == 0x36000
        assert info.kind == "stock 2.04.10"

    def test_accepts_real_patched_bootguard_patch2_image(self) -> None:
        if not H6072_STOCK_PATH.exists():
            pytest.skip("stock H6072 binary not present")
        pytest.importorskip("keystone")
        import controller_patch_h6072 as patcher

        patched, _ = patcher.patch_image(H6072_STOCK_PATH.read_bytes())
        info = ota.validate_image(patched)
        assert info.size <= ota.MAX_IMAGE_SIZE
        assert info.aligned_erase_len <= ota.MAX_IMAGE_SIZE
        assert info.header_crc == info.computed_crc
        assert info.kind == "BootGuard + Patch 2"

        # The live v7 image (3 % floor) is still recognised; an image with the stock floor is not.
        off = ota.PATCH2_BRIGHTNESS_OFF
        v7 = bytearray(patched)
        v7[off : off + 2] = b"\x03\x24"
        assert ota.classify_image(bytes(v7), info.header_crc) == "BootGuard + Patch 2"
        stock_floor = bytearray(patched)
        stock_floor[off : off + 2] = b"\x1e\x24"
        assert ota.classify_image(bytes(stock_floor), info.header_crc) == "custom H6072 image"

    def test_accepts_exact_bootguard_boundary_0x39000(self) -> None:
        img = make_synthetic_image(size=0x39000)
        info = ota.validate_image(img)
        assert info.size == 0x39000
        assert info.aligned_erase_len == 0x39000
        assert info.sectors_to_erase == 0x39

    def test_rejects_oversized_above_0x39000(self) -> None:
        img = make_synthetic_image(size=0x39001)
        with pytest.raises(ota.ImageValidationError, match="0x39000"):
            ota.validate_image(img)

    def test_rejects_undersized_image(self) -> None:
        with pytest.raises(ota.ImageValidationError, match="too small"):
            ota.validate_image(b"\x00" * 0x100)
        with pytest.raises(ota.ImageValidationError, match="too small"):
            ota.validate_image(make_synthetic_image(size=0x3FF))
        # Exact minimum 0x400 (1024 B) is accepted
        info = ota.validate_image(make_synthetic_image(size=0x400))
        assert info.size == 0x400

    def test_rejects_bad_crc(self) -> None:
        img = make_synthetic_image(size=0x2000, corrupt_crc=True)
        with pytest.raises(ota.ImageValidationError, match="govee_crc mismatch"):
            ota.validate_image(img)

    def test_rejects_bad_image_size_field(self) -> None:
        img = make_synthetic_image(size=0x2000, image_size_field=0x69000)
        with pytest.raises(ota.ImageValidationError, match="image_size"):
            ota.validate_image(img)

    def test_rejects_bad_marker(self) -> None:
        img = make_synthetic_image(size=0x2000, marker=0x44444444)
        with pytest.raises(ota.ImageValidationError, match="marker"):
            ota.validate_image(img)

    def test_rejects_bad_check_word(self) -> None:
        img = make_synthetic_image(size=0x2000, check_word=0x00000000)
        with pytest.raises(ota.ImageValidationError, match="check_word"):
            ota.validate_image(img)


# ==============================================================================
# 2. Wire Format, Safety Interlocks & State Machine Tests
# ==============================================================================


class TestProtocolAndInterlocks:
    def test_wire_builders_and_safety_bounds(self) -> None:
        assert ota.build_cmd_query(0x00) == b"\x00"
        assert ota.build_cmd_query(0x01) == b"\x01"
        assert ota.build_cmd_query(0x02) == b"\x02"
        assert ota.build_cmd_erase(0x35694) == struct.pack("<BHI", 0x03, 7, 0x35694)
        assert ota.build_cmd_start_stream(0x35694) == struct.pack("<BHI", 0x04, 7, 0x35694)
        assert ota.build_cmd_read_flash(0x80100, 240) == struct.pack("<BHIH", 0x06, 9, 0x80100, 240)
        assert ota.build_cmd_finish_reboot() == b"\x09"
        assert ota.build_stream_packet(1, b"abcd") == b"\x01\x00abcd"
        assert ota.build_stream_packet(0xFFF0, b"xy") == b"\xf0\xffxy"

        # 0x03 erase MUST refuse any length > 0x39000 (protects 0x39000/0x73000 & 0x74000+)
        with pytest.raises(ota.OtaSafetyError):
            ota.build_cmd_erase(0x39001)
        with pytest.raises(ota.OtaSafetyError):
            ota.build_cmd_erase(0x3A000)
        with pytest.raises(ota.OtaSafetyError):
            ota.build_cmd_start_stream(0x39001)

    def test_read_base_mapping_for_bank_remap(self) -> None:
        assert ota.read_base_for_target_bank(ota.BANK_B_BASE) == 0x3A000
        assert ota.read_base_for_target_bank(ota.BANK_A_BASE) == 0x80000
        with pytest.raises(ota.OtaSafetyError):
            ota.read_base_for_target_bank(0x12345)

    def test_dry_run_sends_zero_mutating_opcodes_and_blocks_calls(self) -> None:
        async def _run() -> None:
            chip = FakeH6072OtaChip(running_bank="A", running_version=4)
            sess = ota.ControllerOtaSession(chip, HANDLES, dry_run=True)
            chip.session = sess

            probe = await sess.probe(check_bootguard_sector=True, read_chunk_size=240)
            assert probe.target_bank == "B"
            assert probe.running_bank == "A"
            assert probe.running_version == 4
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
                    expect_running_version=4,
                    expect_target_bank="B",
                    packet_delay=0,
                )
            # Zero 0x03, 0x04, 0x05, 0x09 sent!
            assert not (set(chip.opcodes_seen) & {0x03, 0x04, 0x05, 0x09})
            assert chip.erased_ranges == []

        asyncio.run(_run())

    def test_wrong_expected_version_aborts_before_erase(self) -> None:
        async def _run() -> None:
            chip = FakeH6072OtaChip(running_bank="A", running_version=4)
            sess = ota.ControllerOtaSession(chip, HANDLES, dry_run=False)
            chip.session = sess
            probe = await sess.probe()
            img = make_synthetic_image(size=0x2400)

            with pytest.raises(ota.OtaSafetyError, match="firmware_version mismatch"):
                await sess.flash_image(
                    img,
                    probe,
                    write_chunk_size=240,
                    read_chunk_size=240,
                    expect_running_version=5,
                    expect_target_bank="B",
                    packet_delay=0,
                )
            assert chip.erased_ranges == []
            assert not (set(chip.opcodes_seen) & {0x03, 0x04, 0x09})

        asyncio.run(_run())

    def test_wrong_expected_bank_aborts_before_erase(self) -> None:
        async def _run() -> None:
            chip = FakeH6072OtaChip(running_bank="A", running_version=4)
            sess = ota.ControllerOtaSession(chip, HANDLES, dry_run=False)
            chip.session = sess
            probe = await sess.probe()
            img = make_synthetic_image(size=0x2400)

            with pytest.raises(ota.OtaSafetyError, match="Target bank mismatch"):
                await sess.flash_image(
                    img,
                    probe,
                    write_chunk_size=240,
                    read_chunk_size=240,
                    expect_running_version=4,
                    expect_target_bank="A",
                    packet_delay=0,
                )
            assert chip.erased_ranges == []
            assert not (set(chip.opcodes_seen) & {0x03, 0x04, 0x09})

        asyncio.run(_run())

    def test_dirty_bootguard_sector_aborts_before_erase(self) -> None:
        async def _run() -> None:
            chip = FakeH6072OtaChip(running_bank="A", running_version=4, bootguard_dirty=True)
            sess = ota.ControllerOtaSession(chip, HANDLES, dry_run=False)
            chip.session = sess
            probe = await sess.probe(check_bootguard_sector=True, read_chunk_size=240)
            assert probe.bootguard_sector_erased is False
            assert probe.bootguard_non_ff_count == 1
            assert probe.bootguard_first_non_ff_offset == 0

            img = make_synthetic_image(size=0x2400)
            with pytest.raises(ota.OtaSafetyError, match="0x73000..0x73FFF is NOT erased"):
                await sess.flash_image(
                    img,
                    probe,
                    write_chunk_size=240,
                    read_chunk_size=240,
                    expect_running_version=4,
                    expect_target_bank="B",
                    check_bootguard_sector=True,
                    packet_delay=0,
                )
            assert chip.erased_ranges == []
            assert not (set(chip.opcodes_seen) & {0x03, 0x04, 0x09})

        asyncio.run(_run())

    def test_readback_mismatch_aborts_before_0x09(self) -> None:
        async def _run() -> None:
            chip = FakeH6072OtaChip(
                running_bank="A",
                running_version=4,
                corrupt_after_stream_offset=0x1234,
            )
            sess = ota.ControllerOtaSession(chip, HANDLES, dry_run=False)
            chip.session = sess
            probe = await sess.probe()
            img = make_synthetic_image(size=0x2400)

            with pytest.raises(ota.OtaVerificationError, match="0x1234"):
                await sess.flash_image(
                    img,
                    probe,
                    write_chunk_size=240,
                    read_chunk_size=240,
                    expect_running_version=4,
                    expect_target_bank="B",
                    packet_delay=0,
                )
            # CRITICAL: 0x09 MUST NOT have been sent! Old header still intact!
            assert ota.OP_FINISH_REBOOT not in chip.opcodes_seen
            assert not chip.reboot_scheduled
            assert chip.flash[ota.BANK_B_BASE : ota.BANK_B_BASE + 0x100] == b"\xAA" * 0x100

        asyncio.run(_run())

    def test_flash_bank_b_direct_readback_and_protects_0x73000(self) -> None:
        async def _run() -> None:
            chip = FakeH6072OtaChip(running_bank="A", running_version=4)
            sess = ota.ControllerOtaSession(chip, HANDLES, dry_run=False)
            chip.session = sess
            probe = await sess.probe(check_bootguard_sector=True, read_chunk_size=240)
            img = make_synthetic_image(size=0x4500, fw_ver=0)

            res = await sess.flash_image(
                img,
                probe,
                write_chunk_size=240,
                read_chunk_size=240,
                expect_running_version=4,
                expect_target_bank="B",
                check_bootguard_sector=True,
                packet_delay=0,
            )
            assert res.target_bank == "B"
            assert res.storage_base == 0x3A000
            assert res.read_back_base == 0x3A000
            assert res.erased_end_addr == 0x3A000 + 0x5000
            assert res.expected_new_version == 5
            assert res.reboot_reply_received is True
            assert chip.reboot_scheduled is True

            # Verify 0x06 read-back used direct Bank B addresses 0x3A100..
            verify_reads = [a for a in chip.read_addrs if a < ota.BOOTGUARD_LOG_PHYS]
            assert verify_reads[0] == 0x3A100
            assert all(0x3A100 <= a < 0x3A000 + len(img) for a in verify_reads)

            # Verify 0x73000..0x73FFF was NEVER erased and remains 0xFF
            for lo, hi in chip.erased_ranges:
                assert hi <= ota.BOOTGUARD_LOG_PHYS
            assert chip.flash[0x73000:0x74000] == b"\xFF" * 0x1000
            assert chip.flash[0x74000:0x74100] == b"\x5C" * 0x100

            # Verify committed Bank B image matches img except +0x18 == 5
            expected_bank_b = bytearray(img)
            struct.pack_into("<I", expected_bank_b, ota.FW_VERSION_OFFSET, 5)
            assert bytes(chip.flash[0x3A000 : 0x3A000 + len(img)]) == bytes(expected_bank_b)

        asyncio.run(_run())

    def test_erase_bootguard_log_recovery_clears_stale_rollback_log(self) -> None:
        """After a BootGuard rollback the log still ends in 6 unconfirmed 0xFE bytes: a re-flashed Bank B
        would roll back again on its first boot. The opt-in recovery mode must clear exactly that."""

        async def _run() -> None:
            chip = FakeH6072OtaChip(running_bank="A", running_version=4)
            chip.flash[ota.BOOTGUARD_LOG_PHYS : ota.BOOTGUARD_LOG_PHYS + 6] = b"\xFE" * 6
            sess = ota.ControllerOtaSession(chip, HANDLES, dry_run=False)
            chip.session = sess
            probe = await sess.probe()
            img = make_synthetic_image(size=0x4500, fw_ver=0)

            res = await sess.flash_image(
                img,
                probe,
                write_chunk_size=240,
                read_chunk_size=240,
                expect_running_version=4,
                expect_target_bank="B",
                erase_bootguard_log=True,
                packet_delay=0,
            )
            assert res.erased_end_addr == ota.BANK_B_BASE + ota.BANK_SIZE
            assert chip.flash[0x73000:0x74000] == b"\xFF" * 0x1000
            assert chip.flash[0x74000:0x74100] == b"\x5C" * 0x100           # settings untouched
            assert all(lo >= ota.BANK_B_BASE and hi <= 0x74000 for lo, hi in chip.erased_ranges)
            assert chip.reboot_scheduled is True
            assert bytes(chip.flash[0x3A100 : 0x3A000 + len(img)]) == img[0x100:]

        asyncio.run(_run())

    def test_bank_a_refuses_anything_but_the_factory_image(self) -> None:
        """Both lamps run Bank B, so the next flash targets Bank A, the BootGuard fallback."""

        async def _run() -> None:
            chip = FakeH6072OtaChip(running_bank="B", running_version=5)
            sess = ota.ControllerOtaSession(chip, HANDLES, dry_run=False)
            chip.session = sess
            probe = await sess.probe()
            with pytest.raises(ota.OtaSafetyError, match="factory fallback"):
                await sess.flash_image(
                    make_synthetic_image(size=0x4500, fw_ver=0),
                    probe,
                    write_chunk_size=240,
                    read_chunk_size=240,
                    expect_running_version=5,
                    expect_target_bank="A",
                    packet_delay=0,
                )
            assert not (set(chip.opcodes_seen) & {0x03, 0x04, 0x09})

        asyncio.run(_run())

    def test_erase_bootguard_log_refuses_bank_a_target_and_check_flag(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _run() -> None:
            chip = FakeH6072OtaChip(running_bank="B", running_version=5)
            sess = ota.ControllerOtaSession(chip, HANDLES, dry_run=False)
            chip.session = sess
            probe = await sess.probe()
            img = make_synthetic_image(size=0x4500, fw_ver=0)
            monkeypatch.setattr(ota, "STOCK_SHA256", hashlib.sha256(img).hexdigest())
            kwargs = dict(
                write_chunk_size=240, read_chunk_size=240, expect_running_version=5, packet_delay=0
            )
            with pytest.raises(ota.OtaSafetyError, match="only allowed with Bank B"):
                await sess.flash_image(
                    img, probe, expect_target_bank="A", erase_bootguard_log=True, **kwargs
                )
            with pytest.raises(ota.OtaSafetyError, match="mutually exclusive"):
                await sess.flash_image(
                    img,
                    probe,
                    expect_target_bank="A",
                    erase_bootguard_log=True,
                    check_bootguard_sector=True,
                    **kwargs,
                )
            assert not (set(chip.opcodes_seen) & {0x03, 0x04, 0x09})

        asyncio.run(_run())

    def test_flash_bank_a_uses_0x80000_remap_read_alias(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def _run() -> None:
            chip = FakeH6072OtaChip(running_bank="B", running_version=5)
            sess = ota.ControllerOtaSession(chip, HANDLES, dry_run=False)
            chip.session = sess
            probe = await sess.probe()
            assert probe.target_bank == "A"
            assert probe.running_bank == "B"
            assert probe.read_back_base == 0x80000

            img = make_synthetic_image(size=0x4500, fw_ver=0)
            monkeypatch.setattr(ota, "STOCK_SHA256", hashlib.sha256(img).hexdigest())
            res = await sess.flash_image(
                img,
                probe,
                write_chunk_size=240,
                read_chunk_size=240,
                expect_running_version=5,
                expect_target_bank="A",
                packet_delay=0,
            )
            assert res.target_bank == "A"
            assert res.storage_base == 0x00000
            assert res.read_back_base == 0x80000
            assert res.expected_new_version == 6
            assert chip.reboot_scheduled is True

            # Every 0x06 verify read MUST use 0x80100.. (NOT 0x00100 which is remapped to Bank B!)
            assert chip.read_addrs[0] == 0x80100
            assert all(0x80100 <= a < 0x80000 + len(img) for a in chip.read_addrs)

            # Verify physical Bank A has the committed image with fw_version == 6
            expected_bank_a = bytearray(img)
            struct.pack_into("<I", expected_bank_a, ota.FW_VERSION_OFFSET, 6)
            assert bytes(chip.flash[0x00000 : len(img)]) == bytes(expected_bank_a)
            # BootGuard sector 0x73000 & settings 0x74000 untouched
            assert chip.flash[0x73000:0x74000] == b"\xFF" * 0x1000
            assert chip.flash[0x74000:0x74100] == b"\x5C" * 0x100

        asyncio.run(_run())

    def test_0x09_graceful_disconnect_and_crc_failure(self) -> None:
        async def _run() -> None:
            # Case A: chip drops BLE link immediately after 0x09 (fast reboot)
            chip = FakeH6072OtaChip(
                running_bank="A", running_version=4, disconnect_on_09_before_reply=True
            )
            sess = ota.ControllerOtaSession(
                chip, HANDLES, dry_run=False, disconnected_event=chip.disconnected_event
            )
            chip.session = sess
            probe = await sess.probe()
            img = make_synthetic_image(size=0x2400)
            res = await sess.flash_image(
                img,
                probe,
                write_chunk_size=240,
                read_chunk_size=240,
                expect_running_version=4,
                expect_target_bank="B",
                packet_delay=0,
            )
            assert res.reboot_reply_received is False
            assert chip.reboot_scheduled is True

            # Case B: chip reports non-zero result (CRC fail) on 0x09
            chip_fail = FakeH6072OtaChip(running_bank="A", running_version=4, force_09_crc_fail=True)
            sess_fail = ota.ControllerOtaSession(chip_fail, HANDLES, dry_run=False)
            chip_fail.session = sess_fail
            probe_fail = await sess_fail.probe()
            with pytest.raises(ota.OtaProtocolError, match="CRC/commit failure"):
                await sess_fail.flash_image(
                    img,
                    probe_fail,
                    write_chunk_size=240,
                    read_chunk_size=240,
                    expect_running_version=4,
                    expect_target_bank="B",
                    packet_delay=0,
                )

        asyncio.run(_run())

    def test_rejects_cmd_timeout_above_watchdog_guard_in_flash_mode(self) -> None:
        chip = FakeH6072OtaChip()
        with pytest.raises(ota.OtaSafetyError, match="os_timer_ota_cb"):
            ota.ControllerOtaSession(chip, HANDLES, dry_run=False, cmd_timeout=3.8)
        with pytest.raises(ota.OtaSafetyError, match="os_timer_ota_cb"):
            ota.ControllerOtaSession(chip, HANDLES, dry_run=False, cmd_timeout=5.0)
        # Default cmd_timeout is strictly < 3.8 s
        sess = ota.ControllerOtaSession(chip, HANDLES, dry_run=False)
        assert sess.cmd_timeout == ota.DEFAULT_CMD_TIMEOUT_S < ota.ACTIVE_SESSION_GAP_LIMIT_S

    def test_0x06_timeout_during_readback_aborts_without_retry_or_0x09(self) -> None:
        async def _run() -> None:
            chip = FakeH6072OtaChip(
                running_bank="A",
                running_version=4,
                drop_06_reply_at_addr=0x3A100 + 240,
            )
            sess = ota.ControllerOtaSession(
                chip, HANDLES, dry_run=False, cmd_timeout=0.05, retries=3
            )
            chip.session = sess
            probe = await sess.probe()
            img = make_synthetic_image(size=0x2400)

            with pytest.raises((TimeoutError, asyncio.TimeoutError)):
                await sess.flash_image(
                    img,
                    probe,
                    write_chunk_size=240,
                    read_chunk_size=240,
                    expect_running_version=4,
                    expect_target_bank="B",
                    packet_delay=0,
                )
            # Zero retry on active-session 0x06 timeout, and ZERO 0x09 sent!
            assert chip.read_addrs.count(0x3A100 + 240) == 1
            assert ota.OP_FINISH_REBOOT not in chip.opcodes_seen
            assert not chip.reboot_scheduled
            assert chip.flash[ota.BANK_B_BASE : ota.BANK_B_BASE + 0x100] == b"\xAA" * 0x100

        asyncio.run(_run())

    def test_watchdog_gap_during_readback_aborts_before_0x09(self) -> None:
        async def _run() -> None:
            clock = FakeClock()
            chip = FakeH6072OtaChip(
                running_bank="A",
                running_version=4,
                stall_on_read_addr=0x3A100 + 240,
                stall_delta_s=3.85,
                clock=clock,
            )
            sess = ota.ControllerOtaSession(chip, HANDLES, dry_run=False, clock=clock)
            chip.session = sess
            probe = await sess.probe()
            img = make_synthetic_image(size=0x2400)

            with pytest.raises(ota.OtaSafetyError, match="os_timer_ota_cb"):
                await sess.flash_image(
                    img,
                    probe,
                    write_chunk_size=240,
                    read_chunk_size=240,
                    expect_running_version=4,
                    expect_target_bank="B",
                    packet_delay=0,
                )
            assert ota.OP_FINISH_REBOOT not in chip.opcodes_seen
            assert not chip.reboot_scheduled
            assert chip.flash[ota.BANK_B_BASE : ota.BANK_B_BASE + 0x100] == b"\xAA" * 0x100

        asyncio.run(_run())

    def test_watchdog_gap_right_before_0x09_refuses_to_send_0x09(self) -> None:
        async def _run() -> None:
            clock = FakeClock()
            chip = FakeH6072OtaChip(running_bank="A", running_version=4, clock=clock)
            sess = ota.ControllerOtaSession(chip, HANDLES, dry_run=False, clock=clock)
            chip.session = sess
            probe = await sess.probe()
            img = make_synthetic_image(size=0x2400)
            info = ota.validate_image(img)

            await sess.erase_target_bank(info, probe.storage_base)
            await sess.start_stream(info)
            await sess.stream_image(img, 240, packet_delay=0)
            await sess.verify_written_body(img, probe.read_back_base, 240)

            # Simulate >= 3.8 s stall (and verify chip 5.0 s watchdog wipe scenario too!)
            clock.advance(5.1)
            chip._check_chip_watchdog()
            assert chip.first_block_buf is None  # Chip wiped first_block_buf!

            with pytest.raises(ota.OtaSafetyError, match="os_timer_ota_cb"):
                await sess.finish_and_reboot()
            # CRITICAL: 0x09 MUST NOT be sent (would have skipped CRC & rebooted into old header + new body!)
            assert ota.OP_FINISH_REBOOT not in chip.opcodes_seen
            assert not chip.reboot_scheduled
            assert chip.flash[ota.BANK_B_BASE : ota.BANK_B_BASE + 0x100] == b"\xAA" * 0x100

        asyncio.run(_run())

    def test_lost_window_ack_aborts_immediately_with_zero_retries_and_zero_0x09(self) -> None:
        async def _run() -> None:
            for drop_idx in (10, ota.STREAM_LAST_PACKET_IDX):
                chip = FakeH6072OtaChip(
                    running_bank="A",
                    running_version=4,
                    drop_ack_once_at_idx=drop_idx,
                )
                sess = ota.ControllerOtaSession(
                    chip, HANDLES, dry_run=False, cmd_timeout=0.05, retries=3
                )
                chip.session = sess
                probe = await sess.probe()
                img = make_synthetic_image(size=0x2400)

                with pytest.raises((TimeoutError, asyncio.TimeoutError)):
                    await sess.flash_image(
                        img,
                        probe,
                        write_chunk_size=240,
                        read_chunk_size=240,
                        expect_running_version=4,
                        expect_target_bank="B",
                        packet_delay=0,
                    )
                # Every streamed packet MUST be sent at most once (zero retries!)
                assert len(chip.stream_pkt_indices_seen) == len(set(chip.stream_pkt_indices_seen))
                assert ota.OP_FINISH_REBOOT not in chip.opcodes_seen
                assert not chip.reboot_scheduled
                assert chip.flash[ota.BANK_B_BASE : ota.BANK_B_BASE + 0x100] == b"\xAA" * 0x100

        asyncio.run(_run())

    def test_lost_mid_window_packet_aborts_immediately_with_zero_retries_and_zero_0x09(self) -> None:
        async def _run() -> None:
            chip = FakeH6072OtaChip(
                running_bank="A",
                running_version=4,
                drop_stream_packet_idx=5,
            )
            sess = ota.ControllerOtaSession(
                chip,
                HANDLES,
                dry_run=False,
                cmd_timeout=2.5,
                retries=3,
                disconnected_event=chip.disconnected_event,
            )
            chip.session = sess
            probe = await sess.probe()
            img = make_synthetic_image(size=0x2400)

            with pytest.raises(ota.OtaProtocolError, match="BLE link disconnected"):
                await sess.flash_image(
                    img,
                    probe,
                    write_chunk_size=240,
                    read_chunk_size=240,
                    expect_running_version=4,
                    expect_target_bank="B",
                    packet_delay=0,
                )
            # Chip hit OTA_ADDR_ERROR on idx=6 and disconnected -> session aborted immediately on idx=7
            assert chip.stream_pkt_indices_seen == [1, 2, 3, 4, 5, 6]
            assert ota.OP_FINISH_REBOOT not in chip.opcodes_seen
            assert not chip.reboot_scheduled

        asyncio.run(_run())

    def test_ble_disconnect_during_wait_aborts_immediately(self) -> None:
        async def _run() -> None:
            import time as _time

            chip = FakeH6072OtaChip(
                running_bank="A",
                running_version=4,
                drop_ack_once_at_idx=10,
            )
            sess = ota.ControllerOtaSession(
                chip,
                HANDLES,
                dry_run=False,
                cmd_timeout=2.5,
                disconnected_event=chip.disconnected_event,
            )
            chip.session = sess
            probe = await sess.probe()
            img = make_synthetic_image(size=0x2400)

            async def _drop_soon() -> None:
                await asyncio.sleep(0.03)
                chip.disconnected_event.set()

            dropper = asyncio.create_task(_drop_soon())
            t0 = _time.monotonic()
            with pytest.raises(ota.OtaProtocolError, match="BLE link disconnected"):
                await sess.flash_image(
                    img,
                    probe,
                    write_chunk_size=240,
                    read_chunk_size=240,
                    expect_running_version=4,
                    expect_target_bank="B",
                    packet_delay=0,
                )
            elapsed = _time.monotonic() - t0
            await dropper
            # Aborted immediately on disconnect, NOT after 2.5 s cmd_timeout!
            assert elapsed < 0.5
            assert ota.OP_FINISH_REBOOT not in chip.opcodes_seen

        asyncio.run(_run())

    def test_keys_file_loading_and_cli_defaults_to_dry_run(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        secret = "SUPER_SECRET_BASE64_NOISE_PSK=="
        # Plain keys file
        p1 = tmp_path / "plain.key"
        p1.write_text(f"{secret}\n", encoding="utf-8")
        assert ota.load_noise_psk(keys_file=str(p1)) == secret

        # KEY=VALUE file
        p2 = tmp_path / "env.keys"
        p2.write_text(f"# comment\nPROXY_PSK={secret}\n", encoding="utf-8")
        assert ota.load_noise_psk(keys_file=str(p2)) == secret

        # JSON keys file
        p3 = tmp_path / "keys.json"
        p3.write_text(json.dumps({"192.168.1.50": secret}), encoding="utf-8")
        assert ota.load_noise_psk(keys_file=str(p3), proxy_host="192.168.1.50") == secret

        # CLI defaults to dry-run and offline image validation succeeds without BLE
        img_path = tmp_path / "test.bin"
        img_path.write_bytes(make_synthetic_image(size=0x2400))
        parser = ota.build_arg_parser()
        args = parser.parse_args(["--image", str(img_path)])
        assert args.dry_run is True
        assert args.flash is False
        rc = ota.main(["--image", str(img_path)])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Pre-flight Image Validation: PASS" in out
        assert secret not in out


# ==============================================================================
# 3. Real Stock Binary Unicorn Verification (app_otas_recv_data @ 0x01000574)
# ==============================================================================


class TestRealStockBinaryUnicorn:
    """Executes REAL ARM Thumb-2 code of stock H6072 SW 2.04.10 `app_otas_recv_data` (`0x01000574`)
    and `app_otas_read_data` (`0x01000540`) + real 128 KiB mask ROM + real `RomBoot`."""

    @staticmethod
    def _build_unicorn_ota_transport(
        rom: bytes,
        flash: bytearray,
        *,
        running_bank: str,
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

        FLASH_SIZE = 0x80000
        ROM_SIZE = 0x20000
        IMAGE_BASE = 0x01000000
        SRAM_BASE = 0x20000000
        SRAM_SIZE = 0xC000
        HEAP_BASE = 0x30000000
        HEAP_SIZE = 0x100000
        STACK_TOP = 0x2000BFF0
        SENTINEL = 0x0FF00100

        SCATTER_SECTIONS = (
            (0x0103224C, 0x20000BB0, 0x200037C8 - 0x20000BB0),
            (0x01034E64, 0x20003800, 0x20004030 - 0x20003800),
        )
        BSS_RANGE = (0x20004030, 0x2000611C - 0x20004030)

        class UnicornOtaTransport:
            def __init__(self) -> None:
                self.flash = flash
                self.running_bank = running_bank
                self.session: ota.ControllerOtaSession | None = None
                self.heap_ptr = HEAP_BASE
                self.reboot_timer_started = False
                self.disconnected = False
                self.erased_sectors: list[int] = []
                self.page_erases: list[int] = []
                self.notifications: list[bytes] = []

                uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
                self.uc = uc
                uc.mem_map(0, ROM_SIZE)
                uc.mem_write(0, rom)
                # Map 1 MiB XIP window: 0x01000000..0x0107FFFF (with remap) + 0x01080000..0x010FFFFF (wrap alias)
                uc.mem_map(IMAGE_BASE, 0x100000)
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
                uc.mem_write(0x50000014, struct.pack("<III", r_base, r_size, r_tgt))
                self._sync_xip(remap_size=r_size)

                active_img = (
                    bytes(flash[ota.BANK_B_BASE : ota.BANK_B_BASE + ota.BANK_SIZE])
                    if running_bank == "B"
                    else bytes(flash[0 : ota.BANK_SIZE])
                )
                # ROM copies active jump_table_t (0x00..0x5F) to 0x20000080; system_option byte (+0x5D) = 1 (internal flash)
                uc.mem_write(0x20000080, active_img[:0x60])
                if (uc.mem_read(0x200000DD, 1)[0] & 3) != 1:
                    uc.mem_write(0x200000DD, bytes([uc.mem_read(0x200000DD, 1)[0] | 1]))

                for src, dst, ln in SCATTER_SECTIONS:
                    off = src - IMAGE_BASE
                    uc.mem_write(dst, active_img[off : off + ln])
                uc.mem_write(BSS_RANGE[0], bytes(BSS_RANGE[1]))

                # Initial BLE connect state (mirrors 0x010003D4 called on BLE connect)
                uc.mem_write(0x2000404C, b"\x01")  # ota_notify_enabled = 1
                uc.mem_write(0x20004050, b"\x01")  # first_pkt_flag = 1
                uc.mem_write(0x20005D44, b"\x0A")  # pending ff00 read op = idle (0x0A)

                uc.hook_add(UC_HOOK_CODE, self._code_hook)
                uc.hook_add(UC_HOOK_MEM_WRITE, self._sysctrl_write, begin=0x50000014, end=0x5000001B)

            def _sync_xip(self, *, remap_size: int) -> None:
                # 0x01000000..0x0107FFFF: physical flash, with 0x00000..0x39FFF remapped to Bank B when remap_size == 0x3A000
                self.uc.mem_write(IMAGE_BASE, bytes(self.flash))
                if remap_size == ota.BANK_SIZE:
                    self.uc.mem_write(
                        IMAGE_BASE,
                        bytes(self.flash[ota.BANK_B_BASE : ota.BANK_B_BASE + ota.BANK_SIZE]),
                    )
                # 0x01080000..0x010FFFFF: 512 KiB SPI wrap alias (always unremapped physical flash!)
                self.uc.mem_write(IMAGE_BASE + FLASH_SIZE, bytes(self.flash))

            def _sync_xip_slice(self, phys: int, length: int, *, remap_size: int) -> None:
                chunk = bytes(self.flash[phys : phys + length])
                # Always update 512 KiB wrap alias (unremapped)
                self.uc.mem_write(IMAGE_BASE + FLASH_SIZE + phys, chunk)
                if remap_size == ota.BANK_SIZE:
                    # Physical 0x3A000..0x73FFF is visible BOTH at 0x0103A000+ AND remapped at 0x01000000+
                    if phys >= ota.BANK_B_BASE:
                        self.uc.mem_write(IMAGE_BASE + phys, chunk)
                        if phys < 2 * ota.BANK_SIZE:
                            end = min(phys + length, 2 * ota.BANK_SIZE)
                            self.uc.mem_write(
                                IMAGE_BASE + (phys - ota.BANK_B_BASE),
                                bytes(self.flash[phys:end]),
                            )
                    # Physical 0x00000..0x39FFF is hidden behind Bank B at 0x01000000..0x01039FFF!
                else:
                    self.uc.mem_write(IMAGE_BASE + phys, chunk)

            def _sysctrl_write(self, uc: Any, access: int, addr: int, size: int, value: int, _ud: Any) -> None:
                if addr == 0x50000018:
                    new_sz = value & 0xFFFFFFFF
                    if new_sz == ota.BANK_SIZE:
                        uc.mem_write(
                            IMAGE_BASE,
                            bytes(self.flash[ota.BANK_B_BASE : ota.BANK_B_BASE + ota.BANK_SIZE]),
                        )
                    else:
                        uc.mem_write(IMAGE_BASE, bytes(self.flash[0 : ota.BANK_SIZE]))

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

                # Capture ff02 notify in app_otas_send_data (0x010002D8(conidx, data, len))
                if addr == 0x010002D8:
                    payload = bytes(uc.mem_read(r1, r2))
                    self.notifications.append(payload)
                    assert self.session is not None
                    self.session.on_ota_notify(payload)
                    self._ret(uc, 0)
                    return

                # ROM / SDK stubs that don't affect OTA flash/CRC logic
                if addr in (0x00003758, 0x200035F8):  # co_printf
                    self._ret(uc, 0)
                    return
                if addr in (0x0000A4CC, 0x20003668):  # ke_malloc(size, type)
                    self._ret(uc, self._alloc(r0))
                    return
                if addr in (0x0000A3A4, 0x200036F0):  # ke_free(ptr)
                    self._ret(uc, 0)
                    return
                if addr == 0x00002268:  # get_boot_type -> internal flash (1)
                    self._ret(uc, 1)
                    return
                if addr in (0x0101C3CC, 0x0101A7B8, 0x0101C190, 0x0101A784, 0x0100108A, 0x0001C670):
                    self._ret(uc, 0)
                    return
                if addr == 0x0101C1B2:  # gatt_get_mtu -> 247
                    self._ret(uc, 247)
                    return
                if addr == 0x0101C304:  # gap_disconnect_req
                    self.disconnected = True
                    self._ret(uc, 0)
                    return
                if addr in (0x0101AE24, 0x0101AED8, 0x0101AE8C):  # os_timer_init/stop/destroy
                    self._ret(uc, 0)
                    return
                if addr == 0x0101AF50:  # os_timer_start(timer, ms, repeat)
                    if r0 == 0x20004088 and r1 == 0x64:
                        self.reboot_timer_started = True
                    self._ret(uc, 0)
                    return

                # Low-level hardware QSPI / IRQ / cache helpers called by real SRAM flash code
                if addr in (0x20000B60, 0x20002DD8, 0x20002E5C, 0x20001B20, 0x20003790, 0x200036B0):
                    self._ret(uc, 0)
                    return
                if addr == 0x20002D58:  # flash_page_erase(addr) — 256-byte page erase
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
                        self.flash[r0 + i] &= b  # Real NOR 1->0 bit-clear!
                    remap_sz = struct.unpack("<I", uc.mem_read(0x50000018, 4))[0]
                    self._sync_xip_slice(r0, r1, remap_size=remap_sz)
                    self._ret(uc, 0)
                    return
                if addr == 0x200015E0:  # SRAM flash_read(offset, len, dst_ptr) used by 0x20000CB8 CRC
                    # Runs with remap disabled by 0x20000CB8 -> reads physical flash[r0:r0+r1]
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

            async def write_descriptor(self, handle: int, data: bytes) -> None:
                assert handle == HANDLES.ota_notify_cccd

            async def write_char(self, handle: int, data: bytes, response: bool) -> None:
                assert handle == HANDLES.ota_write
                assert response is False
                rx_buf = 0x20006800
                self.uc.mem_write(rx_buf, bytes(data) + b"\x00" * 16)
                self._call(0x01000574, 0, rx_buf, len(data))
                assert not self.disconnected, "Stock firmware called gap_disconnect_req!"

            async def read_char(self, handle: int) -> bytes:
                assert handle == HANDLES.ota_read
                tx_buf = 0x20006400
                n = self._call(0x01000540, 0, tx_buf)
                return bytes(self.uc.mem_read(tx_buf, n))

        return UnicornOtaTransport()

    def test_e2e_bank_a_to_bank_b_and_back_with_real_stock_otas_and_rom_boot(self) -> None:
        pytest.importorskip("unicorn")
        pytest.importorskip("keystone")
        if not H6072_STOCK_PATH.exists() or not H6072_ROM_PATH.exists():
            pytest.skip("H6072 stock image or ROM dump not present")

        import controller_patch_h6072 as patcher
        from controller_sim.rom import RomBoot

        stock = H6072_STOCK_PATH.read_bytes()
        rom = H6072_ROM_PATH.read_bytes()
        patched, _ = patcher.patch_image(stock)

        # Build realistic 512 KiB flash:
        #   Bank A = stock 2.04.10 (fw_ver = 4)
        #   Bank B = old stock 2.04.10 (fw_ver = 3), BootGuard sector 0x73000..0x73FFF erased (0xFF)
        #   Settings 0x74000..0x7FFFF = sentinel pattern
        flash = bytearray(b"\xFF" * 0x80000)
        flash[0x00000 : len(stock)] = stock
        struct.pack_into("<I", flash, 0x00018, 4)
        flash[0x3A000 : 0x3A000 + len(stock)] = stock
        struct.pack_into("<I", flash, 0x3A018, 3)
        flash[0x74000:0x74100] = bytes(range(256))

        bank_a_before = bytes(flash[0x00000:0x3A000])
        settings_before = bytes(flash[0x74000:0x80000])

        # --- Phase 1: Running Bank A (ver=4) -> Flash REAL BootGuard + Patch 2 into Bank B (0x3A000) ---
        emu_a = self._build_unicorn_ota_transport(rom, flash, running_bank="A")
        sess_a = ota.ControllerOtaSession(emu_a, HANDLES, dry_run=False)
        emu_a.session = sess_a

        async def _phase1() -> ota.FlashResult:
            probe = await sess_a.probe(check_bootguard_sector=True, read_chunk_size=240)
            assert probe.storage_base == 0x3A000
            assert probe.target_bank == "B"
            assert probe.running_version == 4
            assert probe.bootguard_sector_erased is True
            return await sess_a.flash_image(
                patched,
                probe,
                write_chunk_size=240,
                read_chunk_size=240,
                expect_running_version=4,
                expect_target_bank="B",
                check_bootguard_sector=True,
                packet_delay=0,
            )

        res1 = asyncio.run(_phase1())
        assert res1.target_bank == "B"
        assert res1.expected_new_version == 5
        assert res1.reboot_reply_received is True
        assert emu_a.reboot_timer_started is True

        # BootGuard sector 0x73000..0x73FFF MUST NOT have been erased or written!
        assert 0x73000 not in emu_a.erased_sectors
        assert all(s < 0x73000 for s in emu_a.erased_sectors)
        assert bytes(flash[0x73000:0x74000]) == b"\xFF" * 0x1000
        # Bank A and settings 0x74000+ MUST be 100% untouched!
        assert bytes(flash[0x00000:0x3A000]) == bank_a_before
        assert bytes(flash[0x74000:0x80000]) == settings_before
        # Bank B MUST match patched image byte-for-byte with auto-bumped fw_ver = 5!
        expected_b = bytearray(patched)
        struct.pack_into("<I", expected_b, ota.FW_VERSION_OFFSET, 5)
        assert bytes(flash[0x3A000 : 0x3A000 + len(patched)]) == bytes(expected_b)

        # Verify REAL 128 KiB ROM bootloader selects Bank B (ver=5 > ver=4)!
        boot1 = RomBoot(rom, bytes(flash)).locate_image()
        assert boot1.bank == "B"
        assert boot1.remap.size == ota.BANK_SIZE
        assert boot1.remap.target == 0x0103A000

        # --- Phase 2: Running Bank B (ver=5, remap ACTIVE!) -> Flash REAL stock 2.04.10 into Bank A (0x00000) ---
        bank_b_before = bytes(flash[0x3A000:0x74000])
        emu_b = self._build_unicorn_ota_transport(rom, flash, running_bank="B")
        sess_b = ota.ControllerOtaSession(emu_b, HANDLES, dry_run=False)
        emu_b.session = sess_b

        async def _phase2() -> ota.FlashResult:
            probe = await sess_b.probe(check_bootguard_sector=True, read_chunk_size=240)
            assert probe.storage_base == 0x00000
            assert probe.target_bank == "A"
            assert probe.running_bank == "B"
            assert probe.running_version == 5
            assert probe.read_back_base == 0x80000
            assert probe.bootguard_sector_erased is True
            return await sess_b.flash_image(
                stock,
                probe,
                write_chunk_size=240,
                read_chunk_size=240,
                expect_running_version=5,
                expect_target_bank="A",
                check_bootguard_sector=True,
                packet_delay=0,
            )

        res2 = asyncio.run(_phase2())
        assert res2.target_bank == "A"
        assert res2.read_back_base == 0x80000
        assert res2.expected_new_version == 6
        assert res2.reboot_reply_received is True
        assert emu_b.reboot_timer_started is True

        # Bank B (including BootGuard log 0x73000) and settings MUST be 100% untouched!
        assert bytes(flash[0x3A000:0x74000]) == bank_b_before
        assert bytes(flash[0x74000:0x80000]) == settings_before
        # Bank A MUST match stock image byte-for-byte with auto-bumped fw_ver = 6!
        expected_a = bytearray(stock)
        struct.pack_into("<I", expected_a, ota.FW_VERSION_OFFSET, 6)
        assert bytes(flash[0x00000 : len(stock)]) == bytes(expected_a)

        # Verify REAL 128 KiB ROM bootloader now selects Bank A (ver=6 > ver=5)!
        boot2 = RomBoot(rom, bytes(flash)).locate_image()
        assert boot2.bank == "A"
        assert boot2.remap.size == 0
