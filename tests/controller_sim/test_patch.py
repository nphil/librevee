"""Patch 2 (tools/controller_patch.py): E3 capability report, E0 direct frames with a lease, the
effect gate, E2/E1 microphone reports.

Everything runs in the Unicorn simulator on the patched image; nothing is flashed or sent to a lamp.
"""

from __future__ import annotations

import math
import struct

import pytest

import controller_patch
from controller_sim.harness import (
    LED_SET, OUT_BOTTOM, OUT_RING, OUT_RIPPLE, PWM_CEILING, PWM_CHANNELS, STATE_COPY, ZONE_BYTE,
)
from controller_sim.sim import govee_crc

from .conftest import make_lamp


# ------------------------------------------------------------------ the image
def _sites():
    return [controller_patch.HOOK_SITE - controller_patch.IMAGE_BASE,
            *(g - controller_patch.IMAGE_BASE for g in controller_patch.GATE_SITES)]


def test_patched_image_checksum_header_and_stock_bytes(stock_image, patched_image):
    assert controller_patch.check_image(patched_image, stock_image) == []
    assert struct.unpack_from("<I", patched_image, 0)[0] == govee_crc(patched_image[0x100:])
    assert patched_image[0x4:0x100] == stock_image[0x4:0x100]            # header, incl. 0x58 check word
    changed = [i for i in range(4, len(stock_image)) if stock_image[i] != patched_image[i]]
    assert changed and all(any(a <= i < a + 4 for a in _sites()) for i in changed)   # six retargeted bl only
    assert patched_image[len(stock_image):][:1] != b""                    # the patch is appended
    assert len(patched_image) <= controller_patch.BANK_SIZE


def test_gate_sites_are_every_stock_call_of_the_led_set_function(stock_image, patched_image):
    stock_sites = controller_patch.find_bl_sites(stock_image, LED_SET)
    assert stock_sites == list(controller_patch.GATE_SITES)              # nothing else reaches the LED library
    left = controller_patch.find_bl_sites(patched_image, LED_SET)
    assert len(left) == 1 and left[0] >= 0x01000000 + len(stock_image)   # only the patch's own tick call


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
    (0xE1, b"\x01\x02"), (0xE4, b""),                  # E1 is controller -> Wi-Fi only; E4 is unused
    (0xE0, b"\x00" * 12), (0xE0, b"\x00" * 33),        # E0 of the wrong length is ignored (also the old 33-byte form)
    (0xE2, b"\x01\x02"),                               # E2 with more than one payload byte is ignored
    (0x7F, b"\x01"),                                    # unknown to both
]


def _scenario(sim):
    sim.mmio_writes.clear()
    sim.rom_calls.clear()
    sim.gpio_log.clear()
    sim.sent.clear()
    sim.mic_setup()
    sim.call(0x01008285, 0x01028993, 0)          # a stock-style audio consumer (here: a bare "return"),
    #                                              which also starts the stock audio analysis task
    for n, (cmd, payload) in enumerate(STOCK_FRAMES):
        sim.uart(cmd, payload)
        # stand-in for the stock message consumer (not emulated): push a frame through the LED
        # library, the way the stock renderer does, so that the PWM and pin writes get compared too
        seed = (payload + bytes(5))[:5]
        sim.submit([sim.item(OUT_RING, bytes(seed[i % 3] // 4 for i in range(24))),
                    sim.item(OUT_BOTTOM, bytes(3), (seed[3], seed[4] // 2))], entry=sim.render_entry())
        sim.mic_feed(sine(300 + 900 * (n % 4)))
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
        # analysis state without its history-buffer pointer (a heap address, shifted by the patch)
        "audio": sim.read(0x20004530, 4) + sim.read(0x20004538, 0x14),
        "posts": list(sim.posts),
        "sent": list(sim.sent),
    }


def sine(amp, n=256, freq=0.05):
    return [int(amp * math.sin(2 * math.pi * freq * i)) for i in range(n)]


def test_stock_commands_behave_identically_after_patching(stock_lamp, patched_lamp):
    """Same frames, same LED writes, same audio analysis, with the patch's E2 reports off (default)."""
    before = _scenario(stock_lamp)
    after = _scenario(patched_lamp)
    assert before["posts"] and before["mmio"] and before["state"] != bytes(0x60)   # it did something
    assert any(r[0] == "ke_malloc" for r in before["rom"])                         # the audio analysis ran
    assert after == before


# ------------------------------------------------------------------ E3
def test_e3_reports_version_and_patch_id(patched_lamp):
    patched_lamp.uart(0xE3)
    assert patched_lamp.sent == [(0xE3, bytes([2, 2, 7, 0xE8, 0x03]))]    # proto 2, patch 2, E0+mic+gate, 1000 ms


def test_stock_does_not_answer_e3(stock_lamp):
    stock_lamp.uart(0xE3)
    assert stock_lamp.sent == []


# ------------------------------------------------------------------ E0
def e0(seq=1, lease=300, ring=None, ripple=(0, 0), warm=0, cold=0):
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
    sim.uart(0xE0, e0(ring=ring, ripple=(40, 50), warm=100, cold=60))
    assert sim.frame_item(OUT_RING)[2] == bytes(24)           # nothing is applied before the tick
    sim.run_tasks(20)
    assert sim.ring_slots() == ring
    assert sim.frame_item(OUT_RIPPLE) == (40, 50, bytes(3))   # the two ripple channels: PB6 (a), PB7 (b)
    assert sim.frame_item(OUT_BOTTOM)[:2] == (60, 100)       # cold, warm
    for out_id, gains in ((OUT_RIPPLE, (40, 50)), (OUT_BOTTOM, (60, 100))):
        for ch, g in zip(PWM_CHANNELS[out_id], gains):
            total, high = sim.pwm_regs(ch)
            assert high == sim.expected_high(total, PWM_CEILING[out_id], g)


def test_e0_respects_stock_limits(patched_lamp):
    sim = patched_lamp
    prime(sim)
    sim.uart(0xE0, e0(ring=[(255, 255, 255)] * 8, ripple=(255, 255), warm=255, cold=255))
    sim.run_tasks(20)
    assert all(sum(s) <= 150 for s in sim.ring_slots())       # LED library ring limit still applies
    assert sum(sim.frame_item(OUT_BOTTOM)[:2]) <= 255          # warm + cold never above what the mixer gives
    assert sum(sim.frame_item(OUT_RIPPLE)[:2]) <= 255


def test_e0_wrong_length_is_ignored(patched_lamp):
    sim = patched_lamp
    prime(sim)
    sim.uart(0xE0, e0(ring=[(9, 9, 9)] * 8)[:-1])
    sim.uart(0xE0, e0(ring=[(9, 9, 9)] * 8) + b"\0")          # the 33-byte layout of patch 1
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


# ------------------------------------------------------------------ effect gate
STOCK_EFFECT_FRAME = [lambda sim: sim.item(OUT_RING, bytes([20, 21, 22] * 8)),
                      lambda sim: sim.item(OUT_BOTTOM, bytes(3), (90, 91))]


def effect_frame(sim):
    """What a running stock effect does every frame: call the LED set function the way the stock
    renderer does (through render_entry), here with ring (20,21,22) and bottom (90, 91)."""
    sim.submit([f(sim) for f in STOCK_EFFECT_FRAME], entry=sim.render_entry())


def test_renderer_writes_pass_through_when_no_lease(stock_lamp, patched_lamp):
    for sim in (stock_lamp, patched_lamp):
        prime(sim)
        effect_frame(sim)
        assert sim.ring_slots()[0] == (20, 21, 22)
        assert sim.frame_item(OUT_BOTTOM)[:2] == (90, 91)


def test_running_effect_cannot_overwrite_a_direct_frame(patched_lamp):
    """The stock effect keeps rendering between two 20 ms ticks; during the lease its writes are dropped."""
    sim = patched_lamp
    prime(sim)
    sim.uart(0xE0, e0(lease=200, ring=[(5, 6, 7)] * 8, warm=100, cold=60))
    sim.run_tasks(20)
    for _ in range(4):
        effect_frame(sim)                                       # effect writes between our ticks
        assert sim.ring_slots()[0] == (5, 6, 7)
        assert sim.frame_item(OUT_BOTTOM)[:2] == (60, 100)
        sim.run_tasks(20)
    sim.run_tasks(20, steps=8)                                  # lease over
    effect_frame(sim)                                           # the effect is back, nothing re-armed
    assert sim.ring_slots()[0] == (20, 21, 22)
    assert sim.frame_item(OUT_BOTTOM)[:2] == (90, 91)


def test_gate_passes_arguments_and_result_of_the_set_function(stock_lamp, patched_lamp):
    results = []
    for sim in (stock_lamp, patched_lamp):
        prime(sim)
        sim.uart(0xE0, e0(lease=0)) if sim is patched_lamp else None   # a released lease is not active
        results.append(sim.submit([sim.item(OUT_RING, bytes([255] * 24))], entry=sim.render_entry()))
    assert results[0] == results[1]
    assert stock_lamp.read(0x20003C4C, 0x30) == patched_lamp.read(0x20003C4C, 0x30)


# ------------------------------------------------------------------ E2 / E1 microphone reports
def mic_on(sim, flags=1):
    prime(sim)
    sim.mic_setup()
    sim.uart(0xE2, bytes([flags]))
    sim.sent.clear()


def feed_and_run(sim, amps):
    """One 20 ms tick per entry: 256 fresh samples at that amplitude, then the loop tasks.
    Returns [(tick, level, beat, peak)] for every E1 frame sent."""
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
    assert sim.sent[-1] == (0xE2, bytes([0, 10]))              # off, at most 10 reports per second
    sim.uart(0xE2, b"\x01")
    assert sim.sent[-1] == (0xE2, bytes([1, 10]))
    sim.uart(0xE2, b"\xff")                                    # only bit 0 exists; the rest is ignored
    assert sim.sent[-1] == (0xE2, bytes([1, 10]))
    sim.uart(0xE2, b"\x00")
    assert sim.sent[-1] == (0xE2, bytes([0, 10]))


def test_no_reports_unless_enabled(patched_lamp):
    sim = patched_lamp
    mic_on(sim, flags=0)
    sim.call(0x01008285, 0x01028993, 0)                        # a stock consumer keeps the analysis running
    assert feed_and_run(sim, [3000] * 40) == []


def test_mic_reports_follow_the_stock_analysis_and_are_rate_limited(patched_lamp):
    sim = patched_lamp
    mic_on(sim)
    reports = feed_and_run(sim, [3000] * 100)                  # 2 s
    assert 15 <= len(reports) <= 20                            # one per 100 ms, never more than 10 per second
    ticks = [r[0] for r in reports]
    assert all(b - a >= 5 for a, b in zip(ticks, ticks[1:]))   # 5 ticks x 20 ms between reports
    samples = sine(3000)
    expected = min(255, (sum(abs(x) for x in samples) >> 8) >> controller_patch.MIC_LEVEL_SHIFT)
    assert {r[1] for r in reports[1:]} == {expected}           # the level is the stock analysis' own value
    assert {r[2] for r in reports[2:]} == {0}                  # steady tone: no beat after the start-up
    assert {r[3] for r in reports[1:]} == {expected}


def test_quiet_vs_loud_level_and_peak_and_beat(patched_lamp):
    sim = patched_lamp
    mic_on(sim)
    amps = [300] * 40 + [12000] + [300] * 29 + [12000] * 20 + [300] * 20
    reports = feed_and_run(sim, amps)
    quiet = [r for r in reports if r[0] < 40][1:]
    assert quiet and all(r[1] == 5 and r[3] == 5 for r in quiet)
    spike = [r for r in reports if 40 < r[0] <= 45]
    assert len(spike) == 1 and spike[0][1:] == (5, 1, 236)     # one loud tick: level low now, beat seen, peak kept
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
    assert sim.u32(0x2000454C) == 0                            # the stock consumer list is empty again
    sim.uart(0xE2, b"\x01")                                    # and it can be switched on again
    sim.sent.clear()
    assert feed_and_run(sim, [3000] * 20)
