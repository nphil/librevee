#!/usr/bin/env python3
"""Local HTTPS (:443) + HTTP (:80) OTA bridge for the H60B0 Uplighter (RTL8720CM SW 1.06.24).

Unlike H6072, stock H60B0 Wi-Fi firmware (1.06.24) does NOT require an MQTT ``channelRollback``
on ``:8883`` to check for updates. Verified directly from disassembly of
``H60B0_RTL8720CM_HW1.04.01_SW1.06.24_matter1.3_OTA.bin``:
  1. ``IOT_DynReg_Device`` (``0x9B039354``) POSTs to ``<baseUrl>/bff-iot/device/v1/config/endpoint``
     over HTTPS ``:443`` (verified against Amazon Root CA 1).
     ``http_restopic_json_unpack`` (``0x9B039A24``) requires ``status == 200`` and ``data``
     containing ``publish`` (``accountTopic``, ``gsTopic``), ``subscribe`` (``gdTopic``),
     ``certificate`` (``certificatePem`` & ``privateKey``, each ``1..2047`` chars),
     ``urls.otaUrl``, ``mqttAddress``, ``mqttPort``, and ``timeStamp``.
  2. ``_ota_check_version_task`` (``0x9B03B4C0``) checks that ``data.urls.otaUrl`` starts with
     ``"https"`` (``0x9B03B7E6``) and POSTs directly to ``otaUrl`` verbatim (``0x9B03B7F4``),
     e.g. ``https://<hostname>/device/rest/devices/v1/wifiCheckVersion``.
  3. ``qcloud_otalib_get_params`` (``0x9B03BCCC``) + ``_ota_callback`` (``0x9B03AA9E``) parse
     top-level ``status == 200`` and ``checkVersion`` containing ``versionSoft``, ``downloadUrl``,
     ``md5`` (EXACTLY 16 chars ``md5[8:24]``, verified at ``0x9B03B20A``–``0x9B03B214``),
     ``size``, and ``needUpdate: true``.
  4. ``ofc_Init`` (``0x9B03B32C``) downloads ``downloadUrl`` (``http://<lan-ip>/<file>``) over
     plain HTTP ``:80`` using ``Range: bytes=%d-%d`` requests.

Nothing in this script writes to a lamp by itself. Keep ``--cert-dir`` inside a
private, git-ignored directory (default ``captures/h60b0-local-cert``).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import http.server
import json
import os
import re
import socketserver
import ssl
import struct
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib import request as urllib_request

AMAZON_ROOT_CA_1_SHA256 = (
    "8ecde6884f3d87b1125ba31ac3fcb13d7016de7f57cc904fe1cb97c6ae98196e"
)
AMAZON_ROOT_CA_1_CROSS_SIGNED_SHA256 = (
    "87dcd4dc74640a322cd205552506d1be64f12596258096544986b4850bc72706"
)

DEFAULT_RELAY_URL = "https://openix.15ch.uk"
DEFAULT_GD_TOPIC = "GD/librevee-h60b0"
DEFAULT_ACCOUNT_TOPIC = "GA/librevee-h60b0"
DEFAULT_GS_TOPIC = "GS/librevee-h60b0"
DEFAULT_OTA_CHECK_PATH = "/device/rest/devices/v1/wifiCheckVersion"


def ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def _generate_self_signed_via_openssl(cn: str, *, san_dns: str | None = None, days: int = 365) -> tuple[str, str]:
    """Fallback RSA-2048 cert + PKCS#1 key generator using system ``openssl`` CLI."""
    import subprocess

    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        key_p = tdir / "key.pem"
        cert_p = tdir / "cert.pem"
        subprocess.run(
            ["openssl", "genrsa", "-traditional", "-out", str(key_p), "2048"],
            check=True,
            capture_output=True,
        )
        cmd = [
            "openssl",
            "req",
            "-new",
            "-x509",
            "-key",
            str(key_p),
            "-out",
            str(cert_p),
            "-days",
            str(days),
            "-subj",
            f"/CN={cn}",
        ]
        if san_dns:
            cmd.extend(["-addext", f"subjectAltName=DNS:{san_dns}"])
        subprocess.run(cmd, check=True, capture_output=True)
        return cert_p.read_text(encoding="ascii"), key_p.read_text(encoding="ascii")


def generate_device_client_cert() -> tuple[str, str]:
    """Generate a compact self-signed RSA-2048 cert + PKCS#1 key (<2047 chars each).

    H60B0 ``http_restopic_json_unpack`` (``0x9B039A24``) requires non-empty
    ``certificatePem`` and ``privateKey`` fitting inside the device cert buffer.
    """
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
    except ImportError:
        cert_pem, key_pem = _generate_self_signed_via_openssl("librevee-h60b0", days=365)
        if len(cert_pem) >= 2047 or len(key_pem) >= 2047:
            raise ValueError(f"Generated client cert/key too large: {len(cert_pem)}/{len(key_pem)}")
        return cert_pem, key_pem

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    subj = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, "librevee-h60b0")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subj)
        .issuer_name(subj)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    key_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    if len(cert_pem) >= 2047 or len(key_pem) >= 2047:
        raise ValueError(f"Generated client cert/key too large: {len(cert_pem)}/{len(key_pem)}")
    return cert_pem, key_pem


def generate_self_signed_server_cert(hostname: str) -> tuple[str, str]:
    """Generate a self-signed RSA-2048 server cert + key (for loopback --self-test only)."""
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
    except ImportError:
        return _generate_self_signed_via_openssl(hostname, san_dns=hostname, days=7)

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    subj = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, hostname)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subj)
        .issuer_name(subj)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=7))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    key_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    return cert_pem, key_pem


def issue_cert_via_relay(cert_dir: Path, relay_url: str = DEFAULT_RELAY_URL) -> tuple[str, Path, Path]:
    """Issue a real Amazon Root CA 1 certificate via the stateless Openix ACME relay."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

    cert_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    id_key_path = cert_dir / "identity.key"
    if id_key_path.exists():
        identity_key = serialization.load_pem_private_key(id_key_path.read_bytes(), password=None)
        if not isinstance(identity_key, ed25519.Ed25519PrivateKey):
            raise ValueError(f"{id_key_path} is not an Ed25519 private key")
    else:
        identity_key = ed25519.Ed25519PrivateKey.generate()
        _write_private(
            id_key_path,
            identity_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            ).decode("ascii"),
        )

    raw_pub = identity_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    pub_b64 = _b64u(raw_pub)
    base = relay_url.rstrip("/")

    req1 = urllib_request.Request(
        f"{base}/v1/hostname",
        data=json.dumps({"public_key_b64": pub_b64}).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "librevee-h60b0-bridge/1"},
        method="POST",
    )
    with urllib_request.urlopen(req1, timeout=30) as resp:
        info = json.loads(resp.read().decode("utf-8"))
    hostname = str(info["hostname"]).strip().lower()
    base_domain = str(info.get("base_domain", "")).strip().lower()
    if base_domain:
        expected = f"u-{hashlib.sha256(raw_pub).hexdigest()[:12]}.{base_domain}"
        if hostname != expected:
            raise RuntimeError(f"Relay returned unexpected hostname {hostname!r} (expected {expected!r})")

    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, hostname)]))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
        .sign(server_key, hashes.SHA256())
    )
    csr_pem = csr.public_bytes(serialization.Encoding.PEM).decode("ascii")
    csr_der = csr.public_bytes(serialization.Encoding.DER)
    now_ts = int(time.time())
    csr_hash = hashlib.sha256(csr_der).hexdigest()
    sig_b64 = _b64u(identity_key.sign(f"openix-issue:{now_ts}:{csr_hash}".encode("ascii")))

    req2 = urllib_request.Request(
        f"{base}/v1/issue",
        data=json.dumps(
            {
                "public_key_b64": pub_b64,
                "timestamp": now_ts,
                "csr_pem": csr_pem,
                "signature_b64": sig_b64,
            }
        ).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "librevee-h60b0-bridge/1"},
        method="POST",
    )
    with urllib_request.urlopen(req2, timeout=120) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    fullchain_pem = str(data["fullchain_pem"]).strip() + "\n"

    certs = x509.load_pem_x509_certificates(fullchain_pem.encode("ascii"))
    if not certs:
        raise RuntimeError("Empty certificate chain returned by relay")
    sans = certs[0].extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(
        x509.DNSName
    )
    if hostname not in [s.lower() for s in sans]:
        raise RuntimeError(f"Certificate SANs {sans} do not include {hostname}")
    fps = {c.fingerprint(hashes.SHA256()).hex() for c in certs}
    if not (fps & {AMAZON_ROOT_CA_1_SHA256, AMAZON_ROOT_CA_1_CROSS_SIGNED_SHA256}):
        issuers = " | ".join(c.issuer.rfc4514_string() for c in certs)
        if "Amazon Root CA 1" not in issuers:
            raise RuntimeError(f"Certificate chain does not chain to Amazon Root CA 1: {issuers}")

    key_pem = server_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    cert_path = cert_dir / "fullchain.pem"
    key_path = cert_dir / "server.key"
    _write_private(cert_path, fullchain_pem)
    _write_private(key_path, key_pem)
    _write_private(cert_dir / "hostname.txt", hostname + "\n")
    return hostname, cert_path, key_path


class BridgeState:
    def __init__(
        self,
        *,
        fw_path: Path,
        bind_ip: str,
        hostname: str,
        http_port: int = 80,
        https_port: int = 443,
        mqtt_port: int = 0,
        sku: str = "H60B0",
        require_soft: str = "1.06.24",
        version_soft: str = "1.06.99",
    ) -> None:
        self.fw_path = fw_path
        self.fw_bytes = fw_path.read_bytes()
        self.fw_size = len(self.fw_bytes)
        self.fw_md5_full = hashlib.md5(self.fw_bytes).hexdigest()
        self.fw_md5_16 = self.fw_md5_full[8:24]
        self.fw_name = fw_path.name
        self.bind_ip = bind_ip
        self.hostname = hostname
        self.http_port = http_port
        self.https_port = https_port
        self.mqtt_port = mqtt_port
        self.sku = sku
        self.require_soft = require_soft
        self.version_soft = version_soft

        http_netloc = bind_ip if http_port == 80 else f"{bind_ip}:{http_port}"
        self.download_url = f"http://{http_netloc}/{fw_path.name}"

        https_netloc = hostname if https_port == 443 else f"{hostname}:{https_port}"
        self.ota_url = f"https://{https_netloc}{DEFAULT_OTA_CHECK_PATH}"

        self.client_cert_pem, self.client_key_pem = generate_device_client_cert()
        self.gd_topic = DEFAULT_GD_TOPIC
        self.account_topic = DEFAULT_ACCOUNT_TOPIC
        self.gs_topic = DEFAULT_GS_TOPIC

        self.lock = threading.Lock()
        self.events: list[dict[str, Any]] = []
        self.registered = False
        self.mqtt_connected = False
        self.ota_checked = False
        self.download_completed = False
        self.download_completed_event = threading.Event()

    def log(self, msg: str) -> None:
        print(f"[{ts()}] {msg}", flush=True)

    def record(self, kind: str, **info: Any) -> None:
        with self.lock:
            self.events.append({"time": ts(), "kind": kind, **info})


class ThreadingHTTPServerReuse(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class ThreadingHTTPSServerReuse(ThreadingHTTPServerReuse):
    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: Any,
        tls_ctx: ssl.SSLContext,
        state: BridgeState,
    ) -> None:
        self._tls_ctx = tls_ctx
        self._bridge_state = state
        super().__init__(server_address, handler_cls)

    def finish_request(self, request: Any, client_address: Any) -> None:
        self._bridge_state.log(f"HTTPS TCP connect from {client_address}")
        try:
            tls_sock = self._tls_ctx.wrap_socket(request, server_side=True)
        except Exception as exc:
            self._bridge_state.log(f"HTTPS TLS handshake FAILED from {client_address}: {exc}")
            try:
                request.close()
            except Exception:
                pass
            return
        try:
            self._bridge_state.log(
                f"HTTPS TLS OK from {client_address}: {tls_sock.version()} {tls_sock.cipher()}"
            )
            super().finish_request(tls_sock, client_address)
        finally:
            try:
                tls_sock.close()
            except Exception:
                pass


def make_http_handler(state: BridgeState, *, scheme: str):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            clen = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(clen) if clen > 0 else b""
            body_text = raw.decode("utf-8", errors="replace")
            peer = self.client_address[0]
            host = self.headers.get("Host", "")
            state.log(f"{scheme.upper()} POST {self.path} from {peer} Host={host!r} body={body_text!r}")

            req_json: dict[str, Any] = {}
            try:
                if body_text.strip():
                    req_json = json.loads(body_text)
            except Exception:
                pass
            state.record(f"{scheme}_post", peer=peer, path=self.path, body=req_json or body_text)

            # 1. Device endpoint registration (HTTPS :443, verified @ 0x9B039A24)
            if "/bff-iot/device/v1/config/endpoint" in self.path:
                resp = {
                    "status": 200,
                    "message": "success",
                    "data": {
                        "publish": {
                            "accountTopic": state.account_topic,
                            "gsTopic": state.gs_topic,
                        },
                        "subscribe": {
                            "gdTopic": state.gd_topic,
                        },
                        "certificate": {
                            "certificatePem": state.client_cert_pem,
                            "privateKey": state.client_key_pem,
                        },
                        "urls": {
                            "otaUrl": state.ota_url,
                        },
                        "mqttAddress": state.hostname,
                        "mqttPort": 8883,
                        "timeStamp": int(time.time()),
                    },
                }
                state.registered = True
                state.log(f"REG OK -> {peer}: otaUrl={state.ota_url} gdTopic={state.gd_topic}")
                state.record("registered", peer=peer, sku=req_json.get("sku"))
                self._send_json(200, resp)
                return

            # 2. HTTPS (or HTTP) OTA version check (verified @ 0x9B03B4C0 / 0x9B03BCCC)
            if "wifiCheckVersion" in self.path or self.path.rstrip("/") == "/ota":
                cur_soft = (
                    req_json.get("wifiVersionSoft")
                    or req_json.get("versionSoft")
                    or req_json.get("softVersion")
                    or ""
                )
                cur_hard = (
                    req_json.get("wifiVersionHard")
                    or req_json.get("versionHard")
                    or "1.04.01"
                )
                sku = req_json.get("sku") or ""
                state.ota_checked = True
                if sku == state.sku and cur_soft == state.require_soft:
                    resp = {
                        "checkVersion": {
                            "sku": sku,
                            "versionHard": cur_hard,
                            "versionSoft": state.version_soft,
                            "needUpdate": True,
                            "downloadUrl": state.download_url,
                            "channelType": 0,
                            "md5": state.fw_md5_16,
                            "size": state.fw_size,
                            "time": int(time.time()) // 60,
                        },
                        "message": "success",
                        "status": 200,
                    }
                    state.log(
                        f"OTA OFFER -> {peer}: sku={sku} {cur_soft!r} -> {state.version_soft!r} "
                        f"url={state.download_url} size={state.fw_size} md5={state.fw_md5_16}"
                    )
                    state.record(
                        "ota_offer",
                        peer=peer,
                        sku=sku,
                        from_soft=cur_soft,
                        to_soft=state.version_soft,
                    )
                    self._send_json(200, resp)
                    return
                resp = {
                    "checkVersion": {
                        "sku": sku,
                        "versionHard": cur_hard,
                        "versionSoft": cur_soft or state.version_soft,
                        "needUpdate": False,
                    },
                    "message": "success",
                    "status": 200,
                }
                state.log(f"OTA NO-UPDATE -> {peer}: sku={sku!r} soft={cur_soft!r}")
                self._send_json(200, resp)
                return

            # 3. Other device notification endpoints
            self._send_json(200, {"status": 200, "message": "success"})

        def do_HEAD(self) -> None:
            self._handle_fw_get(send_body=False)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "sku": state.sku,
                        "hostname": state.hostname,
                        "ota_url": state.ota_url,
                        "fw": state.fw_name,
                        "size": state.fw_size,
                        "md5_16": state.fw_md5_16,
                        "registered": state.registered,
                        "mqtt_connected": state.mqtt_connected,
                        "ota_checked": state.ota_checked,
                        "download_completed": state.download_completed,
                    },
                )
                return
            self._handle_fw_get(send_body=True)

        def _handle_fw_get(self, *, send_body: bool) -> None:
            peer = self.client_address[0]
            rng = self.headers.get("Range")
            state.log(f"{scheme.upper()} {'GET' if send_body else 'HEAD'} {self.path} from {peer} Range={rng!r}")
            if self.path.lstrip("/") != state.fw_name:
                self._send_json(404, {"error": "not found", "path": self.path})
                return

            start = 0
            end = state.fw_size - 1
            is_partial = False
            if rng:
                m = re.match(r"bytes=(\d*)-(\d*)", rng.strip())
                if m:
                    s_str, e_str = m.group(1), m.group(2)
                    if s_str:
                        start = int(s_str)
                        if e_str:
                            end = min(int(e_str), state.fw_size - 1)
                    elif e_str:
                        start = max(0, state.fw_size - int(e_str))
                    if start >= state.fw_size or start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{state.fw_size}")
                        self.send_header("Content-Length", "0")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        return
                    is_partial = True

            chunk = state.fw_bytes[start : end + 1]
            if is_partial:
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{state.fw_size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Connection", "close")
            self.end_headers()

            if send_body:
                sent = 0
                next_log = 262144
                t_dl = time.monotonic()
                mv = memoryview(chunk)
                try:
                    import socket as _sock
                    try:
                        self.connection.setsockopt(_sock.SOL_SOCKET, _sock.SO_SNDBUF, 32768)
                    except OSError:
                        pass
                    while sent < len(chunk):
                        piece = mv[sent : sent + 4096]
                        self.wfile.write(piece)
                        sent += len(piece)
                        if sent >= next_log and sent < len(chunk):
                            elapsed = time.monotonic() - t_dl
                            state.log(
                                f"OTA DOWNLOAD PROGRESS -> {peer}: {sent}/{state.fw_size} bytes "
                                f"({100.0 * sent / state.fw_size:.1f}%, {elapsed:.1f}s)"
                            )
                            next_log += 262144
                    self.wfile.flush()
                    if end == state.fw_size - 1:
                        state.download_completed = True
                        state.download_completed_event.set()
                    elapsed = time.monotonic() - t_dl
                    state.log(
                        f"OTA DOWNLOAD CHUNK -> {peer}: {sent}/{state.fw_size} bytes "
                        f"({start}-{end}, {elapsed:.1f}s)"
                    )
                    state.record("download_chunk", peer=peer, start=start, end=end, sent=sent)
                except Exception as exc:
                    elapsed = time.monotonic() - t_dl
                    state.log(
                        f"OTA DOWNLOAD INTERRUPTED -> {peer}: {sent}/{state.fw_size} bytes "
                        f"({start}-{end}, {elapsed:.1f}s): {exc}"
                    )

    return Handler


def _build_tls_ctx(cert_path: Path, key_path: Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    # Allow TLS 1.2 cipher suites used by embedded mbedTLS 2.x stacks (RTL8720CM)
    try:
        ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
    except ssl.SSLError:
        pass
    ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _mqtt_rem_len(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n % 128
        n //= 128
        if n > 0:
            b |= 0x80
        out.append(b)
        if n == 0:
            break
    return bytes(out)


async def _read_mqtt_packet(
    reader: asyncio.StreamReader, state: BridgeState | None = None
) -> tuple[int, int, bytes] | None:
    while True:
        first = await reader.read(1)
        if not first:
            return None
        header = first[0]
        ptype = (header >> 4) & 0x0F
        if ptype == 0 or ptype == 15:
            if state is not None:
                state.log(f"MQTT skipping invalid header byte 0x{header:02x}")
            continue
        break
    flags = header & 0x0F
    mult = 1
    rem_len = 0
    for _ in range(4):
        b_raw = await reader.read(1)
        if not b_raw:
            return None
        b = b_raw[0]
        rem_len += (b & 0x7F) * mult
        if (b & 0x80) == 0:
            break
        mult *= 128
    payload = await reader.readexactly(rem_len) if rem_len > 0 else b""
    return ptype, flags, payload


async def _handle_mqtt_client(
    state: BridgeState, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    peer = writer.get_extra_info("peername")
    client_id = f"peer-{peer}"
    state.log(f"MQTT TLS client connected from {peer}")
    try:
        while True:
            pkt = await _read_mqtt_packet(reader, state)
            if pkt is None:
                break
            ptype, flags, payload = pkt
            if ptype == 1:  # CONNECT
                pos = 0
                if len(payload) >= 2:
                    plen = struct.unpack("!H", payload[pos : pos + 2])[0]
                    pos += 2 + plen + 4
                    if pos + 2 <= len(payload):
                        clen = struct.unpack("!H", payload[pos : pos + 2])[0]
                        pos += 2
                        client_id = payload[pos : pos + clen].decode("utf-8", errors="replace")
                extra = bytearray()
                while True:
                    try:
                        chunk = await asyncio.wait_for(reader.read(4096), timeout=0.15)
                        if not chunk:
                            break
                        extra.extend(chunk)
                    except asyncio.TimeoutError:
                        break
                extra_note = f" drained_extra={len(extra)}" if extra else ""
                state.mqtt_connected = True
                state.log(f"MQTT CONNECT client_id={client_id!r} len={len(payload)}{extra_note} from {peer}")
                state.record("mqtt_connect", peer=str(peer), client_id=client_id)
                writer.write(b"\x20\x02\x00\x00")
                await writer.drain()
            elif ptype == 8:  # SUBSCRIBE
                pkt_id = struct.unpack("!H", payload[0:2])[0]
                pos = 2
                grants = bytearray()
                topics = []
                while pos < len(payload):
                    tlen = struct.unpack("!H", payload[pos : pos + 2])[0]
                    pos += 2
                    topic = payload[pos : pos + tlen].decode("utf-8", errors="replace")
                    pos += tlen
                    qos = payload[pos] if pos < len(payload) else 0
                    pos += 1
                    topics.append(topic)
                    grants.append(min(qos, 1))
                state.log(f"MQTT SUBSCRIBE {client_id}: {topics}")
                suback_body = struct.pack("!H", pkt_id) + bytes(grants)
                writer.write(bytes([0x90]) + _mqtt_rem_len(len(suback_body)) + suback_body)
                await writer.drain()
            elif ptype == 3:  # PUBLISH
                qos = (flags >> 1) & 0x03
                tlen = struct.unpack("!H", payload[0:2])[0]
                pos = 2
                topic = payload[pos : pos + tlen].decode("utf-8", errors="replace")
                pos += tlen
                pkt_id = None
                if qos > 0:
                    pkt_id = struct.unpack("!H", payload[pos : pos + 2])[0]
                    pos += 2
                body_str = payload[pos:].decode("utf-8", errors="replace")
                state.log(f"MQTT PUBLISH {client_id} topic={topic!r} body={body_str[:200]!r}")
                if qos == 1 and pkt_id is not None:
                    writer.write(struct.pack("!BBH", 0x40, 2, pkt_id))
                    await writer.drain()
            elif ptype == 12:  # PINGREQ
                state.log(f"MQTT PINGREQ {client_id}")
                writer.write(b"\xD0\x00")
                await writer.drain()
            elif ptype == 14:  # DISCONNECT
                state.log(f"MQTT DISCONNECT {client_id}")
                break
    except Exception as exc:
        state.log(f"MQTT session ended for {client_id}: {exc}")
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def run_bridge(
    state: BridgeState, cert_path: Path, key_path: Path, *, ready_event: asyncio.Event | None = None
) -> None:
    tls_ctx = _build_tls_ctx(cert_path, key_path)

    http_srv = ThreadingHTTPServerReuse((state.bind_ip, state.http_port), make_http_handler(state, scheme="http"))
    https_srv = ThreadingHTTPSServerReuse(
        (state.bind_ip, state.https_port), make_http_handler(state, scheme="https"), tls_ctx, state
    )

    t_http = threading.Thread(target=http_srv.serve_forever, daemon=True)
    t_https = threading.Thread(target=https_srv.serve_forever, daemon=True)
    t_http.start()
    t_https.start()

    mqtt_srv = None
    if state.mqtt_port:
        mqtt_srv = await asyncio.start_server(
            lambda r, w: _handle_mqtt_client(state, r, w),
            host=state.bind_ip,
            port=state.mqtt_port,
            ssl=tls_ctx,
            reuse_address=True,
        )

    mqtt_note = f" | TLS MQTT {state.hostname}:{state.mqtt_port}" if state.mqtt_port else ""
    state.log(
        f"H60B0 Bridge ready: "
        f"HTTPS https://{state.hostname}:{state.https_port}{mqtt_note} | "
        f"otaUrl={state.ota_url} | "
        f"HTTP OTA {state.download_url} "
        f"(sku={state.sku} {state.require_soft}->{state.version_soft} size={state.fw_size} md5={state.fw_md5_16})"
    )
    if ready_event is not None:
        ready_event.set()
    try:
        await asyncio.Event().wait()
    finally:
        if mqtt_srv is not None:
            mqtt_srv.close()
            await mqtt_srv.wait_closed()
        http_srv.shutdown()
        https_srv.shutdown()
        http_srv.server_close()
        https_srv.server_close()


async def run_self_test() -> None:
    """Offline loopback end-to-end test: HTTPS config/endpoint -> HTTPS wifiCheckVersion -> HTTP Range OTA."""
    import socket

    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    http_p, https_p = _free_port(), _free_port()
    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        fw_data = os.urandom(32768)
        fw_path = tdir / "H60B0_test.ota.bin"
        fw_path.write_bytes(fw_data)

        cert_pem, key_pem = generate_self_signed_server_cert("localhost")
        cert_path = tdir / "server.pem"
        key_path = tdir / "server.key"
        cert_path.write_text(cert_pem)
        key_path.write_text(key_pem)

        state = BridgeState(
            fw_path=fw_path,
            bind_ip="127.0.0.1",
            hostname="localhost",
            http_port=http_p,
            https_port=https_p,
        )
        ready = asyncio.Event()
        task = asyncio.create_task(run_bridge(state, cert_path, key_path, ready_event=ready))
        await ready.wait()
        try:
            client_ctx = ssl.create_default_context(cafile=str(cert_path))

            # 1. HTTPS /bff-iot/device/v1/config/endpoint
            req = urllib_request.Request(
                f"https://localhost:{https_p}/bff-iot/device/v1/config/endpoint",
                data=json.dumps({"sku": "H60B0", "wifiSoftVersion": "1.06.24"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            reg_raw = await asyncio.to_thread(
                lambda: urllib_request.urlopen(req, context=client_ctx, timeout=5).read()
            )
            reg = json.loads(reg_raw)
            assert reg["status"] == 200
            assert len(reg["data"]["certificate"]["certificatePem"]) < 2047
            assert len(reg["data"]["certificate"]["privateKey"]) < 2047
            ota_url = reg["data"]["urls"]["otaUrl"]
            assert ota_url == f"https://localhost:{https_p}{DEFAULT_OTA_CHECK_PATH}"

            # 2. HTTPS POST to data.urls.otaUrl directly (no MQTT needed on H60B0!)
            chk_req = urllib_request.Request(
                ota_url,
                data=json.dumps(
                    {
                        "chip": 1,
                        "sku": "H60B0",
                        "wifiVersionHard": "1.04.01",
                        "wifiVersionSoft": "1.06.24",
                        "bleVersionHard": "3.05.01",
                        "bleVersionSoft": "1.00.15",
                    }
                ).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            ota_resp = json.loads(
                await asyncio.to_thread(
                    lambda: urllib_request.urlopen(chk_req, context=client_ctx, timeout=5).read()
                )
            )
            assert ota_resp["status"] == 200
            cv = ota_resp["checkVersion"]
            assert cv["needUpdate"] is True
            assert cv["versionSoft"] == "1.06.99"
            assert cv["size"] == len(fw_data)
            assert len(cv["md5"]) == 16
            assert cv["md5"] == hashlib.md5(fw_data).hexdigest()[8:24]
            assert cv["downloadUrl"].startswith(f"http://127.0.0.1:{http_p}/")

            # 3. HTTP Range download
            got = bytearray()
            for r in ("bytes=0-16383", f"bytes=16384-{len(fw_data) - 1}"):
                greq = urllib_request.Request(cv["downloadUrl"], headers={"Range": r})
                got.extend(await asyncio.to_thread(lambda gr=greq: urllib_request.urlopen(gr, timeout=5).read()))
            assert bytes(got) == fw_data
            assert await asyncio.to_thread(state.download_completed_event.wait, 2.0)
            assert state.registered is True
            assert state.ota_checked is True
            assert state.download_completed is True
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    print("SELF-TEST PASSED (H60B0 HTTPS config/endpoint -> HTTPS wifiCheckVersion -> HTTP Range OTA)")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Local HTTPS + HTTP OTA bridge for H60B0 Uplighter (1.06.24)")
    ap.add_argument("--self-test", action="store_true", help="Run offline loopback end-to-end test and exit")
    ap.add_argument("--issue-cert", action="store_true", help="Issue an Amazon Root CA 1 cert via Openix relay")
    ap.add_argument("--relay-url", default=DEFAULT_RELAY_URL)
    ap.add_argument("--cert-dir", type=Path, default=Path("captures/h60b0-local-cert"))
    ap.add_argument("--serve", action="store_true", help="Start HTTPS :443 and HTTP :80 bridge")
    ap.add_argument("--bind-ip", default="", help="Local LAN IPv4 to bind (required with --serve)")
    ap.add_argument("--http-port", type=int, default=80)
    ap.add_argument("--https-port", type=int, default=443)
    ap.add_argument("--mqtt-port", type=int, default=8883, help="Local TLS MQTT port (0 to disable)")
    ap.add_argument("--fw", type=Path, help="Firmware image to serve over HTTP OTA")
    ap.add_argument("--sku", default="H60B0")
    ap.add_argument("--require-soft", default="1.06.24")
    ap.add_argument("--version-soft", default="1.06.99")
    args = ap.parse_args(argv)

    if args.self_test:
        asyncio.run(run_self_test())
        return

    if args.issue_cert:
        hostname, cert_path, key_path = issue_cert_via_relay(args.cert_dir, args.relay_url)
        print(f"Issued Amazon Root CA 1 certificate for: {hostname}")
        print(f"  cert: {cert_path}")
        print(f"  key:  {key_path}")
        if not args.serve:
            return

    if args.serve:
        if not args.fw or not args.bind_ip:
            ap.error("--serve requires --fw <path> and --bind-ip <lan-ipv4>")
        cert_path = args.cert_dir / "fullchain.pem"
        key_path = args.cert_dir / "server.key"
        host_path = args.cert_dir / "hostname.txt"
        if not (cert_path.exists() and key_path.exists() and host_path.exists()):
            ap.error(f"Missing cert files in {args.cert_dir}; run with --issue-cert first")
        hostname = host_path.read_text().strip()
        state = BridgeState(
            fw_path=args.fw,
            bind_ip=args.bind_ip,
            hostname=hostname,
            http_port=args.http_port,
            https_port=args.https_port,
            mqtt_port=args.mqtt_port,
            sku=args.sku,
            require_soft=args.require_soft,
            version_soft=args.version_soft,
        )
        asyncio.run(run_bridge(state, cert_path, key_path))
        return

    ap.print_help()


if __name__ == "__main__":
    main()
