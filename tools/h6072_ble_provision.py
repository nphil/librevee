#!/usr/bin/env python3
"""Send Govee BLE Wi-Fi + custom baseUrl provisioning (0xA1 0x11) to an H6072 Lyra controller.

Exact packet layout decoded from H6072 controller 2.04.10 (``0x01004694``–``0x01004870``):
  - Multi-packet sequence of 20-byte Govee BLE frames (XOR checksum in byte 19) written to
    GATT characteristic ``00010203-0405-0607-0809-0a0b0c0d2b11``:
      * Header: ``A1 11 00 <N> 00..00 <xor>`` (``N`` = number of 16-byte data chunks)
      * Chunks ``k = 1..N``: ``A1 11 <k> <16 payload bytes> <xor>``
      * Commit: ``A1 11 FF 00..00 <xor>``
  - Assembled payload:
      ``[ssid_len:u8][ssid][pwd_len:u8][pwd][run_mode:u8][tz_hours:i8][iot_env:u8][tz_minutes:i8][domain_len:u16be][domain]``
  - The controller replies ``A1 11 ...`` on notify ``...2b10`` and forwards UART ``0xC4``
    to the RTL8720CF Wi-Fi chip, which joins the Wi-Fi network and registers at
    ``<domain>/bff-iot/device/v1/config/endpoint`` (port 443, verified against Amazon Root CA 1).

By default runs in ``--dry-run`` mode without touching Bluetooth. Pass ``--send`` only
with explicit owner approval and an active local HTTPS/MQTT bridge.
"""

from __future__ import annotations

import argparse
import asyncio
import math
import os
import struct
import sys
from typing import Any

GOVEE_CTRL_NOTIFY_UUID = "00010203-0405-0607-0809-0a0b0c0d2b10"
GOVEE_CTRL_WRITE_UUID = "00010203-0405-0607-0809-0a0b0c0d2b11"
CCCD_UUID = "00002902-0000-1000-8000-00805f9b34fb"


def xor_checksum(data: bytes) -> int:
    acc = 0
    for b in data:
        acc ^= b
    return acc


def build_wifi_provision_payload(
    ssid: str,
    password: str,
    base_url: str,
    *,
    tz_hours: int = -5,
    tz_minutes: int = 0,
    run_mode: int = 0,
    iot_env: int = 0,
) -> bytes:
    """Build the raw payload expected by H6072 controller ``0x0100475a``."""
    ssid_b = ssid.encode("utf-8")
    pwd_b = password.encode("utf-8")
    url_b = base_url.encode("ascii")

    if not (1 <= len(ssid_b) <= 32):
        raise ValueError(f"SSID must be 1..32 bytes, got {len(ssid_b)}")
    if len(pwd_b) > 64:
        raise ValueError(f"Password must be <= 64 bytes, got {len(pwd_b)}")
    if url_b and (not url_b.startswith(b"https://") or len(url_b) > 128):
        raise ValueError("base_url must be empty or start with 'https://' and be <= 128 bytes")
    if not (-12 <= tz_hours <= 14) or not (-59 <= tz_minutes <= 59):
        raise ValueError("Timezone offset out of range")
    if not (0 <= run_mode <= 3) or not (0 <= iot_env <= 3):
        raise ValueError("run_mode and iot_env must be 0..3")

    payload = (
        bytes([len(ssid_b)])
        + ssid_b
        + bytes([len(pwd_b)])
        + pwd_b
        + struct.pack("!BBBBH", run_mode, tz_hours & 0xFF, iot_env, tz_minutes & 0xFF, len(url_b))
        + url_b
    )
    if len(payload) > 232:
        raise ValueError(f"Payload too long for controller 0xC4 buffer ({len(payload)} > 232)")
    return payload


def build_wifi_provision_frames(
    ssid: str,
    password: str,
    base_url: str,
    *,
    tz_hours: int = -5,
    tz_minutes: int = 0,
    run_mode: int = 0,
    iot_env: int = 0,
) -> list[bytes]:
    """Build the full 20-byte ``0xA1 0x11`` BLE multi-packet sequence."""
    payload = build_wifi_provision_payload(
        ssid,
        password,
        base_url,
        tz_hours=tz_hours,
        tz_minutes=tz_minutes,
        run_mode=run_mode,
        iot_env=iot_env,
    )
    n_chunks = max(1, math.ceil(len(payload) / 16))
    padded = payload + bytes(n_chunks * 16 - len(payload))

    frames: list[bytes] = []
    # Packet 0: header with chunk count N
    head = bytes([0xA1, 0x11, 0x00, n_chunks]) + bytes(15)
    frames.append(head + bytes([xor_checksum(head)]))
    # Data chunks 1..N (16 bytes each)
    for idx in range(1, n_chunks + 1):
        chunk = padded[(idx - 1) * 16 : idx * 16]
        body = bytes([0xA1, 0x11, idx]) + chunk
        frames.append(body + bytes([xor_checksum(body)]))
    # Commit packet 0xFF
    tail = bytes([0xA1, 0x11, 0xFF]) + bytes(16)
    frames.append(tail + bytes([xor_checksum(tail)]))
    return frames


def parse_wifi_provision_frames(frames: list[bytes]) -> dict[str, Any]:
    """Reference decoder matching H6072 controller ``0x01004694``–``0x01004870`` (for tests)."""
    if len(frames) < 3:
        raise ValueError("Need at least header, 1 chunk, and commit frame")
    for f in frames:
        if len(f) != 20 or f[0] != 0xA1 or f[1] != 0x11 or xor_checksum(f[:19]) != f[19]:
            raise ValueError(f"Invalid A1 11 frame: {f.hex()}")
    if frames[0][2] != 0x00 or frames[-1][2] != 0xFF:
        raise ValueError("Missing 0x00 header or 0xFF commit")
    n = frames[0][3]
    if len(frames) - 2 != n:
        raise ValueError(f"Chunk count mismatch: header says {n}, got {len(frames) - 2}")
    buf = bytearray()
    for idx, f in enumerate(frames[1:-1], start=1):
        if f[2] != idx:
            raise ValueError(f"Out-of-order chunk {f[2]} != {idx}")
        buf.extend(f[3:19])
    ssid_len = buf[0]
    ssid = bytes(buf[1 : 1 + ssid_len]).decode("utf-8")
    pwd_len = buf[1 + ssid_len]
    p = 2 + ssid_len + pwd_len
    password = bytes(buf[2 + ssid_len : p]).decode("utf-8")
    run_mode = buf[p]
    tz_hours = struct.unpack("b", bytes([buf[p + 1]]))[0]
    iot_env = buf[p + 2]
    tz_minutes = struct.unpack("b", bytes([buf[p + 3]]))[0]
    domain_len = (buf[p + 4] << 8) | buf[p + 5]
    domain = bytes(buf[p + 6 : p + 6 + domain_len]).decode("ascii")
    return {
        "ssid": ssid,
        "password": password,
        "run_mode": run_mode,
        "tz_hours": tz_hours,
        "iot_env": iot_env,
        "tz_minutes": tz_minutes,
        "base_url": domain,
    }


async def send_over_esphome_proxy(
    *,
    proxy_host: str,
    proxy_port: int,
    noise_psk: str,
    mac: str,
    frames: list[bytes],
    pace_s: float = 0.08,
    wait_s: float = 45.0,
) -> list[bytes]:
    """Connect to the H6072 controller via an ESPHome BLE proxy and write the 0xA1 0x11 sequence."""
    from aioesphomeapi import APIClient

    mac_int = int(mac.replace(":", ""), 16)
    client = APIClient(proxy_host, proxy_port, password="", noise_psk=noise_psk)
    await client.connect(login=True)
    unsub_adv = None
    unsub_conn = None
    unsub_notify = None
    notifications: list[bytes] = []
    addr_type_box: dict[str, int] = {"type": 0}
    seen_event = asyncio.Event()

    def _on_adv(advs: Any) -> None:
        for adv in advs.advertisements:
            if adv.address == mac_int:
                addr_type_box["type"] = getattr(adv, "address_type", 0)
                seen_event.set()

    try:
        info = await client.device_info()
        feature_flags = int(getattr(info, "bluetooth_proxy_feature_flags", 0))
        print(f"Proxy: {info.name} (BLE feature flags: 0x{feature_flags:X})", flush=True)

        # Keep BLE advertisement subscription active (required by ESPHome proxy!)
        unsub_adv = client.subscribe_bluetooth_le_raw_advertisements(_on_adv)
        try:
            await asyncio.wait_for(seen_event.wait(), timeout=12.0)
        except asyncio.TimeoutError:
            print("Warning: did not see fresh BLE adv in 12s; attempting direct connect with address_type=0", flush=True)

        def _on_state(connected: bool, mtu: int, error: int) -> None:
            print(f"BLE state: connected={connected} mtu={mtu} error={error}", flush=True)

        print(f"Connecting to {mac} (address_type={addr_type_box['type']})...", flush=True)
        unsub_conn = await client.bluetooth_device_connect(
            mac_int,
            on_bluetooth_connection_state=_on_state,
            address_type=addr_type_box["type"],
            feature_flags=feature_flags,
            has_cache=False,
            disconnect_timeout=10.0,
            timeout=20.0,
        )

        services = await client.bluetooth_gatt_get_services(mac_int)
        write_handle = None
        notify_handle = None
        notify_cccd = None
        for svc in services.services:
            for ch in svc.characteristics:
                u = ch.uuid.lower()
                if u == GOVEE_CTRL_WRITE_UUID:
                    write_handle = ch.handle
                elif u == GOVEE_CTRL_NOTIFY_UUID:
                    notify_handle = ch.handle
                    notify_cccd = next(
                        (d.handle for d in ch.descriptors if d.uuid.lower() == "00002902-0000-1000-8000-00805f9b34fb"),
                        None,
                    )
        if write_handle is None or notify_handle is None:
            raise RuntimeError(
                f"Could not find Govee GATT handles (write={write_handle}, notify={notify_handle})"
            )

        done_ev = asyncio.Event()

        def _on_notify(handle: int, data: bytes) -> None:
            b = bytes(data)
            notifications.append(b)
            print(f"BLE RX handle={handle}: {b.hex()}", flush=True)
            if len(b) >= 4 and b[0] == 0xEE and b[1] == 0x11:
                status = b[2]
                detail = b[3]
                print(
                    f"Wi-Fi config result (EE 11): status={status} detail={detail} "
                    f"({'SUCCESS' if status == 0 else 'FAILED'})",
                    flush=True,
                )
                done_ev.set()

        unsub_notify, _ = await client.bluetooth_gatt_start_notify(mac_int, notify_handle, _on_notify)
        if notify_cccd is not None:
            await client.bluetooth_gatt_write_descriptor(
                mac_int, notify_cccd, b"\x01\x00", timeout=10.0, wait_for_response=True
            )
        print(f"Sending {len(frames)} A1 11 provisioning frames to {mac} (write handle {write_handle})...", flush=True)
        for i, frame in enumerate(frames):
            await client.bluetooth_gatt_write(mac_int, write_handle, frame, response=False)
            print(f"  TX [{i + 1}/{len(frames)}] len={len(frame)} cmd={frame[:3].hex()}", flush=True)
            await asyncio.sleep(pace_s)

        # Send harmless AA 01 keep-alive every 2s so the controller doesn't drop idle BLE before EE 11 arrives
        keepalive = bytes([0xAA, 0x01]) + bytes(17) + bytes([0xAB])
        print(f"Waiting up to {wait_s:.0f}s for controller/Wi-Fi result (EE 11)...", flush=True)
        elapsed = 0.0
        while elapsed < wait_s and not done_ev.is_set():
            try:
                await asyncio.wait_for(done_ev.wait(), timeout=2.0)
                break
            except asyncio.TimeoutError:
                elapsed += 2.0
                try:
                    await client.bluetooth_gatt_write(mac_int, write_handle, keepalive, response=False)
                except Exception as exc:
                    print(f"Keep-alive stopped ({exc}); link closed.", flush=True)
                    break
        return notifications
    finally:
        if unsub_notify is not None:
            try:
                await unsub_notify()
            except Exception:
                pass
        try:
            await client.bluetooth_device_disconnect(mac_int)
        except Exception:
            pass
        if unsub_conn is not None:
            try:
                unsub_conn()
            except Exception:
                pass
        if unsub_adv is not None:
            try:
                unsub_adv()
            except Exception:
                pass
        await client.disconnect()


def main() -> None:
    ap = argparse.ArgumentParser(description="Send BLE 0xA1 0x11 Wi-Fi + baseUrl provisioning to H6072")
    ap.add_argument("--ssid", required=True)
    ap.add_argument("--password-env", default="GOVEE_WIFI_PASSWORD", help="Env var holding Wi-Fi password")
    ap.add_argument("--base-url", required=True, help="Custom https://<hostname> registration URL")
    ap.add_argument("--tz-hours", type=int, default=-5)
    ap.add_argument("--tz-minutes", type=int, default=0)
    ap.add_argument("--send", action="store_true", help="Actually send over BLE proxy (default: dry-run)")
    ap.add_argument("--proxy-host")
    ap.add_argument("--proxy-port", type=int, default=6053)
    ap.add_argument("--noise-psk-env", default="PROXY_PSK")
    ap.add_argument("--mac")
    args = ap.parse_args()

    password = os.environ.get(args.password_env, "")
    if not password:
        ap.error(f"Environment variable {args.password_env} is empty or unset")

    frames = build_wifi_provision_frames(
        args.ssid,
        password,
        args.base_url,
        tz_hours=args.tz_hours,
        tz_minutes=args.tz_minutes,
    )
    decoded = parse_wifi_provision_frames(frames)
    print(
        f"Built {len(frames)} valid 20-byte A1 11 frames: "
        f"ssid={decoded['ssid']!r} pwd_len={len(decoded['password'])} "
        f"tz={decoded['tz_hours']:+d}:{decoded['tz_minutes']:02d} base_url={decoded['base_url']!r}"
    )

    if not args.send:
        print("Dry-run only (pass --send with --proxy-host and --mac to transmit).")
        return

    noise_psk = os.environ.get(args.noise_psk_env, "")
    if not args.proxy_host or not args.mac or not noise_psk:
        ap.error("--send requires --proxy-host, --mac, and --noise-psk-env")

    asyncio.run(
        send_over_esphome_proxy(
            proxy_host=args.proxy_host,
            proxy_port=args.proxy_port,
            noise_psk=noise_psk,
            mac=args.mac,
            frames=frames,
        )
    )


if __name__ == "__main__":
    main()
