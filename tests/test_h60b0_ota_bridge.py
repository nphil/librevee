"""Offline unit, loopback & Unicorn tests for H60B0 encrypted BLE provisioning and local HTTPS/HTTP OTA bridge."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import socket
import ssl
import sys
import tempfile
from pathlib import Path
from urllib import error as urllib_error
from urllib import request as urllib_request

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import h60b0_ble_provision as prov  # noqa: E402
import h60b0_local_ota_bridge as bridge  # noqa: E402

H60B0_STOCK_PATH = ROOT / "captures/h60b0-ble-ota-2026-12-14/GoveeHomeHard_H60B0_3.05.01_1.00.15"


# ==============================================================================
# 1. H60B0 Encrypted BLE Provisioning (A1 11) Tests
# ==============================================================================


def test_h60b0_ble_provision_frames_roundtrip_encryption_and_checksums() -> None:
    frames = prov.build_wifi_provision_frames(
        "MyHomeWiFi",
        "secret-pass-123",
        "https://u-0123456789ab.ox.15ch.uk",
        tz_hours=-5,
        tz_minutes=30,
        run_mode=0,
        iot_env=1,
        wifi_type=2,
    )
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
        "iot_env": 1,
        "tz_minutes": 30,
        "base_url": "https://u-0123456789ab.ox.15ch.uk",
        "wifi_type": 2,
    }

    # Verify AES-128-ECB + RC4 encryption/decryption round-trip on all 20-byte frames
    codec = prov.GoveeBleCodec(b"SessionKey16Byte")
    enc = prov.encrypt_frames(frames, codec)
    for plain, wire in zip(frames, enc):
        assert len(wire) == 20
        assert wire != plain
    assert prov.decrypt_frames(enc, codec) == frames


def test_h60b0_ble_provision_rejects_bad_inputs() -> None:
    with pytest.raises(ValueError):
        prov.build_wifi_provision_frames("", "pw", "https://example.com")
    with pytest.raises(ValueError):
        prov.build_wifi_provision_frames("MyWiFi", "pw", "http://not-https.example.com")
    with pytest.raises(ValueError):
        prov.build_wifi_provision_frames("MyWiFi", "pw", "https://" + "a" * 130)
    with pytest.raises(ValueError):
        prov.build_wifi_provision_frames("MyWiFi", "pw", "https://example.com", wifi_type=256)


def test_h60b0_encrypted_provision_session_handshake_and_ee11(capsys: pytest.CaptureFixture[str]) -> None:
    session_key = b"H60B0ProvSessKey"
    wifi_secret = "UltraSecretWiFiPass!99"

    class FakeEncryptedCtrl:
        def __init__(self) -> None:
            self.stage = 1
            self.codec = prov.GoveeBleCodec(prov.DEFAULT_BOOTSTRAP_KEY)
            self.session: prov.EncryptedProvisionSession | None = None
            self.rx_wire: list[bytes] = []
            self.rx_plain_a1: list[bytes] = []
            self.keepalives_seen = 0

        async def write_ctrl(self, data: bytes) -> None:
            self.rx_wire.append(bytes(data))
            dec = self.codec.decrypt(bytes(data))
            assert len(dec) == 20 and prov.xor_checksum(dec[:19]) == dec[19]
            assert self.session is not None

            if self.stage == 1:
                assert dec[:2] == b"\xe7\x01"
                p = b"\xe7\x01" + session_key + b"\x00"
                self.session.on_ctrl_notify(self.codec.encrypt(p + bytes([prov.xor_checksum(p)])))
                self.stage = 2
            elif self.stage == 2:
                assert dec[:2] == b"\xe7\x02"
                p = b"\xe7\x02" + bytes(17)
                self.session.on_ctrl_notify(self.codec.encrypt(p + bytes([prov.xor_checksum(p)])))
                self.codec = prov.GoveeBleCodec(session_key)
                self.stage = 3
            else:
                if dec[:2] == b"\xa1\x11":
                    self.rx_plain_a1.append(dec)
                    if dec[2] == 0xFF:
                        # Send encrypted A1 11 ack right away
                        ack = bytes([0xA1, 0x11, 0x00]) + bytes(16)
                        self.session.on_ctrl_notify(
                            self.codec.encrypt(ack + bytes([prov.xor_checksum(ack)]))
                        )
                elif dec[:2] == b"\xaa\x01":
                    self.keepalives_seen += 1
                    # Reply with encrypted EE 11 success after first keep-alive
                    res = bytes([0xEE, 0x11, 0x00, 0x00]) + bytes(15)
                    self.session.on_ctrl_notify(
                        self.codec.encrypt(res + bytes([prov.xor_checksum(res)]))
                    )

    async def _run() -> None:
        fake = FakeEncryptedCtrl()
        sess = prov.EncryptedProvisionSession(fake, cmd_timeout=2.0)
        fake.session = sess

        frames = prov.build_wifi_provision_frames(
            "LabSSID",
            wifi_secret,
            "https://u-abcdef012345.ox.15ch.uk",
            tz_hours=-5,
            tz_minutes=0,
            wifi_type=0,
        )
        await sess.perform_handshake()
        result = await sess.send_provision_frames(
            frames, pace_s=0.0, wait_s=2.0, keepalive_interval_s=0.02
        )
        assert result == (0, 0)
        assert fake.keepalives_seen >= 1
        assert fake.rx_plain_a1 == frames
        # Confirm EVERY wire frame was encrypted
        for plain, wire in zip(frames, fake.rx_wire[2 : 2 + len(frames)]):
            assert wire != plain
        decoded = prov.parse_wifi_provision_frames(fake.rx_plain_a1)
        assert decoded["ssid"] == "LabSSID"
        assert decoded["password"] == wifi_secret
        assert decoded["base_url"] == "https://u-abcdef012345.ox.15ch.uk"

    asyncio.run(_run())
    out = capsys.readouterr().out
    assert wifi_secret not in out
    assert "MakingLifeSmarte" not in out


def test_h60b0_real_controller_a1_11_handler_unicorn_emits_exact_uart_c4() -> None:
    """Execute REAL H60B0 1.00.15 `0x0102B8AC` in Unicorn on our payload and verify UART `0xC4`!"""
    pytest.importorskip("unicorn")
    if not H60B0_STOCK_PATH.exists():
        pytest.skip("stock H60B0 binary not present")

    from controller_sim.sim import ControllerSim
    from unicorn import UC_HOOK_CODE
    from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2

    img = H60B0_STOCK_PATH.read_bytes()
    sim = ControllerSim(img)
    uart_frames: list[tuple[int, bytes]] = []
    ble_acks: list[bytes] = []

    def _hook(uc, addr, size, _ud):
        if addr == 0x0102D570:  # UART_SEND(cmd, payload, len)
            cmd = uc.reg_read(UC_ARM_REG_R0)
            ptr = uc.reg_read(UC_ARM_REG_R1)
            ln = uc.reg_read(UC_ARM_REG_R2)
            uart_frames.append((cmd, bytes(uc.mem_read(ptr, ln))))
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR) | 1)
        elif addr == 0x0102A280:  # BLE reply sender
            ble_acks.append(b"ack")
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR) | 1)
        elif addr == 0x0101292C:  # logger
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR) | 1)

    sim.uc.hook_add(UC_HOOK_CODE, _hook)

    payload = prov.build_wifi_provision_payload(
        "MyHomeWiFi",
        "Pass1234",
        "https://u-112233445566.ox.15ch.uk",
        tz_hours=-5,
        tz_minutes=30,
        run_mode=1,
        iot_env=2,
        wifi_type=3,
    )
    ptr = sim.scratch(payload)
    sim.call(0x0102B8AC, 0, 0, 0, ptr)

    assert len(uart_frames) == 1
    cmd, c4_bytes = uart_frames[0]
    assert cmd == 0xC4
    assert c4_bytes == prov.expected_uart_c4_payload(
        "MyHomeWiFi",
        "Pass1234",
        "https://u-112233445566.ox.15ch.uk",
        tz_hours=-5,
        tz_minutes=30,
        run_mode=1,
        iot_env=2,
        wifi_type=3,
    )
    assert len(ble_acks) == 1


# ==============================================================================
# 2. H60B0 Local HTTPS + HTTP OTA Bridge Tests
# ==============================================================================


def test_h60b0_local_ota_bridge_loopback_end_to_end() -> None:
    asyncio.run(bridge.run_self_test())


def test_h60b0_local_ota_bridge_endpoints_filters_and_http_ranges() -> None:
    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    async def _run() -> None:
        http_p, https_p = _free_port(), _free_port()
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            fw_data = os.urandom(20000)
            fw_path = tdir / "H60B0_fw.ota.bin"
            fw_path.write_bytes(fw_data)

            cert_pem, key_pem = bridge.generate_self_signed_server_cert("localhost")
            cert_path = tdir / "server.pem"
            key_path = tdir / "server.key"
            cert_path.write_text(cert_pem)
            key_path.write_text(key_pem)

            state = bridge.BridgeState(
                fw_path=fw_path,
                bind_ip="127.0.0.1",
                hostname="localhost",
                http_port=http_p,
                https_port=https_p,
                sku="H60B0",
                require_soft="1.06.24",
                version_soft="1.06.99",
            )
            ready = asyncio.Event()
            task = asyncio.create_task(bridge.run_bridge(state, cert_path, key_path, ready_event=ready))
            await ready.wait()
            try:
                client_ctx = ssl.create_default_context(cafile=str(cert_path))

                # 1. Endpoint registration schema (0x9B039A24)
                reg_req = urllib_request.Request(
                    f"https://localhost:{https_p}/bff-iot/device/v1/config/endpoint",
                    data=json.dumps({"sku": "H60B0"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                reg = json.loads(
                    await asyncio.to_thread(
                        lambda: urllib_request.urlopen(reg_req, context=client_ctx, timeout=5).read()
                    )
                )
                assert reg["status"] == 200
                data = reg["data"]
                assert 1 <= len(data["publish"]["accountTopic"]) < 64
                assert 1 <= len(data["subscribe"]["gdTopic"]) < 64
                assert 1 <= len(data["certificate"]["certificatePem"]) < 2047
                assert 1 <= len(data["certificate"]["privateKey"]) < 2047
                ota_url = data["urls"]["otaUrl"]
                assert ota_url.startswith("https://")
                assert ota_url.endswith("/device/rest/devices/v1/wifiCheckVersion")

                # 2. Wrong SKU or already-updated version -> needUpdate: False
                for bad_body in (
                    {"sku": "H6072", "wifiVersionSoft": "1.06.24", "wifiVersionHard": "1.04.01"},
                    {"sku": "H60B0", "wifiVersionSoft": "1.06.99", "wifiVersionHard": "1.04.01"},
                ):
                    r = urllib_request.Request(
                        ota_url,
                        data=json.dumps(bad_body).encode(),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    resp = json.loads(
                        await asyncio.to_thread(
                            lambda req=r: urllib_request.urlopen(req, context=client_ctx, timeout=5).read()
                        )
                    )
                    assert resp["status"] == 200
                    assert resp["checkVersion"]["needUpdate"] is False

                # 3. Matching H60B0 1.06.24 -> needUpdate: True + exact 16-char md5[8:24]
                ok_req = urllib_request.Request(
                    ota_url,
                    data=json.dumps(
                        {"sku": "H60B0", "wifiVersionSoft": "1.06.24", "wifiVersionHard": "1.04.01"}
                    ).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                ok_resp = json.loads(
                    await asyncio.to_thread(
                        lambda: urllib_request.urlopen(ok_req, context=client_ctx, timeout=5).read()
                    )
                )
                cv = ok_resp["checkVersion"]
                assert cv["needUpdate"] is True
                assert cv["md5"] == hashlib.md5(fw_data).hexdigest()[8:24]
                assert len(cv["md5"]) == 16
                assert cv["size"] == len(fw_data)

                # 4. HTTP HEAD, 200 full GET, 206 Range GET, 416 bad Range, 404 unknown path, /health
                head_req = urllib_request.Request(cv["downloadUrl"], method="HEAD")
                head_len = await asyncio.to_thread(
                    lambda: urllib_request.urlopen(head_req, timeout=5).headers["Content-Length"]
                )
                assert int(head_len) == len(fw_data)

                full_body = await asyncio.to_thread(
                    lambda: urllib_request.urlopen(cv["downloadUrl"], timeout=5).read()
                )
                assert full_body == fw_data
                assert await asyncio.to_thread(state.download_completed_event.wait, 2.0)

                rng_req = urllib_request.Request(cv["downloadUrl"], headers={"Range": "bytes=100-599"})
                status_206, cr_hdr, part_body = await asyncio.to_thread(
                    lambda: _fetch_with_status(rng_req)
                )
                assert status_206 == 206
                assert cr_hdr == f"bytes 100-599/{len(fw_data)}"
                assert part_body == fw_data[100:600]

                bad_rng_req = urllib_request.Request(
                    cv["downloadUrl"], headers={"Range": f"bytes={len(fw_data) + 10}-"}
                )
                with pytest.raises(urllib_error.HTTPError) as exc_416:
                    await asyncio.to_thread(lambda: urllib_request.urlopen(bad_rng_req, timeout=5))
                assert exc_416.value.code == 416

                with pytest.raises(urllib_error.HTTPError) as exc_404:
                    await asyncio.to_thread(
                        lambda: urllib_request.urlopen(f"http://127.0.0.1:{http_p}/nope.bin", timeout=5)
                    )
                assert exc_404.value.code == 404

                health = json.loads(
                    await asyncio.to_thread(
                        lambda: urllib_request.urlopen(f"http://127.0.0.1:{http_p}/health", timeout=5).read()
                    )
                )
                assert health["ok"] is True
                assert health["sku"] == "H60B0"
                assert health["registered"] is True
                assert health["ota_checked"] is True
                assert health["download_completed"] is True
            finally:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    asyncio.run(_run())


def _fetch_with_status(req: urllib_request.Request) -> tuple[int, str, bytes]:
    with urllib_request.urlopen(req, timeout=5) as resp:
        return resp.status, str(resp.headers.get("Content-Range", "")), resp.read()
