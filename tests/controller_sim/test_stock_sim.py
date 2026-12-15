"""The stock light-controller image, run in the Unicorn simulator (no device involved).

What these tests prove is limited to what the simulator runs: the firmware's own mixer, zone
setter, UART dispatcher and LED library. Electrical output, timing on the real chip and the
firmware's message-queue layer are not covered (docs/devices/custom-controller-firmware.md).
"""

from __future__ import annotations

import struct

import pytest

from controller_sim.harness import (
    OUT_BOTTOM, OUT_RING, OUT_RIPPLE, PWM_CEILING, PWM_CHANNELS, STATE_COPY, ZONE_BOTTOM,
    ZONE_RING, ZONE_RIPPLE,
)
from controller_sim.sim import govee_crc

from .conftest import make_lamp


def test_stock_checksum_matches_govee_crc(stock_image):
    assert struct.unpack_from("<I", stock_image, 0)[0] == govee_crc(stock_image[0x100:]) == 0xE49531FE
    assert struct.unpack_from("<I", stock_image, 0x58)[0] == 0x51525251


@pytest.fixture(scope="module")
def booted(stock_image):
    from controller_sim.harness import LampSim

    sim = LampSim(stock_image)
    sim.boot_led()
    return sim


@pytest.mark.parametrize("cct", [2700, 3300, 4000, 5200, 6500])
@pytest.mark.parametrize("zone", [1, 2], ids=["ripple", "bottom"])   # mixer zone index (not the mask)
def test_mixer_matches_doc_formula(booted, cct, zone):
    """cold = (CCT - 2700) * 255 / 3800, warm = (6500 - CCT) * 255 / 3800, no colour."""
    out = booted.mixer(cct, zone)
    assert tuple(out[:3]) == (0, 0, 0)
    assert out[3] == (cct - 2700) * 255 // 3800   # cold
    assert out[4] == (6500 - cct) * 255 // 3800   # warm


def test_4000k_gives_expected_warm_cold_duty(stock_image):
    """4000 K: cold 87, warm 167; duty = ceiling * byte / 255 on the two PWM pairs."""
    sim = make_lamp(stock_image)
    out = sim.mixer(4000, 2)
    cold, warm = out[3], out[4]
    assert (cold, warm) == (87, 167)
    sim.submit([sim.item(OUT_RIPPLE, bytes(3), (cold, warm)), sim.item(OUT_BOTTOM, bytes(3), (cold, warm))])
    for out_id in (OUT_RIPPLE, OUT_BOTTOM):
        for ch, byte in zip(PWM_CHANNELS[out_id], (cold, warm)):
            total, high = sim.pwm_regs(ch)
            assert total == 3200                       # 15 kHz at 48 MHz
            assert high == sim.expected_high(total, PWM_CEILING[out_id], byte)
            duty = PWM_CEILING[out_id] * byte // 255   # of 2400 counts
            assert sim.pwm_duty(ch) == pytest.approx(duty, abs=1)
    # bottom: 2399 * 87 / 255 = 818 and 2399 * 167 / 255 = 1571 counts
    assert [sim.pwm_duty(c) for c in PWM_CHANNELS[OUT_BOTTOM]] == [818, 1571]


# zone byte bits: 1 ring, 2 ripple, 4 bottom. (state before, zone switched on) -> state after
ZONE_TABLE = [
    (0b000, ZONE_RING, 0b001), (0b000, ZONE_RIPPLE, 0b010), (0b000, ZONE_BOTTOM, 0b100),
    (0b001, ZONE_RIPPLE, 0b011), (0b001, ZONE_BOTTOM, 0b101),
    (0b010, ZONE_RING, 0b011), (0b010, ZONE_BOTTOM, 0b110),
    (0b011, ZONE_BOTTOM, 0b101),   # ring + ripple on, bottom wanted: ripple is switched off
    (0b100, ZONE_RING, 0b101), (0b100, ZONE_RIPPLE, 0b110),
    (0b101, ZONE_RIPPLE, 0b011),   # ring + bottom on, ripple wanted: bottom is switched off
    (0b110, ZONE_RING, 0b011),     # ripple + bottom on, ring wanted: bottom is switched off
]


@pytest.mark.parametrize("before,zone,after", ZONE_TABLE)
def test_zone_rule_transitions(booted, before, zone, after):
    booted.set_zone_state(before)
    booted.zone_set(zone, True)
    assert booted.zone_state() == after


def test_never_all_three_zones_on(booted):
    for before in range(8):
        for zone in (ZONE_RING, ZONE_RIPPLE, ZONE_BOTTOM):
            booted.set_zone_state(before)
            booted.zone_set(zone, True)
            assert booted.zone_state() != 0b111, (before, zone)


def test_uart_colour_frame_reaches_light_state(stock_lamp):
    """Stock cmd 0x88 (r, g, b, cct) updates the device light state and posts 'state changed'.
    Past this point the stock firmware hands the state to its message queue, which the
    simulator does not run; the ring slots are checked through the LED library below."""
    stock_lamp.uart(0x88, bytes([10, 20, 30, 0x0F, 0xA0]))   # 4000 K
    state = stock_lamp.read(STATE_COPY, 0x60)
    for zone in range(9):
        assert struct.unpack_from("<H", state, 6 + 2 * zone)[0] == 4000
        assert tuple(state[0x24 + 3 * zone:0x27 + 3 * zone]) == (10, 20, 30)
    assert stock_lamp.posts == [(5, 0x2C)]


def test_led_library_ring_slots_and_caps(stock_lamp):
    ring = bytes([10, 20, 30] * 8)
    stock_lamp.submit([stock_lamp.item(OUT_RING, ring)])
    assert stock_lamp.ring_slots() == [(10, 20, 30)] * 8
    # the library limits each ring slot to a channel sum of 150
    stock_lamp.submit([stock_lamp.item(OUT_RING, bytes([255] * 24))])
    assert all(sum(slot) <= 150 for slot in stock_lamp.ring_slots())
    assert stock_lamp.ring_slots()[0] == (50, 50, 50)
