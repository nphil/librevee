#!/usr/bin/env python3
"""Patch 1 for the H60B0 light controller firmware (FR801xH): direct frames over UART.

    python tools/controller_patch.py STOCK_IMAGE -o PATCHED_IMAGE
    python tools/controller_patch.py PATCHED_IMAGE --check

What it does to GoveeHomeHard_H60B0_3.05.01_1.00.15 (details: docs/devices/custom-controller-firmware.md):

* appends about 0x150 bytes of Thumb code at the end of the file (flash address 0x01052A0C onward),
* retargets ONE call: the `bl` at 0x0102D3CE that registers the stock UART dispatcher now goes to
  the patch's init. Init registers the stock dispatcher exactly as before, then registers the
  patch's own UART callback and a 20 ms loop task through the firmware's own registration calls,
* recomputes the Govee checksum (u32 at file offset 0). The header (0x00..0xFF, including the check
  word 0x51525251 at 0x58) is otherwise untouched. No stock code or data byte other than that one
  `bl` changes. The stock dispatcher, white mixer, zone rule and update service are not touched.

New UART commands (frame layout as the stock ones: 55 01 len cmd payload sum):

* E3 (any payload): reply E3 `proto u8, patch_id u8, caps u8, max_lease_ms u16` = 01 01 01 E8 03.
* E0 `seq u16, lease_ms u16, ring 8 x RGB, ripple 3 bytes, warm u8, cold u8` (33 bytes): direct frame.
  Applied on the next 20 ms tick through the LED library's own set call, so its per-output sum limits
  still apply. The two white pairs are limited to warm + cold <= 255 (the second channel is cut), which is the sum the stock
  mixer never exceeds. If no E0 arrives within lease_ms (capped at 1000), or lease_ms = 0, the lease
  ends and the patch asks the stock light logic to re-apply the current state (the same message the
  stock 0x88 handler posts).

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
PATCH_ID = 1
PROTO_VERSION = 1
MAX_LEASE_MS = 1000
E0_PAYLOAD_LEN = 33

# the one retargeted call: bl register_uart_callback(0x0102D7C5, 0) at the end of the UART init
HOOK_SITE = 0x0102D3CE
HOOK_STOCK_TARGET = 0x0100576C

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

# patch state block (allocated once with the firmware's malloc; reached through callback context)
OFF_ACTIVE, OFF_SEQ, OFF_DEADLINE, OFF_ITEMS = 0x00, 0x02, 0x04, 0x0C
ITEM_STRIDE = 0x18
OFF_RING, OFF_RIPPLE, OFF_BOTTOM = 0x58, 0x70, 0x74
STATE_SIZE = 0x78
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


def _callback_source(limit: int, release: int, reply: int) -> str:
    return f"""
    push {{r4, r5, r6, lr}}
    ldr r4, [sp, #16]
    cmp r1, #0xe3
    beq Le3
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
    strb r0, [r4, #{OFF_RIPPLE}]
    ldrb r1, [r5, #29]
    strb r1, [r4, #{OFF_RIPPLE + 1}]
    ldrb r2, [r5, #30]
    strb r2, [r4, #{OFF_RIPPLE + 2}]
    bl {limit:#x}
    strb r0, [r4, #{ITEM_RIPPLE + 0xE}]
    strb r1, [r4, #{ITEM_RIPPLE + 0xF}]
    ldrb r1, [r5, #31]
    ldrb r0, [r5, #32]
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
Lout:
    pop {{r4, r5, r6, pc}}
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
        reply = bytes([PROTO_VERSION, PATCH_ID, 0x01, MAX_LEASE_MS & 0xFF, MAX_LEASE_MS >> 8])
        parts: list[tuple[str, bytes]] = []
        cursor = base
        out: dict[str, int] = {}

        def place(name: str, builder) -> None:
            nonlocal cursor
            out[name] = cursor | 1
            blob = builder(cursor)
            blob += b"\0" * (-len(blob) % 4)
            parts.append((name, blob))
            cursor += len(blob)

        a = _asm_source(addrs["cb"], addrs["tick"])
        place("limit", lambda at: _assemble(a["limit"], at))
        place("release", lambda at: _assemble(a["release"], at))
        place("cb", lambda at: _assemble(_callback_source(addrs["limit"] & ~1, addrs["release"] & ~1, addrs["reply"]), at))
        place("tick", lambda at: _assemble(_tick_source(addrs["release"] & ~1), at))
        place("init", lambda at: _assemble(a["init"], at))
        out["reply"] = cursor
        parts.append(("reply", reply + b"\0" * (-len(reply) % 4)))
        return b"".join(b for _, b in parts), out

    # pass 1 with placeholder addresses fixes every routine's size, pass 2 uses the real ones
    placeholder = {k: base | 1 for k in ("cb", "tick", "limit", "release", "reply")}
    _, addrs = layout(placeholder)
    code, addrs2 = layout(addrs)
    assert addrs2 == addrs, "patch layout changed between passes"
    return code, addrs


def _encode_bl(site: int, target: int) -> bytes:
    return _assemble(f"bl {target:#x}", site)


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

    base = IMAGE_BASE + len(stock)          # first free address after the image
    code, addrs = build_patch(base)
    out = bytearray(stock) + code
    if len(out) > BANK_SIZE:
        raise ValueError("patch does not fit in the bank")
    out[site:site + 4] = _encode_bl(HOOK_SITE, addrs["init"] & ~1)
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
        changed = [i for i in range(len(stock)) if i >= 4 and patched[i] != stock[i]]
        site = HOOK_SITE - IMAGE_BASE
        stray = [i for i in changed if not site <= i < site + 4]
        if stray:
            problems.append(f"stock bytes changed outside the hook site, first at {stray[0]:#x}")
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
