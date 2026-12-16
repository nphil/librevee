#!/usr/bin/env python3
"""Send encrypted Govee BLE Wi-Fi + custom baseUrl provisioning (0xA1 0x11) to an H60B0 Uplighter.

Exact packet layout decoded from H60B0 controller 1.00.15 (``0x0102B8AC``–``0x0102BA26``,
multi-packet reassembler ``0x01006582``) and H60B0 Wi-Fi 1.06.24 (``0x9B02A11A``):
  - Encrypted BLE link on GATT service ``00010203-0405-0607-0809-0a0b0c0d1910``:
      * Complete ``E7 01`` / ``E7 02`` 20-byte session handshake on ``2b11`` (write) /
        ``2b10`` (notify) using bootstrap key ``"MakingLifeSmarte"`` (AES-128-ECB on
        bytes 0..15 + RC4 on bytes 16..19). Switch to the 16-byte session key returned
        in ``E7 01[2:18]`` after ``E7 02`` reply (``0x0100710A``).
      * All subsequent 20-byte frames on ``2b11`` and notifications on ``2b10`` are
        encrypted/decrypted with the session key.
  - Plaintext 20-byte ``0xA1 0x11`` multi-packet sequence (XOR checksum in byte 19):
      * Header: ``A1 11 00 <N> 00..00 <xor>`` (``N`` = number of 16-byte data chunks)
      * Chunks ``k = 1..N``: ``A1 11 <k> <16 payload bytes> <xor>``
      * Commit: ``A1 11 FF 00..00 <xor>``
  - Assembled payload (verified from ``0x0102B8AC``):
      ``[ssid_len:u8][ssid][pwd_len:u8][pwd][run_mode:u8][tz_hours:i8][iot_env:u8]``
      ``[tz_minutes:i8][domain_len:u16be][domain][wifi_type:u8]``
  - The controller unpacks the payload, swaps ``iot_env``/``tz_hours`` into UART ``0xC4``
    (``[ssid_len][ssid][pwd_len][pwd][run_mode][iot_env][tz_hours][tz_minutes][domain_len:u8][domain][wifi_type:u8]``),
    and sends it to the RTL8720CM Wi-Fi chip (``0x9B02A11A``), which joins the Wi-Fi
    network and registers at ``<domain>/bff-iot/device/v1/config/endpoint`` (port 443,
    verified against Amazon Root CA 1).

By default runs in ``--dry-run`` mode without touching Bluetooth. Pass ``--send`` only
with explicit owner approval and an active local HTTPS/HTTP bridge.
"""

from __future__ import annotations

import argparse
import asyncio
import math
import os
import secrets
import struct
import sys
from pathlib import Path
from typing import Any, Protocol

_TOOLS_DIR = str(Path(__file__).resolve().parent)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from controller_ota_h60b0 import (  # noqa: E402
    DEFAULT_BOOTSTRAP_KEY,
    GoveeBleCodec,
    build_handshake_frame,
    xor_checksum,
)

GOVEE_CTRL_SERVICE_UUID = "00010203-0405-0607-0809-0a0b0c0d1910"
GOVEE_CTRL_NOTIFY_UUID = "00010203-0405-0607-0809-0a0b0c0d2b10"
GOVEE_CTRL_WRITE_UUID = "00010203-0405-0607-0809-0a0b0c0d2b11"
CCCD_UUID = "00002902-0000-1000-8000-00805f9b34fb"


def build_keepalive_frame() -> bytes:
    """Build a harmless 20-byte ``AA 01`` query frame (encrypt with session key before TX)."""
    prefix = bytes([0xAA, 0x01]) + bytes(17)
    return prefix + bytes([xor_checksum(prefix)])


def build_wifi_provision_payload(
    ssid: str,
    password: str,
    base_url: str,
    *,
    tz_hours: int = -5,
    tz_minutes: int = 0,
    run_mode: int = 0,
    iot_env: int = 0,
    wifi_type: int = 0,
) -> bytes:
    """Build the raw payload expected by H60B0 controller ``0x0102B8AC``."""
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
    if not (0 <= wifi_type <= 255):
        raise ValueError("wifi_type must be 0..255")

    payload = (
        bytes([len(ssid_b)])
        + ssid_b
        + bytes([len(pwd_b)])
        + pwd_b
        + struct.pack("!BBBBH", run_mode, tz_hours & 0xFF, iot_env, tz_minutes & 0xFF, len(url_b))
        + url_b
        + bytes([wifi_type])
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
    wifi_type: int = 0,
) -> list[bytes]:
    """Build the full plaintext 20-byte ``0xA1 0x11`` BLE multi-packet sequence."""
    payload = build_wifi_provision_payload(
        ssid,
        password,
        base_url,
        tz_hours=tz_hours,
        tz_minutes=tz_minutes,
        run_mode=run_mode,
        iot_env=iot_env,
        wifi_type=wifi_type,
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


def encrypt_frames(frames: list[bytes], codec: GoveeBleCodec) -> list[bytes]:
    """Encrypt each 20-byte plaintext frame with the active H60B0 session codec."""
    return [codec.encrypt(f) for f in frames]


def decrypt_frames(frames: list[bytes], codec: GoveeBleCodec) -> list[bytes]:
    """Decrypt each 20-byte encrypted frame with the active H60B0 session codec."""
    return [codec.decrypt(f) for f in frames]


def parse_wifi_provision_frames(frames: list[bytes]) -> dict[str, Any]:
    """Reference decoder matching H60B0 controller ``0x01006582`` + ``0x0102B8AC`` (for tests)."""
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
    wifi_type = buf[p + 6 + domain_len]
    return {
        "ssid": ssid,
        "password": password,
        "run_mode": run_mode,
        "tz_hours": tz_hours,
        "iot_env": iot_env,
        "tz_minutes": tz_minutes,
        "base_url": domain,
        "wifi_type": wifi_type,
    }


def expected_uart_c4_payload(
    ssid: str,
    password: str,
    base_url: str,
    *,
    tz_hours: int = -5,
    tz_minutes: int = 0,
    run_mode: int = 0,
    iot_env: int = 0,
    wifi_type: int = 0,
) -> bytes:
    """Exact UART ``0xC4`` payload emitted by H60B0 controller ``0x0102B968..0x0102B9E0``
    and parsed by H60B0 Wi-Fi ``0x9B02A11A`` (note ``iot_env`` / ``tz_hours`` swap & u8 domain_len)."""
    ssid_b = ssid.encode("utf-8")
    pwd_b = password.encode("utf-8")
    url_b = base_url.encode("ascii")
    return (
        bytes([len(ssid_b)])
        + ssid_b
        + bytes([len(pwd_b)])
        + pwd_b
        + bytes([run_mode, iot_env, tz_hours & 0xFF, tz_minutes & 0xFF, len(url_b)])
        + url_b
        + bytes([wifi_type])
    )


# --- Testable encrypted BLE provisioning session ---


class CtrlBleTransport(Protocol):
    """Minimal BLE transport surface for encrypted ``2b11``/``2b10`` provisioning."""

    async def write_ctrl(self, data: bytes) -> None: ...


class EncryptedProvisionSession:
    """Runs ``E7 01``/``E7 02`` handshake, sends encrypted ``A1 11`` frames, and awaits ``EE 11``."""

    def __init__(
        self,
        transport: CtrlBleTransport,
        *,
        bootstrap_key: bytes = DEFAULT_BOOTSTRAP_KEY,
        cmd_timeout: float = 5.0,
    ) -> None:
        self._transport = transport
        self._codec = GoveeBleCodec(bootstrap_key)
        self._cmd_timeout = cmd_timeout
        self._notify_queue: asyncio.Queue[bytes] = asyncio.Queue()
        self.decrypted_notifications: list[bytes] = []
        self.handshake_complete = False

    def on_ctrl_notify(self, raw_data: bytes) -> None:
        self._notify_queue.put_nowait(bytes(raw_data))

    async def perform_handshake(self) -> None:
        # Step 1: E7 01 encrypted with bootstrap key
        await self._transport.write_ctrl(self._codec.encrypt(build_handshake_frame(0x01)))
        raw1 = await asyncio.wait_for(self._notify_queue.get(), timeout=self._cmd_timeout)
        dec1 = self._codec.decrypt(raw1)
        if len(dec1) != 20 or dec1[:2] != b"\xe7\x01" or xor_checksum(dec1[:19]) != dec1[19]:
            raise RuntimeError("Invalid E7 01 handshake reply from H60B0 controller")
        session_key = dec1[2:18]

        # Step 2: E7 02 encrypted with bootstrap key
        await self._transport.write_ctrl(self._codec.encrypt(build_handshake_frame(0x02)))
        raw2 = await asyncio.wait_for(self._notify_queue.get(), timeout=self._cmd_timeout)
        dec2 = self._codec.decrypt(raw2)
        if len(dec2) != 20 or dec2[:2] != b"\xe7\x02" or xor_checksum(dec2[:19]) != dec2[19]:
            raise RuntimeError("Invalid E7 02 handshake reply from H60B0 controller")

        self._codec = GoveeBleCodec(session_key)
        self.handshake_complete = True

    async def send_provision_frames(
        self,
        frames: list[bytes],
        *,
        pace_s: float = 0.08,
        wait_s: float = 45.0,
        keepalive_interval_s: float = 2.0,
    ) -> tuple[int, int] | None:
        if not self.handshake_complete:
            raise RuntimeError("perform_handshake() must complete before sending A1 11 frames")

        for i, frame in enumerate(frames):
            wire = self._codec.encrypt(frame)
            await self._transport.write_ctrl(wire)
            print(f"  TX [{i + 1}/{len(frames)}] len={len(wire)} cmd={frame[:3].hex()} (encrypted)", flush=True)
            if pace_s > 0:
                await asyncio.sleep(pace_s)

        keepalive_wire = self._codec.encrypt(build_keepalive_frame())
        deadline = asyncio.get_running_loop().time() + wait_s
        while True:
            rem = deadline - asyncio.get_running_loop().time()
            if rem <= 0:
                return None
            step = min(keepalive_interval_s, rem)
            try:
                raw = await asyncio.wait_for(self._notify_queue.get(), timeout=step)
            except asyncio.TimeoutError:
                try:
                    await self._transport.write_ctrl(keepalive_wire)
                except Exception as exc:
                    print(f"Keep-alive stopped ({exc}); link closed.", flush=True)
                    return None
                continue
            dec = self._codec.decrypt(raw)
            self.decrypted_notifications.append(dec)
            print(f"BLE RX (decrypted): {dec.hex()}", flush=True)
            if len(dec) >= 4 and dec[0] == 0xEE and dec[1] == 0x11:
                status, detail = dec[2], dec[3]
                print(
                    f"Wi-Fi config result (EE 11): status={status} detail={detail} "
                    f"({'SUCCESS' if status == 0 else 'FAILED'})",
                    flush=True,
                )
                return (status, detail)


async def send_over_esphome_proxy(
    *,
    proxy_host: str,
    proxy_port: int,
    noise_psk: str,
    mac: str,
    frames: list[bytes],
    bootstrap_key: bytes = DEFAULT_BOOTSTRAP_KEY,
    pace_s: float = 0.08,
    wait_s: float = 45.0,
) -> list[bytes]:
    """Connect to the H60B0 controller via an ESPHome BLE proxy, complete E7 handshake,
    and write the encrypted 0xA1 0x11 sequence."""
    from aioesphomeapi import APIClient

    mac_int = int(mac.replace(":", ""), 16)
    client = APIClient(proxy_host, proxy_port, password="", noise_psk=noise_psk)
    await client.connect(login=True)
    unsub_adv = None
    unsub_conn = None
    unsub_notify = None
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

        # Keep BLE advertisement subscription active until after disconnect!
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
                        (d.handle for d in ch.descriptors if d.uuid.lower() == CCCD_UUID),
                        None,
                    )
        if write_handle is None or notify_handle is None:
            raise RuntimeError(
                f"Could not find Govee GATT handles (write={write_handle}, notify={notify_handle})"
            )

        assert write_handle is not None
        wh = write_handle

        class _ProxyTransport:
            async def write_ctrl(self, data: bytes) -> None:
                await client.bluetooth_gatt_write(mac_int, wh, data, response=False)

        session = EncryptedProvisionSession(_ProxyTransport(), bootstrap_key=bootstrap_key)

        unsub_notify, _ = await client.bluetooth_gatt_start_notify(
            mac_int,
            notify_handle,
            lambda _h, data: session.on_ctrl_notify(bytes(data)),
        )
        if notify_cccd is not None:
            await client.bluetooth_gatt_write_descriptor(
                mac_int, notify_cccd, b"\x01\x00", timeout=10.0, wait_for_response=True
            )

        await session.perform_handshake()
        print("Govee E7 01 / E7 02 encrypted session handshake complete.", flush=True)
        print(
            f"Sending {len(frames)} encrypted A1 11 provisioning frames to {mac} "
            f"(write handle {write_handle})...",
            flush=True,
        )
        result = await session.send_provision_frames(frames, pace_s=pace_s, wait_s=wait_s)
        return result, session.decrypted_notifications
    finally:
        if unsub_notify is not None:
            try:
                await unsub_notify()
            except Exception:
                pass
        if unsub_conn is not None:
            try:
                await client.bluetooth_device_disconnect(mac_int, timeout=10.0)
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


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        description="Send encrypted BLE 0xA1 0x11 Wi-Fi + baseUrl provisioning to H60B0 Uplighter"
    )
    ap.add_argument("--ssid", required=True)
    ap.add_argument("--password-env", default="GOVEE_WIFI_PASSWORD", help="Env var holding Wi-Fi password")
    ap.add_argument("--base-url", required=True, help="Custom https://<hostname> registration URL")
    ap.add_argument("--tz-hours", type=int, default=-5)
    ap.add_argument("--tz-minutes", type=int, default=0)
    ap.add_argument("--run-mode", type=int, default=0)
    ap.add_argument("--iot-env", type=int, default=0)
    ap.add_argument("--wifi-type", type=int, default=0)
    ap.add_argument("--key-env", default=None, help="Optional env var holding 16-byte bootstrap key hex")
    ap.add_argument("--send", action="store_true", help="Actually send over BLE proxy (default: dry-run)")
    ap.add_argument("--proxy-host")
    ap.add_argument("--proxy-port", type=int, default=6053)
    ap.add_argument("--noise-psk-env", default="PROXY_PSK")
    ap.add_argument("--mac")
    args = ap.parse_args(argv)

    password = os.environ.get(args.password_env, "")
    if not password:
        ap.error(f"Environment variable {args.password_env} is empty or unset")

    bootstrap_key = DEFAULT_BOOTSTRAP_KEY
    if args.key_env:
        key_hex = os.environ.get(args.key_env, "").strip()
        if not key_hex:
            ap.error(f"Environment variable {args.key_env} is empty or unset")
        bootstrap_key = bytes.fromhex(key_hex)

    frames = build_wifi_provision_frames(
        args.ssid,
        password,
        args.base_url,
        tz_hours=args.tz_hours,
        tz_minutes=args.tz_minutes,
        run_mode=args.run_mode,
        iot_env=args.iot_env,
        wifi_type=args.wifi_type,
    )
    decoded = parse_wifi_provision_frames(frames)
    print(
        f"Built {len(frames)} valid 20-byte H60B0 A1 11 frames (encrypted on wire): "
        f"ssid={decoded['ssid']!r} pwd_len={len(decoded['password'])} "
        f"tz={decoded['tz_hours']:+d}:{decoded['tz_minutes']:02d} "
        f"wifi_type={decoded['wifi_type']} base_url={decoded['base_url']!r}"
    )

    if not args.send:
        print("Dry-run only (pass --send with --proxy-host and --mac to transmit).")
        return

    noise_psk = os.environ.get(args.noise_psk_env, "")
    if not args.proxy_host or not args.mac or not noise_psk:
        ap.error("--send requires --proxy-host, --mac, and --noise-psk-env")

    result, _notifications = asyncio.run(
        send_over_esphome_proxy(
            proxy_host=args.proxy_host,
            proxy_port=args.proxy_port,
            noise_psk=noise_psk,
            mac=args.mac,
            frames=frames,
            bootstrap_key=bootstrap_key,
        )
    )
    if result is None or result[0] != 0:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
