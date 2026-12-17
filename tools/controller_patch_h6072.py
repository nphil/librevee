#!/usr/bin/env python3
"""Offline BootGuard + Patch 2 builder for the H6072 Lyra light controller (FR801xH).

    python tools/controller_patch_h6072.py STOCK_IMAGE -o PATCHED_IMAGE
    python tools/controller_patch_h6072.py PATCHED_IMAGE --check [--stock STOCK_IMAGE]

Target stock image:
    firmware/H6072_controller_HW3.02.00_SW2.04.10.bin (0x35694 B, govee_crc 0x7C94E3FE)
    XIP base 0x01000000, bank size 0x3A000, BootGuard log sector 0x39000..0x39FFF
    (physical 0x73000..0x73FFF in Bank B).

What this patch does (100% offline; stock header 0x04..0xFF untouched):
1. BootGuard + PMU hardware watchdog + RAM fault catcher (hooked at 0x01019FD2 in user_entry(0)):
   - Runtime Bank B guard: checks *(u32*)0x50000018 == 0x3A000 && *(u32*)0x50000014 == 0x01000000.
     When running from Bank A it performs ZERO flash writes and returns immediately.
   - Patches RAM fault vectors vec[2..6] (0x20000008..0x20000018) to reset cleanly via
     SCB->AIRCR = 0x05FA0004 + ROM platform_reset(0) instead of spinning in ROM `b .`.
   - Arms the PMU hardware watchdog in direct-reset mode: wdt_init(0, 15) + wdt_start().
   - Appends 0xFE to the first 0xFF byte of physical 0x73000..0x73FFF (NOR 1->0 bit-clear via
     flash_write_remap_safe with [0x2000405C] = 1, immediately restored to 0).
   - After BOOT_CONFIRM_MS (60 s) of healthy runtime in lamp_main_tick, bit-clears that byte
     0xFE -> 0xFC (and erases 0x73000 via ram_flash_erase once < 16 free bytes remain).
   - If trailing unconfirmed 0xFE count reaches MAX_FAILED_BOOTS (6): sets [0x2000405C] = 1,
     bit-clears Bank B check word 0x3A058 -> 0x00000000 via flash_write_remap_safe(0x3A058, zeros, 4),
     restores [0x2000405C] = 0, and calls ROM platform_reset(0) -> ROM boots untouched Bank A.
2. Patch 2 features:
   - E3 probe (hooked at 0x0100B400, bypassing stock co_printf hex dump):
     replies [proto=2, patch_id=3, caps=0x1F, max_lease_ms=1000 (u16le), num_pixels=132 (u8)].
   - E0 direct 132-LED RGB + dual-white PWM frame (404 B: seq:u16, lease_ms:u16, ww:u16, cw:u16,
     rgb[396]): enforces per-pixel R+G+B <= 490, ww/cw <= 2399, ww+cw <= 3118, and combined PSU
     cap load_rgb + load_w <= 1024; sets mode pause *(u8*)0x200040E0 = 1; waits bounded <= 10 ms
     for WS2812_BUSY_FLAG == 0 before writing WS2812_GRB_BUF and clears WS2812_IDX_REG = 0 before
     arming SSP0; drives PWM ch2/ch3 (20 kHz); zeroes all 4 PWM halfwords + hardware PWM ch2/ch3
     and restores stock cleanly on lease expiry, lease_ms == 0, RF key press, or any mutating stock
     UART command (0x83/86/87/88/30). Frames with lease_ms != 0 are ignored while the lamp is off
     (stock off state stays dark); the PSU load is rounded UP so the scaled frame is <= the cap.
   - E2 / E1 microphone control & reports (opt-in, default OFF; cold-inits codec via 0x01019058
     if needed, flushes stale ring-buffer backlog on enable, drains up to 4x128 = 512 8 kHz PCM
     samples/tick via 0x01019024 / 0x01018FF0, emits E1 [level, beat, peak] at <= 10 Hz inside
     the 0x01001F52 tick hook whether the lamp is ON or OFF). E2 [0] stops the reports and the
     drain only: stock itself runs 0x01019058 once at boot (user_init) and has no audio stop
     code, so the codec/IRQ 9 chain staying up IS the stock idle state (nothing to restore).
   - E4 optional UART0 baud switch (idx 8..11 = 115200..921600; ACKs at old baud, flushes via
     ROM 0x0001C670, switches via ROM uart_init(0x50050000, idx), auto-reverts to 115200 after
     2,000 ms without a valid UART frame).
   - E5 RF remote key event push (hooked at 0x0100FC0E; emits E5 [key] and keeps stock handling).
   - 2% brightness floor for scenes/music at 0x0100E32A (30 -> 2, giving 2 + 98*bri/100).
     Stock mode 0x15 keeps its own 3% floor. The stock RGB renderer clamps the smallest output
     codes (G 1..2 -> 3, B 1..3 -> 4), which a 1% floor would hit (full white R2 G3 B4); at 2%
     a full-white pixel is a clean (5, 5, 5).

Needs: keystone-engine
"""

from __future__ import annotations

import argparse
import re
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from controller_sim.sim import govee_crc  # noqa: E402

from keystone import KS_ARCH_ARM, KS_MODE_THUMB, KS_MODE_V8, Ks  # noqa: E402

# ------------------------------------------------------------------ image & bank geometry
IMAGE_BASE = 0x01000000
STOCK_SIZE = 0x35694
STOCK_CRC = 0x7C94E3FE
BANK_SIZE = 0x3A000
BOOTGUARD_LOG_OFFSET = 0x39000           # last 4 KiB sector inside Bank B
BOOTGUARD_LOG_XIP = IMAGE_BASE + BOOTGUARD_LOG_OFFSET
BOOTGUARD_LOG_PHYS = 0x73000             # physical address in Bank B (0x3A000 + 0x39000)
BOOTGUARD_LOG_SIZE = 0x1000
MAX_PATCHED_SIZE = BOOTGUARD_LOG_OFFSET  # patched image must end strictly <= 0x39000
HEADER_SIZE = 0x100
CHECK_WORD_OFFSET = 0x58
CHECK_WORD = 0x51525251
BANK_B_CHECK_WORD_PHYS = 0x3A058

# ------------------------------------------------------------------ BootGuard & protocol constants
MAX_FAILED_BOOTS = 6
BOOT_CONFIRM_MS = 60_000                 # 60 s healthy runtime before confirming boot
LOG_ERASE_THRESHOLD = BOOTGUARD_LOG_SIZE - 32  # erase sector once < 32 free 0xFF bytes remain
WS2812_BUSY_TIMEOUT_MS = 10              # bounded wait for SSP0 ISR to finish (~4.2 ms nominal)

PROTO_VERSION = 2
PATCH_ID = 3
CAPS = 0x1F                              # bit0=E0, bit1=E1/E2 mic, bit2=gate, bit3=E4 baud, bit4=E5+BootGuard
MAX_LEASE_MS = 1000
NUM_PIXELS = 132
RGB_BYTES = NUM_PIXELS * 3               # 396
E0_PAYLOAD_LEN = 8 + RGB_BYTES           # 404 B

RGB_PIXEL_CAP = 490                      # 0x1EA
WHITE_CH_CAP = 2399                      # 0x95F
WHITE_SUM_CAP = 3118                     # 0xC2E
RGB_TOTAL_MAX = NUM_PIXELS * RGB_PIXEL_CAP  # 64680 = 0xFCA8
PSU_CAP_UNITS = 1024

MIC_MAX_RATE = 10
MIC_MIN_INTERVAL_MS = 100
MIC_LEVEL_SHIFT = 5
MIC_MAX_DRAIN_SAMPLES = 128
MIC_MAX_DRAIN_BATCHES = 4                # up to 4*128 = 512 samples/tick (25.6 kHz @ 20 ms tick)

BAUD_DEFAULT = 8                         # 115200
BAUD_MIN = 8
BAUD_MAX = 11                            # 921600
BAUD_TIMEOUT_MS = 2000

# ------------------------------------------------------------------ verified H6072 stock addresses
# Hook sites
HOOK_USER_ENTRY = 0x01019FD2             # 4 B: bl 0x01000C2C
HOOK_USER_ENTRY_TARGET = 0x01000C2C

HOOK_UART_RX = 0x0100B400                # 8 B: cmp r4,#0x30; str r0,[r5]; strh r3,[r5,#4]; strb r4,[r5,#6]
HOOK_UART_RX_STOCK_BYTES = bytes.fromhex("302c2860ab80ac71")
UART_RX_STOCK_DISPATCH = 0x0100B436
UART_RX_DONE = 0x0100B3C6

HOOK_MAIN_TICK = 0x01001F52              # 4 B: bl 0x0100E2E0
HOOK_MAIN_TICK_TARGET = 0x0100E2E0

HOOK_BRIGHTNESS_FLOOR = 0x0100E32A       # 2 B: movne r4, #0x1e -> movne r4, #2
HOOK_BRIGHTNESS_STOCK_BYTES = bytes.fromhex("1e24")
HOOK_BRIGHTNESS_PATCH_BYTES = bytes.fromhex("0224")

HOOK_RF_POLL = 0x0100FC0E                # 4 B: bl 0x0100FA70
HOOK_RF_POLL_TARGET = 0x0100FA70

# Firmware / SRAM / ROM functions
WDT_INIT = 0x01001012                    # (irq_en, seconds)
WDT_START = 0x01001092                   # ()
UART_SEND = 0x0100AA58                   # (cmd, payload, len, ver)
PWM_UPDATE = 0x01001448                  # (ch, freq_hz, duty)
SSP_ENABLE_INT = 0x01001550              # (mask)
SSP_PUT_FIFO = 0x0102D498                # (buf, len) -> SRAM 0x200011A4
NVIC_ENABLE_IRQ = 0x0102D1C8             # (irq) -> ROM 0x147A
NVIC_SET_PRIORITY = 0x0102D1A0           # (irq, prio) -> ROM 0x1494
LAMP_IS_ON = 0x01001FCE                  # () -> 0 or 1
LAMP_RESTORE_ON = 0x01001FE0             # ()
LAMP_RESTORE_OFF = 0x01001F9C            # ()
MILLIS = 0x0101A6BC                      # () -> u32 ms
MIC_SAMPLE_COUNT = 0x01019024            # () -> int16 samples available
MIC_DRAIN = 0x01018FF0                   # (dst_i16, count) -> 0 on success
AUDIO_INIT = 0x01019058                  # () -> 0 on success (codec/I2S/IRQ9/ringbuf init)

# SRAM flash helpers (Thumb bit set for blx)
SRAM_FLASH_WRITE_REMAP_SAFE = 0x20000C51  # (offset, buf, len) -- NOTE reversed r1/r2!
SRAM_FLASH_ERASE = 0x20001565             # (offset, len)

# ROM functions (Thumb bit set for blx)
ROM_PLATFORM_RESET = 0x000195D1          # (reason)
ROM_UART_FINISH_TX = 0x0001C671          # (uart_base)
ROM_UART_INIT = 0x0001C6D9               # (uart_base, baud_idx)

# Hardware & SRAM globals
SYSCTRL_BASE = 0x50000000                # +0x14 remap_base, +0x18 remap_size, +0x1C remap_target
UART0_BASE = 0x50050000
SCB_AIRCR = 0xE000ED0C
SCB_AIRCR_SYSRESETREQ = 0x05FA0004
RAM_VECTORS_FAULT = 0x20000008           # vec[2..6]: NMI, HardFault, MemManage, BusFault, UsageFault

FLASH_WRITE_GUARD = 0x2000405C           # u8: must be 1 to write/erase < 0x74000
MODE_PAUSE_FLAG = 0x200040E0             # u8: 1 pauses stock effect callbacks in lamp_main_tick
RGB_TARGET_BUF = 0x20004888              # 396 B RGB target
RGB_SMOOTH_BUF = 0x20004A14              # 396 B RGB smoothed
WS2812_BUSY_FLAG = 0x20004BA8            # u8
WS2812_IDX_REG = 0x20004BAA              # u16
WS2812_GRB_BUF = 0x20004BAC              # 396 B GRB output shifted out by SSP0 ISR
MIC_RINGBUF_PTR = 0x2000524C             # ringbuf_t*
PWM_WW_CURR = 0x20005DC4                 # u16 (ch 2, PC2)
PWM_CW_TGT = 0x20005DC6                  # u16 (ch 3, PC3)
PWM_CW_CURR = 0x20005DD0                 # u16 (ch 3, PC3)
PWM_WW_TGT = 0x20005DD2                  # u16 (ch 2, PC2)

# Unused 56-byte static SRAM alignment gap between scatter sections 1 (..0x200037C8) and 2 (0x20003800..)
PATCH_STATE_BASE = 0x200037C8
PATCH_STATE_SIZE = 56

# Offsets inside PATCH_STATE_BASE (zeroed at boot in patch_boot_guard)
OFF_BG_ACTIVE = 0x00                     # u8: 1 if Bank B active & BootGuard armed
OFF_BG_CONFIRMED = 0x01                  # u8: 1 after 60 s confirm bit-clear
OFF_BG_LOG_IDX = 0x02                    # u16: offset in 0x73000..0x73FFF of this boot's byte
OFF_E0_ACTIVE = 0x04                     # u8: 1 while E0 lease active
OFF_MIC_EN = 0x05                        # u8: 1 while E2 mic reporting enabled
OFF_MIC_BEAT = 0x06                      # u8: latched beat flag since last E1
OFF_MIC_PEAK = 0x07                      # u8: peak level since last E1
OFF_E0_DEADLINE = 0x08                   # u32: millis() deadline
OFF_MIC_LAST_MS = 0x0C                   # u32: millis() of last E1 send
OFF_MIC_AVG = 0x10                       # u32: EMA level * 16 for beat detection
OFF_LAST_UART_MS = 0x14                  # u32: millis() of last valid UART RX frame
OFF_BAUD_SWITCHED = 0x18                 # u8: 0 = default 115200, else 9..11
OFF_MIC_LEVEL = 0x19                     # u8: latest computed level
OFF_E0_SEQ = 0x1A                        # u16: last E0 sequence number
OFF_BG_FAIL_CNT = 0x1C                   # u8: trailing unconfirmed count recorded at boot
OFF_MIC_SENT = 0x1D                      # u8: 1 once at least one E1 sent (avoids MILLIS()==0 bug)
OFF_MIC_FLUSH = 0x1E                     # u8: 1 = flush stale ringbuf on next tick before emitting E1


def _mov32(reg: str, val: int) -> str:
    return f"movw {reg}, #{val & 0xFFFF:#x}\n    movt {reg}, #{(val >> 16) & 0xFFFF:#x}"


_BL_IMM_RE = re.compile(r"^\s*bl\s+(0x[0-9a-fA-F]+)\s*$")


def _encode_bl(site: int, target: int) -> bytes:
    """Exact Thumb-2 32-bit `bl target` encoding at `site` (immune to Keystone relaxation drift)."""
    off = target - (site + 4)
    if not (-(1 << 24) <= off < (1 << 24)) or (off & 1) != 0:
        raise ValueError(f"bl out of range or misaligned: {site:#x} -> {target:#x}")
    s = (off >> 24) & 1
    i1 = (off >> 23) & 1
    i2 = (off >> 22) & 1
    j1 = (~i1 ^ s) & 1
    j2 = (~i2 ^ s) & 1
    imm10 = (off >> 12) & 0x3FF
    imm11 = (off >> 1) & 0x7FF
    hw1 = 0xF000 | (s << 10) | imm10
    hw2 = 0xD000 | (j1 << 13) | (j2 << 11) | imm11
    return struct.pack("<HH", hw1, hw2)


def _assemble(src: str, addr: int) -> bytes:
    """Assemble Thumb-2 source at `addr` and fix up all numeric `bl 0x...` instructions.

    Keystone evaluates numeric `bl 0x...` immediates before internal Thumb branch relaxation,
    which shifts subsequent `bl` targets by +2 bytes per relaxed branch. Re-encoding every
    numeric `bl` at its final PC guarantees bit-exact targets.
    """
    expected_bl: list[int] = []
    for line in src.splitlines():
        m = _BL_IMM_RE.match(line)
        if m:
            expected_bl.append(int(m.group(1), 16))

    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB | KS_MODE_V8)
    enc, _ = ks.asm(src, addr)
    if enc is None:
        raise RuntimeError(f"keystone failed to assemble at {addr:#x}")
    buf = bytearray(enc)

    if expected_bl:
        bl_offsets: list[int] = []
        pos = 0
        while pos < len(buf):
            hw1 = struct.unpack_from("<H", buf, pos)[0]
            if (hw1 & 0xF800) in (0xE800, 0xF000, 0xF800):
                hw2 = struct.unpack_from("<H", buf, pos + 2)[0]
                if (hw1 & 0xF800) == 0xF000 and (hw2 & 0xD000) == 0xD000:
                    bl_offsets.append(pos)
                pos += 4
            else:
                pos += 2
        assert len(bl_offsets) == len(expected_bl), (
            f"bl count mismatch at {addr:#x}: found {len(bl_offsets)}, expected {len(expected_bl)}"
        )
        for off, target in zip(bl_offsets, expected_bl):
            buf[off : off + 4] = _encode_bl(addr + off, target)
    return bytes(buf)


def _fault_handler_src() -> str:
    """RAM fault handler for vec[2..6]: disable IRQs, request Cortex-M3 SYSRESETREQ,
    then fall back to ROM platform_reset(0)."""
    return f"""
    cpsid i
    {_mov32("r0", SCB_AIRCR)}
    {_mov32("r1", SCB_AIRCR_SYSRESETREQ)}
    str r1, [r0]
    dsb
    movs r0, #0
    {_mov32("r3", ROM_PLATFORM_RESET)}
    blx r3
Lfault_spin:
    b Lfault_spin
"""


def _boot_guard_src(fault_handler_thumb: int) -> str:
    """Hooked at 0x01019FD2 in user_entry(0) right after scatter-load & VTOR=0x20000000.

    1. Calls displaced stock 0x01000C2C().
    2. Zeroes the 56-byte patch state block at 0x200037C8.
    3. Checks Bank B remap (*(u32*)0x50000018 == 0x3A000 && *(u32*)0x50000014 == 0x01000000).
       If Bank A is running, returns immediately with ZERO flash writes.
    4. Patches RAM fault vectors vec[2..6] (0x20000008..0x20000018) -> fault_handler_thumb.
    5. Arms PMU hardware watchdog: wdt_init(0, 15); wdt_start().
    6. Scans BootGuard log sector 0x01039000..0x01039FFF (physical 0x73000..0x73FFF):
       - Finds first 0xFF index `idx` (0..4096).
       - Counts trailing non-0xFC bytes before `idx` (stopping at the last 0xFC).
       - If sector is full (idx == 4096):
           * If prior_unconfirmed + 1 >= MAX_FAILED_BOOTS: go straight to rollback.
           * Else erase 0x73000 (with [0x2000405C] = 1, restored to 0) and set idx = 0.
       - Writes 0xFE at physical 0x73000 + idx via flash_write_remap_safe(off, buf, 1).
       - Records bg_active = 1, bg_log_idx = idx, bg_fail_cnt = prior_unconfirmed + 1.
       - If prior_unconfirmed + 1 >= MAX_FAILED_BOOTS (6):
           * Sets [0x2000405C] = 1
           * Calls flash_write_remap_safe(0x3A058, zeros_4b, 4) to bit-clear Bank B check word
           * Restores [0x2000405C] = 0
           * Calls ROM platform_reset(0) -> ROM boots untouched Bank A.
    """
    return f"""
    push {{r4, r5, r6, r7, r8, lr}}
    sub sp, #8
    bl {HOOK_USER_ENTRY_TARGET:#x}

    {_mov32("r4", PATCH_STATE_BASE)}
    movs r0, #0
    movs r1, #0
Lzero_state:
    str r0, [r4, r1]
    adds r1, #4
    cmp r1, #{PATCH_STATE_SIZE}
    blo Lzero_state

    {_mov32("r0", SYSCTRL_BASE)}
    ldr r1, [r0, #0x18]
    {_mov32("r2", BANK_SIZE)}
    cmp r1, r2
    bne.w Lbg_done
    ldr r1, [r0, #0x14]
    {_mov32("r2", IMAGE_BASE)}
    cmp r1, r2
    bne.w Lbg_done

    {_mov32("r0", RAM_VECTORS_FAULT)}
    {_mov32("r1", fault_handler_thumb)}
    str r1, [r0, #0]
    str r1, [r0, #4]
    str r1, [r0, #8]
    str r1, [r0, #12]
    str r1, [r0, #16]

    movs r0, #0
    movs r1, #15
    bl {WDT_INIT:#x}
    bl {WDT_START:#x}

    {_mov32("r5", BOOTGUARD_LOG_XIP)}
    movs r6, #0
Lscan_ff:
    cmp r6, #{BOOTGUARD_LOG_SIZE}
    bhs Lscan_ff_done
    ldrb r0, [r5, r6]
    cmp r0, #0xff
    beq Lscan_ff_done
    adds r6, #1
    b Lscan_ff
Lscan_ff_done:
    movs r7, #0
    mov r1, r6
Lcount_back:
    cmp r1, #0
    beq Lcount_done
    subs r1, #1
    ldrb r0, [r5, r1]
    cmp r0, #0xfc
    beq Lcount_done
    adds r7, #1
    b Lcount_back
Lcount_done:
    adds r7, #1
    strb r7, [r4, #{OFF_BG_FAIL_CNT}]

    cmp r6, #{BOOTGUARD_LOG_SIZE}
    blo Lhave_slot
    cmp r7, #{MAX_FAILED_BOOTS}
    bhs Lrollback
    {_mov32("r0", 0xFEFEFEFE)}
    str r0, [sp, #0]
    str r0, [sp, #4]
    {_mov32("r8", FLASH_WRITE_GUARD)}
    movs r0, #1
    strb r0, [r8]
    {_mov32("r0", BOOTGUARD_LOG_PHYS)}
    mov.w r1, #{BOOTGUARD_LOG_SIZE}
    {_mov32("r3", SRAM_FLASH_ERASE)}
    blx r3
    {_mov32("r0", BOOTGUARD_LOG_PHYS)}
    mov r1, sp
    mov r2, r7
    {_mov32("r3", SRAM_FLASH_WRITE_REMAP_SAFE)}
    blx r3
    movs r0, #0
    strb r0, [r8]
    subs r6, r7, #1
    b Lrecord_active

Lhave_slot:
    movs r0, #0xfe
    strb r0, [sp]
    {_mov32("r8", FLASH_WRITE_GUARD)}
    movs r0, #1
    strb r0, [r8]
    {_mov32("r0", BOOTGUARD_LOG_PHYS)}
    adds r0, r0, r6
    mov r1, sp
    movs r2, #1
    {_mov32("r3", SRAM_FLASH_WRITE_REMAP_SAFE)}
    blx r3
    movs r0, #0
    strb r0, [r8]

Lrecord_active:
    movs r0, #1
    strb r0, [r4, #{OFF_BG_ACTIVE}]
    strh r6, [r4, #{OFF_BG_LOG_IDX}]

    cmp r7, #{MAX_FAILED_BOOTS}
    blo Lbg_done

Lrollback:
    movs r0, #0
    str r0, [sp]
    {_mov32("r8", FLASH_WRITE_GUARD)}
    movs r0, #1
    strb r0, [r8]
    {_mov32("r0", BANK_B_CHECK_WORD_PHYS)}
    mov r1, sp
    movs r2, #4
    {_mov32("r3", SRAM_FLASH_WRITE_REMAP_SAFE)}
    blx r3
    movs r0, #0
    strb r0, [r8]

    movs r0, #0
    {_mov32("r3", ROM_PLATFORM_RESET)}
    blx r3
Lrb_spin:
    b Lrb_spin

Lbg_done:
    add sp, #8
    pop {{r4, r5, r6, r7, r8, pc}}
"""


def _e0_release_src() -> str:
    """Release an active E0 lease and restore stock lamp state cleanly.
    Safe to call when already inactive (no-op if e0_active == 0).
    """
    return f"""
    push {{r4, lr}}
    {_mov32("r4", PATCH_STATE_BASE)}
    ldrb r0, [r4, #{OFF_E0_ACTIVE}]
    cmp r0, #0
    beq Lrel_out
    movs r0, #0
    strb r0, [r4, #{OFF_E0_ACTIVE}]
    {_mov32("r1", MODE_PAUSE_FLAG)}
    strb r0, [r1]
    {_mov32("r1", PWM_WW_CURR)}
    strh r0, [r1]
    {_mov32("r1", PWM_WW_TGT)}
    strh r0, [r1]
    {_mov32("r1", PWM_CW_CURR)}
    strh r0, [r1]
    {_mov32("r1", PWM_CW_TGT)}
    strh r0, [r1]
    movs r0, #2
    movw r1, #20000
    movs r2, #0
    bl {PWM_UPDATE:#x}
    movs r0, #3
    movw r1, #20000
    movs r2, #0
    bl {PWM_UPDATE:#x}
    bl {LAMP_IS_ON:#x}
    cmp r0, #0
    beq Lrel_off
    bl {LAMP_RESTORE_ON:#x}
    b Lrel_out
Lrel_off:
    bl {LAMP_RESTORE_OFF:#x}
Lrel_out:
    pop {{r4, pc}}
"""


def _uart_rx_src(e0_release_addr: int, e3_reply_addr: int) -> str:
    """Hooked at 0x0100B400 (replaces 8 bytes, bypassing stock co_printf hex dump).

    Entry registers from 0x0100B3F8..0x0100B3FE:
      r0 = hdr[0..3], r3 = hdr[4..5], r4 = cmd, r5 = &hdr_copy (sp+0x200), sp = payload.
    Returns r0 = 1 if handled (skip stock table), r0 = 0 to continue to stock table 0x0100B436.
    Preserves r4..r11 and sp.
    """
    return f"""
    str r0, [r5]
    strh r3, [r5, #4]
    strb r4, [r5, #6]
    mov r0, sp
    push {{r4, r5, r6, r7, r8, r9, r10, r11, lr}}
    sub sp, #68
    mov r8, r0
    ldr r6, [r5, #2]
    {_mov32("r7", PATCH_STATE_BASE)}

    bl {MILLIS:#x}
    str r0, [r7, #{OFF_LAST_UART_MS}]

    cmp r4, #0xe3
    beq.w Lcmd_e3
    cmp r4, #0xe0
    beq.w Lcmd_e0
    cmp r4, #0xe2
    beq.w Lcmd_e2
    cmp r4, #0xe4
    beq.w Lcmd_e4

    cmp r4, #0x83
    beq Lmutating
    cmp r4, #0x86
    beq Lmutating
    cmp r4, #0x87
    beq Lmutating
    cmp r4, #0x88
    beq Lmutating
    cmp r4, #0x30
    beq Lmutating
    b Lret_stock

Lmutating:
    ldrb r0, [r7, #{OFF_E0_ACTIVE}]
    cmp r0, #0
    beq Lret_stock
    bl {e0_release_addr:#x}
Lret_stock:
    movs r0, #0
    add sp, #68
    pop {{r4, r5, r6, r7, r8, r9, r10, r11, pc}}

Lcmd_e3:
    movs r0, #0xe3
    {_mov32("r1", e3_reply_addr)}
    movs r2, #6
    movs r3, #1
    bl {UART_SEND:#x}
    b Lret_handled

Lcmd_e2:
    cmp r6, #1
    bhi Lret_handled
    bne Le2_reply
    ldrb r0, [r8]
    and r0, r0, #1
    ldrb r1, [r7, #{OFF_MIC_EN}]
    cmp r0, r1
    beq Le2_reply
    strb r0, [r7, #{OFF_MIC_EN}]
    movs r1, #0
    strb r1, [r7, #{OFF_MIC_SENT}]
    strb r1, [r7, #{OFF_MIC_FLUSH}]
    cmp r0, #0
    beq Le2_reply
    strb r1, [r7, #{OFF_MIC_BEAT}]
    strb r1, [r7, #{OFF_MIC_PEAK}]
    strb r1, [r7, #{OFF_MIC_LEVEL}]
    str r1, [r7, #{OFF_MIC_AVG}]
    str r1, [r7, #{OFF_MIC_LAST_MS}]
    movs r1, #1
    strb r1, [r7, #{OFF_MIC_FLUSH}]
    {_mov32("r2", MIC_RINGBUF_PTR)}
    ldr r2, [r2]
    cmp r2, #0
    bne Le2_reply
    bl {AUDIO_INIT:#x}
Le2_reply:
    ldrb r0, [r7, #{OFF_MIC_EN}]
    strb r0, [sp]
    movs r0, #{MIC_MAX_RATE}
    strb r0, [sp, #1]
    movs r0, #0xe2
    mov r1, sp
    movs r2, #2
    movs r3, #1
    bl {UART_SEND:#x}
    b Lret_handled

Lcmd_e4:
    cmp r6, #1
    bne Lret_handled
    ldrb r5, [r8]
    cmp r5, #{BAUD_MIN}
    blo Le4_bad
    cmp r5, #{BAUD_MAX}
    bhi Le4_bad
    strb r5, [sp]
    movs r0, #0xe4
    mov r1, sp
    movs r2, #1
    movs r3, #1
    bl {UART_SEND:#x}
    {_mov32("r0", UART0_BASE)}
    {_mov32("r3", ROM_UART_FINISH_TX)}
    blx r3
    {_mov32("r0", UART0_BASE)}
    mov r1, r5
    {_mov32("r3", ROM_UART_INIT)}
    blx r3
    cmp r5, #{BAUD_DEFAULT}
    it eq
    moveq r5, #0
    strb r5, [r7, #{OFF_BAUD_SWITCHED}]
    bl {MILLIS:#x}
    str r0, [r7, #{OFF_LAST_UART_MS}]
    b Lret_handled
Le4_bad:
    movs r0, #0xff
    strb r0, [sp]
    movs r0, #0xe4
    mov r1, sp
    movs r2, #1
    movs r3, #1
    bl {UART_SEND:#x}
    b Lret_handled

Lcmd_e0:
    movw r0, #{E0_PAYLOAD_LEN}
    cmp r6, r0
    bne.w Lret_handled
    ldrh r0, [r8, #0]
    strh r0, [r7, #{OFF_E0_SEQ}]
    ldrh r9, [r8, #2]
    cmp r9, #0
    bne Le0_have_lease
    bl {e0_release_addr:#x}
    b Lret_handled

Le0_have_lease:
    bl {LAMP_IS_ON:#x}
    cmp r0, #0
    beq.w Lret_handled
    movw r0, #{MAX_LEASE_MS}
    cmp r9, r0
    it hi
    movhi r9, r0

    ldrh r10, [r8, #4]
    ldrh r11, [r8, #6]
    movw r0, #{WHITE_CH_CAP}
    cmp r10, r0
    it hi
    movhi r10, r0
    cmp r11, r0
    it hi
    movhi r11, r0
    add r1, r10, r11
    movw r2, #{WHITE_SUM_CAP}
    cmp r1, r2
    bls Le0_w_ok
    mul r10, r10, r2
    udiv r10, r10, r1
    mul r11, r11, r2
    udiv r11, r11, r1
Le0_w_ok:

    add r4, r8, #8
    {_mov32("r5", RGB_TARGET_BUF)}
    movs r6, #0
    str r6, [sp, #64]
    movw r12, #{RGB_PIXEL_CAP}
Le0_pix_loop:
    ldrb r0, [r4, #0]
    ldrb r1, [r4, #1]
    ldrb r2, [r4, #2]
    adds r3, r0, r1
    adds r3, r3, r2
    cmp r3, r12
    bls Le0_pix_ok
    mul r0, r0, r12
    udiv r0, r0, r3
    mul r1, r1, r12
    udiv r1, r1, r3
    mul r2, r2, r12
    udiv r2, r2, r3
    adds r3, r0, r1
    adds r3, r3, r2
Le0_pix_ok:
    strb r0, [r5, #0]
    strb r1, [r5, #1]
    strb r2, [r5, #2]
    ldr r0, [sp, #64]
    adds r0, r0, r3
    str r0, [sp, #64]
    adds r4, #3
    adds r5, #3
    adds r6, #3
    cmp r6, #{RGB_BYTES}
    blo Le0_pix_loop

    ldr r0, [sp, #64]
    lsls r0, r0, #10
    movw r1, #{RGB_TOTAL_MAX}
    adds r0, r0, r1
    subs r0, r0, #1
    udiv r0, r0, r1
    add r1, r10, r11
    lsls r1, r1, #10
    movw r2, #{WHITE_SUM_CAP}
    adds r1, r1, r2
    subs r1, r1, #1
    udiv r1, r1, r2
    adds r6, r0, r1
    cmp r6, #{PSU_CAP_UNITS}
    bls Le0_psu_ok

    lsls r10, r10, #10
    udiv r10, r10, r6
    lsls r11, r11, #10
    udiv r11, r11, r6
    {_mov32("r5", RGB_TARGET_BUF)}
    movs r4, #0
Le0_scale_loop:
    ldrb r0, [r5, r4]
    lsls r0, r0, #10
    udiv r0, r0, r6
    strb r0, [r5, r4]
    adds r4, #1
    cmp r4, #{RGB_BYTES}
    blo Le0_scale_loop
Le0_psu_ok:
    {_mov32("r4", WS2812_BUSY_FLAG)}
    ldrb r0, [r4]
    cmp r0, #0
    beq Le0_spi_ready
    bl {MILLIS:#x}
    mov r5, r0
Le0_spi_wait:
    ldrb r0, [r4]
    cmp r0, #0
    beq Le0_spi_ready
    bl {MILLIS:#x}
    subs r0, r0, r5
    cmp r0, #{WS2812_BUSY_TIMEOUT_MS}
    bls Le0_spi_wait
    b Le0_skip_spi

Le0_spi_ready:
    {_mov32("r4", RGB_TARGET_BUF)}
    {_mov32("r5", RGB_SMOOTH_BUF)}
    {_mov32("r6", WS2812_GRB_BUF)}
    movs r3, #0
Le0_out_loop:
    ldrb r0, [r4, #0]
    ldrb r1, [r4, #1]
    ldrb r2, [r4, #2]
    strb r0, [r5, #0]
    strb r1, [r5, #1]
    strb r2, [r5, #2]
    strb r1, [r6, #0]
    strb r0, [r6, #1]
    strb r2, [r6, #2]
    adds r4, #3
    adds r5, #3
    adds r6, #3
    adds r3, #3
    cmp r3, #{RGB_BYTES}
    blo Le0_out_loop

    {_mov32("r0", WS2812_IDX_REG)}
    movs r1, #0
    strh r1, [r0]
    {_mov32("r0", WS2812_BUSY_FLAG)}
    movs r1, #1
    strb r1, [r0]
    movs r0, #2
    bl {SSP_ENABLE_INT:#x}
    movs r0, #0
    movs r1, #0
Le0_z64:
    str r0, [sp, r1]
    adds r1, #4
    cmp r1, #64
    blo Le0_z64
    mov r0, sp
    movs r1, #64
    bl {SSP_PUT_FIFO:#x}
    movs r0, #5
    bl {NVIC_ENABLE_IRQ:#x}
    movs r0, #5
    movs r1, #2
    bl {NVIC_SET_PRIORITY:#x}
Le0_skip_spi:

    {_mov32("r0", PWM_WW_CURR)}
    strh r10, [r0]
    {_mov32("r0", PWM_WW_TGT)}
    strh r10, [r0]
    {_mov32("r0", PWM_CW_CURR)}
    strh r11, [r0]
    {_mov32("r0", PWM_CW_TGT)}
    strh r11, [r0]

    movs r0, #2
    movw r1, #20000
    mov r2, r10
    bl {PWM_UPDATE:#x}
    movs r0, #3
    movw r1, #20000
    mov r2, r11
    bl {PWM_UPDATE:#x}

    {_mov32("r0", MODE_PAUSE_FLAG)}
    movs r1, #1
    strb r1, [r0]
    bl {MILLIS:#x}
    add r0, r0, r9
    str r0, [r7, #{OFF_E0_DEADLINE}]
    movs r0, #1
    strb r0, [r7, #{OFF_E0_ACTIVE}]

Lret_handled:
    movs r0, #1
    add sp, #68
    pop {{r4, r5, r6, r7, r8, r9, r10, r11, pc}}
"""


def _main_tick_src(e0_release_addr: int) -> str:
    """Hooked at 0x01001F52 inside lamp_main_tick (replaces sole `bl 0x0100E2E0`).

    1. BootGuard confirm: when bg_active && !bg_confirmed && millis() >= 60000,
       bit-clears 0xFE -> 0xFC at 0x73000 + bg_log_idx (and erases 0x73000 if < 16 free bytes).
    2. E4 baud auto-revert: when baud_switched != 0 && (millis() - last_uart_ms) >= 2000,
       flushes UART0 and reverts to 115200 (idx 8).
    3. E0 lease expiry: when e0_active && (int32_t)(millis() - deadline) >= 0,
       calls e0_release() to restore stock lamp state.
    4. E1 microphone reports: when mic_en != 0, if mic_flush != 0 flushes up to 4x128 stale
       PCM samples from 0x2000524C and clears mic_flush without emitting E1; otherwise drains
       up to 4x128 = 512 PCM samples/tick via 0x01019024 / 0x01018FF0, computes level/beat/peak
       across all drained samples, and emits E1 [level, beat, peak] at <= 10 Hz (>= 100 ms).
    5. Calls stock 0x0100E2E0() iff e0_active == 0.
    """
    return f"""
    push {{r4, r5, r6, r7, r8, lr}}
    sub sp, #264
    {_mov32("r4", PATCH_STATE_BASE)}

    ldrb r0, [r4, #{OFF_BG_ACTIVE}]
    cmp r0, #0
    beq Ltick_baud
    ldrb r0, [r4, #{OFF_BG_CONFIRMED}]
    cmp r0, #0
    bne Ltick_baud
    bl {MILLIS:#x}
    movw r1, #{BOOT_CONFIRM_MS}
    cmp r0, r1
    blo Ltick_baud

    movs r0, #1
    strb r0, [r4, #{OFF_BG_CONFIRMED}]
    ldrh r5, [r4, #{OFF_BG_LOG_IDX}]
    movs r0, #0xfc
    strb r0, [sp]
    {_mov32("r6", FLASH_WRITE_GUARD)}
    movs r0, #1
    strb r0, [r6]
    {_mov32("r0", BOOTGUARD_LOG_PHYS)}
    adds r0, r0, r5
    mov r1, sp
    movs r2, #1
    {_mov32("r3", SRAM_FLASH_WRITE_REMAP_SAFE)}
    blx r3
    movw r0, #{LOG_ERASE_THRESHOLD}
    cmp r5, r0
    blo Lbg_conf_done
    {_mov32("r0", BOOTGUARD_LOG_PHYS)}
    mov.w r1, #{BOOTGUARD_LOG_SIZE}
    {_mov32("r3", SRAM_FLASH_ERASE)}
    blx r3
Lbg_conf_done:
    movs r0, #0
    strb r0, [r6]

Ltick_baud:
    ldrb r0, [r4, #{OFF_BAUD_SWITCHED}]
    cmp r0, #0
    beq Ltick_e0
    bl {MILLIS:#x}
    ldr r1, [r4, #{OFF_LAST_UART_MS}]
    subs r0, r0, r1
    movw r1, #{BAUD_TIMEOUT_MS}
    cmp r0, r1
    blo Ltick_e0
    {_mov32("r0", UART0_BASE)}
    {_mov32("r3", ROM_UART_FINISH_TX)}
    blx r3
    {_mov32("r0", UART0_BASE)}
    movs r1, #{BAUD_DEFAULT}
    {_mov32("r3", ROM_UART_INIT)}
    blx r3
    movs r0, #0
    strb r0, [r4, #{OFF_BAUD_SWITCHED}]

Ltick_e0:
    ldrb r0, [r4, #{OFF_E0_ACTIVE}]
    cmp r0, #0
    beq Ltick_mic
    bl {MILLIS:#x}
    ldr r1, [r4, #{OFF_E0_DEADLINE}]
    subs r0, r0, r1
    bmi Ltick_mic
    bl {e0_release_addr:#x}

Ltick_mic:
    ldrb r0, [r4, #{OFF_MIC_EN}]
    cmp r0, #0
    beq.w Ltick_stock
    {_mov32("r0", MIC_RINGBUF_PTR)}
    ldr r0, [r0]
    cmp r0, #0
    beq.w Ltick_stock
    ldrb r0, [r4, #{OFF_MIC_FLUSH}]
    cmp r0, #0
    beq Lmic_active

    movs r5, #0
Lmic_flush_loop:
    bl {MIC_SAMPLE_COUNT:#x}
    cmp r0, #0
    ble Lmic_flush_done
    cmp r0, #{MIC_MAX_DRAIN_SAMPLES}
    it hi
    movhi r0, #{MIC_MAX_DRAIN_SAMPLES}
    mov r1, r0
    add r0, sp, #8
    bl {MIC_DRAIN:#x}
    cmp r0, #0
    bne Lmic_flush_done
    adds r5, #1
    cmp r5, #{MIC_MAX_DRAIN_BATCHES}
    blo Lmic_flush_loop
Lmic_flush_done:
    movs r0, #0
    strb r0, [r4, #{OFF_MIC_FLUSH}]
    b.w Ltick_stock

Lmic_active:
    movs r5, #0
    movs r7, #0
    movs r8, #0
Lmic_drain_loop:
    bl {MIC_SAMPLE_COUNT:#x}
    cmp r0, #0
    ble Lmic_drain_done
    cmp r0, #{MIC_MAX_DRAIN_SAMPLES}
    it hi
    movhi r0, #{MIC_MAX_DRAIN_SAMPLES}
    mov r6, r0
    add r0, sp, #8
    mov r1, r6
    bl {MIC_DRAIN:#x}
    cmp r0, #0
    bne Lmic_drain_done

    add r1, sp, #8
    movs r2, #0
Lmic_sum:
    ldrsh r0, [r1], #2
    cmp r0, #0
    it lt
    rsblt r0, r0, #0
    add r7, r7, r0
    adds r2, #1
    cmp r2, r6
    blo Lmic_sum

    add r8, r8, r6
    adds r5, #1
    cmp r5, #{MIC_MAX_DRAIN_BATCHES}
    blo Lmic_drain_loop

Lmic_drain_done:
    cmp r8, #0
    beq.w Ltick_stock
    udiv r0, r7, r8
    lsrs r0, r0, #{MIC_LEVEL_SHIFT}
    cmp r0, #255
    it hi
    movhi r0, #255
    strb r0, [r4, #{OFF_MIC_LEVEL}]

    ldrb r1, [r4, #{OFF_MIC_PEAK}]
    cmp r0, r1
    it hi
    strbhi r0, [r4, #{OFF_MIC_PEAK}]

    ldr r2, [r4, #{OFF_MIC_AVG}]
    cmp r2, #0
    bne Lmic_chk_beat
    lsls r2, r0, #4
    b Lmic_upd_avg
Lmic_chk_beat:
    cmp r0, #20
    blo Lmic_upd_avg
    lsls r1, r0, #4
    lsrs r3, r2, #1
    adds r3, r2, r3
    cmp r1, r3
    bls Lmic_upd_avg
    movs r1, #1
    strb r1, [r4, #{OFF_MIC_BEAT}]
Lmic_upd_avg:
    lsrs r3, r2, #4
    subs r2, r2, r3
    adds r2, r2, r0
    str r2, [r4, #{OFF_MIC_AVG}]

    bl {MILLIS:#x}
    ldrb r1, [r4, #{OFF_MIC_SENT}]
    cmp r1, #0
    beq Lmic_send
    ldr r1, [r4, #{OFF_MIC_LAST_MS}]
    subs r2, r0, r1
    cmp r2, #{MIC_MIN_INTERVAL_MS}
    blo Ltick_stock
Lmic_send:
    movs r1, #1
    strb r1, [r4, #{OFF_MIC_SENT}]
    str r0, [r4, #{OFF_MIC_LAST_MS}]
    ldrb r0, [r4, #{OFF_MIC_LEVEL}]
    strb r0, [sp, #0]
    ldrb r0, [r4, #{OFF_MIC_BEAT}]
    strb r0, [sp, #1]
    ldrb r0, [r4, #{OFF_MIC_PEAK}]
    strb r0, [sp, #2]
    movs r0, #0
    strb r0, [r4, #{OFF_MIC_BEAT}]
    strb r0, [r4, #{OFF_MIC_PEAK}]
    movs r0, #0xe1
    mov r1, sp
    movs r2, #3
    movs r3, #1
    bl {UART_SEND:#x}

Ltick_stock:
    ldrb r0, [r4, #{OFF_E0_ACTIVE}]
    cmp r0, #0
    bne Ltick_ret
    bl {HOOK_MAIN_TICK_TARGET:#x}
Ltick_ret:
    movs r0, #0
    add sp, #264
    pop {{r4, r5, r6, r7, r8, pc}}
"""


def _rf_poll_src(e0_release_addr: int) -> str:
    """Hooked at 0x0100FC0E (replaces `bl 0x0100FA70`).
    Emits E5 [key] on valid RF remote key press, releases active E0 lease so physical
    remote buttons take effect immediately, and returns the key to stock handler.
    """
    return f"""
    push {{r4, lr}}
    sub sp, #8
    bl {HOOK_RF_POLL_TARGET:#x}
    mov r4, r0
    cmp r4, #0
    beq Lrf_out
    bl {e0_release_addr:#x}
    strb r4, [sp]
    movs r0, #0xe5
    mov r1, sp
    movs r2, #1
    movs r3, #1
    bl {UART_SEND:#x}
Lrf_out:
    mov r0, r4
    add sp, #8
    pop {{r4, pc}}
"""


def build_patch(base: int) -> tuple[bytes, dict[str, int]]:
    """Assemble all H6072 BootGuard + Patch 2 routines starting at flash XIP address `base`.

    Returns (blob, {name: address}) where code addresses include the Thumb bit (| 1).
    """
    e3_reply = bytes([
        PROTO_VERSION,
        PATCH_ID,
        CAPS,
        MAX_LEASE_MS & 0xFF,
        MAX_LEASE_MS >> 8,
        NUM_PIXELS,
    ])

    def layout(addrs: dict[str, int]) -> tuple[bytes, dict[str, int]]:
        parts: list[bytes] = []
        cursor = base
        out: dict[str, int] = {}

        def place(name: str, builder) -> None:
            nonlocal cursor
            out[name] = cursor | 1
            blob = builder(cursor)
            blob += b"\x00" * (-len(blob) % 4)
            parts.append(blob)
            cursor += len(blob)

        place("fault_handler", lambda at: _assemble(_fault_handler_src(), at))
        place("e0_release", lambda at: _assemble(_e0_release_src(), at))
        place("boot_guard", lambda at: _assemble(_boot_guard_src(addrs["fault_handler"]), at))
        place("uart_rx", lambda at: _assemble(
            _uart_rx_src(addrs["e0_release"] & ~1, addrs["e3_reply"]), at))
        place("main_tick", lambda at: _assemble(_main_tick_src(addrs["e0_release"] & ~1), at))
        place("rf_poll", lambda at: _assemble(_rf_poll_src(addrs["e0_release"] & ~1), at))
        out["e3_reply"] = cursor
        parts.append(e3_reply + b"\x00" * (-len(e3_reply) % 4))
        return b"".join(parts), out

    placeholder = {
        k: base | 1
        for k in ("fault_handler", "e0_release", "boot_guard", "uart_rx", "main_tick", "rf_poll", "e3_reply")
    }
    _, addrs = layout(placeholder)
    code, addrs2 = layout(addrs)
    # One extra pass in case any Thumb branch width changed between pass 1 and pass 2
    if addrs2 != addrs:
        code, addrs3 = layout(addrs2)
        assert addrs3 == addrs2, "patch layout did not converge"
        addrs2 = addrs3
    return code, addrs2


def _uart_rx_hook_bytes(uart_rx_target: int) -> bytes:
    """8-byte replacement at 0x0100B400: bl uart_rx; cbz r0, 0x0100B436; b.n 0x0100B3C6."""
    part1 = _encode_bl(HOOK_UART_RX, uart_rx_target & ~1)
    part2 = _assemble(f"cbz r0, {UART_RX_STOCK_DISPATCH:#x}", HOOK_UART_RX + 4)
    part3 = _assemble(f"b.n {UART_RX_DONE:#x}", HOOK_UART_RX + 6)
    blob = part1 + part2 + part3
    assert len(blob) == 8, f"unexpected UART RX hook size {len(blob)}"
    return blob


ALLOWED_MODIFIED_RANGES: tuple[tuple[int, int], ...] = (
    (HOOK_USER_ENTRY - IMAGE_BASE, 4),
    (HOOK_UART_RX - IMAGE_BASE, 8),
    (HOOK_MAIN_TICK - IMAGE_BASE, 4),
    (HOOK_BRIGHTNESS_FLOOR - IMAGE_BASE, 2),
    (HOOK_RF_POLL - IMAGE_BASE, 4),
)


def patch_image(stock: bytes) -> tuple[bytes, dict[str, int]]:
    """Patch stock H6072 SW 2.04.10 image and return (patched_bytes, routine_addresses)."""
    if len(stock) != STOCK_SIZE:
        raise ValueError(f"unexpected image size {len(stock):#x}, expected {STOCK_SIZE:#x}")
    if struct.unpack_from("<I", stock, CHECK_WORD_OFFSET)[0] != CHECK_WORD:
        raise ValueError("header check word 0x51525251 not found at 0x58")
    if struct.unpack_from("<I", stock, 0)[0] != STOCK_CRC or govee_crc(stock[HEADER_SIZE:]) != STOCK_CRC:
        raise ValueError("not the stock H6072 HW3.02.00_SW2.04.10 image (checksum mismatch)")

    def _expect(addr: int, expected: bytes, label: str) -> None:
        off = addr - IMAGE_BASE
        got = stock[off:off + len(expected)]
        if got != expected:
            raise ValueError(f"{label} at {addr:#x}: got {got.hex()}, expected {expected.hex()}")

    _expect(HOOK_USER_ENTRY, _encode_bl(HOOK_USER_ENTRY, HOOK_USER_ENTRY_TARGET), "user_entry hook")
    _expect(HOOK_UART_RX, HOOK_UART_RX_STOCK_BYTES, "UART RX hook")
    _expect(HOOK_MAIN_TICK, _encode_bl(HOOK_MAIN_TICK, HOOK_MAIN_TICK_TARGET), "main tick hook")
    _expect(HOOK_BRIGHTNESS_FLOOR, HOOK_BRIGHTNESS_STOCK_BYTES, "brightness floor hook")
    _expect(HOOK_RF_POLL, _encode_bl(HOOK_RF_POLL, HOOK_RF_POLL_TARGET), "RF poll hook")

    base = IMAGE_BASE + len(stock)
    code, addrs = build_patch(base)
    out = bytearray(stock) + code
    if len(out) > MAX_PATCHED_SIZE:
        raise ValueError(
            f"patched image size {len(out):#x} exceeds BootGuard log boundary {MAX_PATCHED_SIZE:#x}"
        )

    def _write_at(addr: int, data: bytes) -> None:
        off = addr - IMAGE_BASE
        out[off:off + len(data)] = data

    _write_at(HOOK_USER_ENTRY, _encode_bl(HOOK_USER_ENTRY, addrs["boot_guard"] & ~1))
    _write_at(HOOK_UART_RX, _uart_rx_hook_bytes(addrs["uart_rx"]))
    _write_at(HOOK_MAIN_TICK, _encode_bl(HOOK_MAIN_TICK, addrs["main_tick"] & ~1))
    _write_at(HOOK_BRIGHTNESS_FLOOR, HOOK_BRIGHTNESS_PATCH_BYTES)
    _write_at(HOOK_RF_POLL, _encode_bl(HOOK_RF_POLL, addrs["rf_poll"] & ~1))

    struct.pack_into("<I", out, 0, govee_crc(bytes(out[HEADER_SIZE:])))
    return bytes(out), addrs


def check_image(patched: bytes, stock: bytes | None = None) -> list[str]:
    """Audit a patched H6072 image. Returns a list of problems (empty == OK)."""
    problems: list[str] = []
    if len(patched) <= HEADER_SIZE:
        return ["image smaller than header"]
    if len(patched) > MAX_PATCHED_SIZE:
        problems.append(
            f"patched image size {len(patched):#x} exceeds BootGuard log boundary {MAX_PATCHED_SIZE:#x}"
        )
    if struct.unpack_from("<I", patched, CHECK_WORD_OFFSET)[0] != CHECK_WORD:
        problems.append("header check word 0x51525251 at 0x58 is missing or modified")
    hdr_crc = struct.unpack_from("<I", patched, 0)[0]
    calc_crc = govee_crc(patched[HEADER_SIZE:])
    if hdr_crc != calc_crc:
        problems.append(f"checksum mismatch: header {hdr_crc:#010x} != computed {calc_crc:#010x}")

    if stock is not None:
        if len(stock) != STOCK_SIZE:
            problems.append(f"stock size {len(stock):#x} != expected {STOCK_SIZE:#x}")
        elif govee_crc(stock[HEADER_SIZE:]) != STOCK_CRC:
            problems.append("stock checksum mismatch")
        if patched[4:HEADER_SIZE] != stock[4:HEADER_SIZE]:
            problems.append("header bytes 0x04..0xFF changed")
        changed = [i for i in range(4, min(len(stock), len(patched))) if patched[i] != stock[i]]
        stray = [
            i for i in changed
            if not any(off <= i < off + ln for off, ln in ALLOWED_MODIFIED_RANGES)
        ]
        if stray:
            problems.append(
                f"{len(stray)} stray modified stock bytes outside allowed hook sites (first at {stray[0]:#x})"
            )
        if len(patched) <= len(stock):
            problems.append("no appended patch payload found")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("image", type=Path, help="stock image (to patch) or patched image (with --check)")
    ap.add_argument("-o", "--output", type=Path, help="where to write the patched image")
    ap.add_argument("--check", action="store_true", help="audit a patched image (CRC, bounds, header, byte diff)")
    ap.add_argument("--stock", type=Path, help="with --check: compare against stock image for exact byte audit")
    args = ap.parse_args(argv)

    data = args.image.read_bytes()
    if args.check:
        stock = args.stock.read_bytes() if args.stock else None
        problems = check_image(data, stock)
        if problems:
            print("\n".join(problems))
            return 1
        crc = struct.unpack_from("<I", data, 0)[0]
        print(
            f"OK: {len(data)} bytes ({len(data):#x} <= {MAX_PATCHED_SIZE:#x}), "
            f"govee_crc={crc:#010x}, check_word=0x51525251"
        )
        return 0

    if not args.output:
        ap.error("-o/--output is required when patching")
    patched, addrs = patch_image(data)
    args.output.write_bytes(patched)
    crc = struct.unpack_from("<I", patched, 0)[0]
    patch_len = len(patched) - len(data)
    headroom = MAX_PATCHED_SIZE - len(patched)
    print(
        f"wrote {args.output} ({len(patched)} bytes = {len(patched):#x}, "
        f"patch +{patch_len} B, {headroom} B free before BootGuard log 0x39000, "
        f"govee_crc={crc:#010x})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
