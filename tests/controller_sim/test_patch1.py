"""Patch 1 (tools/controller_patch.py): E3 capability report and E0 direct frames with a lease.

Everything runs in the Unicorn simulator on the patched image; nothing is flashed or sent to a lamp.
"""

from __future__ import annotations

import struct

import pytest

import controller_patch
from controller_sim.harness import (
    LED_TICK, OUT_BOTTOM, OUT_RING, OUT_RIPPLE, PWM_CEILING, PWM_CHANNELS, STATE_COPY, ZONE_BYTE,
)
from controller_sim.sim import govee_crc

from .conftest import make_lamp


# ------------------------------------------------------------------ the image
def test_patched_image_checksum_header_and_stock_bytes(stock_image, patched_image):
    assert controller_patch.check_image(patched_image, stock_image) == []
    assert struct.unpack_from("<I", patched_image, 0)[0] == govee_crc(patched_image[0x100:])
    assert patched_image[0x4:0x100] == stock_image[0x4:0x100]            # header, incl. 0x58 check word
    changed = [i for i in range(4, len(stock_image)) if stock_image[i] != patched_image[i]]
    assert changed and all(0x2D3CE <= i < 0x2D3D2 for i in changed)       # only the one retargeted bl
    assert patched_image[:len(stock_image)][0x2D3D2:] == stock_image[0x2D3D2:]
    assert len(patched_image) <= controller_patch.BANK_SIZE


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


# ------------------------------------------------------------------ stock behaviour unchanged
STOCK_FRAMES = [
    (0x88, bytes([10, 20, 30, 0x0F, 0xA0])),
    (0x88, bytes([200, 100, 50, 0x0A, 0x8C])),
    (0x88, bytes([255, 255, 255, 0x19, 0x64])),
    (0x86, b"\x01"), (0x87, b"\x01"), (0x86, b"\x00"), (0x87, b"\x00"),
    (0x88, bytes([0, 0, 0, 0x11, 0x94])),
    (0xE1, b"\x01\x02"), (0xE2, b""),                  # reserved numbers the patch does not use
    (0xE0, b"\x00" * 12),                               # E0 of the wrong length is ignored
    (0x7F, b"\x01"),                                    # unknown to both
]


def _scenario(sim):
    sim.mmio_writes.clear()
    sim.rom_calls.clear()
    sim.gpio_log.clear()
    for cmd, payload in STOCK_FRAMES:
        sim.uart(cmd, payload)
        # stand-in for the stock message consumer (not emulated): push a frame through the
        # LED library so that the PWM and pin writes of both images get compared too
        seed = (payload + bytes(5))[:5]
        sim.submit([sim.item(OUT_RING, bytes(seed[i % 3] // 4 for i in range(24))),
                    sim.item(OUT_BOTTOM, bytes(3), (seed[3], seed[4] // 2))])
        sim.run_tasks(20, steps=3)
    return {
        "mmio": [(w.addr, w.size, w.value) for w in sim.mmio_writes],
        # the patch's own allocation shifts the simulator's heap addresses: compare those as "heap"
        "rom": [(c.name, tuple("heap" if a >> 28 == 3 else a for a in c.args))
                for c in sim.rom_calls if c.name != "rwip_time_get"],
        "gpio": list(sim.gpio_log),
        "state": sim.read(STATE_COPY, 0x60),
        "zone": sim.u8(ZONE_BYTE),
        "led": sim.read(0x20003C4C, 0x180),
        "posts": list(sim.posts),
        "sent": list(sim.sent),
    }


def test_stock_commands_behave_identically_after_patching(stock_lamp, patched_lamp):
    before = _scenario(stock_lamp)
    after = _scenario(patched_lamp)
    assert before["posts"] and before["mmio"] and before["state"] != bytes(0x60)   # it did something
    assert after == before


# ------------------------------------------------------------------ E3
def test_e3_reports_version_and_patch_id(patched_lamp):
    patched_lamp.uart(0xE3)
    assert patched_lamp.sent == [(0xE3, bytes([1, 1, 1, 0xE8, 0x03]))]    # proto 1, patch 1, E0, 1000 ms


def test_stock_does_not_answer_e3(stock_lamp):
    stock_lamp.uart(0xE3)
    assert stock_lamp.sent == []


# ------------------------------------------------------------------ E0
def e0(seq=1, lease=300, ring=None, ripple=(0, 0, 0), warm=0, cold=0):
    ring = ring if ring is not None else [(0, 0, 0)] * 8
    body = b"".join(bytes(p) for p in ring)
    return struct.pack("<HH", seq, lease) + body + bytes(ripple) + bytes([warm, cold])


def prime(sim):
    """First scheduler pass: loop tasks only record their start time."""
    sim.run_tasks(20)


def test_e0_ring_ripple_bottom_on_next_tick(patched_lamp):
    sim = patched_lamp
    prime(sim)
    ring = [(i * 6 + 1, i * 6 + 2, i * 6 + 3) for i in range(8)]
    sim.uart(0xE0, e0(ring=ring, ripple=(40, 50, 7), warm=100, cold=60))
    assert sim.frame_item(OUT_RING)[2] == bytes(24)           # nothing is applied before the tick
    sim.run_tasks(20)
    assert sim.ring_slots() == ring
    assert sim.frame_item(OUT_RIPPLE) == (40, 50, bytes([40, 50, 7]))
    assert sim.frame_item(OUT_BOTTOM)[:2] == (60, 100)       # cold, warm
    for out_id, gains in ((OUT_RIPPLE, (40, 50)), (OUT_BOTTOM, (60, 100))):
        for ch, g in zip(PWM_CHANNELS[out_id], gains):
            total, high = sim.pwm_regs(ch)
            assert high == sim.expected_high(total, PWM_CEILING[out_id], g)


def test_e0_respects_stock_limits(patched_lamp):
    sim = patched_lamp
    prime(sim)
    sim.uart(0xE0, e0(ring=[(255, 255, 255)] * 8, ripple=(255, 255, 255), warm=255, cold=255))
    sim.run_tasks(20)
    assert all(sum(s) <= 150 for s in sim.ring_slots())       # LED library ring limit still applies
    assert sum(sim.frame_item(OUT_BOTTOM)[:2]) <= 255          # warm + cold never above what the mixer gives
    assert sum(sim.frame_item(OUT_RIPPLE)[:2]) <= 255
    assert sum(sim.frame_item(OUT_RIPPLE)[2]) <= 204


def test_e0_wrong_length_is_ignored(patched_lamp):
    sim = patched_lamp
    prime(sim)
    sim.uart(0xE0, e0(ring=[(9, 9, 9)] * 8)[:-1])
    sim.run_tasks(20, steps=3)
    assert sim.frame_item(OUT_RING)[2] == bytes(24)


# ------------------------------------------------------------------ lease
def test_lease_expiry_returns_to_stock(patched_lamp):
    sim = patched_lamp
    prime(sim)
    sim.uart(0xE0, e0(lease=200, ring=[(5, 6, 7)] * 8))
    sim.run_tasks(20, steps=5)                                 # 100 ms in
    assert sim.ring_slots()[0] == (5, 6, 7) and sim.posts == []
    sim.run_tasks(20, steps=8)                                 # 260 ms in: lease over
    assert sim.posts == [(5, 0x2C)]                            # stock state re-applied (same post as cmd 0x88)
    # frames are no longer forced: a stock write to the LED library now sticks
    sim.submit([sim.item(OUT_RING, bytes([1, 2, 3] * 8))])
    sim.run_tasks(20, steps=3)
    assert sim.ring_slots()[0] == (1, 2, 3)
    sim.run_tasks(20, steps=20)
    assert sim.posts == [(5, 0x2C)]                            # released once, not repeatedly


def test_new_frames_extend_the_lease_and_lease_is_capped(patched_lamp):
    sim = patched_lamp
    prime(sim)
    for _ in range(10):                                        # 10 frames, 100 ms apart, 150 ms lease each
        sim.uart(0xE0, e0(lease=150, ring=[(8, 8, 8)] * 8))
        sim.run_tasks(20, steps=5)
    assert sim.posts == []
    sim.uart(0xE0, e0(lease=65535, ring=[(8, 8, 8)] * 8))      # asks for ~65 s, gets 1000 ms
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
    sim.submit([sim.item(OUT_RING, bytes([4, 4, 4] * 8))])
    sim.run_tasks(20, steps=3)
    assert sim.ring_slots()[0] == (4, 4, 4)


def test_patch_is_idle_without_e_commands(patched_lamp):
    sim = patched_lamp
    prime(sim)
    sim.mmio_writes.clear()
    sim.rom_calls.clear()
    sim.run_tasks(20, steps=50)
    assert sim.mmio_writes == [] and sim.posts == []
