"""Unit tests for tools/controller_backup.py read-only allow-list and backup protocol."""

from __future__ import annotations

import asyncio
import hashlib
import struct
from pathlib import Path

import pytest

from tools import controller_backup as cb


# --- Fake Freqchip BLE peripheral matching stock H6072 / H60B0 firmware behavior ---


class FakeFreqchipTransport:
    """In-memory BLE peripheral modelling both plain (H6072) and encrypted (H60B0) OTA."""

    def __init__(
        self,
        flash: bytes,
        rom: bytes,
        mode: str,
        bootstrap_key: bytes | None = None,
        session_key: bytes | None = None,
        inactive_bank: int = 0x3A000,
        running_ver: int = 2,
    ) -> None:
        self.flash = flash
        self.rom = rom
        self.mode = mode
        self.bootstrap_codec = cb.GoveeBleCodec(bootstrap_key) if bootstrap_key else None
        self.active_codec = self.bootstrap_codec
        self.session_key = session_key or bytes(range(0x10, 0x20))
        self.inactive_bank = inactive_bank
        self.running_ver = running_ver

        self.handles = cb.GattHandles(
            ota_write=0x0021,
            ota_notify=0x001B,
            ota_notify_cccd=0x001C,
            ota_read=0x001F,
            ota_version=0x0019,
            ctrl_write=0x0014 if mode == "encrypted" else None,
            ctrl_notify=0x0010 if mode == "encrypted" else None,
            ctrl_notify_cccd=0x0011 if mode == "encrypted" else None,
        )
        self.session: cb.ControllerBackupSession | None = None
        self.pending_op: int = 0x0A
        self.pending_addr: int = 0
        self.pending_len: int = 0
        self.writes: list[tuple[int, bytes]] = []
        self.desc_writes: list[tuple[int, bytes]] = []
        self.corrupt_next_reads: set[int] = set()
        self.read_call_count: int = 0

    def _decode_in(self, data: bytes) -> bytes:
        if self.mode == "encrypted":
            assert self.active_codec is not None
            return self.active_codec.decrypt(data)
        return data

    def _encode_out(self, data: bytes) -> bytes:
        if self.mode == "encrypted":
            assert self.active_codec is not None
            return self.active_codec.encrypt(data)
        return data

    async def write_descriptor(self, handle: int, data: bytes) -> None:
        self.desc_writes.append((handle, bytes(data)))

    async def write_char(self, handle: int, data: bytes, response: bool) -> None:
        self.writes.append((handle, bytes(data)))
        assert self.session is not None
        plain = self._decode_in(bytes(data))

        if handle == self.handles.ctrl_write:
            assert len(plain) == 20 and cb.xor_checksum(plain[:19]) == plain[19]
            if plain[:2] == b"\xe7\x01":
                body = b"\xe7\x01" + self.session_key + b"\x00"
                reply = body + bytes([cb.xor_checksum(body)])
                self.session.on_ctrl_notify(self._encode_out(reply))
            elif plain[:2] == b"\xe7\x02":
                body = b"\xe7\x02" + bytes(17)
                reply = body + bytes([cb.xor_checksum(body)])
                self.session.on_ctrl_notify(self._encode_out(reply))
                self.active_codec = cb.GoveeBleCodec(self.session_key)
            else:
                raise AssertionError(f"Unexpected control write: {plain.hex()}")
            return

        assert handle == self.handles.ota_write
        op = plain[0]
        if op == cb.OP_GET_STORAGE_TYPE:
            resp = struct.pack("<BBHB", 0, op, 1, 0x10)
        elif op == cb.OP_GET_TARGET_BASE:
            resp = struct.pack("<BBHI", 0, op, 4, self.inactive_bank)
        elif op == cb.OP_GET_FW_VERSION:
            resp = struct.pack("<BBHI", 0, op, 4, self.running_ver)
        elif op in (cb.OP_READ_FLASH, cb.OP_READ_MEMORY):
            _, _pkt_len, addr, length = struct.unpack("<BHIH", plain)
            if length <= cb.INLINE_READ_MAX:
                blob = self._slice(op, addr, length)
                resp = struct.pack("<BBHIH", 0, op, 6 + length, addr, length) + blob
            else:
                self.pending_op = op
                self.pending_addr = addr
                self.pending_len = length
                resp = struct.pack("<BBHIH", 0, op, 6, addr, length)
        else:
            raise AssertionError(f"Forbidden opcode reached peripheral: 0x{op:02X}")

        self.session.on_ota_notify(self._encode_out(resp))

    def _slice(self, op: int, addr: int, length: int) -> bytes:
        src = self.flash if op == cb.OP_READ_FLASH else self.rom
        # Flash wraps modulo chip size (e.g. 512 KiB SPI flash)
        if op == cb.OP_READ_FLASH:
            off = addr % len(src)
            return src[off : off + length]
        return src[addr : addr + length]

    async def read_char(self, handle: int) -> bytes:
        if handle == self.handles.ota_version:
            return b"\x02\x04\x10"
        assert handle == self.handles.ota_read
        self.read_call_count += 1
        op = self.pending_op
        # Real firmware resets pending op to 0x0A after one ff00 read (0x0100055e / 0x0102ff5e).
        self.pending_op = 0x0A
        if op not in (cb.OP_READ_FLASH, cb.OP_READ_MEMORY):
            return b""
        data = bytearray(self._slice(op, self.pending_addr, self.pending_len))
        if self.read_call_count in self.corrupt_next_reads:
            data[0] ^= 0xFF
        return bytes(data)


# --- 1. Hard read-only allow-list tests ---


def test_ota_allow_list_blocks_all_write_erase_update_and_reset_opcodes() -> None:
    # Allowed read-only opcodes
    for op in (0x00, 0x01, 0x02):
        cb.validate_ota_command(cb.build_ota_query(op))
    for op in (0x06, 0x08):
        cb.validate_ota_command(cb.build_ota_read(op, 0x1000, 240))

    # Every other opcode 0x00..0xFF must be blocked, especially 03/04/05/07/09
    for op in range(256):
        if op in cb.ALLOWED_OTA_READ_OPCODES:
            continue
        with pytest.raises(cb.ReadOnlyViolation):
            cb.validate_ota_command(bytes([op]))
        with pytest.raises(cb.ReadOnlyViolation):
            cb.validate_ota_command(struct.pack("<BHIH", op, 9, 0, 16))

    # Empty, wrong lengths, oversized reads, and streaming chunks must be blocked
    for bad in (
        b"",
        b"\x00\x00",
        b"\x01\x06\x00",
        b"\x06\x09\x00\x00\x00\x00\x00",  # too short
        struct.pack("<BHIH", 0x06, 8, 0, 16),  # wrong pkt_len
        struct.pack("<BHIH", 0x06, 9, 0, 0),  # zero read
        struct.pack("<BHIH", 0x06, 9, 0, cb.MAX_CHUNK_SIZE + 1),  # too large
        struct.pack("<H", 1) + b"\xaa" * 220,  # data stream chunk
        struct.pack("<H", 0xFFF0) + b"\xaa" * 84,  # final stream chunk
    ):
        with pytest.raises(cb.ReadOnlyViolation):
            cb.validate_ota_command(bad)


def test_gate_blocks_forbidden_writes_before_touching_transport() -> None:
    key = bytes(range(16))
    transport = FakeFreqchipTransport(b"\x00" * 4096, b"\x00" * 4096, mode="encrypted", bootstrap_key=key)
    gate = cb.ReadOnlyGattGate(transport, transport.handles, mode="encrypted", codec=cb.GoveeBleCodec(key))

    async def _run() -> None:
        # Forbidden OTA opcodes never hit the wire
        for bad_cmd in (
            b"\x03\x09\x00\x00\x10\x00\x00",  # erase
            b"\x04\x09\x00\x00\x10\x00\x00",  # start transfer
            b"\x05",  # write
            struct.pack("<BHIH", 0x07, 9, 0x20004000, 4) + b"abcd",  # write RAM
            b"\x09",  # finish/reboot
        ):
            with pytest.raises(cb.ReadOnlyViolation):
                await gate.send_ota_read_command(bad_cmd)

        # Forbidden control frames (lamp power/color/factory) never hit the wire
        for prefix in (b"\x33\x01", b"\x33\x04", b"\x33\x05", b"\x33\x30", b"\x33\xff", b"\xa1\x11"):
            raw = prefix + bytes(17)
            frame = raw + bytes([cb.xor_checksum(raw)])
            with pytest.raises(cb.ReadOnlyViolation):
                await gate.send_handshake(frame)

        # Bad CCCD handle or non-notify descriptor write blocked
        with pytest.raises(cb.ReadOnlyViolation):
            await gate.set_cccd(0x9999, True)
        with pytest.raises(cb.ReadOnlyViolation):
            cb.validate_cccd_write(b"\x02\x00")

        assert transport.writes == []
        assert transport.desc_writes == []

    asyncio.run(_run())


def test_plain_mode_rejects_handshake_and_session_key() -> None:
    transport = FakeFreqchipTransport(b"\x00" * 4096, b"\x00" * 4096, mode="plain")
    gate = cb.ReadOnlyGattGate(transport, transport.handles, mode="plain")

    async def _run() -> None:
        with pytest.raises(cb.ReadOnlyViolation):
            await gate.send_handshake(cb.build_handshake_frame(0x01))
        with pytest.raises(cb.ReadOnlyViolation):
            gate.set_session_key(bytes(16))

    asyncio.run(_run())


# --- 2. Codec and MTU chunk sizing ---


def test_govee_ble_codec_roundtrip_all_lengths() -> None:
    codec = cb.GoveeBleCodec(bytes.fromhex("00112233445566778899aabbccddeeff"))
    for length in (0, 1, 9, 15, 16, 17, 20, 31, 32, 45):
        pt = bytes((i * 37 + 13) & 0xFF for i in range(length))
        ct = codec.encrypt(pt)
        assert len(ct) == length
        if length > 0:
            assert ct != pt
        assert codec.decrypt(ct) == pt


def test_choose_chunk_size_respects_mtu() -> None:
    assert cb.choose_chunk_size(512, 0) == 480
    assert cb.choose_chunk_size(247, 0) == 240
    assert cb.choose_chunk_size(23, 0) == 16
    assert cb.choose_chunk_size(247, 128) == 128
    with pytest.raises(ValueError):
        cb.choose_chunk_size(512, cb.MAX_CHUNK_SIZE + 1)


# --- 3. End-to-end plain (H6072) and encrypted (H60B0) backup sessions ---


@pytest.mark.parametrize("mode", ["plain", "encrypted"])
def test_probe_and_verified_region_backup_with_retry_and_resume(tmp_path: Path, mode: str) -> None:
    flash = bytes((i * 17 + 3) & 0xFF for i in range(2048))
    rom = bytes((i * 29 + 7) & 0xFF for i in range(1024))
    key = bytes.fromhex("0102030405060708090a0b0c0d0e0f10") if mode == "encrypted" else None

    transport = FakeFreqchipTransport(
        flash=flash,
        rom=rom,
        mode=mode,
        bootstrap_key=key,
        inactive_bank=0x3A000,
        running_ver=2,
    )
    codec = cb.GoveeBleCodec(key) if key else None
    gate = cb.ReadOnlyGattGate(transport, transport.handles, mode=mode, codec=codec)
    session = cb.ControllerBackupSession(gate, cmd_timeout=2.0, retries=3)
    transport.session = session

    async def _run() -> None:
        if mode == "encrypted":
            sess_key = await session.perform_handshake()
            assert sess_key == transport.session_key

        probe = await session.probe()
        assert probe["storage_type"] == 0x10
        assert probe["inactive_bank_base"] == 0x3A000
        assert probe["running_fw_version_counter"] == 2
        assert probe["flash_0x000000_16b"] == flash[:16].hex()
        assert probe["flash_wraps_at_512k"] is True
        assert probe["rom_0x00000000_16b"] == rom[:16].hex()

        # Inline read (<= 10 bytes) works without calling ff00
        inline = await session.read_chunk_verified(cb.OP_READ_FLASH, 32, 8)
        assert inline == flash[32:40]

        # Inject a single transient corruption during the upcoming flash read; double-read catches & retries
        transport.corrupt_next_reads.add(transport.read_call_count + 1)
        flash_out = tmp_path / f"flash_{mode}.bin"
        digest = await session.read_region(
            opcode=cb.OP_READ_FLASH,
            start=0,
            size=len(flash),
            chunk_size=240,
            out_path=flash_out,
        )
        assert flash_out.read_bytes() == flash
        assert digest == hashlib.sha256(flash).hexdigest()

        # Resume from a partial ROM file
        rom_out = tmp_path / f"rom_{mode}.bin"
        part = rom_out.with_suffix(".bin.part")
        part.write_bytes(rom[:480])
        rom_digest = await session.read_region(
            opcode=cb.OP_READ_MEMORY,
            start=0,
            size=len(rom),
            chunk_size=240,
            out_path=rom_out,
            resume=True,
        )
        assert rom_out.read_bytes() == rom
        assert rom_digest == hashlib.sha256(rom).hexdigest()
        assert not part.exists()

    asyncio.run(_run())


def test_persistent_double_read_mismatch_fails_cleanly() -> None:
    flash = bytes(range(256)) * 2
    transport = FakeFreqchipTransport(flash=flash, rom=flash, mode="plain")
    gate = cb.ReadOnlyGattGate(transport, transport.handles, mode="plain")
    session = cb.ControllerBackupSession(gate, cmd_timeout=1.0, retries=2)
    transport.session = session
    # Corrupt every first pass of each attempt (reads 1 and 3)
    transport.corrupt_next_reads.update({1, 3})

    async def _run() -> None:
        with pytest.raises(cb.BackupError, match="Double-read mismatch"):
            await session.read_chunk_verified(cb.OP_READ_FLASH, 0, 240)

    asyncio.run(_run())
