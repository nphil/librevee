"""In-process local MQTT 3.1/3.1.1 broker and HTTP OTA endpoint for Librevee."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hashlib
import json
import logging
from pathlib import Path
import re
import struct
import time
from typing import Any

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import (
    DEFAULT_CLIENT_TIMEOUT_S,
    DEFAULT_ENABLE_MQTT_HUB,
    DEFAULT_ENABLE_OTA_ENDPOINT,
    DEFAULT_MQTT_HOST,
    DEFAULT_MQTT_PORT,
    DOMAIN,
    MODE_AUTO,
    MODE_FAN_ONLY,
    MODE_HIGH,
    MODE_LOW,
    MODE_MEDIUM,
    POST_COMMAND_REFRESH_DELAY_S,
    SIGNAL_DEVICE_NEW,
    SIGNAL_DEVICE_UPDATE,
    STATUS_POLL_INTERVAL_S,
)
from .protocol import (
    MQTT_CONNECT,
    MQTT_DISCONNECT,
    MQTT_PINGREQ,
    MQTT_PUBACK,
    MQTT_PUBLISH,
    MQTT_PUBREL,
    MQTT_SUBSCRIBE,
    MQTT_UNSUBSCRIBE,
    HeaterState,
    apply_status_payload,
    build_mqtt_connack,
    build_mqtt_pingresp,
    build_mqtt_puback,
    build_mqtt_pubcomp,
    build_mqtt_publish,
    build_mqtt_pubrec,
    build_mqtt_suback,
    build_mqtt_unsuback,
    build_ptreal_command,
    build_status_query,
    build_turn_command,
    cmd_child_lock,
    cmd_mode_auto,
    cmd_mode_fan_only,
    cmd_mode_heat,
    cmd_night_light_brightness,
    cmd_night_light_power,
    cmd_night_light_rgb,
    cmd_oscillation,
    extract_device_hash,
    parse_mqtt_connect,
    parse_mqtt_string,
    read_mqtt_packet,
)

_LOGGER = logging.getLogger(__name__)
_OTA_VIEW_KEY = f"{DOMAIN}_ota_view_registered"
_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")


# How long a just-sent power ON is assumed to be in effect before it is reported.
POWER_ON_SETTLE_SECONDS = 10.0

# Most heaters one hub tracks. The broker is unauthenticated, so anything on the LAN can publish
# a `GA/` status naming a new device id; without a cap that creates entities without end.
MAX_DEVICES = 16
# A heater's OTA check is a few hundred bytes of JSON; the endpoint is unauthenticated, so the
# body is read in pieces and refused (413) as soon as it passes this size.
MAX_OTA_BODY_BYTES = 16 * 1024


class _SessionRefused(Exception):
    """A second connection claims a heater whose live session comes from another address."""


@dataclass
class LibreveeDevice:
    """Live connection and decoded state for one Govee heater."""

    device_id: str
    connected: bool = False
    last_seen: float = 0.0
    power_on_sent: float = float("-inf")
    device_ip: str = ""
    client_id: str = ""
    topic_hash: str = ""
    gd_topic: str = ""
    ga_topic: str = ""
    state: HeaterState = field(default_factory=HeaterState)
    writer: asyncio.StreamWriter | None = None
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def has_status(self) -> bool:
        """Return True once at least one status payload has been decoded."""
        return self.state.has_status

    @property
    def sku(self) -> str:
        """Return the hardware SKU (e.g. H7131)."""
        return self.state.sku or "H7131"

    @property
    def sw_version(self) -> str:
        """Return the firmware version string."""
        return self.state.sw_version


@dataclass(frozen=True)
class StagedOta:
    """Optional locally staged OTA firmware image (off by default)."""

    sku: str
    version_soft: str
    filename: str
    fw_bytes: bytes
    size: int
    md5_16: str
    download_url: str
    target_current_soft: str | None = None


class LibreveeOtaView(HomeAssistantView):
    """Unauthenticated HTTP view serving POST /ota for local Govee devices."""

    url = "/ota"
    name = "librevee:ota"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        """Respond to a heater's OTA version check."""
        hass: HomeAssistant = request.app["hass"]
        hub: LibreveeHub | None = hass.data.get(DOMAIN, {}).get("active_hub")
        if hub is None or not hub.enable_ota_endpoint:
            return web.json_response(
                {"message": "Librevee OTA endpoint inactive", "status": 503},
                status=503,
            )

        if (request.content_length or 0) > MAX_OTA_BODY_BYTES:
            return web.json_response({"message": "Request too large", "status": 413}, status=413)
        body = bytearray()
        async for chunk in request.content.iter_chunked(4096):
            body += chunk
            if len(body) > MAX_OTA_BODY_BYTES:
                return web.json_response({"message": "Request too large", "status": 413}, status=413)

        req_json: dict[str, Any] = {}
        try:
            raw = body.decode("utf-8")
            if raw.strip():
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    req_json = parsed
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Ignoring malformed JSON body on POST /ota")

        return web.json_response(hub.build_ota_response(req_json), status=200)


class LibreveeOtaFileView(HomeAssistantView):
    """Optional unauthenticated firmware file view for staged local OTA."""

    url = "/ota/firmware/{filename}"
    name = "librevee:ota_firmware"
    requires_auth = False

    async def head(self, request: web.Request, filename: str) -> web.Response:
        return self._serve(request, filename, send_body=False)

    async def get(self, request: web.Request, filename: str) -> web.Response:
        return self._serve(request, filename, send_body=True)

    def _serve(
        self, request: web.Request, filename: str, *, send_body: bool
    ) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        hub: LibreveeHub | None = hass.data.get(DOMAIN, {}).get("active_hub")
        if hub is None or not hub.enable_ota_endpoint:
            return web.Response(status=404, text="Not found")

        fw_bytes = hub.get_staged_ota_bytes(filename)
        if fw_bytes is None:
            return web.Response(status=404, text="Not found")

        total = len(fw_bytes)
        start = 0
        end = total - 1
        status = 200
        headers: dict[str, str] = {"Accept-Ranges": "bytes"}

        rng = request.headers.get("Range")
        if rng:
            match = _RANGE_RE.match(rng.strip())
            if match:
                s_str, e_str = match.group(1), match.group(2)
                if s_str:
                    start = int(s_str)
                    if e_str:
                        end = min(int(e_str), total - 1)
                elif e_str:
                    # Suffix range "bytes=-N": the last N bytes.
                    start = max(0, total - int(e_str))
                if start >= total or start > end:
                    return web.Response(
                        status=416,
                        headers={"Content-Range": f"bytes */{total}"},
                    )
                status = 206
                headers["Content-Range"] = f"bytes {start}-{end}/{total}"

        chunk = fw_bytes[start : end + 1]
        headers["Content-Length"] = str(len(chunk))
        return web.Response(
            status=status,
            body=chunk if send_body else None,
            content_type="application/octet-stream",
            headers=headers,
        )


class LibreveeHub:
    """Local MQTT broker, OTA responder, and device coordinator for Librevee."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        enable_mqtt_hub: bool = DEFAULT_ENABLE_MQTT_HUB,
        mqtt_host: str = DEFAULT_MQTT_HOST,
        mqtt_port: int = DEFAULT_MQTT_PORT,
        enable_ota_endpoint: bool = DEFAULT_ENABLE_OTA_ENDPOINT,
        poll_interval: float = STATUS_POLL_INTERVAL_S,
        refresh_delay: float = POST_COMMAND_REFRESH_DELAY_S,
    ) -> None:
        self.hass = hass
        self.enable_mqtt_hub = enable_mqtt_hub
        self.mqtt_host = mqtt_host
        self.mqtt_port = mqtt_port
        self.enable_ota_endpoint = enable_ota_endpoint
        self.poll_interval = poll_interval
        self.refresh_delay = refresh_delay

        self.devices: dict[str, LibreveeDevice] = {}
        self._hash_to_device_id: dict[str, str] = {}
        self._server: asyncio.Server | None = None
        self.bound_port: int | None = None
        self._client_tasks: set[asyncio.Task[Any]] = set()
        self._refresh_tasks: dict[str, asyncio.Task[Any]] = {}
        self._writers: set[asyncio.StreamWriter] = set()
        self._staged_ota: StagedOta | None = None
        self._stopping = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def async_start(self) -> None:
        """Start the local MQTT TCP server and register the optional OTA view."""
        self._stopping = False
        self.hass.data.setdefault(DOMAIN, {})["active_hub"] = self

        if self.enable_ota_endpoint and not self.hass.data.get(_OTA_VIEW_KEY):
            self.hass.data[_OTA_VIEW_KEY] = True
            self.hass.http.register_view(LibreveeOtaView())
            self.hass.http.register_view(LibreveeOtaFileView())
            _LOGGER.info("Registered Librevee HTTP OTA view at /ota")

        if self.enable_mqtt_hub:
            self._server = await asyncio.start_server(
                self._on_client_connected,
                self.mqtt_host,
                self.mqtt_port,
            )
            if self._server.sockets:
                self.bound_port = self._server.sockets[0].getsockname()[1]
            _LOGGER.info(
                "Librevee MQTT hub listening on %s:%s",
                self.mqtt_host,
                self.bound_port,
            )
        else:
            _LOGGER.info(
                "Librevee started in card-only / ESPHome mode (MQTT hub disabled)"
            )

    async def async_stop(self) -> None:
        """Stop the MQTT TCP server and disconnect all clients cleanly."""
        self._stopping = True

        for task in list(self._refresh_tasks.values()):
            task.cancel()
        if self._refresh_tasks:
            await asyncio.gather(*self._refresh_tasks.values(), return_exceptions=True)
        self._refresh_tasks.clear()

        if self._server is not None:
            self._server.close()

        for writer in list(self._writers):
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

        for task in list(self._client_tasks):
            task.cancel()
        if self._client_tasks:
            await asyncio.gather(*self._client_tasks, return_exceptions=True)
        self._client_tasks.clear()
        self._writers.clear()

        if self._server is not None:
            # Python 3.12+ wait_closed() blocks until every client connection
            # is gone, so it must run after the clients above were closed.
            await self._server.wait_closed()
            self._server = None
            self.bound_port = None

        for dev in self.devices.values():
            was_connected = dev.connected
            dev.connected = False
            dev.writer = None
            if was_connected:
                self._notify_device_update(dev.device_id)

        domain_data = self.hass.data.get(DOMAIN)
        if isinstance(domain_data, dict) and domain_data.get("active_hub") is self:
            domain_data.pop("active_hub", None)

    def seed_device(self, device_id: str, *, sku: str = "H7131") -> LibreveeDevice:
        """Seed a previously registered device before it reconnects."""
        dev = self.devices.get(device_id)
        if dev is None:
            dev = LibreveeDevice(
                device_id=device_id,
                state=HeaterState(device_id=device_id, sku=sku),
            )
            self.devices[device_id] = dev
        return dev

    # ------------------------------------------------------------------
    # Optional staged OTA helper (off by default)
    # ------------------------------------------------------------------

    def stage_ota(
        self,
        *,
        sku: str,
        version_soft: str,
        fw_path: Path,
        download_url: str,
        target_current_soft: str | None = None,
    ) -> StagedOta:
        """Stage a local firmware binary to be offered on POST /ota."""
        fw_bytes = fw_path.read_bytes()
        md5_16 = hashlib.md5(fw_bytes).hexdigest()[8:24]  # noqa: S324 - Govee protocol
        staged = StagedOta(
            sku=sku,
            version_soft=version_soft,
            filename=fw_path.name,
            fw_bytes=fw_bytes,
            size=len(fw_bytes),
            md5_16=md5_16,
            download_url=download_url,
            target_current_soft=target_current_soft,
        )
        self._staged_ota = staged
        return staged

    def clear_staged_ota(self) -> None:
        """Disable any staged local OTA firmware offer."""
        self._staged_ota = None

    def get_staged_ota_bytes(self, filename: str) -> bytes | None:
        """Return staged OTA binary bytes if filename matches the active staged OTA."""
        staged = self._staged_ota
        if staged is not None and staged.filename == filename:
            return staged.fw_bytes
        return None

    def build_ota_response(self, req_json: dict[str, Any]) -> dict[str, Any]:
        """Build the Govee HTTP JSON response for POST /ota."""
        sku = str(req_json.get("sku") or "")
        hard = str(
            req_json.get("wifiVersionHard")
            or req_json.get("versionHard")
            or ""
        )
        soft = str(
            req_json.get("wifiVersionSoft")
            or req_json.get("versionSoft")
            or req_json.get("softVersion")
            or ""
        )

        staged = self._staged_ota
        if (
            staged is not None
            and sku == staged.sku
            and soft != staged.version_soft
            and (
                staged.target_current_soft is None
                or soft == staged.target_current_soft
            )
        ):
            return {
                "checkVersion": {
                    "sku": sku,
                    "versionHard": hard,
                    "versionSoft": staged.version_soft,
                    "needUpdate": True,
                    "downloadUrl": staged.download_url,
                    "channelType": 0,
                    "md5": staged.md5_16,
                    "size": staged.size,
                    "time": int(time.time()) // 60,
                },
                "message": "success",
                "status": 200,
            }

        return {
            "checkVersion": {
                "sku": sku,
                "versionHard": hard,
                "versionSoft": soft,
                "needUpdate": False,
            },
            "message": "success",
            "status": 200,
        }

    # ------------------------------------------------------------------
    # MQTT TCP client handling
    # ------------------------------------------------------------------

    def _on_client_connected(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.create_task(self._handle_client(reader, writer))
        self._client_tasks.add(task)
        task.add_done_callback(self._client_tasks.discard)

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer_info = writer.get_extra_info("peername")
        peer_ip = str(peer_info[0]) if peer_info else ""
        peer_str = f"{peer_info[0]}:{peer_info[1]}" if peer_info else "unknown"
        self._writers.add(writer)

        client_id = f"anon-{peer_str}"
        topic_hash: str | None = None
        gd_topic: str | None = None
        ga_topic: str | None = None
        session_device_id: str | None = None
        keepalive = 60
        poll_task: asyncio.Task[Any] | None = None

        _LOGGER.debug("MQTT TCP connection from %s", peer_str)

        try:
            while not self._stopping:
                read_timeout = (
                    max(float(keepalive) * 2.5, DEFAULT_CLIENT_TIMEOUT_S)
                    if keepalive > 0
                    else None
                )
                try:
                    pkt = await asyncio.wait_for(
                        read_mqtt_packet(reader), timeout=read_timeout
                    )
                except asyncio.TimeoutError:
                    _LOGGER.warning(
                        "MQTT client %s (%s) timed out after %.0fs",
                        client_id,
                        peer_str,
                        read_timeout or 0,
                    )
                    break

                if pkt is None:
                    break

                ptype, flags, data = pkt

                if ptype == MQTT_CONNECT:
                    conn = await parse_mqtt_connect(data, reader)
                    client_id = conn.client_id or client_id
                    keepalive = conn.keepalive
                    topic_hash = (
                        extract_device_hash(conn.username)
                        or extract_device_hash(conn.will_topic)
                        or extract_device_hash(conn.client_id)
                        or topic_hash
                    )
                    if topic_hash:
                        gd_topic = f"GD/{topic_hash}"
                        ga_topic = f"GA/{topic_hash}"
                    if conn.extra_bytes_consumed:
                        _LOGGER.debug(
                            "Consumed %d extra CONNECT bytes for %s (qcloud rem_len quirk)",
                            conn.extra_bytes_consumed,
                            client_id,
                        )
                    _LOGGER.debug(
                        "MQTT CONNECT peer=%s client_id=%s proto=%s v=%d keepalive=%d hash=%s",
                        peer_str,
                        client_id,
                        conn.protocol_name,
                        conn.protocol_level,
                        keepalive,
                        topic_hash,
                    )
                    writer.write(build_mqtt_connack(return_code=0))
                    await writer.drain()

                elif ptype == MQTT_SUBSCRIBE:
                    if len(data) < 2:
                        break
                    pkt_id = struct.unpack("!H", data[:2])[0]
                    pos = 2
                    granted: list[int] = []
                    subscribed_topics: list[str] = []
                    while pos < len(data):
                        tfilter, pos = parse_mqtt_string(data, pos)
                        req_qos = data[pos] if pos < len(data) else 0
                        pos += 1
                        subscribed_topics.append(tfilter)
                        granted.append(min(req_qos, 1))
                        found_hash = extract_device_hash(tfilter)
                        if found_hash:
                            topic_hash = found_hash
                            gd_topic = tfilter if tfilter.startswith("GD/") else f"GD/{found_hash}"
                            ga_topic = f"GA/{found_hash}"

                    writer.write(build_mqtt_suback(pkt_id, granted))
                    await writer.drain()
                    _LOGGER.debug(
                        "MQTT SUBSCRIBE [%s] topics=%s", client_id, subscribed_topics
                    )

                    if topic_hash and topic_hash in self._hash_to_device_id:
                        known_id = self._hash_to_device_id[topic_hash]
                        if known_id in self.devices:
                            session_device_id = known_id
                            dev = self.devices[known_id]
                            self._attach_writer(
                                dev,
                                writer=writer,
                                peer_ip=peer_ip,
                                client_id=client_id,
                                topic_hash=topic_hash,
                                gd_topic=gd_topic or f"GD/{topic_hash}",
                                ga_topic=ga_topic or f"GA/{topic_hash}",
                            )
                            self._notify_device_update(known_id)

                    if gd_topic and ga_topic:
                        await self._raw_publish(
                            writer,
                            gd_topic,
                            build_status_query(ga_topic),
                        )
                        if poll_task is None and self.poll_interval > 0:
                            poll_task = asyncio.create_task(
                                self._periodic_status_poll(writer, gd_topic, ga_topic)
                            )

                elif ptype == MQTT_PUBLISH:
                    qos = (flags >> 1) & 0x03
                    pos = 0
                    topic, pos = parse_mqtt_string(data, pos)
                    pkt_id: int | None = None
                    if qos > 0:
                        pkt_id = struct.unpack("!H", data[pos : pos + 2])[0]
                        pos += 2
                    payload_bytes = data[pos:]

                    if qos == 1 and pkt_id is not None:
                        writer.write(build_mqtt_puback(pkt_id))
                        await writer.drain()
                    elif qos == 2 and pkt_id is not None:
                        writer.write(build_mqtt_pubrec(pkt_id))
                        await writer.drain()

                    found_hash = extract_device_hash(topic)
                    if found_hash and not topic_hash:
                        topic_hash = found_hash
                        gd_topic = f"GD/{found_hash}"
                        ga_topic = f"GA/{found_hash}"

                    if topic.startswith("GA/"):
                        session_device_id = self._handle_ga_publish(
                            payload_bytes=payload_bytes,
                            writer=writer,
                            peer_ip=peer_ip,
                            client_id=client_id,
                            topic_hash=topic_hash or found_hash or "",
                            gd_topic=gd_topic or (f"GD/{found_hash}" if found_hash else ""),
                            ga_topic=topic,
                            current_device_id=session_device_id,
                        )
                    elif topic.startswith("LWT/"):
                        _LOGGER.debug(
                            "MQTT LWT [%s] topic=%s payload=%s",
                            client_id,
                            topic,
                            payload_bytes.decode("utf-8", errors="replace"),
                        )

                elif ptype == MQTT_PUBACK:
                    pass

                elif ptype == MQTT_PUBREL:
                    if len(data) >= 2:
                        pkt_id = struct.unpack("!H", data[:2])[0]
                        writer.write(build_mqtt_pubcomp(pkt_id))
                        await writer.drain()

                elif ptype == MQTT_UNSUBSCRIBE:
                    if len(data) >= 2:
                        pkt_id = struct.unpack("!H", data[:2])[0]
                        writer.write(build_mqtt_unsuback(pkt_id))
                        await writer.drain()

                elif ptype == MQTT_PINGREQ:
                    if session_device_id and session_device_id in self.devices:
                        self.devices[session_device_id].last_seen = time.monotonic()
                    writer.write(build_mqtt_pingresp())
                    await writer.drain()

                elif ptype == MQTT_DISCONNECT:
                    _LOGGER.debug("MQTT DISCONNECT [%s]", client_id)
                    break

                else:
                    _LOGGER.debug(
                        "Ignoring unsupported MQTT packet type=%d from %s",
                        ptype,
                        client_id,
                    )

        except _SessionRefused:
            _LOGGER.warning(
                "Refused MQTT client %s (%s): a live heater session from another address is open",
                client_id,
                peer_str,
            )
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
            _LOGGER.debug("MQTT client %s (%s) disconnected", client_id, peer_str)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Error handling MQTT client %s (%s)", client_id, peer_str)
        finally:
            if poll_task is not None:
                poll_task.cancel()
                await asyncio.gather(poll_task, return_exceptions=True)

            self._writers.discard(writer)

            if session_device_id and session_device_id in self.devices:
                dev = self.devices[session_device_id]
                if dev.writer is writer:
                    dev.connected = False
                    dev.writer = None
                    self._cancel_refresh(session_device_id)
                    self._notify_device_update(session_device_id)

            try:
                writer.close()
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass

    def _attach_writer(
        self,
        dev: LibreveeDevice,
        *,
        writer: asyncio.StreamWriter,
        peer_ip: str,
        client_id: str,
        topic_hash: str,
        gd_topic: str,
        ga_topic: str,
    ) -> None:
        live = dev.writer
        if (
            live is not None
            and live is not writer
            and dev.connected
            and not live.is_closing()
            and peer_ip
            and dev.device_ip
            and peer_ip != dev.device_ip
            and time.monotonic() - dev.last_seen < DEFAULT_CLIENT_TIMEOUT_S
        ):
            # The broker has no passwords, so a second host could take over a heater's session
            # and feed forged state. A heater that really moved to a new address gets in once
            # its old session has been silent for the client timeout.
            raise _SessionRefused
        old_writer = dev.writer
        if old_writer is not None and old_writer is not writer:
            try:
                old_writer.close()
            except Exception:  # noqa: BLE001
                pass
        if old_writer is not writer:
            # New session: the last decoded state may be out of date, so entities stay
            # unavailable (and no OFF is skipped) until the heater reports again.
            dev.state.has_status = False
        dev.writer = writer
        dev.connected = True
        dev.last_seen = time.monotonic()
        if peer_ip:
            dev.device_ip = peer_ip
        if client_id:
            dev.client_id = client_id
        if topic_hash:
            dev.topic_hash = topic_hash
            self._hash_to_device_id[topic_hash] = dev.device_id
        if gd_topic:
            dev.gd_topic = gd_topic
        if ga_topic:
            dev.ga_topic = ga_topic

    def _handle_ga_publish(
        self,
        *,
        payload_bytes: bytes,
        writer: asyncio.StreamWriter,
        peer_ip: str,
        client_id: str,
        topic_hash: str,
        gd_topic: str,
        ga_topic: str,
        current_device_id: str | None,
    ) -> str | None:
        try:
            payload = json.loads(payload_bytes.decode("utf-8"))
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Ignoring non-JSON payload on %s", ga_topic)
            return current_device_id

        if not isinstance(payload, dict):
            return current_device_id

        raw_dev_id = payload.get("device")
        device_id = (
            raw_dev_id
            if isinstance(raw_dev_id, str) and raw_dev_id
            else (current_device_id or topic_hash or client_id)
        )

        is_new = device_id not in self.devices
        dev = self.devices.get(device_id)
        if device_id not in self.devices and (len(self.devices) >= MAX_DEVICES or len(device_id) > 64):
            _LOGGER.warning("Ignoring status for an unknown device (limit %d)", MAX_DEVICES)
            return current_device_id
        if dev is None:
            dev = LibreveeDevice(
                device_id=device_id,
                state=HeaterState(device_id=device_id),
            )
            self.devices[device_id] = dev

        self._attach_writer(
            dev,
            writer=writer,
            peer_ip=peer_ip,
            client_id=client_id,
            topic_hash=topic_hash,
            gd_topic=gd_topic,
            ga_topic=ga_topic,
        )

        apply_status_payload(payload, dev.state)

        if is_new:
            self._notify_device_new(device_id)
        else:
            self._notify_device_update(device_id)

        return device_id

    async def _periodic_status_poll(
        self, writer: asyncio.StreamWriter, gd_topic: str, ga_topic: str
    ) -> None:
        """Periodically poll device status while connected."""
        while not self._stopping and not writer.is_closing():
            await asyncio.sleep(self.poll_interval)
            if self._stopping or writer.is_closing():
                break
            try:
                await self._raw_publish(writer, gd_topic, build_status_query(ga_topic))
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Periodic status poll stopped for %s", gd_topic)
                break

    async def _raw_publish(
        self,
        writer: asyncio.StreamWriter,
        topic: str,
        payload_obj: dict[str, Any],
        lock: asyncio.Lock | None = None,
    ) -> None:
        payload_bytes = json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")
        frame = build_mqtt_publish(topic, payload_bytes, qos=0)
        if lock is not None:
            async with lock:
                writer.write(frame)
                await writer.drain()
        else:
            writer.write(frame)
            await writer.drain()

    # ------------------------------------------------------------------
    # Dispatcher notifications
    # ------------------------------------------------------------------

    def _notify_device_new(self, device_id: str) -> None:
        async_dispatcher_send(self.hass, SIGNAL_DEVICE_NEW, device_id)

    def _notify_device_update(self, device_id: str) -> None:
        async_dispatcher_send(self.hass, f"{SIGNAL_DEVICE_UPDATE}_{device_id}")

    # ------------------------------------------------------------------
    # Device commands & post-command status refresh
    # ------------------------------------------------------------------

    def _cancel_refresh(self, device_id: str) -> None:
        task = self._refresh_tasks.pop(device_id, None)
        if task is not None and not task.done():
            task.cancel()

    def _schedule_status_refresh(self, device_id: str) -> None:
        if self._stopping:
            return
        self._cancel_refresh(device_id)

        async def _delayed() -> None:
            try:
                await asyncio.sleep(self.refresh_delay)
                await self.async_request_status(device_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Delayed status refresh failed for %s", device_id)
            finally:
                if self._refresh_tasks.get(device_id) is asyncio.current_task():
                    self._refresh_tasks.pop(device_id, None)

        self._refresh_tasks[device_id] = asyncio.create_task(_delayed())

    async def _publish_to_device(
        self, device_id: str, payload_obj: dict[str, Any], *, refresh: bool = True
    ) -> bool:
        dev = self.devices.get(device_id)
        if (
            dev is None
            or not dev.connected
            or dev.writer is None
            or dev.writer.is_closing()
            or not dev.gd_topic
        ):
            _LOGGER.warning("Cannot send command to disconnected device %s", device_id)
            return False

        await self._raw_publish(dev.writer, dev.gd_topic, payload_obj, lock=dev.write_lock)
        if refresh:
            self._schedule_status_refresh(device_id)
        return True

    async def async_request_status(self, device_id: str) -> bool:
        """Send an immediate status query to a connected heater."""
        dev = self.devices.get(device_id)
        if dev is None or not dev.ga_topic:
            return False
        return await self._publish_to_device(
            device_id,
            build_status_query(dev.ga_topic),
            refresh=False,
        )

    async def async_set_power(self, device_id: str, on: bool) -> bool:
        """Turn heater power on or off."""
        dev = self.devices.get(device_id)
        if dev is None or not dev.ga_topic:
            return False
        if on:
            dev.power_on_sent = time.monotonic()
        elif (
            dev.state.has_status
            and not dev.state.power
            and time.monotonic() - dev.power_on_sent > POWER_ON_SETTLE_SECONDS
        ):
            # A repeated OFF restarts the heater's fan cooldown cycle. An ON sent
            # moments ago may not be reported yet, so that OFF still goes out.
            return True
        return await self._publish_to_device(
            device_id,
            build_turn_command(dev.ga_topic, on),
            refresh=True,
        )

    async def async_send_ptreal(self, device_id: str, frames: list[str]) -> bool:
        """Send one or more 20-byte ptReal frames and schedule a status refresh."""
        dev = self.devices.get(device_id)
        if dev is None or not dev.ga_topic or not frames:
            return False

        sent_any = False
        for frame in frames:
            ok = await self._publish_to_device(
                device_id,
                build_ptreal_command(dev.ga_topic, [frame]),
                refresh=False,
            )
            if not ok:
                return False
            sent_any = True

        if sent_any:
            self._schedule_status_refresh(device_id)
        return sent_any

    async def async_set_mode(
        self,
        device_id: str,
        mode: str,
        *,
        power_on: bool = True,
        temp_f: float | None = None,
        auto_stop: bool | None = None,
    ) -> bool:
        """Switch heater operating mode (auto, low, medium, high, fan_only)."""
        dev = self.devices.get(device_id)
        if dev is None:
            return False

        if mode == MODE_FAN_ONLY:
            frame = cmd_mode_fan_only(power_on=power_on)
        elif mode == MODE_LOW:
            frame = cmd_mode_heat(1, power_on=power_on)
        elif mode == MODE_MEDIUM:
            frame = cmd_mode_heat(2, power_on=power_on)
        elif mode == MODE_HIGH:
            frame = cmd_mode_heat(3, power_on=power_on)
        elif mode == MODE_AUTO:
            target = (
                temp_f
                if temp_f is not None
                else (dev.state.target_temp_f if dev.state.target_temp_f is not None else 70.0)
            )
            stop = dev.state.auto_stop if auto_stop is None else auto_stop
            frame = cmd_mode_auto(
                target,
                auto_stop=stop,
                display_f=dev.state.display_f,
                power_on=power_on,
            )
        else:
            raise ValueError(f"Unsupported heater mode: {mode}")

        return await self.async_send_ptreal(device_id, [frame])

    async def async_set_auto_temp(
        self,
        device_id: str,
        temp_f: float,
        *,
        auto_stop: bool | None = None,
        power_on: bool = False,
    ) -> bool:
        """Set the thermostat target temperature in °F."""
        return await self.async_set_mode(
            device_id,
            MODE_AUTO,
            power_on=power_on,
            temp_f=temp_f,
            auto_stop=auto_stop,
        )

    async def async_set_auto_stop(self, device_id: str, auto_stop: bool) -> bool:
        """Toggle Auto Stop without forcing power on."""
        dev = self.devices.get(device_id)
        if dev is None:
            return False
        target = dev.state.target_temp_f if dev.state.target_temp_f is not None else 70.0
        frame = cmd_mode_auto(
            target,
            auto_stop=auto_stop,
            display_f=dev.state.display_f,
            power_on=False,
        )
        return await self.async_send_ptreal(device_id, [frame])

    async def async_set_oscillation(self, device_id: str, enabled: bool) -> bool:
        """Enable or disable heater oscillation."""
        return await self.async_send_ptreal(device_id, [cmd_oscillation(enabled)])

    async def async_set_child_lock(self, device_id: str, enabled: bool) -> bool:
        """Enable or disable heater child lock."""
        return await self.async_send_ptreal(device_id, [cmd_child_lock(enabled)])

    async def async_set_night_light(
        self,
        device_id: str,
        *,
        on: bool | None = None,
        brightness_pct: int | None = None,
        rgb: tuple[int, int, int] | None = None,
    ) -> bool:
        """Control the heater's RGB night light."""
        frames: list[str] = []
        if on is False:
            frames.append(cmd_night_light_power(False))
        else:
            if on is True:
                frames.append(cmd_night_light_power(True))
            if brightness_pct is not None:
                frames.append(cmd_night_light_brightness(brightness_pct))
            if rgb is not None:
                frames.append(cmd_night_light_rgb(*rgb))

        if not frames:
            return False
        return await self.async_send_ptreal(device_id, frames)
