#!/usr/bin/env python3
"""Inspect and package an ESPHome / LibreTiny RTL8720CF image for wireless Govee H7131 OTA.

Govee H7131 runs a Realtek AmebaZ2 (RTL8720CF) dual-slot bootloader with:
  - OTA1: 0x00C000 .. 0x0EBFFF (0xE0000 = 917,504 bytes)
  - OTA2: 0x0EC000 .. 0x1CBFFF (0xE0000 = 917,504 bytes)

When Govee's stock or Librevee patched-stock (1.00.30) firmware downloads an OTA image
from a local HTTP server, two checks must pass before the bootloader switches slots:
  1. Govee's HAL_Ota_DoChecksum verifies a trailing 4-byte little-endian additive
     checksum (sum(image[:-4]) & 0xFFFFFFFF) AND checks MD5[8:24] + byte size.
  2. Realtek's AmebaZ2 ROM/bootloader verifies the 32-byte ota_signature HMAC-SHA256
     over the first ImageHeader (0x00E0..0x0140), every sub-image's 32-byte HMAC-SHA256
     (using the public AmebaZ2 SDK default hash key), and picks the slot with the higher
     ImageHeader.serial (offset 0x00F4; stock 1.00.29 = 10029, patched 1.00.30 = 10030).

Usage:
  # Inspect an existing stock, patched, or ESPHome image (dry-run):
  python3 tools/prepare_esphome_ota.py firmware/H7131_SW1.00.30_LOCAL.bin

  # Package a compiled ESPHome/LibreTiny .ota.bin for wireless Govee OTA:
  python3 tools/prepare_esphome_ota.py \\
      .esphome/build/librevee-h7131/.pioenvs/librevee-h7131/firmware.ota1.bin \\
      --out firmware/librevee-h7131-esphome.ota.bin \\
      --serial 10040

  # A board with bigger slots than the heater's (the H60B0 build: its Matter OTA payload is this
  # same image; its stock serial is 10624):
  python3 tools/prepare_esphome_ota.py firmware.ota1.bin --out firmware/x.ota.bin \\
      --serial 20700 --min-serial 10624 --slot-size 0x1AC000

  # Run built-in unit self-test:
  python3 tools/prepare_esphome_ota.py --self-test
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import hmac
from pathlib import Path
import struct
import sys
import tempfile

# Default OTA slot size: H7131 / H6072 RTL8720CF (896 KiB). Other boards pass --slot-size.
MAX_OTA_SLOT_SIZE = 0xE0000  # 917,504 bytes

# AmebaZ2 header geometry
KEY_BLOCK_SIZE = 0xE0
FIRST_HDR_OFFSET = 0xE0
IMG_HDR_SIZE = 0x60
SERIAL_OFFSET = FIRST_HDR_OFFSET + 0x14  # 0x00F4
HASH_SIZE = 32
HASH_PAD_BYTE = 0x87
HASH_PAD_LEN = 32

# Public Realtek AmebaZ2 SDK default OTA HMAC-SHA256 key
AMEBAZ2_DEFAULT_HASH_KEY = bytes.fromhex(
    "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e5f"
)


def ameba_hmac(data: bytes, key: bytes = AMEBAZ2_DEFAULT_HASH_KEY) -> bytes:
    """Compute Realtek AmebaZ2 HMAC-SHA256 digest."""
    return hmac.new(key, data, hashlib.sha256).digest()


def format_serial_version(serial: int) -> str:
    """Format a numeric AmebaZ2 serial (e.g. 10040) as Govee-style X.YY.ZZ."""
    return f"{(serial % 100000) // 10000}.{(serial % 10000) // 100:02d}.{serial % 100:02d}"


@dataclass
class SubImageInfo:
    index: int
    hdr_offset: int
    type_id: int
    img_len: int
    next_offset: int
    hash_start: int
    hash_offset: int
    hash_ok: bool


@dataclass
class ImageInspection:
    size: int
    slot_size: int
    fits_slot: bool
    serial: int
    version_str: str
    ota_sig_ok: bool
    sub_images: list[SubImageInfo]
    last_hash_end: int
    tail_len: int
    has_trailing_sum32: bool
    trailing_sum32_ok: bool
    attached_sum32: int | None
    computed_sum32: int
    full_md5: str
    ota_md5_16: str

    @property
    def all_hashes_ok(self) -> bool:
        return self.ota_sig_ok and all(s.hash_ok for s in self.sub_images)

    @property
    def ready_for_govee_ota(self) -> bool:
        return (
            self.fits_slot
            and self.all_hashes_ok
            and self.has_trailing_sum32
            and self.trailing_sum32_ok
        )


def parse_sub_images(buf: bytes, key: bytes = AMEBAZ2_DEFAULT_HASH_KEY) -> list[SubImageInfo]:
    """Walk the linked fw_img_hdr_t chain starting at 0x00E0."""
    if len(buf) < FIRST_HDR_OFFSET + IMG_HDR_SIZE + HASH_SIZE:
        raise ValueError(
            f"Image too small ({len(buf)} bytes) to hold an AmebaZ2 key block and header"
        )

    sub_images: list[SubImageInfo] = []
    visited: set[int] = set()
    hdr_off = FIRST_HDR_OFFSET
    idx = 0

    while True:
        if hdr_off in visited:
            raise ValueError(f"Cycle detected in AmebaZ2 header chain at 0x{hdr_off:06x}")
        visited.add(hdr_off)

        if hdr_off + IMG_HDR_SIZE > len(buf):
            raise ValueError(
                f"Sub-image {idx} header at 0x{hdr_off:06x} extends past EOF ({len(buf)} bytes)"
            )

        img_len, next_off, type_id = struct.unpack_from("<IIB", buf, hdr_off)
        hash_off = hdr_off + IMG_HDR_SIZE + img_len
        if hash_off + HASH_SIZE > len(buf):
            raise ValueError(
                f"Sub-image {idx} (hdr=0x{hdr_off:06x}, imglen=0x{img_len:x}) "
                f"hash at 0x{hash_off:06x} extends past EOF (0x{len(buf):x})"
            )

        # Sub-image 0 covers the leading 224-byte key block (0x0000..hash_off);
        # subsequent sub-images cover their own header + payload (hdr_off..hash_off).
        hash_start = 0 if idx == 0 else hdr_off
        expected_hash = ameba_hmac(buf[hash_start:hash_off], key=key)
        actual_hash = buf[hash_off : hash_off + HASH_SIZE]

        sub_images.append(
            SubImageInfo(
                index=idx,
                hdr_offset=hdr_off,
                type_id=type_id,
                img_len=img_len,
                next_offset=next_off,
                hash_start=hash_start,
                hash_offset=hash_off,
                hash_ok=(expected_hash == actual_hash),
            )
        )

        if next_off in (0, 0xFFFFFFFF):
            break

        next_hdr = hdr_off + next_off
        if next_hdr <= hdr_off or next_hdr >= len(buf):
            raise ValueError(
                f"Sub-image {idx} has out-of-range next_offset 0x{next_off:x} "
                f"(target 0x{next_hdr:06x}, len=0x{len(buf):x})"
            )
        hdr_off = next_hdr
        idx += 1

    return sub_images


def _detect_trailing_sum32(buf: bytes, last_hash_end: int) -> tuple[bool, bool, int | None, int]:
    """Detect whether Govee's trailing 4-byte LE additive checksum is present and valid."""
    tail = buf[last_hash_end:]
    tail_len = len(tail)

    # Known layouts after the last sub-image's 32-byte HMAC:
    #   - 0 bytes (raw LibreTiny image_normal without trailing sum32)
    #   - 32 bytes of 0x87 padding (AmebaZ2 pad without trailing sum32)
    #   - 4 bytes (raw image + 4-byte sum32)
    #   - 36 bytes (32 bytes of 0x87 padding + 4-byte sum32, as in Govee stock OTA)
    has_sum32 = False
    if tail_len == 4:
        has_sum32 = True
    elif tail_len == HASH_PAD_LEN + 4 and tail[:HASH_PAD_LEN] == bytes([HASH_PAD_BYTE]) * HASH_PAD_LEN:
        has_sum32 = True
    elif tail_len > 4 and (tail_len % 32 == 4):
        # Other aligned padding + 4-byte sum32
        has_sum32 = True

    if has_sum32:
        attached = struct.unpack("<I", buf[-4:])[0]
        computed = sum(buf[:-4]) & 0xFFFFFFFF
        return True, (attached == computed), attached, computed

    computed_full = sum(buf) & 0xFFFFFFFF
    return False, False, None, computed_full


def inspect_image(
    buf: bytes,
    key: bytes = AMEBAZ2_DEFAULT_HASH_KEY,
    slot_size: int = MAX_OTA_SLOT_SIZE,
) -> ImageInspection:
    """Inspect and validate an AmebaZ2 OTA image without modifying it."""
    sub_images = parse_sub_images(buf, key=key)
    serial = struct.unpack_from("<I", buf, SERIAL_OFFSET)[0]
    ota_sig_ok = ameba_hmac(buf[FIRST_HDR_OFFSET : FIRST_HDR_OFFSET + IMG_HDR_SIZE], key=key) == buf[0:HASH_SIZE]

    last_hash_end = sub_images[-1].hash_offset + HASH_SIZE
    has_sum32, sum32_ok, attached, computed = _detect_trailing_sum32(buf, last_hash_end)

    full_md5 = hashlib.md5(buf).hexdigest()
    return ImageInspection(
        size=len(buf),
        slot_size=slot_size,
        fits_slot=(len(buf) <= slot_size),
        serial=serial,
        version_str=format_serial_version(serial),
        ota_sig_ok=ota_sig_ok,
        sub_images=sub_images,
        last_hash_end=last_hash_end,
        tail_len=len(buf) - last_hash_end,
        has_trailing_sum32=has_sum32,
        trailing_sum32_ok=sum32_ok,
        attached_sum32=attached,
        computed_sum32=computed,
        full_md5=full_md5,
        ota_md5_16=full_md5[8:24],
    )


def prepare_ota_image(
    raw: bytes,
    *,
    target_serial: int = 10040,
    min_serial: int = 10030,
    key: bytes = AMEBAZ2_DEFAULT_HASH_KEY,
    slot_size: int = MAX_OTA_SLOT_SIZE,
) -> tuple[bytes, ImageInspection]:
    """Patch serial, recompute all AmebaZ2 HMAC-SHA256 hashes, and attach Govee sum32."""
    if target_serial <= min_serial:
        raise ValueError(
            f"target_serial ({target_serial}) must be greater than min_serial ({min_serial}) "
            f"so the AmebaZ2 dual-slot bootloader selects the new slot"
        )
    if target_serial >= 0xFFFFFFFF:
        raise ValueError(f"target_serial must be < 0xFFFFFFFF (got {target_serial})")

    before = inspect_image(raw, key=key, slot_size=slot_size)
    buf = bytearray(raw)

    # Preserve existing serial only if it is already > min_serial and < 0xFFFFFFFF
    # AND user did not explicitly request a higher target_serial; here we always set target_serial.
    struct.pack_into("<I", buf, SERIAL_OFFSET, target_serial)

    # 1. Recompute ota_signature FIRST (sub-image 0's HMAC covers bytes 0x0000..hash0!)
    buf[0:HASH_SIZE] = ameba_hmac(bytes(buf[FIRST_HDR_OFFSET : FIRST_HDR_OFFSET + IMG_HDR_SIZE]), key=key)

    # 2. Recompute every sub-image's HMAC-SHA256 in order
    for sub in before.sub_images:
        digest = ameba_hmac(bytes(buf[sub.hash_start : sub.hash_offset]), key=key)
        buf[sub.hash_offset : sub.hash_offset + HASH_SIZE] = digest

    # 3. Ensure trailing 4-byte LE additive checksum for Govee's HAL_Ota_DoChecksum
    if before.has_trailing_sum32:
        body_sum = sum(buf[:-4]) & 0xFFFFFFFF
        buf[-4:] = struct.pack("<I", body_sum)
    else:
        body_sum = sum(buf) & 0xFFFFFFFF
        buf.extend(struct.pack("<I", body_sum))

    out_bytes = bytes(buf)
    if len(out_bytes) > slot_size:
        raise ValueError(
            f"Prepared image is {len(out_bytes)} bytes, exceeding the OTA slot limit "
            f"of {slot_size} bytes (0x{slot_size:X})"
        )

    after = inspect_image(out_bytes, key=key, slot_size=slot_size)
    if not after.ready_for_govee_ota:
        raise RuntimeError("Post-build verification failed on prepared OTA image")
    if after.serial != target_serial:
        raise RuntimeError(f"Serial mismatch after build: {after.serial} != {target_serial}")

    return out_bytes, after


def print_inspection(info: ImageInspection, label: str) -> None:
    """Print a human-readable report of an inspected AmebaZ2 OTA image."""
    margin = info.slot_size - info.size
    slot_status = f"OK ({margin:,} bytes free)" if info.fits_slot else f"EXCEEDS SLOT by {-margin:,} bytes!"
    print(f"Image: {label}")
    print(f"  Size:              {info.size:,} bytes (0x{info.size:06X}) / 0x{info.slot_size:06X} -> {slot_status}")
    print(f"  ImageHeader.serial:{info.serial} (0x{info.serial:08X}, Govee ver {info.version_str})")
    print(f"  ota_signature:     {'OK' if info.ota_sig_ok else 'MISMATCH'}")
    print(f"  Sub-images ({len(info.sub_images)}):")
    for sub in info.sub_images:
        nxt = "END" if sub.next_offset in (0, 0xFFFFFFFF) else f"+0x{sub.next_offset:X}"
        print(
            f"    [{sub.index}] hdr=0x{sub.hdr_offset:06X} type=0x{sub.type_id:02X} "
            f"len=0x{sub.img_len:06X} next={nxt:<9s} hash@0x{sub.hash_offset:06X} -> "
            f"{'OK' if sub.hash_ok else 'MISMATCH'}"
        )
    if info.has_trailing_sum32:
        status = "OK" if info.trailing_sum32_ok else "MISMATCH"
        print(
            f"  Trailing sum32:    present (tail={info.tail_len}B) "
            f"attached=0x{info.attached_sum32:08X} calc=0x{info.computed_sum32:08X} -> {status}"
        )
    else:
        print(f"  Trailing sum32:    ABSENT (tail={info.tail_len}B; run with --out to attach for Govee OTA)")
    print(f"  Full MD5:          {info.full_md5}")
    print(f"  Govee OTA md5[8:24]: {info.ota_md5_16}")
    print(f"  Govee OTA ready:   {'YES' if info.ready_for_govee_ota else 'NO'}")


def _make_synthetic_libretiny_image(
    sub_payloads: list[bytes],
    *,
    serial: int = 1,
    add_hash_pad: bool = False,
) -> bytes:
    """Build a synthetic AmebaZ2 image (LibreTiny style, without trailing sum32) for self-testing."""
    buf = bytearray(KEY_BLOCK_SIZE)
    buf[0x40:KEY_BLOCK_SIZE] = b"\xFF" * (KEY_BLOCK_SIZE - 0x40)

    hdr_offsets: list[int] = []
    cur_off = FIRST_HDR_OFFSET
    for i, payload in enumerate(sub_payloads):
        hdr_offsets.append(cur_off)
        # Pad buffer to cur_off
        if len(buf) < cur_off:
            buf.extend(b"\xFF" * (cur_off - len(buf)))
        hdr = bytearray(b"\xFF" * IMG_HDR_SIZE)
        type_id = 0x02 if i == 0 else 0x08
        # Placeholder next_offset filled in below
        struct.pack_into("<IIB", hdr, 0, len(payload), 0xFFFFFFFF, type_id)
        if i == 0:
            struct.pack_into("<I", hdr, 0x14, serial)
            hdr[0x40:0x60] = bytes([0xBB] + list(range(1, 32)))
        buf.extend(hdr)
        buf.extend(payload)
        buf.extend(b"\x00" * HASH_SIZE)  # placeholder for HMAC
        if i + 1 < len(sub_payloads):
            # Align next sub-image header to 0x1000 boundary
            next_off = ((len(buf) + 0xFFF) // 0x1000) * 0x1000
            struct.pack_into("<I", buf, cur_off + 4, next_off - cur_off)
            cur_off = next_off

    if add_hash_pad:
        buf.extend(bytes([HASH_PAD_BYTE]) * HASH_PAD_LEN)

    # Sign with AmebaZ2 default key
    buf[0:HASH_SIZE] = ameba_hmac(bytes(buf[FIRST_HDR_OFFSET : FIRST_HDR_OFFSET + IMG_HDR_SIZE]))
    for i, hdr_off in enumerate(hdr_offsets):
        img_len = len(sub_payloads[i])
        hash_off = hdr_off + IMG_HDR_SIZE + img_len
        hash_start = 0 if i == 0 else hdr_off
        buf[hash_off : hash_off + HASH_SIZE] = ameba_hmac(bytes(buf[hash_start:hash_off]))

    return bytes(buf)


def run_self_test() -> int:
    """Run built-in verification tests for packaging, serial bump, hashes, and size guard."""
    # Test 1: 1-sub-image LibreTiny .ota.bin with low serial (1) and no trailing sum32
    raw1 = _make_synthetic_libretiny_image([b"\x11" * 2048], serial=1, add_hash_pad=False)
    insp1 = inspect_image(raw1)
    assert insp1.all_hashes_ok, "Synthetic 1-sub-image hashes should verify"
    assert not insp1.has_trailing_sum32, "Raw LibreTiny image should not have trailing sum32"
    out1, after1 = prepare_ota_image(raw1, target_serial=10040)
    assert len(out1) == len(raw1) + 4
    assert after1.ready_for_govee_ota
    assert after1.serial == 10040
    assert after1.version_str == "1.00.40"

    # Test 2: 2-sub-image LibreTiny .ota.bin with 0x87 padding and serial=0xFFFFFFFF
    raw2 = _make_synthetic_libretiny_image(
        [b"\x22" * 1024, b"\x33" * 4096], serial=0xFFFFFFFF, add_hash_pad=True
    )
    out2, after2 = prepare_ota_image(raw2, target_serial=10050)
    assert len(out2) == len(raw2) + 4
    assert len(after2.sub_images) == 2
    assert after2.ready_for_govee_ota
    assert after2.serial == 10050

    # Test 3: Re-preparing an already prepared image updates sum32 in place (no double append)
    out2_re, after2_re = prepare_ota_image(out2, target_serial=10055)
    assert len(out2_re) == len(out2)
    assert after2_re.ready_for_govee_ota
    assert after2_re.serial == 10055

    # Test 4: Oversized image (> 0xE0000) must be rejected
    oversized = _make_synthetic_libretiny_image([b"\x44" * MAX_OTA_SLOT_SIZE], serial=1)
    try:
        prepare_ota_image(oversized, target_serial=10040)
        raise AssertionError("Oversized image should have been rejected")
    except ValueError:
        pass

    # Test 5: Serial <= 10030 must be rejected
    try:
        prepare_ota_image(raw1, target_serial=10030)
        raise AssertionError("Serial <= 10030 should have been rejected")
    except ValueError:
        pass

    # Test 6: End-to-end file write round-trip
    with tempfile.TemporaryDirectory() as tmp:
        out_path = Path(tmp) / "test.ota.bin"
        out_path.write_bytes(out2)
        reloaded = inspect_image(out_path.read_bytes())
        assert reloaded.ready_for_govee_ota
        assert reloaded.ota_md5_16 == after2.ota_md5_16

    # Test 7: --slot-size moves the size limit both ways
    big = _make_synthetic_libretiny_image([b"\x55" * (MAX_OTA_SLOT_SIZE + 0x1000)], serial=1)
    out_big, after_big = prepare_ota_image(big, target_serial=10050, slot_size=0x1AC000)
    assert after_big.fits_slot and after_big.slot_size == 0x1AC000
    try:
        prepare_ota_image(raw1, target_serial=10050, slot_size=len(raw1))
        raise AssertionError("Image larger than a small --slot-size should have been rejected")
    except ValueError:
        pass

    print("SELF-TEST PASSED (7/7 checks OK)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Inspect or prepare an ESPHome/LibreTiny RTL8720CF image for wireless Govee H7131 OTA."
    )
    ap.add_argument("input", nargs="?", type=Path, help="Path to input .bin / .ota.bin image")
    ap.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output path for prepared Govee-compatible OTA image (omit for dry-run inspect)",
    )
    ap.add_argument(
        "--serial",
        type=int,
        default=10040,
        help="Target ImageHeader.serial (must exceed --min-serial; default: 10040 -> 1.00.40)",
    )
    ap.add_argument(
        "--min-serial",
        type=int,
        default=10030,
        help="Current highest installed slot serial to exceed (default: 10030 for patched stock)",
    )
    ap.add_argument(
        "--slot-size",
        type=lambda s: int(s, 0),
        default=MAX_OTA_SLOT_SIZE,
        help="Largest image the target's OTA slot takes, decimal or 0x hex "
        f"(default 0x{MAX_OTA_SLOT_SIZE:X}, the RTL8720CF heater/H6072 slot)",
    )
    ap.add_argument(
        "--self-test",
        action="store_true",
        help="Run built-in packaging and verification unit tests",
    )
    args = ap.parse_args()

    if args.self_test:
        return run_self_test()

    if args.input is None:
        ap.error("Provide an input image path or --self-test")

    raw = args.input.read_bytes()

    if args.out is None:
        info = inspect_image(raw, slot_size=args.slot_size)
        print_inspection(info, str(args.input))
        return 0 if (
            info.fits_slot
            and info.all_hashes_ok
            and (not info.has_trailing_sum32 or info.trailing_sum32_ok)
        ) else 1

    out_bytes, after = prepare_ota_image(
        raw,
        target_serial=args.serial,
        min_serial=args.min_serial,
        slot_size=args.slot_size,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(out_bytes)

    print_inspection(after, str(args.out))
    print("\nReady to serve with tools/ota_and_mqtt_server.py:")
    print(f"  size:       {after.size}")
    print(f"  md5[8:24]:  {after.ota_md5_16}")
    print(f"  version:    {after.version_str} (serial {after.serial})")
    print(
        f"  command:    python3 tools/ota_and_mqtt_server.py --fw {args.out} "
        f"--bind-ip <LAN_IP>"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
