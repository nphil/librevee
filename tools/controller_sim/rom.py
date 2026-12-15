"""The real mask ROM of the light controller (FR801xH, 128 KB, read over BLE with command 08) in
Unicorn: the boot decision and the serial-boot handshake, run as the ROM's own code.

Nothing here talks to hardware. The flash is a byte string mapped at 0x01000000; peripherals are
plain memory plus the few behaviours the ROM code polls for (delay loops, the flash controller's
busy bit, the UART status register). See docs/devices/custom-controller-firmware.md section 3.

Addresses are ROM addresses (firmware/H60B0_controller_rom_2026-12-15.bin).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

from unicorn import (
    UC_ARCH_ARM, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MODE_MCLASS, UC_MODE_THUMB, Uc,
)
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP

ROM_SIZE = 0x20000
FLASH_WINDOW = 0x01000000
SENTINEL = 0x0FFFFF00

# ROM functions (observed in the dump)
RESET_HANDLER = 0x820
LOCATE_IMAGE = 0x2398        # boot bank choice: returns the header address, may program the remap registers
BOOT_SELECT = 0x21A4         # locate + serial-boot handshake window + (on failure) system reset
PIN_SETUP = 0x2350           # picks PA2/PA3 or PC6/PC7 for the serial boot
HANDSHAKE = 0x2278           # sends "freqchip", waits for "FR801HOK", answers "ok", runs the command loop
READ_TIMEOUT = 0x26F0        # (polls, buf, len): -1 on timeout, else len
POLL_DELAY_MS = 0x34F4       # one poll step of READ_TIMEOUT
DELAY_US = 0x3540
FLASH_ID = 0x1A3DC           # JEDEC id (low 24 bits)
SYSTEM_RESET = 0x195D0
CRC32 = 0x3B20
UART_BASE = 0x50050000
SYSCTRL = 0x50000000         # ROM "context" pointer: 0x14 / 0x18 / 0x1c are the flash remap registers
MODE_BYTE = 0x200000DD       # low 2 bits: 0 no flash, 1 flash boot, 2 RAM/other boot

HANDSHAKE_TX = b"freqchip"
HANDSHAKE_RX = b"FR801HOK"
HANDSHAKE_ACK = b"ok"


class RomError(RuntimeError):
    pass


@dataclass
class Remap:
    """Values the ROM wrote to the flash remap registers (0 = not remapped)."""
    base: int = 0
    size: int = 0
    target: int = 0


@dataclass
class Selection:
    header: int                  # address returned by the ROM (0 = no valid image)
    remap: Remap = field(default_factory=Remap)

    @property
    def bank(self) -> str | None:
        """Which bank the application runs from ("A" at flash offset 0, "B" behind it), or None."""
        if not self.header:
            return None
        return "B" if self.remap.target else "A"


class RomBoot:
    def __init__(self, rom: bytes, flash: bytes):
        if len(rom) != ROM_SIZE:
            raise RomError(f"unexpected ROM size {len(rom):#x}")
        self.rom = bytes(rom)
        uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        self.uc = uc
        uc.mem_map(0, ROM_SIZE)
        uc.mem_write(0, self.rom)
        uc.mem_map(0x20000000, 0x40000)
        uc.mem_map(0x40000000, 0x10000)
        uc.mem_map(0x50000000, 0x100000)
        uc.mem_map(0xE0000000, 0x100000)
        uc.mem_map(0x0FF00000, 0x1000)               # return sentinel
        size = (len(flash) + 0xFFF) & ~0xFFF
        uc.mem_map(FLASH_WINDOW, max(size, 0x100000))
        uc.mem_write(FLASH_WINDOW, bytes(flash))
        self.delay_calls: list[tuple[int, int]] = []   # (function, argument) of every delay the ROM asked for
        self.resets = 0
        self.uart_rx = bytearray()
        self.uart_tx = bytearray()
        self.writes: list[tuple[int, int]] = []        # (address, value) of peripheral register writes
        uc.hook_add(UC_HOOK_CODE, self._code)
        uc.hook_add(UC_HOOK_MEM_WRITE, self._write, begin=0x50000000, end=0x500FFFFF)
        uc.hook_add(UC_HOOK_MEM_READ, self._read, begin=0x50050000, end=0x5005003F)
        self.flash_id = 0xC84015
        uc.mem_write(MODE_BYTE, b"\x01")

    # ------------------------------------------------------------------ hooks
    def _skip(self, ret: int) -> None:
        self.uc.reg_write(UC_ARM_REG_R0, ret & 0xFFFFFFFF)
        self.uc.reg_write(UC_ARM_REG_PC, self.uc.reg_read(UC_ARM_REG_LR))

    def _code(self, uc, addr, size, _ud):
        if addr == SENTINEL:
            uc.emu_stop()
        elif addr == POLL_DELAY_MS or addr == DELAY_US:
            self.delay_calls.append((addr, uc.reg_read(UC_ARM_REG_R0)))
            self._skip(0)                      # the delay loop reads a cycle counter the sim does not run
        elif addr == FLASH_ID:
            self._skip(self.flash_id)
        elif addr == SYSTEM_RESET:
            self.resets += 1
            uc.emu_stop()
        elif addr in (0x4AAC, 0x4B00, 0x4A8C):  # flash controller register helpers (busy-wait on a start bit)
            self._skip(0)

    def _write(self, uc, access, addr, size, value, _ud):
        v = value & ((1 << (8 * size)) - 1)
        self.writes.append((addr, v))
        if addr == UART_BASE and not self.u32(UART_BASE + 0xC) & 0x80:   # data register, divisor latch closed
            self.uart_tx.append(v & 0xFF)

    def _read(self, uc, access, addr, size, value, _ud):
        if addr == UART_BASE + 0x14:           # line status: bit0 receive data ready, bit 5/6 transmit empty
            uc.mem_write(addr, struct.pack("<I", 0x60 | (1 if self.uart_rx else 0)))
        elif addr == UART_BASE:                # receive register
            uc.mem_write(addr, struct.pack("<I", self.uart_rx.pop(0) if self.uart_rx else 0))

    # ------------------------------------------------------------------ calling ROM functions
    def call(self, addr: int, *args: int, max_insns: int = 3_000_000) -> int:
        uc = self.uc
        sp = 0x40003F00
        for r, v in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args):
            uc.reg_write(r, v & 0xFFFFFFFF)
        uc.reg_write(UC_ARM_REG_SP, sp)
        uc.reg_write(UC_ARM_REG_LR, SENTINEL | 1)
        uc.emu_start(addr | 1, SENTINEL, count=max_insns)
        return uc.reg_read(UC_ARM_REG_R0)

    def u32(self, addr: int) -> int:
        return struct.unpack("<I", bytes(self.uc.mem_read(addr, 4)))[0]

    # ------------------------------------------------------------------ boot decision
    def locate_image(self) -> Selection:
        """Run the ROM's bank choice (0x2398) and report what it returns and programs."""
        for off in (0x14, 0x18, 0x1C):
            self.uc.mem_write(SYSCTRL + off, bytes(4))
        header = self.call(LOCATE_IMAGE)
        return Selection(header, Remap(self.u32(SYSCTRL + 0x14), self.u32(SYSCTRL + 0x18), self.u32(SYSCTRL + 0x1C)))

    def handshake(self, rx: bytes, polls: int) -> tuple[int, bytes, int]:
        """Run the serial-boot handshake (0x2278) with `rx` waiting on the UART and a read timeout of
        `polls` steps. Returns (poll delays used, bytes the ROM transmitted, resets requested).
        If the magic matches the ROM enters its command loop, which this stops at its first read."""
        self.uart_rx[:] = rx
        self.uart_tx.clear()
        self.delay_calls.clear()
        self.resets = 0
        try:
            self.call(HANDSHAKE, polls, max_insns=200_000)
        except Exception:
            pass                                   # the command loop spins on an empty UART: stop there
        return sum(1 for f, _ in self.delay_calls if f == POLL_DELAY_MS), bytes(self.uart_tx), self.resets
