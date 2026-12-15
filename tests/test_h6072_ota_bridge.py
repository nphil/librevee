"""Offline unit & loopback tests for H6072 BLE baseUrl provisioning and local TLS/MQTT/HTTP OTA bridge."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import h6072_ble_provision as prov
import h6072_local_ota_bridge as bridge


def test_h6072_ble_provision_frames_roundtrip_and_checksums() -> None:
    frames = prov.build_wifi_provision_frames(
        "MyHomeWiFi",
        "secret-pass-123",
        "https://u-0123456789ab.ox.15ch.uk",
        tz_hours=-5,
        tz_minutes=0,
        run_mode=0,
        iot_env=0,
    )
    # Header + data chunks + 0xFF commit
    assert len(frames) >= 5
    assert frames[0][:3] == b"\xa1\x11\x00"
    assert frames[0][3] == len(frames) - 2
    assert frames[-1][:3] == b"\xa1\x11\xff"
    for f in frames:
        assert len(f) == 20
        assert prov.xor_checksum(f[:19]) == f[19]

    decoded = prov.parse_wifi_provision_frames(frames)
    assert decoded == {
        "ssid": "MyHomeWiFi",
        "password": "secret-pass-123",
        "run_mode": 0,
        "tz_hours": -5,
        "iot_env": 0,
        "tz_minutes": 0,
        "base_url": "https://u-0123456789ab.ox.15ch.uk",
    }


def test_h6072_ble_provision_rejects_bad_inputs() -> None:
    with pytest.raises(ValueError):
        prov.build_wifi_provision_frames("", "pw", "https://example.com")
    with pytest.raises(ValueError):
        prov.build_wifi_provision_frames("MyWiFi", "pw", "http://not-https.example.com")
    with pytest.raises(ValueError):
        prov.build_wifi_provision_frames("MyWiFi", "pw", "https://" + "a" * 130)


def test_h6072_local_ota_bridge_loopback_end_to_end() -> None:
    asyncio.run(bridge.run_self_test())


def test_mqtt_connect_trailing_bytes_drained_before_connack() -> None:
    """Govee QCloud SDK sends 12 extra bytes (e.g. b'l;2147483647') past CONNECT rem_len."""
    import ssl
    import struct
    import tempfile

    async def _run() -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            fw = tdir / "fw.bin"
            fw.write_bytes(b"A" * 1024)
            cert_pem, key_pem = bridge.generate_self_signed_server_cert("localhost")
            cert_p, key_p = tdir / "c.pem", tdir / "k.pem"
            cert_p.write_text(cert_pem)
            key_p.write_text(key_pem)

            state = bridge.BridgeState(
                fw_path=fw,
                bind_ip="127.0.0.1",
                hostname="localhost",
                http_port=0,
                https_port=0,
                mqtt_port=0,
            )
            srv_ctx = bridge._build_tls_ctx(cert_p, key_p)
            srv = await asyncio.start_server(
                lambda r, w: bridge._handle_mqtt_client(state, r, w),
                "127.0.0.1",
                0,
                ssl=srv_ctx,
            )
            port = srv.sockets[0].getsockname()[1]
            cli_ctx = ssl.create_default_context()
            cli_ctx.check_hostname = False
            cli_ctx.verify_mode = ssl.CERT_NONE

            async with srv:
                r, w = await asyncio.open_connection("127.0.0.1", port, ssl=cli_ctx)
                try:
                    cid = b"GD/test-client"
                    body = b"\x00\x04MQTT\x04\x02\x00\x3c" + struct.pack("!H", len(cid)) + cid
                    # Append 12 stray trailing bytes like Govee H6072's QCloud SDK does
                    pkt = b"\x10" + bridge._mqtt_rem_len(len(body)) + body + b"l;2147483647"
                    w.write(pkt)
                    await w.drain()

                    connack = await asyncio.wait_for(r.readexactly(4), timeout=5)
                    assert connack == b"\x20\x02\x00\x00"

                    # Follow immediately with SUBSCRIBE; stream must be aligned
                    sub_body = b"\x00\x01" + struct.pack("!H", len(cid)) + cid + b"\x00"
                    w.write(b"\x82" + bridge._mqtt_rem_len(len(sub_body)) + sub_body)
                    await w.drain()

                    suback = await asyncio.wait_for(r.readexactly(5), timeout=5)
                    assert suback == b"\x90\x03\x00\x01\x00"
                finally:
                    w.close()
                    await w.wait_closed()

    asyncio.run(_run())
