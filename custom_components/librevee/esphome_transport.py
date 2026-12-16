"""Encrypted ESPHome native API transport for Librevee lamps, with optional fast UDP streaming.

Implements the same transport contract as `LanLamp` so `LibreveeLamp`, all entities,
AI looks, palettes, effects, previews and the Lovelace light card work identically —
except state changes push instantaneously over encrypted TCP (`aioesphomeapi`) while
high-rate `razer` streaming frames can bypass TCP directly over UDP port 4003.
"""

from __future__ import annotations

import asyncio
import base64
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
import inspect
import json
import logging
import math
import re
import socket
import time
from typing import TYPE_CHECKING, Any

from homeassistant.exceptions import HomeAssistantError

from .const import DEFAULT_ESPHOME_PORT, DEFAULT_UDP_STREAM
from .frames import frames_to_b64
from .lan import (
    COMMAND_PORT,
    MAX_FRAMES_PER_MESSAGE,
    QUEUE_TTL_S,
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
H60B0_RING_BYTES = 8 * 3  # 24 bytes (8 x RGB side ring)
H60B0_MOTOR_FREQ_MIN = 15
H60B0_MOTOR_FREQ_MAX = 180
H60B0_MOTOR_OSC_MIN_S = 3
H60B0_MOTOR_OSC_MAX_S = 60
H60B0_POWER_BUDGET_MIN = 100
H60B0_POWER_BUDGET_MAX = 150

# The firmware queues up to 16 controller writes and spaces its own UART frames 20 ms apart (its
# loop drains one per 20-32 ms). 40 ms between API actions keeps the queue empty during a long
# slider drag and costs a light-on + brightness + colour only 80 ms (the stock LAN keeps 150 ms).
ESPHOME_MESSAGE_INTERVAL_S = 0.04
# One warning at most this often when an API action fails (the details stay at debug).
FAIL_WARN_INTERVAL_S = 30.0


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
    queued_at: float = field(default_factory=time.monotonic)
    seq: int = 0  # 0 for status polls; a user command has a number that only grows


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
        min_interval: float = ESPHOME_MESSAGE_INTERVAL_S,
        max_frames: int = MAX_FRAMES_PER_MESSAGE,
        on_status: Callable[[dict[str, Any]], None] | None = None,
        on_connected: Callable[[bool], None] | None = None,
        on_seen: Callable[[LanDevice], None] | None = None,
        on_pt_reply: Callable[[str], None] | None = None,
        on_rf_event: Callable[[dict[str, Any]], None] | None = None,
        on_button_event: Callable[[dict[str, Any]], None] | None = None,
        on_microphone: Callable[[dict[str, Any]], None] | None = None,
        on_expired: Callable[[int], None] | None = None,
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
        self._on_button_event = on_button_event
        self._on_microphone = on_microphone
        self._on_expired = on_expired
        self._client_factory = client_factory
        self._reconnect_factory = reconnect_factory

        self.connected = False
        self._api_connected = False
        self._identity_mismatch = False
        self.controller_link_ok: bool | None = None
        self.last_command_at: float | None = None
        self.last_pt_reply: str | None = None
        self.controller_patched: bool = False
        self.controller_patch_id: int | None = None
        self.controller_patch_caps: int = 0
        self.controller_num_pixels: int | None = None
        self.live_zones_reported: bool = False
        self.motor_state: dict[str, int] | None = None
        self.power_budget_pct: int | None = None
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
        self._rf_primed_keys: set[int] = set()
        self._last_rf_seq: int | None = None
        self._wifi_hw: str = ""
        self._wifi_sw: str = ""
        self._ble_hw: str = ""
        self._ble_sw: str = ""
        self._reported_device_id: str = device_id or ""

        self._queue: list[_Item] = []
        self._wake = asyncio.Event()
        self._last_sent = float("-inf")
        self._seq = 0
        self._sending = 0  # seq of the command whose API action is in flight
        self._progress = asyncio.Event()
        self._failures: deque[tuple[int, str]] = deque(maxlen=16)
        self._last_fail_warn = float("-inf")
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
    def has_stream_h60b0(self) -> bool:
        return "lamp_stream_h60b0" in self._services

    @property
    def has_stream_stop(self) -> bool:
        return "lamp_stream_stop" in self._services

    @property
    def has_motor(self) -> bool:
        return "lamp_motor" in self._services

    @property
    def has_power_budget(self) -> bool:
        return "lamp_power_budget" in self._services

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
        self._rf_primed_keys.clear()
        self._last_rf_seq = None
        self.live_zones_reported = False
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
        self._rf_primed_keys.clear()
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
            elif (
                oid.endswith("rf_event")
                or oid.endswith("rf_remote_event")
                or oid.endswith("button_rf_event")
                or oid.endswith("button_event")
            ):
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
        self._rf_primed_keys.clear()
        self._last_rf_seq = None
        self.live_zones_reported = False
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
            key_id = getattr(state, "key", -1)
            if missing or not isinstance(val, str) or not val:
                self._rf_primed_keys.add(key_id)
                return
            try:
                ev = json.loads(val)
            except ValueError:
                _LOGGER.debug("Ignoring malformed rf_event from %s: %r", self._ip, val)
                self._rf_primed_keys.add(key_id)
                return
            if not isinstance(ev, dict):
                self._rf_primed_keys.add(key_id)
                return
            try:
                seq = int(ev.get("seq") or 0)
            except (TypeError, ValueError):
                self._rf_primed_keys.add(key_id)
                return
            if key_id not in self._rf_primed_keys:
                self._rf_primed_keys.add(key_id)
                if seq > 0 and (self._last_rf_seq is None or seq > self._last_rf_seq):
                    self._last_rf_seq = seq
                return
            if seq <= 0 or seq == self._last_rf_seq:
                return
            # H60B0 2-byte physical button event: {"button": "power", "event": "short", "btn_id": 1, "event_id": 1, "seq": N}
            if "button" in ev and "event" in ev:
                button = str(ev.get("button") or "").strip()
                event = str(ev.get("event") or "").strip()
                if not button or not event:
                    return
                try:
                    btn_id = int(ev.get("btn_id") or 0)
                    event_id = int(ev.get("event_id") or 0)
                except (TypeError, ValueError):
                    return
                self._last_rf_seq = seq
                if self._on_button_event is not None:
                    self._on_button_event(
                        {
                            "button": button,
                            "event": event,
                            "btn_id": btn_id,
                            "event_id": event_id,
                            "seq": seq,
                        }
                    )
                return
            # H6072 1-byte RF remote key event: {"key": "power", "code": 7, "seq": N}
            key_name = str(ev.get("key") or "").strip()
            try:
                code = int(ev.get("code") or 0)
            except (TypeError, ValueError):
                return
            if not key_name:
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
                if "patch_id" in data and data.get("patch_id") is not None:
                    try:
                        self.controller_patch_id = int(data["patch_id"])
                    except (TypeError, ValueError):
                        self.controller_patch_id = None
                else:
                    self.controller_patch_id = None
                raw_motor = data.get("motor")
                if isinstance(raw_motor, dict):
                    try:
                        motor_clean = {
                            "mode": int(raw_motor.get("mode", 0)),
                            "freq_hz": int(raw_motor.get("freq_hz", 0)),
                            "osc_period_s": int(raw_motor.get("osc_period_s", 6)),
                            "dir": int(raw_motor.get("dir", 0)),
                        }
                    except (TypeError, ValueError):
                        motor_clean = None
                    if motor_clean is not None:
                        self.motor_state = motor_clean
                        data = {**data, "motor": motor_clean}
                if "power_budget" in data and data.get("power_budget") is not None:
                    try:
                        pb = int(data["power_budget"])
                    except (TypeError, ValueError):
                        pb = 0
                    if H60B0_POWER_BUDGET_MIN <= pb <= H60B0_POWER_BUDGET_MAX:
                        self.power_budget_pct = pb
                        data = {**data, "power_budget": pb}
                elif "onOff" in data:
                    self.power_budget_pct = None
            else:
                self.controller_patch_id = None
                self.controller_patch_caps = 0
                self.controller_num_pixels = None
                self.motor_state = None
                self.power_budget_pct = None
                self.microphone_enabled = None
                self.microphone_level = None
                self.microphone_peak = None
                self.microphone_beat = None
            raw_zones = data.get("zones")
            if isinstance(raw_zones, dict):
                try:
                    zones_clean = {
                        "ripple": bool(raw_zones.get("ripple", False)),
                        "side": bool(raw_zones.get("side", False)),
                        "bottom": bool(raw_zones.get("bottom", False)),
                        "ripple_kelvin": int(raw_zones.get("ripple_kelvin") or 0),
                        "ripple_speed": max(0, min(100, int(raw_zones.get("ripple_speed") or 0))),
                        "bottom_kelvin": int(raw_zones.get("bottom_kelvin") or 0),
                        "bottom_brightness": max(
                            0, min(100, int(raw_zones.get("bottom_brightness") or 0))
                        ),
                    }
                except (TypeError, ValueError):
                    zones_clean = None
                if zones_clean is not None:
                    self.live_zones_reported = True
                    data = {**data, "zones": zones_clean}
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

    def mark(self) -> int:
        """A point in the command order: `async_delivered(mark)` covers everything queued after it."""
        return self._seq

    def _pending_after(self, mark: int) -> bool:
        return self._sending > mark or any(i.seq > mark for i in self._queue)

    async def async_delivered(self, mark: int, timeout: float = 2.0) -> None:
        """Wait until the commands queued after `mark` went out; raise if the lamp refused one.

        Returns early (no error) when the link is down: those commands stay queued and expire
        after `QUEUE_TTL_S` instead of being applied late.
        """
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while self.connected and self._pending_after(mark) and loop.time() < end:
            self._progress.clear()
            try:
                await asyncio.wait_for(self._progress.wait(), end - loop.time())
            except TimeoutError:
                break
        for seq, text in self._failures:
            if seq > mark:
                raise HomeAssistantError(text)

    def _expire_stale(self) -> None:
        """Drop unsent commands that waited longer than `QUEUE_TTL_S`; a started job is never cut."""
        now = time.monotonic()
        stale = [
            i
            for i in self._queue
            if i.kind in ("msg", "frames") and not i.started and now - i.queued_at > QUEUE_TTL_S
        ]
        if not stale:
            return
        for item in stale:
            self._queue.remove(item)
        _LOGGER.warning(
            "Dropped %d stale command(s) for %s that waited over %.0f s; reading the lamp state instead",
            len(stale),
            self._ip,
            QUEUE_TTL_S,
        )
        self.request_status()
        self._progress.set()
        if self._on_expired is not None:
            self._on_expired(len(stale))

    def _enqueue(self, item: _Item) -> None:
        if item.kind != "status":
            self._seq += 1
            item.seq = self._seq
        if item.key is not None:
            for queued in self._queue:
                if queued.key == item.key and not queued.started:
                    if item.kind == "status":
                        return
                    self._queue.remove(queued)
                    self._progress.set()  # replaced by this newer one: nothing left to wait for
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
            self._expire_stale()
            delay = self._last_sent + self._min_interval - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
                continue
            if not self.connected or not self._queue:
                continue
            item = self._queue[0]
            self._sending = item.seq
            try:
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
            finally:
                self._sending = 0
                self._progress.set()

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
            self._action_failed(name, "the lamp firmware does not offer this action")
            return
        try:
            await client.execute_service(svc, data)
        except Exception as err:  # noqa: BLE001
            self._action_failed(name, str(err) or type(err).__name__)

    def _action_failed(self, name: str, reason: str) -> None:
        """A queued command was not accepted: remember it for the caller, warn (rate limited)."""
        if not self._sending:  # a status poll: nobody asked for it
            _LOGGER.debug("ESPHome service %s failed on %s: %s", name, self._ip, reason)
            return
        self._failures.append((self._sending, f"The lamp did not take the command ({name}: {reason})"))
        now = time.monotonic()
        if now - self._last_fail_warn >= FAIL_WARN_INTERVAL_S:
            self._last_fail_warn = now
            _LOGGER.warning("ESPHome action %s failed on %s: %s", name, self._ip, reason)
        else:
            _LOGGER.debug("ESPHome action %s failed on %s: %s", name, self._ip, reason)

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

    async def async_stream_h60b0(
        self,
        ring_rgb: bytes,
        ripple_rgb: tuple[int, int, int] = (0, 0, 0),
        ripple_ww: int = 0,
        ripple_cw: int = 0,
        bottom_ww: int = 0,
        bottom_cw: int = 0,
        lease_ms: int = 300,
    ) -> None:
        """Send one H60B0 Patch 2 3-zone frame (8-LED ring + 5-ch ripple + bottom white) via `lamp_stream_h60b0`."""
        if len(ring_rgb) != H60B0_RING_BYTES:
            raise ValueError(
                f"ring_rgb must be exactly {H60B0_RING_BYTES} bytes (got {len(ring_rgb)})"
            )
        if not isinstance(ripple_rgb, (list, tuple)) or len(ripple_rgb) != 3:
            raise ValueError("ripple_rgb must be a 3-item (r, g, b) sequence")
        rr, rg, rb = int(ripple_rgb[0]), int(ripple_rgb[1]), int(ripple_rgb[2])
        r_ww, r_cw = int(ripple_ww), int(ripple_cw)
        b_ww, b_cw = int(bottom_ww), int(bottom_cw)
        lease_i = int(lease_ms)
        if any(not (0 <= v <= 255) for v in (rr, rg, rb, r_ww, r_cw, b_ww, b_cw)):
            raise ValueError("H60B0 ripple and white channels must be in 0..255")
        if not (-1 <= lease_i <= 1000):
            raise ValueError("lease_ms must be in -1..1000")
        client = self._client
        svc = self._services.get("lamp_stream_h60b0")
        if not self.connected or client is None:
            raise RuntimeError("ESPHome lamp is not connected")
        if svc is None:
            raise RuntimeError("ESPHome firmware does not expose lamp_stream_h60b0")
        pixels_b64 = base64.b64encode(ring_rgb).decode("ascii")
        await client.execute_service(
            svc,
            {
                "pixels_b64": pixels_b64,
                "ripple_r": rr,
                "ripple_g": rg,
                "ripple_b": rb,
                "ripple_ww": r_ww,
                "ripple_cw": r_cw,
                "bottom_ww": b_ww,
                "bottom_cw": b_cw,
                "lease_ms": lease_i,
            },
        )
        self.last_command_at = asyncio.get_running_loop().time()

    async def async_set_motor(
        self, mode: int, freq_hz: int, osc_period_s: int = 6
    ) -> None:
        """Send an H60B0 Patch 2 `E6` ripple motor command via ESPHome `lamp_motor`."""
        mode_i = int(mode)
        freq_i = int(freq_hz)
        osc_i = int(osc_period_s)
        if mode_i not in (0, 1, 2, 3):
            raise ValueError("motor mode must be 0..3")
        if freq_i != 0 and not (H60B0_MOTOR_FREQ_MIN <= freq_i <= H60B0_MOTOR_FREQ_MAX):
            raise ValueError(
                f"freq_hz must be 0 or in {H60B0_MOTOR_FREQ_MIN}..{H60B0_MOTOR_FREQ_MAX}"
            )
        if osc_i != 0 and not (H60B0_MOTOR_OSC_MIN_S <= osc_i <= H60B0_MOTOR_OSC_MAX_S):
            raise ValueError(
                f"osc_period_s must be 0 or in {H60B0_MOTOR_OSC_MIN_S}..{H60B0_MOTOR_OSC_MAX_S}"
            )
        client = self._client
        svc = self._services.get("lamp_motor")
        if not self.connected or client is None:
            raise RuntimeError("ESPHome lamp is not connected")
        if svc is None:
            raise RuntimeError("ESPHome firmware does not expose lamp_motor")
        await client.execute_service(
            svc,
            {"mode": mode_i, "freq_hz": freq_i, "osc_period_s": osc_i},
        )
        self.last_command_at = asyncio.get_running_loop().time()

    async def async_set_power_budget(self, percent: int) -> None:
        """Send an H60B0 Patch 2 `E7` opt-in combined power budget via ESPHome `lamp_power_budget`."""
        pct_i = int(percent)
        if not (H60B0_POWER_BUDGET_MIN <= pct_i <= H60B0_POWER_BUDGET_MAX):
            raise ValueError(
                f"percent must be in {H60B0_POWER_BUDGET_MIN}..{H60B0_POWER_BUDGET_MAX}"
            )
        client = self._client
        svc = self._services.get("lamp_power_budget")
        if not self.connected or client is None:
            raise RuntimeError("ESPHome lamp is not connected")
        if svc is None:
            raise RuntimeError("ESPHome firmware does not expose lamp_power_budget")
        await client.execute_service(svc, {"percent": pct_i})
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
