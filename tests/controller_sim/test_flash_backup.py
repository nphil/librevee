"""The patch against the real flash backup of the lamp's controller (firmware/ is git-ignored; these
tests skip when the backup is missing). Only reads the two image banks; the settings area and the
rest of the backup are never inspected.

The "install" here is a model of docs/devices/custom-controller-firmware.md section 4 (BLE update
writes the inactive bank and gives it firmware_version = running + 1). Which bank the ROM boots
(the higher firmware_version) has not been verified against a ROM dump; the model states the rule,
it does not prove it.
"""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

import controller_patch
from controller_sim.sim import govee_crc

ROOT = Path(__file__).resolve().parents[2]
FLASH_PATH = ROOT / "firmware/H60B0_controller_flash_full_2026-12-15.bin"
BANK_A, BANK_B, BANK_END = 0x0, 0x69000, 0xD2000
VERSION_OFFSET = 0x18


@pytest.fixture(scope="module")
def flash() -> bytes:
    if not FLASH_PATH.exists():
        pytest.skip(f"flash backup not present: {FLASH_PATH.relative_to(ROOT)}")
    data = FLASH_PATH.read_bytes()
    assert len(data) == 0x100000
    return data


def header(bank: bytes) -> tuple[int, int, int]:
    """(crc, image_size, firmware_version) of a bank image."""
    crc, size = struct.unpack_from("<II", bank, 0)[0], struct.unpack_from("<I", bank, 0x0C)[0]
    return crc, size, bank[VERSION_OFFSET]


def test_bank_a_is_stock_1_00_15_and_patch_targets_its_layout(flash, stock_image):
    a = flash[BANK_A:BANK_B]
    crc, _size, version = header(a)
    assert crc == govee_crc(a[0x100:controller_patch.STOCK_SIZE]) == controller_patch.STOCK_CRC
    assert version == 2                                          # the lamp bumped it when 1.00.15 was installed
    stock_in_flash = bytearray(a[:controller_patch.STOCK_SIZE])
    assert stock_in_flash[VERSION_OFFSET] == 2 and stock_image[VERSION_OFFSET] != 2
    stock_in_flash[VERSION_OFFSET] = stock_image[VERSION_OFFSET]
    assert bytes(stock_in_flash) == stock_image                  # same bytes as the captured OTA file
    # the free space after the image, where the patch is appended, is erased flash
    assert set(a[controller_patch.STOCK_SIZE:]) == {0xFF}


def test_patch_applies_to_the_image_as_found_in_flash(flash, stock_image):
    a = flash[BANK_A:BANK_A + controller_patch.STOCK_SIZE]
    patched_flash = controller_patch.patch_image(a)
    assert patched_flash[VERSION_OFFSET] == a[VERSION_OFFSET]    # version byte untouched
    assert controller_patch.check_image(patched_flash, a) == []
    patched_file = controller_patch.patch_image(stock_image)
    assert patched_flash[:VERSION_OFFSET] == patched_file[:VERSION_OFFSET]
    assert patched_flash[VERSION_OFFSET + 1:] == patched_file[VERSION_OFFSET + 1:]   # crc skips the header


def test_patch_refuses_the_older_bank_b_image(flash):
    b = flash[BANK_B:BANK_B + 337488]
    assert header(b)[2] == 1                                     # 1.00.12
    with pytest.raises(ValueError):
        controller_patch.patch_image(b)


def test_install_into_the_inactive_bank_keeps_the_stock_fallback(flash, stock_image):
    patched = controller_patch.patch_image(stock_image)
    assert len(patched) <= BANK_END - BANK_B                     # fits the bank, never reaches 0xD2000
    a_ver, b_ver = flash[BANK_A + VERSION_OFFSET], flash[BANK_B + VERSION_OFFSET]
    running = max(a_ver, b_ver)
    inactive = BANK_B if a_ver > b_ver else BANK_A
    assert inactive == BANK_B                                    # the lamp runs bank A
    image = bytearray(patched)
    image[VERSION_OFFSET] = running + 1                          # what the update service does
    after = bytearray(flash)
    after[inactive:inactive + 0x69000] = bytes(image).ljust(0x69000, b"\xFF")
    assert bytes(after[:BANK_B]) == flash[:BANK_B]               # stock 1.00.15 untouched = fallback
    assert bytes(after[BANK_END:]) == flash[BANK_END:]           # settings and BLE storage untouched
    assert header(bytes(after[BANK_B:]))[2] == 3 > header(bytes(after[BANK_A:]))[2]
    assert govee_crc(bytes(after[BANK_B + 0x100:BANK_B + len(patched)])) == struct.unpack_from("<I", after, BANK_B)[0]
