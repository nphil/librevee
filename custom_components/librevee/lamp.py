"""One Govee LAN lamp: the "last set" state model and every command that changes it.

The lamp only reports power, brightness and colour (and the H60B0 does so unreliably), so
everything else (zones, ripple speed, scene, music, segments) is what Librevee last set.
That model is saved in `.storage` and restored at start-up. Restoring never sends anything
to the lamp.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import copy
from dataclasses import dataclass, field
import functools
import logging
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.util.color import color_temperature_to_rgb

from . import frames as fr
from .address import AddressFollower, async_get_finder
from .const import (
    CONF_ESPHOME_NOISE_PSK,
    CONF_ESPHOME_PORT,
    CONF_POLL_INTERVAL,
    CONF_SEGMENT_COUNT,
    CONF_TRANSPORT,
    CONF_UDP_STREAM,
    DEFAULT_ESPHOME_PORT,
    DEFAULT_H6072_SEGMENTS,
    DEFAULT_LAMP_POLL_INTERVAL_S,
    DEFAULT_TRANSPORT,
    DEFAULT_UDP_STREAM,
    SIGNAL_LAMP_UPDATE,
    TRANSPORT_ESPHOME,
    TRANSPORT_LAN,
)
from .esphome_transport import (
    H6072_WHITE_CH_CAP,
    H60B0_MOTOR_FREQ_MAX,
    H60B0_MOTOR_FREQ_MIN,
    H60B0_MOTOR_OSC_MAX_S,
    H60B0_MOTOR_OSC_MIN_S,
    H60B0_POWER_BUDGET_MAX,
    H60B0_POWER_BUDGET_MIN,
    EsphomeLampTransport,
)
from .lan import (
    LanClient,
    LanDevice,
    LanLamp,
    msg_brightness,
    msg_color,
    msg_turn,
)
from .looks import KIND_DIY, KIND_NATIVE, KIND_SNAPSHOT, KINDS, LooksStore
from .models import MODELS, ZONE_IDS, ZONE_ON_TURNS_OFF, ZONES, LampModel
from .scenes import SceneCatalogue
from .preview import LampPreview
from .stream_engine import (
    H60B0_NUM_PIXELS,
    H60B0_WHITE_CH_CAP,
    MOTOR_ID_TO_NAME,
    MOTOR_NAME_TO_ID,
    MOTOR_OSC_DEFAULT_S,
    StreamRunner,
    StreamSpec,
    normalize_stream_spec,
    stream_spec_fallback_frames,
)

_LOGGER = logging.getLogger(__name__)

STORE_VERSION = 1
SAVE_DELAY_S = 1.0
STATUS_GRACE_S = 0.5
REDISCOVER_INTERVAL_S = 60.0
SIDE_SEGMENTS = 8
H6072_NUM_PIXELS = 132
PATCH_CAP_STREAM = 0x01
PATCH_CAP_MIC = 0x02
PATCH_CAP_EFFECT_GATE = 0x04
PATCH_CAP_BAUD_SWITCH = 0x08
PATCH_CAP_RF_PUSH = 0x10
PATCH_CAP_MOTOR_CTRL = 0x20
PATCH_CAP_POWER_BUDGET = 0x40
EVENT_RF_REMOTE = "librevee_rf_remote"
EVENT_BUTTON = "librevee_button"
_MOTOR_MODE_ALIASES: dict[str, str] = {
    "fwd": "forward",
    "rev": "reverse",
    "oscillate": "pendulum",
    "osc": "pendulum",
}
Rgb = tuple[int, int, int]


def _delivered(method: Callable[..., Any]) -> Callable[..., Any]:
    """A user-initiated command: return once the lamp took it, and raise `HomeAssistantError`
    (which the caller sees, e.g. the card) if the transport reported the lamp refused it."""

    @functools.wraps(method)
    async def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        mark = self._lan.mark()
        result = await method(self, *args, **kwargs)
        await self._lan.async_delivered(mark)
        return result

    return wrapper


def upsample_pixels(
    colors: list[Rgb],
    *,
    count: int = H6072_NUM_PIXELS,
    gradient: bool = True,
) -> bytes:
    """Expand 1..count RGB triples into `count * 3` RGB bytes (smoothly blended or hard bands)."""
    n = len(colors)
    if n < 1 or n > count:
        raise ValueError(f"Expected 1..{count} RGB colors, got {n}")
    clean: list[Rgb] = []
    for c in colors:
        if not isinstance(c, (list, tuple)) or len(c) != 3:
            raise ValueError(f"Each RGB color must be a 3-item sequence, got {c!r}")
        clean.append(
            (
                max(0, min(255, int(c[0]))),
                max(0, min(255, int(c[1]))),
                max(0, min(255, int(c[2]))),
            )
        )
    buf = bytearray(count * 3)
    if n == 1:
        r, g, b = clean[0]
        for i in range(count):
            off = i * 3
            buf[off] = r
            buf[off + 1] = g
            buf[off + 2] = b
        return bytes(buf)
    if n == count:
        for i, (r, g, b) in enumerate(clean):
            off = i * 3
            buf[off] = r
            buf[off + 1] = g
            buf[off + 2] = b
        return bytes(buf)
    if gradient:
        denom = count - 1
        span = n - 1
        for i in range(count):
            pos = (i * span) / denom
            lo = int(pos)
            hi = min(span, lo + 1)
            frac = pos - lo
            c0 = clean[lo]
            c1 = clean[hi]
            off = i * 3
            buf[off] = round(c0[0] + (c1[0] - c0[0]) * frac)
            buf[off + 1] = round(c0[1] + (c1[1] - c0[1]) * frac)
            buf[off + 2] = round(c0[2] + (c1[2] - c0[2]) * frac)
        return bytes(buf)
    for i in range(count):
        r, g, b = clean[(i * n) // count]
        off = i * 3
        buf[off] = r
        buf[off + 1] = g
        buf[off + 2] = b
    return bytes(buf)


def _reverse_rgb_pixels(pixels: bytes) -> bytes:
    """Map logical top-to-bottom RGB pixels (0 = top) to H6072 wire order (LED 0 = bottom)."""
    return b"".join(pixels[i : i + 3] for i in range(len(pixels) - 3, -1, -3))


def approx_rgb(kelvin: int) -> Rgb:
    """RGB look of a white temperature (the app sends it next to the Kelvin value)."""
    r, g, b = color_temperature_to_rgb(kelvin)
    return (round(r), round(g), round(b))


@dataclass
class ZoneState:
    on: bool | None = None  # None: never set by us
    brightness: int = 100
    rgb: Rgb = (255, 255, 255)
    kelvin: int | None = None  # None: RGB colour

    def as_dict(self) -> dict[str, Any]:
        return {"on": self.on, "brightness": self.brightness, "rgb": list(self.rgb), "kelvin": self.kelvin}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ZoneState:
        rgb = data.get("rgb") or (255, 255, 255)
        return cls(
            on=data.get("on"),
            brightness=int(data.get("brightness", 100)),
            rgb=(int(rgb[0]), int(rgb[1]), int(rgb[2])),
            kelvin=data.get("kelvin"),
        )


@dataclass
class SegmentState:
    """One segment's own colour (RGB or a white temperature) and brightness; None: not set."""

    rgb: Rgb | None = None
    kelvin: int | None = None
    brightness: int | None = None

    def shade(self) -> Rgb | None:
        if self.kelvin is not None:
            return approx_rgb(self.kelvin)
        return self.rgb

    def as_dict(self) -> dict[str, Any]:
        return {
            "rgb": None if self.rgb is None else list(self.rgb),
            "kelvin": self.kelvin,
            "brightness": self.brightness,
        }

    @classmethod
    def from_dict(cls, data: Any) -> SegmentState:
        if data is None:
            return cls()
        if isinstance(data, list):  # the first versions stored a bare [r, g, b]
            return cls(rgb=(int(data[0]), int(data[1]), int(data[2])))
        rgb = data.get("rgb")
        return cls(
            rgb=None if rgb is None else (int(rgb[0]), int(rgb[1]), int(rgb[2])),
            kelvin=data.get("kelvin"),
            brightness=data.get("brightness"),
        )


@dataclass
class LampState:
    power: bool | None = None
    brightness: int = 100
    rgb: Rgb = (255, 255, 255)
    kelvin: int | None = None
    # {"kind": scene|diy|snapshot|native, "name": ...}; a native effect also keeps its "frames"
    active: dict[str, Any] | None = None
    zones: dict[str, ZoneState] = field(default_factory=dict)
    ripple_speed: int = 50
    music_on: bool = False
    music_mode: str | None = None
    music_sensitivity: int = 50
    gradient: bool | None = None  # None: never set by us (`33 A3 <0|1>`)
    eye_protection: dict[str, Any] | None = None  # {"enabled": bool, "r": 0..100, "g": 0..100, "b": 0..100}
    wake: dict[str, Any] | None = None  # {"enabled", "hour", "minute", "final_brightness", "ramp_minutes", "repeat_mask"}
    sleep: dict[str, Any] | None = None  # {"enabled", "start_brightness", "duration_minutes", "remaining_minutes"}
    segments: list[SegmentState] = field(default_factory=list)
    active_stream: dict[str, Any] | None = None
    migrated: bool = False  # the old `govee` names/areas were already copied
    pending_ids: dict[str, str] = field(default_factory=dict)  # unique id -> legacy entity id not free yet

    def as_dict(self) -> dict[str, Any]:
        return {
            "power": self.power,
            "brightness": self.brightness,
            "rgb": list(self.rgb),
            "kelvin": self.kelvin,
            "active": copy.deepcopy(self.active) if self.active is not None else None,
            "zones": {k: z.as_dict() for k, z in self.zones.items()},
            "ripple_speed": self.ripple_speed,
            "music_on": self.music_on,
            "music_mode": self.music_mode,
            "music_sensitivity": self.music_sensitivity,
            "gradient": self.gradient,
            "eye_protection": self.eye_protection,
            "wake": self.wake,
            "sleep": self.sleep,
            "segments": [seg.as_dict() for seg in self.segments],
            "active_stream": copy.deepcopy(self.active_stream) if self.active_stream is not None else None,
            "migrated": self.migrated,
            "pending_ids": self.pending_ids,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LampState:
        state = cls()
        rgb = data.get("rgb") or state.rgb
        state.power = data.get("power")
        state.brightness = int(data.get("brightness", state.brightness))
        state.rgb = (int(rgb[0]), int(rgb[1]), int(rgb[2]))
        state.kelvin = data.get("kelvin")
        state.active = copy.deepcopy(data["active"]) if isinstance(data.get("active"), dict) else None
        state.zones = {k: ZoneState.from_dict(v) for k, v in (data.get("zones") or {}).items()}
        state.ripple_speed = int(data.get("ripple_speed", state.ripple_speed))
        state.music_on = bool(data.get("music_on", False))
        state.music_mode = data.get("music_mode")
        state.music_sensitivity = int(data.get("music_sensitivity", state.music_sensitivity))
        state.gradient = None if data.get("gradient") is None else bool(data.get("gradient"))
        state.eye_protection = dict(data["eye_protection"]) if isinstance(data.get("eye_protection"), dict) else None
        state.wake = dict(data["wake"]) if isinstance(data.get("wake"), dict) else None
        state.sleep = dict(data["sleep"]) if isinstance(data.get("sleep"), dict) else None
        state.segments = [SegmentState.from_dict(v) for v in (data.get("segments") or [])]
        state.active_stream = (
            copy.deepcopy(data["active_stream"]) if isinstance(data.get("active_stream"), dict) else None
        )
        state.migrated = bool(data.get("migrated", False))
        state.pending_ids = dict(data.get("pending_ids") or {})
        return state


class LibreveeLamp:
    """Controller for one lamp; entities read `state` and call the methods below."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        device_id: str,
        sku: str,
        name: str,
        host: str,
        client: LanClient | None = None,
        looks: LooksStore,
        options: dict[str, Any] | None = None,
        versions: dict[str, str] | None = None,
        on_versions: Callable[[dict[str, str]], None] | None = None,
        on_host_changed: Any = None,
        mac: str | None = None,
        esphome_name: str | None = None,
        on_identity: Callable[[str, str], None] | None = None,
        auto_fetch_scenes: bool = True,
        rediscover_interval: float = REDISCOVER_INTERVAL_S,
        lan_kwargs: dict[str, Any] | None = None,
        esphome_kwargs: dict[str, Any] | None = None,
    ) -> None:
        self.hass = hass
        self.device_id = device_id
        self.model: LampModel = MODELS[sku]
        self.sku = sku
        self.name = name
        self.host = host
        self.versions = dict(versions or {})
        self.looks = looks
        self.options = dict(options or {})
        self.catalogue = SceneCatalogue(hass, sku)
        self.state = LampState()
        self._client = client
        self._on_versions = on_versions
        self._on_host_changed = on_host_changed
        self._auto_fetch = auto_fetch_scenes
        self._rediscover_interval = rediscover_interval
        self._rediscover_task: asyncio.Task[None] | None = None
        self._bg: set[asyncio.Task[None]] = set()
        self._store: Store[dict[str, Any]] = Store(
            hass, STORE_VERSION, f"librevee.lamp_{device_id.replace(':', '').lower()}"
        )
        self.reported: dict[str, Any] = {}
        self.controller_patched: bool = False
        self.controller_patch_id: int | None = None
        self.controller_patch_caps: int = 0
        self.controller_num_pixels: int | None = None
        self.live_zones_reported: bool = False
        self.motor_mode: str = "stock"
        self.motor_freq_hz: int = 0
        self.motor_osc_period_s: int = MOTOR_OSC_DEFAULT_S
        self.motor_dir: int = 0
        self.power_budget_pct: int = 100
        self.last_rf_key: str | None = None
        self.last_rf_code: int | None = None
        self.last_button_event: dict[str, str] | None = None
        self.microphone_enabled: bool | None = None
        self.microphone_level: int | None = None
        self.microphone_peak: int | None = None
        self.microphone_beat: bool | None = None
        self.primary_entity_id: str | None = None
        self.preview = LampPreview(self)
        self.stream_runner = StreamRunner(self)
        self._stream_gen: int = 0
        self._own_brightness: int | None = None  # the lamp's own level, while a stream shows another
        self._last_power_on_at: float | None = None
        self.signal = f"{SIGNAL_LAMP_UPDATE}_{device_id}"
        self.mic_signal = f"{self.signal}_mic"
        self._stored: dict[str, Any] | None = None
        self._follower: AddressFollower | None = None
        self._stopping = False
        self._lan: LanLamp | EsphomeLampTransport
        if self.transport_mode == TRANSPORT_ESPHOME:
            self._lan = EsphomeLampTransport(
                hass,
                host,
                port=int(self.options.get(CONF_ESPHOME_PORT, DEFAULT_ESPHOME_PORT)),
                noise_psk=str(self.options.get(CONF_ESPHOME_NOISE_PSK, "")),
                device_id=device_id,
                sku=sku,
                udp_stream=self.udp_stream_enabled,
                udp_client=client,
                mac=mac,
                esphome_name=esphome_name,
                on_identity=on_identity,
                on_patch=self._handle_patch,
                on_status=self._handle_status,
                on_connected=self._handle_connected,
                on_seen=self._handle_seen,
                on_pt_reply=self._handle_pt_reply,
                on_rf_event=self._handle_rf_event,
                on_button_event=self._handle_button_event,
                on_microphone=self._handle_microphone,
                on_expired=self._handle_expired,
                **(esphome_kwargs or {}),
            )
            transport = self._lan
            self._follower = AddressFollower(
                hass, transport.async_probe, lambda: self.host, lambda: transport.mac, self._adopt_host
            )
        else:
            if client is None:
                raise ValueError("LanClient is required when transport is Govee LAN")
            self._lan = LanLamp(
                client,
                host,
                device_id=device_id,
                poll_interval=float(
                    self.options.get(CONF_POLL_INTERVAL, DEFAULT_LAMP_POLL_INTERVAL_S)
                ),
                on_status=self._handle_status,
                on_connected=self._handle_connected,
                on_seen=self._handle_seen,
                on_expired=self._handle_expired,
                **(lan_kwargs or {}),
            )

    # -- lifecycle ---------------------------------------------------------------------

    async def async_start(self, first_reply_timeout: float = 3.0) -> None:
        """Load saved state and the scene cache, then start polling. Sends no command."""
        saved = await self._store.async_load()
        if saved:
            self.state = LampState.from_dict(saved)
        # Never auto-start streaming on HA startup/reload (zero-command invariant).
        if self.state.active_stream is not None or (
            self.state.active and self.state.active.get("kind") == "stream"
        ):
            self.state.active_stream = None
            self.state.active = None
        self._normalise_state()
        await self.catalogue.async_load()
        if isinstance(self._lan, EsphomeLampTransport):
            async_get_finder(self.hass).add(self)
            if "zeroconf" in self.hass.config.components:
                from homeassistant.components.zeroconf import async_get_instance

                self._lan.zeroconf = await async_get_instance(self.hass)
        self._lan.start()
        await self._lan.async_wait_first_reply(first_reply_timeout)
        if not self.connected:
            self._ensure_rediscovery()  # it may have a new address since the last run
        if self._auto_fetch and not self.model.basic and not self.catalogue.scenes:
            self._spawn(self._async_fetch_quietly())

    async def async_shutdown(self) -> None:
        """Stop any running preview and 132-LED stream cleanly before shutdown."""
        await self.preview.async_shutdown()
        await self.stream_runner.async_stop(send_stop=True)

    async def async_stop(self) -> None:
        if (sync_mgr := self.hass.data.get("librevee_sync")) is not None:
            await sync_mgr.async_release_lamp(self)  # while the link can still carry the mic-off
        await self.async_shutdown()  # put the lamp back and stop stream before the link goes away
        self._stopping = True  # closing the link must not start a search for the lamp
        for task in list(self._bg):
            task.cancel()
        if self._rediscover_task is not None:
            self._rediscover_task.cancel()
        if self._follower is not None:
            async_get_finder(self.hass).remove(self)
            await self._follower.async_stop()
        await self._lan.async_stop()
        await self._store.async_save(self._storage_dict())

    def _storage_dict(self) -> dict[str, Any]:
        """Persisted state snapshot: omits transient live stream so restarts send nothing."""
        data = self.state.as_dict()
        if data.get("active_stream") is not None or (
            isinstance(data.get("active"), dict) and data["active"].get("kind") == "stream"
        ):
            data["active"] = None
        data["active_stream"] = None
        return data

    def _spawn(self, coro: Any) -> None:
        task = self.hass.async_create_background_task(coro, f"librevee-lamp-{self.device_id}")
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    def _normalise_state(self) -> None:
        s = self.state
        if self.model.zones:
            for zone in ZONES:
                s.zones.setdefault(zone, ZoneState())
            if s.zones["bottom"].kelvin is None:
                s.zones["bottom"].kelvin = self.model.min_kelvin
        count = self.segment_count
        s.segments = (list(s.segments) + [SegmentState() for _ in range(count)])[:count]
        if self.model.music_modes and s.music_mode not in self.model.music_modes:
            s.music_mode = self.model.music_modes[0]

    @callback
    def commit(self) -> None:
        """Tell entities the model may have changed, and save it (debounced) if it did."""
        async_dispatcher_send(self.hass, self.signal)
        stored = self._storage_dict()
        if stored != self._stored:
            self._stored = stored
            self._store.async_delay_save(self._storage_dict, SAVE_DELAY_S)

    # -- properties --------------------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._lan.connected

    @property
    def supports_hd_stream(self) -> bool:
        """True when this lamp runs patched controller firmware with direct E0 streaming
        (H6072 132-LED or H60B0 Patch 2 8-LED 3-zone)."""
        if not self.controller_patched:
            return False
        num_px = self.controller_num_pixels or 0
        if self.model.zones:
            if num_px != H60B0_NUM_PIXELS or not (self.controller_patch_caps & PATCH_CAP_STREAM):
                return False
            if self.controller_patch_id is not None and self.controller_patch_id < 4:
                return False
            return True
        return num_px == H6072_NUM_PIXELS

    @property
    def is_h60b0_stream(self) -> bool:
        """True when this lamp streams 35-byte H60B0 3-zone E0 frames."""
        return bool(self.model.zones and self.supports_hd_stream)

    @property
    def supports_motor_control(self) -> bool:
        """True when a patched H60B0 controller supports `E6` custom ripple motor control."""
        return bool(
            self.model.zones
            and self.controller_patched
            and (self.controller_patch_caps & PATCH_CAP_MOTOR_CTRL)
        )

    @property
    def supports_power_budget(self) -> bool:
        """True when a patched H60B0 controller supports `E7` opt-in power budget (100..150%)."""
        return bool(
            self.model.zones
            and self.controller_patched
            and (self.controller_patch_caps & PATCH_CAP_POWER_BUDGET)
        )

    @property
    def has_live_zones(self) -> bool:
        """True when H60B0 live `AA 42` zone state is actively pushed by ESPHome."""
        return bool(
            self.model.zones
            and self.transport_mode == TRANSPORT_ESPHOME
            and self.live_zones_reported
        )

    @property
    def transport_mode(self) -> str:
        if (
            self.options.get(CONF_TRANSPORT, DEFAULT_TRANSPORT) == TRANSPORT_ESPHOME
            and str(self.options.get(CONF_ESPHOME_NOISE_PSK, "")).strip()
        ):
            return TRANSPORT_ESPHOME
        return TRANSPORT_LAN

    @property
    def udp_stream_enabled(self) -> bool:
        return bool(self.options.get(CONF_UDP_STREAM, DEFAULT_UDP_STREAM))

    @property
    def segment_count(self) -> int:
        if self.model.basic:
            return 0
        if self.model.zones:
            return SIDE_SEGMENTS
        return max(1, min(8, int(self.options.get(CONF_SEGMENT_COUNT, DEFAULT_H6072_SEGMENTS))))

    @property
    def segmented_zone(self) -> str | None:
        """Zone that takes segment commands: the H60B0 side ring (None on the H6072)."""
        return "side" if self.model.zones else None

    def segment_mask(self, indices: list[int]) -> int:
        if self.model.zones:
            return fr.side_segment_mask(indices)
        return fr.lyra_segment_mask(indices)

    @property
    def all_segments_mask(self) -> int:
        return self.segment_mask(list(range(self.segment_count)))

    def zone_is_on(self, zone: str) -> bool | None:
        """One answer per zone, shared by its switch and its light."""
        on = self.state.zones[zone].on
        if on is None:
            return None
        return on and self.state.power is not False

    # -- LAN callbacks -----------------------------------------------------------------

    def _apply_patch(self, data: dict[str, Any]) -> None:
        """Patched-controller metadata and settings from a status."""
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
                    mode_id = int(raw_motor.get("mode", 0))
                    self.motor_mode = MOTOR_ID_TO_NAME.get(mode_id, "stock")
                    self.motor_freq_hz = max(
                        0, min(H60B0_MOTOR_FREQ_MAX, int(raw_motor.get("freq_hz", 0)))
                    )
                    osc = int(raw_motor.get("osc_period_s", MOTOR_OSC_DEFAULT_S))
                    self.motor_osc_period_s = (
                        max(H60B0_MOTOR_OSC_MIN_S, min(H60B0_MOTOR_OSC_MAX_S, osc))
                        if osc > 0
                        else MOTOR_OSC_DEFAULT_S
                    )
                    self.motor_dir = max(0, min(2, int(raw_motor.get("dir", 0))))
                except (TypeError, ValueError):
                    pass
            if "power_budget" in data and data.get("power_budget") is not None:
                try:
                    pb = int(data["power_budget"])
                except (TypeError, ValueError):
                    pb = 0
                if H60B0_POWER_BUDGET_MIN <= pb <= H60B0_POWER_BUDGET_MAX:
                    self.power_budget_pct = pb
            elif isinstance(self._lan, EsphomeLampTransport) and "onOff" in data:
                # ESPHome omits `power_budget` when firmware resets `power_budget_ = 0` (boot/reconnect).
                self.power_budget_pct = 100
        else:
            self.controller_patch_id = None
            self.controller_patch_caps = 0
            self.controller_num_pixels = None
            self.motor_mode = "stock"
            self.motor_freq_hz = 0
            self.motor_osc_period_s = MOTOR_OSC_DEFAULT_S
            self.motor_dir = 0
            self.power_budget_pct = 100
            self.microphone_enabled = None
            self.microphone_level = None
            self.microphone_peak = None
            self.microphone_beat = None
            self.last_rf_key = None
            self.last_rf_code = None
            self.last_button_event = None

    @callback
    def _handle_patch(self, patch: dict[str, Any]) -> None:
        """The firmware's patch sensor changed, possibly after the status that lacked those keys."""
        self._apply_patch({**self.reported, **patch})
        self.commit()

    @callback
    def _handle_status(self, data: dict[str, Any]) -> None:
        self.reported = data
        if "patched" in data:  # ESPHome: whenever the transport knows
            self._apply_patch(data)
        raw_zones = data.get("zones") if self.model.zones and isinstance(data.get("zones"), dict) else None
        if raw_zones is not None:
            self.live_zones_reported = True
        s = self.state
        loop = asyncio.get_running_loop()
        if (
            (not self.model.zones or isinstance(self._lan, EsphomeLampTransport))
            and self.stream_runner.active
            and "onOff" in data
            and not bool(data["onOff"])
            and (
                self._last_power_on_at is None
                or loop.time() - self._last_power_on_at >= STATUS_GRACE_S
            )
        ):
            # Hardware button or RF remote turned the lamp off while streaming
            self._user_action()
            self._stream_gen += 1
            self.stream_runner.cancel_now()
            self.preview.lamp_reported_power(False)
            s.power = False
            s.active_stream = None
            s.active = None
            if raw_zones is not None:
                self._apply_live_zones(raw_zones)
            self.commit()
            return
        recent = self._lan.last_command_at
        if recent is not None and loop.time() - recent < STATUS_GRACE_S:
            self.commit()
            return
        if self.model.zones:
            if raw_zones is not None:
                # ESPHome H60B0 pushes real live `C1` + `AA 42` zone state (both stock & patched).
                if "onOff" in data:
                    self.preview.lamp_reported_power(bool(data["onOff"]))
                    s.power = bool(data["onOff"])
                self._apply_brightness_report(data)
                self._apply_live_zones(raw_zones)
            else:
                # devStatus disagrees with writes on stock LAN H60B0: use it only to learn first power.
                if s.power is None and "onOff" in data:
                    s.power = bool(data["onOff"])
        else:
            if "onOff" in data:
                self.preview.lamp_reported_power(bool(data["onOff"]))
                s.power = bool(data["onOff"])
            self._apply_brightness_report(data)
            kelvin = int(data.get("colorTemInKelvin") or 0)
            color = data.get("color") or {}
            if kelvin and self.model.colour_temp:
                s.kelvin = max(self.model.min_kelvin, min(self.model.max_kelvin, kelvin))
            elif any(color.get(c) for c in "rgb"):
                s.rgb = (int(color.get("r", 0)), int(color.get("g", 0)), int(color.get("b", 0)))
                s.kelvin = None
        self.commit()

    def _apply_brightness_report(self, data: dict[str, Any]) -> None:
        if not data.get("brightness"):
            return
        level = max(1, min(100, int(data["brightness"])))
        if self.stream_runner.active:
            self._own_brightness = level  # of the look under the stream, not of what is shown
        else:
            self._own_brightness = None
            self.state.brightness = level

    def _apply_live_zones(self, raw_zones: dict[str, Any]) -> None:
        """Update H60B0 zone state directly from live `AA 42` report in ESPHome `state_json`."""
        s = self.state
        if "ripple" in raw_zones:
            s.zones["ripple"].on = bool(raw_zones["ripple"])
        if "side" in raw_zones:
            s.zones["side"].on = bool(raw_zones["side"])
        if "bottom" in raw_zones:
            s.zones["bottom"].on = bool(raw_zones["bottom"])
        if "ripple_kelvin" in raw_zones:
            rk = int(raw_zones["ripple_kelvin"] or 0)
            if rk > 0:
                s.zones["ripple"].kelvin = self._clamp_kelvin(rk)
            else:
                s.zones["ripple"].kelvin = None
        if "ripple_speed" in raw_zones:
            s.ripple_speed = max(0, min(100, int(raw_zones["ripple_speed"] or 0)))
        if "bottom_kelvin" in raw_zones:
            bk = int(raw_zones["bottom_kelvin"] or 0)
            if bk > 0:
                s.zones["bottom"].kelvin = self._clamp_kelvin(bk)
        if "bottom_brightness" in raw_zones:
            bb = int(raw_zones["bottom_brightness"] or 0)
            if bb > 0:
                s.zones["bottom"].brightness = max(1, min(100, bb))

    @callback
    def _handle_connected(self, connected: bool) -> None:
        sync_mgr = self.hass.data.get("librevee_sync")
        if not connected:
            self.live_zones_reported = False
            self.microphone_level = None
            self.microphone_peak = None
            self.microphone_beat = None
        elif sync_mgr is not None:
            sync_mgr.on_lamp_connected(self)
        async_dispatcher_send(self.hass, self.signal)
        if not connected:
            self._ensure_rediscovery()
        elif self._follower is not None:
            async_get_finder(self.hass).found(self)

    @callback
    def _handle_expired(self, count: int) -> None:
        """Queued commands were dropped unsent (they waited too long): the model may be wrong.
        The transport has asked the lamp for its state; what it reports replaces the model."""
        s = self.state
        if self.model.zones and not self.live_zones_reported:
            s.power = None  # a zone lamp's status only teaches power while it is unknown
        s.active = None
        self.commit()

    def _ensure_rediscovery(self) -> None:
        if self._stopping:
            return
        if self._follower is not None:
            if self._lan.mac is not None:  # without it no address could be verified
                async_get_finder(self.hass).lost(self)
            return
        if self._client is None:
            return
        if self._rediscover_task is None or self._rediscover_task.done():
            self._rediscover_task = self.hass.async_create_background_task(
                self._async_rediscover(), f"librevee-rediscover-{self.device_id}"
            )

    @callback
    def _handle_seen(self, device: LanDevice) -> None:
        if device.device_id != self.device_id:
            return
        versions = {**self.versions, **{key: value for key, value in device.versions.items() if value}}
        if versions != self.versions:
            self.versions = versions
            if self._on_versions is not None:
                self._on_versions(versions)
            async_dispatcher_send(self.hass, self.signal)
        if device.ip != self.host and not self.connected:
            self._adopt_host(device.ip)  # the id matched: the lamp has a new address

    @property
    def api_lost(self) -> bool:
        """ESPHome mode: no API link to the lamp (as opposed to a quiet controller behind it)."""
        return isinstance(self._lan, EsphomeLampTransport) and not self._lan.api_connected

    @callback
    def offer_address(self, ip: str, *, retry: bool = True) -> None:
        """A discovery channel says the lamp may be at `ip`; it is adopted once it proves its identity."""
        if self._follower is None:
            return
        if ip == self.host:
            self._lan.notify_seen()
        else:
            self._follower.offer(ip, retry=retry)

    def _adopt_host(self, ip: str) -> None:
        _LOGGER.info("%s moved from %s to %s", self.name, self.host, ip)
        self.host = ip
        self._lan.set_ip(ip)
        self._lan.request_status()
        if self._on_host_changed is not None:
            self._on_host_changed(ip)

    async def _async_rediscover(self) -> None:
        """While the lamp is silent, look for it: it may have a new IP address."""
        while not self.connected:
            await asyncio.sleep(self._rediscover_interval)
            if self.connected:
                return
            found = await self._client.async_scan(3.0, [self.host])
            device = found.get(self.device_id)
            if device is not None and device.ip != self.host and not self.connected:
                self._adopt_host(device.ip)

    async def _async_fetch_quietly(self) -> None:
        try:
            await self.async_refresh_scenes()
        except Exception as err:  # noqa: BLE001 - offline start must work from the cache
            _LOGGER.warning("Could not download the %s scene list: %s", self.sku, err)

    # -- whole-lamp commands -----------------------------------------------------------

    def _clamp_kelvin(self, kelvin: int) -> int:
        return max(self.model.min_kelvin, min(self.model.max_kelvin, int(kelvin)))

    def _ensure_power(self) -> None:
        if self.state.power is not True:
            self._lan.send_message(msg_turn(True), key="turn")
            self.state.power = True
            self._last_power_on_at = asyncio.get_running_loop().time()
            self._settle_brightness()

    def _settle_brightness(self) -> None:
        """A stream has its own level; the lamp underneath keeps the one from before. Once it shows
        its own light again, give it the level Home Assistant shows (an off lamp: when it comes on)."""
        if self._own_brightness is None or self.state.power is not True:
            return
        own, self._own_brightness = self._own_brightness, None
        if own != self.state.brightness:
            self._lan.send_message(msg_brightness(self.state.brightness), key="brightness")

    def _leave_music(self) -> None:
        self.state.music_on = False

    async def _stop_stream_for_handback(self, *, send_stop: bool = True, settle: bool = True) -> None:
        """Stop any active 132-LED stream cleanly before handing control back to stock commands."""
        self._stream_gen += 1
        had_stream = self.stream_runner.active or self.state.active_stream is not None
        if had_stream:
            await self.stream_runner.async_stop(send_stop=send_stop)
            self.state.active_stream = None
            self.state.active = None
            if send_stop and settle:
                self._settle_brightness()

    @callback
    def _on_stream_stopped_unexpectedly(self) -> None:
        sync_mgr = self.hass.data.get("librevee_sync")
        if sync_mgr is not None:
            sync_mgr.detach_lamp_now(self.primary_entity_id or self.device_id, device_id=self.device_id)
        if self.state.active_stream is not None or (
            self.state.active and self.state.active.get("kind") == "stream"
        ):
            self.state.active_stream = None
            self.state.active = None
            if self._own_brightness is not None:
                self.state.brightness, self._own_brightness = self._own_brightness, None
            self.commit()

    async def _async_send_stream_motor(self, spec: StreamSpec) -> None:
        """The ripple motor a look asks for (H60B0)."""
        if (
            self.supports_motor_control
            and spec.motor_mode is not None
            and isinstance(self._lan, EsphomeLampTransport)
            and self._lan.has_motor
        ):
            await self._async_send_motor_internal(spec.motor_mode, spec.motor_freq, spec.motor_osc_s)

    async def _async_resume_stream(self, spec: StreamSpec) -> None:
        """The lamp is back after a dropout; if it rebooted, it forgot the motor setting."""
        try:
            await self._async_send_stream_motor(spec)
        except Exception as err:  # noqa: BLE001 - the look goes on without it
            _LOGGER.debug("Motor setting for %s not restored: %s", self.name, err)

    async def _async_send_stream_frame(
        self, pixels_rgb: bytes, ww: int, cw: int, lease_ms: int
    ) -> None:
        if not isinstance(self._lan, EsphomeLampTransport):
            raise HomeAssistantError(
                f"{self.name} requires the Librevee ESPHome connection for direct pixel streaming"
            )
        if not self.connected:
            raise HomeAssistantError(f"{self.name} is not connected")
        if not self._lan.has_stream_h6072:
            raise HomeAssistantError(
                f"{self.name} ESPHome firmware does not expose lamp_stream_h6072"
            )
        wire_pixels = _reverse_rgb_pixels(pixels_rgb) if self.sku == "H6072" else pixels_rgb
        await self._lan.async_stream_h6072(wire_pixels, ww=ww, cw=cw, lease_ms=lease_ms)

    async def _async_send_h60b0_stream_frame(
        self,
        ring_rgb: bytes,
        ripple_rgb: Rgb,
        ripple_ww: int,
        ripple_cw: int,
        bottom_ww: int,
        bottom_cw: int,
        lease_ms: int,
    ) -> None:
        if not isinstance(self._lan, EsphomeLampTransport):
            raise HomeAssistantError(
                f"{self.name} requires the Librevee ESPHome connection for direct pixel streaming"
            )
        if not self.connected:
            raise HomeAssistantError(f"{self.name} is not connected")
        if not self._lan.has_stream_h60b0:
            raise HomeAssistantError(
                f"{self.name} ESPHome firmware does not expose lamp_stream_h60b0"
            )
        # H60B0 side ring LEDs are NOT reversed (only H6072 bottom-to-top strip reverses).
        await self._lan.async_stream_h60b0(
            ring_rgb,
            ripple_rgb=ripple_rgb,
            ripple_ww=ripple_ww,
            ripple_cw=ripple_cw,
            bottom_ww=bottom_ww,
            bottom_cw=bottom_cw,
            lease_ms=lease_ms,
        )

    async def _async_send_stream_stop(self) -> None:
        if (
            isinstance(self._lan, EsphomeLampTransport)
            and self.connected
            and self._lan.has_stream_stop
        ):
            await self._lan.async_stop_stream()

    async def async_start_stream_effect(
        self,
        spec: dict[str, Any] | StreamSpec,
        name: str | None = None,
        *,
        active_kind: str = "stream",
        phase_offset: float = 0.0,
        hue_shift_deg: float = 0.0,
        clock_fn: Callable[[], float] | None = None,
        mic_reader: Callable[[], tuple[int, int, bool]] | None = None,
        _from_sync: bool = False,
    ) -> StreamSpec:
        """Start or seamlessly live-swap a live stream effect (132-LED H6072 or 3-zone H60B0)."""
        if not self.supports_hd_stream:
            raise HomeAssistantError(
                f"{self.name} is not running patched controller firmware with live streaming"
            )
        if not self.connected:
            raise HomeAssistantError(f"{self.name} is not connected")
        try:
            norm = normalize_stream_spec(spec)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        self._user_action(keep_sync=_from_sync)
        self._stream_gen += 1
        gen = self._stream_gen
        if self.state.power is not True:
            self._ensure_power()
            await self._lan.async_drain(1.0)
            if self._stream_gen != gen:
                return norm
        self._leave_music()
        default_label = "3-Zone Stream" if self.is_h60b0_stream else "132-LED Stream"
        label = (name or "").strip() or default_label
        self.state.active = {"kind": active_kind, "name": label}
        self.state.active_stream = norm.as_dict()
        if self._own_brightness is None:
            self._own_brightness = self.state.brightness
        self.state.brightness = norm.brightness
        await self._async_send_stream_motor(norm)
        if self._stream_gen != gen:
            return norm
        await self.stream_runner.async_start(
            norm,
            name=label,
            phase_offset=phase_offset,
            hue_shift_deg=hue_shift_deg,
            clock_fn=clock_fn,
            mic_reader=mic_reader,
        )
        if self._stream_gen != gen:
            return norm
        self.commit()
        return norm

    async def async_stop_stream_effect(
        self,
        *,
        send_stop: bool = True,
        clear_active: bool = True,
        _from_sync: bool = False,
    ) -> None:
        """Stop the live 132-LED stream runner cleanly."""
        if not _from_sync:
            sync_mgr = self.hass.data.get("librevee_sync")
            if sync_mgr is not None:
                await sync_mgr.async_detach_lamp(
                    self.primary_entity_id or self.device_id,
                    send_stop=False,
                    device_id=self.device_id,
                )
        self._stream_gen += 1
        had_stream = self.stream_runner.active or self.state.active_stream is not None
        await self.stream_runner.async_stop(send_stop=send_stop)
        self.state.active_stream = None
        if clear_active and (
            had_stream or (self.state.active and self.state.active.get("kind") == "stream")
        ):
            self.state.active = None
        self._settle_brightness()
        self.commit()

    @_delivered
    async def async_turn_on(
        self,
        brightness_pct: int | None = None,
        rgb: Rgb | None = None,
        kelvin: int | None = None,
    ) -> None:
        s = self.state
        self._user_action()
        if kelvin is not None:
            kelvin = self._clamp_kelvin(kelvin)
            rgb = None
        if rgb is not None or kelvin is not None:
            await self._stop_stream_for_handback(send_stop=True)
        elif brightness_pct is not None and self.stream_runner.active:
            pct = max(1, min(100, int(brightness_pct)))
            updated = await self.stream_runner.async_update_brightness(pct)
            s.brightness = pct
            if updated is not None:
                s.active_stream = updated.as_dict()
            self.commit()
            return
        if brightness_pct is None and rgb is None and kelvin is None:
            self._lan.send_message(msg_turn(True), key="turn")
            s.power = True
            self._last_power_on_at = asyncio.get_running_loop().time()
            if not self.stream_runner.active:
                self._settle_brightness()
        else:
            self._ensure_power()
            if brightness_pct is not None:
                s.brightness = max(1, min(100, int(brightness_pct)))
                self._lan.send_message(msg_brightness(s.brightness), key="brightness")
                s.active = None  # a manual edit: what is on is no longer the named look
                self._leave_music()
            if rgb is not None or kelvin is not None:
                s.rgb, s.kelvin = (rgb, None) if rgb is not None else (s.rgb, kelvin)
                self._lan.send_message(msg_color(s.rgb, s.kelvin), key="color")
                self._clear_segments(colours=True)  # a whole-lamp colour replaces segment colours
                s.active = None
                self._leave_music()
            if self.model.zones:
                self._apply_to_lit_zones(brightness_pct, rgb, kelvin)
        self.commit()

    async def async_set_brightness(self, pct: int) -> None:
        await self.async_turn_on(brightness_pct=pct)

    async def async_set_rgb(self, rgb: Rgb) -> None:
        await self.async_turn_on(rgb=rgb)

    async def async_set_kelvin(self, kelvin: int) -> None:
        await self.async_turn_on(kelvin=kelvin)

    def _apply_to_lit_zones(self, brightness_pct: int | None, rgb: Rgb | None, kelvin: int | None) -> None:
        """The lamp applies a whole-lamp brightness or colour (the LAN `brightness` and `colorwc`
        commands) to each lit zone that can show it, so the zone state follows: colour temperature
        to all lit zones, RGB to ripple and side only (the bottom light is white only)."""
        for zone, z in self.state.zones.items():
            if self.zone_is_on(zone) is not True:
                continue
            if kelvin is not None:
                z.kelvin = kelvin
            elif rgb is not None and zone != "bottom":
                z.rgb, z.kelvin = rgb, None
            if brightness_pct is not None:
                z.brightness = max(1, min(100, int(brightness_pct)))

    @_delivered
    async def async_turn_off(self) -> None:
        self._user_action()
        await self._stop_stream_for_handback(send_stop=True, settle=False)
        self._lan.send_message(msg_turn(False), key="turn")
        self.state.power = False
        self.commit()

    def _resend_base_look(self) -> None:
        """Send the current colour and brightness; this ends a scene or music mode."""
        s = self.state
        self._own_brightness = None
        self._lan.send_message(msg_brightness(s.brightness), key="brightness")
        self._lan.send_message(msg_color(s.rgb, s.kelvin), key="color")

    # -- scenes, looks -----------------------------------------------------------------

    async def async_refresh_scenes(self) -> int:
        count = await self.catalogue.async_refresh()
        async_dispatcher_send(self.hass, self.signal)
        return count

    def _play(self, kind: str, name: str, frames: list[bytes]) -> None:
        self._ensure_power()
        self._lan.send_frames(frames, key="look")
        self._interpret_frames(frames)
        self.state.active = {"kind": kind, "name": name}
        if kind == KIND_NATIVE:
            self.state.active["frames"] = [f.hex() for f in frames]
        self._leave_music()
        self.commit()

    @_delivered
    async def async_play_native(self, name: str, frames: list[bytes]) -> None:
        """Play an effect we encoded ourselves (AI, palette); it is remembered as the look."""
        self._user_action()
        await self._stop_stream_for_handback(send_stop=True)
        self._play(KIND_NATIVE, name, frames)

    def check_scene(self, name: str) -> list[bytes]:
        """The frames of a scene, or `ServiceValidationError`: call before changing anything."""
        scene = self.catalogue.get(name)
        if scene is None:
            raise ServiceValidationError(f"Unknown scene {name!r}")
        try:
            return scene.frames()
        except ValueError as err:
            raise ServiceValidationError(f"Scene {name!r} cannot be played: {err}") from err

    @_delivered
    async def async_apply_scene(self, name: str) -> None:
        frames = self.check_scene(name)
        self._user_action()
        await self._stop_stream_for_handback(send_stop=True)
        self._play("scene", name, frames)

    async def async_set_scene(self, name: str) -> None:
        await self.async_apply_scene(name)

    @_delivered
    async def async_apply_look(self, kind: str, name: str) -> None:
        frames = self.looks.frames(self.device_id, kind, name)
        if frames is None:
            raise ServiceValidationError(f"Unknown {kind} look {name!r}")
        if kind == KIND_DIY and self.supports_hd_stream:
            stream_spec = self.looks.stream(self.device_id, name)
            if stream_spec is not None:
                await self.async_start_stream_effect(stream_spec, name=name, active_kind=KIND_DIY)
                return
        self._user_action()
        await self._stop_stream_for_handback(send_stop=True)
        self._play(kind, name, frames)

    async def async_play_look(self, kind: str, name: str) -> None:
        await self.async_apply_look(kind, name)

    @_delivered
    async def async_clear_effect(self) -> None:
        """"None" in a scene select: forget the effect and re-send colour and brightness."""
        self._user_action()
        had_stream = self.stream_runner.active or self.state.active_stream is not None
        await self._stop_stream_for_handback(send_stop=True)
        s = self.state
        had_effect = s.active is not None or had_stream
        s.active = None
        if had_effect and s.power is True:
            self._resend_base_look()
        self.commit()

    def _user_action(self, *, keep_sync: bool = False) -> None:
        """Something other than a preview changes the lamp: a running preview is dropped, and
        what the user did stays (nothing is put back)."""
        self.preview.user_changed()
        if not keep_sync:
            sync_mgr = self.hass.data.get("librevee_sync")
            if sync_mgr is not None:
                sync_mgr.detach_lamp_now(
                    self.primary_entity_id or self.device_id, device_id=self.device_id
                )

    def state_after(self, frames: list[bytes]) -> LampState:
        """A copy of the model as it would be after `frames` (nothing is sent or changed)."""
        saved = self.state
        self.state = LampState.from_dict(saved.as_dict())
        try:
            self._interpret_frames(frames)
            return self.state
        finally:
            self.state = saved

    async def async_restore(
        self,
        snap: LampState,
        *,
        motor: tuple[str, int, int] | None = None,
    ) -> None:
        """Put the lamp and the model back to `snap` (power, brightness, colour, segments, zones,
        scene or look, stream, music, and H60B0 ripple motor). A lamp that was off is switched off
        again at the end."""
        self._stream_gen += 1
        gen = self._stream_gen
        was_on = self.state.power is True
        own_brightness = self.state.brightness if self._own_brightness is None else self._own_brightness
        snap.migrated, snap.pending_ids = self.state.migrated, self.state.pending_ids
        can_motor = (
            self.supports_motor_control
            and isinstance(self._lan, EsphomeLampTransport)
            and self._lan.has_motor
        )
        if snap.active_stream is not None and self.supports_hd_stream and snap.power is not False:
            self.state = snap
            self._own_brightness = own_brightness
            if not was_on:
                self._ensure_power()
                await self._lan.async_drain(1.0)
                if self._stream_gen != gen:
                    return
            default_name = "3-Zone Stream" if self.is_h60b0_stream else "132-LED Stream"
            name = (snap.active or {}).get("name") or default_name
            restored_spec = normalize_stream_spec(snap.active_stream)
            if can_motor:
                if motor is not None:
                    if (self.motor_mode, self.motor_freq_hz, self.motor_osc_period_s) != motor:
                        await self._async_send_motor_internal(motor[0], motor[1], motor[2])
                        if self._stream_gen != gen:
                            return
                else:
                    await self._async_send_stream_motor(restored_spec)
                    if self._stream_gen != gen:
                        return
            await self.stream_runner.async_start(restored_spec, name=name)
            if self._stream_gen != gen:
                return
            self.commit()
            return
        await self.stream_runner.async_stop(send_stop=True)
        if self._stream_gen != gen:
            return  # the user was faster: what they chose stays
        snap.active_stream = None
        self.state = snap
        self._own_brightness = own_brightness
        if not was_on and snap.power is not False:
            self._lan.send_message(msg_turn(True), key="turn")
        if not self.model.zones:
            self._resend_base_look()  # brightness and colour; this also ends a running scene
        else:
            self._settle_brightness()
        try:
            frames = self.snapshot_frames()
        except ServiceValidationError:
            frames = [fr.master_brightness(snap.brightness)]
        self._lan.send_frames(frames, key="look")
        if snap.gradient is not None and not any(f[:2] == b"\x33\xa3" for f in frames):
            self._lan.send_frames([fr.gradient(snap.gradient)], key="gradient")
        if snap.music_on:
            mode = snap.music_mode or self.model.music_modes[0]
            self._lan.send_frames([self._music_frame(mode, snap.music_sensitivity)], key="music")
        if snap.power is False:
            self._lan.send_message(msg_turn(False), key="turn")
            if self.supports_motor_control:
                self.motor_mode = "stock"
                self.motor_freq_hz = 0
                self.motor_osc_period_s = MOTOR_OSC_DEFAULT_S
                self.motor_dir = 0
        elif can_motor and motor is not None:
            if (self.motor_mode, self.motor_freq_hz, self.motor_osc_period_s) != motor:
                await self._async_send_motor_internal(motor[0], motor[1], motor[2])
        self.commit()

    async def drain(self, timeout: float = 5.0) -> None:
        """Wait until the queued commands have gone out (used before the link is closed)."""
        await self._lan.async_drain(timeout)

    def snapshot_frames(self) -> list[bytes]:
        """Frames that would bring the lamp back to its current (last set) look."""
        s = self.state
        if s.active_stream is not None:
            return stream_spec_fallback_frames(self, normalize_stream_spec(s.active_stream))
        if s.active is not None:
            kind, name = s.active["kind"], s.active["name"]
            active_frames: list[bytes] | None = None
            if kind == "native":
                active_frames = [bytes.fromhex(h) for h in s.active["frames"]]
            elif kind == "scene":
                scene = self.catalogue.get(name)
                if scene is not None:
                    active_frames = scene.frames()
            else:
                active_frames = self.looks.frames(self.device_id, kind, name)
            if active_frames is not None:
                if s.gradient is not None:
                    active_frames = [f for f in active_frames if f[:2] != b"\x33\xa3"] + [fr.gradient(s.gradient)]
                return active_frames
        out: list[bytes] = [fr.master_brightness(s.brightness)]
        if self.model.zones:
            for zone in ZONES:
                if s.zones[zone].on is False:
                    out.append(fr.zone_power(ZONE_IDS[zone], False))
            for zone in ZONES:
                z = s.zones[zone]
                if z.on is not True:
                    continue
                out.append(fr.zone_power(ZONE_IDS[zone], True))
                out.extend(self.zone_color_frames(zone, z.rgb, z.kelvin, z.brightness))
            if s.zones["ripple"].on is not None:
                out.append(fr.ripple_speed(s.ripple_speed))
            if s.zones["side"].on is True:
                out.extend(self._segment_override_frames())
        else:
            out.extend(self._segment_snapshot())
        if s.gradient is not None:
            out.append(fr.gradient(s.gradient))
        if len(out) < 2:
            raise ServiceValidationError("Nothing to save yet: this lamp has no last-set look")
        return out

    def _clear_segments(self, *, colours: bool = False, levels: bool = False) -> None:
        for seg in self.state.segments:
            if colours:
                seg.rgb = seg.kelvin = None
            if levels:
                seg.brightness = None

    def segment_colors(self) -> list[list[int] | None]:
        """Segment colours for the light attributes (a white temperature shows as its RGB)."""
        return [None if (c := seg.shade()) is None else list(c) for seg in self.state.segments]

    def _segment_override_frames(self) -> list[bytes]:
        """Frames that give single segments their own colour/white and brightness."""
        colours: dict[tuple[Rgb | None, int | None], list[int]] = {}
        levels: dict[int, list[int]] = {}
        for index, seg in enumerate(self.state.segments):
            if seg.kelvin is not None:
                colours.setdefault((None, seg.kelvin), []).append(index)
            elif seg.rgb is not None:
                colours.setdefault((seg.rgb, None), []).append(index)
            if seg.brightness is not None:
                levels.setdefault(seg.brightness, []).append(index)
        out: list[bytes] = []
        for (rgb, kelvin), indices in colours.items():
            mask = self.segment_mask(indices)
            if self.model.zones:
                out.append(fr.side_color(approx_rgb(kelvin) if kelvin else rgb or (0, 0, 0), kelvin, mask))
            else:
                out.append(self.h6072_color_frame(rgb or (0, 0, 0), kelvin, mask))
        for pct, indices in levels.items():
            mask = self.segment_mask(indices)
            out.append(
                fr.side_brightness(pct, mask) if self.model.zones else fr.segments_brightness(pct, mask)
            )
        return out

    def _segment_snapshot(self) -> list[bytes]:
        s = self.state
        out = [self.h6072_color_frame(s.rgb, s.kelvin, self.all_segments_mask)]
        return out + self._segment_override_frames()

    def h6072_color_frame(self, rgb: Rgb, kelvin: int | None, mask: int) -> bytes:
        white = approx_rgb(kelvin) if kelvin else (0, 0, 0)
        return fr.segments_color(None if kelvin else rgb, kelvin, white, mask)

    async def async_save_look(
        self, name: str, frames: list[bytes] | None = None, kind: str = KIND_SNAPSHOT
    ) -> list[bytes]:
        if kind not in KINDS:
            raise ServiceValidationError(f"Look kind must be one of {', '.join(KINDS)}")
        if (
            frames is None
            and kind == KIND_DIY
            and self.stream_runner.active
            and self.stream_runner.active_spec is not None
        ):
            return await self.async_save_stream_look(name, self.stream_runner.active_spec)
        if frames is None:
            frames = self.snapshot_frames()
        try:
            await self.looks.async_save(self.device_id, kind, name, frames)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        async_dispatcher_send(self.hass, self.signal)
        return frames

    async def async_save_current_look(self, name: str, kind: str = KIND_DIY) -> list[bytes]:
        """Save the lamp's current state (or full 132-LED stream + fallback frames if streaming)."""
        return await self.async_save_look(name, None, kind)

    async def async_save_stream_look(
        self,
        name: str,
        spec: dict[str, Any] | StreamSpec,
        fallback_frames: list[bytes] | None = None,
    ) -> list[bytes]:
        """Save a 132-LED `StreamSpec` under `diy` together with 20-byte fallback frames."""
        try:
            norm = normalize_stream_spec(spec)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        frames = (
            list(fallback_frames)
            if fallback_frames is not None
            else stream_spec_fallback_frames(self, norm)
        )
        try:
            await self.looks.async_save_stream(self.device_id, name, norm.as_dict(), frames)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        async_dispatcher_send(self.hass, self.signal)
        return frames

    async def async_delete_look(self, name: str, kind: str = KIND_SNAPSHOT) -> None:
        if not await self.looks.async_delete(self.device_id, kind, name):
            raise ServiceValidationError(f"No {kind} look named {name!r}")
        if self.state.active == {"kind": kind, "name": name}:
            self.state.active = None
        self.commit()

    async def async_rename_look(self, name: str, new_name: str, kind: str = KIND_SNAPSHOT) -> None:
        try:
            renamed = await self.looks.async_rename(self.device_id, kind, name, new_name)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        if not renamed:
            raise ServiceValidationError(f"No {kind} look named {name!r}")
        if self.state.active == {"kind": kind, "name": name}:
            self.state.active = {"kind": kind, "name": new_name.strip()}
        self.commit()

    def looks_by_kind(self) -> dict[str, list[str]]:
        return {kind: self.looks.names(self.device_id, kind) for kind in KINDS}

    def zone_attributes(self) -> dict[str, dict[str, Any]]:
        """Last-set state of every zone, for the lights' attributes (H60B0)."""
        return {
            zone: {**z.as_dict(), "on": self.zone_is_on(zone)} for zone, z in self.state.zones.items()
        }

    @_delivered
    async def async_send_frames(self, frames: list[bytes]) -> None:
        self._user_action()
        await self._stop_stream_for_handback(send_stop=True)
        self._lan.send_frames(frames)
        self._interpret_frames(frames)
        self.state.active = None
        self.commit()

    # -- model update from raw frames (looks, raw sends) ---------------------------------

    def _interpret_frames(self, frames: list[bytes]) -> None:
        """Bring the model in line with what these frames do to the lamp.

        Frames only change the fields they name; what they do not mention keeps its value. A
        frame we cannot read may have changed anything: then zone power (H60B0) or the segment
        settings (H6072) become unknown.
        """
        understood = all([self._interpret_frame(f) for f in frames])
        if not understood:
            if self.model.zones:
                for zone in self.state.zones.values():
                    zone.on = None
            else:
                self.state.segments = [SegmentState() for _ in self.state.segments]

    def _interpret_frame(self, f: bytes) -> bool:
        s = self.state
        if f[0] in (0xA3, 0xAA) or f[:3] in (b"\x33\x05\x04", b"\x33\x05\x0f", b"\x33\x05\x13", b"\x33\x05\x16"):
            return True  # scene data / scene select / keep-alive / music: no readable fields
        if f[:2] == b"\x33\x04":
            s.brightness = max(1, min(100, f[2]))
            return True
        if f[:2] == b"\x33\x01":
            s.power = bool(f[2])
            return True
        if f[:2] == b"\x33\xa3":
            s.gradient = bool(f[2])
            return True
        if f[:3] == b"\x33\xba\x01":
            s.eye_protection = {
                "enabled": bool(f[3]),
                "r": min(100, f[4]),
                "g": min(100, f[5]),
                "b": min(100, f[6]),
            }
            return True
        if f[:2] == b"\x33\x11":
            s.sleep = {
                "enabled": bool(f[2]),
                "start_brightness": max(1, min(100, f[3])),
                "duration_minutes": max(1, min(240, f[4])),
                "remaining_minutes": max(1, min(240, f[5] if not self.model.zones and f[5] else f[4])),
            }
            return True
        if f[:2] == b"\x33\x12":
            s.wake = {
                "enabled": bool(f[2]),
                "final_brightness": max(1, min(100, f[3])),
                "hour": min(23, f[4]),
                "minute": min(59, f[5]),
                "repeat_mask": f[6] & 0x7F,
                "ramp_minutes": max(10, min(60, f[7])),
            }
            return True
        if self.model.zones:
            return self._interpret_zone_frame(f)
        return self._interpret_lyra_frame(f)

    def _limit_zones(self, turned_on: str) -> None:
        """Mirror the lamp's rule after `turned_on` lit: it shows at most two of the three zones.

        With all three lit it drops the zone `ZONE_ON_TURNS_OFF` names; with exactly two lit, a
        zone whose state is unknown must be off.
        """
        zones = self.state.zones
        lit = [k for k in ZONES if zones[k].on]
        if len(lit) == 3:
            zones[ZONE_ON_TURNS_OFF[turned_on]].on = False
        elif len(lit) == 2:
            for k in ZONES:
                if zones[k].on is None:
                    zones[k].on = False

    def _interpret_zone_frame(self, f: bytes) -> bool:
        s = self.state
        if f[:2] == b"\x33\x30":
            zone = next((k for k, v in ZONE_IDS.items() if v == f[2]), None)
            if zone is None:
                return False
            s.zones[zone].on = bool(f[3])
            if f[3]:
                self._limit_zones(zone)
            return True
        if f[:3] != b"\x33\x05\x2c":
            return False
        zid, op = f[3], f[4]
        if zid == fr.ZONE_RIPPLE:
            z = s.zones["ripple"]
            if op == 1:
                z.rgb = (f[5], f[6], f[7])
                z.kelvin = int.from_bytes(f[8:10], "big") or None
            elif op == 2:
                z.brightness = max(1, min(100, f[5]))
            elif op == 3:
                s.ripple_speed = min(100, f[5])
            else:
                return False
            return True
        if zid == fr.ZONE_BOTTOM:
            z = s.zones["bottom"]
            if op == 1:
                z.kelvin = int.from_bytes(f[5:7], "big") or z.kelvin
            elif op == 2:
                z.brightness = max(1, min(100, f[5]))
            elif op == 3:
                z.kelvin = int.from_bytes(f[5:7], "big") or z.kelvin
                z.brightness = 100
                z.on = True
                self._limit_zones("bottom")
            else:
                return False
            return True
        if zid == fr.ZONE_SIDE:
            z = s.zones["side"]
            if op == 1:
                rgb, kelvin = (f[5], f[6], f[7]), int.from_bytes(f[8:10], "big") or None
                indices = fr.side_mask_indices(f[10], len(s.segments))
                if len(indices) == len(s.segments):
                    z.rgb, z.kelvin = rgb, kelvin
                    self._clear_segments(colours=True)
                else:
                    for i in indices:
                        s.segments[i].rgb, s.segments[i].kelvin = (None, kelvin) if kelvin else (rgb, None)
            elif op == 2:
                pct = max(1, min(100, f[5]))
                indices = fr.side_mask_indices(f[6], len(s.segments))
                if len(indices) == len(s.segments):
                    z.brightness = pct
                    self._clear_segments(levels=True)
                else:
                    for i in indices:
                        s.segments[i].brightness = pct
            else:
                return False
            return True
        if zid in (4, 5):  # combined top+side form (4 activates side+ripple, 5 keeps active zones)
            if op == 3 and 1 <= f[5] <= 3:
                if zid == 4:
                    s.zones["side"].on = True
                    self._limit_zones("side")
                    s.zones["ripple"].on = True
                    self._limit_zones("ripple")
                for j in range(4):
                    slot = (f[5] - 1) * 4 + j
                    if slot < len(s.segments):
                        s.segments[slot].rgb = (f[6 + 3 * j], f[7 + 3 * j], f[8 + 3 * j])
                        s.segments[slot].kelvin = None
                return True
            if op == 2:
                if zid == 4:
                    s.zones["side"].on = True
                    self._limit_zones("side")
                    s.zones["ripple"].on = True
                    self._limit_zones("ripple")
                for slot, seg in enumerate(s.segments):
                    seg.brightness = max(1, min(100, f[5 + slot]))
                return True
        return False

    def _interpret_lyra_frame(self, f: bytes) -> bool:
        s = self.state
        if f[:3] != b"\x33\x05\x15":
            return False
        if f[3] == 3:
            for slot, seg in enumerate(s.segments):
                seg.brightness = max(1, min(100, f[4 + slot]))
            return True
        indices = fr.lyra_mask_indices(f[12] if f[3] == 1 else f[5], len(s.segments))
        if f[3] == 1:
            rgb, kelvin = (f[4], f[5], f[6]), int.from_bytes(f[7:9], "big") or None
            if kelvin:
                # H6072 hardware (0x010040EA) clears all 8 RGB segments and drives whole-bar white PWM.
                s.kelvin = max(self.model.min_kelvin, min(self.model.max_kelvin, kelvin))
                self._clear_segments(colours=True)
            elif len(indices) == len(s.segments):
                s.rgb, s.kelvin = rgb, None
                self._clear_segments(colours=True)
            else:
                for i in indices:
                    s.segments[i].rgb, s.segments[i].kelvin = rgb, None
            return True
        if f[3] == 2:
            for i in indices:
                s.segments[i].brightness = max(1, min(100, f[4]))
            return True
        return False

    # -- zones (H60B0) -----------------------------------------------------------------

    def zone_color_frames(
        self, zone: str, rgb: Rgb, kelvin: int | None, brightness: int | None
    ) -> list[bytes]:
        out: list[bytes] = []
        shade = approx_rgb(kelvin) if kelvin else rgb
        if zone == "ripple":
            out.append(fr.ripple_color(shade, kelvin))
            if brightness is not None:
                out.append(fr.ripple_brightness(brightness))
        elif zone == "side":
            mask = fr.side_segment_mask(list(range(SIDE_SEGMENTS)))
            out.append(fr.side_color(shade, kelvin, mask))
            if brightness is not None:
                out.append(fr.side_brightness(brightness, mask))
        else:
            out.append(fr.bottom_color_temp(kelvin or self.model.min_kelvin))
            if brightness is not None:
                out.append(fr.bottom_brightness(brightness))
        return out

    @_delivered
    async def async_zone_set(
        self,
        zone: str,
        *,
        on: bool | None = None,
        brightness_pct: int | None = None,
        rgb: Rgb | None = None,
        kelvin: int | None = None,
    ) -> None:
        """Change one zone. Anything but `on=False` lights it, then applies colour/brightness."""
        if not self.model.zones:
            raise ServiceValidationError(f"{self.sku} has no zones")
        self._user_action()
        await self._stop_stream_for_handback(send_stop=True)
        s = self.state
        z = s.zones[zone]
        if zone == "bottom" and rgb is not None:
            raise ServiceValidationError("The bottom light is white only")
        if kelvin is not None:
            kelvin = max(2700, min(6500, int(kelvin)))
            rgb = None
        recolour = rgb is not None or kelvin is not None
        frames: list[bytes] = []
        if on is False:
            frames.append(fr.zone_power(ZONE_IDS[zone], False))
            z.on = False
        else:
            if s.power is False:
                self._ensure_power()
            if on is True or not self.zone_is_on(zone):
                frames.append(fr.zone_power(ZONE_IDS[zone], True))
                z.on = True
                self._limit_zones(zone)  # the lamp does this itself
            if rgb is not None:
                z.rgb, z.kelvin = rgb, None
            elif kelvin is not None:
                z.kelvin = kelvin
            if brightness_pct is not None:
                z.brightness = max(1, min(100, int(brightness_pct)))
            if recolour:
                frames.extend(
                    self.zone_color_frames(
                        zone, z.rgb, z.kelvin, z.brightness if brightness_pct is not None else None
                    )
                )
            elif brightness_pct is not None:
                frames.extend(self.zone_color_frames(zone, z.rgb, z.kelvin, z.brightness)[-1:])
            if zone == "side":  # a whole-ring change replaces what single segments had
                if recolour:
                    self._clear_segments(colours=True)
                if brightness_pct is not None:
                    self._clear_segments(levels=True)
        s.active = None
        # Only operations that fully replace each other share a key (slider drags). A frame list
        # that carries the zone's on/off frame is never replaced, and colour+brightness must not
        # be swallowed by a later colour-only update.
        has_power = any(f[:2] == b"\x33\x30" for f in frames)
        if recolour and brightness_pct is not None:
            part = "color+brightness"
        else:
            part = "color" if recolour else "brightness"
        self._lan.send_frames(frames, key=None if has_power else f"zone-{zone}-{part}")
        self.commit()

    @_delivered
    async def async_set_ripple_speed(self, speed: int) -> None:
        if not self.model.zones:
            raise ServiceValidationError(f"{self.sku} has no ripple")
        self._user_action()
        self.state.ripple_speed = max(0, min(100, int(speed)))
        self.state.active = None
        self._lan.send_frames([fr.ripple_speed(self.state.ripple_speed)], key="ripple-speed")
        self.commit()

    # -- segments ----------------------------------------------------------------------

    @_delivered
    async def async_set_segments(
        self,
        segments: list[int],
        *,
        rgb: Rgb | None = None,
        kelvin: int | None = None,
        brightness_pct: int | None = None,
    ) -> None:
        count = self.segment_count
        if not segments or any(i < 0 or i >= count for i in segments):
            raise ServiceValidationError(f"Segments are numbered 0 to {count - 1}")
        if rgb is None and kelvin is None and brightness_pct is None:
            raise ServiceValidationError("Give a colour, a colour temperature or a brightness")
        if rgb is not None and kelvin is not None:
            raise ServiceValidationError("Give either a colour or a colour temperature, not both")
        self._user_action()
        await self._stop_stream_for_handback(send_stop=True)
        mask = self.segment_mask(segments)
        out: list[bytes] = []
        if kelvin is not None:
            kelvin = self._clamp_kelvin(kelvin)
        shade = rgb if rgb is not None else (approx_rgb(kelvin) if kelvin else None)
        if self.model.zones:
            if rgb is not None or kelvin is not None:
                out.append(fr.side_color(shade or (0, 0, 0), kelvin, mask))
            if brightness_pct is not None:
                out.append(fr.side_brightness(brightness_pct, mask))
        else:
            if rgb is not None or kelvin is not None:
                out.append(self.h6072_color_frame(rgb or (0, 0, 0), kelvin, mask))
            if brightness_pct is not None:
                out.append(fr.segments_brightness(brightness_pct, mask))
        self._ensure_power()
        self._lan.send_frames(out)
        if not self.model.zones and kelvin is not None:
            # H6072 hardware clears all RGB segments and drives whole-bar white PWM for any Kelvin write.
            self.state.kelvin = kelvin
            self._clear_segments(colours=True)
            if brightness_pct is not None:
                for i in segments:
                    self.state.segments[i].brightness = max(1, min(100, int(brightness_pct)))
        else:
            if not self.model.zones and rgb is not None and len(set(segments)) == count:
                self.state.kelvin = None
            for i in segments:
                seg = self.state.segments[i]
                if shade is not None:
                    seg.rgb, seg.kelvin = (None, kelvin) if kelvin else (rgb, None)
                if brightness_pct is not None:
                    seg.brightness = max(1, min(100, int(brightness_pct)))
        self.state.active = None
        self._leave_music()
        self.commit()

    # -- hardware read-back (ESPHome pt_reply), eye protection, wake & sleep routines --

    @callback
    def _handle_pt_reply(self, raw_b64: str) -> None:
        """Decode controller `AA ...` read-back frames arriving on ESPHome's `pt_reply`."""
        frames = fr.decode_pt_reply_frames(raw_b64)
        if not frames:
            return
        changed = False
        s = self.state
        for f in frames:
            if f[0] != 0xAA:
                continue
            op = f[1]
            if op == 0xA3:
                s.gradient = bool(f[2])
                changed = True
            elif op == 0xBA and f[2] == 0x01 and self.model.eye_protection:
                s.eye_protection = {
                    "enabled": bool(f[3]),
                    "r": min(100, f[4]),
                    "g": min(100, f[5]),
                    "b": min(100, f[6]),
                }
                changed = True
            elif op == 0x11:
                dur = max(1, min(240, f[4])) if f[4] else 30
                rem = max(1, min(240, f[5])) if (not self.model.zones and f[5]) else dur
                s.sleep = {
                    "enabled": bool(f[2]),
                    "start_brightness": max(1, min(100, f[3])) if f[3] else 50,
                    "duration_minutes": dur,
                    "remaining_minutes": rem,
                }
                changed = True
            elif op == 0x12:
                s.wake = {
                    "enabled": bool(f[2]),
                    "final_brightness": max(1, min(100, f[3])) if f[3] else 100,
                    "hour": min(23, f[4]),
                    "minute": min(59, f[5]),
                    "repeat_mask": f[6] & 0x7F,
                    "ramp_minutes": max(10, min(60, f[7])) if f[7] else 30,
                }
                changed = True
            elif op == 0xA5 and not self.model.zones:
                # H6072 1-based group (1..3): 3 segments/group, slot s = bit s = Lyra index (7 - s)
                group = f[2]
                if group in (1, 2, 3):
                    base_slot = (group - 1) * 3
                    for k in range(3):
                        slot = base_slot + k
                        if slot >= 8:
                            break
                        idx = 7 - slot
                        if idx < len(s.segments):
                            off = 3 + 4 * k
                            bri, r, g, b = f[off], f[off + 1], f[off + 2], f[off + 3]
                            if bri:
                                s.segments[idx].brightness = max(1, min(100, bri))
                            if (r, g, b) != (0, 0, 0):
                                s.segments[idx].rgb = (r, g, b)
                                s.segments[idx].kelvin = None
                            elif s.kelvin is not None:
                                s.segments[idx].rgb = None
                                s.segments[idx].kelvin = None
                    changed = True
        if changed:
            self.commit()

    async def async_sync_hardware(self) -> None:
        """Query true controller settings over ESPHome `pt_reply` (read-only `AA` frames)."""
        if self.transport_mode != TRANSPORT_ESPHOME:
            raise ServiceValidationError(
                "Hardware read-back requires the Librevee ESPHome connection"
            )
        queries: list[bytes] = [fr.query_gradient(), fr.query_sleep(), fr.query_wake()]
        if self.model.eye_protection:
            queries.append(fr.query_eye_protection())
        if not self.model.zones:
            queries.extend(fr.query_segments(g) for g in (1, 2, 3))
        for frame in queries:
            self._lan.send_frames([frame])

    @_delivered
    async def async_set_eye_protection(
        self,
        enabled: bool,
        r: int = 100,
        g: int = 100,
        b: int = 100,
    ) -> None:
        """Configure H6072 hardware Eye Protection / RGB white-balance gains (`33 BA 01`)."""
        if not self.model.eye_protection:
            raise ServiceValidationError(f"{self.sku} does not support hardware Eye Protection")
        self._user_action()
        r_v = max(0, min(100, int(r)))
        g_v = max(0, min(100, int(g)))
        b_v = max(0, min(100, int(b)))
        self.state.eye_protection = {
            "enabled": bool(enabled),
            "r": r_v,
            "g": g_v,
            "b": b_v,
        }
        self._lan.send_frames([fr.eye_protection(bool(enabled), r_v, g_v, b_v)], key="eye-protection")
        self.commit()

    @_delivered
    async def async_set_wake(
        self,
        enabled: bool,
        hour: int = 7,
        minute: int = 0,
        final_brightness: int = 100,
        ramp_minutes: int = 30,
        repeat_mask: int = 0x7F,
    ) -> None:
        """Configure the lamp's built-in Sunrise Wake routine (`33 12`)."""
        self._user_action()
        hr = max(0, min(23, int(hour)))
        mn = max(0, min(59, int(minute)))
        bri = max(10 if not self.model.zones else 1, min(100, int(final_brightness)))
        ramp = max(10, min(60, int(ramp_minutes)))
        mask = int(repeat_mask) & 0x7F
        frame = (
            fr.wake_alarm_h60b0(bool(enabled), bri, hr, mn, mask, ramp)
            if self.model.zones
            else fr.wake_alarm_h6072(bool(enabled), bri, hr, mn, mask, ramp)
        )
        self.state.wake = {
            "enabled": bool(enabled),
            "hour": hr,
            "minute": mn,
            "final_brightness": bri,
            "ramp_minutes": ramp,
            "repeat_mask": mask,
        }
        self._lan.send_frames([frame], key="wake")
        self.commit()

    @_delivered
    async def async_set_sleep(
        self,
        enabled: bool,
        start_brightness: int = 50,
        duration_minutes: int = 30,
    ) -> None:
        """Configure the lamp's built-in Sleep Fade routine (`33 11`)."""
        self._user_action()
        bri = max(10 if not self.model.zones else 1, min(100, int(start_brightness)))
        dur = max(1, min(240, int(duration_minutes)))
        frame = (
            fr.sleep_fade_h60b0(bool(enabled), bri, dur)
            if self.model.zones
            else fr.sleep_fade_h6072(bool(enabled), bri, dur)
        )
        self.state.sleep = {
            "enabled": bool(enabled),
            "start_brightness": bri,
            "duration_minutes": dur,
            "remaining_minutes": dur,
        }
        self._lan.send_frames([frame], key="sleep")
        self.commit()

    @callback
    def _handle_rf_event(self, payload: dict[str, Any]) -> None:
        """Record an E5 RF remote button press and fire the `librevee_rf_remote` HA bus event."""
        key = str(payload.get("key") or "").strip()
        if not key:
            return
        code = int(payload.get("code") or 0)
        seq = int(payload.get("seq") or 0)
        self.last_rf_key = key
        self.last_rf_code = code
        self._user_action()
        stopped_stream = False
        if self.stream_runner.active or self.state.active_stream is not None:
            # Physical RF remote takes control: stop streaming immediately so follow-up frames
            # never overwrite the RF button press, and clear command grace timers so the
            # controller's C1/C2/C3 state push is accepted immediately.
            self._stream_gen += 1
            self.stream_runner.cancel_now()
            self.state.active_stream = None
            self.state.active = None
            self._lan.last_command_at = 0.0
            self._last_power_on_at = 0.0
            stopped_stream = True
        self.hass.bus.async_fire(
            EVENT_RF_REMOTE,
            {
                "entity_id": self.primary_entity_id,
                "device_id": self.device_id,
                "name": self.name,
                "key": key,
                "code": code,
                "seq": seq,
            },
        )
        if stopped_stream:
            self.commit()
        else:
            async_dispatcher_send(self.hass, self.signal)

    @callback
    def _handle_button_event(self, payload: dict[str, Any]) -> None:
        """Record an H60B0 E5 physical button gesture, stop active streams, and fire `librevee_button`."""
        button = str(payload.get("button") or "").strip()
        event = str(payload.get("event") or "").strip()
        if not button or not event:
            return
        btn_id = int(payload.get("btn_id") or 0)
        event_id = int(payload.get("event_id") or 0)
        seq = int(payload.get("seq") or 0)
        self.last_button_event = {"button": button, "event": event}
        self._user_action()
        stopped_stream = False
        if self.stream_runner.active or self.state.active_stream is not None:
            # Physical lamp button takes control: stop streaming immediately so follow-up frames
            # never overwrite the button action, and clear grace timers for instant C1/AA 42 sync.
            self._stream_gen += 1
            self.stream_runner.cancel_now()
            self.state.active_stream = None
            self.state.active = None
            stopped_stream = True
        self._lan.last_command_at = 0.0
        self._last_power_on_at = 0.0
        self.hass.bus.async_fire(
            EVENT_BUTTON,
            {
                "entity_id": self.primary_entity_id,
                "device_id": self.device_id,
                "name": self.name,
                "button": button,
                "event": event,
                "btn_id": btn_id,
                "event_id": event_id,
                "seq": seq,
            },
        )
        if stopped_stream:
            self.commit()
        else:
            async_dispatcher_send(self.hass, self.signal)

    async def _async_send_motor_internal(
        self,
        mode: str | int,
        speed_hz: int | None = None,
        osc_period_s: int | None = None,
    ) -> None:
        """Validate and send an H60B0 Patch 2 `E6` ripple motor command (without stopping streams)."""
        if isinstance(mode, int) and not isinstance(mode, bool):
            mode_name = MOTOR_ID_TO_NAME.get(mode)
            if mode_name is None:
                raise ServiceValidationError(f"Unknown motor mode {mode!r}")
        elif isinstance(mode, str):
            raw_m = mode.strip().lower()
            mode_name = _MOTOR_MODE_ALIASES.get(raw_m, raw_m)
            if mode_name not in MOTOR_NAME_TO_ID:
                raise ServiceValidationError(
                    f"Motor mode must be one of {', '.join(MOTOR_NAME_TO_ID)}"
                )
        else:
            raise ServiceValidationError(f"Invalid motor mode {mode!r}")
        mode_id = MOTOR_NAME_TO_ID[mode_name]
        if speed_hz is None:
            freq_i = (
                0
                if mode_id == 0
                else (
                    self.motor_freq_hz
                    if H60B0_MOTOR_FREQ_MIN <= self.motor_freq_hz <= H60B0_MOTOR_FREQ_MAX
                    else 60
                )
            )
        else:
            freq_i = int(speed_hz)
            if freq_i != 0 and not (H60B0_MOTOR_FREQ_MIN <= freq_i <= H60B0_MOTOR_FREQ_MAX):
                raise ServiceValidationError(
                    f"speed_hz must be 0 or between {H60B0_MOTOR_FREQ_MIN} and {H60B0_MOTOR_FREQ_MAX}"
                )
        if osc_period_s is None:
            osc_i = (
                self.motor_osc_period_s
                if H60B0_MOTOR_OSC_MIN_S <= self.motor_osc_period_s <= H60B0_MOTOR_OSC_MAX_S
                else MOTOR_OSC_DEFAULT_S
            )
        else:
            osc_i = int(osc_period_s)
            if not (H60B0_MOTOR_OSC_MIN_S <= osc_i <= H60B0_MOTOR_OSC_MAX_S):
                raise ServiceValidationError(
                    f"osc_period_s must be between {H60B0_MOTOR_OSC_MIN_S} and {H60B0_MOTOR_OSC_MAX_S}"
                )
        assert isinstance(self._lan, EsphomeLampTransport)
        try:
            await self._lan.async_set_motor(mode_id, freq_i, osc_i)
        except Exception as err:  # noqa: BLE001
            raise HomeAssistantError(f"Could not set ripple motor on {self.name}: {err}") from err
        self.motor_mode = mode_name
        self.motor_freq_hz = freq_i
        self.motor_osc_period_s = osc_i
        if mode_id == 0:
            self.motor_dir = 0
        elif mode_id in (1, 2):
            self.motor_dir = mode_id

    async def async_set_motor(
        self,
        mode: str | int,
        speed_hz: int | None = None,
        osc_period_s: int | None = None,
    ) -> None:
        """Control the H60B0 Patch 2 ripple motor (`E6`: stock/forward/reverse/pendulum, 15–180 Hz)."""
        if not isinstance(self._lan, EsphomeLampTransport):
            raise HomeAssistantError(
                f"{self.name} requires the Librevee ESPHome connection for ripple motor control"
            )
        if not self.connected:
            raise HomeAssistantError(f"{self.name} is not connected")
        if not self.supports_motor_control:
            raise HomeAssistantError(
                f"{self.name} is not running patched H60B0 firmware with ripple motor control"
            )
        if not self._lan.has_motor:
            raise HomeAssistantError(
                f"{self.name} ESPHome firmware does not expose lamp_motor"
            )
        await self._async_send_motor_internal(mode, speed_hz, osc_period_s)
        self._user_action(keep_sync=True)
        async_dispatcher_send(self.hass, self.signal)

    async def async_set_power_budget(self, percent: int) -> None:
        """Configure the H60B0 Patch 2 opt-in combined 3-zone power budget (`E7`: 100..150%)."""
        if not isinstance(self._lan, EsphomeLampTransport):
            raise HomeAssistantError(
                f"{self.name} requires the Librevee ESPHome connection for power budget control"
            )
        if not self.connected:
            raise HomeAssistantError(f"{self.name} is not connected")
        if not self.supports_power_budget:
            raise HomeAssistantError(
                f"{self.name} is not running patched H60B0 firmware with power budget control"
            )
        if not self._lan.has_power_budget:
            raise HomeAssistantError(
                f"{self.name} ESPHome firmware does not expose lamp_power_budget"
            )
        try:
            pct = int(percent)
        except (TypeError, ValueError) as err:
            raise ServiceValidationError("percent must be an integer between 100 and 150") from err
        if not (H60B0_POWER_BUDGET_MIN <= pct <= H60B0_POWER_BUDGET_MAX):
            raise ServiceValidationError(
                f"percent must be between {H60B0_POWER_BUDGET_MIN} and {H60B0_POWER_BUDGET_MAX}"
            )
        try:
            await self._lan.async_set_power_budget(pct)
        except Exception as err:  # noqa: BLE001
            raise HomeAssistantError(
                f"Could not set power budget on {self.name}: {err}"
            ) from err
        self.power_budget_pct = pct
        async_dispatcher_send(self.hass, self.signal)

    @callback
    def _handle_microphone(self, update: dict[str, Any]) -> None:
        """Track the opt-in hardware microphone of a patched controller.

        Its level changes up to 10 times a second, so it goes to the streams and to open meters
        (`mic_signal`), never to an entity: every state would be a row in the database.
        """
        if "enabled" in update:
            enabled = bool(update["enabled"])
            if not enabled:
                update = {"level": 0, "peak": 0, "beat": False}
            if self.microphone_enabled != enabled:
                self.microphone_enabled = enabled
                async_dispatcher_send(self.hass, self.signal)
        self.microphone_level = update.get("level", self.microphone_level)
        self.microphone_peak = update.get("peak", self.microphone_peak)
        self.microphone_beat = update.get("beat", self.microphone_beat)
        async_dispatcher_send(
            self.hass,
            self.mic_signal,
            {
                "level": self.microphone_level or 0,
                "peak": self.microphone_peak or 0,
                "beat": bool(self.microphone_beat),
            },
        )

    async def async_set_microphone(self, enabled: bool) -> None:
        """Toggle the opt-in hardware microphone on a patched lamp."""
        if not isinstance(self._lan, EsphomeLampTransport):
            raise HomeAssistantError(
                f"{self.name} requires the Librevee ESPHome connection for hardware microphone control"
            )
        if not self.connected:
            raise HomeAssistantError(f"{self.name} is not connected")
        if not self.controller_patched or not (self.controller_patch_caps & PATCH_CAP_MIC):
            raise HomeAssistantError(
                f"{self.name} is not running patched controller firmware with microphone support"
            )
        if not self._lan.has_microphone_switch:
            raise HomeAssistantError(
                f"{self.name} ESPHome firmware does not expose a microphone switch"
            )
        try:
            await self._lan.async_set_microphone(bool(enabled))
        except Exception as err:  # noqa: BLE001
            raise HomeAssistantError(f"Could not set microphone on {self.name}: {err}") from err
        self._handle_microphone({"enabled": bool(enabled)})

    async def async_stream_pixels(
        self,
        colors: list[Rgb],
        *,
        gradient: bool = True,
        warm_white: int = 0,
        cold_white: int = 0,
        lease_ms: int = 300,
    ) -> None:
        """Stream a 132-LED RGB + dual-white PWM frame to a patched H6072 controller."""
        if not isinstance(self._lan, EsphomeLampTransport):
            raise HomeAssistantError(
                f"{self.name} requires the Librevee ESPHome connection for direct pixel streaming"
            )
        if not self.connected:
            raise HomeAssistantError(f"{self.name} is not connected")
        if not self.controller_patched or not (self.controller_patch_caps & PATCH_CAP_STREAM):
            raise HomeAssistantError(
                f"{self.name} is not running patched controller firmware with pixel streaming"
            )
        ww_pct = int(warm_white)
        cw_pct = int(cold_white)
        lease = int(lease_ms)
        if not (0 <= ww_pct <= 100 and 0 <= cw_pct <= 100):
            raise ServiceValidationError("warm_white and cold_white must be between 0 and 100")
        if not (50 <= lease <= 1000):
            raise ServiceValidationError("lease_ms must be between 50 and 1000")
        if self.is_h60b0_stream:
            if not self._lan.has_stream_h60b0:
                raise HomeAssistantError(
                    f"{self.name} ESPHome firmware does not expose lamp_stream_h60b0"
                )
            try:
                ring_rgb = upsample_pixels(colors, count=H60B0_NUM_PIXELS, gradient=bool(gradient))
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err
            self._user_action()
            await self._stop_stream_for_handback(send_stop=False)
            bww = round(ww_pct * H60B0_WHITE_CH_CAP / 100)
            bcw = round(cw_pct * H60B0_WHITE_CH_CAP / 100)
            try:
                await self._lan.async_stream_h60b0(
                    ring_rgb,
                    ripple_rgb=(0, 0, 0),
                    bottom_ww=bww,
                    bottom_cw=bcw,
                    lease_ms=lease,
                )
            except Exception as err:  # noqa: BLE001
                raise HomeAssistantError(f"Could not stream pixels to {self.name}: {err}") from err
            return
        if not self._lan.has_stream_h6072:
            raise HomeAssistantError(
                f"{self.name} ESPHome firmware does not expose lamp_stream_h6072"
            )
        try:
            pixels_rgb = upsample_pixels(colors, count=H6072_NUM_PIXELS, gradient=bool(gradient))
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        self._user_action()
        await self._stop_stream_for_handback(send_stop=False)
        ww_pwm = round(ww_pct * H6072_WHITE_CH_CAP / 100)
        cw_pwm = round(cw_pct * H6072_WHITE_CH_CAP / 100)
        wire_pixels = _reverse_rgb_pixels(pixels_rgb) if self.sku == "H6072" else pixels_rgb
        try:
            await self._lan.async_stream_h6072(
                wire_pixels, ww=ww_pwm, cw=cw_pwm, lease_ms=lease
            )
        except Exception as err:  # noqa: BLE001
            raise HomeAssistantError(f"Could not stream pixels to {self.name}: {err}") from err

    async def async_stop_stream(self) -> None:
        """Immediately release an active E0 pixel stream lease on a patched lamp."""
        if not isinstance(self._lan, EsphomeLampTransport):
            raise HomeAssistantError(
                f"{self.name} requires the Librevee ESPHome connection for direct pixel streaming"
            )
        if not self.connected:
            raise HomeAssistantError(f"{self.name} is not connected")
        if not self.controller_patched or not (self.controller_patch_caps & PATCH_CAP_STREAM):
            raise HomeAssistantError(
                f"{self.name} is not running patched controller firmware with pixel streaming"
            )
        if not self._lan.has_stream_stop:
            raise HomeAssistantError(
                f"{self.name} ESPHome firmware does not expose lamp_stream_stop"
            )
        self._user_action()
        await self._stop_stream_for_handback(send_stop=False)
        try:
            await self._lan.async_stop_stream()
        except Exception as err:  # noqa: BLE001
            raise HomeAssistantError(f"Could not stop pixel stream on {self.name}: {err}") from err
        self._settle_brightness()
        self.commit()

    # -- gradient (segment blend `33 A3 <0|1>`) -----------------------------------------

    @_delivered
    async def async_set_gradient(self, on: bool) -> None:
        """Toggle smooth colour blending between segments (`33 A3 <0|1>`)."""
        self._user_action()
        self._lan.send_frames([fr.gradient(on)], key="gradient")
        self.state.gradient = bool(on)
        self.commit()

    # -- music (opcodes confirmed in controller firmware; untested on live hardware) ----

    def _music_frame(self, mode: str, sensitivity: int) -> bytes:
        code = self.model.music_code(mode)
        if self.model.music_opcode == 0x0F:
            return fr.music_h6072(code, sensitivity, self.model.music_extra(mode))
        return fr.music(code, sensitivity)

    @_delivered
    async def async_set_music(
        self,
        *,
        on: bool | None = None,
        mode: str | None = None,
        sensitivity: int | None = None,
    ) -> None:
        s = self.state
        self._user_action()
        if mode is not None:
            if mode not in self.model.music_modes:
                raise ServiceValidationError(f"Unknown music mode {mode!r}")
            s.music_mode = mode
        if sensitivity is not None:
            s.music_sensitivity = max(0, min(100, int(sensitivity)))
        want_on = s.music_on if on is None else on
        if on is None and mode is not None:
            want_on = True  # picking a mode starts it
        if want_on:
            await self._stop_stream_for_handback(send_stop=True)
            self._ensure_power()
            chosen = s.music_mode or self.model.music_modes[0]
            self._lan.send_frames([self._music_frame(chosen, s.music_sensitivity)], key="music")
            s.active = None
        elif s.music_on:
            self._lan.send_message(msg_brightness(s.brightness), key="brightness")
        s.music_on = want_on
        self.commit()
