#!/usr/bin/env python3
"""Temporary local OTA (HTTP :80 + HTTPS :443) and MQTT 3.1.1 (:18883) server for H7131 Stage 1.

Also exposes a loopback-only control API on 127.0.0.1:18884 so we can inspect
connected clients, received MQTT telemetry, and send test commands to the heater.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import http.server
import json
import os
import re
import socketserver
import ssl
import struct
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any


def ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class SharedState:
    def __init__(
        self,
        fw_path: Path,
        bind_ip: str,
        http_port: int = 80,
        version_soft: str = "1.00.30",
        require_soft: str = "1.00.29",
        sku: str = "H7131",
    ) -> None:
        self.fw_path = fw_path
        self.fw_bytes = fw_path.read_bytes()
        self.fw_size = len(self.fw_bytes)
        self.fw_md5_full = hashlib.md5(self.fw_bytes).hexdigest()
        self.fw_md5_16 = self.fw_md5_full[8:24]
        self.fw_name = fw_path.name
        self.bind_ip = bind_ip
        self.http_port = http_port
        netloc = bind_ip if http_port == 80 else f"{bind_ip}:{http_port}"
        self.download_url = f"http://{netloc}/{fw_path.name}"
        self.version_soft = version_soft
        self.require_soft = require_soft
        self.sku = sku
        self.serve_ota = True

        self.lock = threading.Lock()
        self.ota_events: list[dict[str, Any]] = []
        self.mqtt_messages: list[dict[str, Any]] = []
        self.mqtt_clients: dict[str, dict[str, Any]] = {}
        self.mqtt_writers: dict[str, asyncio.StreamWriter] = {}
        self.mqtt_loop: asyncio.AbstractEventLoop | None = None
        self.next_pkt_id = 1

    def log(self, msg: str) -> None:
        line = f"[{ts()}] {msg}"
        print(line, flush=True)


def make_ota_handler(state: SharedState):
    class OTAHandler(http.server.BaseHTTPRequestHandler):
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
            raw_body = self.rfile.read(clen) if clen > 0 else b""
            body_text = raw_body.decode("utf-8", errors="replace")
            host = self.headers.get("Host", "")
            peer = self.client_address[0]
            state.log(f"HTTP POST {self.path} from {peer} Host={host!r} body={body_text!r}")

            req_json: dict[str, Any] = {}
            try:
                if body_text.strip():
                    req_json = json.loads(body_text)
            except Exception:
                pass

            with state.lock:
                state.ota_events.append(
                    {
                        "time": ts(),
                        "type": "POST",
                        "peer": peer,
                        "host": host,
                        "path": self.path,
                        "body": req_json or body_text,
                    }
                )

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
                    or "1.02.00"
                )
                sku = req_json.get("sku") or ""

                if (
                    state.serve_ota
                    and sku == state.sku
                    and cur_soft == state.require_soft
                ):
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
                    self._send_json(200, resp)
                    return
                else:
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
                    state.log(f"OTA NO-UPDATE -> {peer}: already at {cur_soft!r}")
                    self._send_json(200, resp)
                    return

            self._send_json(200, {"message": "success", "status": 200})

        def do_HEAD(self) -> None:
            self._handle_fw_get(send_body=False)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send_json(200, {"ok": True, "fw": state.fw_name, "size": state.fw_size})
                return
            self._handle_fw_get(send_body=True)

        def _handle_fw_get(self, send_body: bool) -> None:
            peer = self.client_address[0]
            rng = self.headers.get("Range")
            state.log(f"HTTP {'GET' if send_body else 'HEAD'} {self.path} from {peer} Range={rng!r}")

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
                    elif e_str:  # suffix range: last N bytes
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
                mv = memoryview(chunk)
                try:
                    while sent < len(chunk):
                        piece = mv[sent : sent + 16384]
                        self.wfile.write(piece)
                        sent += len(piece)
                    self.wfile.flush()
                    state.log(f"OTA DOWNLOAD COMPLETE -> {peer}: {sent}/{state.fw_size} bytes ({start}-{end})")
                    with state.lock:
                        state.ota_events.append(
                            {
                                "time": ts(),
                                "type": "DOWNLOAD_COMPLETE",
                                "peer": peer,
                                "start": start,
                                "end": end,
                                "sent": sent,
                            }
                        )
                except Exception as exc:
                    state.log(f"OTA DOWNLOAD INTERRUPTED -> {peer}: sent {sent}/{len(chunk)}: {exc}")

    return OTAHandler


class ThreadingTCPServerReuse(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


# ---------------- Minimal MQTT 3.1.1 Broker ----------------

def encode_rem_len(n: int) -> bytes:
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


async def read_mqtt_packet(
    reader: asyncio.StreamReader, state: SharedState | None = None, tag: str = ""
) -> tuple[int, int, bytes] | None:
    first = await reader.read(1)
    if not first:
        return None
    header = first[0]
    ptype = (header >> 4) & 0x0F
    flags = header & 0x0F

    mult = 1
    rem_len = 0
    len_bytes = bytearray()
    for _ in range(4):
        b_raw = await reader.read(1)
        if not b_raw:
            return None
        b = b_raw[0]
        len_bytes.append(b)
        rem_len += (b & 0x7F) * mult
        if not (b & 0x80):
            break
        mult *= 128

    if state:
        state.log(f"MQTT RX HDR [{tag}] hdr=0x{header:02x} (type={ptype} flags={flags}) len_bytes={len_bytes.hex()} rem_len={rem_len}")

    payload = await reader.readexactly(rem_len) if rem_len > 0 else b""
    return ptype, flags, payload


def build_mqtt_publish(topic: str, payload: bytes, qos: int = 0, pkt_id: int = 1) -> bytes:
    t_bytes = topic.encode("utf-8")
    body = struct.pack("!H", len(t_bytes)) + t_bytes
    header = 0x30 | ((qos & 0x03) << 1)
    if qos > 0:
        body += struct.pack("!H", pkt_id)
    body += payload
    return bytes([header]) + encode_rem_len(len(body)) + body


def parse_mqtt_string(buf: bytes, pos: int) -> tuple[str, int]:
    slen = struct.unpack("!H", buf[pos : pos + 2])[0]
    pos += 2
    s = buf[pos : pos + slen].decode("utf-8", errors="replace")
    return s, pos + slen


async def handle_mqtt_client(
    state: SharedState, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    peer_info = writer.get_extra_info("peername")
    peer = f"{peer_info[0]}:{peer_info[1]}" if peer_info else "unknown"
    client_id = f"anon-{peer}"
    state.log(f"MQTT TCP CONNECT from {peer}")

    try:
        while True:
            pkt = await read_mqtt_packet(reader, state, client_id)
            if pkt is None:
                break
            ptype, flags, data = pkt

            if ptype == 1:  # CONNECT
                pos = 0
                proto, pos = parse_mqtt_string(data, pos)
                proto_lvl = data[pos]
                conn_flags = data[pos + 1]
                keepalive = struct.unpack("!H", data[pos + 2 : pos + 4])[0]
                pos += 4
                client_id, pos = parse_mqtt_string(data, pos)

                will_topic = None
                will_msg = None
                if conn_flags & 0x04:  # Will flag
                    will_topic, pos = parse_mqtt_string(data, pos)
                    wlen = struct.unpack("!H", data[pos : pos + 2])[0]
                    pos += 2
                    will_msg = data[pos : pos + wlen].decode("utf-8", errors="replace")
                    pos += wlen
                username = None
                if conn_flags & 0x80:
                    if pos + 2 > len(data):
                        data += await reader.readexactly(pos + 2 - len(data))
                    ulen = struct.unpack("!H", data[pos : pos + 2])[0]
                    if pos + 2 + ulen > len(data):
                        extra = (pos + 2 + ulen) - len(data)
                        state.log(f"MQTT CONNECT consuming {extra} extra username bytes (qcloud rem_len quirk)")
                        data += await reader.readexactly(extra)
                    username, pos = parse_mqtt_string(data, pos)
                has_pass = bool(conn_flags & 0x40)
                if has_pass:
                    if pos + 2 > len(data):
                        data += await reader.readexactly(pos + 2 - len(data))
                    plen = struct.unpack("!H", data[pos : pos + 2])[0]
                    if pos + 2 + plen > len(data):
                        data += await reader.readexactly((pos + 2 + plen) - len(data))
                    _, pos = parse_mqtt_string(data, pos)

                state.log(
                    f"MQTT CONNECT peer={peer} client_id={client_id!r} proto={proto} v={proto_lvl} "
                    f"keepalive={keepalive} user={username!r} has_pass={has_pass} "
                    f"will_topic={will_topic!r} will_msg={will_msg!r}"
                )
                with state.lock:
                    state.mqtt_clients[client_id] = {
                        "peer": peer,
                        "connected_at": ts(),
                        "keepalive": keepalive,
                        "username": username,
                        "will_topic": will_topic,
                        "will_msg": will_msg,
                        "subscriptions": [],
                        "last_seen": ts(),
                    }
                    state.mqtt_writers[client_id] = writer

                # CONNACK: session present = 0, return code = 0 (Accepted)
                writer.write(b"\x20\x02\x00\x00")
                await writer.drain()

            elif ptype == 3:  # PUBLISH
                qos = (flags >> 1) & 0x03
                pos = 0
                topic, pos = parse_mqtt_string(data, pos)
                pkt_id = None
                if qos > 0:
                    pkt_id = struct.unpack("!H", data[pos : pos + 2])[0]
                    pos += 2
                msg_bytes = data[pos:]
                msg_text = msg_bytes.decode("utf-8", errors="replace")
                msg_parsed: Any = msg_text
                try:
                    msg_parsed = json.loads(msg_text)
                except Exception:
                    pass

                state.log(f"MQTT PUBLISH [{client_id}] qos={qos} topic={topic!r} payload={msg_text}")
                with state.lock:
                    if client_id in state.mqtt_clients:
                        state.mqtt_clients[client_id]["last_seen"] = ts()
                    state.mqtt_messages.append(
                        {
                            "time": ts(),
                            "dir": "rx",
                            "client_id": client_id,
                            "topic": topic,
                            "qos": qos,
                            "payload": msg_parsed,
                        }
                    )
                    state.mqtt_messages = state.mqtt_messages[-200:]

                if qos == 1 and pkt_id is not None:
                    writer.write(b"\x40\x02" + struct.pack("!H", pkt_id))
                    await writer.drain()
                elif qos == 2 and pkt_id is not None:
                    writer.write(b"\x50\x02" + struct.pack("!H", pkt_id))
                    await writer.drain()

            elif ptype == 4:  # PUBACK
                pkt_id = struct.unpack("!H", data[:2])[0] if len(data) >= 2 else 0
                state.log(f"MQTT PUBACK [{client_id}] pkt_id={pkt_id}")

            elif ptype == 6:  # PUBREL
                pkt_id = struct.unpack("!H", data[:2])[0] if len(data) >= 2 else 0
                writer.write(b"\x70\x02" + struct.pack("!H", pkt_id))
                await writer.drain()

            elif ptype == 8:  # SUBSCRIBE
                pkt_id = struct.unpack("!H", data[:2])[0]
                pos = 2
                granted = bytearray()
                topics = []
                while pos < len(data):
                    tfilter, pos = parse_mqtt_string(data, pos)
                    req_qos = data[pos]
                    pos += 1
                    topics.append((tfilter, req_qos))
                    granted.append(min(req_qos, 1))
                state.log(f"MQTT SUBSCRIBE [{client_id}] topics={topics}")
                with state.lock:
                    if client_id in state.mqtt_clients:
                        subs = state.mqtt_clients[client_id]["subscriptions"]
                        for tf, _ in topics:
                            if tf not in subs:
                                subs.append(tf)
                        state.mqtt_clients[client_id]["last_seen"] = ts()
                body = struct.pack("!H", pkt_id) + bytes(granted)
                writer.write(b"\x90" + encode_rem_len(len(body)) + body)
                await writer.drain()

            elif ptype == 10:  # UNSUBSCRIBE
                pkt_id = struct.unpack("!H", data[:2])[0]
                writer.write(b"\xb0\x02" + struct.pack("!H", pkt_id))
                await writer.drain()

            elif ptype == 12:  # PINGREQ
                with state.lock:
                    if client_id in state.mqtt_clients:
                        state.mqtt_clients[client_id]["last_seen"] = ts()
                writer.write(b"\xd0\x00")
                await writer.drain()

            elif ptype == 14:  # DISCONNECT
                state.log(f"MQTT DISCONNECT [{client_id}]")
                break

            else:
                state.log(f"MQTT UNKNOWN packet [{client_id}] type={ptype} flags={flags} len={len(data)}")

    except asyncio.IncompleteReadError as exc:
        state.log(f"MQTT INCOMPLETE [{client_id}] ({peer}): got {len(exc.partial)}/{exc.expected} bytes: {exc.partial!r} hex={exc.partial.hex()}")
    except Exception as exc:
        state.log(f"MQTT ERROR [{client_id}] ({peer}): {exc}")
    finally:
        with state.lock:
            if state.mqtt_writers.get(client_id) is writer:
                del state.mqtt_writers[client_id]
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
        state.log(f"MQTT CLOSED [{client_id}] ({peer})")


async def publish_to_client(
    state: SharedState, topic: str | None, payload_obj: Any, qos: int = 0
) -> dict[str, Any]:
    if isinstance(payload_obj, (dict, list)):
        payload_bytes = json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")
    else:
        payload_bytes = str(payload_obj).encode("utf-8")

    with state.lock:
        targets: list[tuple[str, asyncio.StreamWriter, str]] = []
        for cid, writer in list(state.mqtt_writers.items()):
            subs = state.mqtt_clients.get(cid, {}).get("subscriptions", [])
            chosen_topic = topic
            if not chosen_topic and subs:
                chosen_topic = subs[0]
            if chosen_topic:
                targets.append((cid, writer, chosen_topic))

        pkt_id = state.next_pkt_id
        state.next_pkt_id = (state.next_pkt_id % 65535) + 1

    if not targets:
        return {"ok": False, "error": "no connected MQTT clients with a topic"}

    sent_to = []
    for cid, writer, chosen_topic in targets:
        frame = build_mqtt_publish(chosen_topic, payload_bytes, qos=qos, pkt_id=pkt_id)
        writer.write(frame)
        await writer.drain()
        state.log(f"MQTT TX -> [{cid}] qos={qos} topic={chosen_topic!r} payload={payload_bytes.decode('utf-8', errors='replace')}")
        with state.lock:
            state.mqtt_messages.append(
                {
                    "time": ts(),
                    "dir": "tx",
                    "client_id": cid,
                    "topic": chosen_topic,
                    "qos": qos,
                    "payload": payload_obj,
                }
            )
        sent_to.append({"client_id": cid, "topic": chosen_topic})
    return {"ok": True, "sent_to": sent_to, "pkt_id": pkt_id}


def make_control_handler(state: SharedState):
    class ControlHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send(self, code: int, obj: Any) -> None:
            raw = json.dumps(obj, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/state":
                with state.lock:
                    data = {
                        "serve_ota": state.serve_ota,
                        "fw_name": state.fw_name,
                        "fw_size": state.fw_size,
                        "fw_md5_16": state.fw_md5_16,
                        "connected_clients": list(state.mqtt_writers.keys()),
                        "clients": state.mqtt_clients,
                        "ota_events": state.ota_events[-50:],
                        "mqtt_messages": state.mqtt_messages[-50:],
                    }
                self._send(200, data)
                return
            self._send(404, {"error": "not found"})

        def do_POST(self) -> None:
            clen = int(self.headers.get("Content-Length", "0") or "0")
            body = json.loads(self.rfile.read(clen).decode("utf-8")) if clen else {}
            if self.path == "/publish":
                if state.mqtt_loop is None:
                    self._send(500, {"ok": False, "error": "mqtt loop not ready"})
                    return
                fut = asyncio.run_coroutine_threadsafe(
                    publish_to_client(
                        state,
                        body.get("topic"),
                        body.get("payload", {}),
                        int(body.get("qos", 0)),
                    ),
                    state.mqtt_loop,
                )
                res = fut.result(timeout=5)
                self._send(200 if res.get("ok") else 400, res)
                return
            if self.path == "/ota_toggle":
                state.serve_ota = bool(body.get("serve_ota", False))
                state.log(f"Control: serve_ota={state.serve_ota}")
                self._send(200, {"ok": True, "serve_ota": state.serve_ota})
                return
            self._send(404, {"error": "not found"})

    return ControlHandler


def ensure_self_signed_cert(cert_dir: Path) -> tuple[Path, Path]:
    cert_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    cert_path = cert_dir / "temp_ota_cert.pem"
    key_path = cert_dir / "temp_ota_key.pem"
    if not (cert_path.exists() and key_path.exists()):
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(key_path),
                "-out",
                str(cert_path),
                "-days",
                "7",
                "-subj",
                "/CN=app.govee.com",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return cert_path, key_path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bind-ip", required=True, help="LAN IPv4 of this machine to bind the OTA/MQTT servers to")
    ap.add_argument("--http-port", type=int, default=80)
    ap.add_argument("--https-port", type=int, default=443)
    ap.add_argument("--mqtt-port", type=int, default=18883)
    ap.add_argument("--control-port", type=int, default=18884)
    ap.add_argument("--fw", required=True, type=Path)
    ap.add_argument("--version-soft", default="1.00.30")
    ap.add_argument("--require-soft", default="1.00.29")
    ap.add_argument("--sku", default="H7131", help="only offer the image to this SKU (H7131 heater default)")
    ap.add_argument("--cert-dir", default="/tmp/librevee-temp-cert", type=Path)
    args = ap.parse_args()

    state = SharedState(
        args.fw,
        args.bind_ip,
        http_port=args.http_port,
        version_soft=args.version_soft,
        require_soft=args.require_soft,
        sku=args.sku,
    )
    state.log(
        f"Loaded firmware {state.fw_path} size={state.fw_size} "
        f"md5_full={state.fw_md5_full} md5_16={state.fw_md5_16}"
    )

    # HTTP :80
    http_srv = ThreadingTCPServerReuse((args.bind_ip, args.http_port), make_ota_handler(state))
    threading.Thread(target=http_srv.serve_forever, daemon=True).start()
    state.log(f"HTTP OTA server listening on http://{args.bind_ip}:{args.http_port}")

    # HTTPS :443 (for device.govee.com if heater has https:// in NVRAM)
    cert_path, key_path = ensure_self_signed_cert(args.cert_dir)
    https_srv = ThreadingTCPServerReuse((args.bind_ip, args.https_port), make_ota_handler(state))
    ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    https_srv.socket = ssl_ctx.wrap_socket(https_srv.socket, server_side=True)
    threading.Thread(target=https_srv.serve_forever, daemon=True).start()
    state.log(f"HTTPS OTA server listening on https://{args.bind_ip}:{args.https_port}")

    # Loopback control API :18884
    ctrl_srv = ThreadingTCPServerReuse(("127.0.0.1", args.control_port), make_control_handler(state))
    threading.Thread(target=ctrl_srv.serve_forever, daemon=True).start()
    state.log(f"Control API listening on http://127.0.0.1:{args.control_port}")

    # Asyncio MQTT 3.1.1 broker :18883
    async def run_mqtt() -> None:
        state.mqtt_loop = asyncio.get_running_loop()
        srv = await asyncio.start_server(
            lambda r, w: handle_mqtt_client(state, r, w),
            args.bind_ip,
            args.mqtt_port,
        )
        state.log(f"MQTT 3.1.1 broker listening on tcp://{args.bind_ip}:{args.mqtt_port}")
        async with srv:
            await srv.serve_forever()

    asyncio.run(run_mqtt())


if __name__ == "__main__":
    main()
