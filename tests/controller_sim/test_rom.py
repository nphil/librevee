"""The controller's real mask ROM (firmware/H60B0_controller_rom_2026-12-15.bin, read over BLE) run in
Unicorn: how it picks the bank to boot, its serial-boot window, and the simulator's ROM stand-ins
checked against the ROM's own code. Skips when the ROM dump is missing.

The flash images here are built in memory (headers only) or copied from the backup; the settings
area of the backup is never read.
"""

from __future__ import annotations

import random
import struct

import pytest

import controller_patch
from controller_sim.rom import (
    HANDSHAKE_ACK, HANDSHAKE_RX, HANDSHAKE_TX, BOOT_SELECT, FLASH_WINDOW, SYSCTRL, RomBoot,
)
from controller_sim.sim import ControllerSim, load_rom_symbols

from .conftest import make_lamp

MARKER, CHECK = 0x33333333, 0x51525251
BANK_B = 0x69000


def make_flash(ver_a=2, ver_b=1, *, a_valid=True, b_valid=True, marker_a=MARKER, handshake_to=30, option=0x4F) -> bytes:
    """Two bank headers (image_size 0x69000) on erased flash; the bodies are not needed by the ROM."""
    flash = bytearray(b"\xFF" * 0x100000)

    def header(ver: int, valid: bool, marker: int) -> bytes:
        if not valid:
            return b"\xFF" * 0x100
        h = bytearray(0x100)
        struct.pack_into("<III", h, 0, 0, BANK_B, marker)
        struct.pack_into("<I", h, 0xC, 0x010306E5)
        struct.pack_into("<I", h, 0x18, ver)
        struct.pack_into("<H", h, 0x2C, option)
        h[0x4A] = handshake_to
        struct.pack_into("<I", h, 0x58, CHECK)
        return bytes(h)

    flash[0:0x100] = header(ver_a, a_valid, marker_a)
    flash[BANK_B:BANK_B + 0x100] = header(ver_b, b_valid, MARKER)
    return bytes(flash)


@pytest.fixture
def boot(rom_image):
    return lambda flash: RomBoot(rom_image, flash)


# ------------------------------------------------------------------ which bank boots
@pytest.mark.parametrize("ver_a, ver_b, bank", [
    (2, 1, "A"),            # the lamp today
    (1, 2, "B"),
    (2, 2, "A"),            # a tie keeps A
    (2, 3, "B"),            # what the update service writes: running version + 1
    (0xFFFFFFFE, 0xFFFFFFFF, "B"),   # the whole 32-bit word is compared, unsigned
    (0xFFFFFFFF, 1, "A"),
    (0, 1, "B"),
])
def test_higher_firmware_version_wins_and_a_wins_ties(boot, ver_a, ver_b, bank):
    sel = boot(make_flash(ver_a, ver_b)).locate_image()
    assert sel.header == FLASH_WINDOW and sel.bank == bank
    if bank == "B":                   # the flash window is remapped: bank A's range now shows bank B
        assert (sel.remap.base, sel.remap.size, sel.remap.target) == (FLASH_WINDOW, 0x69000, FLASH_WINDOW + BANK_B)
    else:
        assert sel.remap.target == 0


def test_invalid_bank_b_never_boots_even_with_a_higher_version(boot):
    assert boot(make_flash(1, 9, b_valid=False)).locate_image().bank == "A"


def test_bank_a_header_is_the_anchor(boot):
    """Bank B is found through bank A's header; with A invalid nothing boots, whatever B holds."""
    sel = boot(make_flash(1, 9, a_valid=False)).locate_image()
    assert sel.header == 0 and sel.bank is None


def test_rom_checks_marker_and_check_word_only_not_the_checksum(boot):
    """Bodies and checksums are never read: a bank whose body is garbage is still chosen."""
    flash = bytearray(make_flash(2, 3))
    flash[BANK_B + 0x100:BANK_B + 0x2000] = bytes(random.Random(1).randrange(256) for _ in range(0x1F00))
    assert boot(bytes(flash)).locate_image().bank == "B"
    flash = bytearray(make_flash(2, 3))
    struct.pack_into("<I", flash, BANK_B, 0xDEADBEEF)            # wrong checksum word at offset 0
    assert boot(bytes(flash)).locate_image().bank == "B"
    flash = bytearray(make_flash(2, 3))
    struct.pack_into("<I", flash, BANK_B + 0x58, 0)               # wrong check word: not an image
    assert boot(bytes(flash)).locate_image().bank == "A"
    flash = bytearray(make_flash(2, 3))
    struct.pack_into("<I", flash, BANK_B + 8, 0x11111111)         # the marker is not looked at for bank B
    assert boot(bytes(flash)).locate_image().bank == "B"


def test_first_stage_marker_in_bank_a_moves_the_application_behind_it(boot):
    """Marker 0x11111111 in bank A: bank A is a first stage and the application is the next
    4 KB-aligned image behind it; the stock lamp does not use this."""
    sel = boot(make_flash(1, 2, marker_a=0x11111111)).locate_image()
    assert sel.header == FLASH_WINDOW + BANK_B
    assert boot(make_flash(1, 2, marker_a=0x44444444)).locate_image().header == 0


def test_real_flash_backup_boots_bank_a_and_the_modelled_install_boots_bank_b(boot, flash_backup):
    assert boot(flash_backup).locate_image().bank == "A"           # 1.00.15 (version 2) beats 1.00.12 (version 1)
    flash = bytearray(flash_backup)
    flash[BANK_B + 0x18] = 3                                       # patched image installed in bank B (running + 1)
    assert boot(bytes(flash)).locate_image().bank == "B"
    flash[0x18] = 4                                                # rollback: stock written again, now to bank A
    flash[BANK_B + 0x18] = 3
    assert boot(bytes(flash)).locate_image().bank == "A"


# ------------------------------------------------------------------ serial boot window
def window(boot, flash, rx=b""):
    b = boot(flash)
    b.uart_rx[:] = rx
    result = b.call(BOOT_SELECT, max_insns=600_000)
    polls = sum(1 for f, _ in b.delay_calls if f == 0x34F4)
    return result, polls, b.resets, bytes(b.uart_tx)


def test_every_boot_announces_freqchip_and_waits_header_byte_4a_polls(boot):
    result, polls, resets, tx = window(boot, make_flash(handshake_to=30))
    assert (result, polls, resets) == (FLASH_WINDOW, 30, 0)        # then the application is started
    assert tx == HANDSHAKE_TX
    assert window(boot, make_flash(handshake_to=1))[1] == 5        # clamped to 5 ..
    assert window(boot, make_flash(handshake_to=200))[1] == 200
    assert window(boot, make_flash(handshake_to=0xFF))[1] == 250   # .. and to 250
    assert window(boot, make_flash(handshake_to=0xFE))[1] == 250


def test_handshake_can_be_skipped_only_with_0xfe_and_option_bit_9(boot):
    result, polls, resets, tx = window(boot, make_flash(handshake_to=0xFE, option=0x4F | 0x200))
    assert (result, polls, tx) == (FLASH_WINDOW, 0, b"")
    assert window(boot, make_flash(handshake_to=0xFE, option=0x4F))[1] == 250
    assert window(boot, make_flash(handshake_to=30, option=0x4F | 0x200))[1] == 30


def test_serial_magic_is_answered_and_a_wrong_first_eight_bytes_end_the_window(boot):
    b = boot(make_flash())
    polls, tx, resets = b.handshake(HANDSHAKE_RX, 30)
    assert tx == HANDSHAKE_TX + HANDSHAKE_ACK and polls == 1       # the ROM then enters its command loop
    polls, tx, _ = boot(make_flash()).handshake(b"XXXXXXXX", 30)
    assert tx == HANDSHAKE_TX and polls == 1                       # no retry within the window
    polls, tx, _ = boot(make_flash()).handshake(HANDSHAKE_RX[:4], 30)
    assert tx == HANDSHAKE_TX and polls == 30                      # a partial magic just waits


def test_no_valid_image_resets_after_each_window(boot):
    """Bank A invalid: the window is offered with the default timeout, then the ROM resets itself."""
    result, polls, resets, tx = window(boot, make_flash(a_valid=False))
    assert (result, polls, resets) == (0, 30, 1) and tx == HANDSHAKE_TX


# ------------------------------------------------------------------ the simulator's ROM stand-ins
MEMORY_HELPERS = ("__aeabi_memcpy", "__aeabi_memcpy4", "__aeabi_memcpy8", "__aeabi_memset", "__aeabi_memset4",
                  "__aeabi_memset8", "__aeabi_memclr", "__aeabi_memclr4", "__aeabi_memclr8", "_memset$wrapper",
                  "memcmp")


def _addr(name):
    return next(a for a, n in load_rom_symbols().items() if n == name)


@pytest.fixture(scope="module")
def sims(stock_image, rom_image):
    return ControllerSim(stock_image), ControllerSim(stock_image, rom=rom_image, native=MEMORY_HELPERS)


def test_memory_helper_stubs_match_the_real_rom(sims):
    rnd = random.Random(7)
    for _ in range(60):
        n = rnd.randrange(0, 70)
        src = bytes(rnd.randrange(256) for _ in range(n))
        fill = rnd.randrange(256)
        differ = n and rnd.random() < 0.5
        results = []
        for sim in sims:
            dst, s = sim.scratch(b"\xAA" * 80), sim.scratch(src + b"\0")
            sim.call(_addr("__aeabi_memcpy"), dst + 1, s, n)
            out = sim.read(dst, 80)
            sim.call(_addr("__aeabi_memset"), dst + 3, 5, fill)
            sim.call(_addr("_memset$wrapper"), dst + 20, fill ^ 0x55, 7)
            sim.call(_addr("__aeabi_memclr"), dst + 40, 9)
            other = sim.scratch(src[:-1] + bytes([src[-1] ^ 1]) if differ else src + b"\0")
            sign = sim.call(_addr("memcmp"), s, other, n) & 0xFFFFFFFF
            results.append((out, sim.read(dst, 80), (sign != 0) + (sign >> 31)))   # 0 equal, 1 greater, 2 less
        assert results[0] == results[1]


def test_stock_commands_give_the_same_result_with_the_real_memory_helpers(stock_image, rom_image):
    from .test_patch import _scenario
    stub = _scenario(make_lamp(stock_image))
    native = _scenario(make_lamp(stock_image, rom=rom_image, native=MEMORY_HELPERS))
    # The real helpers call each other and leave other values in the scratch registers, so the call
    # log is compared by function name (without the helpers); every effect on memory and registers is
    # compared exactly.
    for run in (stub, native):
        run["rom"] = [c[0] for c in run["rom"] if c[0] not in MEMORY_HELPERS]
    assert stub["rom"] and stub == native
