"""BootGuard + Patch 2 (v2) Unicorn simulation tests for H60B0 (`tools/controller_patch.py`).

Covers:
1. Image audit (CRC, header untouched, exact allowed byte ranges, BootGuard boundary headroom, CLI).
2. Stock behaviour equivalence (`_scenario` also imported by `test_rom.py`).
3. Real-ROM 128 KiB H60B0 `BootGuard` (Bank B happy path, WDT direct-reset arming, RAM fault vectors,
   60 s confirm, log sector wrap preserving unconfirmed count, 6-boot crash-loop rollback -> Bank A,
   and Bank A 100% inert safety).
4. `E3` v2 capability probe (`[02, 04, 7F, E8, 03, 08]`).
5. `E0` 35-byte full-hardware stream (PD6 ring + hybrid PC6 RGB & PB6/PB7 white ripple + PD0/PD1 bottom,
   PC5/PD5/PC7 LED power rail activation, per-zone strict <= 100% caps, factory 24 W 1024-unit PSU cap,
   lease expiry/release, mutating stock command release, O(1) effect gate).
6. `E7` opt-in 3-zone power budget (`100..150%`, default `100%`, out-of-range rejection, per-zone <= 100%).
7. `E1` / `E2` always-available opt-in microphone (both existing music mode and non-music cold start/stop).
8. `E4` dynamic UART0 baud switching (`8..11` = `115200..921600`, real ROM divisors, 2 s auto-revert).
9. `E5` physical button gesture push (`PB1`/`PB5`, releases active `E0` lease).
10. `E6` ripple motor control (forward, reverse + 150 ms safe-reversal pause, pendulum auto-oscillate,
    ultra-slow 15 Hz, stock restore on mode 0 and power-off `0x86 [0]`).
11. True 2% night-light brightness floors across all 4 stock sites (SDK, DIY, scene 0x17, scene 0x18).

Runs 100% offline in Unicorn; nothing is flashed or sent to any hardware.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass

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

import controller_patch
from controller_sim.harness import (
    AUDIO_FIFO,
    AUDIO_FIFO_WRITE,
    AUDIO_RUNNING,
    LED_SET,
    OUT_BOTTOM,
    OUT_RING,
    OUT_RIPPLE,
    PWM_CEILING,
    PWM_CHANNELS,
    STATE_COPY,
    ZONE_BYTE,
)
from controller_sim.rom import RomBoot
from controller_sim.sim import govee_crc, ram_sections, zero_sections

from .conftest import STOCK_PATH, make_lamp


# ==================================================================
# 1. Image audit, checksum, exact byte diff, headroom & CLI
# ==================================================================
def test_patched_image_checksum_header_and_stock_bytes(stock_image, patched_image, tmp_path):
    assert controller_patch.check_image(patched_image, stock_image) == []
    assert struct.unpack_from("<I", patched_image, 0)[0] == govee_crc(patched_image[0x100:])
    assert patched_image[0x4:0x100] == stock_image[0x4:0x100]            # header, incl. 0x58 check word
    changed = [i for i in range(4, len(stock_image)) if stock_image[i] != patched_image[i]]
    assert changed
    for i in changed:
        assert any(off <= i < off + ln for off, ln in controller_patch.ALLOWED_MODIFIED_RANGES), (
            f"stray modified byte at {i:#x}"
        )
    for off, ln in controller_patch.ALLOWED_MODIFIED_RANGES:
        assert patched_image[off : off + ln] != stock_image[off : off + ln], f"hook site {off:#x} unchanged"
    assert patched_image[len(stock_image):][:1] != b""
    assert len(patched_image) <= controller_patch.MAX_PATCHED_SIZE       # strictly before 0x68000 / phys 0xD1000

    # CLI round-trip & --check --stock audit
    out_file = tmp_path / "h60b0_patched.bin"
    assert controller_patch.main([str(STOCK_PATH), "-o", str(out_file)]) == 0
    assert out_file.read_bytes() == patched_image
    assert controller_patch.main([str(out_file), "--check", "--stock", str(STOCK_PATH)]) == 0
    corrupt = bytearray(patched_image)
    corrupt[0x300] ^= 0xFF
    bad_file = tmp_path / "h60b0_bad.bin"
    bad_file.write_bytes(bytes(corrupt))
    assert controller_patch.main([str(bad_file), "--check", "--stock", str(STOCK_PATH)]) == 1


def test_gate_sites_are_every_stock_call_of_the_led_set_function(stock_image, patched_image):
    stock_sites = controller_patch.find_bl_sites(stock_image, LED_SET)
    assert stock_sites == list(controller_patch.GATE_SITES)              # nothing else reaches the LED library
    left = controller_patch.find_bl_sites(patched_image, LED_SET)
    assert left and all(a >= 0x01000000 + len(stock_image) for a in left)  # only the patch's own calls


def test_patch_is_deterministic_and_refuses_other_images(stock_image):
    assert controller_patch.patch_image(stock_image) == controller_patch.patch_image(stock_image)
    with pytest.raises(ValueError):
        controller_patch.patch_image(stock_image[:-4])
    with pytest.raises(ValueError):
        controller_patch.patch_image(controller_patch.patch_image(stock_image))   # already patched


def test_check_flags_a_broken_image(stock_image, patched_image):
    broken = bytearray(patched_image)
    broken[0x300] ^= 1
    assert controller_patch.check_image(bytes(broken), stock_image)


# ==================================================================
# 2. Stock behaviour unchanged (`_scenario` also imported by test_rom.py)
# ==================================================================
STOCK_FRAMES = [
    (0x88, bytes([10, 20, 30, 0x0F, 0xA0])),
    (0x88, bytes([200, 100, 50, 0x0A, 0x8C])),
    (0x88, bytes([255, 255, 255, 0x19, 0x64])),
    (0x86, b"\x01"), (0x87, b"\x01"), (0x86, b"\x00"), (0x87, b"\x00"),
    (0x88, bytes([0, 0, 0, 0x11, 0x94])),
    (0xE1, b"\x01\x02"), (0xE4, b""),                  # E1 is controller -> Wi-Fi only; empty E4 ignored
    (0xE0, b"\x00" * 12), (0xE0, b"\x00" * 32), (0xE0, b"\x00" * 33),  # wrong-length E0 ignored
    (0xE2, b"\x01\x02"),                               # E2 with > 1 byte ignored
    (0x7F, b"\x01"),                                   # unknown to both
]


def _scenario(sim):
    sim.mmio_writes.clear()
    sim.rom_calls.clear()
    sim.gpio_log.clear()
    sim.sent.clear()
    sim.mic_setup()
    sim.call(0x01008285, 0x01028993, 0)          # stock-style audio consumer; starts audio analysis task
    for n, (cmd, payload) in enumerate(STOCK_FRAMES):
        sim.uart(cmd, payload)
        seed = (payload + bytes(5))[:5]
        sim.submit([sim.item(OUT_RING, bytes(seed[i % 3] // 4 for i in range(24))),
                    sim.item(OUT_BOTTOM, bytes(3), (seed[3], seed[4] // 2))], entry=sim.render_entry())
        sim.mic_feed(sine(300 + 900 * (n % 4)))
        sim.run_tasks(20, steps=3)
    return {
        "mmio": [(w.addr, w.size, w.value) for w in sim.mmio_writes],
        "rom": [(c.name, tuple("heap" if a >> 28 == 3 else a for a in c.args))
                for c in sim.rom_calls if c.name != "rwip_time_get"],
        "gpio": list(sim.gpio_log),
        "state": sim.read(STATE_COPY, 0x60),
        "zone": sim.u8(ZONE_BYTE),
        "led": sim.read(0x20003C4C, 0x180),
        "audio": sim.read(0x20004530, 4) + sim.read(0x20004538, 0x14),
        "posts": list(sim.posts),
        "sent": list(sim.sent),
    }


def sine(amp, n=256, freq=0.05):
    return [int(amp * math.sin(2 * math.pi * freq * i)) for i in range(n)]


def test_stock_commands_behave_identically_after_patching(stock_lamp, patched_lamp):
    """Same frames, same LED writes, same audio analysis, with patch features idle/default."""
    before = _scenario(stock_lamp)
    after = _scenario(patched_lamp)
    assert before["posts"] and before["mmio"] and before["state"] != bytes(0x60)
    assert any(r[0] == "ke_malloc" for r in before["rom"])
    assert after == before


# ==================================================================
# 3. Real-ROM 128 KiB H60B0 BootGuard & E4 UART0 hardware simulator
# ==================================================================
FLASH_SIZE = 0x100000
ROM_SIZE = 0x20000
SRAM_BASE = 0x20000000
SRAM_SIZE = 0xC000
STACK_TOP = 0x2000BFF0
BOOT_SENTINEL = 0x0FF00100

ROM_QSPI_FLASH_ERASE = 0x00004774
ROM_QSPI_FLASH_WRITE = 0x00004898
ROM_PLATFORM_RESET = 0x000195D0
ROM_PMU_GET_RC_CLK = 0x00019760
ROM_PMU_HELPER_19728 = 0x00019728
ROM_RWIP_TIME_GET = 0x0001AF36
ROM_UART_FINISH_TX = 0x0001C670
ROM_UART_INIT = 0x0001C6D8

SRAM_CACHE_SWITCH = 0x20000B60
SRAM_OOL_READ = 0x20001F4C
SRAM_OOL_WRITE = 0x20001FB4
SRAM_FLASH_PROTECT = 0x20002DB8
SRAM_FLASH_UNPROTECT = 0x20002E3C
SRAM_WDT_FEED_HELPER = 0x200012E8


@dataclass
class FlashOp:
    kind: str  # "write" or "erase"
    offset: int
    length: int
    data: bytes
    guard_val: int


def make_h60b0_dual_bank_flash(
    flash_backup: bytes,
    patched: bytes,
    *,
    ver_a: int = 2,
    ver_b: int = 3,
    bank_a_img: bytes | None = None,
) -> bytearray:
    """Build a realistic 1 MiB H60B0 flash image from the real backup:
    - Bank A (0x00000..0x68FFF): untouched golden stock 1.00.15 (ver_a) or bank_a_img
    - Bank B (0x69000..0xD1FFF): patched image (ver_b), BootGuard log sector 0xD1000..0xD1FFF = 0xFF
    - Settings/BLE storage (0xD2000..0xFFFFF): preserved byte-for-byte from backup.
    """
    flash = bytearray(flash_backup)
    assert len(flash) == FLASH_SIZE
    if bank_a_img is not None:
        flash[0 : controller_patch.BANK_SIZE] = b"\xFF" * controller_patch.BANK_SIZE
        flash[0 : len(bank_a_img)] = bank_a_img
    struct.pack_into("<I", flash, 0x00018, ver_a)

    flash[controller_patch.BANK_SIZE : 2 * controller_patch.BANK_SIZE] = b"\xFF" * controller_patch.BANK_SIZE
    flash[controller_patch.BANK_SIZE : controller_patch.BANK_SIZE + len(patched)] = patched
    struct.pack_into("<I", flash, controller_patch.BANK_SIZE + 0x18, ver_b)
    return flash


class H60B0BootSim:
    """Real-ROM Unicorn simulator for H60B0 BootGuard, SRAM NOR flash helpers, PMU WDT, and ROM UART0."""

    def __init__(
        self,
        rom: bytes,
        flash: bytearray,
        *,
        bank: str = "B",
        remap_override: tuple[int, int, int] | None = None,
    ):
        assert len(rom) == ROM_SIZE and len(flash) == FLASH_SIZE
        self.rom = rom
        self.flash = flash
        self.bank = bank
        self.now_ms = 0
        self.resets = 0
        self.aircr_resets = 0
        self.flash_ops: list[FlashOp] = []
        self.pmu_regs: dict[int, int] = {}
        self.pmu_writes: list[tuple[int, int, int]] = []
        self.uart_sent: list[tuple[int, bytes]] = []
        self.uart_init_calls: list[tuple[int, int]] = []
        self.uart_finish_calls = 0
        self.uart0_regs: dict[int, int] = {}
        self.uart0_dll = 8
        self.uart0_dlh = 0

        uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        self.uc = uc
        uc.mem_map(0, ROM_SIZE)
        uc.mem_write(0, rom)
        uc.mem_map(controller_patch.IMAGE_BASE, FLASH_SIZE)
        uc.mem_map(SRAM_BASE, SRAM_SIZE)
        uc.mem_map(0x40000000, 0x10000)
        uc.mem_map(0x50000000, 0x100000)
        uc.mem_map(0xE0000000, 0x100000)
        uc.mem_map(0x0FF00000, 0x1000)

        self._sync_flash_window()

        if remap_override is not None:
            r_base, r_size, r_tgt = remap_override
        elif bank == "B":
            r_base, r_size, r_tgt = (
                controller_patch.IMAGE_BASE,
                controller_patch.BANK_SIZE,
                controller_patch.IMAGE_BASE + controller_patch.BANK_SIZE,
            )
        else:
            r_base, r_size, r_tgt = 0, 0, 0
        uc.mem_write(controller_patch.SYSCTRL_BASE + 0x14, struct.pack("<III", r_base, r_size, r_tgt))

        active_img = self._active_bank_bytes()
        # Copy jump_table_t (0x00..0x5F) to 0x20000080 (exact ROM app_boot_load behavior)
        uc.mem_write(0x20000080, active_img[:0x60])
        # Scatter-load SRAM sections + zero BSS using the firmware's own table
        for src, dst, ln in ram_sections(active_img):
            off = src - controller_patch.IMAGE_BASE
            uc.mem_write(dst, active_img[off : off + ln])
        for dst, ln in zero_sections():
            uc.mem_write(dst, bytes(ln))

        # UART0 LSR TX empty (0x60) so real ROM uart_finish_transfers / uart_init never spin
        uc.mem_write(controller_patch.UART0_BASE + 0x14, struct.pack("<I", 0x60))

        uc.hook_add(UC_HOOK_CODE, self._code_hook)
        uc.hook_add(
            UC_HOOK_MEM_WRITE,
            self._uart0_write,
            begin=controller_patch.UART0_BASE,
            end=controller_patch.UART0_BASE + 0x3F,
        )
        uc.hook_add(
            UC_HOOK_MEM_READ,
            self._uart0_read,
            begin=controller_patch.UART0_BASE,
            end=controller_patch.UART0_BASE + 0x3F,
        )
        uc.hook_add(
            UC_HOOK_MEM_READ,
            self._efuse_read,
            begin=0x50080000,
            end=0x50080003,
        )
        uc.hook_add(
            UC_HOOK_MEM_WRITE,
            self._aircr_write,
            begin=controller_patch.SCB_AIRCR,
            end=controller_patch.SCB_AIRCR + 3,
        )

    def _active_bank_bytes(self) -> bytes:
        if self.bank == "B":
            return bytes(self.flash[controller_patch.BANK_SIZE : 2 * controller_patch.BANK_SIZE])
        return bytes(self.flash[: controller_patch.BANK_SIZE])

    def _sync_flash_window(self) -> None:
        self.uc.mem_write(controller_patch.IMAGE_BASE, bytes(self.flash))
        if self.bank == "B":
            self.uc.mem_write(
                controller_patch.IMAGE_BASE,
                bytes(self.flash[controller_patch.BANK_SIZE : 2 * controller_patch.BANK_SIZE]),
            )

    def _skip(self, ret: int | None = None) -> None:
        if ret is not None:
            self.uc.reg_write(UC_ARM_REG_R0, ret & 0xFFFFFFFF)
        self.uc.reg_write(UC_ARM_REG_PC, self.uc.reg_read(UC_ARM_REG_LR))

    def _uart0_write(self, uc, access, addr, size, value, _ud):
        off = addr - controller_patch.UART0_BASE
        v = value & ((1 << (8 * size)) - 1)
        lcr = self.uart0_regs.get(0x0C, 0)
        if off == 0x00 and (lcr & 0x80):
            self.uart0_dll = v & 0xFF
        elif off == 0x04 and (lcr & 0x80):
            self.uart0_dlh = v & 0xFF
        else:
            self.uart0_regs[off] = v

    def _uart0_read(self, uc, access, addr, size, value, _ud):
        off = addr - controller_patch.UART0_BASE
        if off == 0x14:
            uc.mem_write(addr, struct.pack("<I", 0x60))
        else:
            uc.mem_write(addr, struct.pack("<I", self.uart0_regs.get(off, 0)))

    def _efuse_read(self, uc, access, addr, size, value, _ud):
        uc.mem_write(0x50080000, struct.pack("<I", 0x1))

    def _aircr_write(self, uc, access, addr, size, value, _ud):
        if (value & 0xFFFFFFFF) == controller_patch.SCB_AIRCR_SYSRESETREQ:
            self.aircr_resets += 1

    def _code_hook(self, uc, addr, size, _ud):
        if addr == BOOT_SENTINEL:
            uc.emu_stop()
            return

        # Real ROM QSPI NOR flash write: (offset, len, buf)
        if addr == ROM_QSPI_FLASH_WRITE:
            off = uc.reg_read(UC_ARM_REG_R0)
            ln = uc.reg_read(UC_ARM_REG_R1)
            buf_ptr = uc.reg_read(UC_ARM_REG_R2)
            data = bytes(uc.mem_read(buf_ptr, ln))
            guard = uc.mem_read(controller_patch.FLASH_WRITE_GUARD, 1)[0]
            assert 0 <= off and off + ln <= FLASH_SIZE, f"OOB flash write {off:#x}+{ln:#x}"
            for i, b in enumerate(data):
                # Real NOR semantics: writes only clear bits (1 -> 0)
                self.flash[off + i] = self.flash[off + i] & b
            self.flash_ops.append(FlashOp("write", off, ln, data, guard))
            self._sync_flash_window()
            self._skip(0)
            return

        # Real ROM QSPI NOR flash erase: (offset, len)
        if addr == ROM_QSPI_FLASH_ERASE:
            off = uc.reg_read(UC_ARM_REG_R0)
            ln = uc.reg_read(UC_ARM_REG_R1)
            guard = uc.mem_read(controller_patch.FLASH_WRITE_GUARD, 1)[0]
            assert off % 0x1000 == 0 and ln % 0x1000 == 0, f"unaligned erase {off:#x}+{ln:#x}"
            assert 0 <= off and off + ln <= FLASH_SIZE, f"OOB erase {off:#x}+{ln:#x}"
            self.flash[off : off + ln] = b"\xFF" * ln
            self.flash_ops.append(FlashOp("erase", off, ln, b"", guard))
            self._sync_flash_window()
            self._skip(0)
            return

        if addr == ROM_PLATFORM_RESET:
            self.resets += 1
            uc.emu_stop()
            return

        if addr == ROM_PMU_GET_RC_CLK:
            self._skip(32000)
            return

        if addr == ROM_RWIP_TIME_GET:
            # NOW_MS (0x010013F4) converts rwip_time_get half-slots to ms
            out_ptr = uc.reg_read(UC_ARM_REG_R0)
            hs = (self.now_ms * 16 + 4) // 5
            uc.mem_write(out_ptr, struct.pack("<II", hs, 0))
            self._skip(0)
            return

        if addr == controller_patch.NOW_MS:
            self._skip(self.now_ms)
            return

        if addr in (
            SRAM_CACHE_SWITCH,
            SRAM_FLASH_PROTECT,
            SRAM_FLASH_UNPROTECT,
            SRAM_WDT_FEED_HELPER,
            ROM_PMU_HELPER_19728,
            0x00000880,  # ROM GLOBAL_INT_DISABLE
            0x00000890,  # ROM GLOBAL_INT_RESTORE
            0x0001A574,  # ROM qspi_stig_cmd (polls QSPI hardware idle bit 31)
            0x0001C7A6,  # ROM uart_putc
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
            return  # execute real ROM uart_finish_transfers!

        if addr == ROM_UART_INIT:
            self.uart_init_calls.append((uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)))
            return  # execute real ROM uart_init so DLL/DLH update!

        if addr == controller_patch.UART_SEND:
            cmd = uc.reg_read(UC_ARM_REG_R0) & 0xFF
            ptr = uc.reg_read(UC_ARM_REG_R1)
            ln = uc.reg_read(UC_ARM_REG_R2)
            payload = bytes(uc.mem_read(ptr, ln)) if (ptr and ln) else b""
            self.uart_sent.append((cmd, payload))
            self._skip(0)
            return

    def call(self, addr: int, *args: int, max_insns: int = 2_000_000, expect_reset: bool = False) -> int:
        uc = self.uc
        sp = STACK_TOP
        extra = list(args[4:])
        sp -= 4 * len(extra)
        sp &= ~7
        for i, v in enumerate(extra):
            uc.mem_write(sp + 4 * i, struct.pack("<I", v & 0xFFFFFFFF))
        for r, v in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args[:4]):
            uc.reg_write(r, v & 0xFFFFFFFF)
        uc.reg_write(UC_ARM_REG_SP, sp)
        uc.reg_write(UC_ARM_REG_LR, BOOT_SENTINEL | 1)
        uc.emu_start(addr | 1, BOOT_SENTINEL, count=max_insns)
        pc = uc.reg_read(UC_ARM_REG_PC)
        if expect_reset:
            assert self.resets > 0, f"expected reset but stopped at pc={pc:#x}"
        else:
            assert pc == BOOT_SENTINEL, f"call to {addr:#x} did not return (pc={pc:#x})"
        return uc.reg_read(UC_ARM_REG_R0)

    def u8(self, addr: int) -> int:
        return self.uc.mem_read(addr, 1)[0]

    def u16(self, addr: int) -> int:
        return struct.unpack("<H", bytes(self.uc.mem_read(addr, 2)))[0]

    def u32(self, addr: int) -> int:
        return struct.unpack("<I", bytes(self.uc.mem_read(addr, 4)))[0]


@pytest.fixture(scope="session")
def patch_addrs(stock_image: bytes) -> dict[str, int]:
    _, addrs = controller_patch.build_patch(controller_patch.IMAGE_BASE + len(stock_image))
    return addrs


def test_bootguard_bank_b_happy_path_wdt_fault_and_confirm(rom_image, flash_backup, patched_image, patch_addrs):
    flash = make_h60b0_dual_bank_flash(flash_backup, patched_image, ver_a=2, ver_b=3)

    # 1. Real 128 KiB ROM selects Bank B (v3 > v2)
    sel = RomBoot(rom_image, bytes(flash)).locate_image()
    assert sel.bank == "B"
    assert (sel.remap.base, sel.remap.size, sel.remap.target) == (0x01000000, 0x69000, 0x01069000)

    # 2. BootGuard runs via user_entry(0) hook (0x010307CA -> boot_guard)
    sim = H60B0BootSim(rom_image, flash, bank="B")
    sim.call(patch_addrs["boot_guard"])

    # Verify 0xFE written at physical 0xD1000 with [0x20004F50] bracketed & restored to 0
    assert flash[controller_patch.BOOTGUARD_LOG_PHYS] == 0xFE
    assert flash[controller_patch.BOOTGUARD_LOG_PHYS + 1] == 0xFF
    assert sim.flash_ops == [FlashOp("write", controller_patch.BOOTGUARD_LOG_PHYS, 1, b"\xFE", 1)]
    assert sim.u8(controller_patch.FLASH_WRITE_GUARD) == 0
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_ACTIVE) == 1
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_CONFIRMED) == 0
    assert sim.u16(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_LOG_IDX) == 0
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_POWER_PCT) == 100

    # Verify RAM fault vectors vec[2..6] patched to fault_handler
    for i in range(5):
        assert sim.u32(controller_patch.RAM_VECTORS_FAULT + 4 * i) == patch_addrs["fault_handler"]

    # Verify PMU hardware WDT armed in direct-reset mode (wdt_init(0, 15) + wdt_start())
    assert sim.pmu_regs[0xB0] == 32000 * 15
    assert (sim.pmu_regs[0x56] & 0x02) == 0
    assert (sim.pmu_regs[0xB3] & 0x03) == 1

    # Allocate a zeroed dummy dynamic state block in SRAM for tick
    dummy_state = 0x20007000
    sim.uc.mem_write(dummy_state, bytes(controller_patch.STATE_SIZE))

    # 3. Before 60 s, tick does NOT confirm
    sim.now_ms = 59_999
    sim.call(patch_addrs["tick"], dummy_state)
    assert flash[controller_patch.BOOTGUARD_LOG_PHYS] == 0xFE
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_CONFIRMED) == 0

    # 4. At 60 s healthy uptime, tick bit-clears 0xFE -> 0xFC (no erase!)
    sim.now_ms = 60_000
    sim.call(patch_addrs["tick"], dummy_state)
    assert flash[controller_patch.BOOTGUARD_LOG_PHYS] == 0xFC
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_CONFIRMED) == 1
    assert sim.u8(controller_patch.FLASH_WRITE_GUARD) == 0
    assert sim.flash_ops[-1] == FlashOp("write", controller_patch.BOOTGUARD_LOG_PHYS, 1, b"\xFC", 1)

    # 5. Fault handler requests SCB->AIRCR SYSRESETREQ + ROM platform_reset(0)
    sim.call(patch_addrs["fault_handler"], expect_reset=True)
    assert sim.aircr_resets == 1 and sim.resets == 1

    # 6. Next reboot still selects Bank B and logs at index 1 with fail count reset to 1
    assert RomBoot(rom_image, bytes(flash)).locate_image().bank == "B"
    sim2 = H60B0BootSim(rom_image, flash, bank="B")
    sim2.call(patch_addrs["boot_guard"])
    assert flash[controller_patch.BOOTGUARD_LOG_PHYS : controller_patch.BOOTGUARD_LOG_PHYS + 3] == bytearray(
        [0xFC, 0xFE, 0xFF]
    )
    assert sim2.u16(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_LOG_IDX) == 1
    assert sim2.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_FAIL_CNT) == 1


def test_bootguard_log_sector_erases_when_nearly_full_and_preserves_fail_count_on_wrap(
    rom_image, flash_backup, patched_image, patch_addrs
):
    # Case A: nearly full confirmed sector erases cleanly on 60 s confirm
    flash = make_h60b0_dual_bank_flash(flash_backup, patched_image, ver_a=2, ver_b=3)
    fill_len = controller_patch.LOG_ERASE_THRESHOLD + 1
    flash[controller_patch.BOOTGUARD_LOG_PHYS : controller_patch.BOOTGUARD_LOG_PHYS + fill_len] = b"\xFC" * fill_len
    sim = H60B0BootSim(rom_image, flash, bank="B")
    sim.call(patch_addrs["boot_guard"])
    assert flash[controller_patch.BOOTGUARD_LOG_PHYS + fill_len] == 0xFE
    dummy_state = 0x20007000
    sim.uc.mem_write(dummy_state, bytes(controller_patch.STATE_SIZE))
    sim.now_ms = 60_000
    sim.call(patch_addrs["tick"], dummy_state)
    assert flash[
        controller_patch.BOOTGUARD_LOG_PHYS : controller_patch.BOOTGUARD_LOG_PHYS + controller_patch.BOOTGUARD_LOG_SIZE
    ] == b"\xFF" * controller_patch.BOOTGUARD_LOG_SIZE
    assert sim.u8(controller_patch.FLASH_WRITE_GUARD) == 0

    # Case B: completely full sector ending in 3 unconfirmed 0xFE bytes preserves count across erase wrap!
    flash2 = make_h60b0_dual_bank_flash(flash_backup, patched_image, ver_a=2, ver_b=3)
    p0 = controller_patch.BOOTGUARD_LOG_PHYS
    sz = controller_patch.BOOTGUARD_LOG_SIZE
    flash2[p0 : p0 + sz - 3] = b"\xFC" * (sz - 3)
    flash2[p0 + sz - 3 : p0 + sz] = b"\xFE" * 3
    sim2 = H60B0BootSim(rom_image, flash2, bank="B")
    sim2.call(patch_addrs["boot_guard"])
    assert sim2.resets == 0
    assert flash2[p0 : p0 + 5] == bytearray([0xFE, 0xFE, 0xFE, 0xFE, 0xFF])
    assert sim2.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_FAIL_CNT) == 4
    assert sim2.u16(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_LOG_IDX) == 3
    assert sim2.u8(controller_patch.FLASH_WRITE_GUARD) == 0


def test_bootguard_6_crash_loop_invalidates_bank_b_and_real_rom_boots_bank_a(
    rom_image, flash_backup, patched_image, patch_addrs
):
    flash = make_h60b0_dual_bank_flash(flash_backup, patched_image, ver_a=2, ver_b=3)
    bank_a_orig = bytes(flash[: controller_patch.BANK_SIZE])
    settings_orig = bytes(flash[2 * controller_patch.BANK_SIZE :])

    for boot_num in range(1, controller_patch.MAX_FAILED_BOOTS):
        assert RomBoot(rom_image, bytes(flash)).locate_image().bank == "B"
        sim = H60B0BootSim(rom_image, flash, bank="B")
        sim.call(patch_addrs["boot_guard"])
        assert sim.resets == 0
        assert sim.u8(controller_patch.FLASH_WRITE_GUARD) == 0
        assert struct.unpack_from("<I", flash, controller_patch.BANK_B_CHECK_WORD_PHYS)[0] == controller_patch.CHECK_WORD
        assert flash[controller_patch.BOOTGUARD_LOG_PHYS : controller_patch.BOOTGUARD_LOG_PHYS + boot_num] == (
            b"\xFE" * boot_num
        )

    # Boot 6: unconfirmed count hits MAX_FAILED_BOOTS -> bit-clear 0x69058 -> 0 and reset!
    assert RomBoot(rom_image, bytes(flash)).locate_image().bank == "B"
    sim6 = H60B0BootSim(rom_image, flash, bank="B")
    sim6.call(patch_addrs["boot_guard"], expect_reset=True)
    assert sim6.resets == 1
    assert sim6.u8(controller_patch.FLASH_WRITE_GUARD) == 0
    assert struct.unpack_from("<I", flash, controller_patch.BANK_B_CHECK_WORD_PHYS)[0] == 0x00000000
    assert FlashOp("write", controller_patch.BANK_B_CHECK_WORD_PHYS, 4, b"\x00\x00\x00\x00", 1) in sim6.flash_ops

    # Bank A and settings area MUST be 100% untouched!
    assert bytes(flash[: controller_patch.BANK_SIZE]) == bank_a_orig
    assert bytes(flash[2 * controller_patch.BANK_SIZE :]) == settings_orig

    # Real 128 KiB ROM now immediately selects untouched golden stock Bank A (1.00.15)!
    sel_after = RomBoot(rom_image, bytes(flash)).locate_image()
    assert sel_after.bank == "A"
    assert (sel_after.remap.base, sel_after.remap.size, sel_after.remap.target) == (0, 0, 0)


def test_bootguard_is_completely_inert_when_running_in_bank_a(rom_image, flash_backup, patched_image, patch_addrs):
    flash = make_h60b0_dual_bank_flash(flash_backup, patched_image, ver_a=4, ver_b=3, bank_a_img=patched_image)
    flash_before = bytes(flash)
    assert RomBoot(rom_image, bytes(flash)).locate_image().bank == "A"

    sim = H60B0BootSim(rom_image, flash, bank="A")
    sim.call(patch_addrs["boot_guard"])
    assert sim.flash_ops == [] and bytes(flash) == flash_before
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_ACTIVE) == 0
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_POWER_PCT) == 100
    assert sim.resets == 0

    # Even with dirty remap_target (left over from fallback), Bank A MUST stay 100% inert!
    sim_dirty = H60B0BootSim(rom_image, flash, bank="A", remap_override=(0, 0, 0x01069000))
    sim_dirty.call(patch_addrs["boot_guard"])
    assert sim_dirty.flash_ops == [] and bytes(flash) == flash_before
    assert sim_dirty.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_ACTIVE) == 0

    # Even after 120 s tick, Bank A performs zero flash ops
    dummy_state = 0x20007000
    sim.uc.mem_write(dummy_state, bytes(controller_patch.STATE_SIZE))
    sim.now_ms = 120_000
    sim.call(patch_addrs["tick"], dummy_state)
    assert sim.flash_ops == [] and bytes(flash) == flash_before


# ==================================================================
# 4. E3 capability probe
# ==================================================================
def test_e3_reports_v2_capabilities_and_pixel_count(patched_lamp):
    patched_lamp.uart(0xE3)
    assert patched_lamp.sent == [(0xE3, bytes([2, 4, 0x7F, 0xE8, 0x03, 8]))]


def test_stock_does_not_answer_e3(stock_lamp):
    stock_lamp.uart(0xE3)
    assert stock_lamp.sent == []


# ==================================================================
# 5. E0 35-byte full-hardware stream, hybrid ripple, LED rails, PSU cap & E7 budget
# ==================================================================
def e0(seq=1, lease=300, ring=None, ripple_rgb=(0, 0, 0), ripple_ww=0, ripple_cw=0, bottom_ww=0, bottom_cw=0):
    ring = ring if ring is not None else [(0, 0, 0)] * 8
    assert len(ring) == 8
    body = b"".join(bytes(p) for p in ring)
    out = struct.pack("<HH", seq, lease) + body + bytes(ripple_rgb) + bytes([ripple_ww, ripple_cw, bottom_ww, bottom_cw])
    assert len(out) == controller_patch.E0_PAYLOAD_LEN == 35
    return out


def prime(sim, *, auto_clear_led_busy: bool = True):
    """First scheduler pass: loop tasks only record their start time.
    Optionally models real hardware SSP0 ISR (0x01001F9E) clearing LED_BUSY_FLAG (0x20003AFA)
    after LED_WRITER finishes starting SSP0 at 0x01001486 / 0x010014A6 (~0.34 ms on hardware).
    """
    if auto_clear_led_busy and not getattr(sim, "_led_busy_hooked", False):
        def _ssp0_done(s, *args):
            s.set_u8(controller_patch.LED_BUSY_FLAG, 0)
            return 0
        sim.replace(0x01001486, _ssp0_done)
        sim.replace(0x010014A6, _ssp0_done)
        sim._led_busy_hooked = True
    sim.run_tasks(20)


def _zone_load(sim) -> tuple[int, int, int, int]:
    ring_sum = sum(sum(p) for p in sim.ring_slots())
    rip_cw, rip_ww, rip_rgb = sim.frame_item(OUT_RIPPLE)
    bot_cw, bot_ww, _ = sim.frame_item(OUT_BOTTOM)
    w_ring = (ring_sum * 512) // 1200
    w_rip_rgb = (sum(rip_rgb) * 512) // 204
    w_rip_w = ((rip_ww + rip_cw) * 512) // 255
    w_bot = ((bot_ww + bot_cw) * 512) // 255
    return w_ring, w_rip_rgb, w_rip_w, w_bot


def test_e0_35b_ring_hybrid_ripple_bottom_and_led_rails(patched_lamp):
    sim = patched_lamp
    prime(sim)
    sim.gpio_log.clear()
    ring = [(i * 4 + 1, i * 4 + 2, i * 4 + 3) for i in range(8)]
    sim.uart(
        0xE0,
        e0(ring=ring, ripple_rgb=(30, 40, 50), ripple_ww=50, ripple_cw=40, bottom_ww=100, bottom_cw=60),
    )
    # LED power rails PC5 (port 2, pin 5), PD5 (port 3, pin 5), PC7 (port 2, pin 7) MUST be driven HIGH!
    assert (2, 5) in sim.gpio_state and sim.gpio_state[(2, 5)] == 1
    assert (3, 5) in sim.gpio_state and sim.gpio_state[(3, 5)] == 1
    assert (2, 7) in sim.gpio_state and sim.gpio_state[(2, 7)] == 1

    assert sim.frame_item(OUT_RING)[2] == bytes(24)           # nothing applied before the tick
    sim.run_tasks(20)
    assert sim.ring_slots() == ring
    # Hybrid OUT_RIPPLE: BOTH PC6 RGB (30,40,50) AND PB6/PB7 white (cw=40, ww=50)!
    assert sim.frame_item(OUT_RIPPLE) == (40, 50, bytes([30, 40, 50]))
    assert sim.frame_item(OUT_BOTTOM) == (60, 100, bytes(3))
    for out_id, gains in ((OUT_RIPPLE, (40, 50)), (OUT_BOTTOM, (60, 100))):
        for ch, g in zip(PWM_CHANNELS[out_id], gains):
            total, high = sim.pwm_regs(ch)
            assert high == sim.expected_high(total, PWM_CEILING[out_id], g)


def test_e0_per_zone_caps_and_default_100pct_24w_psu_cap(patched_lamp):
    sim = patched_lamp
    prime(sim)

    # 1. Any 2 zones at 100% (factory 2-of-3) -> NOT throttled at default E7=100!
    sim.uart(0xE0, e0(ring=[(50, 50, 50)] * 8, bottom_ww=255, bottom_cw=0))
    sim.run_tasks(20)
    assert sim.ring_slots() == [(50, 50, 50)] * 8
    assert sim.frame_item(OUT_BOTTOM)[:2] == (0, 255)
    assert sum(_zone_load(sim)) <= 1024

    # 2. Hybrid Ripple maxed on BOTH RGB + White -> single-zone cap <= 512 units!
    sim.uart(0xE0, e0(ripple_rgb=(255, 255, 255), ripple_ww=255, ripple_cw=255))
    sim.run_tasks(20)
    rip_cw, rip_ww, rip_rgb = sim.frame_item(OUT_RIPPLE)
    assert sum(rip_rgb) <= controller_patch.RIPPLE_RGB_CAP
    assert rip_ww + rip_cw <= 255
    _, w_rip_rgb, w_rip_w, _ = _zone_load(sim)
    assert w_rip_rgb + w_rip_w <= 512

    # 3. ALL 3 zones maxed at default 100% budget -> scaled proportionally to <= 1024 (24 W factory cap)!
    sim.uart(
        0xE0,
        e0(ring=[(255, 255, 255)] * 8, ripple_rgb=(255, 255, 255), ripple_ww=255, ripple_cw=255, bottom_ww=255, bottom_cw=255),
    )
    sim.run_tasks(20)
    assert all(sum(s) <= controller_patch.RING_PIXEL_CAP for s in sim.ring_slots())
    assert sum(sim.frame_item(OUT_BOTTOM)[:2]) <= 255
    assert sum(sim.frame_item(OUT_RIPPLE)[:2]) <= 255
    w_ring, w_rip_rgb, w_rip_w, w_bot = _zone_load(sim)
    total = w_ring + w_rip_rgb + w_rip_w + w_bot
    assert 950 <= total <= 1024                               # tightly scaled to factory 24 W cap


def test_e7_opt_in_power_budget_and_validation(patched_lamp):
    sim = patched_lamp
    prime(sim)

    # Default on every boot is 100%
    sim.uart(0xE7)
    assert sim.sent[-1] == (0xE7, bytes([100]))

    # Invalid values < 100 or > 150 are rejected cleanly without mutating active budget
    for bad in (0, 50, 99, 151, 200, 255):
        sim.uart(0xE7, bytes([bad]))
        assert sim.sent[-1] == (0xE7, bytes([100]))

    # Opt-in 150% raises combined budget to 1536 while keeping every individual zone <= 100%!
    sim.uart(0xE7, bytes([150]))
    assert sim.sent[-1] == (0xE7, bytes([150]))
    sim.uart(
        0xE0,
        e0(ring=[(255, 255, 255)] * 8, ripple_rgb=(255, 255, 255), ripple_ww=0, ripple_cw=0, bottom_ww=255, bottom_cw=255),
    )
    sim.run_tasks(20)
    assert all(sum(s) <= 150 for s in sim.ring_slots())       # ring <= 100%
    assert sum(sim.frame_item(OUT_RIPPLE)[2]) <= 204          # ripple RGB <= 100%
    assert sum(sim.frame_item(OUT_BOTTOM)[:2]) <= 255         # bottom ww+cw <= 255 (100%!)
    w_ring, w_rip_rgb, w_rip_w, w_bot = _zone_load(sim)
    total_150 = w_ring + w_rip_rgb + w_rip_w + w_bot
    assert 1480 <= total_150 <= 1536                          # all 3 zones glowing at ~100% each!

    # Invalid value after 150 still preserves 150 cleanly
    sim.uart(0xE7, bytes([200]))
    assert sim.sent[-1] == (0xE7, bytes([150]))

    # Dropping back to 100% immediately re-enforces 1024-unit cap
    sim.uart(0xE7, bytes([100]))
    assert sim.sent[-1] == (0xE7, bytes([100]))
    sim.uart(
        0xE0,
        e0(ring=[(255, 255, 255)] * 8, ripple_rgb=(255, 255, 255), bottom_ww=255, bottom_cw=0),
    )
    sim.run_tasks(20)
    assert sum(_zone_load(sim)) <= 1024


def test_e0_wrong_length_is_ignored(patched_lamp):
    sim = patched_lamp
    prime(sim)
    sim.uart(0xE0, e0(ring=[(9, 9, 9)] * 8)[:-1])             # 34 bytes
    sim.uart(0xE0, bytes(32))                                 # old 32-byte layout
    sim.uart(0xE0, bytes(33))                                 # old 33-byte layout
    sim.run_tasks(20, steps=3)
    assert sim.frame_item(OUT_RING)[2] == bytes(24)


# ------------------------------------------------------------------ lease & release
def test_lease_expiry_returns_to_stock(patched_lamp):
    sim = patched_lamp
    prime(sim)
    sim.uart(0xE0, e0(lease=200, ring=[(5, 6, 7)] * 8))
    sim.run_tasks(20, steps=5)                                # 100 ms in
    assert sim.ring_slots()[0] == (5, 6, 7) and sim.posts == []
    sim.run_tasks(20, steps=8)                                # 260 ms in: lease over
    assert sim.posts == [(5, 0x2C)]
    assert sim.ring_slots()[0] == (0, 0, 0)                   # temporary stream outputs zeroed on release
    sim.submit([sim.item(OUT_RING, bytes([1, 2, 3] * 8))])
    sim.run_tasks(20, steps=3)
    assert sim.ring_slots()[0] == (1, 2, 3)
    sim.run_tasks(20, steps=20)
    assert sim.posts == [(5, 0x2C)]                           # released once, not repeatedly


def test_new_frames_extend_the_lease_and_lease_is_capped(patched_lamp):
    sim = patched_lamp
    prime(sim)
    for _ in range(10):
        sim.uart(0xE0, e0(lease=150, ring=[(8, 8, 8)] * 8))
        sim.run_tasks(20, steps=5)
    assert sim.posts == []
    sim.uart(0xE0, e0(lease=65535, ring=[(8, 8, 8)] * 8))     # asks for ~65 s, capped at 1000 ms
    sim.run_tasks(20, steps=45)
    assert sim.posts == []
    sim.run_tasks(20, steps=10)
    assert sim.posts == [(5, 0x2C)]


def test_lease_zero_releases_immediately(patched_lamp):
    sim = patched_lamp
    prime(sim)
    sim.uart(0xE0, e0(lease=500, ring=[(8, 8, 8)] * 8))
    sim.run_tasks(20)
    sim.uart(0xE0, e0(lease=0))
    assert sim.posts == [(5, 0x2C)]
    assert sim.ring_slots()[0] == (0, 0, 0)
    sim.submit([sim.item(OUT_RING, bytes([4, 4, 4] * 8))])
    sim.run_tasks(20, steps=3)
    assert sim.ring_slots()[0] == (4, 4, 4)


@pytest.mark.parametrize("cmd,payload", [
    (0x83, b"\x01\x02"),
    (0x86, b"\x01"),
    (0x87, b"\x32"),
    (0x88, bytes([10, 20, 30, 0x0F, 0xA0])),
    (0x30, b"\x01"),
])
def test_mutating_stock_uart_commands_release_e0_lease(patched_lamp, cmd, payload):
    sim = patched_lamp
    prime(sim)
    sim.uart(0xE0, e0(lease=500, ring=[(12, 13, 14)] * 8))
    sim.run_tasks(20)
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_E0_ACTIVE) == 1
    sim.uart(cmd, payload)
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_E0_ACTIVE) == 0
    assert sim.ring_slots()[0] == (0, 0, 0)


def test_patch_is_idle_without_e_commands(patched_lamp):
    sim = patched_lamp
    prime(sim)
    sim.mmio_writes.clear()
    sim.rom_calls.clear()
    sim.run_tasks(20, steps=50)
    assert sim.mmio_writes == [] and sim.posts == []


# ------------------------------------------------------------------ effect gate
STOCK_EFFECT_FRAME = [lambda sim: sim.item(OUT_RING, bytes([20, 21, 22] * 8)),
                      lambda sim: sim.item(OUT_BOTTOM, bytes(3), (90, 91))]


def effect_frame(sim):
    sim.submit([f(sim) for f in STOCK_EFFECT_FRAME], entry=sim.render_entry())


def test_renderer_writes_pass_through_when_no_lease(stock_lamp, patched_lamp):
    for sim in (stock_lamp, patched_lamp):
        prime(sim)
        effect_frame(sim)
        assert sim.ring_slots()[0] == (20, 21, 22)
        assert sim.frame_item(OUT_BOTTOM)[:2] == (90, 91)


def test_running_effect_cannot_overwrite_a_direct_frame(patched_lamp):
    sim = patched_lamp
    prime(sim)
    sim.uart(0xE0, e0(lease=200, ring=[(5, 6, 7)] * 8, bottom_ww=100, bottom_cw=60))
    sim.run_tasks(20)
    for _ in range(4):
        effect_frame(sim)
        assert sim.ring_slots()[0] == (5, 6, 7)
        assert sim.frame_item(OUT_BOTTOM)[:2] == (60, 100)
        sim.run_tasks(20)
    sim.run_tasks(20, steps=8)                                 # lease over
    effect_frame(sim)
    assert sim.ring_slots()[0] == (20, 21, 22)
    assert sim.frame_item(OUT_BOTTOM)[:2] == (90, 91)


def test_gate_passes_arguments_and_result_of_the_set_function(stock_lamp, patched_lamp):
    results = []
    for sim in (stock_lamp, patched_lamp):
        prime(sim)
        if sim is patched_lamp:
            sim.uart(0xE0, e0(lease=0))
        results.append(sim.submit([sim.item(OUT_RING, bytes([255] * 24))], entry=sim.render_entry()))
    assert results[0] == results[1]
    assert stock_lamp.read(0x20003C4C, 0x30) == patched_lamp.read(0x20003C4C, 0x30)


# ==================================================================
# 6. E1 / E2 Always-Available Opt-In Hardware Microphone
# ==================================================================
def mic_on(sim, flags=1):
    prime(sim)
    sim.mic_setup()
    sim.uart(0xE2, bytes([flags]))
    sim.sent.clear()


def feed_and_run(sim, amps):
    reports, seen = [], 0
    for tick, amp in enumerate(amps):
        sim.mic_feed(sine(amp))
        sim.run_tasks(20)
        for cmd, payload in sim.sent[seen:]:
            assert cmd == 0xE1 and len(payload) == 3
            reports.append((tick, *payload))
        seen = len(sim.sent)
    return reports


def test_e2_default_off_query_and_set(patched_lamp):
    sim = patched_lamp
    prime(sim)
    sim.uart(0xE2)
    assert sim.sent[-1] == (0xE2, bytes([0, 10]))
    sim.uart(0xE2, b"\x01")
    assert sim.sent[-1] == (0xE2, bytes([1, 10]))
    sim.uart(0xE2, b"\xff")
    assert sim.sent[-1] == (0xE2, bytes([1, 10]))
    sim.uart(0xE2, b"\x00")
    assert sim.sent[-1] == (0xE2, bytes([0, 10]))


def test_no_reports_unless_enabled(patched_lamp):
    sim = patched_lamp
    mic_on(sim, flags=0)
    sim.call(0x01008285, 0x01028993, 0)
    assert feed_and_run(sim, [3000] * 40) == []


def test_mic_reports_follow_the_stock_analysis_and_are_rate_limited(patched_lamp):
    sim = patched_lamp
    mic_on(sim)
    reports = feed_and_run(sim, [3000] * 100)
    assert 15 <= len(reports) <= 20
    ticks = [r[0] for r in reports]
    assert all(b - a >= 5 for a, b in zip(ticks, ticks[1:]))
    samples = sine(3000)
    expected = min(255, (sum(abs(x) for x in samples) >> 8) >> controller_patch.MIC_LEVEL_SHIFT)
    assert {r[1] for r in reports[1:]} == {expected}
    assert {r[2] for r in reports[2:]} == {0}
    assert {r[3] for r in reports[1:]} == {expected}


def test_quiet_vs_loud_level_and_peak_and_beat(patched_lamp):
    sim = patched_lamp
    mic_on(sim)
    amps = [300] * 40 + [12000] + [300] * 29 + [12000] * 20 + [300] * 20
    reports = feed_and_run(sim, amps)
    quiet = [r for r in reports if r[0] < 40][1:]
    assert quiet and all(r[1] == 5 and r[3] == 5 for r in quiet)
    spike = [r for r in reports if 40 < r[0] <= 45]
    assert len(spike) == 1 and spike[0][1:] == (5, 1, 236)
    loud = [r for r in reports if 70 < r[0] < 90]
    assert loud and all(r[1] == 236 for r in loud)
    assert all(r[3] >= r[1] for r in reports)


def test_disabling_stops_reports_and_removes_the_consumer(patched_lamp):
    sim = patched_lamp
    mic_on(sim)
    assert feed_and_run(sim, [3000] * 20)
    sim.uart(0xE2, b"\x00")
    sim.sent.clear()
    assert feed_and_run(sim, [3000] * 40) == []
    assert sim.u32(0x2000454C) == 0
    sim.uart(0xE2, b"\x01")
    sim.sent.clear()
    assert feed_and_run(sim, [3000] * 20)


def test_e2_starts_and_stops_mic_codec_in_non_music_mode(patched_lamp):
    """Works in ANY lighting mode (solid / scene / E0 stream) without stock music mode running!"""
    sim = patched_lamp
    prime(sim)
    assert sim.u8(AUDIO_RUNNING) == 0
    assert sim.u32(AUDIO_FIFO) == 0

    # E2 [1] cold-starts the 8 kHz mic codec via audio_analysis_start -> audio_manager_start_mic!
    sim.uart(0xE2, b"\x01")
    assert sim.sent[-1] == (0xE2, bytes([1, 10]))
    assert sim.u8(AUDIO_RUNNING) == 1
    fifo_ptr = sim.u32(AUDIO_FIFO)
    assert fifo_ptr != 0                                      # allocated by real audio_manager_start_mic!

    # Feed PCM samples into the firmware-allocated ringbuf and verify E1 reports arrive!
    sim.mic_fifo = fifo_ptr
    sim.sent.clear()
    reports = feed_and_run(sim, [4000] * 20)
    assert len(reports) >= 2
    assert any(r[1] > 50 for r in reports)

    # E2 [0] stops E1 reports AND cleanly stops the mic codec when no stock consumer remains!
    sim.uart(0xE2, b"\x00")
    assert sim.sent[-1] == (0xE2, bytes([0, 10]))
    assert sim.u8(AUDIO_RUNNING) == 0
    assert sim.u32(AUDIO_FIFO) == 0


# ==================================================================
# 7. E4 Dynamic UART0 High-Speed Baud Switch (Real ROM 0x1C670 / 0x1C6D8)
# ==================================================================
def test_e4_baud_switch_real_rom_divisors_and_2s_auto_revert(rom_image, flash_backup, patched_image, patch_addrs):
    flash = make_h60b0_dual_bank_flash(flash_backup, patched_image, ver_a=2, ver_b=3)
    sim = H60B0BootSim(rom_image, flash, bank="B")
    sim.call(patch_addrs["boot_guard"])
    dummy_state = 0x20007000
    sim.uc.mem_write(dummy_state, bytes(controller_patch.STATE_SIZE))
    payload_buf = 0x20007200

    def send_cb(cmd: int, payload: bytes) -> None:
        sim.uc.mem_write(payload_buf, payload if payload else b"\x00")
        sim.call(patch_addrs["cb"], 0, cmd, payload_buf, len(payload), dummy_state)

    # Invalid baud indices NACK with E4 [0xFF] without touching UART0
    for bad in (0, 7, 12, 0xFF):
        sim.uart_sent.clear()
        send_cb(0xE4, bytes([bad]))
        assert sim.uart_sent == [(0xE4, b"\xFF")]
        assert sim.uart_init_calls == []

    # Valid baud indices 8..11 produce exact real ROM divisors (8, 4, 2, 1)
    for idx, expected_dll in ((9, 4), (10, 2), (11, 1), (8, 8)):
        sim.uart_sent.clear()
        sim.uart_init_calls.clear()
        sim.uart_finish_calls = 0
        sim.now_ms += 100
        send_cb(0xE4, bytes([idx]))
        assert sim.uart_sent == [(0xE4, bytes([idx]))]
        assert sim.uart_finish_calls == 1
        assert sim.uart_init_calls == [(controller_patch.UART0_BASE, idx)]
        assert sim.uart0_dll == expected_dll and sim.uart0_dlh == 0

    # Switch to 460800 (idx 10), refresh via E3 at +1500 ms, then verify 2000 ms silence auto-reverts to 115200
    sim.now_ms = 5000
    send_cb(0xE4, bytes([10]))
    assert sim.uart0_dll == 2
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_BAUD_SW) == 10

    sim.now_ms = 6500
    send_cb(0xE3, b"")                                        # refreshes last_uart_ms to 6500
    sim.now_ms = 8499
    sim.call(patch_addrs["tick"], dummy_state)
    assert sim.uart0_dll == 2                                 # still 460800 at +1999 ms

    sim.now_ms = 8500                                         # +2000 ms silence -> auto-revert!
    sim.call(patch_addrs["tick"], dummy_state)
    assert sim.uart0_dll == 8                                 # reverted to 115200!
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_BAUD_SW) == 0


# ==================================================================
# 8. E5 Physical Button Gesture Push (PB1 / PB5)
# ==================================================================
def test_e5_button_push_and_releases_active_e0_lease(patched_lamp):
    sim = patched_lamp
    prime(sim)

    # Start an E0 lease first
    sim.uart(0xE0, e0(lease=500, ring=[(20, 30, 40)] * 8))
    sim.run_tasks(20)
    assert sim.ring_slots()[0] == (20, 30, 40)
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_E0_ACTIVE) == 1

    # Walk the real button callback list (0x200043F4) exactly as 0x010060A0 does
    def dispatch_button(btn_id: int, event_type: int, pin_mask: int = 1 << 9) -> None:
        node = sim.u32(0x200043F4)
        assert node != 0, "button callback not registered"
        while node:
            fn, ctx, nxt = struct.unpack("<III", sim.read(node, 12))
            if fn:
                sim.call(fn, btn_id, pin_mask, event_type, ctx)
            node = nxt

    sim.sent.clear()
    sim.posts.clear()
    dispatch_button(btn_id=1, event_type=2)                   # PB1 Power button (real btn_id=1), event 2
    assert sim.sent == [(0xE5, bytes([1, 2]))]
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_E0_ACTIVE) == 0
    assert sim.posts == [(5, 0x2C)]                           # active E0 lease cleanly released!

    sim.sent.clear()
    dispatch_button(btn_id=2, event_type=13)                  # PB5 Mode button (real btn_id=2), event 13
    assert sim.sent == [(0xE5, bytes([2, 13]))]


# ==================================================================
# 9. E6 Ripple Motor Control (Direct / Reverse / Pendulum / Ultra-Slow / Power-Off)
# ==================================================================
def test_e6_motor_forward_reverse_pendulum_ultraslow_and_stock_restore(patched_lamp):
    sim = patched_lamp
    prime(sim)

    # Initialize the real motor runtime struct at 0x20004F10 from 0x200032EC (as stock motor_init does)
    motor_rt = sim.alloc(0x24)
    sim.write(motor_rt, sim.read(controller_patch.MOTOR_CFG_TEMPLATE, 0x14) + bytes(0x10))
    sim.set_u8(controller_patch.MOTOR_MGR, 1)
    sim.set_u8(controller_patch.MOTOR_MGR + 1, 1)
    sim.set_u32(controller_patch.MOTOR_MGR + 4, motor_rt)
    sim.set_u8(controller_patch.LAMP_POWER_FLAG, 1)           # lamp is ON

    # Capture PWM updates (0x0102FB44: (pwm_ch, freq_hz, duty))
    pwm_log: list[tuple[int, int, int]] = []
    sim.replace(0x0102FB44, lambda s, ch, freq, duty, _r3: pwm_log.append((ch, freq, duty)) or 0)

    def motor_step(ms: int = 20, steps: int = 1) -> None:
        for _ in range(steps):
            sim.run_tasks(ms)
            sim.call(controller_patch.MOTOR_TICK_ONE, motor_rt)

    # 1. Query default (stock mode 0)
    sim.uart(0xE6)
    assert sim.sent[-1] == (0xE6, bytes([0, 0, 6, 0]))

    # 2. Forward ultra-slow 15 Hz (mode=1, freq=15, period=0 -> default 6)
    sim.uart(0xE6, bytes([1, 15, 0]))
    assert sim.sent[-1] == (0xE6, bytes([1, 15, 6, 0]))
    assert sim.gpio_state.get((2, 0)) == 1                    # PC0 motor rail HIGH!
    assert sim.u32(motor_rt + 0x0C) == 15 and sim.u32(motor_rt + 0x10) == 15
    motor_step(20, steps=60)                                  # ramp to steady state
    assert sim.u8(motor_rt + 0x15) == 0 and sim.u8(motor_rt + 0x18) == 100
    assert pwm_log[-1] == (4, 15, 1800)                       # PWM4, 15 Hz, dir0 duty=1800!

    # 3. Reverse 180 Hz (mode=2, freq=250 clamped to 180): MUST enforce 150 ms safe stop before flipping!
    pwm_log.clear()
    sim.uart(0xE6, bytes([2, 250, 0]))
    assert sim.sent[-1] == (0xE6, bytes([2, 180, 6, 1]))
    assert sim.u32(motor_rt + 0x0C) == 15 and sim.u32(motor_rt + 0x10) == 180
    saw_pause = False
    for _ in range(90):
        motor_step(20)
        if sim.u8(motor_rt + 0x17) == 1:                      # reversing_pause active (150 ms stop!)
            saw_pause = True
    assert saw_pause, "stock 150 ms safe-reversal pause was not observed"
    assert sim.u8(motor_rt + 0x15) == 1 and sim.u8(motor_rt + 0x18) == 100
    assert pwm_log[-1] == (4, 180, 600)                       # PWM4, 180 Hz, dir1 duty=600!

    # 4. Pendulum auto-oscillate (mode=3, freq=60, period=4 s): flips direction every 4,000 ms!
    sim.uart(0xE6, bytes([3, 60, 4]))
    assert sim.sent[-1] == (0xE6, bytes([3, 60, 4, 0]))       # starts dir 0
    motor_step(20, steps=100)                                 # +2.0 s: still dir 0
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_MOTOR_DIR) == 0
    motor_step(20, steps=110)                                 # +4.2 s: flipped to dir 1!
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_MOTOR_DIR) == 1
    assert sim.u8(motor_rt + 0x16) == 1                       # target_dir updated safely via motor_set

    # 5. Power-off (0x86 [0]) resets E6 back to stock mode 0 & restores f_min=50, f_max=150!
    sim.uart(0x86, b"\x00")
    sim.uart(0xE6)
    assert sim.sent[-1][:3] == (0xE6, bytes([0, 0, 4, sim.u8(motor_rt + 0x15)]))[:3]
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_MOTOR_MODE) == 0
    assert sim.u32(controller_patch.MOTOR_CFG_TEMPLATE + 0x0C) == 50
    assert sim.u32(controller_patch.MOTOR_CFG_TEMPLATE + 0x10) == 150
    assert sim.u32(motor_rt + 0x0C) == 50 and sim.u32(motor_rt + 0x10) == 150
    assert sim.u8(motor_rt + 0x19) == 0                       # target_speed stopped!

    # 6. Explicit mode 0 while lamp ON stops motor (target_speed=0, MOTOR_STOP_FLAG=1),
    #    restores [50, 150], and posts (5, 0x2C) so stock re-applies any active scene motor!
    sim.set_u8(controller_patch.LAMP_POWER_FLAG, 1)
    sim.uart(0xE6, bytes([1, 20, 0]))
    assert sim.u32(motor_rt + 0x0C) == 15 and sim.u32(motor_rt + 0x10) == 20
    assert sim.u8(motor_rt + 0x19) == 100
    sim.posts.clear()
    sim.uart(0xE6, bytes([0, 0, 0]))
    assert sim.u32(motor_rt + 0x0C) == 50 and sim.u32(motor_rt + 0x10) == 150
    assert sim.u8(motor_rt + 0x19) == 0                       # MUST NOT stay spinning at 150 Hz!
    assert sim.u8(controller_patch.MOTOR_STOP_FLAG) == 1
    assert sim.posts == [(5, 0x2C)]


def test_e6_physical_power_off_disarms_pendulum_and_stops_motor(patched_lamp):
    """Regression test for Important #1: physical PB1 power-off (LAMP_POWER_FLAG bit 0 -> 0)
    MUST immediately disarm E6 pendulum mode and stop the motor on the next 20 ms tick."""
    sim = patched_lamp
    prime(sim)
    motor_rt = sim.alloc(0x24)
    sim.write(motor_rt, sim.read(controller_patch.MOTOR_CFG_TEMPLATE, 0x14) + bytes(0x10))
    sim.set_u8(controller_patch.MOTOR_MGR, 1)
    sim.set_u8(controller_patch.MOTOR_MGR + 1, 1)
    sim.set_u32(controller_patch.MOTOR_MGR + 4, motor_rt)
    sim.set_u8(controller_patch.LAMP_POWER_FLAG, 1)

    sim.uart(0xE6, bytes([3, 60, 4]))                         # start pendulum
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_MOTOR_MODE) == 3
    assert sim.u8(motor_rt + 0x19) == 100

    # Simulate physical PB1 power-off (clears LAMP_POWER_FLAG bit 0 directly, no UART 0x86!)
    sim.posts.clear()
    sim.set_u8(controller_patch.LAMP_POWER_FLAG, 0)
    sim.run_tasks(20)
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_MOTOR_MODE) == 0
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_MOTOR_FREQ) == 0
    assert sim.u8(motor_rt + 0x19) == 0                       # motor stopped!
    assert sim.u8(controller_patch.MOTOR_STOP_FLAG) == 1      # PC0 rail scheduled OFF!
    assert sim.u32(motor_rt + 0x0C) == 50 and sim.u32(motor_rt + 0x10) == 150
    assert sim.posts == []                                    # lamp is OFF -> no spurious restore post


def test_led_busy_flag_bounded_wait_and_defer(patched_lamp):
    """Regression test for Important #2: bounded <= 5 ms spin-wait on LED_BUSY_FLAG (0x20003AFA)
    before LED_SET in _tick_source and _release_src."""
    sim = patched_lamp
    prime(sim, auto_clear_led_busy=False)

    # Hook rwip_time_get so NOW_MS advances +1 ms per poll while LED_BUSY_FLAG == 1
    busy_polls = {"n": 0, "clear_after": None}
    orig_rwip = sim.stubs["rwip_time_get"]

    def stepping_rwip(s, r0, r1, r2, r3):
        if s.u8(controller_patch.LED_BUSY_FLAG):
            busy_polls["n"] += 1
            s.now_us += 1000
            if busy_polls["clear_after"] is not None and busy_polls["n"] >= busy_polls["clear_after"]:
                s.set_u8(controller_patch.LED_BUSY_FLAG, 0)
        return orig_rwip(s, r0, r1, r2, r3)

    sim.stubs["rwip_time_get"] = stepping_rwip

    # Case A: LED_BUSY_FLAG clears after 2 ms inside the 5 ms window -> LED_SET runs cleanly!
    sim.uart(0xE0, e0(lease=500, ring=[(11, 22, 33)] * 8))
    sim.set_u8(controller_patch.LED_BUSY_FLAG, 1)
    busy_polls["n"] = 0
    busy_polls["clear_after"] = 6                             # clears after LOOP_RUN + ~2 ms in wait_led_idle
    sim.run_tasks(20)
    assert sim.u8(controller_patch.LED_BUSY_FLAG) == 1        # LED_WRITER ran and re-armed SSP0!
    assert sim.ring_slots()[0] == (11, 22, 33)

    # Case B: LED_BUSY_FLAG stays stuck past 5 ms -> tick defers LED_SET cleanly without overwriting!
    sim.uart(0xE0, e0(lease=500, ring=[(44, 55, 66)] * 8))
    sim.set_u8(controller_patch.LED_BUSY_FLAG, 1)
    busy_polls["n"] = 0
    busy_polls["clear_after"] = None                          # stays stuck at 1!
    sim.run_tasks(20)
    assert 5 <= busy_polls["n"] <= 15                         # bounded ~5 ms wait, never infinite
    assert sim.ring_slots()[0] == (11, 22, 33)                # deferred, did NOT corrupt in-flight SSP0!

    # Case C: release while LED_BUSY_FLAG stuck skips zeroing LED_SET, still clears lease & posts (5, 0x2C)
    busy_polls["n"] = 0
    sim.posts.clear()
    sim.uart(0xE0, e0(lease=0))
    assert 5 <= busy_polls["n"] <= 15
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_E0_ACTIVE) == 0
    assert sim.posts == [(5, 0x2C)]


def test_28bit_now_ms_rollover_e0_e4_e6_e1(rom_image, flash_backup, patched_image, patch_addrs, patched_lamp):
    """Regression test for Important #3: 28-bit NOW_MS() rollover (mod 0x05000000, every ~23.3 h)
    across E0 lease, E4 baud auto-revert, E6 pendulum flip, and E1 mic rate-limit."""
    # 1. E0, E6 pendulum, and E1 in LampSim across 0x04FFFF00 -> 0x00000100
    sim = patched_lamp
    prime(sim)
    sim.set_u8(controller_patch.LAMP_POWER_FLAG, 1)
    motor_rt = sim.alloc(0x24)
    sim.write(motor_rt, sim.read(controller_patch.MOTOR_CFG_TEMPLATE, 0x14) + bytes(0x10))
    sim.set_u8(controller_patch.MOTOR_MGR, 1)
    sim.set_u8(controller_patch.MOTOR_MGR + 1, 1)
    sim.set_u32(controller_patch.MOTOR_MGR + 4, motor_rt)

    cur_now = {"ms": 0x04FFFF00}
    sim.replace(controller_patch.NOW_MS, lambda s, *a: cur_now["ms"] % controller_patch.NOW_MS_MOD)

    # E0 lease (300 ms) started at 0x04FFFF00
    sim.uart(0xE0, e0(lease=300, ring=[(9, 8, 7)] * 8))
    cur_now["ms"] = 0x00000010                                # wrapped: elapsed = 0x110 = 272 ms < 300 ms
    sim.run_tasks(20)
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_E0_ACTIVE) == 1
    assert sim.ring_slots()[0] == (9, 8, 7)

    cur_now["ms"] = 0x00000030                                # wrapped: elapsed = 0x130 = 304 ms >= 300 ms
    sim.run_tasks(20)
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_E0_ACTIVE) == 0
    assert sim.posts == [(5, 0x2C)]

    # E6 pendulum (period = 4 s) started at 0x04FFF800 -> must NOT flip at 0x00000700 (3840 ms), MUST flip at 0x00000800 (4096 ms)
    cur_now["ms"] = 0x04FFF800
    sim.uart(0xE6, bytes([3, 60, 4]))
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_MOTOR_DIR) == 0
    cur_now["ms"] = 0x00000700                                # elapsed = 3840 ms < 4000 ms
    sim.run_tasks(20)
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_MOTOR_DIR) == 0
    cur_now["ms"] = 0x00000800                                # elapsed = 4096 ms >= 4000 ms
    sim.run_tasks(20)
    assert sim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_MOTOR_DIR) == 1

    # E1 mic rate-limit (100 ms) across 0x04FFFFD0 -> 0x00000040 (elapsed = 112 ms >= 100 ms)
    sim.mic_setup()
    cur_now["ms"] = 0x04FFFFB0
    sim.uart(0xE2, b"\x01")
    sim.sent.clear()
    sim.run_tasks(20)                                         # prime newly registered audio loop task
    cur_now["ms"] = 0x04FFFFD0
    sim.mic_feed(sine(4000))
    sim.run_tasks(20)
    assert len(sim.sent) == 1 and sim.sent[0][0] == 0xE1      # sent at 0x04FFFFD0
    cur_now["ms"] = 0x00000010                                # elapsed = 64 ms < 100 ms -> rate-limited
    sim.mic_feed(sine(4000))
    sim.run_tasks(20)
    assert len(sim.sent) == 1
    cur_now["ms"] = 0x00000040                                # elapsed = 112 ms >= 100 ms -> emits E1!
    sim.mic_feed(sine(4000))
    sim.run_tasks(20)
    assert len(sim.sent) == 2 and sim.sent[1][0] == 0xE1

    # 2. E4 baud auto-revert (2000 ms) in real-ROM H60B0BootSim across 0x04FFFC00 -> 0x00000400
    flash = make_h60b0_dual_bank_flash(flash_backup, patched_image, ver_a=2, ver_b=3)
    bsim = H60B0BootSim(rom_image, flash, bank="B")
    bsim.call(patch_addrs["boot_guard"])
    dummy_state = 0x20007000
    bsim.uc.mem_write(dummy_state, bytes(controller_patch.STATE_SIZE))
    payload_buf = 0x20007200

    bsim.now_ms = 0x04FFFC00
    bsim.uc.mem_write(payload_buf, bytes([10]))
    bsim.call(patch_addrs["cb"], 0, 0xE4, payload_buf, 1, dummy_state)
    assert bsim.uart0_dll == 2                                # 460800 active

    bsim.now_ms = 0x00000300                                  # wrapped: elapsed = 1792 ms < 2000 ms
    bsim.call(patch_addrs["tick"], dummy_state)
    assert bsim.uart0_dll == 2                                # MUST NOT spuriously revert!

    bsim.now_ms = 0x00000400                                  # wrapped: elapsed = 2048 ms >= 2000 ms
    bsim.call(patch_addrs["tick"], dummy_state)
    assert bsim.uart0_dll == 8                                # cleanly reverted to 115200!
    assert bsim.u8(controller_patch.BG_STATE_BASE + controller_patch.BG_OFF_BAUD_SW) == 0


# ==================================================================
# 10. True 2% Night-Light Brightness Floors (ALL 4 Stock Sites)
# ==================================================================
def test_brightness_floors_lowered_to_2pct(stock_lamp, patched_lamp):
    # 1. SDK floor inside LED_SET (0x01002D30): 6% -> 2%
    def sdk_effective_gain(sim, bri: int) -> int:
        sim.submit([sim.item(OUT_BOTTOM, bytes(3), (100, 0), blend=bri)])
        return sim.frame_item(OUT_BOTTOM)[0]

    assert [sdk_effective_gain(stock_lamp, b) for b in (0, 1, 50, 100)] == [0, 6, 53, 100]
    assert [sdk_effective_gain(patched_lamp, b) for b in (0, 1, 50, 100)] == [0, 2, 51, 100]

    # Helper to run a small instruction slice in Unicorn against a LampSim image
    def run_slice(sim, start: int, stop: int, regs: dict[int, int]) -> tuple[int, ...]:
        uc = sim.uc
        uc.reg_write(UC_ARM_REG_SP, 0x2000B800)
        for r, v in regs.items():
            uc.reg_write(r, v)
        uc.emu_start(start | 1, stop, count=200)
        return tuple(uc.reg_read(r) for r in range(UC_ARM_REG_R0, UC_ARM_REG_R0 + 8))

    # 2. DIY 35% floor (0x0101E030..0x0101E07C): bri -> [sp+0x18] scaled bri, [sp+0x1c] step (1 if <50 else 4)
    def diy_eval(sim, bri: int) -> tuple[int, int]:
        uc = sim.uc
        uc.reg_write(UC_ARM_REG_SP, 0x2000B800)
        uc.reg_write(UC_ARM_REG_R0, 0)
        uc.reg_write(UC_ARM_REG_R1, 0)
        uc.reg_write(UC_ARM_REG_R2, bri)
        uc.reg_write(UC_ARM_REG_R3, 50)
        uc.emu_start(0x0101E030 | 1, 0x0101E07C, count=200)
        sp = uc.reg_read(UC_ARM_REG_SP)
        scaled = struct.unpack("<I", bytes(uc.mem_read(sp + 0x18, 4)))[0]
        step = struct.unpack("<I", bytes(uc.mem_read(sp + 0x1C, 4)))[0]
        return scaled, step

    assert [diy_eval(stock_lamp, b) for b in (0, 1, 49, 50, 100)] == [
        (35, 1), (35, 1), (66, 1), (67, 4), (100, 4),
    ]
    assert [diy_eval(patched_lamp, b) for b in (0, 1, 49, 50, 100)] == [
        (0, 1), (2, 1), (50, 1), (51, 4), (100, 4),
    ]

    # 3. Scene 0x17 40%/4% floors (0x010232D4..0x010232F6): r0=r7=bri -> (r6 primary, r7 secondary)
    def scene17_eval(sim, bri: int) -> tuple[int, int]:
        if bri == 0:
            # 0x010232D4: cmp r0, #0; beq 0x01023374 (sets r6=0, r7=0)
            uc = sim.uc
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.emu_start(0x010232D4 | 1, 0x01023374, count=20)
            assert uc.reg_read(UC_ARM_REG_PC) == 0x01023374
            return (0, 0)
        out = run_slice(sim, 0x010232D4, 0x010232F6, {UC_ARM_REG_R0: bri, UC_ARM_REG_R0 + 7: bri})
        return out[6], out[7]

    assert [scene17_eval(stock_lamp, b) for b in (0, 1, 50, 100)] == [(0, 0), (41, 5), (70, 52), (100, 100)]
    assert [scene17_eval(patched_lamp, b) for b in (0, 1, 50, 100)] == [(0, 0), (2, 2), (51, 51), (100, 100)]

    # 4. Scene 0x18 10% floor (0x010234AA..0x010234BC): r0=r6=bri -> r6
    def scene18_eval(sim, bri: int) -> int:
        out = run_slice(sim, 0x010234AA, 0x010234BC, {UC_ARM_REG_R0: bri, UC_ARM_REG_R0 + 6: bri})
        return out[6]

    assert [scene18_eval(stock_lamp, b) for b in (0, 1, 50, 100)] == [0, 11, 55, 100]
    assert [scene18_eval(patched_lamp, b) for b in (0, 1, 50, 100)] == [0, 2, 51, 100]
