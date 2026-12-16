#!/usr/bin/env python3
"""Offline BootGuard + Patch 2 (v2) builder for the H60B0 Uplighter light controller (FR801xH).

    python tools/controller_patch.py STOCK_IMAGE -o PATCHED_IMAGE
    python tools/controller_patch.py PATCHED_IMAGE --check [--stock STOCK_IMAGE]

Target stock image:
    captures/h60b0-ble-ota-2026-12-14/GoveeHomeHard_H60B0_3.05.01_1.00.15
    (0x52A0C B = 338,444 B, govee_crc 0xE49531FE, XIP base 0x01000000, bank size 0x69000,
    BootGuard log sector 0x68000..0x68FFF = physical 0xD1000..0xD1FFF in Bank B).

What this patch does (100% offline; stock header 0x04..0xFF untouched):
1. BootGuard + PMU hardware watchdog + RAM fault catcher (hooked at 0x010307CA in user_entry(0),
   after scatter-load, BSS zero, and SCB->VTOR = 0x20000000 at 0x01030784..0x0103078A):
   - Zeroes the unused 24-byte static SRAM gap 0x200031A8..0x200031BF (between RAM code end
     0x200031A8 and .data start 0x200031C0) and sets default power_budget_pct = 100.
   - Runtime Bank B guard: checks *(u32*)0x50000018 == 0x69000 && *(u32*)0x50000014 == 0x01000000.
     When running from Bank A it performs ZERO flash writes and returns immediately.
   - Patches RAM fault vectors vec[2..6] (0x20000008..0x20000018) to reset cleanly via
     SCB->AIRCR = 0x05FA0004 + ROM platform_reset(0).
   - Arms PMU hardware watchdog in direct-reset mode: wdt_init(0, 15) + wdt_start().
   - Appends 0xFE to the first 0xFF byte of physical 0xD1000..0xD1FFF via SRAM
     flash_write_remap_safe(addr, len, buf) (0x20001C31, standard arg order) with
     [0x20004F50] = 1 restored immediately to 0.
   - Preserves trailing unconfirmed count across sector wrap; after 60 s healthy uptime in the
     20 ms tick, bit-clears 0xFE -> 0xFC (and erases 0xD1000 via flash_erase_safe once < 32 free
     bytes remain).
   - If trailing unconfirmed 0xFE count reaches 6: bit-clears Bank B check word 0x069058 -> 0,
     restores [0x20004F50] = 0, and calls ROM platform_reset(0) -> ROM boots untouched Bank A.
2. Patch 2 (v2) UART commands (stock framing: 55 01 len cmd payload sum):
   - E3 probe (any payload): replies 6 bytes [0x02, 0x04, 0x7F, 0xE8, 0x03, 0x08]
     (proto=2, patch_id=4, caps=0x7F [STREAM|MIC|GATE|BAUD|BTN|MOTOR|POWER_BUDGET],
     max_lease_ms=1000, num_pixels=8).
   - E0 35-byte full-hardware stream frame:
     [seq:u16LE, lease_ms:u16LE, ring_rgb[24], ripple_rgb[3], ripple_ww:u8, ripple_cw:u8,
     bottom_ww:u8, bottom_cw:u8].
     * Ensures LED rails PC5/PD5/PC7 are powered ON (0x0100E870) when lease_ms > 0.
     * Enforces strict <= 100% per-zone ceilings (ring pixel <= 150, ripple RGB <= 204,
       ripple ww+cw <= 255, ripple combined RGB+W <= 512 units, bottom ww+cw <= 255).
     * Enforces whole-lamp combined PSU budget w_ring + w_ripple_rgb + w_ripple_w + w_bottom
       <= budget (default 1024 = 100% factory 24 W 2-of-3 limit; scales up to 1536 = 150% only
       when explicitly raised via E7).
     * Gates all 5 stock renderer LED_SET call sites while active; zeroes temporary stream
       outputs and restores stock state on lease_ms == 0, timeout, physical button press, or
       mutating stock UART command (0x83/0x86/0x87/0x88/0x30).
   - E2 / E1 opt-in always-available hardware microphone:
     Default OFF after reset. E2 [1] registers consumer and starts the 8 kHz mic codec
     (0x0100832C -> audio_manager_start_mic 0x01007B68) if not already running, pushing
     E1 [level, beat, peak] at <= 10 Hz in ANY lighting mode. E2 [0] stops E1 reports (and stops
     the mic via 0x0100836C if we started it and no stock consumer remains).
   - E4 dynamic UART0 baud switch (idx 8..11 = 115200..921600):
     ACKs on old baud, flushes via ROM 0x1C670, switches via ROM uart_init(0x50050000, idx)
     (0x1C6D8), auto-reverts to 115200 after 2,000 ms without a valid UART frame.
   - E5 physical button gesture push (PB1 / PB5):
     Registered via 0x01006230; emits E5 [btn_id, event_type] and releases any active E0 lease.
   - E6 ripple motor control ([mode, freq_hz, osc_period_s] or empty query):
     mode 0 = stock (restores f_min=50, f_max=150), mode 1 = forward (dir=0), mode 2 = reverse
     (dir=1), mode 3 = pendulum auto-oscillate every osc_period_s (3..60 s, default 6 s), freq_hz
     0 (stop) or 15..180 Hz via stock motor_set + 150 ms safe-reversal pause. Resets to mode 0 on
     power-off (0x86 [0]) or reboot.
   - E7 opt-in combined 3-zone power budget ([budget_pct:u8] or empty query):
     Default 100 (1024 units = factory 24 W) on every boot; accepts 100..150 (up to 1536 units),
     rejects out-of-range values cleanly without mutating, while per-zone ceilings NEVER exceed 100%.
3. True 2% night-light brightness floors:
   - Lowers SDK (0x01002D30: 6% -> 2%), DIY (0x0101E04A/0x0101E062: 35% -> 2%),
     scene 0x17 (0x010232D8..0x010232F2: 40%/4% -> 2%), and scene 0x18
     (0x010234AC..0x010234B8: 10% -> 2%), preserving bri == 0 -> 0 and bri == 100 -> 100.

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
STOCK_SIZE = 0x52A0C
STOCK_CRC = 0xE49531FE
BANK_SIZE = 0x69000
BOOTGUARD_LOG_OFFSET = 0x68000             # last 4 KiB sector inside Bank B
BOOTGUARD_LOG_XIP = IMAGE_BASE + BOOTGUARD_LOG_OFFSET
BOOTGUARD_LOG_PHYS = 0xD1000               # physical address in Bank B (0x69000 + 0x68000)
BOOTGUARD_LOG_SIZE = 0x1000
MAX_PATCHED_SIZE = BOOTGUARD_LOG_OFFSET    # patched image must end strictly <= 0x68000
HEADER_SIZE = 0x100
CHECK_WORD_OFFSET = 0x58
CHECK_WORD = 0x51525251
BANK_B_CHECK_WORD_PHYS = 0x69058

# ------------------------------------------------------------------ BootGuard & protocol constants
MAX_FAILED_BOOTS = 6
BOOT_CONFIRM_MS = 60_000                   # 60 s healthy uptime before confirming boot
LOG_ERASE_THRESHOLD = BOOTGUARD_LOG_SIZE - 32

PROTO_VERSION = 2
PATCH_ID = 4                               # H60B0 BootGuard + Patch 2 (v2)
PATCH_CAP_STREAM = 0x01
PATCH_CAP_MIC = 0x02
PATCH_CAP_EFFECT_GATE = 0x04
PATCH_CAP_BAUD_SWITCH = 0x08
PATCH_CAP_BUTTON_PUSH = 0x10
PATCH_CAP_MOTOR_CTRL = 0x20
PATCH_CAP_POWER_BUDGET = 0x40
CAPS = (
    PATCH_CAP_STREAM
    | PATCH_CAP_MIC
    | PATCH_CAP_EFFECT_GATE
    | PATCH_CAP_BAUD_SWITCH
    | PATCH_CAP_BUTTON_PUSH
    | PATCH_CAP_MOTOR_CTRL
    | PATCH_CAP_POWER_BUDGET
)                                          # 0x7F
MAX_LEASE_MS = 1000
NUM_PIXELS = 8
E0_PAYLOAD_LEN = 35                        # 2+2+24+3+1+1+1+1

RING_PIXEL_CAP = 150                       # stock Board[1] ch[0] limiter
RING_TOTAL_MAX = NUM_PIXELS * RING_PIXEL_CAP  # 1200
RIPPLE_RGB_CAP = 204                       # stock Board[1] ch[1] limiter (0xCC)
WHITE_PAIR_CAP = 255
ZONE_UNIT_MAX = 512                        # 100% of one zone
PSU_BASE_UNITS = 1024                      # 100% = factory 24 W (any 2 of 3 zones at 100%)
POWER_BUDGET_MIN_PCT = 100
POWER_BUDGET_MAX_PCT = 150

MIC_MAX_RATE = 10                          # E1 reports per second
MIC_MIN_INTERVAL_MS = 100
MIC_LEVEL_SHIFT = 5                        # E1 level = analysis level >> 5, capped at 255
# Default mic analysis config (3 words: mode=0 I2S mic, spectrum+beat flags=3, thresholds 100/100)
MIC_CFG_W0 = 0x00200000
MIC_CFG_W1 = 0x00646403
MIC_CFG_W2 = 0x00000000

BAUD_DEFAULT = 8                           # 115200
BAUD_MIN = 8
BAUD_MAX = 11                              # 921600
BAUD_TIMEOUT_MS = 2000

MOTOR_FREQ_MIN = 15
MOTOR_FREQ_MAX = 180
MOTOR_STOCK_FMIN = 50
MOTOR_STOCK_FMAX = 150
MOTOR_PERIOD_MIN = 3
MOTOR_PERIOD_MAX = 60
MOTOR_PERIOD_DEFAULT = 6

# ------------------------------------------------------------------ verified H60B0 stock hook sites
HOOK_USER_ENTRY = 0x010307CA               # 4 B: bl 0x0102F714 at end of user_entry(0)
HOOK_USER_ENTRY_TARGET = 0x0102F714

HOOK_SITE = 0x0102D3CE                     # 4 B: bl register_uart_callback(0x0102D7C5, 0)
HOOK_STOCK_TARGET = 0x0100576C

# All 5 stock renderer calls to LED_SET (verified via find_bl_sites)
GATE_SITES = (0x01027324, 0x010275E2, 0x01027B72, 0x01027D80, 0x01027F7C)

# Brightness floor sites (SDK 6%->2%, DIY 35%->2%, Scene 0x17 40%/4%->2%, Scene 0x18 10%->2%)
HOOK_SDK_BRI = 0x01002D30                  # 4 B: ldrb.w r2, [fp, #1] -> mov.w r2, #2
HOOK_SDK_BRI_STOCK = bytes.fromhex("9bf80120")
HOOK_SDK_BRI_PATCH = bytes.fromhex("4ff00202")

HOOK_DIY_BRI_MUL = 0x0101E04A              # 4 B: add.w r2, r2, r2, lsl #6 -> bl diy_bri_scale
HOOK_DIY_BRI_MUL_STOCK = bytes.fromhex("02eb8212")
HOOK_DIY_BRI_ADD = 0x0101E062              # 2 B: adds r2, #0x23 -> adds r2, #0
HOOK_DIY_BRI_ADD_STOCK = bytes.fromhex("2332")
HOOK_DIY_BRI_ADD_PATCH = bytes.fromhex("0032")

# Scene 0x17 (0x010232A8) and Scene 0x18 (0x01023480) 2-byte constant patches
BRIGHTNESS_CONST_PATCHES: tuple[tuple[int, bytes, bytes, str], ...] = (
    (HOOK_SDK_BRI, HOOK_SDK_BRI_STOCK, HOOK_SDK_BRI_PATCH, "SDK 6%->2% floor"),
    (HOOK_DIY_BRI_ADD, HOOK_DIY_BRI_ADD_STOCK, HOOK_DIY_BRI_ADD_PATCH, "DIY +35->+0 floor"),
    (0x010232D8, bytes.fromhex("3c23"), bytes.fromhex("6223"), "scene 0x17 primary scale 60->98"),
    (0x010232DE, bytes.fromhex("6333"), bytes.fromhex("0033"), "scene 0x17 primary round +99->+0"),
    (0x010232E4, bytes.fromhex("2833"), bytes.fromhex("0233"), "scene 0x17 primary floor 40->2"),
    (0x010232E8, bytes.fromhex("6023"), bytes.fromhex("6223"), "scene 0x17 secondary scale 96->98"),
    (0x010232EC, bytes.fromhex("6337"), bytes.fromhex("0037"), "scene 0x17 secondary round +99->+0"),
    (0x010232F2, bytes.fromhex("0437"), bytes.fromhex("0237"), "scene 0x17 secondary floor 4->2"),
    (0x010234AC, bytes.fromhex("5a23"), bytes.fromhex("6223"), "scene 0x18 scale 90->98"),
    (0x010234B2, bytes.fromhex("6336"), bytes.fromhex("0036"), "scene 0x18 round +99->+0"),
    (0x010234B8, bytes.fromhex("0a36"), bytes.fromhex("0236"), "scene 0x18 floor 10->2"),
)

# ------------------------------------------------------------------ verified firmware / SRAM / ROM symbols
REGISTER_UART_CB = 0x0100576C              # (func, ctx)
BUTTON_REGISTER_CB = 0x01006230            # (func, ctx)
LOOP_TASK_REGISTER = 0x01008814            # (func, period_ms, arg)
MALLOC = 0x010013C4
MEMSET = 0x010013AC
MEMCPY = 0x010013A4
NOW_MS = 0x010013F4                        # () -> u32 ms
LED_SET = 0x01002C58                       # (items, count, duration, callback, context)
LED_RAIL_ON = 0x0100E870                   # () -> PC5/PD5/PC7 HIGH
LED_RAIL_OFF = 0x0100E894                  # () -> PC5/PD5/PC7 LOW
MOTOR_RAIL = 0x0100E8B8                    # (on: 0|1) -> PC0
MOTOR_SET = 0x0102E07C                     # (id=0, dir, speed_pct)
MOTOR_TICK_ONE = 0x0102DF30                # (motor_rt*)
POST_STATE_CHANGED = 0x010288E0            # (5, 0x2c)
UART_SEND = 0x0102D570                     # (cmd, payload, len)
AUDIO_REGISTER = 0x01008284                # (func, ctx) -> 0 on success
AUDIO_UNREGISTER = 0x01008300              # (func)
AUDIO_ANALYSIS_START = 0x0100832C          # (cfg0, cfg1, cfg2) -> calls audio_manager_start_mic
AUDIO_ANALYSIS_STOP = 0x0100836C           # () -> calls audio_manager_stop_mic
WDT_INIT = 0x0102FC98                      # (irq_en, seconds)
WDT_START = 0x0102FD18                     # ()
WDT_STOP = 0x0102FD3C                      # ()

# SRAM flash helpers (Thumb bit set for blx)
# VERIFIED via Capstone at 0x20001C30: STANDARD arg order (r0=addr, r1=len, r2=buf)!
SRAM_FLASH_WRITE_REMAP_SAFE = 0x20001C31   # (addr, len, buf)
SRAM_FLASH_ERASE_SAFE = 0x20001D19         # (addr, len)

# ROM functions (Thumb bit set for blx)
ROM_PLATFORM_RESET = 0x000195D1            # (reason)
ROM_UART_FINISH_TX = 0x0001C671            # (uart_base)
ROM_UART_INIT = 0x0001C6D9                 # (uart_base, baud_idx)

# Hardware & SRAM globals
SYSCTRL_BASE = 0x50000000                  # +0x14 remap_base, +0x18 remap_size, +0x1C remap_target
UART0_BASE = 0x50050000
SCB_AIRCR = 0xE000ED0C
SCB_AIRCR_SYSRESETREQ = 0x05FA0004
RAM_VECTORS_FAULT = 0x20000008             # vec[2..6]: NMI, HardFault, MemManage, BusFault, UsageFault

FLASH_WRITE_GUARD = 0x20004F50             # u8: must be 1 to write/erase < 0xD2000
STATE_DIRTY_FLAG = 0x20004EA8              # u8: set to 1 after POST_STATE_CHANGED
LAMP_POWER_FLAG = 0x20004609               # u8: bit 0 = lamp ON/OFF (verified via 0x0100B8E0 / 0x0100B824)
LED_BUSY_FLAG = 0x20003AFA                 # u8: 1 while SSP0 LED shift is in flight (cleared by 0x01001F9E)
LED_BUSY_TIMEOUT_MS = 5                    # bounded wait before LED_SET (~0.34 ms nominal shift)
LED_BUSY_MAX_ITERS = 16384                 # hard loop-count guard for wait_led_idle
NOW_MS_MOD = 0x05000000                    # 28-bit rwip_time_get half-slot wrap: (0x10000000 * 5) >> 4
CUR_FRAME_DATA_PTR = 0x20003D1C            # CUR_FRAME[0].len at 0x20003D0C + 0x10 (non-zero when LED awake)
AUDIO_RUNNING = 0x2000454A                 # u8: 1 when audio analysis / mic running
AUDIO_CONSUMER_HEAD = 0x2000454C           # u32: head of stock audio consumer list
LOOP_TASK_LIST = 0x20004564                # head of loop task list
MOTOR_CFG_TEMPLATE = 0x200032EC            # static motor config (+0x0C f_min, +0x10 f_max)
MOTOR_MGR = 0x20004F10                     # {u8 init, u8 count, u16 pad, motor_rt* array (+4)}
MOTOR_STOP_FLAG = 0x20004F18               # u8: 1 drops PC0 when motor finishes stopping

# Provably unused 24-byte static SRAM alignment gap between RAM code end (0x200031A8) and .data (0x200031C0)
BG_STATE_BASE = 0x200031A8
BG_STATE_SIZE = 24
BG_OFF_ACTIVE = 0x00                       # u8: 1 if Bank B active & BootGuard armed
BG_OFF_CONFIRMED = 0x01                    # u8: 1 after 60 s confirm bit-clear
BG_OFF_LOG_IDX = 0x02                      # u16: offset in 0xD1000..0xD1FFF of this boot's byte
BG_OFF_FAIL_CNT = 0x04                     # u8: trailing unconfirmed count recorded at boot
BG_OFF_E0_ACTIVE = 0x05                    # u8: 1 while E0 lease active (read O(1) by gate)
BG_OFF_BAUD_SW = 0x06                      # u8: 0 = default 115200, else 9..11
BG_OFF_POWER_PCT = 0x07                    # u8: 100..150 (default 100)
BG_OFF_LAST_UART_MS = 0x08                 # u32: NOW_MS() of last UART RX while baud switched
BG_OFF_STATE_PTR = 0x0C                    # u32: pointer to malloc'd runtime patch state
BG_OFF_MOTOR_MODE = 0x10                   # u8: 0=stock, 1=fwd, 2=rev, 3=pendulum
BG_OFF_MOTOR_FREQ = 0x11                   # u8: 0 or 15..180 Hz
BG_OFF_MOTOR_PERIOD = 0x12                 # u8: 3..60 s
BG_OFF_MOTOR_DIR = 0x13                    # u8: 0 or 1
BG_OFF_MOTOR_FLIP_MS = 0x14                # u32: NOW_MS() of last pendulum flip

# Dynamic runtime state block (allocated once in init via MALLOC; passed as cb/tick/btn ctx)
# White PWM gain mapping (verified via Board[1] 0x0104DD30 + mixer):
#   OUT_RIPPLE: gain 0xE = PB6 (PWM2, CW), gain 0xF = PB7 (PWM3, WW)
#   OUT_BOTTOM: gain 0xE = PD0 (PWM0, CW), gain 0xF = PD1 (PWM1, WW)
OFF_ACTIVE = 0x00
OFF_MIC_STARTED = 0x01
OFF_SEQ = 0x02
OFF_START_MS = 0x04                        # u32: NOW_MS() when E0 lease started (mod 0x05000000)
OFF_LEASE_MS = 0x08                        # u16: E0 lease duration in ms (1..1000)
OFF_ITEMS = 0x0C
ITEM_STRIDE = 0x18
OFF_RING = 0x58
OFF_RIPPLE = 0x70
OFF_BOTTOM = 0x74
OFF_MIC_EN = 0x78
OFF_BEAT = 0x79
OFF_PEAK = 0x7A
OFF_LEVEL = 0x7B
OFF_LAST_SEND = 0x7C
STATE_SIZE = 0x88
ITEM_RING, ITEM_RIPPLE, ITEM_BOTTOM = (OFF_ITEMS + ITEM_STRIDE * i for i in range(3))

ALLOWED_MODIFIED_RANGES: tuple[tuple[int, int], ...] = (
    (HOOK_USER_ENTRY - IMAGE_BASE, 4),
    (HOOK_SITE - IMAGE_BASE, 4),
    *((g - IMAGE_BASE, 4) for g in GATE_SITES),
    (HOOK_DIY_BRI_MUL - IMAGE_BASE, 4),
    *((addr - IMAGE_BASE, len(stock)) for addr, stock, _, _ in BRIGHTNESS_CONST_PATCHES),
)


def _mov32(reg: str, val: int) -> str:
    return f"movw {reg}, #{val & 0xFFFF:#x}\n    movt {reg}, #{(val >> 16) & 0xFFFF:#x}"


_BL_IMM_RE = re.compile(r"^\s*bl\s+(0x[0-9a-fA-F]+)\s*$")
_BW_IMM_RE = re.compile(r"^\s*b\.w\s+(0x[0-9a-fA-F]+)\s*$")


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


def _encode_bw(site: int, target: int) -> bytes:
    """Exact Thumb-2 32-bit unconditional `b.w target` encoding at `site`."""
    off = target - (site + 4)
    if not (-(1 << 24) <= off < (1 << 24)) or (off & 1) != 0:
        raise ValueError(f"b.w out of range or misaligned: {site:#x} -> {target:#x}")
    s = (off >> 24) & 1
    i1 = (off >> 23) & 1
    i2 = (off >> 22) & 1
    j1 = (~i1 ^ s) & 1
    j2 = (~i2 ^ s) & 1
    imm10 = (off >> 12) & 0x3FF
    imm11 = (off >> 1) & 0x7FF
    hw1 = 0xF000 | (s << 10) | imm10
    hw2 = 0x9000 | (j1 << 13) | (j2 << 11) | imm11
    return struct.pack("<HH", hw1, hw2)


def _assemble(src: str, addr: int) -> bytes:
    """Assemble Thumb-2 source at `addr` and fix up all numeric `bl 0x...` / `b.w 0x...`."""
    expected_bl: list[int] = []
    expected_bw: list[int] = []
    for line in src.splitlines():
        m = _BL_IMM_RE.match(line)
        if m:
            expected_bl.append(int(m.group(1), 16))
        else:
            m2 = _BW_IMM_RE.match(line)
            if m2:
                expected_bw.append(int(m2.group(1), 16))

    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB | KS_MODE_V8)
    enc, _ = ks.asm(src, addr)
    if enc is None:
        raise RuntimeError(f"keystone failed to assemble at {addr:#x}")
    buf = bytearray(enc)

    if expected_bl or expected_bw:
        bl_offsets: list[int] = []
        bw_offsets: list[int] = []
        pos = 0
        while pos < len(buf):
            hw1 = struct.unpack_from("<H", buf, pos)[0]
            if (hw1 & 0xF800) in (0xE800, 0xF000, 0xF800):
                hw2 = struct.unpack_from("<H", buf, pos + 2)[0]
                if (hw1 & 0xF800) == 0xF000 and (hw2 & 0xD000) == 0xD000:
                    bl_offsets.append(pos)
                elif (hw1 & 0xF800) == 0xF000 and (hw2 & 0xD000) == 0x9000:
                    bw_offsets.append(pos)
                pos += 4
            else:
                pos += 2
        if expected_bl:
            assert len(bl_offsets) == len(expected_bl), (
                f"bl count mismatch at {addr:#x}: found {len(bl_offsets)}, expected {len(expected_bl)}"
            )
            for off, target in zip(bl_offsets, expected_bl):
                buf[off : off + 4] = _encode_bl(addr + off, target)
        if expected_bw:
            assert len(bw_offsets) == len(expected_bw), (
                f"b.w count mismatch at {addr:#x}: found {len(bw_offsets)}, expected {len(expected_bw)}"
            )
            for off, target in zip(bw_offsets, expected_bw):
                buf[off : off + 4] = _encode_bw(addr + off, target)
    return bytes(buf)


# ------------------------------------------------------------------ BootGuard & Fault Handler
def _fault_handler_src() -> str:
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
    """Hooked at 0x010307CA in user_entry(0) after scatter-load, BSS zero, and VTOR=0x20000000.
    Uses standard arg order (r0=addr, r1=len, r2=buf) for H60B0 SRAM flash_write_remap_safe!
    """
    return f"""
    push {{r4, r5, r6, r7, r8, lr}}
    sub sp, #8
    bl {HOOK_USER_ENTRY_TARGET:#x}

    {_mov32("r4", BG_STATE_BASE)}
    movs r0, #0
    movs r1, #0
Lzero_bg:
    str r0, [r4, r1]
    adds r1, #4
    cmp r1, #{BG_STATE_SIZE}
    blo Lzero_bg
    movs r0, #{POWER_BUDGET_MIN_PCT}
    strb r0, [r4, #{BG_OFF_POWER_PCT}]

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
    strb r7, [r4, #{BG_OFF_FAIL_CNT}]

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
    {_mov32("r3", SRAM_FLASH_ERASE_SAFE)}
    blx r3
    {_mov32("r0", BOOTGUARD_LOG_PHYS)}
    mov r1, r7
    mov r2, sp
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
    movs r1, #1
    mov r2, sp
    {_mov32("r3", SRAM_FLASH_WRITE_REMAP_SAFE)}
    blx r3
    movs r0, #0
    strb r0, [r8]

Lrecord_active:
    movs r0, #1
    strb r0, [r4, #{BG_OFF_ACTIVE}]
    strh r6, [r4, #{BG_OFF_LOG_IDX}]

    cmp r7, #{MAX_FAILED_BOOTS}
    blo Lbg_done

Lrollback:
    movs r0, #0
    str r0, [sp]
    {_mov32("r8", FLASH_WRITE_GUARD)}
    movs r0, #1
    strb r0, [r8]
    {_mov32("r0", BANK_B_CHECK_WORD_PHYS)}
    movs r1, #4
    mov r2, sp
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


# ------------------------------------------------------------------ Brightness helper (DIY 35% -> 2%)
def _diy_bri_scale_src() -> str:
    """Replaces `add.w r2, r2, r2, lsl #6` at 0x0101E04A (paired with `adds r2, #0` at 0x0101E062).
    Preserves flags = cmp(raw_bri, 0x32) for `ite lo` at 0x0101E05A, leaves r2 = 0 if raw==0 else
    200 + raw*98 so subsequent `sdiv r2, r2, 100` yields 0 -> 0, 1 -> 2, 100 -> 100.
    """
    return """
    cmp r2, #0
    beq Ldiy_zero
    mov.w r12, #98
    mul r12, r2, r12
    add.w r12, r12, #200
    b Ldiy_done
Ldiy_zero:
    mov.w r12, #0
Ldiy_done:
    cmp r2, #0x32
    mov r2, r12
    bx lr
"""


# ------------------------------------------------------------------ Helpers: elapsed_28, wait_led_idle, pair limit, release, motor_apply
def _elapsed_28_src() -> str:
    """Compute (now - start) mod 0x05000000 for 28-bit rwip_time_get-derived NOW_MS().
    Args: r0 = now, r1 = start. Returns r0 = elapsed_ms.
    """
    return f"""
    subs r0, r0, r1
    bpl Lel_done
    add.w r0, r0, #{NOW_MS_MOD:#x}
Lel_done:
    bx lr
"""


def _wait_led_idle_src(elapsed_addr: int) -> str:
    """Bounded spin-wait (<= 5 ms) for SSP0 LED_BUSY_FLAG (0x20003AFA) == 0 before calling LED_SET.
    Returns r0 = 1 if idle, 0 if still busy after timeout.
    """
    return f"""
    push {{r4, r5, r6, lr}}
    {_mov32("r4", LED_BUSY_FLAG)}
    ldrb r0, [r4]
    cmp r0, #0
    beq Lwi_idle
    bl {NOW_MS:#x}
    mov r5, r0
    movw r6, #{LED_BUSY_MAX_ITERS}
Lwi_loop:
    ldrb r0, [r4]
    cmp r0, #0
    beq Lwi_idle
    bl {NOW_MS:#x}
    mov r1, r5
    bl {elapsed_addr:#x}
    cmp r0, #{LED_BUSY_TIMEOUT_MS}
    bhs Lwi_busy
    subs r6, #1
    bne Lwi_loop
Lwi_busy:
    movs r0, #0
    pop {{r4, r5, r6, pc}}
Lwi_idle:
    movs r0, #1
    pop {{r4, r5, r6, pc}}
"""


def _limit_pair_src() -> str:
    """Proportional pair cap: r0, r1 (0..255). Keeps r0 + r1 <= 255 preserving ratio."""
    return """
    adds r2, r0, r1
    cmp r2, #255
    bls Llim_ret
    movs r3, #255
    muls r0, r3, r0
    udiv r0, r0, r2
    muls r1, r3, r1
    udiv r1, r1, r2
Llim_ret:
    bx lr
"""


def _release_src(wait_led_idle_addr: int) -> str:
    """Idempotent E0 lease release: waits bounded <= 5 ms for SSP0 idle, zeroes temporary stream
    outputs (when LED awake & idle), and asks stock light logic to re-apply the current state."""
    return f"""
    push {{r4, r5, lr}}
    sub sp, #8
    {_mov32("r5", BG_STATE_BASE)}
    ldrb r0, [r5, #{BG_OFF_E0_ACTIVE}]
    cmp r0, #0
    beq Lrel_out
    movs r0, #0
    strb r0, [r5, #{BG_OFF_E0_ACTIVE}]
    ldr r4, [r5, #{BG_OFF_STATE_PTR}]
    cbz r4, Lrel_post
    strb r0, [r4, #{OFF_ACTIVE}]
    add r0, r4, #{OFF_RING}
    movs r1, #0
    movs r2, #28
    bl {MEMSET:#x}
    movs r0, #0
    strb r0, [r4, #{ITEM_RIPPLE + 0xE}]
    strb r0, [r4, #{ITEM_RIPPLE + 0xF}]
    strb r0, [r4, #{ITEM_BOTTOM + 0xE}]
    strb r0, [r4, #{ITEM_BOTTOM + 0xF}]
    {_mov32("r1", CUR_FRAME_DATA_PTR)}
    ldr r1, [r1]
    cbz r1, Lrel_post
    bl {wait_led_idle_addr:#x}
    cbz r0, Lrel_post
    movs r0, #0
    str r0, [sp]
    add r0, r4, #{OFF_ITEMS}
    movs r1, #3
    movs r2, #0
    movs r3, #0
    bl {LED_SET:#x}
Lrel_post:
    movs r1, #0x2c
    movs r0, #5
    bl {POST_STATE_CHANGED:#x}
    cbz r0, Lrel_out
    {_mov32("r3", STATE_DIRTY_FLAG)}
    movs r2, #1
    strb r2, [r3]
Lrel_out:
    add sp, #8
    pop {{r4, r5, pc}}
"""


def _motor_apply_src() -> str:
    """Apply E6 motor settings safely through stock motor_set + 150 ms safe-reversal pause.
    Args: r0 = mode (0..3), r1 = freq_hz (0 or 15..180), r2 = dir (0 or 1).
    When mode == 0: restores [f_min, f_max] = [50, 150], stops motor cleanly (target_speed = 0,
    MOTOR_STOP_FLAG = 1), and if lamp is ON posts (5, 0x2C) so stock re-applies any active scene.
    """
    return f"""
    push {{r4, r5, r6, lr}}
    mov r4, r0
    mov r5, r1
    mov r6, r2

    cmp r4, #0
    bne Lmot_custom
    movs r0, #{MOTOR_STOCK_FMIN}
    movs r1, #{MOTOR_STOCK_FMAX}
    {_mov32("r2", MOTOR_CFG_TEMPLATE)}
    str r0, [r2, #0x0c]
    str r1, [r2, #0x10]
    {_mov32("r3", MOTOR_MGR)}
    ldrb r2, [r3, #0]
    cbz r2, Lmot_stop_zero
    ldr r2, [r3, #4]
    cbz r2, Lmot_stop_zero
    str r0, [r2, #0x0c]
    str r1, [r2, #0x10]
Lmot_stop_zero:
    movs r0, #0
    movs r1, #0
    movs r2, #0
    bl {MOTOR_SET:#x}
    {_mov32("r3", MOTOR_STOP_FLAG)}
    movs r0, #1
    strb r0, [r3]
    {_mov32("r3", LAMP_POWER_FLAG)}
    ldrb r0, [r3]
    tst r0, #1
    beq Lmot_out
    movs r1, #0x2c
    movs r0, #5
    bl {POST_STATE_CHANGED:#x}
    cbz r0, Lmot_out
    {_mov32("r3", STATE_DIRTY_FLAG)}
    movs r2, #1
    strb r2, [r3]
    b Lmot_out

Lmot_custom:
    cbnz r5, Lmot_run
    movs r0, #0
    mov r1, r6
    movs r2, #0
    bl {MOTOR_SET:#x}
    {_mov32("r3", MOTOR_STOP_FLAG)}
    movs r0, #1
    strb r0, [r3]
    b Lmot_out

Lmot_run:
    movs r0, #{MOTOR_FREQ_MIN}
    {_mov32("r2", MOTOR_CFG_TEMPLATE)}
    str r0, [r2, #0x0c]
    str r5, [r2, #0x10]
    {_mov32("r3", MOTOR_MGR)}
    ldrb r2, [r3, #0]
    cbz r2, Lmot_rail
    ldr r2, [r3, #4]
    cbz r2, Lmot_rail
    str r0, [r2, #0x0c]
    str r5, [r2, #0x10]
Lmot_rail:
    {_mov32("r3", MOTOR_STOP_FLAG)}
    movs r0, #0
    strb r0, [r3]
    movs r0, #1
    bl {MOTOR_RAIL:#x}
    movs r0, #0
    mov r1, r6
    movs r2, #100
    bl {MOTOR_SET:#x}
Lmot_out:
    pop {{r4, r5, r6, pc}}
"""


# ------------------------------------------------------------------ Init, Button, Mic, Gate, Tick, UART CB
def _init_src(cb: int, tick: int, btn_cb: int) -> str:
    items = []
    for i, (out_id, length, data_off) in enumerate(((0, 24, OFF_RING), (2, 3, OFF_RIPPLE), (4, 3, OFF_BOTTOM))):
        o = OFF_ITEMS + ITEM_STRIDE * i
        items.append(
            f"""
    strb r1, [r4, #{o}]
    movs r0, #{out_id}
    strb r0, [r4, #{o + 0xC}]
    strb r2, [r4, #{o + 0xD}]
    strb r3, [r4, #{o + 0xE}]
    strb r3, [r4, #{o + 0xF}]
    movs r0, #{length}
    str r0, [r4, #{o + 0x10}]
    add r0, r4, #{data_off}
    str r0, [r4, #{o + 0x14}]"""
        )
    return f"""
    push {{r4, r5, lr}}
    sub sp, #4
    bl {REGISTER_UART_CB:#x}
    movs r0, #{STATE_SIZE}
    bl {MALLOC:#x}
    mov r4, r0
    cmp r4, #0
    beq.w Linit_out
    movs r1, #0
    movs r2, #{STATE_SIZE}
    bl {MEMSET:#x}
    movs r1, #0xff
    movs r2, #100
    movs r3, #0xff
    {''.join(items)}

    {_mov32("r5", BG_STATE_BASE)}
    str r4, [r5, #{BG_OFF_STATE_PTR}]
    movs r0, #0
    strb r0, [r5, #{BG_OFF_E0_ACTIVE}]
    strb r0, [r5, #{BG_OFF_BAUD_SW}]
    strb r0, [r5, #{BG_OFF_MOTOR_MODE}]
    strb r0, [r5, #{BG_OFF_MOTOR_FREQ}]
    strb r0, [r5, #{BG_OFF_MOTOR_DIR}]
    movs r0, #{MOTOR_PERIOD_DEFAULT}
    strb r0, [r5, #{BG_OFF_MOTOR_PERIOD}]
    ldrb r0, [r5, #{BG_OFF_POWER_PCT}]
    cmp r0, #{POWER_BUDGET_MIN_PCT}
    blo Linit_def_pct
    cmp r0, #{POWER_BUDGET_MAX_PCT}
    bls Linit_pct_ok
Linit_def_pct:
    movs r0, #{POWER_BUDGET_MIN_PCT}
    strb r0, [r5, #{BG_OFF_POWER_PCT}]
Linit_pct_ok:

    {_mov32("r0", cb)}
    mov r1, r4
    bl {REGISTER_UART_CB:#x}
    {_mov32("r0", tick)}
    movs r1, #20
    mov r2, r4
    bl {LOOP_TASK_REGISTER:#x}
    {_mov32("r0", btn_cb)}
    mov r1, r4
    bl {BUTTON_REGISTER_CB:#x}
Linit_out:
    add sp, #4
    pop {{r4, r5, pc}}
"""


def _btn_cb_src(release_addr: int) -> str:
    """Registered via BUTTON_REGISTER_CB(0x01006230).
    Called at 0x010060CA as btn_cb(r0=btn_id, r1=pin_mask, r2=event_type|(clicks<<8), r3=ctx).
    Releases any active E0 lease and pushes E5 [btn_id, event_type] to Wi-Fi.
    """
    return f"""
    push {{r4, r5, lr}}
    sub sp, #8
    uxtb r4, r0
    uxtb r5, r2
    bl {release_addr:#x}
    strb r4, [sp, #0]
    strb r5, [sp, #1]
    movs r0, #0xe5
    mov r1, sp
    movs r2, #2
    bl {UART_SEND:#x}
    movs r0, #0
    add sp, #8
    pop {{r4, r5, pc}}
"""


def _mic_source(elapsed_addr: int) -> str:
    """Consumer of the stock audio analysis: func(result struct by value, ctx).
    r0..r3 and 3 stack words carry the 0x1c-byte result, 4th stack word = ctx = state block.
    Uses 28-bit modulo elapsed_28 for rollover-safe <= 10 Hz rate limiting.
    """
    return f"""
    push {{r4, r5, r6, lr}}
    ldr r4, [sp, #28]
    ldrb r1, [r4, #{OFF_MIC_EN}]
    cbz r1, Lmic_out
    ldr r1, [sp, #16]
    lsrs r1, r1, #16
    lsrs r1, r1, #{MIC_LEVEL_SHIFT}
    cmp r1, #255
    it hi
    movhi r1, #255
    strb r1, [r4, #{OFF_LEVEL}]
    ldrb r2, [r4, #{OFF_PEAK}]
    cmp r1, r2
    bls Lmic_peak_ok
    strb r1, [r4, #{OFF_PEAK}]
Lmic_peak_ok:
    tst r0, #2
    beq Lmic_nobeat
    movs r2, #1
    strb r2, [r4, #{OFF_BEAT}]
Lmic_nobeat:
    bl {NOW_MS:#x}
    mov r5, r0
    ldr r1, [r4, #{OFF_LAST_SEND}]
    bl {elapsed_addr:#x}
    cmp r0, #{MIC_MIN_INTERVAL_MS}
    blo Lmic_out
    str r5, [r4, #{OFF_LAST_SEND}]
    sub sp, #8
    ldrb r0, [r4, #{OFF_LEVEL}]
    strb r0, [sp]
    ldrb r0, [r4, #{OFF_BEAT}]
    strb r0, [sp, #1]
    ldrb r0, [r4, #{OFF_PEAK}]
    strb r0, [sp, #2]
    movs r0, #0
    strb r0, [r4, #{OFF_BEAT}]
    strb r0, [r4, #{OFF_PEAK}]
    movs r0, #0xe1
    mov r1, sp
    movs r2, #3
    bl {UART_SEND:#x}
    add sp, #8
Lmic_out:
    pop {{r4, r5, r6, pc}}
"""


def _gate_source() -> str:
    """O(1) effect gate at all 5 stock renderer LED_SET call sites.
    Reads BG_STATE_BASE[BG_OFF_E0_ACTIVE]: drops stock writes while E0 lease is active,
    otherwise tail-calls LED_SET with caller registers and stack untouched.
    """
    return f"""
    push {{r0, r1}}
    {_mov32("r0", BG_STATE_BASE)}
    ldrb r1, [r0, #{BG_OFF_E0_ACTIVE}]
    cbnz r1, Lgate_drop
    pop {{r0, r1}}
    b.w {LED_SET:#x}
Lgate_drop:
    pop {{r0, r1}}
    movs r0, #0
    bx lr
"""


def _tick_source(
    release_addr: int,
    motor_apply_addr: int,
    elapsed_addr: int,
    wait_led_idle_addr: int,
) -> str:
    """20 ms loop task: BootGuard 60 s confirm, E4 2 s baud auto-revert, E6 power-off guard &
    pendulum flip, E0 lease check + bounded SSP0 idle wait + LED_SET."""
    return f"""
    push {{r4, r5, r6, r7, lr}}
    sub sp, #8
    mov r4, r0
    {_mov32("r5", BG_STATE_BASE)}

    ldrb r0, [r5, #{BG_OFF_ACTIVE}]
    cmp r0, #0
    beq Ltick_baud
    ldrb r0, [r5, #{BG_OFF_CONFIRMED}]
    cmp r0, #0
    bne Ltick_baud
    bl {NOW_MS:#x}
    movw r1, #{BOOT_CONFIRM_MS}
    cmp r0, r1
    blo Ltick_baud

    movs r0, #1
    strb r0, [r5, #{BG_OFF_CONFIRMED}]
    ldrh r6, [r5, #{BG_OFF_LOG_IDX}]
    movs r0, #0xfc
    strb r0, [sp]
    {_mov32("r7", FLASH_WRITE_GUARD)}
    movs r0, #1
    strb r0, [r7]
    {_mov32("r0", BOOTGUARD_LOG_PHYS)}
    adds r0, r0, r6
    movs r1, #1
    mov r2, sp
    {_mov32("r3", SRAM_FLASH_WRITE_REMAP_SAFE)}
    blx r3
    movw r0, #{LOG_ERASE_THRESHOLD}
    cmp r6, r0
    blo Lbg_conf_done
    {_mov32("r0", BOOTGUARD_LOG_PHYS)}
    mov.w r1, #{BOOTGUARD_LOG_SIZE}
    {_mov32("r3", SRAM_FLASH_ERASE_SAFE)}
    blx r3
Lbg_conf_done:
    movs r0, #0
    strb r0, [r7]

Ltick_baud:
    ldrb r0, [r5, #{BG_OFF_BAUD_SW}]
    cbz r0, Ltick_motor
    bl {NOW_MS:#x}
    ldr r1, [r5, #{BG_OFF_LAST_UART_MS}]
    bl {elapsed_addr:#x}
    movw r1, #{BAUD_TIMEOUT_MS}
    cmp r0, r1
    blo Ltick_motor
    {_mov32("r0", UART0_BASE)}
    {_mov32("r3", ROM_UART_FINISH_TX)}
    blx r3
    {_mov32("r0", UART0_BASE)}
    movs r1, #{BAUD_DEFAULT}
    {_mov32("r3", ROM_UART_INIT)}
    blx r3
    movs r0, #0
    strb r0, [r5, #{BG_OFF_BAUD_SW}]

Ltick_motor:
    ldrb r6, [r5, #{BG_OFF_MOTOR_MODE}]
    cmp r6, #0
    beq Ltick_e0
    {_mov32("r0", LAMP_POWER_FLAG)}
    ldrb r0, [r0]
    tst r0, #1
    bne Ltick_motor_on
    movs r0, #0
    strb r0, [r5, #{BG_OFF_MOTOR_MODE}]
    strb r0, [r5, #{BG_OFF_MOTOR_FREQ}]
    movs r1, #0
    movs r2, #0
    bl {motor_apply_addr:#x}
    b Ltick_e0
Ltick_motor_on:
    cmp r6, #3
    bne Ltick_e0
    ldrb r6, [r5, #{BG_OFF_MOTOR_FREQ}]
    cbz r6, Ltick_e0
    bl {NOW_MS:#x}
    mov r7, r0
    ldr r1, [r5, #{BG_OFF_MOTOR_FLIP_MS}]
    bl {elapsed_addr:#x}
    ldrb r1, [r5, #{BG_OFF_MOTOR_PERIOD}]
    movw r3, #1000
    muls r1, r3, r1
    cmp r0, r1
    blo Ltick_e0
    str r7, [r5, #{BG_OFF_MOTOR_FLIP_MS}]
    ldrb r2, [r5, #{BG_OFF_MOTOR_DIR}]
    eor r2, r2, #1
    strb r2, [r5, #{BG_OFF_MOTOR_DIR}]
    movs r0, #3
    mov r1, r6
    bl {motor_apply_addr:#x}

Ltick_e0:
    ldrb r0, [r4, #{OFF_ACTIVE}]
    cmp r0, #0
    beq Ltick_out
    bl {NOW_MS:#x}
    ldr r1, [r4, #{OFF_START_MS}]
    bl {elapsed_addr:#x}
    ldrh r1, [r4, #{OFF_LEASE_MS}]
    cmp r0, r1
    bhs Ltick_expire
    bl {wait_led_idle_addr:#x}
    cbz r0, Ltick_out
    movs r0, #0
    str r0, [sp]
    add r0, r4, #{OFF_ITEMS}
    movs r1, #3
    movs r2, #0
    movs r3, #0
    bl {LED_SET:#x}
    b Ltick_out
Ltick_expire:
    bl {release_addr:#x}
Ltick_out:
    add sp, #8
    pop {{r4, r5, r6, r7, pc}}
"""


def _callback_source(
    limit_addr: int,
    release_addr: int,
    motor_apply_addr: int,
    reply_addr: int,
    mic_addr: int,
) -> str:
    """UART callback registered via REGISTER_UART_CB(cb, state_ptr).
    Args: r0=ch, r1=cmd, r2=payload, r3=len, [sp]=ctx (state_ptr).
    Stack frame inside cb:
      push {r4, r5, r6, r7, r8, r9, r10, r11, lr}  (36 B)
      sub sp, #24                                  (24 B) -> original [sp] is at [sp, #60]
      Scratch slots:
        [sp, #0..7]  : small UART reply buffer
        [sp, #8]     : ring_sum
        [sp, #12]    : rip_rgb_sum / w_rip_rgb
        [sp, #16]    : rip_ww (byte 16), rip_cw (byte 17), bot_ww (byte 18), bot_cw (byte 19)
        [sp, #20]    : w_rip_w
    """
    return f"""
    push {{r4, r5, r6, r7, r8, r9, r10, r11, lr}}
    sub sp, #24
    ldr r4, [sp, #60]
    mov r5, r2
    mov r6, r3
    mov r8, r1
    {_mov32("r7", BG_STATE_BASE)}

    ldrb r0, [r7, #{BG_OFF_BAUD_SW}]
    cbz r0, Lcb_dispatch
    bl {NOW_MS:#x}
    str r0, [r7, #{BG_OFF_LAST_UART_MS}]

Lcb_dispatch:
    cmp r8, #0xe3
    beq.w Lcmd_e3
    cmp r8, #0xe0
    beq.w Lcmd_e0
    cmp r8, #0xe2
    beq.w Lcmd_e2
    cmp r8, #0xe4
    beq.w Lcmd_e4
    cmp r8, #0xe6
    beq.w Lcmd_e6
    cmp r8, #0xe7
    beq.w Lcmd_e7

    cmp r8, #0x83
    beq Lmutating
    cmp r8, #0x86
    beq Lmutating_86
    cmp r8, #0x87
    beq Lmutating
    cmp r8, #0x88
    beq Lmutating
    cmp r8, #0x30
    beq Lmutating
    b Lcb_out

Lmutating_86:
    cmp r6, #1
    blo Lmutating
    ldrb r0, [r5, #0]
    cbnz r0, Lmutating
    ldrb r0, [r7, #{BG_OFF_MOTOR_MODE}]
    cbz r0, Lmutating
    movs r0, #0
    strb r0, [r7, #{BG_OFF_MOTOR_MODE}]
    strb r0, [r7, #{BG_OFF_MOTOR_FREQ}]
    movs r1, #0
    movs r2, #0
    bl {motor_apply_addr:#x}
Lmutating:
    ldrb r0, [r7, #{BG_OFF_E0_ACTIVE}]
    cmp r0, #0
    beq.w Lcb_out
    bl {release_addr:#x}
    b Lcb_out

Lcmd_e3:
    movs r0, #0xe3
    {_mov32("r1", reply_addr)}
    movs r2, #6
    bl {UART_SEND:#x}
    b Lcb_out

Lcmd_e2:
    cmp r6, #1
    bhi.w Lcb_out
    bne Le2_reply
    ldrb r9, [r5]
    and r9, r9, #1
    ldrb r10, [r4, #{OFF_MIC_EN}]
    cmp r9, r10
    beq Le2_reply
    cmp r9, #0
    beq Le2_disable
    movs r0, #0
    strb r0, [r4, #{OFF_BEAT}]
    strb r0, [r4, #{OFF_PEAK}]
    str r0, [r4, #{OFF_LAST_SEND}]
    {_mov32("r0", mic_addr)}
    mov r1, r4
    bl {AUDIO_REGISTER:#x}
    cbnz r0, Le2_reply
    {_mov32("r3", AUDIO_RUNNING)}
    ldrb r0, [r3]
    cbnz r0, Le2_already_running
    {_mov32("r0", MIC_CFG_W0)}
    {_mov32("r1", MIC_CFG_W1)}
    movs r2, #{MIC_CFG_W2}
    bl {AUDIO_ANALYSIS_START:#x}
    movs r0, #1
    strb r0, [r4, #{OFF_MIC_STARTED}]
    b Le2_mark_on
Le2_already_running:
    movs r0, #0
    strb r0, [r4, #{OFF_MIC_STARTED}]
Le2_mark_on:
    movs r0, #1
    strb r0, [r4, #{OFF_MIC_EN}]
    b Le2_reply
Le2_disable:
    movs r0, #0
    strb r0, [r4, #{OFF_MIC_EN}]
    {_mov32("r0", mic_addr)}
    bl {AUDIO_UNREGISTER:#x}
    ldrb r0, [r4, #{OFF_MIC_STARTED}]
    cbz r0, Le2_reply
    movs r0, #0
    strb r0, [r4, #{OFF_MIC_STARTED}]
    {_mov32("r3", AUDIO_CONSUMER_HEAD)}
    ldr r0, [r3]
    cbnz r0, Le2_reply
    bl {AUDIO_ANALYSIS_STOP:#x}
Le2_reply:
    ldrb r0, [r4, #{OFF_MIC_EN}]
    strb r0, [sp, #0]
    movs r0, #{MIC_MAX_RATE}
    strb r0, [sp, #1]
    movs r0, #0xe2
    mov r1, sp
    movs r2, #2
    bl {UART_SEND:#x}
    b Lcb_out

Lcmd_e4:
    cmp r6, #1
    bne.w Lcb_out
    ldrb r9, [r5]
    cmp r9, #{BAUD_MIN}
    blo Le4_bad
    cmp r9, #{BAUD_MAX}
    bhi Le4_bad
    strb r9, [sp, #0]
    movs r0, #0xe4
    mov r1, sp
    movs r2, #1
    bl {UART_SEND:#x}
    {_mov32("r0", UART0_BASE)}
    {_mov32("r3", ROM_UART_FINISH_TX)}
    blx r3
    {_mov32("r0", UART0_BASE)}
    mov r1, r9
    {_mov32("r3", ROM_UART_INIT)}
    blx r3
    cmp r9, #{BAUD_DEFAULT}
    bne Le4_save_sw
    movs r0, #0
    b Le4_store_sw
Le4_save_sw:
    mov r0, r9
Le4_store_sw:
    strb r0, [r7, #{BG_OFF_BAUD_SW}]
    bl {NOW_MS:#x}
    str r0, [r7, #{BG_OFF_LAST_UART_MS}]
    b Lcb_out
Le4_bad:
    movs r0, #0xff
    strb r0, [sp, #0]
    movs r0, #0xe4
    mov r1, sp
    movs r2, #1
    bl {UART_SEND:#x}
    b Lcb_out

Lcmd_e6:
    cmp r6, #0
    beq.w Le6_reply
    cmp r6, #3
    bne.w Lcb_out
    ldrb r9, [r5, #0]
    cmp r9, #3
    bhi Le6_reply
    ldrb r10, [r5, #1]
    ldrb r11, [r5, #2]
    cmp r9, #0
    bne Le6_custom
    movs r0, #0
    strb r0, [r7, #{BG_OFF_MOTOR_MODE}]
    strb r0, [r7, #{BG_OFF_MOTOR_FREQ}]
    movs r1, #0
    movs r2, #0
    bl {motor_apply_addr:#x}
    b Le6_reply
Le6_custom:
    cmp r10, #0
    beq Le6_freq_ok
    cmp r10, #{MOTOR_FREQ_MIN}
    bhs Le6_freq_lo_ok
    mov.w r10, #{MOTOR_FREQ_MIN}
Le6_freq_lo_ok:
    cmp r10, #{MOTOR_FREQ_MAX}
    bls Le6_freq_ok
    mov.w r10, #{MOTOR_FREQ_MAX}
Le6_freq_ok:
    cmp r11, #0
    bne Le6_per_nz
    mov.w r11, #{MOTOR_PERIOD_DEFAULT}
Le6_per_nz:
    cmp r11, #{MOTOR_PERIOD_MIN}
    bhs Le6_per_lo_ok
    mov.w r11, #{MOTOR_PERIOD_MIN}
Le6_per_lo_ok:
    cmp r11, #{MOTOR_PERIOD_MAX}
    bls Le6_per_ok
    mov.w r11, #{MOTOR_PERIOD_MAX}
Le6_per_ok:
    cmp r9, #1
    bne Le6_chk_rev
    movs r2, #0
    b Le6_store
Le6_chk_rev:
    cmp r9, #2
    bne Le6_pend
    movs r2, #1
    b Le6_store
Le6_pend:
    ldrb r0, [r7, #{BG_OFF_MOTOR_MODE}]
    cmp r0, #3
    beq Le6_pend_keep
    movs r2, #0
    b Le6_store
Le6_pend_keep:
    ldrb r2, [r7, #{BG_OFF_MOTOR_DIR}]
Le6_store:
    strb r9, [r7, #{BG_OFF_MOTOR_MODE}]
    strb r10, [r7, #{BG_OFF_MOTOR_FREQ}]
    strb r11, [r7, #{BG_OFF_MOTOR_PERIOD}]
    strb r2, [r7, #{BG_OFF_MOTOR_DIR}]
    mov r8, r2
    bl {NOW_MS:#x}
    str r0, [r7, #{BG_OFF_MOTOR_FLIP_MS}]
    mov r0, r9
    mov r1, r10
    mov r2, r8
    bl {motor_apply_addr:#x}
Le6_reply:
    ldrb r0, [r7, #{BG_OFF_MOTOR_MODE}]
    strb r0, [sp, #0]
    ldrb r1, [r7, #{BG_OFF_MOTOR_FREQ}]
    strb r1, [sp, #1]
    ldrb r1, [r7, #{BG_OFF_MOTOR_PERIOD}]
    strb r1, [sp, #2]
    cbnz r0, Le6_dir_custom
    {_mov32("r3", MOTOR_MGR)}
    ldrb r1, [r3, #0]
    cbz r1, Le6_dir_zero
    ldr r1, [r3, #4]
    cbz r1, Le6_dir_zero
    ldrb r1, [r1, #0x15]
    b Le6_dir_put
Le6_dir_zero:
    movs r1, #0
    b Le6_dir_put
Le6_dir_custom:
    ldrb r1, [r7, #{BG_OFF_MOTOR_DIR}]
Le6_dir_put:
    strb r1, [sp, #3]
    movs r0, #0xe6
    mov r1, sp
    movs r2, #4
    bl {UART_SEND:#x}
    b Lcb_out

Lcmd_e7:
    cbz r6, Le7_reply
    cmp r6, #1
    bne.w Lcb_out
    ldrb r0, [r5, #0]
    cmp r0, #{POWER_BUDGET_MIN_PCT}
    blo Le7_reply
    cmp r0, #{POWER_BUDGET_MAX_PCT}
    bhi Le7_reply
    strb r0, [r7, #{BG_OFF_POWER_PCT}]
Le7_reply:
    ldrb r0, [r7, #{BG_OFF_POWER_PCT}]
    strb r0, [sp, #0]
    movs r0, #0xe7
    mov r1, sp
    movs r2, #1
    bl {UART_SEND:#x}
    b Lcb_out

Lcmd_e0:
    cmp r6, #{E0_PAYLOAD_LEN}
    bne.w Lcb_out
    ldrh r9, [r5, #2]
    cmp r9, #0
    bne Le0_have_lease
    bl {release_addr:#x}
    b Lcb_out

Le0_have_lease:
    movw r0, #{MAX_LEASE_MS}
    cmp r9, r0
    it hi
    movhi r9, r0

    add r10, r5, #4
    add r11, r4, #{OFF_RING}
    movs r6, #0
    str r6, [sp, #8]
    mov.w r12, #{RING_PIXEL_CAP}
Le0_ring_loop:
    ldrb r0, [r10, #0]
    ldrb r1, [r10, #1]
    ldrb r2, [r10, #2]
    adds r3, r0, r1
    adds r3, r3, r2
    cmp r3, r12
    bls Le0_ring_ok
    mul r0, r0, r12
    udiv r0, r0, r3
    mul r1, r1, r12
    udiv r1, r1, r3
    mul r2, r2, r12
    udiv r2, r2, r3
    adds r3, r0, r1
    adds r3, r3, r2
Le0_ring_ok:
    strb r0, [r11, #0]
    strb r1, [r11, #1]
    strb r2, [r11, #2]
    ldr r0, [sp, #8]
    adds r0, r0, r3
    str r0, [sp, #8]
    add r10, r10, #3
    add r11, r11, #3
    adds r6, #3
    cmp r6, #24
    blo Le0_ring_loop

    ldrb r0, [r5, #28]
    ldrb r1, [r5, #29]
    ldrb r2, [r5, #30]
    adds r3, r0, r1
    adds r3, r3, r2
    mov.w r12, #{RIPPLE_RGB_CAP}
    cmp r3, r12
    bls Le0_rip_rgb_ok
    mul r0, r0, r12
    udiv r0, r0, r3
    mul r1, r1, r12
    udiv r1, r1, r3
    mul r2, r2, r12
    udiv r2, r2, r3
    adds r3, r0, r1
    adds r3, r3, r2
Le0_rip_rgb_ok:
    strb r0, [r4, #{OFF_RIPPLE + 0}]
    strb r1, [r4, #{OFF_RIPPLE + 1}]
    strb r2, [r4, #{OFF_RIPPLE + 2}]
    mov r10, r3

    ldrb r0, [r5, #31]
    ldrb r1, [r5, #32]
    bl {limit_addr:#x}
    strb r0, [sp, #16]
    strb r1, [sp, #17]

    lsls r0, r10, #9
    movs r2, #{RIPPLE_RGB_CAP}
    udiv r0, r0, r2
    ldrb r1, [sp, #16]
    ldrb r2, [sp, #17]
    adds r1, r1, r2
    lsls r1, r1, #9
    movs r2, #{WHITE_PAIR_CAP}
    udiv r1, r1, r2
    adds r3, r0, r1
    cmp r3, #{ZONE_UNIT_MAX}
    bls Le0_rip_zone_ok

    ldrb r0, [r4, #{OFF_RIPPLE + 0}]
    lsls r0, r0, #9
    udiv r0, r0, r3
    strb r0, [r4, #{OFF_RIPPLE + 0}]
    ldrb r1, [r4, #{OFF_RIPPLE + 1}]
    lsls r1, r1, #9
    udiv r1, r1, r3
    strb r1, [r4, #{OFF_RIPPLE + 1}]
    ldrb r2, [r4, #{OFF_RIPPLE + 2}]
    lsls r2, r2, #9
    udiv r2, r2, r3
    strb r2, [r4, #{OFF_RIPPLE + 2}]
    adds r10, r0, r1
    adds r10, r10, r2

    ldrb r0, [sp, #16]
    lsls r0, r0, #9
    udiv r0, r0, r3
    strb r0, [sp, #16]
    ldrb r1, [sp, #17]
    lsls r1, r1, #9
    udiv r1, r1, r3
    strb r1, [sp, #17]

    lsls r0, r10, #9
    movs r2, #{RIPPLE_RGB_CAP}
    udiv r0, r0, r2
    ldrb r1, [sp, #16]
    ldrb r2, [sp, #17]
    adds r1, r1, r2
    lsls r1, r1, #9
    movs r2, #{WHITE_PAIR_CAP}
    udiv r1, r1, r2
Le0_rip_zone_ok:
    str r0, [sp, #12]
    str r1, [sp, #20]

    ldrb r0, [r5, #33]
    ldrb r1, [r5, #34]
    bl {limit_addr:#x}
    strb r0, [sp, #18]
    strb r1, [sp, #19]

    ldr r0, [sp, #8]
    lsls r0, r0, #9
    movw r2, #{RING_TOTAL_MAX}
    udiv r0, r0, r2
    ldr r1, [sp, #12]
    adds r0, r0, r1
    ldr r1, [sp, #20]
    adds r0, r0, r1
    ldrb r1, [sp, #18]
    ldrb r2, [sp, #19]
    adds r1, r1, r2
    lsls r1, r1, #9
    movs r2, #{WHITE_PAIR_CAP}
    udiv r1, r1, r2
    adds r6, r0, r1

    ldrb r0, [r7, #{BG_OFF_POWER_PCT}]
    cmp r0, #{POWER_BUDGET_MIN_PCT}
    it lo
    movlo r0, #{POWER_BUDGET_MIN_PCT}
    cmp r0, #{POWER_BUDGET_MAX_PCT}
    it hi
    movhi r0, #{POWER_BUDGET_MAX_PCT}
    lsls r0, r0, #10
    movs r1, #100
    udiv r10, r0, r1

    cmp r6, r10
    bls Le0_psu_ok

    add r11, r4, #{OFF_RING}
    movs r2, #0
Le0_scale_ring:
    ldrb r0, [r11, r2]
    mul r0, r0, r10
    udiv r0, r0, r6
    strb r0, [r11, r2]
    adds r2, #1
    cmp r2, #27
    blo Le0_scale_ring

    movs r2, #0
Le0_scale_white:
    add r3, sp, #16
    ldrb r0, [r3, r2]
    mul r0, r0, r10
    udiv r0, r0, r6
    strb r0, [r3, r2]
    adds r2, #1
    cmp r2, #4
    blo Le0_scale_white

Le0_psu_ok:
    ldrb r0, [sp, #16]
    ldrb r1, [sp, #17]
    strb r1, [r4, #{ITEM_RIPPLE + 0xE}]
    strb r0, [r4, #{ITEM_RIPPLE + 0xF}]
    ldrb r0, [sp, #18]
    ldrb r1, [sp, #19]
    strb r1, [r4, #{ITEM_BOTTOM + 0xE}]
    strb r0, [r4, #{ITEM_BOTTOM + 0xF}]
    ldrh r0, [r5, #0]
    strh r0, [r4, #{OFF_SEQ}]
    bl {LED_RAIL_ON:#x}
    bl {NOW_MS:#x}
    str r0, [r4, #{OFF_START_MS}]
    strh r9, [r4, #{OFF_LEASE_MS}]
    movs r0, #1
    strb r0, [r4, #{OFF_ACTIVE}]
    strb r0, [r7, #{BG_OFF_E0_ACTIVE}]

Lcb_out:
    add sp, #24
    pop {{r4, r5, r6, r7, r8, r9, r10, r11, pc}}
"""


def build_patch(base: int) -> tuple[bytes, dict[str, int]]:
    """Assemble all H60B0 BootGuard + Patch 2 (v2) routines at flash XIP address `base`.

    Returns (blob, {routine_name: address}) where code addresses include the Thumb bit (| 1).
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
        place("boot_guard", lambda at: _assemble(_boot_guard_src(addrs["fault_handler"]), at))
        place("diy_bri_scale", lambda at: _assemble(_diy_bri_scale_src(), at))
        place("elapsed_28", lambda at: _assemble(_elapsed_28_src(), at))
        place("wait_led_idle", lambda at: _assemble(_wait_led_idle_src(addrs["elapsed_28"] & ~1), at))
        place("limit", lambda at: _assemble(_limit_pair_src(), at))
        place("release", lambda at: _assemble(_release_src(addrs["wait_led_idle"] & ~1), at))
        place("motor_apply", lambda at: _assemble(_motor_apply_src(), at))
        place("mic", lambda at: _assemble(_mic_source(addrs["elapsed_28"] & ~1), at))
        place("btn_cb", lambda at: _assemble(_btn_cb_src(addrs["release"] & ~1), at))
        place("cb", lambda at: _assemble(
            _callback_source(
                addrs["limit"] & ~1,
                addrs["release"] & ~1,
                addrs["motor_apply"] & ~1,
                addrs["reply"],
                addrs["mic"],
            ),
            at,
        ))
        place("tick", lambda at: _assemble(
            _tick_source(
                addrs["release"] & ~1,
                addrs["motor_apply"] & ~1,
                addrs["elapsed_28"] & ~1,
                addrs["wait_led_idle"] & ~1,
            ),
            at,
        ))
        place("gate", lambda at: _assemble(_gate_source(), at))
        place("init", lambda at: _assemble(_init_src(addrs["cb"], addrs["tick"], addrs["btn_cb"]), at))
        out["reply"] = cursor
        parts.append(e3_reply + b"\x00" * (-len(e3_reply) % 4))
        return b"".join(parts), out

    names = (
        "fault_handler", "boot_guard", "diy_bri_scale", "elapsed_28", "wait_led_idle",
        "limit", "release", "motor_apply", "mic", "btn_cb", "cb", "tick", "gate", "init", "reply",
    )
    placeholder = {k: base | 1 for k in names}
    _, addrs = layout(placeholder)
    code, addrs2 = layout(addrs)
    if addrs2 != addrs:
        code, addrs3 = layout(addrs2)
        assert addrs3 == addrs2, "patch layout did not converge"
        addrs2 = addrs3
    return code, addrs2


def find_bl_sites(image: bytes, target: int) -> list[int]:
    """Flash addresses of every Thumb-2 `bl target` in the image."""
    sites = []
    for off in range(0, len(image) - 3, 2):
        hw1, hw2 = struct.unpack_from("<HH", image, off)
        if hw1 & 0xF800 != 0xF000 or hw2 & 0xD000 != 0xD000:
            continue
        s = (hw1 >> 10) & 1
        i1 = ~((hw2 >> 13 & 1) ^ s) & 1
        i2 = ~((hw2 >> 11 & 1) ^ s) & 1
        imm = (s << 24) | (i1 << 23) | (i2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
        if s:
            imm -= 1 << 25
        if IMAGE_BASE + off + 4 + imm == target:
            sites.append(IMAGE_BASE + off)
    return sites


def patch_image(stock: bytes) -> bytes:
    """Patch stock H60B0 3.05.01_1.00.15 image and return patched bytes."""
    if len(stock) != STOCK_SIZE:
        raise ValueError(f"unexpected image size {len(stock):#x}, expected {STOCK_SIZE:#x}")
    if struct.unpack_from("<I", stock, CHECK_WORD_OFFSET)[0] != CHECK_WORD:
        raise ValueError("header check word 0x51525251 not found at 0x58")
    if struct.unpack_from("<I", stock, 0)[0] != STOCK_CRC or govee_crc(stock[HEADER_SIZE:]) != STOCK_CRC:
        raise ValueError("not the stock 3.05.01_1.00.15 image (checksum mismatch)")

    def _expect(addr: int, expected: bytes, label: str) -> None:
        off = addr - IMAGE_BASE
        got = stock[off : off + len(expected)]
        if got != expected:
            raise ValueError(f"{label} at {addr:#x}: got {got.hex()}, expected {expected.hex()}")

    _expect(HOOK_USER_ENTRY, _encode_bl(HOOK_USER_ENTRY, HOOK_USER_ENTRY_TARGET), "user_entry hook")
    _expect(HOOK_SITE, _encode_bl(HOOK_SITE, HOOK_STOCK_TARGET), "UART init hook")
    for g in GATE_SITES:
        _expect(g, _encode_bl(g, LED_SET), "LED gate site")
    _expect(HOOK_DIY_BRI_MUL, HOOK_DIY_BRI_MUL_STOCK, "DIY brightness mul hook")
    for addr, expected, _, label in BRIGHTNESS_CONST_PATCHES:
        _expect(addr, expected, label)

    base = IMAGE_BASE + len(stock)
    code, addrs = build_patch(base)
    out = bytearray(stock) + code
    if len(out) > MAX_PATCHED_SIZE:
        raise ValueError(
            f"patched image size {len(out):#x} exceeds BootGuard log boundary {MAX_PATCHED_SIZE:#x}"
        )

    def _write_at(addr: int, data: bytes) -> None:
        off = addr - IMAGE_BASE
        out[off : off + len(data)] = data

    _write_at(HOOK_USER_ENTRY, _encode_bl(HOOK_USER_ENTRY, addrs["boot_guard"] & ~1))
    _write_at(HOOK_SITE, _encode_bl(HOOK_SITE, addrs["init"] & ~1))
    for g in GATE_SITES:
        _write_at(g, _encode_bl(g, addrs["gate"] & ~1))
    _write_at(HOOK_DIY_BRI_MUL, _encode_bl(HOOK_DIY_BRI_MUL, addrs["diy_bri_scale"] & ~1))
    for addr, _, replacement, _ in BRIGHTNESS_CONST_PATCHES:
        _write_at(addr, replacement)

    struct.pack_into("<I", out, 0, govee_crc(bytes(out[HEADER_SIZE:])))
    return bytes(out)


def check_image(patched: bytes, stock: bytes | None = None) -> list[str]:
    """Audit a patched H60B0 image. Returns a list of problems (empty = fine)."""
    problems = []
    if len(patched) <= HEADER_SIZE:
        return ["image smaller than header"]
    if len(patched) > MAX_PATCHED_SIZE:
        problems.append(
            f"patched image size {len(patched):#x} exceeds BootGuard log boundary {MAX_PATCHED_SIZE:#x}"
        )
    if struct.unpack_from("<I", patched, 0)[0] != govee_crc(patched[HEADER_SIZE:]):
        problems.append("checksum at offset 0 does not match the image")
    if struct.unpack_from("<I", patched, CHECK_WORD_OFFSET)[0] != CHECK_WORD:
        problems.append("check word at 0x58 changed")
    if stock is not None:
        if patched[4:HEADER_SIZE] != stock[4:HEADER_SIZE]:
            problems.append("header (offsets 4..0xFF) changed")
        changed = [i for i in range(4, min(len(stock), len(patched))) if patched[i] != stock[i]]
        stray = [
            i for i in changed
            if not any(off <= i < off + ln for off, ln in ALLOWED_MODIFIED_RANGES)
        ]
        if stray:
            problems.append(f"stock bytes changed outside allowed hook sites, first at {stray[0]:#x}")
        if len(patched) <= len(stock):
            problems.append("no appended patch payload found")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("image", type=Path, help="stock image (to patch) or patched image (with --check)")
    ap.add_argument("-o", "--output", type=Path, help="where to write the patched image")
    ap.add_argument("--check", action="store_true", help="verify an already patched image (checksum, header)")
    ap.add_argument("--stock", type=Path, help="with --check: also compare against this stock image")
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
    patched = patch_image(data)
    args.output.write_bytes(patched)
    crc = struct.unpack_from("<I", patched, 0)[0]
    patch_len = len(patched) - len(data)
    headroom = MAX_PATCHED_SIZE - len(patched)
    print(
        f"wrote {args.output} ({len(patched)} bytes = {len(patched):#x}, "
        f"patch +{patch_len} B, {headroom} B free before BootGuard log 0x68000/0xD1000, "
        f"govee_crc={crc:#010x})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
