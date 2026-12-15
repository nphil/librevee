#!/usr/bin/env python3
"""Patch 2 for the H60B0 light controller firmware (FR801xH): direct frames, effect gate, mic reports.

    python tools/controller_patch.py STOCK_IMAGE -o PATCHED_IMAGE
    python tools/controller_patch.py PATCHED_IMAGE --check [--stock STOCK_IMAGE]

What it does to GoveeHomeHard_H60B0_3.05.01_1.00.15 (details: docs/devices/custom-controller-firmware.md):

* appends 0x288 bytes of Thumb code at the end of the file (flash address 0x01052A0C onward),
* retargets ONE call at the end of the UART init (the `bl` at 0x0102D3CE that registers the stock UART
  dispatcher) to the patch's init. Init registers the stock dispatcher exactly as before, then
  registers the patch's own UART callback and a 20 ms loop task through the firmware's own calls,
* retargets the five `bl` instructions that call the LED library's set function from the stock
  renderer (0x01027324, 0x010275E2, 0x01027B72, 0x01027D80, 0x01027F7C) to a gate. The gate passes the
  call straight through to the stock set function, except while an E0 lease is active, when it drops
  it (so a running stock effect cannot overwrite the direct frame between two ticks),
* recomputes the Govee checksum (u32 at file offset 0). The header (0x00..0xFF, including the check
  word 0x51525251 at 0x58) is otherwise untouched. No other stock byte changes. The stock dispatcher,
  white mixer, zone rule and update service are not touched.

UART commands (frame layout as the stock ones: 55 01 len cmd payload sum):

* E3 (any payload): reply E3 `proto u8, patch_id u8, caps u8, max_lease_ms u16` = 02 02 07 E8 03.
  caps bit 0 = E0, bit 1 = E1/E2 mic reports, bit 2 = effect gate.
* E0 `seq u16, lease_ms u16, ring 8 x RGB, ripple_a u8, ripple_b u8, warm u8, cold u8` (32 bytes):
  direct frame, applied on the next 20 ms tick through the LED library's own set call, so its
  per-output sum limits still apply. ripple_a / ripple_b are the levels of the two ripple PWM channels
  (PB6, PB7), warm / cold those of the bottom pair; each pair is limited to a sum of at most 255 (the
  second channel is cut), the sum the stock mixer never exceeds. If no E0 arrives within lease_ms
  (capped at 1000), or lease_ms = 0, the lease ends: stock frames flow again and the patch asks the
  stock light logic to re-apply the current state (the message the stock 0x88 handler posts).
* E2 (0 or 1 payload byte `flags`; bit 0 = mic reports): set (or, without payload, query) the flags.
  Reply E2 `flags u8, max_reports_per_s u8`. Default off after every reset.
* E1 (controller -> Wi-Fi, only while E2 bit 0 is set and the stock audio analysis is running):
  `level u8, beat u8, peak u8`, at most 10 per second. Fed by the stock analysis through the stock
  audio consumer list (0x01008284 / 0x01008300); no stock function is changed for it.

Needs: pip install keystone-engine
"""

from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from controller_sim.sim import govee_crc  # noqa: E402

from keystone import KS_ARCH_ARM, KS_MODE_THUMB, Ks  # noqa: E402

IMAGE_BASE = 0x01000000
STOCK_SIZE = 0x52A0C
STOCK_CRC = 0xE49531FE
BANK_SIZE = 0x69000
HEADER_SIZE = 0x100
CHECK_WORD_OFFSET = 0x58
CHECK_WORD = 0x51525251
PATCH_ID = 2
PROTO_VERSION = 2
CAPS = 0x07                       # bit 0 E0, bit 1 mic reports (E1/E2), bit 2 effect gate
MAX_LEASE_MS = 1000
E0_PAYLOAD_LEN = 32
MIC_MAX_RATE = 10                 # E1 reports per second
MIC_MIN_INTERVAL_MS = 100
MIC_LEVEL_SHIFT = 5               # E1 level = analysis level (mean |sample|, 16 bit) >> 5, capped at 255

# the one retargeted call: bl register_uart_callback(0x0102D7C5, 0) at the end of the UART init
HOOK_SITE = 0x0102D3CE
HOOK_STOCK_TARGET = 0x0100576C
# the stock renderer's calls of the LED library set function (the only callers in the image)
GATE_SITES = (0x01027324, 0x010275E2, 0x01027B72, 0x01027D80, 0x01027F7C)

# firmware functions the patch calls
REGISTER_UART_CB = 0x0100576C     # (func, ctx): add a UART frame callback; called for every frame
LOOP_TASK_REGISTER = 0x01008814   # (func, period_ms, arg)
MALLOC = 0x010013C4
MEMSET = 0x010013AC
MEMCPY = 0x010013A4
NOW_MS = 0x010013F4
LED_SET = 0x01002C58              # (items, count, duration, callback, context)
POST_STATE_CHANGED = 0x010288E0   # (5, 0x2c): what the stock 0x88 handler posts after a state change
STATE_DIRTY_FLAG = 0x20004EA8     # set to 1 by the stock handler when the post succeeded
UART_SEND = 0x0102D570            # (cmd, payload, len)
AUDIO_REGISTER = 0x01008284       # (func, ctx): add a consumer of the stock audio analysis result
AUDIO_UNREGISTER = 0x01008300     # (func)
LOOP_TASK_LIST = 0x20004564       # head of the loop task list: node {fn +0, ..., arg +0x14, next +0x18}

# patch state block (allocated once with the firmware's malloc; reached through callback context)
OFF_ACTIVE, OFF_SEQ, OFF_DEADLINE, OFF_ITEMS = 0x00, 0x02, 0x04, 0x0C
ITEM_STRIDE = 0x18
OFF_RING, OFF_RIPPLE, OFF_BOTTOM = 0x58, 0x70, 0x74
OFF_MIC_EN, OFF_BEAT, OFF_PEAK, OFF_LEVEL, OFF_LAST_SEND = 0x78, 0x79, 0x7A, 0x7B, 0x7C
STATE_SIZE = 0x88
ITEM_RING, ITEM_RIPPLE, ITEM_BOTTOM = (OFF_ITEMS + ITEM_STRIDE * i for i in range(3))


def _asm_source(cb: int, tick: int) -> dict[str, str]:
    """Assembly for each patch routine. cb, tick, reply are absolute addresses (Thumb bit included
    for code)."""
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
    init = f"""
    push {{r4, lr}}
    bl {REGISTER_UART_CB:#x}
    movs r0, #{STATE_SIZE}
    bl {MALLOC:#x}
    mov r4, r0
    cmp r4, #0
    beq.w Lout
    movs r1, #0
    movs r2, #{STATE_SIZE}
    bl {MEMSET:#x}
    movs r1, #0xff
    movs r2, #100
    movs r3, #0xff
    {''.join(items)}
    movw r0, #{cb & 0xFFFF:#x}
    movt r0, #{cb >> 16:#x}
    mov r1, r4
    bl {REGISTER_UART_CB:#x}
    movw r0, #{tick & 0xFFFF:#x}
    movt r0, #{tick >> 16:#x}
    movs r1, #20
    mov r2, r4
    bl {LOOP_TASK_REGISTER:#x}
Lout:
    pop {{r4, pc}}
"""
    # limit_pair: r0, r1 = the two white channels of a pair; keep r0 + r1 <= 255 by cutting r1
    limit = """
    adds r2, r0, r1
    cmp r2, #255
    bls Lret
    movs r1, #255
    subs r1, r1, r0
Lret:
    bx lr
"""
    # release: end a lease and ask the stock logic to re-apply the current state. r4 = state
    release = f"""
    push {{r3, lr}}
    movs r0, #0
    strb r0, [r4, #{OFF_ACTIVE}]
    movs r1, #0x2c
    movs r0, #5
    bl {POST_STATE_CHANGED:#x}
    cbz r0, Lout
    movw r3, #{STATE_DIRTY_FLAG & 0xFFFF:#x}
    movt r3, #{STATE_DIRTY_FLAG >> 16:#x}
    movs r2, #1
    strb r2, [r3]
Lout:
    pop {{r3, pc}}
"""
    return {"init": init, "limit": limit, "release": release}


def _callback_source(limit: int, release: int, reply: int, mic: int) -> str:
    return f"""
    push {{r4, r5, r6, lr}}
    ldr r4, [sp, #16]
    cmp r1, #0xe3
    beq Le3
    cmp r1, #0xe2
    beq Le2
    cmp r1, #0xe0
    bne Lout
    cmp r3, #{E0_PAYLOAD_LEN}
    bne Lout
    mov r5, r2
    ldrh r6, [r5, #2]
    cbnz r6, Llease
    bl {release:#x}
    b Lout
Llease:
    movw r0, #{MAX_LEASE_MS}
    cmp r6, r0
    it hi
    movhi r6, r0
    add r0, r4, #{OFF_RING}
    add r1, r5, #4
    movs r2, #24
    bl {MEMCPY:#x}
    ldrb r0, [r5, #28]
    ldrb r1, [r5, #29]
    bl {limit:#x}
    strb r0, [r4, #{ITEM_RIPPLE + 0xE}]
    strb r1, [r4, #{ITEM_RIPPLE + 0xF}]
    ldrb r1, [r5, #30]
    ldrb r0, [r5, #31]
    bl {limit:#x}
    strb r0, [r4, #{ITEM_BOTTOM + 0xE}]
    strb r1, [r4, #{ITEM_BOTTOM + 0xF}]
    ldrh r0, [r5]
    strh r0, [r4, #{OFF_SEQ}]
    bl {NOW_MS:#x}
    add r0, r6
    str r0, [r4, #{OFF_DEADLINE}]
    movs r0, #1
    strb r0, [r4, #{OFF_ACTIVE}]
    b Lout
Le3:
    movs r0, #0xe3
    movw r1, #{reply & 0xFFFF:#x}
    movt r1, #{reply >> 16:#x}
    movs r2, #5
    bl {UART_SEND:#x}
    b Lout
Le2:
    cmp r3, #1
    bhi Lout
    bne Le2reply
    ldrb r5, [r2]
    and r5, r5, #1
    ldrb r6, [r4, #{OFF_MIC_EN}]
    cmp r5, r6
    beq Le2reply
    cbz r5, Ldisable
    movs r0, #0
    strb r0, [r4, #{OFF_BEAT}]
    strb r0, [r4, #{OFF_PEAK}]
    str r0, [r4, #{OFF_LAST_SEND}]
    movw r0, #{mic & 0xFFFF:#x}
    movt r0, #{mic >> 16:#x}
    mov r1, r4
    bl {AUDIO_REGISTER:#x}
    cbnz r0, Le2reply
    movs r0, #1
    strb r0, [r4, #{OFF_MIC_EN}]
    b Le2reply
Ldisable:
    strb r5, [r4, #{OFF_MIC_EN}]
    movw r0, #{mic & 0xFFFF:#x}
    movt r0, #{mic >> 16:#x}
    bl {AUDIO_UNREGISTER:#x}
Le2reply:
    sub sp, #8
    ldrb r0, [r4, #{OFF_MIC_EN}]
    strb r0, [sp]
    movs r0, #{MIC_MAX_RATE}
    strb r0, [sp, #1]
    movs r0, #0xe2
    mov r1, sp
    movs r2, #2
    bl {UART_SEND:#x}
    add sp, #8
Lout:
    pop {{r4, r5, r6, pc}}
"""


def _mic_source() -> str:
    """Consumer of the stock audio analysis (called as func(result struct by value, ctx): r0-r3 and
    three stack words carry the 0x1c-byte result, the fourth stack word is the ctx = state block).
    result[0] bit 1 = beat, the u16 at result + 0x12 = level (mean |sample| of the last 256)."""
    return f"""
    push {{r4, r5, r6, lr}}
    ldr r4, [sp, #28]
    ldrb r1, [r4, #{OFF_MIC_EN}]
    cbz r1, Lout
    ldr r1, [sp, #16]
    lsrs r1, r1, #16
    lsrs r1, r1, #{MIC_LEVEL_SHIFT}
    cmp r1, #255
    it hi
    movhi r1, #255
    strb r1, [r4, #{OFF_LEVEL}]
    ldrb r2, [r4, #{OFF_PEAK}]
    cmp r1, r2
    it hi
    strbhi r1, [r4, #{OFF_PEAK}]
    tst r0, #2
    beq Lnobeat
    movs r2, #1
    strb r2, [r4, #{OFF_BEAT}]
Lnobeat:
    bl {NOW_MS:#x}
    ldr r1, [r4, #{OFF_LAST_SEND}]
    subs r2, r0, r1
    cmp r2, #{MIC_MIN_INTERVAL_MS}
    blo Lout
    str r0, [r4, #{OFF_LAST_SEND}]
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
Lout:
    pop {{r4, r5, r6, pc}}
"""


def _gate_source(tick: int) -> str:
    """Stands in for the LED library set function at the stock renderer's call sites. Finds the patch
    state through the loop task list (the node whose fn is `tick`; its arg is the state block); while a
    lease is active it returns 0 without calling the set function, otherwise it tail-calls it with
    the caller's registers and stack untouched."""
    return f"""
    push {{r0, r1, r2, r3, r4, lr}}
    movw r2, #{tick & 0xFFFF:#x}
    movt r2, #{tick >> 16:#x}
    movw r3, #{LOOP_TASK_LIST & 0xFFFF:#x}
    movt r3, #{LOOP_TASK_LIST >> 16:#x}
    ldr r3, [r3]
Lloop:
    cbz r3, Lpass
    ldr r0, [r3]
    cmp r0, r2
    beq Lfound
    ldr r3, [r3, #0x18]
    b Lloop
Lfound:
    ldr r3, [r3, #0x14]
    ldrb r0, [r3, #{OFF_ACTIVE}]
    cbnz r0, Ldrop
Lpass:
    pop {{r0, r1, r2, r3, r4, lr}}
    b.w {LED_SET:#x}
Ldrop:
    movs r0, #0
    add sp, #16
    pop {{r4, pc}}
"""


def _tick_source(release: int) -> str:
    return f"""
    push {{r4, lr}}
    mov r4, r0
    ldrb r0, [r4, #{OFF_ACTIVE}]
    cbz r0, Lout
    bl {NOW_MS:#x}
    ldr r1, [r4, #{OFF_DEADLINE}]
    subs r0, r0, r1
    bpl Lexpire
    sub sp, #8
    movs r0, #0
    str r0, [sp]
    add r0, r4, #{OFF_ITEMS}
    movs r1, #3
    movs r2, #0
    movs r3, #0
    bl {LED_SET:#x}
    add sp, #8
    b Lout
Lexpire:
    bl {release:#x}
Lout:
    pop {{r4, pc}}
"""


def _assemble(src: str, addr: int) -> bytes:
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    enc, _ = ks.asm(src, addr)
    return bytes(enc)


def build_patch(base: int) -> tuple[bytes, dict[str, int]]:
    """Assemble the patch for flash address `base`. Returns (code, {routine: Thumb address})."""

    def layout(addrs: dict[str, int]) -> tuple[bytes, dict[str, int]]:
        # routines in a fixed order; each is padded to a multiple of 4
        reply = bytes([PROTO_VERSION, PATCH_ID, CAPS, MAX_LEASE_MS & 0xFF, MAX_LEASE_MS >> 8])
        parts: list[bytes] = []
        cursor = base
        out: dict[str, int] = {}

        def place(name: str, builder) -> None:
            nonlocal cursor
            out[name] = cursor | 1
            blob = builder(cursor)
            blob += b"\0" * (-len(blob) % 4)
            parts.append(blob)
            cursor += len(blob)

        a = _asm_source(addrs["cb"], addrs["tick"])
        place("limit", lambda at: _assemble(a["limit"], at))
        place("release", lambda at: _assemble(a["release"], at))
        place("mic", lambda at: _assemble(_mic_source(), at))
        place("cb", lambda at: _assemble(
            _callback_source(addrs["limit"] & ~1, addrs["release"] & ~1, addrs["reply"], addrs["mic"]), at))
        place("tick", lambda at: _assemble(_tick_source(addrs["release"] & ~1), at))
        place("gate", lambda at: _assemble(_gate_source(addrs["tick"]), at))
        place("init", lambda at: _assemble(a["init"], at))
        out["reply"] = cursor
        parts.append(reply + b"\0" * (-len(reply) % 4))
        return b"".join(parts), out

    # pass 1 with placeholder addresses fixes every routine's size, pass 2 uses the real ones
    placeholder = {k: base | 1 for k in ("cb", "tick", "limit", "release", "reply", "mic", "gate")}
    _, addrs = layout(placeholder)
    code, addrs2 = layout(addrs)
    assert addrs2 == addrs, "patch layout changed between passes"
    return code, addrs


def _encode_bl(site: int, target: int) -> bytes:
    return _assemble(f"bl {target:#x}", site)


def find_bl_sites(image: bytes, target: int) -> list[int]:
    """Flash addresses of every Thumb-2 `bl target` in the image (halfword scan; data can match by
    chance, so callers compare against the known list)."""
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
    if len(stock) != STOCK_SIZE:
        raise ValueError(f"unexpected image size {len(stock):#x}, expected {STOCK_SIZE:#x}")
    if struct.unpack_from("<I", stock, CHECK_WORD_OFFSET)[0] != CHECK_WORD:
        raise ValueError("header check word 0x51525251 not found at 0x58")
    if struct.unpack_from("<I", stock, 0)[0] != STOCK_CRC or govee_crc(stock[HEADER_SIZE:]) != STOCK_CRC:
        raise ValueError("not the stock 3.05.01_1.00.15 image (checksum mismatch)")
    site = HOOK_SITE - IMAGE_BASE
    if stock[site:site + 4] != _encode_bl(HOOK_SITE, HOOK_STOCK_TARGET):
        raise ValueError("hook site does not hold the expected bl")
    for g in GATE_SITES:
        if stock[g - IMAGE_BASE:g - IMAGE_BASE + 4] != _encode_bl(g, LED_SET):
            raise ValueError(f"gate site {g:#x} does not hold the expected bl to the LED set function")

    base = IMAGE_BASE + len(stock)          # first free address after the image
    code, addrs = build_patch(base)
    out = bytearray(stock) + code
    if len(out) > BANK_SIZE:
        raise ValueError("patch does not fit in the bank")
    out[site:site + 4] = _encode_bl(HOOK_SITE, addrs["init"] & ~1)
    for g in GATE_SITES:
        out[g - IMAGE_BASE:g - IMAGE_BASE + 4] = _encode_bl(g, addrs["gate"] & ~1)
    struct.pack_into("<I", out, 0, govee_crc(bytes(out[HEADER_SIZE:])))
    return bytes(out)


def check_image(patched: bytes, stock: bytes | None = None) -> list[str]:
    """Return a list of problems (empty = fine)."""
    problems = []
    if struct.unpack_from("<I", patched, 0)[0] != govee_crc(patched[HEADER_SIZE:]):
        problems.append("checksum at offset 0 does not match the image")
    if struct.unpack_from("<I", patched, CHECK_WORD_OFFSET)[0] != CHECK_WORD:
        problems.append("check word at 0x58 changed")
    if stock is not None:
        if patched[4:HEADER_SIZE] != stock[4:HEADER_SIZE]:
            problems.append("header (offsets 4..0xFF) changed")
        allowed = [HOOK_SITE - IMAGE_BASE, *(g - IMAGE_BASE for g in GATE_SITES)]
        changed = [i for i in range(4, len(stock)) if patched[i] != stock[i]]
        stray = [i for i in changed if not any(a <= i < a + 4 for a in allowed)]
        if stray:
            problems.append(f"stock bytes changed outside the hook and gate sites, first at {stray[0]:#x}")
        if len(patched) > BANK_SIZE:
            problems.append("image larger than the bank")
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
        print("OK" if not problems else "\n".join(problems))
        return 1 if problems else 0
    if not args.output:
        ap.error("-o/--output is required when patching")
    patched = patch_image(data)
    args.output.write_bytes(patched)
    print(f"wrote {args.output} ({len(patched)} bytes, checksum {struct.unpack_from('<I', patched, 0)[0]:#010x})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
