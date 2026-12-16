"""Encrypted ESPHome native API transport for Librevee lamps, with optional fast UDP streaming.

Implements the same transport contract as `LanLamp` so `LibreveeLamp`, all entities,
AI looks, palettes, effects, previews and the Lovelace light card work identically —
except state changes push instantaneously over encrypted TCP (`aioesphomeapi`) while
high-rate `razer` streaming frames can bypass TCP directly over UDP port 4003.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from dataclasses import dataclass
import inspect
import json
import logging
import math
import re
import socket
from typing import TYPE_CHECKING, Any

from .const import DEFAULT_ESPHOME_PORT, DEFAULT_UDP_STREAM
from .frames import frames_to_b64
from .lan import (
    COMMAND_PORT,
    MAX_FRAMES_PER_MESSAGE,
    MIN_MESSAGE_INTERVAL_S,
    LanClient,
    LanDevice,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

_CTRL_VER_RE = re.compile(
    r"(?P<sku>H[0-9A-Za-z]+)\s+BLE\s+hw\s+(?P<ble_hw>\S+)\s+sw\s+(?P<ble_sw>\S+)"
)

H6072_RGB_BYTES = 132 * 3  # 396 bytes (132 x RGB)
H6072_WHITE_CH_CAP = 2399


def _import_aioesphomeapi() -> Any:
    """Lazy-import `aioesphomeapi` (provided by Home Assistant's built-in `esphome` component)."""
    import aioesphomeapi  # noqa: PLC0415

    return aioesphomeapi


@dataclass
class _Item:
    kind: str  # "msg" | "frames" | "status"
    payload: Any
    key: str | None = None
    started: bool = False


class EsphomeLampTransport:
    """One Librevee lamp over ESPHome's Noise-encrypted native API (+ optional UDP `razer`)."""

    def __init__(
        self,
        hass: HomeAssistant,
        ip: str,
        *,
        port: int = DEFAULT_ESPHOME_PORT,
        noise_psk: str,
        device_id: str | None = None,
        sku: str = "",
        udp_stream: bool = DEFAULT_UDP_STREAM,
        udp_client: LanClient | None = None,
        udp_port: int = COMMAND_PORT,
        min_interval: float = MIN_MESSAGE_INTERVAL_S,
        max_frames: int = MAX_FRAMES_PER_MESSAGE,
        on_status: Callable[[dict[str, Any]], None] | None = None,
        on_connected: Callable[[bool], None] | None = None,
        on_seen: Callable[[LanDevice], None] | None = None,
        on_pt_reply: Callable[[str], None] | None = None,
        on_rf_event: Callable[[dict[str, Any]], None] | None = None,
        on_microphone: Callable[[dict[str, Any]], None] | None = None,
        client_factory: Callable[..., Any] | None = None,
        reconnect_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._hass = hass
        self._ip = ip
        self._port = int(port)
        self._noise_psk = noise_psk.strip()
        self.device_id = device_id
        self._sku = sku
        self._udp_stream = bool(udp_stream)
        self._udp_client = udp_client
        self._udp_port = int(udp_port)
        self._udp_sock: socket.socket | None = None
        self._min_interval = min_interval
        self._max_frames = max_frames
        self._on_status = on_status
        self._on_connected = on_connected
        self._on_seen = on_seen
        self._on_pt_reply = on_pt_reply
        self._on_rf_event = on_rf_event
        self._on_microphone = on_microphone
        self._client_factory = client_factory
        self._reconnect_factory = reconnect_factory

        self.connected = False
        self._api_connected = False
        self._identity_mismatch = False
        self.controller_link_ok: bool | None = None
        self.last_command_at: float | None = None
        self.last_pt_reply: str | None = None
        self.controller_patched: bool = False
        self.controller_patch_caps: int = 0
        self.controller_num_pixels: int | None = None
        self.microphone_enabled: bool | None = None
        self.microphone_level: int | None = None
        self.microphone_peak: int | None = None
        self.microphone_beat: bool | None = None

        self._client: Any = None
        self._reconnect: Any = None
        self._connect_task: asyncio.Task[None] | None = None
        self._rebind_task: asyncio.Task[None] | None = None
        self._rebind_lock = asyncio.Lock()
        self._services: dict[str, Any] = {}
        self._entity_keys: dict[int, str] = {}
        self._mic_switch_key: int | None = None
        self._mic_switch_device_id: int = 0
        self._rf_event_primed: bool = False
        self._last_rf_seq: int | None = None
        self._wifi_hw: str = ""
        self._wifi_sw: str = ""
        self._ble_hw: str = ""
        self._ble_sw: str = ""
        self._reported_device_id: str = device_id or ""

        self._queue: list[_Item] = []
        self._wake = asyncio.Event()
        self._last_sent = float("-inf")
        self._first_reply = asyncio.Event()
        self._sender_task: asyncio.Task[None] | None = None
        self._started = False
        self._stopping = False

    @property
    def ip(self) -> str:
        return self._ip

    @property
    def port(self) -> int:
        return self._port

    @property
    def udp_stream(self) -> bool:
        return self._udp_stream

    @property
    def has_microphone_switch(self) -> bool:
        return self._mic_switch_key is not None

    @property
    def has_stream_h6072(self) -> bool:
        return "lamp_stream_h6072" in self._services

    @property
    def has_stream_stop(self) -> bool:
        return "lamp_stream_stop" in self._services

    def set_ip(self, ip: str) -> None:
        if ip == self._ip:
            return
        self._ip = ip
        if self._started and not self._stopping:
            if self._rebind_task is not None and not self._rebind_task.done():
                self._rebind_task.cancel()
            self._rebind_task = self._hass.async_create_background_task(
                self._async_reconnect_new_ip(),
                f"librevee-esphome-rebind-{self.device_id or ip}",
            )

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._stopping = False
        self._sender_task = asyncio.create_task(
            self._sender(), name=f"librevee-esphome-send-{self._ip}"
        )
        self._start_client()

    def _start_client(self) -> None:
        if self._client_factory is not None:
            client = self._client_factory(
                self._ip,
                self._port,
                "",
                noise_psk=self._noise_psk,
            )
        else:
            api = _import_aioesphomeapi()
            client = api.APIClient(
                self._ip,
                self._port,
                "",
                noise_psk=self._noise_psk,
                client_info="Librevee Home Assistant",
            )
        self._client = client

        if self._reconnect_factory is not None:
            reconnect = self._reconnect_factory(
                client=client,
                on_connect=self._on_api_connect,
                on_disconnect=self._on_api_disconnect,
                on_connect_error=self._on_api_connect_error,
                name=f"librevee-{self.device_id or self._ip}",
            )
        else:
            api = _import_aioesphomeapi()
            reconnect = api.ReconnectLogic(
                client=client,
                on_connect=self._on_api_connect,
                on_disconnect=self._on_api_disconnect,
                on_connect_error=self._on_api_connect_error,
                name=f"librevee-{self.device_id or self._ip}",
                zeroconf_wake=False,
            )
        self._reconnect = reconnect
        self._connect_task = self._hass.async_create_background_task(
            reconnect.start(),
            f"librevee-esphome-connect-{self.device_id or self._ip}",
        )

    async def _async_reconnect_new_ip(self) -> None:
        async with self._rebind_lock:
            await self._stop_client()
            if not self._stopping:
                self._start_client()

    async def _stop_client(self) -> None:
        connect_task = self._connect_task
        self._connect_task = None
        if connect_task is not None and not connect_task.done():
            connect_task.cancel()
            try:
                await connect_task
            except asyncio.CancelledError:
                pass
        reconnect = self._reconnect
        client = self._client
        self._reconnect = None
        self._client = None
        self._services.clear()
        self._entity_keys.clear()
        self._mic_switch_key = None
        self._mic_switch_device_id = 0
        self._rf_event_primed = False
        self._last_rf_seq = None
        self.microphone_level = None
        self.microphone_peak = None
        self.microphone_beat = None
        if reconnect is not None:
            try:
                await reconnect.stop()
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Error stopping ESPHome reconnect logic for %s: %s", self._ip, err)
        if client is not None:
            try:
                await client.disconnect()
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Error disconnecting ESPHome client for %s: %s", self._ip, err)
        self._api_connected = False
        self._refresh_connected()

    async def async_stop(self) -> None:
        self._stopping = True
        self._started = False
        rebind_task = self._rebind_task
        self._rebind_task = None
        if rebind_task is not None and not rebind_task.done():
            rebind_task.cancel()
            try:
                await rebind_task
            except asyncio.CancelledError:
                pass
        if self._sender_task is not None:
            self._sender_task.cancel()
            try:
                await self._sender_task
            except asyncio.CancelledError:
                pass
            self._sender_task = None
        await self._stop_client()
        if self._udp_sock is not None:
            try:
                self._udp_sock.close()
            except OSError:
                pass
            self._udp_sock = None

    async def async_drain(self, timeout: float) -> None:
        """Wait until every queued command has been sent (or the link drops)."""
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while self.connected and loop.time() < end and any(
            i.kind in ("msg", "frames") for i in self._queue
        ):
            await asyncio.sleep(0.05)

    async def async_wait_first_reply(self, timeout: float) -> bool:
        try:
            await asyncio.wait_for(self._first_reply.wait(), timeout)
        except TimeoutError:
            return False
        return True

    # -- ESPHome connection callbacks ---------------------------------------------------

    async def _on_api_connect(self) -> None:
        client = self._client
        if client is None or self._stopping:
            return
        try:
            info = await client.device_info()
            entities, services = await client.list_entities_services()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("ESPHome handshake failed for %s: %s", self._ip, err)
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass
            return

        self._identity_mismatch = False
        self._wifi_sw = (
            f"ESPHome {info.esphome_version}" if getattr(info, "esphome_version", "") else "ESPHome"
        )
        self._wifi_hw = str(getattr(info, "model", "") or "")
        self._services = {svc.name: svc for svc in services}
        self._entity_keys = {}
        self._mic_switch_key = None
        self._mic_switch_device_id = 0
        self._rf_event_primed = False
        self._last_rf_seq = None
        for ent in entities:
            oid = str(getattr(ent, "object_id", "") or "").lower()
            key = getattr(ent, "key", None)
            if key is None:
                continue
            if oid.endswith("state_json"):
                self._entity_keys[key] = "state_json"
            elif oid.endswith("pt_reply"):
                self._entity_keys[key] = "pt_reply"
            elif oid.endswith("controller_version"):
                self._entity_keys[key] = "controller_version"
            elif oid.endswith("device_id"):
                self._entity_keys[key] = "device_id"
            elif oid.endswith("controller_link_ok"):
                self._entity_keys[key] = "controller_link_ok"
            elif oid.endswith("rf_event") or oid.endswith("rf_remote_event"):
                self._entity_keys[key] = "rf_event"
            elif oid.endswith("microphone_level"):
                self._entity_keys[key] = "microphone_level"
            elif oid.endswith("microphone_peak"):
                self._entity_keys[key] = "microphone_peak"
            elif oid.endswith("microphone_beat"):
                self._entity_keys[key] = "microphone_beat"
            elif oid == "microphone" or oid.endswith("_microphone"):
                self._entity_keys[key] = "microphone"
                self._mic_switch_key = key
                self._mic_switch_device_id = int(getattr(ent, "device_id", 0) or 0)

        client.subscribe_states(self._on_entity_state)
        self._api_connected = True
        self._refresh_connected()
        self._wake.set()
        self._emit_seen()
        # Ask for a fresh state snapshot right after subscribing (in case state_json is empty).
        self.request_status()
        if "state_json" not in self._entity_keys.values():
            self._first_reply.set()

    async def _on_api_disconnect(self, expected_disconnect: bool) -> None:
        if not expected_disconnect:
            _LOGGER.debug("ESPHome lamp %s disconnected unexpectedly", self._ip)
        self._services.clear()
        self._mic_switch_key = None
        self._mic_switch_device_id = 0
        self._rf_event_primed = False
        self._last_rf_seq = None
        self.microphone_level = None
        self.microphone_peak = None
        self.microphone_beat = None
        self._api_connected = False
        self._refresh_connected()

    async def _on_api_connect_error(self, err: Exception) -> None:
        _LOGGER.debug("ESPHome connect error for %s:%s: %s", self._ip, self._port, err)
        self._api_connected = False
        self._refresh_connected()

    def _refresh_connected(self) -> None:
        effective = (
            self._api_connected
            and not self._identity_mismatch
            and (self.controller_link_ok is not False)
        )
        if effective == self.connected:
            return
        self.connected = effective
        if effective:
            self._wake.set()
        if self._on_connected is not None:
            self._on_connected(effective)

    def _emit_seen(self) -> None:
        if self._on_seen is None:
            return
        dev_id = self.device_id or self._reported_device_id
        if not dev_id:
            return
        self._on_seen(
            LanDevice(
                ip=self._ip,
                device_id=dev_id,
                sku=self._sku,
                ble_hw=self._ble_hw,
                ble_sw=self._ble_sw,
                wifi_hw=self._wifi_hw,
                wifi_sw=self._wifi_sw,
            )
        )

    def _on_entity_state(self, state: Any) -> None:
        role = self._entity_keys.get(getattr(state, "key", -1))
        if role is None:
            return
        missing = bool(getattr(state, "missing_state", False))
        val = getattr(state, "state", None)
        if role == "rf_event":
            # ESPHome replays the last published text_sensor state on subscribe_states.
            # A missing/empty initial state simply primes the stream so the first real press fires;
            # a cached non-empty JSON state records its seq without firing a stale button press.
            if missing or not isinstance(val, str) or not val:
                self._rf_event_primed = True
                return
            try:
                ev = json.loads(val)
            except ValueError:
                _LOGGER.debug("Ignoring malformed rf_event from %s: %r", self._ip, val)
                self._rf_event_primed = True
                return
            if not isinstance(ev, dict):
                self._rf_event_primed = True
                return
            key_name = str(ev.get("key") or "").strip()
            try:
                code = int(ev.get("code") or 0)
                seq = int(ev.get("seq") or 0)
            except (TypeError, ValueError):
                self._rf_event_primed = True
                return
            if not self._rf_event_primed:
                self._rf_event_primed = True
                if seq > 0:
                    self._last_rf_seq = seq
                return
            if not key_name or seq <= 0 or seq == self._last_rf_seq:
                return
            self._last_rf_seq = seq
            if self._on_rf_event is not None:
                self._on_rf_event({"key": key_name, "code": code, "seq": seq})
            return
        if missing:
            return
        if role == "state_json":
            if not isinstance(val, str) or not val:
                return
            try:
                data = json.loads(val)
            except ValueError:
                _LOGGER.debug("Ignoring malformed state_json from %s: %r", self._ip, val)
                return
            if not isinstance(data, dict):
                return
            patched = bool(data.get("patched", False))
            self.controller_patched = patched
            if patched:
                try:
                    self.controller_patch_caps = int(data.get("patch_caps") or 0)
                except (TypeError, ValueError):
                    self.controller_patch_caps = 0
                try:
                    num_px = int(data.get("num_pixels") or 0)
                except (TypeError, ValueError):
                    num_px = 0
                self.controller_num_pixels = num_px if num_px > 0 else None
            else:
                self.controller_patch_caps = 0
                self.controller_num_pixels = None
                self.microphone_enabled = None
                self.microphone_level = None
                self.microphone_peak = None
                self.microphone_beat = None
            # Firmware `state_json` emits flat `r`/`g`/`b`/`kelvin` fields; normalize into
            # the `devStatus` shape (`color: {r, g, b}`, `colorTemInKelvin`) expected by `LibreveeLamp`.
            if "color" not in data and any(k in data for k in ("r", "g", "b")):
                data = {
                    **data,
                    "color": {
                        "r": int(data.get("r", 0)),
                        "g": int(data.get("g", 0)),
                        "b": int(data.get("b", 0)),
                    },
                }
            if "colorTemInKelvin" not in data and "kelvin" in data:
                data = {**data, "colorTemInKelvin": int(data.get("kelvin") or 0)}
            self._first_reply.set()
            if self._on_status is not None:
                self._on_status(data)
        elif role == "pt_reply":
            if isinstance(val, str) and val:
                self.last_pt_reply = val
                if self._on_pt_reply is not None:
                    self._on_pt_reply(val)
        elif role == "controller_version":
            if isinstance(val, str) and val:
                m = _CTRL_VER_RE.search(val)
                if m:
                    self._ble_hw = m.group("ble_hw")
                    self._ble_sw = m.group("ble_sw")
                    if not self._sku:
                        self._sku = m.group("sku")
                    self._emit_seen()
        elif role == "device_id":
            if isinstance(val, str) and val:
                reported = val.strip()
                self._reported_device_id = reported
                if self.device_id and reported != self.device_id:
                    if not self._identity_mismatch:
                        _LOGGER.warning(
                            "ESPHome lamp at %s reported device_id %s, expected %s; pausing writes",
                            self._ip,
                            reported,
                            self.device_id,
                        )
                    self._identity_mismatch = True
                    self._refresh_connected()
                    return
                if self._identity_mismatch:
                    self._identity_mismatch = False
                    self._refresh_connected()
                self._emit_seen()
        elif role == "controller_link_ok":
            self.controller_link_ok = bool(val)
            self._refresh_connected()
        elif role == "microphone":
            self.microphone_enabled = bool(val)
            if not self.microphone_enabled:
                self.microphone_level = 0
                self.microphone_peak = 0
                self.microphone_beat = False
            if self._on_microphone is not None:
                self._on_microphone({"enabled": self.microphone_enabled})
        elif role in ("microphone_level", "microphone_peak"):
            try:
                num = float(val)
            except (TypeError, ValueError):
                return
            if math.isnan(num) or math.isinf(num):
                return
            clamped = max(0, min(255, round(num)))
            if role == "microphone_level":
                self.microphone_level = clamped
                if self._on_microphone is not None:
                    self._on_microphone({"level": clamped})
            else:
                self.microphone_peak = clamped
                if self._on_microphone is not None:
                    self._on_microphone({"peak": clamped})
        elif role == "microphone_beat":
            self.microphone_beat = bool(val)
            if self._on_microphone is not None:
                self._on_microphone({"beat": self.microphone_beat})

    # -- queueing & sending -------------------------------------------------------------

    def send_message(self, payload: dict[str, Any], key: str | None = None) -> None:
        """Send a Govee-shaped message over ESPHome API, or fast-path UDP for `razer`."""
        msg = payload.get("msg") if isinstance(payload, dict) else None
        cmd = msg.get("cmd") if isinstance(msg, dict) else None
        if cmd == "razer" and self._udp_stream:
            if not self.connected:
                return
            self._send_udp_fast(payload)
            return
        self._enqueue(_Item("msg", payload, key))

    def send_frames(self, frames: list[bytes], key: str | None = None) -> None:
        """Queue raw 20-byte controller frames, split into chunks of at most 12."""
        if frames:
            self._enqueue(_Item("frames", list(frames), key))

    def request_status(self) -> None:
        self._enqueue(_Item("status", None, "devStatus"))

    def _enqueue(self, item: _Item) -> None:
        if item.key is not None:
            for queued in self._queue:
                if queued.key == item.key and not queued.started:
                    if item.kind == "status":
                        return
                    self._queue.remove(queued)
                    break
        self._queue.append(item)
        self._wake.set()

    def _send_udp_fast(self, payload: dict[str, Any]) -> None:
        """Direct non-blocking UDP send to port 4003 for zero-stutter high-FPS streaming."""
        try:
            if self._udp_client is not None and self._udp_client.started:
                self._udp_client.send(self._ip, payload, port=self._udp_port)
            else:
                if self._udp_sock is None:
                    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    sock.setblocking(False)
                    self._udp_sock = sock
                raw = json.dumps(payload, separators=(",", ":")).encode()
                self._udp_sock.sendto(raw, (self._ip, self._udp_port))
            self.last_command_at = asyncio.get_running_loop().time()
        except OSError as err:
            _LOGGER.debug("Fast UDP stream send to %s:%s failed: %s", self._ip, self._udp_port, err)

    async def _sender(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            if not self.connected or not self._queue:
                self._wake.clear()
                await self._wake.wait()
                continue
            delay = self._last_sent + self._min_interval - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
                continue
            if not self.connected or not self._queue:
                continue
            item = self._queue[0]
            if item.kind == "frames":
                chunk = item.payload[: self._max_frames]
                item.payload = item.payload[self._max_frames :]
                item.started = True
                if not item.payload:
                    self._queue.remove(item)
                self._last_sent = loop.time()
                self.last_command_at = self._last_sent
                await self._call_service("lamp_pt_real", {"commands": frames_to_b64(chunk)})
            else:
                self._queue.remove(item)
                self._last_sent = loop.time()
                if item.kind == "status":
                    await self._call_service("lamp_request_state", {})
                else:
                    self.last_command_at = self._last_sent
                    await self._dispatch_message(item.payload)

    async def _dispatch_message(self, payload: dict[str, Any]) -> None:
        msg = payload.get("msg") if isinstance(payload, dict) else None
        if not isinstance(msg, dict):
            return
        cmd = msg.get("cmd")
        data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
        if cmd == "turn":
            await self._call_service("lamp_turn", {"power": bool(data.get("value"))})
        elif cmd == "brightness":
            val = max(1, min(100, int(data.get("value", 100))))
            await self._call_service("lamp_brightness", {"value": val})
        elif cmd == "colorwc":
            color = data.get("color") if isinstance(data.get("color"), dict) else {}
            kelvin = int(data.get("colorTemInKelvin") or 0)
            await self._call_service(
                "lamp_colorwc",
                {
                    "r": int(color.get("r", 0)),
                    "g": int(color.get("g", 0)),
                    "b": int(color.get("b", 0)),
                    "kelvin": kelvin,
                },
            )
        elif cmd == "ptReal":
            cmds = [str(c) for c in (data.get("command") or [])]
            if cmds:
                await self._call_service("lamp_pt_real", {"commands": cmds})
        elif cmd == "razer":
            pt = str(data.get("pt") or "")
            if pt:
                await self._call_service("lamp_razer", {"pt": pt})
        elif cmd == "devStatus":
            await self._call_service("lamp_request_state", {})
        else:
            _LOGGER.debug("Unsupported lamp message cmd=%r on ESPHome transport", cmd)

    async def _call_service(self, name: str, data: dict[str, Any]) -> None:
        client = self._client
        svc = self._services.get(name)
        if client is None or svc is None:
            _LOGGER.debug("ESPHome service %s unavailable on %s", name, self._ip)
            return
        try:
            await client.execute_service(svc, data)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("ESPHome service %s failed on %s: %s", name, self._ip, err)

    # -- Patched H6072 controller controls (opt-in microphone & 132-LED E0 stream) ------

    async def async_set_microphone(self, enabled: bool) -> None:
        """Toggle the optional ESPHome hardware microphone switch on a patched lamp."""
        client = self._client
        if not self.connected or client is None:
            raise RuntimeError("ESPHome lamp is not connected")
        if self._mic_switch_key is None:
            raise RuntimeError("ESPHome firmware does not expose a microphone switch")
        if self._mic_switch_device_id:
            res = client.switch_command(
                self._mic_switch_key, bool(enabled), device_id=self._mic_switch_device_id
            )
        else:
            res = client.switch_command(self._mic_switch_key, bool(enabled))
        if inspect.isawaitable(res):
            await res
        self.last_command_at = asyncio.get_running_loop().time()

    async def async_stream_h6072(
        self,
        pixels_rgb: bytes,
        ww: int = 0,
        cw: int = 0,
        lease_ms: int = 300,
    ) -> None:
        """Send one 132-LED RGB + dual-white PWM frame over ESPHome `lamp_stream_h6072`."""
        if len(pixels_rgb) != H6072_RGB_BYTES:
            raise ValueError(f"pixels_rgb must be exactly {H6072_RGB_BYTES} bytes (got {len(pixels_rgb)})")
        ww_i = int(ww)
        cw_i = int(cw)
        lease_i = int(lease_ms)
        if not (0 <= ww_i <= H6072_WHITE_CH_CAP and 0 <= cw_i <= H6072_WHITE_CH_CAP):
            raise ValueError(f"ww and cw must be in 0..{H6072_WHITE_CH_CAP}")
        if not (-1 <= lease_i <= 1000):
            raise ValueError("lease_ms must be in -1..1000")
        client = self._client
        svc = self._services.get("lamp_stream_h6072")
        if not self.connected or client is None:
            raise RuntimeError("ESPHome lamp is not connected")
        if svc is None:
            raise RuntimeError("ESPHome firmware does not expose lamp_stream_h6072")
        pixels_b64 = base64.b64encode(pixels_rgb).decode("ascii")
        await client.execute_service(
            svc,
            {"pixels_b64": pixels_b64, "ww": ww_i, "cw": cw_i, "lease_ms": lease_i},
        )
        self.last_command_at = asyncio.get_running_loop().time()

    async def async_stop_stream(self) -> None:
        """Immediately release an active E0 stream lease via ESPHome `lamp_stream_stop`."""
        client = self._client
        svc = self._services.get("lamp_stream_stop")
        if not self.connected or client is None:
            raise RuntimeError("ESPHome lamp is not connected")
        if svc is None:
            raise RuntimeError("ESPHome firmware does not expose lamp_stream_stop")
        await client.execute_service(svc, {})
        self.last_command_at = asyncio.get_running_loop().time()


async def async_test_esphome_connection(
    host: str,
    port: int,
    noise_psk: str,
    *,
    timeout: float = 8.0,
    client_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """One-shot validation used by the config/options flow to verify host, key and lamp actions."""
    if client_factory is not None:
        client = client_factory(host, int(port), "", noise_psk=noise_psk.strip())
    else:
        api = _import_aioesphomeapi()
        client = api.APIClient(
            host,
            int(port),
            "",
            noise_psk=noise_psk.strip(),
            client_info="Librevee Home Assistant (Check)",
        )
    try:
        await asyncio.wait_for(client.connect(login=True), timeout=timeout)
        info = await asyncio.wait_for(client.device_info(), timeout=timeout)
        entities, services = await asyncio.wait_for(
            client.list_entities_services(), timeout=timeout
        )
        names = {svc.name for svc in services}
        required = {
            "lamp_turn",
            "lamp_brightness",
            "lamp_colorwc",
            "lamp_pt_real",
            "lamp_request_state",
        }
        missing = sorted(required - names)
        has_state_json = any(
            str(getattr(ent, "object_id", "") or "").lower().endswith("state_json")
            for ent in entities
        )
        return {
            "ok": not missing and has_state_json,
            "missing_services": missing,
            "has_state_json": has_state_json,
            "esphome_version": getattr(info, "esphome_version", ""),
            "name": getattr(info, "name", ""),
        }
    finally:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass
