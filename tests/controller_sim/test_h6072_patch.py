"""Real-ROM Unicorn simulation tests for H6072 BootGuard + Patch 2 (`tools/controller_patch_h6072.py`).

Runs 100% offline against the real H6072 SW 2.04.10 image and real 128 KiB FR801xH mask ROM.
Nothing touches any lamp, Bluetooth proxy, or network device.
"""

from __future__ import annotations

import math
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from unicorn import (
    UC_ARCH_ARM,
    UC_HOOK_CODE,
    UC_HOOK_MEM_READ,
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

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import controller_patch_h6072 as patcher  # noqa: E402
from controller_sim.rom import RomBoot  # noqa: E402
from controller_sim.sim import govee_crc  # noqa: E402

H6072_STOCK_PATH = ROOT / "firmware/H6072_controller_HW3.02.00_SW2.04.10.bin"
H6072_ROM_PATH = ROOT / "firmware/H6072_controller_rom_2026-12-15.bin"
H6072_FLASH_PATH = ROOT / "firmware/H6072_controller_flash_phys512k_2026-12-15.bin"

FLASH_SIZE = 0x80000
ROM_SIZE = 0x20000
SRAM_BASE = 0x20000000
SRAM_SIZE = 0xC000
STACK_TOP = 0x2000BFF0
SENTINEL = 0x0FF00100

# H6072 scatter-load & BSS addresses (verified from stock 2.04.10 table at 0x0103213C)
SCATTER_SECTIONS = (
    (0x0103224C, 0x20000BB0, 0x200037C8 - 0x20000BB0),
    (0x01034E64, 0x20003800, 0x20004030 - 0x20003800),
)
BSS_RANGE = (0x20004030, 0x2000611C - 0x20004030)

# Real ROM & SRAM hook points used by the simulator
ROM_QSPI_FLASH_ERASE = 0x00004774
ROM_QSPI_FLASH_WRITE = 0x00004898
ROM_CO_PRINTF = 0x00003758
ROM_PLATFORM_RESET = 0x000195D0
ROM_PMU_GET_RC_CLK = 0x00019760
ROM_RWIP_TIME_GET = 0x0001AF36
ROM_SYSTEM_GET_PCLK = 0x0001C370
ROM_UART_FINISH_TX = 0x0001C670
ROM_UART_INIT = 0x0001C6D8
ROM_NVIC_ENABLE_IRQ = 0x0000147A
ROM_NVIC_SET_PRIO = 0x00001494

SRAM_CACHE_SWITCH = 0x20000B60
SRAM_SSP_PUT_FIFO = 0x200011A4
SRAM_OOL_READ = 0x20001B48
SRAM_OOL_WRITE = 0x20001BB0
SRAM_FLASH_PROTECT = 0x20002DD8
SRAM_FLASH_UNPROTECT = 0x20002E5C

UART_RX_PARSER = 0x0100B294
UART_RX_AVAILABLE = 0x0101910C
UART_RX_READ = 0x0101913C
UART_RX_POLL_STATE = 0x01002968
LAMP_STATE_ADDR = 0x200041A5
BRIGHTNESS_APPLY = 0x0100E2F4
BRIGHTNESS_TARGET_FN = 0x0100DCE0


@pytest.fixture(scope="session")
def h6072_stock() -> bytes:
    assert H6072_STOCK_PATH.exists(), f"missing stock image {H6072_STOCK_PATH}"
    return H6072_STOCK_PATH.read_bytes()


@pytest.fixture(scope="session")
def h6072_rom() -> bytes:
    assert H6072_ROM_PATH.exists(), f"missing H6072 ROM dump {H6072_ROM_PATH}"
    return H6072_ROM_PATH.read_bytes()


@pytest.fixture(scope="session")
def h6072_patched(h6072_stock: bytes) -> tuple[bytes, dict[str, int]]:
    return patcher.patch_image(h6072_stock)


def make_dual_bank_flash(stock: bytes, patched: bytes, *, ver_a: int = 4, ver_b: int = 5) -> bytearray:
    """Build a realistic 512 KiB H6072 SPI flash image:
    Bank A (0x00000..0x39FFF) = untouched stock 2.04.10 (ver_a)
    Bank B (0x3A000..0x73FFF) = patched image (ver_b), BootGuard log sector 0x73000..0x73FFF erased (0xFF)
    0x74000..0x7FFFF          = preserved from live phys512k backup if present (else 0xFF).
    """
    if H6072_FLASH_PATH.exists():
        flash = bytearray(H6072_FLASH_PATH.read_bytes())
        assert len(flash) == FLASH_SIZE
    else:
        flash = bytearray(b"\xFF" * FLASH_SIZE)

    # Populate Bank A (erased tail up to 0x3A000)
    flash[0x00000:patcher.BANK_SIZE] = b"\xFF" * patcher.BANK_SIZE
    flash[0x00000:len(stock)] = stock
    struct.pack_into("<I", flash, 0x00018, ver_a)

    # Populate Bank B (erased tail including BootGuard log sector 0x73000..0x73FFF)
    flash[patcher.BANK_SIZE : 2 * patcher.BANK_SIZE] = b"\xFF" * patcher.BANK_SIZE
    flash[patcher.BANK_SIZE : patcher.BANK_SIZE + len(patched)] = patched
    struct.pack_into("<I", flash, patcher.BANK_SIZE + 0x18, ver_b)
    return flash


def encode_uart_frame(cmd: int, payload: bytes = b"", ver: int = 1) -> bytes:
    hdr = struct.pack("<BBIB", 0x55, ver, len(payload), cmd)
    body = hdr + payload
    return body + bytes([sum(body) & 0xFF])


def make_e0_payload(
    *,
    seq: int = 1,
    lease_ms: int = 300,
    ww: int = 0,
    cw: int = 0,
    pixels: list[tuple[int, int, int]] | None = None,
) -> bytes:
    if pixels is None:
        pixels = [(0, 0, 0)] * patcher.NUM_PIXELS
    assert len(pixels) == patcher.NUM_PIXELS
    rgb = b"".join(bytes(p) for p in pixels)
    return struct.pack("<HHHH", seq, lease_ms, ww, cw) + rgb


@dataclass
class FlashOp:
    kind: str  # "write" or "erase"
    offset: int
    length: int
    data: bytes
    guard_val: int


class H6072Sim:
    """Hardware-accurate Unicorn simulator for H6072 firmware running alongside the real 128 KiB ROM.

    - Executes real SRAM flash helpers (0x20000C50, 0x2000147C, 0x20001564, 0x20000DD4)
      against a shared mutable 512 KiB NOR flash backing store (enforcing 1->0 bit-clear!).
    - Executes real ROM uart_finish_transfers (0x1C670) and uart_init (0x1C6D8) against a
      modeled UART0 register block (tracking DLL/DLH baud divisor writes).
    - Tracks PMU OOL writes (WDT arming), UART TX frames (0x0100AA58), PWM updates (0x01001448),
      WS2812 SPI triggers, stock restore calls (0x01001FE0 / 0x01001F9C), and resets.
    """

    def __init__(self, rom: bytes, flash: bytearray, *, bank: str = "B", remap_override: tuple[int, int, int] | None = None):
        assert len(rom) == ROM_SIZE
        assert len(flash) == FLASH_SIZE
        self.rom = rom
        self.flash = flash
        self.bank = bank
        self.now_ms = 0
        self.resets = 0
        self.aircr_resets = 0
        self.co_printf_calls = 0
        self.flash_ops: list[FlashOp] = []
        self.pmu_regs: dict[int, int] = {}
        self.pmu_writes: list[tuple[int, int, int]] = []
        self.uart_sent: list[tuple[int, bytes]] = []
        self.uart_rx_buf = bytearray()
        self.pwm_calls: list[tuple[int, int, int]] = []
        self.ssp_fifo_calls: list[bytes] = []
        self.ws2812_idx_at_fifo: list[int] = []
        self.ws2812_busy_at_fifo: list[int] = []
        self.ws2812_auto_clear_on_fifo = True
        self.stub_brightness_target = True
        self.audio_reads = 0
        self.millis_step_while_busy = 0
        self.ws2812_clear_at_ms: int | None = None
        self.restore_calls: list[str] = []
        self.stock_tick_calls = 0
        self.uart_init_calls: list[tuple[int, int]] = []
        self.uart_finish_calls = 0
        self.uart0_regs: dict[int, int] = {}
        self.uart0_dll = 8
        self.uart0_dlh = 0
        self.rf_next_key = 0
        self.brightness_calls: list[int] = []
        self.stock_uart_handlers_called: list[int] = []
        self.audio_init_calls = 0
        self.audio_init_allocates = True

        uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        self.uc = uc
        uc.mem_map(0, ROM_SIZE)
        uc.mem_write(0, rom)
        uc.mem_map(patcher.IMAGE_BASE, FLASH_SIZE)
        uc.mem_map(SRAM_BASE, SRAM_SIZE)
        uc.mem_map(0x40000000, 0x10000)
        uc.mem_map(0x50000000, 0x100000)
        uc.mem_map(0xE0000000, 0x100000)
        uc.mem_map(0x0FF00000, 0x1000)

        self._sync_flash_window()

        # Program SYSCTRL remap registers to match the ROM's boot selection
        if remap_override is not None:
            r_base, r_size, r_tgt = remap_override
        elif bank == "B":
            r_base, r_size, r_tgt = patcher.IMAGE_BASE, patcher.BANK_SIZE, patcher.IMAGE_BASE + patcher.BANK_SIZE
        else:
            r_base, r_size, r_tgt = 0, 0, 0
        uc.mem_write(patcher.SYSCTRL_BASE + 0x14, struct.pack("<III", r_base, r_size, r_tgt))

        # Copy active bank's jump_table_t (0x00..0x5F) to 0x20000080 (exact ROM app_boot_load behavior)
        active_img = self._active_bank_bytes()
        uc.mem_write(0x20000080, active_img[:0x60])

        # Scatter-load SRAM code + .data, zero .bss
        for src, dst, ln in SCATTER_SECTIONS:
            off = src - patcher.IMAGE_BASE
            uc.mem_write(dst, active_img[off : off + ln])
        uc.mem_write(BSS_RANGE[0], bytes(BSS_RANGE[1]))

        # Default UART0 LSR: TX empty (0x60) so ROM uart_finish_transfers / uart_init never spin
        uc.mem_write(patcher.UART0_BASE + 0x14, struct.pack("<I", 0x60))
        # Default lamp power ON
        uc.mem_write(LAMP_STATE_ADDR + 4, b"\x01")
        uc.mem_write(LAMP_STATE_ADDR + 6, b"\x64")  # brightness = 100

        # Code & MMIO hooks
        uc.hook_add(UC_HOOK_CODE, self._code_hook)
        uc.hook_add(UC_HOOK_MEM_WRITE, self._uart0_write, begin=patcher.UART0_BASE, end=patcher.UART0_BASE + 0x3F)
        uc.hook_add(UC_HOOK_MEM_READ, self._uart0_read, begin=patcher.UART0_BASE, end=patcher.UART0_BASE + 0x3F)
        uc.hook_add(UC_HOOK_MEM_READ, self._efuse_read, begin=0x50080000, end=0x50080003)
        uc.hook_add(UC_HOOK_MEM_WRITE, self._aircr_write, begin=patcher.SCB_AIRCR, end=patcher.SCB_AIRCR + 3)

    def _active_bank_bytes(self) -> bytes:
        if self.bank == "B":
            return bytes(self.flash[patcher.BANK_SIZE : 2 * patcher.BANK_SIZE])
        return bytes(self.flash[: patcher.BANK_SIZE])

    def _sync_flash_window(self) -> None:
        """Mirror the 512 KiB physical flash into XIP 0x01000000..0x0107FFFF with Bank B remap."""
        self.uc.mem_write(patcher.IMAGE_BASE, bytes(self.flash))
        if self.bank == "B":
            self.uc.mem_write(patcher.IMAGE_BASE, bytes(self.flash[patcher.BANK_SIZE : 2 * patcher.BANK_SIZE]))

    def _skip(self, ret: int | None = None) -> None:
        if ret is not None:
            self.uc.reg_write(UC_ARM_REG_R0, ret & 0xFFFFFFFF)
        self.uc.reg_write(UC_ARM_REG_PC, self.uc.reg_read(UC_ARM_REG_LR))

    def _uart0_write(self, uc, access, addr, size, value, _ud):
        off = addr - patcher.UART0_BASE
        v = value & ((1 << (8 * size)) - 1)
        lcr = self.uart0_regs.get(0x0C, 0)
        if off == 0x00 and (lcr & 0x80):
            self.uart0_dll = v & 0xFF
        elif off == 0x04 and (lcr & 0x80):
            self.uart0_dlh = v & 0xFF
        else:
            self.uart0_regs[off] = v

    def _uart0_read(self, uc, access, addr, size, value, _ud):
        off = addr - patcher.UART0_BASE
        if off == 0x14:
            # LSR: TX empty (0x60), RX ready = 0
            uc.mem_write(addr, struct.pack("<I", 0x60))
        else:
            uc.mem_write(addr, struct.pack("<I", self.uart0_regs.get(off, 0)))

    def _efuse_read(self, uc, access, addr, size, value, _ud):
        # eFuse control (0x50080000): busy bit 1 cleared, done bit 0 set (same as sim.py)
        uc.mem_write(0x50080000, struct.pack("<I", 0x1))

    def _aircr_write(self, uc, access, addr, size, value, _ud):
        if (value & 0xFFFFFFFF) == patcher.SCB_AIRCR_SYSRESETREQ:
            self.aircr_resets += 1

    def _code_hook(self, uc, addr, size, _ud):
        if addr == SENTINEL:
            uc.emu_stop()
            return

        # Real ROM QSPI NOR flash write: (offset, len, buf)
        if addr == ROM_QSPI_FLASH_WRITE:
            off = uc.reg_read(UC_ARM_REG_R0)
            ln = uc.reg_read(UC_ARM_REG_R1)
            buf_ptr = uc.reg_read(UC_ARM_REG_R2)
            data = bytes(uc.mem_read(buf_ptr, ln))
            guard = uc.mem_read(patcher.FLASH_WRITE_GUARD, 1)[0]
            assert 0 <= off and off + ln <= FLASH_SIZE, f"OOB flash write {off:#x}+{ln:#x}"
            for i, b in enumerate(data):
                old = self.flash[off + i]
                # Enforce real NOR flash semantics: writes only clear bits (1 -> 0)
                self.flash[off + i] = old & b
            self.flash_ops.append(FlashOp("write", off, ln, data, guard))
            self._sync_flash_window()
            self._skip(0)
            return

        # Real ROM QSPI NOR flash erase: (offset, len)
        if addr == ROM_QSPI_FLASH_ERASE:
            off = uc.reg_read(UC_ARM_REG_R0)
            ln = uc.reg_read(UC_ARM_REG_R1)
            guard = uc.mem_read(patcher.FLASH_WRITE_GUARD, 1)[0]
            assert off % 0x1000 == 0 and ln % 0x1000 == 0, f"unaligned flash erase {off:#x}+{ln:#x}"
            assert 0 <= off and off + ln <= FLASH_SIZE, f"OOB flash erase {off:#x}+{ln:#x}"
            self.flash[off : off + ln] = b"\xFF" * ln
            self.flash_ops.append(FlashOp("erase", off, ln, b"", guard))
            self._sync_flash_window()
            self._skip(0)
            return

        if addr == ROM_PLATFORM_RESET:
            self.resets += 1
            uc.emu_stop()
            return

        if addr == ROM_CO_PRINTF:
            self.co_printf_calls += 1
            self._skip(0)
            return

        if addr == ROM_PMU_GET_RC_CLK:
            self._skip(32000)
            return

        if addr == ROM_SYSTEM_GET_PCLK:
            self._skip(48_000_000)
            return

        if addr == ROM_RWIP_TIME_GET:
            if self.millis_step_while_busy and uc.mem_read(patcher.WS2812_BUSY_FLAG, 1)[0]:
                self.now_ms += self.millis_step_while_busy
                if self.ws2812_clear_at_ms is not None and self.now_ms >= self.ws2812_clear_at_ms:
                    uc.mem_write(patcher.WS2812_BUSY_FLAG, b"\x00")
            # millis() computes (hs * 5) >> 4 -> hs = ceil(now_ms * 16 / 5)
            out_ptr = uc.reg_read(UC_ARM_REG_R0)
            hs = (self.now_ms * 16 + 4) // 5
            uc.mem_write(out_ptr, struct.pack("<II", hs, 0))
            self._skip(0)
            return

        if addr in (
            ROM_NVIC_ENABLE_IRQ,
            ROM_NVIC_SET_PRIO,
            SRAM_CACHE_SWITCH,
            SRAM_FLASH_PROTECT,
            SRAM_FLASH_UNPROTECT,
            0x00004AAC,  # ROM FRSPIM read helper (busy-waits on 0x500F0000 start bit, same as rom.py)
            0x00004B00,  # ROM FRSPIM write helper
            0x00004A8C,  # ROM FRSPIM helper
        ):
            self._skip(0)
            return

        if addr == SRAM_OOL_READ:
            reg = uc.reg_read(UC_ARM_REG_R1)
            self._skip(self.pmu_regs.get(reg, 0))
            return

        if addr == SRAM_OOL_WRITE:
            reg = uc.reg_read(UC_ARM_REG_R1)
            ln = uc.reg_read(UC_ARM_REG_R2)
            val = uc.reg_read(UC_ARM_REG_R3)
            self.pmu_regs[reg] = val
            self.pmu_writes.append((reg, ln, val))
            self._skip(0)
            return

        if addr == ROM_UART_FINISH_TX:
            self.uart_finish_calls += 1
            # Let the REAL ROM uart_finish_transfers execute!
            return

        if addr == ROM_UART_INIT:
            self.uart_init_calls.append((uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)))
            # Let the REAL ROM uart_init execute so DLL/DLH registers are updated by real ROM code!
            return

        if addr == patcher.UART_SEND:
            cmd = uc.reg_read(UC_ARM_REG_R0) & 0xFF
            ptr = uc.reg_read(UC_ARM_REG_R1)
            ln = uc.reg_read(UC_ARM_REG_R2)
            payload = bytes(uc.mem_read(ptr, ln)) if (ptr and ln) else b""
            self.uart_sent.append((cmd, payload))
            self._skip(0)
            return

        if addr == patcher.PWM_UPDATE:
            ch = uc.reg_read(UC_ARM_REG_R0)
            freq = uc.reg_read(UC_ARM_REG_R1)
            duty = uc.reg_read(UC_ARM_REG_R2)
            self.pwm_calls.append((ch, freq, duty))
            # Let the REAL PWM_UPDATE run too!
            return

        if addr == SRAM_SSP_PUT_FIFO:
            ptr = uc.reg_read(UC_ARM_REG_R0)
            ln = uc.reg_read(UC_ARM_REG_R1)
            self.ws2812_idx_at_fifo.append(struct.unpack("<H", bytes(uc.mem_read(patcher.WS2812_IDX_REG, 2)))[0])
            self.ws2812_busy_at_fifo.append(uc.mem_read(patcher.WS2812_BUSY_FLAG, 1)[0])
            self.ssp_fifo_calls.append(bytes(uc.mem_read(ptr, ln)))
            if self.ws2812_auto_clear_on_fifo:
                # Model SSP0 ISR completing the ~4.2 ms shift-out and clearing busy
                uc.mem_write(patcher.WS2812_BUSY_FLAG, b"\x00")
            self._skip(0)
            return

        if addr == patcher.LAMP_RESTORE_ON:
            self.restore_calls.append("on")
            self._skip(0)
            return

        if addr == patcher.LAMP_RESTORE_OFF:
            self.restore_calls.append("off")
            self._skip(0)
            return

        if addr == patcher.HOOK_MAIN_TICK_TARGET:
            self.stock_tick_calls += 1
            self._skip(0)
            return

        if addr == UART_RX_AVAILABLE:
            self._skip(len(self.uart_rx_buf))
            return

        if addr == UART_RX_READ:
            dst = uc.reg_read(UC_ARM_REG_R1)
            ln = uc.reg_read(UC_ARM_REG_R2)
            chunk = bytes(self.uart_rx_buf[:ln])
            del self.uart_rx_buf[:ln]
            uc.mem_write(dst, chunk)
            self._skip(len(chunk))
            return

        if addr == UART_RX_POLL_STATE:
            self._skip(1)
            return

        # Stub stock UART command handlers when testing UART dispatch passthrough
        if addr in (0x0100AA1A, 0x0100B20E, 0x0100ADD0, 0x0100B194, 0x0100B128, 0x0100A9D0, 0x0100AA10, 0x0100A914):
            self.stock_uart_handlers_called.append(addr)
            self._skip(0)
            return

        if addr == 0x010188CC:  # post-table GID passthrough
            self._skip(0)
            return

        if addr == patcher.HOOK_RF_POLL_TARGET:
            k = self.rf_next_key
            self.rf_next_key = 0
            self._skip(k)
            return

        if addr == patcher.AUDIO_INIT:
            self.audio_init_calls += 1
            if self.audio_init_allocates:
                self.setup_mic_ringbuf([])
                self._skip(0)
            else:
                self._skip(-1)
            return

        if addr in (patcher.MIC_SAMPLE_COUNT, patcher.MIC_DRAIN):
            self.audio_reads += 1  # observed only; the real stock code still runs

        if addr == BRIGHTNESS_TARGET_FN and self.stub_brightness_target:
            self.brightness_calls.append(uc.reg_read(UC_ARM_REG_R0))
            self._skip(0)
            return

        if addr == 0x0100DD48:  # called right after 0x0100DCE0 inside 0x0100E2F4
            self._skip(0)
            return

        if addr == 0x010027D0:  # called inside 0x0100E2F4
            self._skip(0)
            return

    def call(self, addr: int, *args: int, max_insns: int = 2_000_000, expect_reset: bool = False) -> int:
        uc = self.uc
        for r, v in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args):
            uc.reg_write(r, v & 0xFFFFFFFF)
        uc.reg_write(UC_ARM_REG_SP, STACK_TOP)
        uc.reg_write(UC_ARM_REG_LR, SENTINEL | 1)
        uc.emu_start(addr | 1, SENTINEL, count=max_insns)
        pc = uc.reg_read(UC_ARM_REG_PC)
        if expect_reset:
            assert self.resets > 0, f"expected reset but stopped at pc={pc:#x}"
        else:
            assert pc == SENTINEL, f"call to {addr:#x} did not return (pc={pc:#x})"
        return uc.reg_read(UC_ARM_REG_R0)

    def u8(self, addr: int) -> int:
        return self.uc.mem_read(addr, 1)[0]

    def u16(self, addr: int) -> int:
        return struct.unpack("<H", bytes(self.uc.mem_read(addr, 2)))[0]

    def u32(self, addr: int) -> int:
        return struct.unpack("<I", bytes(self.uc.mem_read(addr, 4)))[0]

    def feed_uart(self, cmd: int, payload: bytes = b"") -> None:
        """Feed a full framed UART0 packet and invoke the real stock UART RX parser (0x0100B294)."""
        self.uart_rx_buf.extend(encode_uart_frame(cmd, payload))
        self.call(UART_RX_PARSER)

    def setup_mic_ringbuf(self, samples: list[int]) -> None:
        """Build a real H6072 ringbuf_t at 0x20007000 (data at 0x20007100) and point 0x2000524C at it."""
        rb_hdr = 0x20007000
        rb_data = 0x20007100
        rb_size = 0x400
        raw = struct.pack(f"<{len(samples)}h", *samples)
        assert len(raw) < rb_size
        if raw:
            self.uc.mem_write(rb_data, raw)
        # struct ringbuf_t: {u32 size, u32 count, u32 head, u32 tail, u32 data_ptr}
        self.uc.mem_write(rb_hdr, struct.pack("<5I", rb_size, len(raw), 0, len(raw), rb_data))
        self.uc.mem_write(patcher.MIC_RINGBUF_PTR, struct.pack("<I", rb_hdr))

    def push_mic_samples(self, samples: list[int]) -> int:
        """Append int16 PCM samples into the active H6072 ringbuf_t with real circular wrap-around."""
        rb_hdr = self.u32(patcher.MIC_RINGBUF_PTR)
        if not rb_hdr:
            return 0
        rb_size, _, head, tail, data_ptr = struct.unpack("<5I", bytes(self.uc.mem_read(rb_hdr, 20)))
        used = (tail - head) % rb_size
        free = rb_size - 1 - used
        raw = struct.pack(f"<{len(samples)}h", *samples)
        if len(raw) > free:
            return 0
        first = min(len(raw), rb_size - tail)
        if first:
            self.uc.mem_write(data_ptr + tail, raw[:first])
        if first < len(raw):
            self.uc.mem_write(data_ptr, raw[first:])
        new_tail = (tail + len(raw)) % rb_size
        new_used = (new_tail - head) % rb_size
        self.uc.mem_write(rb_hdr + 4, struct.pack("<3I", new_used, head, new_tail))
        return len(samples)


# ==================================================================
# 1. Patcher build, exact CRC verification, bounds & CLI --check audit
# ==================================================================
def test_patcher_build_check_and_sram_crc_equivalence(h6072_stock, h6072_rom, h6072_patched, tmp_path):
    patched, addrs = h6072_patched
    assert patcher.check_image(patched, h6072_stock) == []
    assert len(patched) <= patcher.MAX_PATCHED_SIZE
    assert len(patched) > len(h6072_stock)
    assert struct.unpack_from("<I", patched, patcher.CHECK_WORD_OFFSET)[0] == patcher.CHECK_WORD
    assert patched[4:patcher.HEADER_SIZE] == h6072_stock[4:patcher.HEADER_SIZE]

    # Exact modified-byte audit: ONLY the 5 documented hook ranges inside the stock region
    changed = [i for i in range(4, len(h6072_stock)) if h6072_stock[i] != patched[i]]
    assert changed
    for i in changed:
        assert any(off <= i < off + ln for off, ln in patcher.ALLOWED_MODIFIED_RANGES), f"stray change at {i:#x}"
    for off, ln in patcher.ALLOWED_MODIFIED_RANGES:
        assert patched[off : off + ln] != h6072_stock[off : off + ln], f"hook site {off:#x} unchanged"

    # Verify govee_crc matches the firmware's own SRAM 0x20000C8C + table 0x0102D800 in Unicorn!
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")
    sram_crc = sim.call(0x20000C8C, 0, patcher.IMAGE_BASE + 0x100, len(patched) - 0x100)
    hdr_crc = struct.unpack_from("<I", patched, 0)[0]
    assert sram_crc == hdr_crc == govee_crc(patched[0x100:])

    # Verify deterministic output and refusal of invalid / already-patched inputs
    patched2, addrs2 = patcher.patch_image(h6072_stock)
    assert patched2 == patched and addrs2 == addrs
    with pytest.raises(ValueError):
        patcher.patch_image(h6072_stock[:-4])
    with pytest.raises(ValueError):
        patcher.patch_image(patched)

    # Verify CLI patching and --check --stock
    out_file = tmp_path / "h6072_patched.bin"
    assert patcher.main([str(H6072_STOCK_PATH), "-o", str(out_file)]) == 0
    assert out_file.read_bytes() == patched
    assert patcher.main([str(out_file), "--check", "--stock", str(H6072_STOCK_PATH)]) == 0

    # Corrupted byte must be caught by --check
    corrupt_file = tmp_path / "h6072_corrupt.bin"
    bad = bytearray(patched)
    bad[0x400] ^= 0xFF
    corrupt_file.write_bytes(bytes(bad))
    assert patcher.main([str(corrupt_file), "--check", "--stock", str(H6072_STOCK_PATH)]) == 1


# ==================================================================
# 2. Real 128 KiB ROM + Bank B BootGuard happy path & log wrap
# ==================================================================
def test_bootguard_bank_b_happy_path_wdt_fault_and_confirm(h6072_stock, h6072_rom, h6072_patched):
    patched, addrs = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched, ver_a=4, ver_b=5)

    # Step 1: Real 128 KiB ROM selects Bank B (v5 > v4)
    sel = RomBoot(h6072_rom, bytes(flash)).locate_image()
    assert sel.bank == "B"
    assert (sel.remap.base, sel.remap.size, sel.remap.target) == (0x01000000, 0x3A000, 0x0103A000)

    # Step 2: Run BootGuard via the user_entry hook (0x01019FD2 -> boot_guard)
    sim = H6072Sim(h6072_rom, flash, bank="B")
    sim.call(addrs["boot_guard"])

    # Verify boot logged 0xFE at physical 0x73000 with write guard properly bracketed & restored to 0
    assert flash[patcher.BOOTGUARD_LOG_PHYS] == 0xFE
    assert flash[patcher.BOOTGUARD_LOG_PHYS + 1] == 0xFF
    assert len(sim.flash_ops) == 1
    assert sim.flash_ops[0] == FlashOp("write", patcher.BOOTGUARD_LOG_PHYS, 1, b"\xFE", 1)
    assert sim.u8(patcher.FLASH_WRITE_GUARD) == 0
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_BG_ACTIVE) == 1
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_BG_CONFIRMED) == 0
    assert sim.u16(patcher.PATCH_STATE_BASE + patcher.OFF_BG_LOG_IDX) == 0

    # Verify RAM fault vectors vec[2..6] (0x20000008..0x20000018) patched to fault_handler
    for i in range(5):
        assert sim.u32(patcher.RAM_VECTORS_FAULT + 4 * i) == addrs["fault_handler"]

    # Verify PMU hardware watchdog armed in direct-reset mode (wdt_init(0, 15) + wdt_start())
    assert sim.pmu_regs[0xB0] == 32000 * 15
    assert (sim.pmu_regs[0x56] & 0x02) == 0   # direct-reset (irq_en == 0)
    assert (sim.pmu_regs[0xB3] & 0x03) == 1   # enabled, irq_en == 0

    # Step 3: Before 60 s, main_tick does NOT confirm
    sim.now_ms = 59_999
    sim.call(addrs["main_tick"])
    assert flash[patcher.BOOTGUARD_LOG_PHYS] == 0xFE
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_BG_CONFIRMED) == 0

    # Step 4: At 60 s healthy runtime, main_tick bit-clears 0xFE -> 0xFC (no erase!)
    sim.now_ms = 60_000
    sim.call(addrs["main_tick"])
    assert flash[patcher.BOOTGUARD_LOG_PHYS] == 0xFC
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_BG_CONFIRMED) == 1
    assert sim.u8(patcher.FLASH_WRITE_GUARD) == 0
    assert len(sim.flash_ops) == 2
    assert sim.flash_ops[1] == FlashOp("write", patcher.BOOTGUARD_LOG_PHYS, 1, b"\xFC", 1)

    # Step 5: Verify fault handler vec[3] (HardFault) requests SYSRESETREQ + platform_reset
    sim.call(addrs["fault_handler"], expect_reset=True)
    assert sim.aircr_resets == 1
    assert sim.resets == 1

    # Step 6: Next reboot STILL selects Bank B and logs at index 1 with fail count reset to 1
    sel2 = RomBoot(h6072_rom, bytes(flash)).locate_image()
    assert sel2.bank == "B"
    sim2 = H6072Sim(h6072_rom, flash, bank="B")
    sim2.call(addrs["boot_guard"])
    assert flash[patcher.BOOTGUARD_LOG_PHYS : patcher.BOOTGUARD_LOG_PHYS + 3] == bytearray([0xFC, 0xFE, 0xFF])
    assert sim2.u16(patcher.PATCH_STATE_BASE + patcher.OFF_BG_LOG_IDX) == 1
    assert sim2.u8(patcher.PATCH_STATE_BASE + patcher.OFF_BG_FAIL_CNT) == 1


def test_bootguard_log_sector_erases_cleanly_when_nearly_full(h6072_stock, h6072_rom, h6072_patched):
    patched, addrs = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched, ver_a=4, ver_b=5)
    # Pre-fill 4081 confirmed boots (leaving only 15 free 0xFF bytes, < 16 threshold)
    fill_len = patcher.LOG_ERASE_THRESHOLD + 1
    flash[patcher.BOOTGUARD_LOG_PHYS : patcher.BOOTGUARD_LOG_PHYS + fill_len] = b"\xFC" * fill_len

    sim = H6072Sim(h6072_rom, flash, bank="B")
    sim.call(addrs["boot_guard"])
    assert flash[patcher.BOOTGUARD_LOG_PHYS + fill_len] == 0xFE
    assert sim.u8(patcher.FLASH_WRITE_GUARD) == 0

    # Confirming at 60 s writes 0xFC and then erases the entire 4 KiB sector cleanly
    sim.now_ms = 60_000
    sim.call(addrs["main_tick"])
    assert flash[patcher.BOOTGUARD_LOG_PHYS : patcher.BOOTGUARD_LOG_PHYS + patcher.BOOTGUARD_LOG_SIZE] == (
        b"\xFF" * patcher.BOOTGUARD_LOG_SIZE
    )
    assert sim.u8(patcher.FLASH_WRITE_GUARD) == 0
    assert any(op.kind == "erase" and op.offset == patcher.BOOTGUARD_LOG_PHYS and op.length == 0x1000 for op in sim.flash_ops)


# ==================================================================
# 3. Real 128 KiB ROM + Bank B crash-loop rollback -> untouched Bank A
# ==================================================================
def test_bootguard_6_crash_loop_invalidates_bank_b_and_real_rom_boots_bank_a(h6072_stock, h6072_rom, h6072_patched):
    patched, addrs = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched, ver_a=4, ver_b=5)
    bank_a_orig = bytes(flash[: patcher.BANK_SIZE])

    # Boots 1..5: each boots Bank B, records 0xFE, and crashes before 60 s confirm
    for boot_num in range(1, patcher.MAX_FAILED_BOOTS):
        sel = RomBoot(h6072_rom, bytes(flash)).locate_image()
        assert sel.bank == "B", f"boot {boot_num} should still select Bank B"
        sim = H6072Sim(h6072_rom, flash, bank="B")
        sim.call(addrs["boot_guard"])
        assert sim.resets == 0
        assert sim.u8(patcher.FLASH_WRITE_GUARD) == 0
        assert struct.unpack_from("<I", flash, patcher.BANK_B_CHECK_WORD_PHYS)[0] == patcher.CHECK_WORD
        assert flash[patcher.BOOTGUARD_LOG_PHYS : patcher.BOOTGUARD_LOG_PHYS + boot_num] == b"\xFE" * boot_num

    # Boot 6: trailing unconfirmed 0xFE count reaches MAX_FAILED_BOOTS (6) -> rollback!
    sel6 = RomBoot(h6072_rom, bytes(flash)).locate_image()
    assert sel6.bank == "B"
    sim6 = H6072Sim(h6072_rom, flash, bank="B")
    sim6.call(addrs["boot_guard"], expect_reset=True)

    # Verify guard set to 1 during writes and restored to 0 immediately
    assert sim6.resets == 1
    assert sim6.u8(patcher.FLASH_WRITE_GUARD) == 0
    assert flash[patcher.BOOTGUARD_LOG_PHYS : patcher.BOOTGUARD_LOG_PHYS + 6] == b"\xFE" * 6
    assert struct.unpack_from("<I", flash, patcher.BANK_B_CHECK_WORD_PHYS)[0] == 0x00000000
    assert any(
        op == FlashOp("write", patcher.BANK_B_CHECK_WORD_PHYS, 4, b"\x00\x00\x00\x00", 1)
        for op in sim6.flash_ops
    )

    # Bank A MUST be 100% byte-identical!
    assert bytes(flash[: patcher.BANK_SIZE]) == bank_a_orig

    # Real 128 KiB ROM MUST now deterministically select untouched stock Bank A!
    sel_after = RomBoot(h6072_rom, bytes(flash)).locate_image()
    assert sel_after.bank == "A"
    assert sel_after.header == patcher.IMAGE_BASE
    assert (sel_after.remap.base, sel_after.remap.size, sel_after.remap.target) == (0, 0, 0)


# ==================================================================
# 4. Bank A inert safety test (MUST NEVER touch Bank A!)
# ==================================================================
def test_bootguard_is_completely_inert_when_running_in_bank_a(h6072_stock, h6072_rom, h6072_patched):
    patched, addrs = h6072_patched
    # Put patched image in Bank A (ver 6) to prove runtime bank guard protects Bank A
    flash = make_dual_bank_flash(patched, patched, ver_a=6, ver_b=5)
    flash_before = bytes(flash)

    sel = RomBoot(h6072_rom, bytes(flash)).locate_image()
    assert sel.bank == "A"
    assert (sel.remap.base, sel.remap.size) == (0, 0)

    sim = H6072Sim(h6072_rom, flash, bank="A")
    sim.call(addrs["boot_guard"])

    assert sim.flash_ops == []
    assert bytes(flash) == flash_before
    assert struct.unpack_from("<I", flash, patcher.CHECK_WORD_OFFSET)[0] == patcher.CHECK_WORD
    assert sim.u8(patcher.FLASH_WRITE_GUARD) == 0
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_BG_ACTIVE) == 0
    assert sim.resets == 0

    # Even with dirty SYSCTRL+0x1C (0x0103A000 left over by ROM app_boot_load on fallback),
    # Bank A (0x50000014 == 0, 0x50000018 == 0) MUST stay 100% inert!
    sim_dirty = H6072Sim(h6072_rom, flash, bank="A", remap_override=(0, 0, 0x0103A000))
    sim_dirty.call(addrs["boot_guard"])
    assert sim_dirty.flash_ops == []
    assert bytes(flash) == flash_before
    assert sim_dirty.u8(patcher.PATCH_STATE_BASE + patcher.OFF_BG_ACTIVE) == 0

    # Even after 60 s tick, Bank A performs zero flash ops
    sim.now_ms = 120_000
    sim.call(addrs["main_tick"])
    assert sim.flash_ops == []
    assert bytes(flash) == flash_before


# ==================================================================
# 5. Patch 2 functional Unicorn tests
# ==================================================================
def test_e3_probe_and_bypasses_co_printf_hex_dump(h6072_stock, h6072_rom, h6072_patched):
    patched, _ = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")

    sim.feed_uart(0xE3)
    assert sim.uart_sent == [(0xE3, bytes([2, 3, 0x1F, 0xE8, 0x03, 132]))]
    assert sim.co_printf_calls == 0


def test_e0_rgb_white_per_pixel_cap_and_combined_psu_cap(h6072_stock, h6072_rom, h6072_patched):
    patched, addrs = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")

    # 1. Moderate RGB + white (well within PSU cap)
    pixels = [(10 + (i % 50), 20 + (i % 60), 30 + (i % 70)) for i in range(patcher.NUM_PIXELS)]
    sim.now_ms = 1000
    sim.feed_uart(0xE0, make_e0_payload(seq=7, lease_ms=400, ww=500, cw=300, pixels=pixels))

    assert sim.u8(patcher.MODE_PAUSE_FLAG) == 1
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_E0_ACTIVE) == 1
    assert sim.u16(patcher.PATCH_STATE_BASE + patcher.OFF_E0_SEQ) == 7
    assert sim.u32(patcher.PATCH_STATE_BASE + patcher.OFF_E0_DEADLINE) == 1400
    assert sim.pwm_calls == [(2, 20000, 500), (3, 20000, 300)]
    assert sim.u16(patcher.PWM_WW_CURR) == 500 and sim.u16(patcher.PWM_CW_CURR) == 300
    assert len(sim.ssp_fifo_calls) == 1 and sim.ssp_fifo_calls[0] == bytes(64)

    rgb_out = bytes(sim.uc.mem_read(patcher.RGB_TARGET_BUF, patcher.RGB_BYTES))
    grb_out = bytes(sim.uc.mem_read(patcher.WS2812_GRB_BUF, patcher.RGB_BYTES))
    for i, (r, g, b) in enumerate(pixels):
        assert tuple(rgb_out[3 * i : 3 * i + 3]) == (r, g, b)
        assert tuple(grb_out[3 * i : 3 * i + 3]) == (g, r, b)  # WS2812 GRB byte order

    # Stock 0x0100E2E0 is skipped while lease is active
    sim.now_ms = 1200
    sim.call(addrs["main_tick"])
    assert sim.stock_tick_calls == 0

    # 2. Per-pixel 490 cap (full white RGB, no white PWM)
    sim.pwm_calls.clear()
    sim.feed_uart(0xE0, make_e0_payload(seq=8, lease_ms=400, ww=0, cw=0, pixels=[(255, 255, 255)] * 132))
    rgb_capped = bytes(sim.uc.mem_read(patcher.RGB_TARGET_BUF, patcher.RGB_BYTES))
    for i in range(132):
        r, g, b = rgb_capped[3 * i : 3 * i + 3]
        assert r == g == b == (255 * 490) // 765  # 163
        assert r + g + b <= patcher.RGB_PIXEL_CAP

    # 3. White channel cap (<= 2399 each, sum <= 3118)
    sim.pwm_calls.clear()
    sim.feed_uart(0xE0, make_e0_payload(seq=9, lease_ms=400, ww=3000, cw=3000, pixels=[(0, 0, 0)] * 132))
    (_, _, ww_out), (_, _, cw_out) = sim.pwm_calls
    assert ww_out <= patcher.WHITE_CH_CAP and cw_out <= patcher.WHITE_CH_CAP
    assert ww_out + cw_out <= patcher.WHITE_SUM_CAP
    assert ww_out == cw_out == 1559

    # 4. Combined PSU cap sweep: RGB + white simultaneously -> load_rgb + load_w <= 1024 ALWAYS!
    for ww_in, cw_in, px in (
        (2399, 2399, (255, 255, 255)),  # 200% combined load (50/50 split)
        (2399, 0, (255, 255, 255)),     # 100% RGB + 77% single-channel warm white
        (1559, 1559, (200, 100, 50)),   # 71% RGB + 100% dual white
        (800, 800, (255, 0, 255)),      # >100% combined with magenta RGB
    ):
        sim.pwm_calls.clear()
        sim.feed_uart(0xE0, make_e0_payload(seq=10, lease_ms=400, ww=ww_in, cw=cw_in, pixels=[px] * 132))
        (_, _, ww_psu), (_, _, cw_psu) = sim.pwm_calls
        rgb_psu = bytes(sim.uc.mem_read(patcher.RGB_TARGET_BUF, patcher.RGB_BYTES))
        load_rgb = (sum(rgb_psu) * 1024) // patcher.RGB_TOTAL_MAX
        load_w = ((ww_psu + cw_psu) * 1024) // patcher.WHITE_SUM_CAP
        assert ww_psu <= patcher.WHITE_CH_CAP and cw_psu <= patcher.WHITE_CH_CAP
        assert ww_psu + cw_psu <= patcher.WHITE_SUM_CAP
        assert load_rgb + load_w <= 1024
        assert 970 <= load_rgb + load_w <= 1024
        assert all(sum(rgb_psu[3 * i : 3 * i + 3]) <= patcher.RGB_PIXEL_CAP for i in range(132))

    # 5. Wrong-length E0 is ignored cleanly
    sim.pwm_calls.clear()
    sim.feed_uart(0xE0, b"\x00" * 32)
    assert sim.pwm_calls == []


def test_e0_lease_expiry_zero_release_and_mutating_stock_cmd(h6072_stock, h6072_rom, h6072_patched):
    patched, addrs = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")

    # Lease capped at 1000 ms even if caller asks for 65535 ms
    sim.now_ms = 5000
    sim.feed_uart(0xE0, make_e0_payload(lease_ms=65535, ww=100))
    assert sim.u32(patcher.PATCH_STATE_BASE + patcher.OFF_E0_DEADLINE) == 6000

    # At 5999 ms still active
    sim.now_ms = 5999
    sim.call(addrs["main_tick"])
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_E0_ACTIVE) == 1
    assert sim.restore_calls == []

    # At 6000 ms lease expires -> restores stock ON via 0x01001FE0 and resumes 0x0100E2E0
    sim.now_ms = 6000
    sim.call(addrs["main_tick"])
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_E0_ACTIVE) == 0
    assert sim.u8(patcher.MODE_PAUSE_FLAG) == 0
    assert sim.restore_calls == ["on"]
    assert sim.stock_tick_calls == 1

    # C-06: E0 frames are ignored while the lamp is OFF. A lease started while ON and followed by
    # power-off still restores via 0x01001F9C on lease_ms == 0.
    sim.feed_uart(0xE0, make_e0_payload(lease_ms=500, ww=100))
    sim.uc.mem_write(LAMP_STATE_ADDR + 4, b"\x00")
    sim.restore_calls.clear()
    sim.feed_uart(0xE0, make_e0_payload(lease_ms=0))
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_E0_ACTIVE) == 0
    assert sim.u8(patcher.MODE_PAUSE_FLAG) == 0
    assert sim.restore_calls == ["off"]

    # Mutating stock command (e.g. 0x88 colour) releases E0 lease and runs stock handler
    sim.uc.mem_write(LAMP_STATE_ADDR + 4, b"\x01")
    sim.restore_calls.clear()
    sim.stock_uart_handlers_called.clear()
    sim.feed_uart(0xE0, make_e0_payload(lease_ms=500, ww=100))
    sim.feed_uart(0x88, bytes([255, 0, 0, 0, 0]))
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_E0_ACTIVE) == 0
    assert sim.u8(patcher.MODE_PAUSE_FLAG) == 0
    assert sim.restore_calls == ["on"]
    assert sim.stock_uart_handlers_called == [0x0100B194]


def test_e2_e1_microphone_control_rate_limit_and_beat(h6072_stock, h6072_rom, h6072_patched):
    patched, addrs = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")

    def sine(amp: int, n: int = 128) -> list[int]:
        return [int(amp * math.sin(2 * math.pi * 0.08 * i)) for i in range(n)]

    # Default OFF: query E2 -> [0, 10], PCM produces zero E1 reports
    sim.feed_uart(0xE2)
    assert sim.uart_sent[-1] == (0xE2, bytes([0, 10]))
    sim.uart_sent.clear()
    for t in range(10):
        sim.now_ms = 1000 + t * 20
        sim.setup_mic_ringbuf(sine(4000))
        sim.call(addrs["main_tick"])
    assert sim.uart_sent == []

    # Enable E2 -> [1, 10]
    sim.feed_uart(0xE2, b"\x01")
    assert sim.uart_sent[-1] == (0xE2, bytes([1, 10]))
    sim.uart_sent.clear()

    # Feed 15 quiet ticks (300 ms) then 1 loud burst then 10 quiet ticks -> rate <= 10 Hz & beat detected!
    reports: list[tuple[int, int, int, int]] = []
    amps = [400] * 15 + [12000] + [400] * 10
    for idx, amp in enumerate(amps):
        sim.now_ms = 2000 + idx * 20
        sim.setup_mic_ringbuf(sine(amp))
        before = len(sim.uart_sent)
        sim.call(addrs["main_tick"])
        for cmd, pl in sim.uart_sent[before:]:
            assert cmd == 0xE1 and len(pl) == 3
            reports.append((sim.now_ms, pl[0], pl[1], pl[2]))

    assert len(reports) >= 4
    # Strictly >= 100 ms between every consecutive E1 report (<= 10 Hz)
    assert all(b[0] - a[0] >= 100 for a, b in zip(reports, reports[1:]))
    # Peak is always >= level
    assert all(r[3] >= r[1] for r in reports)
    # Loud burst triggered beat=1 and high peak (> 200)
    assert any(r[2] == 1 and r[3] > 200 for r in reports)

    # Disable E2 -> stops reports cleanly
    sim.feed_uart(0xE2, b"\x00")
    assert sim.uart_sent[-1] == (0xE2, bytes([0, 10]))
    sim.uart_sent.clear()
    for t in range(10):
        sim.now_ms = 4000 + t * 20
        sim.setup_mic_ringbuf(sine(8000))
        sim.call(addrs["main_tick"])
    assert sim.uart_sent == []


def test_e4_uart_baud_switch_and_2s_auto_revert(h6072_stock, h6072_rom, h6072_patched):
    patched, addrs = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")

    # Invalid baud index rejected without switching UART0
    sim.now_ms = 1000
    sim.feed_uart(0xE4, bytes([12]))
    assert sim.uart_sent == [(0xE4, bytes([0xFF]))]
    assert sim.uart_init_calls == []

    # Valid switch to idx 10 (460800 baud): ACK at old baud, flush via 0x1C670, ROM uart_init(UART0, 10)
    sim.uart_sent.clear()
    sim.now_ms = 2000
    sim.feed_uart(0xE4, bytes([10]))
    assert sim.uart_sent == [(0xE4, bytes([10]))]
    assert sim.uart_finish_calls == 1
    assert sim.uart_init_calls == [(patcher.UART0_BASE, 10)]
    assert sim.uart0_dll == 2  # real ROM computed 14.7456 MHz / (16 * 460800) = 2!

    # Valid UART frame at 3500 ms resets timeout -> stays at 460800 at 5000 ms
    sim.now_ms = 3500
    sim.feed_uart(0xE3)
    sim.now_ms = 5000
    sim.call(addrs["main_tick"])
    assert len(sim.uart_init_calls) == 1

    # After 2000 ms silence (5500 ms), main_tick automatically reverts UART0 to 115200 (idx 8, DLL = 8)
    sim.now_ms = 5500
    sim.call(addrs["main_tick"])
    assert sim.uart_init_calls[-1] == (patcher.UART0_BASE, 8)
    assert sim.uart0_dll == 8  # real ROM computed 14.7456 MHz / (16 * 115200) = 8!
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_BAUD_SWITCHED) == 0


def test_e5_rf_remote_key_push_and_lease_release(h6072_stock, h6072_rom, h6072_patched):
    patched, addrs = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")

    # Start an E0 lease, then simulate RF Power button (0x07)
    sim.feed_uart(0xE0, make_e0_payload(lease_ms=500, ww=200))
    sim.rf_next_key = 0x07
    key = sim.call(addrs["rf_poll"])
    assert key == 0x07
    assert sim.uart_sent[-1] == (0xE5, bytes([0x07]))
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_E0_ACTIVE) == 0
    assert sim.u8(patcher.MODE_PAUSE_FLAG) == 0


GAIN_TABLE_CURRENT = 0x20005DA0   # 8 per-block gains read by the RGB renderer (ramped by 0x0100DE78)
GAIN_TABLE_TARGET = 0x20005DBC    # 8-byte gain table that 0x0100DCE0 fills
WHITE_GAIN_TARGET = 0x20005DA9    # white-PWM gain target: NOT written by BRIGHTNESS_APPLY (r1 = 0xF2)
RGB_RENDER = 0x0100DED4           # stock RGB renderer (smooth -> gain loop -> bit-banged output)
RGB_RENDER_GAIN_LOOP_DONE = 0x0100DFAE  # first insn after the 132-pixel gain loop; codes at sp+0x60


def render_led_codes(rom: bytes, stock: bytes, image: bytes, pixel: tuple[int, int, int], bri: int, mode: int = 0x04):
    """Run the REAL stock brightness chain (0x0100E2F4 -> 0x0100DCE0 gain table) and the REAL stock
    RGB gain loop of 0x0100DED4 on a scene frame of 132 identical `pixel`s; return the (R,G,B) codes
    that would be shifted out to the LEDs. The gain ramp (0x0100DE78) is modelled as settled."""
    sim = H6072Sim(rom, make_dual_bank_flash(stock, image), bank="B")
    sim.stub_brightness_target = False
    sim.now_ms = 100_000
    uc = sim.uc
    uc.mem_write(LAMP_STATE_ADDR + 0x0C, bytes([mode]))
    uc.mem_write(LAMP_STATE_ADDR + 0x06, bytes([bri]))
    white_before = sim.u8(WHITE_GAIN_TARGET)
    sim.call(BRIGHTNESS_APPLY, 0x20007400, patcher.RGB_BYTES, 0xF1, 0)
    assert sim.u8(WHITE_GAIN_TARGET) == white_before  # white PWM gain is untouched by the floor
    gains = bytes(uc.mem_read(GAIN_TABLE_TARGET, 8))
    assert len(set(gains)) == 1
    uc.mem_write(GAIN_TABLE_CURRENT, gains)
    frame = bytes(pixel) * patcher.NUM_PIXELS
    uc.mem_write(patcher.RGB_SMOOTH_BUF, frame)
    uc.mem_write(patcher.RGB_TARGET_BUF, frame)
    uc.reg_write(UC_ARM_REG_SP, STACK_TOP)
    uc.reg_write(UC_ARM_REG_LR, SENTINEL | 1)
    uc.emu_start(RGB_RENDER | 1, RGB_RENDER_GAIN_LOOP_DONE, count=2_000_000)
    assert uc.reg_read(UC_ARM_REG_PC) == RGB_RENDER_GAIN_LOOP_DONE
    out = bytes(uc.mem_read(uc.reg_read(UC_ARM_REG_SP) + 0x60, patcher.RGB_BYTES))
    leds = {out[i : i + 3] for i in range(0, patcher.RGB_BYTES, 3)}
    assert len(leds) == 1
    return gains[0], tuple(next(iter(leds)))


def test_scene_and_music_brightness_floor_lowered_to_2_percent(h6072_stock, h6072_rom, h6072_patched):
    patched, _ = h6072_patched
    rgb_buf = 0x20007400

    # (image, floor): effective gain = floor + (100 - floor) * bri // 100
    for label, image, floor in (("stock", h6072_stock, 30), ("patched", patched, 2)):
        flash = make_dual_bank_flash(h6072_stock, image)
        sim = H6072Sim(h6072_rom, flash, bank="B")
        for mode in (0x04, 0x0F):  # scene (0x04) and classic music (0x0F)
            for bri in (0, 1, 2, 50, 100):
                sim.brightness_calls.clear()
                sim.uc.mem_write(LAMP_STATE_ADDR + 0x0C, bytes([mode]))
                sim.uc.mem_write(LAMP_STATE_ADDR + 0x06, bytes([bri]))
                sim.call(BRIGHTNESS_APPLY, rgb_buf, patcher.RGB_BYTES, 0xF1, 0)
                assert sim.brightness_calls == [floor + (100 - floor) * bri // 100], f"{label} mode={mode:#x} bri={bri}"
        # Mode 0x15 keeps its own stock 3% floor in both images
        for bri, expected in ((0, 3), (100, 100)):
            sim.brightness_calls.clear()
            sim.uc.mem_write(LAMP_STATE_ADDR + 0x0C, bytes([0x15]))
            sim.uc.mem_write(LAMP_STATE_ADDR + 0x06, bytes([bri]))
            sim.call(BRIGHTNESS_APPLY, rgb_buf, patcher.RGB_BYTES, 0xF1, 0)
            assert sim.brightness_calls == [expected], f"{label} mode=0x15 bri={bri}"


def test_real_renderer_led_codes_at_the_2_percent_floor(h6072_stock, h6072_rom, h6072_patched):
    """What actually reaches the WS2812 strip at the floor, from the real stock gain loop.
    At 2% a full-white pixel is a clean (5,5,5) and pure R/G/B are 5 (a 1% floor would hit the stock
    renderer's G 1..2 -> 3 / B 1..3 -> 4 clamps and give R2 G3 B4). Dim mid-greys still shift hue
    (the clamps apply to small non-zero codes) and channels below ~50 of 255 round to 0."""
    patched, _ = h6072_patched

    def render(image, pixel, bri, mode=0x04):
        return render_led_codes(h6072_rom, h6072_stock, image, pixel, bri, mode)

    for bri in (0, 1):  # both give the 2% floor
        assert render(patched, (255, 255, 255), bri) == (2, (5, 5, 5))
        assert render(patched, (255, 0, 0), bri) == (2, (5, 0, 0))
        assert render(patched, (0, 255, 0), bri) == (2, (0, 5, 0))
        assert render(patched, (0, 0, 255), bri) == (2, (0, 0, 5))
        assert render(patched, (255, 120, 0), bri) == (2, (5, 3, 0))
        assert render(patched, (200, 200, 200), bri) == (2, (4, 4, 4))
        assert render(patched, (30, 30, 30), bri) == (2, (0, 0, 0))
    assert render(patched, (255, 255, 255), 0, mode=0x0F) == (2, (5, 5, 5))  # music mode too
    assert render(patched, (255, 255, 255), 2) == (3, (7, 7, 7))
    # Stock floor was 30% -> 76/255
    assert render(h6072_stock, (255, 255, 255), 0) == (30, (76, 76, 76))
    # Full brightness is bit-exact in both images
    for image in (h6072_stock, patched):
        assert render(image, (255, 120, 0), 100) == (100, (255, 120, 0))


def test_hook_sites_branch_and_return_cleanly(h6072_stock, h6072_rom, h6072_patched):
    """Execute directly from the patched stock hook sites 0x01019FD2 (user_entry tail) and
    0x01001F52 (lamp_main_tick tail) to prove the patched `bl` instructions land on the exact
    routines and return cleanly through stock epilogues."""
    patched, _ = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched, ver_a=4, ver_b=5)
    sim = H6072Sim(h6072_rom, flash, bank="B")

    # 1. user_entry(0) epilogue at 0x01019FD2: bl boot_guard; add sp,#8; pop {r4,r5,r6,pc}
    uc = sim.uc
    sp = STACK_TOP - 24
    uc.mem_write(sp, struct.pack("<6I", 0, 0, 0, 0, 0, SENTINEL | 1))
    uc.reg_write(UC_ARM_REG_SP, sp)
    uc.emu_start(patcher.HOOK_USER_ENTRY | 1, SENTINEL, count=500_000)
    assert uc.reg_read(UC_ARM_REG_PC) == SENTINEL
    assert flash[patcher.BOOTGUARD_LOG_PHYS] == 0xFE
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_BG_ACTIVE) == 1

    # 2. lamp_main_tick epilogue at 0x01001F52: bl main_tick; movs r0,#0; pop {r3,r4,r5,pc}
    sim.now_ms = 60_000
    sp2 = STACK_TOP - 16
    uc.mem_write(sp2, struct.pack("<4I", 0, 0, 0, SENTINEL | 1))
    uc.reg_write(UC_ARM_REG_SP, sp2)
    uc.emu_start(patcher.HOOK_MAIN_TICK | 1, SENTINEL, count=500_000)
    assert uc.reg_read(UC_ARM_REG_PC) == SENTINEL
    assert flash[patcher.BOOTGUARD_LOG_PHYS] == 0xFC
    assert sim.stock_tick_calls == 1


# ==================================================================
# 6. Review regression tests
# ==================================================================
def test_e0_ws2812_busy_spin_wait_timeout_and_idx_clear_order(h6072_stock, h6072_rom, h6072_patched):
    """Regression test for SSP0 ISR race:
    - Clears WS2812_IDX_REG = 0 BEFORE setting WS2812_BUSY_FLAG = 1 and calling SSP_PUT_FIFO.
    - Waits bounded <= 10 ms while WS2812_BUSY_FLAG == 1; proceeds cleanly if it clears in time.
    - Skips overwriting WS2812_GRB_BUF / re-triggering SPI if busy stays stuck > 10 ms."""
    patched, _ = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")

    # 1. Pre-seed non-zero WS2812_IDX_REG (0x123) and simulate busy clearing after 4 ms
    sim.now_ms = 1000
    sim.uc.mem_write(patcher.WS2812_IDX_REG, struct.pack("<H", 0x0123))
    sim.uc.mem_write(patcher.WS2812_BUSY_FLAG, b"\x01")
    sim.millis_step_while_busy = 1
    sim.ws2812_clear_at_ms = 1004  # clears at 4 ms (<= 10 ms bound)
    sim.feed_uart(0xE0, make_e0_payload(lease_ms=500, ww=120, cw=80, pixels=[(10, 20, 30)] * 132))

    assert sim.now_ms >= 1004
    assert len(sim.ssp_fifo_calls) == 1
    assert sim.ws2812_idx_at_fifo == [0]   # cleared BEFORE SSP_PUT_FIFO!
    assert sim.ws2812_busy_at_fifo == [1]  # busy set BEFORE SSP_PUT_FIFO!
    grb = bytes(sim.uc.mem_read(patcher.WS2812_GRB_BUF, 3))
    assert grb == bytes([20, 10, 30])

    # 2. Simulate WS2812_BUSY_FLAG stuck == 1 past the 10 ms timeout -> skip GRB write & SPI trigger
    sim.ssp_fifo_calls.clear()
    sim.pwm_calls.clear()
    sim.now_ms = 2000
    sim.uc.mem_write(patcher.WS2812_BUSY_FLAG, b"\x01")
    sim.ws2812_clear_at_ms = None  # never clears
    sim.feed_uart(0xE0, make_e0_payload(lease_ms=500, ww=250, cw=150, pixels=[(99, 88, 77)] * 132))

    assert sim.now_ms >= 2011              # bounded wait stopped right after 10 ms
    assert sim.ssp_fifo_calls == []        # did NOT re-trigger SPI
    assert bytes(sim.uc.mem_read(patcher.WS2812_GRB_BUF, 3)) == bytes([20, 10, 30])  # no mid-transfer tear
    assert sim.pwm_calls == [(2, 20000, 250), (3, 20000, 150)]  # white PWM & lease still updated
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_E0_ACTIVE) == 1


def test_e0_release_zeros_all_white_pwm_on_on_and_off_restore(h6072_stock, h6072_rom, h6072_patched):
    """Regression test: e0_release() must zero all 4 PWM_{WW,CW}_{CURR,TGT} halfwords and drive
    PWM_UPDATE(2, 20000, 0) + PWM_UPDATE(3, 20000, 0) before restoring ON or OFF stock state."""
    patched, _ = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")

    for power_byte, expected_restore in ((1, "on"), (0, "off")):
        # E0 frames are only accepted while the lamp is on; power the lamp off afterwards so the
        # lease-0 release exercises the stock OFF restore path.
        sim.uc.mem_write(LAMP_STATE_ADDR + 4, b"\x01")
        sim.feed_uart(0xE0, make_e0_payload(lease_ms=500, ww=900, cw=700))
        sim.uc.mem_write(LAMP_STATE_ADDR + 4, bytes([power_byte]))
        assert sim.u16(patcher.PWM_WW_CURR) == 900 and sim.u16(patcher.PWM_WW_TGT) == 900
        assert sim.u16(patcher.PWM_CW_CURR) == 700 and sim.u16(patcher.PWM_CW_TGT) == 700

        sim.pwm_calls.clear()
        sim.restore_calls.clear()
        sim.feed_uart(0xE0, make_e0_payload(lease_ms=0))

        assert sim.u16(patcher.PWM_WW_CURR) == 0
        assert sim.u16(patcher.PWM_WW_TGT) == 0
        assert sim.u16(patcher.PWM_CW_CURR) == 0
        assert sim.u16(patcher.PWM_CW_TGT) == 0
        assert sim.pwm_calls == [(2, 20000, 0), (3, 20000, 0)]
        assert sim.restore_calls == [expected_restore]


def test_mutating_0x83_releases_e0_while_0xaa_0xa4_0xa5_keep_lease_alive(h6072_stock, h6072_rom, h6072_patched):
    """Regression test: UART 0x83 (20-byte BLE frame injector) releases E0, whereas non-lighting
    0xAA (clock sync) and 0xA4/0xA5 (Wi-Fi status) do NOT terminate an active E0 lease."""
    patched, _ = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")

    sim.now_ms = 1000
    sim.feed_uart(0xE0, make_e0_payload(lease_ms=500, ww=300))
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_E0_ACTIVE) == 1

    # Non-lighting stock commands must NOT drop the active E0 lease
    for cmd, handler_addr in ((0xAA, 0x0100A914), (0xA4, 0x0100A9D0), (0xA5, 0x0100AA10)):
        sim.stock_uart_handlers_called.clear()
        sim.restore_calls.clear()
        sim.feed_uart(cmd, b"\x00\x01\x02\x03")
        assert sim.stock_uart_handlers_called == [handler_addr]
        assert sim.restore_calls == []
        assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_E0_ACTIVE) == 1
        assert sim.u8(patcher.MODE_PAUSE_FLAG) == 1

    # Mutating 0x83 MUST release E0 and pass through to stock 0x0100AA1A
    sim.stock_uart_handlers_called.clear()
    sim.restore_calls.clear()
    ble_frame = bytes([0x33, 0x01, 0x01]) + bytes(16) + bytes([0x33])
    sim.feed_uart(0x83, ble_frame)
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_E0_ACTIVE) == 0
    assert sim.u8(patcher.MODE_PAUSE_FLAG) == 0
    assert sim.restore_calls == ["on"]
    assert sim.stock_uart_handlers_called == [0x0100AA1A]


def test_mic_rate_limit_works_when_millis_is_zero(h6072_stock, h6072_rom, h6072_patched):
    """Regression test: dedicated OFF_MIC_SENT flag keeps 10 Hz rate-limiting intact even if
    the first E1 report is emitted at MILLIS() == 0 (after the initial cold-start flush tick)."""
    patched, addrs = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")

    pcm = [int(4000 * math.sin(2 * math.pi * 0.08 * i)) for i in range(128)]
    sim.now_ms = 0
    sim.feed_uart(0xE2, b"\x01")
    sim.uart_sent.clear()

    # First tick flushes stale ringbuf without emitting E1
    sim.call(addrs["main_tick"])
    assert sim.uart_sent == []
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_MIC_FLUSH) == 0

    # t = 0 ms: first live E1 sent, OFF_MIC_SENT becomes 1
    sim.setup_mic_ringbuf(pcm)
    sim.call(addrs["main_tick"])
    assert len(sim.uart_sent) == 1 and sim.uart_sent[0][0] == 0xE1
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_MIC_SENT) == 1

    # t = 20, 40, 60, 80 ms: MUST be rate-limited even though MIC_LAST_MS == 0!
    for t in (20, 40, 60, 80):
        sim.now_ms = t
        sim.setup_mic_ringbuf(pcm)
        sim.call(addrs["main_tick"])
    assert len(sim.uart_sent) == 1

    # t = 100 ms: second E1 allowed
    sim.now_ms = 100
    sim.setup_mic_ringbuf(pcm)
    sim.call(addrs["main_tick"])
    assert len(sim.uart_sent) == 2 and sim.uart_sent[1][0] == 0xE1


def test_mic_cold_start_while_lamp_is_off(h6072_stock, h6072_rom, h6072_patched):
    """Cold-start microphone reporting works cleanly while the lamp is OFF (LAMP_IS_ON == 0)."""
    patched, addrs = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")

    # Turn lamp OFF and verify stock LAMP_IS_ON() returns 0
    sim.uc.mem_write(LAMP_STATE_ADDR + 4, b"\x00")
    assert sim.call(patcher.LAMP_IS_ON) == 0

    # Enable E2 while lamp is OFF (cold-inits ringbuf because MIC_RINGBUF_PTR == 0)
    sim.now_ms = 1000
    sim.feed_uart(0xE2, b"\x01")
    assert sim.uart_sent[-1] == (0xE2, bytes([1, 10]))
    assert sim.audio_init_calls == 1
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_MIC_FLUSH) == 1
    sim.uart_sent.clear()

    # First tick flushes cleanly without emitting E1
    sim.now_ms = 1020
    sim.call(addrs["main_tick"])
    assert sim.uart_sent == []
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_MIC_FLUSH) == 0

    # Subsequent live audio ticks while lamp remains OFF emit live E1 frames at <= 10 Hz
    live_pcm = [int(4000 * math.sin(2 * math.pi * 0.08 * i)) for i in range(160)]
    expected_level = (sum(abs(x) for x in live_pcm) // len(live_pcm)) >> patcher.MIC_LEVEL_SHIFT
    reports: list[tuple[int, int, int, int]] = []
    for tick in range(12):
        sim.now_ms = 1040 + tick * 20
        assert sim.push_mic_samples(live_pcm) == len(live_pcm)
        before = len(sim.uart_sent)
        sim.call(addrs["main_tick"])
        for cmd, pl in sim.uart_sent[before:]:
            assert cmd == 0xE1 and len(pl) == 3
            reports.append((sim.now_ms, pl[0], pl[1], pl[2]))

    assert sim.call(patcher.LAMP_IS_ON) == 0
    assert len(reports) >= 3
    assert all(b[0] - a[0] >= 100 for a, b in zip(reports, reports[1:]))
    assert all(r[1] == expected_level and r[3] == expected_level for r in reports)


def test_mic_flushes_stale_loud_backlog_before_first_e1(h6072_stock, h6072_rom, h6072_patched):
    """Stale loud PCM samples queued before E2 01 are completely flushed on the first tick
    and must NOT leak into the first live E1 report."""
    patched, addrs = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")

    # Seed 500 loud stale samples (near full 512-sample ring buffer) while mic reporting is OFF
    stale_loud = [24000 if (i & 1) == 0 else -24000 for i in range(500)]
    sim.setup_mic_ringbuf(stale_loud)
    assert sim.call(patcher.MIC_SAMPLE_COUNT) == 500

    # Enable E2 01: sets OFF_MIC_FLUSH = 1 and zeroes EMA/peak/beat/sent baseline
    sim.now_ms = 5000
    sim.feed_uart(0xE2, b"\x01")
    assert sim.uart_sent[-1] == (0xE2, bytes([1, 10]))
    assert sim.audio_init_calls == 0  # ringbuf already existed
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_MIC_FLUSH) == 1
    assert sim.u32(patcher.PATCH_STATE_BASE + patcher.OFF_MIC_AVG) == 0
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_MIC_PEAK) == 0
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_MIC_BEAT) == 0
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_MIC_SENT) == 0
    sim.uart_sent.clear()

    # First tick drains all 500 stale samples (4 batches: 128+128+128+116) and emits ZERO E1!
    sim.now_ms = 5020
    sim.call(addrs["main_tick"])
    assert sim.uart_sent == []
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_MIC_FLUSH) == 0
    assert sim.call(patcher.MIC_SAMPLE_COUNT) == 0

    # Next tick with quiet live audio reports low level (zero stale loud burst leakage!)
    quiet_live = [320 if (i & 1) == 0 else -320 for i in range(160)]
    assert sim.push_mic_samples(quiet_live) == 160
    sim.now_ms = 5040
    sim.call(addrs["main_tick"])
    assert len(sim.uart_sent) == 1
    cmd, pl = sim.uart_sent[0]
    assert cmd == 0xE1 and len(pl) == 3
    level, beat, peak = pl
    assert level == (320 >> patcher.MIC_LEVEL_SHIFT) == 10
    assert beat == 0
    assert peak == 10
    assert sim.call(patcher.MIC_SAMPLE_COUNT) == 0


def test_mic_sustained_8khz_stream_drains_without_backlog(h6072_stock, h6072_rom, h6072_patched):
    """Sustained 8 kHz stream (160 samples per 20 ms tick across circular wrap-arounds) drains
    completely on every tick with zero leftover backlog, and averages accurately across batches."""
    patched, addrs = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")

    sim.setup_mic_ringbuf([])
    sim.now_ms = 1000
    sim.feed_uart(0xE2, b"\x01")
    sim.uart_sent.clear()

    # Flush tick
    sim.call(addrs["main_tick"])
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_MIC_FLUSH) == 0

    # 20 consecutive 20 ms ticks x 160 samples = 3,200 samples (> 3x 1024-byte circular buffer)
    reports: list[tuple[int, int, int, int]] = []
    for tick in range(20):
        sim.now_ms = 1020 + tick * 20
        # 160 samples (> MIC_MAX_DRAIN_SAMPLES=128) forces 2 batches (128 + 32) every tick
        chunk = [640 if (i & 1) == 0 else -640 for i in range(160)]
        assert sim.push_mic_samples(chunk) == 160
        assert sim.call(patcher.MIC_SAMPLE_COUNT) == 160
        before = len(sim.uart_sent)
        sim.call(addrs["main_tick"])
        # Zero leftover samples in ring buffer after every single tick!
        assert sim.call(patcher.MIC_SAMPLE_COUNT) == 0, f"backlog left on tick {tick}"
        for cmd, pl in sim.uart_sent[before:]:
            assert cmd == 0xE1 and len(pl) == 3
            reports.append((sim.now_ms, pl[0], pl[1], pl[2]))

    assert len(reports) == 4  # ticks 0, 5, 10, 15 (1020, 1120, 1220, 1320 ms)
    assert all(b[0] - a[0] >= 100 for a, b in zip(reports, reports[1:]))
    assert all(r[1] == (640 >> patcher.MIC_LEVEL_SHIFT) == 20 for r in reports)

    # Multi-batch accuracy check: 320 samples spanning 3 batches (128 quiet + 192 loud)
    # avg = (128*320 + 192*3520) / 320 = 2240 -> 2240 >> 5 = 70
    sim.uart_sent.clear()
    sim.now_ms = 2000
    mixed = [320] * 128 + [-3520] * 192
    assert sim.push_mic_samples(mixed) == 320
    sim.call(addrs["main_tick"])
    assert sim.call(patcher.MIC_SAMPLE_COUNT) == 0
    assert len(sim.uart_sent) == 1
    assert sim.uart_sent[0][0] == 0xE1
    assert sim.uart_sent[0][1][0] == 70

    # Empty ring buffer tick must safely guard total_samples == 0 without divide-by-zero or E1
    sim.uart_sent.clear()
    sim.now_ms = 2200
    sim.call(addrs["main_tick"])
    assert sim.uart_sent == []


def test_mic_e2_enable_calls_audio_init_when_ringbuf_is_null(h6072_stock, h6072_rom, h6072_patched):
    """When MIC_RINGBUF_PTR == 0 on E2 01, AUDIO_INIT (0x01019058) is invoked to cold-init
    the codec/I2S/ringbuf; re-enabling once initialized does not call AUDIO_INIT again;
    failed AUDIO_INIT (leaving MIC_RINGBUF_PTR == 0) stays null-safe on main_tick."""
    patched, addrs = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")

    # 1. Cold-init when MIC_RINGBUF_PTR == 0
    assert sim.u32(patcher.MIC_RINGBUF_PTR) == 0
    assert sim.audio_init_calls == 0
    sim.feed_uart(0xE2, b"\x01")
    assert sim.audio_init_calls == 1
    assert sim.u32(patcher.MIC_RINGBUF_PTR) != 0
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_MIC_EN) == 1
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_MIC_FLUSH) == 1
    assert sim.uart_sent[-1] == (0xE2, bytes([1, 10]))

    # 2. Disable -> re-enable while MIC_RINGBUF_PTR != 0 does NOT re-call AUDIO_INIT
    sim.feed_uart(0xE2, b"\x00")
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_MIC_EN) == 0
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_MIC_FLUSH) == 0
    sim.feed_uart(0xE2, b"\x01")
    assert sim.audio_init_calls == 1
    assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_MIC_FLUSH) == 1

    # 3. Null-safety if AUDIO_INIT fails and leaves MIC_RINGBUF_PTR == 0
    sim_fail = H6072Sim(h6072_rom, flash, bank="B")
    sim_fail.audio_init_allocates = False
    sim_fail.feed_uart(0xE2, b"\x01")
    assert sim_fail.audio_init_calls == 1
    assert sim_fail.u32(patcher.MIC_RINGBUF_PTR) == 0
    sim_fail.uart_sent.clear()
    sim_fail.call(addrs["main_tick"])
    assert sim_fail.uart_sent == []


def test_bootguard_sector_wrap_preserves_failure_count_across_erase(h6072_stock, h6072_rom, h6072_patched):
    """Regression test: when the 4 KiB log sector is full with 4094*0xFC + 2*0xFE (2 prior failed
    boots), wrapping/erasing 0x73000 preserves the unconfirmed failure count so rollback still
    triggers on exactly the 6th consecutive failed boot."""
    patched, addrs = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched, ver_a=4, ver_b=5)
    bank_a_orig = bytes(flash[: patcher.BANK_SIZE])

    # Pre-fill entire 4096-byte log sector: 4094 confirmed (0xFC) + 2 unconfirmed (0xFE)
    flash[patcher.BOOTGUARD_LOG_PHYS : patcher.BOOTGUARD_LOG_PHYS + 4094] = b"\xFC" * 4094
    flash[patcher.BOOTGUARD_LOG_PHYS + 4094 : patcher.BOOTGUARD_LOG_PHYS + 4096] = b"\xFE\xFE"

    # Failed boot #3 (wraps sector): must erase 0x73000 AND write 3 bytes of 0xFE at 0x73000..0x73002
    sim3 = H6072Sim(h6072_rom, flash, bank="B")
    sim3.call(addrs["boot_guard"])
    assert sim3.resets == 0
    assert sim3.u8(patcher.FLASH_WRITE_GUARD) == 0
    assert flash[patcher.BOOTGUARD_LOG_PHYS : patcher.BOOTGUARD_LOG_PHYS + 4] == bytearray([0xFE, 0xFE, 0xFE, 0xFF])
    assert sim3.u16(patcher.PATCH_STATE_BASE + patcher.OFF_BG_LOG_IDX) == 2
    assert sim3.u8(patcher.PATCH_STATE_BASE + patcher.OFF_BG_FAIL_CNT) == 3

    # Failed boots #4 and #5 continue booting Bank B
    for expected_cnt in (4, 5):
        sim = H6072Sim(h6072_rom, flash, bank="B")
        sim.call(addrs["boot_guard"])
        assert sim.resets == 0
        assert sim.u8(patcher.PATCH_STATE_BASE + patcher.OFF_BG_FAIL_CNT) == expected_cnt
        assert struct.unpack_from("<I", flash, patcher.BANK_B_CHECK_WORD_PHYS)[0] == patcher.CHECK_WORD

    # Failed boot #6 MUST trigger rollback to untouched stock Bank A!
    sim6 = H6072Sim(h6072_rom, flash, bank="B")
    sim6.call(addrs["boot_guard"], expect_reset=True)
    assert sim6.resets == 1
    assert sim6.u8(patcher.FLASH_WRITE_GUARD) == 0
    assert struct.unpack_from("<I", flash, patcher.BANK_B_CHECK_WORD_PHYS)[0] == 0x00000000
    assert bytes(flash[: patcher.BANK_SIZE]) == bank_a_orig

    sel_after = RomBoot(h6072_rom, bytes(flash)).locate_image()
    assert sel_after.bank == "A"
    assert sel_after.header == patcher.IMAGE_BASE


def _bl_callers(img: bytes, target: int, limit: int = 0x0103224C) -> list[int]:
    """Addresses of every Thumb-2 `bl target` in the XIP code part of an image (below the SRAM scatter data)."""
    out = []
    for off in range(0, limit - patcher.IMAGE_BASE - 3, 2):
        hw1, hw2 = struct.unpack_from("<HH", img, off)
        if (hw1 & 0xF800) != 0xF000 or (hw2 & 0xD000) != 0xD000:
            continue
        s = (hw1 >> 10) & 1
        i1 = (~(((hw2 >> 13) & 1) ^ s)) & 1
        i2 = (~(((hw2 >> 11) & 1) ^ s)) & 1
        imm = (s << 24) | (i1 << 23) | (i2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
        if s:
            imm -= 1 << 25
        if patcher.IMAGE_BASE + off + 4 + imm == target:
            out.append(patcher.IMAGE_BASE + off)
    return out


def test_stock_starts_the_audio_chain_once_at_boot_and_has_no_stop_path(h6072_stock, h6072_patched):
    """C-05 evidence. The H6072 stock app start-up (0x01001DB4, called from 0x010001D0) is the ONLY
    caller of AUDIO_INIT (codec + I2S + IRQ 9 + ring buffer), and the stock code area contains no
    other IRQ-9 enable. So the running audio chain IS the stock idle state and there is no stock
    teardown to call; the patch must never add one (E2 [0] only stops reports and draining)."""
    patched, addrs = h6072_patched
    assert _bl_callers(h6072_stock, 0x01001DB4) == [0x010001D0]
    assert _bl_callers(h6072_stock, patcher.AUDIO_INIT) == [0x01001DB6]
    # The patch adds exactly one more caller (the null-ringbuf guard in the E2 [1] handler)
    callers = _bl_callers(patched, patcher.AUDIO_INIT, limit=patcher.IMAGE_BASE + len(patched))
    assert callers[0] == 0x01001DB6 and len(callers) == 2
    assert addrs["uart_rx"] <= callers[1] < addrs["main_tick"]
    # ...and none from the tick (nothing in the tick can start or stop audio hardware)
    assert not any(addrs["main_tick"] <= c < addrs["rf_poll"] for c in callers)


def test_e2_off_touches_no_audio_hardware_and_on_off_on_cycles_restart_cleanly(h6072_stock, h6072_rom, h6072_patched):
    patched, addrs = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")
    st = patcher.PATCH_STATE_BASE

    # Stock already ran AUDIO_INIT at boot: ring buffer exists, the ISR keeps filling it.
    sim.setup_mic_ringbuf([])
    loud = [24000 if (i & 1) == 0 else -24000 for i in range(250)]
    quiet = [320 if (i & 1) == 0 else -320 for i in range(160)]

    for cycle in range(3):
        # ISR keeps queueing stale loud PCM while reporting is off (stock idle behaviour)
        sim.push_mic_samples(loud)
        sim.now_ms += 1000
        sim.uart_sent.clear()
        sim.feed_uart(0xE2, b"\x01")
        assert sim.uart_sent[-1] == (0xE2, bytes([1, 10]))
        assert sim.u8(st + patcher.OFF_MIC_FLUSH) == 1

        # first tick: stale flush (4x128 drain), no E1
        sim.now_ms += 20
        reads = sim.audio_reads
        sim.uart_sent.clear()
        sim.call(addrs["main_tick"])
        assert sim.audio_reads > reads
        assert sim.uart_sent == []
        assert sim.u8(st + patcher.OFF_MIC_FLUSH) == 0
        assert sim.call(patcher.MIC_SAMPLE_COUNT) == 0

        # live quiet audio -> exactly one E1 with the quiet level (no stale-loud leakage)
        assert sim.push_mic_samples(quiet) == 160
        sim.now_ms += 20
        sim.call(addrs["main_tick"])
        assert [c for c, _ in sim.uart_sent] == [0xE1]
        assert sim.uart_sent[0][1][0] == (320 >> patcher.MIC_LEVEL_SHIFT)

        # E2 [0]: reports stop, per-session state cleared, and from now on the patch makes NO audio
        # access of any kind (no sample count, no drain, no AUDIO_INIT) -> stock idle behaviour.
        sim.uart_sent.clear()
        sim.feed_uart(0xE2, b"\x00")
        assert sim.uart_sent == [(0xE2, bytes([0, 10]))]
        assert sim.u8(st + patcher.OFF_MIC_EN) == 0
        assert sim.u8(st + patcher.OFF_MIC_SENT) == 0
        assert sim.u8(st + patcher.OFF_MIC_FLUSH) == 0
        sim.push_mic_samples(loud[:100])
        reads = sim.audio_reads
        sim.uart_sent.clear()
        for _ in range(10):
            sim.now_ms += 20
            sim.call(addrs["main_tick"])
        assert sim.audio_reads == reads
        assert sim.uart_sent == []
        assert sim.audio_init_calls == 0  # never re-initialised: the stock chain stays up
        assert sim.u32(patcher.MIC_RINGBUF_PTR) != 0


def test_e0_ignored_while_lamp_off_but_lease_zero_still_released(h6072_stock, h6072_rom, h6072_patched):
    """C-06: the stock OFF state stays dark and unchanged; lease_ms == 0 is still accepted."""
    patched, addrs = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")
    st = patcher.PATCH_STATE_BASE
    frame = make_e0_payload(seq=9, lease_ms=1000, ww=2399, cw=2399, pixels=[(255, 255, 255)] * patcher.NUM_PIXELS)

    def snapshot():
        return (
            bytes(sim.uc.mem_read(patcher.RGB_TARGET_BUF, patcher.RGB_BYTES)),
            bytes(sim.uc.mem_read(patcher.RGB_SMOOTH_BUF, patcher.RGB_BYTES)),
            bytes(sim.uc.mem_read(patcher.WS2812_GRB_BUF, patcher.RGB_BYTES)),
            bytes(sim.uc.mem_read(patcher.PWM_WW_CURR, 2)),
            bytes(sim.uc.mem_read(patcher.PWM_WW_TGT, 2)),
            bytes(sim.uc.mem_read(patcher.PWM_CW_CURR, 2)),
            bytes(sim.uc.mem_read(patcher.PWM_CW_TGT, 2)),
            sim.u8(patcher.MODE_PAUSE_FLAG),
            sim.u8(st + patcher.OFF_E0_ACTIVE),
            sim.u32(st + patcher.OFF_E0_DEADLINE),
        )

    # 1. Lamp OFF: frames with a lease change nothing at all
    sim.uc.mem_write(LAMP_STATE_ADDR + 4, b"\x00")
    before = snapshot()
    sim.now_ms = 1000
    for _ in range(3):
        sim.feed_uart(0xE0, frame)
    assert snapshot() == before
    assert sim.pwm_calls == [] and sim.ssp_fifo_calls == [] and sim.restore_calls == []
    sim.call(addrs["main_tick"])
    assert sim.stock_tick_calls == 1  # stock keeps running its own (dark) off state

    # 2. Lamp ON: accepted as before
    sim.uc.mem_write(LAMP_STATE_ADDR + 4, b"\x01")
    sim.feed_uart(0xE0, frame)
    assert sim.u8(st + patcher.OFF_E0_ACTIVE) == 1 and len(sim.pwm_calls) == 2
    deadline = sim.u32(st + patcher.OFF_E0_DEADLINE)

    # 3. Lamp switched OFF mid-lease: further frames are dropped (lease is not extended, no new output)
    sim.uc.mem_write(LAMP_STATE_ADDR + 4, b"\x00")
    sim.now_ms = 1500
    sim.pwm_calls.clear()
    n_fifo = len(sim.ssp_fifo_calls)
    sim.feed_uart(0xE0, frame)
    assert sim.pwm_calls == [] and len(sim.ssp_fifo_calls) == n_fifo
    assert sim.u32(st + patcher.OFF_E0_DEADLINE) == deadline

    # 4. lease_ms == 0 is still accepted while off and restores the stock OFF state
    sim.restore_calls.clear()
    sim.feed_uart(0xE0, make_e0_payload(lease_ms=0))
    assert sim.u8(st + patcher.OFF_E0_ACTIVE) == 0 and sim.u8(patcher.MODE_PAUSE_FLAG) == 0
    assert sim.restore_calls == ["off"]


def test_e0_psu_scaled_frame_never_exceeds_the_cap_exactly(h6072_stock, h6072_rom, h6072_patched):
    """C-09: the old floor-rounded denominator let ww=cw=781 + RGB sum 32398 reach 1.00186 of the
    1024-unit cap. The denominator is now rounded up, so the OUTPUT frame is <= cap in exact
    arithmetic (not just in the integer-floored units)."""
    from fractions import Fraction
    import random

    patched, _ = h6072_patched
    flash = make_dual_bank_flash(h6072_stock, patched)
    sim = H6072Sim(h6072_rom, flash, bank="B")

    def exact_load(ww_in: int, cw_in: int, pixels: list[tuple[int, int, int]]) -> Fraction:
        sim.pwm_calls.clear()
        sim.now_ms += 10
        sim.feed_uart(0xE0, make_e0_payload(lease_ms=400, ww=ww_in, cw=cw_in, pixels=pixels))
        (_, _, ww_out), (_, _, cw_out) = sim.pwm_calls
        rgb = bytes(sim.uc.mem_read(patcher.RGB_TARGET_BUF, patcher.RGB_BYTES))
        assert all(sum(rgb[i : i + 3]) <= patcher.RGB_PIXEL_CAP for i in range(0, patcher.RGB_BYTES, 3))
        assert ww_out <= patcher.WHITE_CH_CAP and cw_out <= patcher.WHITE_CH_CAP
        assert ww_out + cw_out <= patcher.WHITE_SUM_CAP
        return Fraction(sum(rgb), patcher.RGB_TOTAL_MAX) + Fraction(ww_out + cw_out, patcher.WHITE_SUM_CAP)

    # The audited worst case: floors give 512 + 512 = 1024 (so the old code did not scale at all)
    # while the exact load was 1025.9 / 1024.
    pixels = [(82, 82, 82)] * 131 + [(57, 57, 58)]
    assert sum(map(sum, pixels)) == 32398
    assert (32398 << 10) // 64680 + (1562 << 10) // 3118 == 1024
    assert Fraction(32398, 64680) + Fraction(1562, 3118) > 1
    load = exact_load(781, 781, pixels)
    assert Fraction(99, 100) < load <= 1

    # Edge frames around the cap, plus a seeded sweep of near-cap frames
    rng = random.Random(6072)
    worst = load
    for _ in range(120):
        white_total = rng.randrange(1200, 1900)
        ww_in = rng.randrange(max(0, white_total - patcher.WHITE_CH_CAP), min(white_total, patcher.WHITE_CH_CAP) + 1)
        cw_in = white_total - ww_in
        rgb_sum = int((1 - Fraction(white_total, patcher.WHITE_SUM_CAP)) * patcher.RGB_TOTAL_MAX) + rng.randrange(-60, 61)
        rgb_sum = max(0, min(rgb_sum, patcher.RGB_TOTAL_MAX))
        px = []
        for i in range(patcher.NUM_PIXELS):
            s = rgb_sum // patcher.NUM_PIXELS + (1 if i < rgb_sum % patcher.NUM_PIXELS else 0)
            px.append((s - 2 * (s // 3), s // 3, s // 3))
        load = exact_load(ww_in, cw_in, px)
        assert load <= 1, (ww_in, cw_in, rgb_sum, float(load))
        worst = max(worst, load)
    assert worst <= 1
