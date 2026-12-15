"""Unicorn harness for the H60B0 light-controller firmware (Freqchip FR801xH, Cortex-M3).

The stock image (flash offset 0 = address 0x01000000) is mapped read/write, its three RAM
sections are copied the way the start-up code does, and every call into the chip's mask ROM
(addresses below 0x20000, symbols from the public FR801xH SDK) is intercepted by name and
handled in Python. Nothing here touches a device.

Typical use::

    sim = ControllerSim(open(image, "rb").read())
    sim.call(0x0102ecd0)            # run one firmware function
    sim.mmio_writes                 # what it wrote to peripheral registers
"""
from __future__ import annotations

import json
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from unicorn import (
    UC_ARCH_ARM,
    UC_HOOK_CODE,
    UC_HOOK_MEM_READ,
    UC_HOOK_MEM_UNMAPPED,
    UC_HOOK_MEM_WRITE,
    UC_MODE_MCLASS,
    UC_MODE_THUMB,
    Uc,
    UcError,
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

IMAGE_BASE = 0x01000000
BANK_SIZE = 0x69000          # header image_size: the largest image a bank can hold
ROM_SIZE = 0x20000           # mask ROM (highest symbol 0x1e191)
SRAM_BASE = 0x20000000
SRAM_SIZE = 0xC000           # 48 KiB, initial stack 0x2000bff0
HEAP_BASE = 0x30000000       # backing store for the stubbed ROM allocator (not real RAM)
HEAP_SIZE = 0x100000
STACK_TOP = 0x2000BFF0
RAM_TABLE = 0x0104FB3C       # start-up copy table, see ram_sections()
# ROM constants the application reads through pointers (SDK syscall.txt data symbols):
ROM_CONSTANTS = {
    0x0001FCC0: 0x50000000,      # system_regs
    0x0001FCC4: 0x500F0000,      # frspim_reg
}
SENTINEL = 0x0001FFF0        # return address that ends a call (inside the ROM window)

STOCK_SHA_NOTE = "GoveeHomeHard_H60B0_3.05.01_1.00.15"

_SYMBOLS_PATH = Path(__file__).with_name("rom_symbols.json")


class SimError(RuntimeError):
    pass


class UnstubbedRomCall(SimError):
    pass


def load_rom_symbols() -> dict[int, str]:
    """ROM address (Thumb bit cleared) -> function name."""
    data = json.loads(_SYMBOLS_PATH.read_text())["symbols"]
    out: dict[int, str] = {}
    for name, addr in data.items():
        out.setdefault(addr & ~1, name)
    return out


def govee_crc(data: bytes) -> int:
    """The lamp's image checksum (docs/devices/custom-controller-firmware.md section 4).

    `data` is image[0x100:]. Each step indexes the standard reflected CRC-32 table with
    bits 8-15 of the running value (signed divide, as the ARM code does).
    """
    table = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0xEDB88320 if c & 1 else c >> 1
        table.append(c)
    crc = 0
    for b in data:
        q = int(crc / 256) if crc < 0x80000000 else -int((0x100000000 - crc) / 256)
        crc = (table[(q ^ b) & 0xFF] ^ (crc << 8)) & 0xFFFFFFFF
    return crc


def ram_sections(image: bytes) -> list[tuple[int, int, int]]:
    """(flash source address, RAM destination, length) copy records read from the table the
    start-up code uses (0x0104fb3c: {src, dst, dst_end} triples)."""
    off = RAM_TABLE - IMAGE_BASE
    out = []
    pos = off
    while True:
        src, dst, end = struct.unpack_from("<III", image, pos)
        if not (IMAGE_BASE <= src < IMAGE_BASE + len(image) and SRAM_BASE <= dst < SRAM_BASE + SRAM_SIZE):
            break
        out.append((src, dst, end - dst))
        pos += 12
    return out


def zero_sections() -> list[tuple[int, int]]:
    """RAM cleared by the start-up code: 0x20003970 .. 0x20005c3c."""
    return [(0x20003970, 0x20005C3C - 0x20003970)]


@dataclass
class MmioWrite:
    pc: int
    addr: int
    size: int
    value: int


@dataclass
class RomCall:
    name: str
    args: tuple[int, int, int, int]
    ret_pc: int
    handled: bool


class ControllerSim:
    def __init__(self, image: bytes, *, rom: bytes | None = None, native: Iterable[str] = (),
                 trace_unstubbed: bool = False, trace_pcs: int = 0):
        """`rom`: the real mask ROM (128 KB dump). Without it the ROM area is empty and every ROM call
        is answered by a Python stub. With it, the ROM functions named in `native` run as the ROM's
        own code (only for functions that touch no hardware or kernel state, e.g. the memory
        helpers); every other named ROM entry is still answered by its stub."""
        self.image = bytes(image)
        self.rom = bytes(rom) if rom is not None else None
        self.native = frozenset(native)
        if self.rom is not None and len(self.rom) != ROM_SIZE:
            raise SimError(f"unexpected ROM size {len(self.rom):#x}")
        self.rom_names = load_rom_symbols()
        self.mmio_writes: list[MmioWrite] = []
        self.mmio_regs: dict[int, int] = {}      # simple read-back store for peripherals
        # bits that clear themselves when written (a "start" bit: the transfer completes at once)
        self.mmio_self_clear: dict[int, int] = {0x500F0000: 0x1}   # FRSPIM control: start bit
        # registers whose stored value is derived from what was written (command done at once)
        self.mmio_on_write: dict[int, Callable[[int], int]] = {
            0x50080000: lambda v: (v & ~0x2) | 0x1,       # eFuse control: busy clears, done sets
        }
        # fixed read values (status registers), checked before the read-back store
        self.mmio_fixed: dict[int, int] = {0x5004000C: 0x3}   # SSP0 status: TX FIFO empty + not full
        self.rom_calls: list[RomCall] = []
        self.log_lines: list[str] = []
        self.now_us = 0              # virtual clock read by rwip_time_get
        self.gpio_log: list[tuple] = []
        self.gpio_state: dict[tuple[int, int], int] = {}
        self.stubs: dict[str, Callable[["ControllerSim", int, int, int, int], int | None]] = {}
        self._heap = HEAP_BASE
        self._insns = 0
        self.trace_unstubbed = trace_unstubbed
        self.fault: str | None = None
        self.pc_ring: list[int] = []
        self._ring_n = trace_pcs

        uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        self.uc = uc
        uc.mem_map(0, ROM_SIZE + 0x10000)
        # ROM is zero-filled; the code hook below rejects execution at any address that is not a
        # known ROM function entry. Constant data the application dereferences is poked in here.
        if self.rom is not None:
            uc.mem_write(0, self.rom)
        for addr, val in ROM_CONSTANTS.items():
            if self.rom is None:
                uc.mem_write(addr, struct.pack("<I", val))
        uc.mem_map(IMAGE_BASE, 0x80000)
        uc.mem_write(IMAGE_BASE, self.image)
        uc.mem_map(SRAM_BASE, SRAM_SIZE)
        uc.mem_map(HEAP_BASE, HEAP_SIZE)
        uc.mem_map(0x50000000, 0x100000)
        uc.mem_map(0x40000000, 0x10000)
        uc.mem_map(0xE0000000, 0x100000)
        self.init_ram()
        uc.hook_add(UC_HOOK_CODE, self._rom_hook, begin=0, end=ROM_SIZE + 0x10000)
        uc.hook_add(UC_HOOK_MEM_WRITE, self._mmio_write, begin=0x50000000, end=0x500FFFFF)
        uc.hook_add(UC_HOOK_MEM_READ, self._mmio_read, begin=0x50000000, end=0x500FFFFF)
        uc.hook_add(UC_HOOK_MEM_UNMAPPED, self._unmapped)
        if trace_pcs:
            uc.hook_add(UC_HOOK_CODE, self._ring_hook)
        self.install_default_stubs()

    # ------------------------------------------------------------------ memory helpers
    def init_ram(self) -> None:
        for src, dst, ln in ram_sections(self.image):
            self.uc.mem_write(dst, self.image[src - IMAGE_BASE:src - IMAGE_BASE + ln])
        for dst, ln in zero_sections():
            self.uc.mem_write(dst, bytes(ln))

    def read(self, addr: int, n: int) -> bytes:
        return bytes(self.uc.mem_read(addr, n))

    def write(self, addr: int, data: bytes) -> None:
        self.uc.mem_write(addr, bytes(data))

    def u8(self, addr: int) -> int:
        return self.read(addr, 1)[0]

    def u16(self, addr: int) -> int:
        return struct.unpack("<H", self.read(addr, 2))[0]

    def u32(self, addr: int) -> int:
        return struct.unpack("<I", self.read(addr, 4))[0]

    def set_u32(self, addr: int, v: int) -> None:
        self.write(addr, struct.pack("<I", v & 0xFFFFFFFF))

    def set_u8(self, addr: int, v: int) -> None:
        self.write(addr, bytes([v & 0xFF]))

    def cstr(self, addr: int, limit: int = 256) -> str:
        out = bytearray()
        for i in range(limit):
            b = self.u8(addr + i)
            if not b:
                break
            out.append(b)
        return out.decode("latin-1")

    def alloc(self, n: int) -> int:
        self._heap = (self._heap + 7) & ~7
        a = self._heap
        self._heap += n
        if self._heap > HEAP_BASE + HEAP_SIZE:
            raise SimError("stub heap exhausted")
        return a

    def scratch(self, data: bytes) -> int:
        """Copy bytes into the stub heap and return their address (for call arguments)."""
        a = self.alloc(len(data) + 1)
        self.write(a, data)
        return a

    # ------------------------------------------------------------------ hooks
    def _rom_hook(self, uc, addr, size, _ud):
        if addr == SENTINEL:
            uc.emu_stop()
            return
        name = self.rom_names.get(addr)
        if name is None:
            if self.rom is not None:
                return                       # inside a ROM function that runs natively
            # inside the ROM window but not a function entry we know: only the stub fill
            raise UnstubbedRomCall(f"execution at unknown ROM address {addr:#x}")
        r = [uc.reg_read(x) for x in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)]
        if name in self.native:
            self.rom_calls.append(RomCall(name, tuple(r), uc.reg_read(UC_ARM_REG_LR), True))
            return                           # run the ROM's own code
        fn = self.stubs.get(name)
        self.rom_calls.append(RomCall(name, tuple(r), uc.reg_read(UC_ARM_REG_LR), fn is not None))
        if fn is None:
            if self.trace_unstubbed:
                self.log_lines.append(f"[unstubbed ROM] {name}({', '.join(hex(x) for x in r)})")
            ret = 0
        else:
            ret = fn(self, *r)
        if ret is not None:
            uc.reg_write(UC_ARM_REG_R0, ret & 0xFFFFFFFF)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def _ring_hook(self, uc, addr, size, _ud):
        r = self.pc_ring
        r.append(addr)
        if len(r) > self._ring_n:
            del r[: len(r) - self._ring_n]

    def _mmio_write(self, uc, access, addr, size, value, _ud):
        self.mmio_writes.append(MmioWrite(uc.reg_read(UC_ARM_REG_PC), addr, size, value & ((1 << (8 * size)) - 1)))
        v = value & ((1 << (8 * size)) - 1)
        fn = self.mmio_on_write.get(addr)
        self.mmio_regs[addr] = fn(v) if fn else v & ~self.mmio_self_clear.get(addr, 0)

    def _mmio_read(self, uc, access, addr, size, value, _ud):
        v = self.mmio_fixed.get(addr, self.mmio_regs.get(addr, 0))
        uc.mem_write(addr, v.to_bytes(size, "little"))

    def _unmapped(self, uc, access, addr, size, value, _ud):
        self.fault = f"unmapped access {access} at {addr:#x} pc={uc.reg_read(UC_ARM_REG_PC):#x}"
        return False

    # ------------------------------------------------------------------ calling firmware
    def call(self, addr: int, *args: int, max_insns: int = 2_000_000) -> int:
        """Run the firmware function at `addr` (Thumb) with up to 4 register + stack arguments
        until it returns. Returns r0."""
        uc = self.uc
        regs = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)
        sp = self._call_sp()
        extra = list(args[4:])
        sp -= 4 * len(extra)
        sp &= ~7
        for i, v in enumerate(extra):
            uc.mem_write(sp + 4 * i, struct.pack("<I", v & 0xFFFFFFFF))
        for r, v in zip(regs, args[:4]):
            uc.reg_write(r, v & 0xFFFFFFFF)
        uc.reg_write(UC_ARM_REG_SP, sp)
        uc.reg_write(UC_ARM_REG_LR, SENTINEL | 1)
        self.fault = None
        try:
            uc.emu_start(addr | 1, SENTINEL, count=max_insns)
        except UcError as e:
            raise SimError(f"emulation error {e} ({self.fault}) at pc={uc.reg_read(UC_ARM_REG_PC):#x}") from e
        pc = uc.reg_read(UC_ARM_REG_PC)
        if pc != SENTINEL:
            raise SimError(f"call to {addr:#x} did not return (pc={pc:#x}, budget {max_insns})")
        return uc.reg_read(UC_ARM_REG_R0)

    def _call_sp(self) -> int:
        return STACK_TOP

    # ------------------------------------------------------------------ instrumentation
    def watch(self, addr: int, label: str = "", *, stack_words: int = 4) -> list[dict]:
        """Record r0-r3, lr and the first stack words every time the firmware executes `addr`
        (the first instruction of a function). Returns the live list of records."""
        log: list[dict] = []
        uc = self.uc

        def hook(uc_, a, size, _ud):
            sp = uc_.reg_read(UC_ARM_REG_SP)
            log.append(
                {
                    "label": label or hex(addr),
                    "r": [uc_.reg_read(x) for x in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)],
                    "lr": uc_.reg_read(UC_ARM_REG_LR),
                    "stack": list(struct.unpack("<%dI" % stack_words, bytes(uc_.mem_read(sp, 4 * stack_words)))),
                }
            )

        uc.hook_add(UC_HOOK_CODE, hook, begin=addr, end=addr)
        return log

    def replace(self, addr: int, fn: Callable[["ControllerSim", int, int, int, int], int | None]) -> None:
        """Skip the firmware function at `addr` and run the Python `fn(sim, r0..r3)` instead
        (used for logging helpers and other code that is not part of what a test observes)."""
        uc = self.uc

        def hook(uc_, a, size, _ud):
            r = [uc_.reg_read(x) for x in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)]
            ret = fn(self, *r)
            if ret is not None:
                uc_.reg_write(UC_ARM_REG_R0, ret & 0xFFFFFFFF)
            uc_.reg_write(UC_ARM_REG_PC, uc_.reg_read(UC_ARM_REG_LR))

        uc.hook_add(UC_HOOK_CODE, hook, begin=addr, end=addr)

    # ------------------------------------------------------------------ default ROM stubs
    def install_default_stubs(self) -> None:
        from . import stubs

        stubs.install(self)

    def stub(self, name: str):
        def deco(fn):
            self.stubs[name] = fn
            return fn

        return deco


def load_image(path: str | Path) -> bytes:
    return Path(path).read_bytes()
