#!/usr/bin/env python3
"""Build a verified local-control patched OTA image for Govee H7131 (SW 1.00.29 -> 1.00.30).

Patches applied to stock H7131_WIFI_BLE_HW1.02.00_SW1.00.29_OTA.bin (872,260 bytes):
  1. ImageHeader.serial (0x0000f4): 10029 -> 10030 (1.00.30) so AmebaZ2 bootloader prefers new slot.
  2. qcloud_iot_network_init (0x9b03d6e0 / foff 0x0416e0): movs r3,#2 -> movs r3,#0 (plain LAN TCP MQTT).
  3. GetMqttURL literal (0x9b040c1c / foff 0x044c1c): -> 0x9b80a5b2 ("govee-local.nateshome.net").
  4. GetMqttPort (0x9b040ca0 / foff 0x044ca0): ldr r0,[pc,#0]; bx lr; .word 18883; nop.
  5. GetOtaURL literal (0x9b040cdc / foff 0x044cdc): -> 0x9b80a5e1 ("http://govee-local.nateshome.net/ota").
  6. .rodata string 0x9b80a5b2 (foff 0x0ae5b2): MQTT host ("govee-local.nateshome.net").
  7. .rodata string 0x9b80a5e1 (foff 0x0ae5e1): OTA URL ("http://govee-local.nateshome.net/ota").

Recomputes all 4 Realtek AmebaZ2 HMAC-SHA256 hashes (using the stock public SDK default key)
and the trailing 32-bit additive checksum verified by HAL_Ota_DoChecksum.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import struct
import sys
from pathlib import Path

STOCK_MD5 = "d1c099e2cee5d6bd406a79dffb6e9707"
STOCK_SIZE = 872260

# Public Realtek AmebaZ2 SDK default OTA hash key (verified 4/4 against stock H7131 1.00.29)
AMEBAZ2_DEFAULT_HASH_KEY = bytes.fromhex(
    "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e5f"
)


def _hmac(data: bytes) -> bytes:
    return hmac.new(AMEBAZ2_DEFAULT_HASH_KEY, data, hashlib.sha256).digest()


def verify_image(buf: bytes, label: str) -> None:
    assert len(buf) == STOCK_SIZE, f"{label}: unexpected size {len(buf)}"
    assert _hmac(buf[0x00E0:0x0140]) == buf[0x0000:0x0020], f"{label}: ota_signature mismatch"
    assert _hmac(buf[0x0000:0x2C60]) == buf[0x2C60:0x2C80], f"{label}: sub-image 0 hash mismatch"
    assert _hmac(buf[0x4000:0xA0AE0]) == buf[0xA0AE0:0xA0B00], f"{label}: sub-image 1 hash mismatch"
    assert _hmac(buf[0xA4000:0xD4F00]) == buf[0xD4F00:0xD4F20], f"{label}: sub-image 2 hash mismatch"
    attached = struct.unpack("<I", buf[-4:])[0]
    calc_sum = sum(buf[:-4]) & 0xFFFFFFFF
    assert attached == calc_sum, f"{label}: trailing sum32 mismatch (0x{attached:08x} != 0x{calc_sum:08x})"


def patch_bytes(buf: bytearray, offset: int, expected: bytes, replacement: bytes, desc: str) -> None:
    assert len(expected) == len(replacement), f"{desc}: length mismatch"
    actual = bytes(buf[offset : offset + len(expected)])
    assert actual == expected, (
        f"{desc} at 0x{offset:06x}: expected {expected.hex()}, got {actual.hex()}"
    )
    buf[offset : offset + len(replacement)] = replacement


def build_patched(
    stock_path: Path,
    out_path: Path,
    mqtt_host: str,
    mqtt_port: int,
    ota_url: str,
    serial: int,
) -> dict[str, object]:
    raw = stock_path.read_bytes()
    actual_md5 = hashlib.md5(raw).hexdigest()
    assert actual_md5 == STOCK_MD5, f"Stock MD5 mismatch: {actual_md5} != {STOCK_MD5}"
    verify_image(raw, "stock 1.00.29")

    host_b = mqtt_host.encode("ascii") + b"\x00"
    ota_b = ota_url.encode("ascii") + b"\x00"
    assert len(host_b) <= 47, f"mqtt_host too long ({len(host_b)} > 47)"
    assert len(ota_b) <= 47, f"ota_url too long ({len(ota_b)} > 47)"
    assert 1 <= mqtt_port <= 65535, f"invalid mqtt_port {mqtt_port}"
    assert serial > 10029, f"serial must exceed 10029, got {serial}"

    buf = bytearray(raw)

    # 1. ImageHeader.serial: 10029 -> serial (e.g. 10030 = "1.00.30")
    patch_bytes(
        buf,
        0x0000F4,
        struct.pack("<I", 10029),
        struct.pack("<I", serial),
        "ImageHeader.serial",
    )

    # 2. qcloud_iot_network_init (0x9b03d6e0): movs r3, #2 -> movs r3, #0 (plain TCP MQTT)
    patch_bytes(
        buf,
        0x0416E0,
        bytes.fromhex("0223"),
        bytes.fromhex("0023"),
        "qcloud_iot_network_init plain TCP",
    )

    # 3. GetMqttURL literal (0x9b040c1c): 0x10009756 -> 0x9b80a5b2
    patch_bytes(
        buf,
        0x044C1C,
        struct.pack("<I", 0x10009756),
        struct.pack("<I", 0x9B80A5B2),
        "GetMqttURL literal",
    )

    # 4. GetMqttPort (0x9b040ca0): ldr r0, [pc, #0]; bx lr; .word mqtt_port; nop
    #    Stock: movw r3,#0x119c; ldr r2,[0x9b040cac]; ldr r0,[r2,r3]; bx lr (10 bytes)
    patch_bytes(
        buf,
        0x044CA0,
        bytes.fromhex("41f29c13014ad0587047"),
        bytes.fromhex("00487047") + struct.pack("<I", mqtt_port) + bytes.fromhex("00bf"),
        "GetMqttPort constant return",
    )

    # 5. GetOtaURL literal (0x9b040cdc): 0x10009885 -> 0x9b80a5e1
    patch_bytes(
        buf,
        0x044CDC,
        struct.pack("<I", 0x10009885),
        struct.pack("<I", 0x9B80A5E1),
        "GetOtaURL literal",
    )

    # 6. .rodata string 1 (0x9b80a5b2, 47 bytes): MQTT host
    orig_s1 = b"a3d1vz6v56pkuw-ats.iot.us-east-1.amazonaws.com\x00"
    patch_bytes(
        buf,
        0x0AE5B2,
        orig_s1,
        host_b.ljust(len(orig_s1), b"\x00"),
        "MQTT host string",
    )

    # 7. .rodata string 2 (0x9b80a5e1, 47 bytes): OTA check URL
    orig_s2 = b"aqm3wd1qlc3dy-ats.iot.us-east-1.amazonaws.com\x00"
    patch_bytes(
        buf,
        0x0AE5E1,
        orig_s2,
        ota_b.ljust(len(orig_s2), b"\x00"),
        "OTA URL string",
    )

    # Recompute all 4 AmebaZ2 HMAC-SHA256 hashes (order matters: ota_sig first since sub0 covers 0x0..0x2c60!)
    buf[0x0000:0x0020] = _hmac(bytes(buf[0x00E0:0x0140]))
    buf[0x2C60:0x2C80] = _hmac(bytes(buf[0x0000:0x2C60]))
    buf[0xA0AE0:0xA0B00] = _hmac(bytes(buf[0x4000:0xA0AE0]))
    buf[0xD4F00:0xD4F20] = _hmac(bytes(buf[0xA4000:0xD4F00]))

    # Recompute trailing 32-bit additive checksum (sum of bytes 0x00..len-4)
    buf[-4:] = struct.pack("<I", sum(buf[:-4]) & 0xFFFFFFFF)

    out_bytes = bytes(buf)
    verify_image(out_bytes, "patched image")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(out_bytes)

    full_md5 = hashlib.md5(out_bytes).hexdigest()
    ver_str = f"{(serial % 100000) // 10000}.{(serial % 10000) // 100:02d}.{serial % 100:02d}"
    return {
        "out_path": str(out_path),
        "version": ver_str,
        "serial": serial,
        "size": len(out_bytes),
        "full_md5": full_md5,
        "ota_md5_16": full_md5[8:24],
        "mqtt_host": mqtt_host,
        "mqtt_port": mqtt_port,
        "ota_url": ota_url,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stock", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--mqtt-host", default="govee-local.nateshome.net")
    ap.add_argument("--mqtt-port", type=int, default=18883)
    ap.add_argument("--ota-url", default="http://govee-local.nateshome.net/ota")
    ap.add_argument("--serial", type=int, default=10030)
    args = ap.parse_args()

    info = build_patched(
        args.stock, args.out, args.mqtt_host, args.mqtt_port, args.ota_url, args.serial
    )
    for k, v in info.items():
        print(f"{k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
