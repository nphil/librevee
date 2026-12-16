"""Light platform for Librevee."""

from __future__ import annotations

from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_EFFECT,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_platform
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
import voluptuous as vol

from .const import TRANSPORT_ESPHOME
from .entity import LibreveeEntity, register_platform_devices
from .frames import parse_frame
from .hub import LibreveeHub
from .lamp import H6072_NUM_PIXELS, LibreveeLamp
from .lamp_entity import LampEntity
from .looks import KIND_SNAPSHOT, KINDS
from .models import ZONE_NAMES, ZONES


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Librevee light entities."""
    if isinstance(entry.runtime_data, LibreveeLamp):
        _async_setup_lamp(entry.runtime_data, async_add_entities)
        return
    register_platform_devices(
        hass,
        entry,
        async_add_entities,
        lambda hub, device_id: [LibreveeNightLight(hub, device_id)],
    )


class LibreveeNightLight(LibreveeEntity, LightEntity):
    """RGB night light on a Govee heater."""

    _attr_name = "Night Light"
    _attr_icon = "mdi:lightbulb-night-outline"
    _attr_supported_color_modes = {ColorMode.RGB}
    _attr_color_mode = ColorMode.RGB

    def __init__(self, hub: LibreveeHub, device_id: str) -> None:
        super().__init__(hub, device_id, "night_light")

    @property
    def is_on(self) -> bool:
        return self.device.state.night_light_on

    @property
    def brightness(self) -> int:
        pct = max(0, min(100, int(self.device.state.night_light_brightness)))
        if pct == 0:
            return 0
        return max(1, min(255, round(pct * 255 / 100)))

    @property
    def rgb_color(self) -> tuple[int, int, int]:
        return self.device.state.night_light_rgb

    async def async_turn_on(self, **kwargs: Any) -> None:
        brightness_pct: int | None = None
        if ATTR_BRIGHTNESS in kwargs:
            brightness_pct = max(
                1, min(100, round(int(kwargs[ATTR_BRIGHTNESS]) * 100 / 255))
            )

        rgb: tuple[int, int, int] | None = None
        if ATTR_RGB_COLOR in kwargs:
            r, g, b = kwargs[ATTR_RGB_COLOR]
            rgb = (int(r), int(g), int(b))

        await self.hub.async_set_night_light(
            self.device_id,
            on=True,
            brightness_pct=brightness_pct,
            rgb=rgb,
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.hub.async_set_night_light(self.device_id, on=False)


# --- Govee LAN lamps ---------------------------------------------------------------------

# A call may not queue more than ~15 s of the lamp's 150 ms pacing (12 frames per message): a
# longer list would keep "turn off" waiting behind it, and any user may call these services.
_FRAMES = vol.All(cv.ensure_list, [cv.string], vol.Length(min=1, max=1200))
_RGB = vol.All(vol.ExactSequence((cv.byte, cv.byte, cv.byte)), vol.Coerce(tuple))


def _async_setup_lamp(lamp: LibreveeLamp, async_add_entities: AddEntitiesCallback) -> None:
    entities: list[LightEntity] = [LibreveeLampLight(lamp)]
    if lamp.model.zones:
        entities.extend(LibreveeZoneLight(lamp, zone) for zone in ZONES)
    async_add_entities(entities)

    platform = entity_platform.async_get_current_platform()
    kinds = vol.Optional("kind", default=KIND_SNAPSHOT)
    services: dict[str, dict[Any, Any]] = {
        "set_segments": {
            vol.Required("segments"): vol.All(cv.ensure_list, [vol.All(vol.Coerce(int), vol.Range(min=0))]),
            vol.Exclusive("rgb_color", "colour"): _RGB,
            vol.Exclusive("color_temp_kelvin", "colour"): vol.All(vol.Coerce(int), vol.Range(min=1000, max=10000)),
            vol.Optional("brightness_pct"): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
        },
        "send_frames": {vol.Required("frames"): _FRAMES},
        "save_look": {
            vol.Required("name"): cv.string,
            vol.Exclusive("frames", "source"): _FRAMES,
            vol.Exclusive("from_current", "source"): cv.boolean,
            kinds: vol.In(KINDS),
        },
        "apply_look": {vol.Required("name"): cv.string, kinds: vol.In(KINDS)},
        "rename_look": {
            vol.Required("name"): cv.string,
            vol.Required("new_name"): cv.string,
            kinds: vol.In(KINDS),
        },
        "delete_look": {vol.Required("name"): cv.string, kinds: vol.In(KINDS)},
        "set_eye_protection": {
            vol.Required("enabled"): cv.boolean,
            vol.Optional("r", default=100): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
            vol.Optional("g", default=100): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
            vol.Optional("b", default=100): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
        },
        "set_wake": {
            vol.Required("enabled"): cv.boolean,
            vol.Optional("hour", default=7): vol.All(vol.Coerce(int), vol.Range(min=0, max=23)),
            vol.Optional("minute", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=59)),
            vol.Optional("final_brightness", default=100): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
            vol.Optional("ramp_minutes", default=30): vol.All(vol.Coerce(int), vol.Range(min=10, max=60)),
            vol.Optional("repeat_mask", default=127): vol.All(vol.Coerce(int), vol.Range(min=0, max=127)),
        },
        "set_sleep": {
            vol.Required("enabled"): cv.boolean,
            vol.Optional("start_brightness", default=50): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
            vol.Optional("duration_minutes", default=30): vol.All(vol.Coerce(int), vol.Range(min=1, max=240)),
        },
        "sync_hardware": {},
        "set_microphone": {
            vol.Required("enabled"): cv.boolean,
        },
        "stream_pixels": {
            vol.Required("colors"): vol.All(
                cv.ensure_list,
                vol.Length(min=1, max=H6072_NUM_PIXELS),
                [_RGB],
            ),
            vol.Optional("gradient", default=True): cv.boolean,
            vol.Optional("warm_white", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
            vol.Optional("cold_white", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
            vol.Optional("lease_ms", default=300): vol.All(vol.Coerce(int), vol.Range(min=50, max=1000)),
        },
        "stop_stream": {},
        "set_motor": {
            vol.Required("mode"): vol.In(("stock", "forward", "reverse", "pendulum")),
            vol.Optional("speed_hz"): vol.All(
                vol.Coerce(int),
                vol.Any(0, vol.Range(min=15, max=180)),
            ),
            vol.Optional("osc_period_s"): vol.All(vol.Coerce(int), vol.Range(min=3, max=60)),
        },
        "set_power_budget": {
            vol.Required("percent"): vol.All(vol.Coerce(int), vol.Range(min=100, max=150)),
        },
    }
    for name, schema in services.items():
        platform.async_register_entity_service(name, schema, _lamp_service(f"async_{name}"))


# Services act on a whole lamp. A device with several lights, or several lights of one lamp, may
# be targeted: the first light of each lamp does the work, the others do nothing.
_HANDLED_CALLS: deque[tuple[ServiceCall, set[str]]] = deque(maxlen=32)


def _first_for_lamp(call: ServiceCall, lamp: LibreveeLamp) -> bool:
    for seen_call, lamps in _HANDLED_CALLS:
        if seen_call is call:
            break
    else:
        lamps = set()
        _HANDLED_CALLS.append((call, lamps))
    if lamp.device_id in lamps:
        return False
    lamps.add(lamp.device_id)
    return True


def _lamp_service(method: str) -> Callable[[Entity, ServiceCall], Awaitable[None]]:
    async def handler(entity: Entity, call: ServiceCall) -> None:
        if not isinstance(entity, _LampServices):
            raise ServiceValidationError(
                f"{entity.entity_id} is not a lamp light; this service only works on Govee lamp lights"
            )
        if entity.lamp.model.basic:
            raise ServiceValidationError(
                f"{entity.lamp.sku} is an untested model: only power, brightness and colour work, so librevee.{method[6:]} is off"
            )
        if not _first_for_lamp(call, entity.lamp):
            return
        data = {k: v for k, v in call.data.items() if k not in cv.ENTITY_SERVICE_FIELDS}
        await getattr(entity, method)(**data)

    return handler


def _brightness_pct(kwargs: dict[str, Any]) -> int | None:
    if ATTR_BRIGHTNESS not in kwargs:
        return None
    return max(1, min(100, round(int(kwargs[ATTR_BRIGHTNESS]) * 100 / 255)))


def _brightness_255(pct: int) -> int:
    return max(1, min(255, round(pct * 255 / 100)))


class _LampServices:
    """Entity services shared by the lamp's lights (they act on the whole lamp)."""

    lamp: LibreveeLamp

    async def async_set_segments(
        self,
        segments: list[int],
        rgb_color: tuple[int, int, int] | None = None,
        color_temp_kelvin: int | None = None,
        brightness_pct: int | None = None,
    ) -> None:
        await self.lamp.async_set_segments(
            segments, rgb=rgb_color, kelvin=color_temp_kelvin, brightness_pct=brightness_pct
        )

    async def async_send_frames(self, frames: list[str]) -> None:
        try:
            parsed = [parse_frame(f) for f in frames]
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        await self.lamp.async_send_frames(parsed)

    async def async_save_look(
        self,
        name: str,
        frames: list[str] | None = None,
        from_current: bool = False,
        kind: str = KIND_SNAPSHOT,
    ) -> None:
        """Save `frames`, or (the default) the lamp's current last-set state."""
        if frames is not None and from_current:
            raise ServiceValidationError("Give frames or from_current, not both")
        try:
            parsed = None if frames is None else [parse_frame(f) for f in frames]
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        await self.lamp.async_save_look(name, parsed, kind)

    async def async_apply_look(self, name: str, kind: str = KIND_SNAPSHOT) -> None:
        await self.lamp.async_apply_look(kind, name)

    async def async_rename_look(
        self, name: str, new_name: str, kind: str = KIND_SNAPSHOT
    ) -> None:
        await self.lamp.async_rename_look(name, new_name, kind)

    async def async_delete_look(self, name: str, kind: str = KIND_SNAPSHOT) -> None:
        await self.lamp.async_delete_look(name, kind)

    async def async_set_eye_protection(
        self, enabled: bool, r: int = 100, g: int = 100, b: int = 100
    ) -> None:
        await self.lamp.async_set_eye_protection(enabled, r=r, g=g, b=b)

    async def async_set_wake(
        self,
        enabled: bool,
        hour: int = 7,
        minute: int = 0,
        final_brightness: int = 100,
        ramp_minutes: int = 30,
        repeat_mask: int = 127,
    ) -> None:
        await self.lamp.async_set_wake(
            enabled,
            hour=hour,
            minute=minute,
            final_brightness=final_brightness,
            ramp_minutes=ramp_minutes,
            repeat_mask=repeat_mask,
        )

    async def async_set_sleep(
        self,
        enabled: bool,
        start_brightness: int = 50,
        duration_minutes: int = 30,
    ) -> None:
        await self.lamp.async_set_sleep(
            enabled,
            start_brightness=start_brightness,
            duration_minutes=duration_minutes,
        )

    async def async_sync_hardware(self) -> None:
        await self.lamp.async_sync_hardware()

    async def async_set_microphone(self, enabled: bool) -> None:
        await self.lamp.async_set_microphone(enabled)

    async def async_stream_pixels(
        self,
        colors: list[tuple[int, int, int]],
        gradient: bool = True,
        warm_white: int = 0,
        cold_white: int = 0,
        lease_ms: int = 300,
    ) -> None:
        await self.lamp.async_stream_pixels(
            colors,
            gradient=gradient,
            warm_white=warm_white,
            cold_white=cold_white,
            lease_ms=lease_ms,
        )

    async def async_stop_stream(self) -> None:
        await self.lamp.async_stop_stream()

    async def async_set_motor(
        self,
        mode: str,
        speed_hz: int | None = None,
        osc_period_s: int | None = None,
    ) -> None:
        await self.lamp.async_set_motor(mode, speed_hz=speed_hz, osc_period_s=osc_period_s)

    async def async_set_power_budget(self, percent: int) -> None:
        await self.lamp.async_set_power_budget(percent)


class LibreveeLampLight(_LampServices, LampEntity, LightEntity):
    """The whole lamp: power, brightness, colour, colour temperature and scene effects."""

    _attr_supported_features = LightEntityFeature.EFFECT
    _unrecorded_attributes = frozenset(
        {
            "looks",
            "zones",
            "segment_colors",
            "preview",
            "eye_protection",
            "wake",
            "sleep",
            "last_rf_key",
            "last_button_event",
            "motor_mode",
            "motor_freq_hz",
            "motor_osc_period_s",
            "motor_dir",
            "power_budget_pct",
            "microphone_enabled",
            "microphone_level",
            "microphone_peak",
            "microphone_beat",
            "active_stream",
        }
    )
    _attr_supported_color_modes = {ColorMode.RGB, ColorMode.COLOR_TEMP}

    def __init__(self, lamp: LibreveeLamp) -> None:
        super().__init__(lamp, "light", None)
        if lamp.model.basic:  # power, brightness and colour only (no scenes or effects)
            self._attr_supported_features = LightEntityFeature(0)
        if not lamp.model.colour_temp:
            self._attr_supported_color_modes = {ColorMode.RGB}
        self._attr_min_color_temp_kelvin = lamp.model.min_kelvin
        self._attr_max_color_temp_kelvin = lamp.model.max_kelvin

    @property
    def assumed_state(self) -> bool:
        # H6072 reports power/brightness/colour; H60B0 is "last set" unless ESPHome pushes live `AA 42` zones.
        if self.lamp.model.zones:
            return not self.lamp.has_live_zones
        return False

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.lamp.primary_entity_id = self.entity_id

    @property
    def is_on(self) -> bool | None:
        return self.lamp.state.power

    @property
    def brightness(self) -> int:
        return _brightness_255(self.lamp.state.brightness)

    @property
    def color_mode(self) -> ColorMode:
        if not self.lamp.model.colour_temp:
            return ColorMode.RGB
        return ColorMode.COLOR_TEMP if self.lamp.state.kelvin else ColorMode.RGB

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        return None if self.color_mode is ColorMode.COLOR_TEMP else self.lamp.state.rgb

    @property
    def color_temp_kelvin(self) -> int | None:
        return self.lamp.state.kelvin if self.lamp.model.colour_temp else None

    @property
    def effect_list(self) -> list[str] | None:
        return None if self.lamp.model.basic else self.lamp.catalogue.names

    @property
    def effect(self) -> str | None:
        active = self.lamp.state.active
        return active["name"] if active and active["kind"] == "scene" else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        s = self.lamp.state
        source = (
            "esphome_push"
            if self.lamp.transport_mode == TRANSPORT_ESPHOME
            else "devStatus"
        )
        if self.lamp.model.basic:
            return {"state_source": source, "experimental": not self.lamp.model.verified}
        state_source = (
            "esphome_push"
            if self.lamp.has_live_zones
            else ("last_set" if self.lamp.model.zones else source)
        )
        attrs: dict[str, Any] = {
            "state_source": state_source,
            "active_look": s.active and {"kind": s.active["kind"], "name": s.active["name"]},
            "looks": self.lamp.looks_by_kind(),
            "music_on": s.music_on,
            "preview": self.lamp.preview.info,
            "eye_protection": s.eye_protection,
            "wake": s.wake,
            "sleep": s.sleep,
            "supports_eye_protection": self.lamp.model.eye_protection,
            "can_sync_hardware": self.lamp.transport_mode == TRANSPORT_ESPHOME,
            "controller_patched": self.lamp.controller_patched,
        }
        if self.lamp.controller_patched:
            attrs["controller_patch_caps"] = self.lamp.controller_patch_caps
            if self.lamp.controller_num_pixels is not None:
                attrs["controller_num_pixels"] = self.lamp.controller_num_pixels
            attrs["last_rf_key"] = self.lamp.last_rf_key
            attrs["microphone_enabled"] = self.lamp.microphone_enabled
            attrs["microphone_level"] = self.lamp.microphone_level
            attrs["microphone_peak"] = self.lamp.microphone_peak
            attrs["microphone_beat"] = self.lamp.microphone_beat
            attrs["active_stream"] = s.active_stream
            if self.lamp.model.zones:
                attrs["supports_motor_control"] = self.lamp.supports_motor_control
                attrs["supports_power_budget"] = self.lamp.supports_power_budget
                if self.lamp.supports_motor_control:
                    attrs["motor_mode"] = self.lamp.motor_mode
                    attrs["motor_freq_hz"] = self.lamp.motor_freq_hz
                    attrs["motor_osc_period_s"] = self.lamp.motor_osc_period_s
                    attrs["motor_dir"] = self.lamp.motor_dir
                if self.lamp.supports_power_budget:
                    attrs["power_budget_pct"] = self.lamp.power_budget_pct
                attrs["last_button_event"] = self.lamp.last_button_event
        if self.lamp.model.zones:
            attrs["zones"] = self.lamp.zone_attributes()
        else:
            attrs["segment_count"] = self.lamp.segment_count
            attrs["segment_colors"] = self.lamp.segment_colors()
        return attrs

    async def async_turn_on(self, **kwargs: Any) -> None:
        effect = kwargs.get(ATTR_EFFECT)
        scene = effect not in (None, "off", "None") and ATTR_EFFECT in kwargs
        if scene:
            self.lamp.check_scene(effect)  # unknown scene: fail before anything is queued
        kelvin = kwargs.get(ATTR_COLOR_TEMP_KELVIN)
        await self.lamp.async_turn_on(
            brightness_pct=_brightness_pct(kwargs),
            rgb=tuple(kwargs[ATTR_RGB_COLOR]) if ATTR_RGB_COLOR in kwargs else None,
            kelvin=kelvin,
        )
        if ATTR_EFFECT in kwargs:
            if scene:
                await self.lamp.async_apply_scene(effect)
            else:
                await self.lamp.async_clear_effect()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.lamp.async_turn_off()


class LibreveeZoneLight(_LampServices, LampEntity, LightEntity):
    """One H60B0 zone (ripple, side ring, bottom). Live via ESPHome `AA 42` push, else last set."""

    _unrecorded_attributes = frozenset({"segment_colors"})

    def __init__(self, lamp: LibreveeLamp, zone: str) -> None:
        super().__init__(lamp, zone, ZONE_NAMES[zone])
        self.zone = zone
        self._attr_min_color_temp_kelvin = 2700
        self._attr_max_color_temp_kelvin = 6500
        self._attr_supported_color_modes = (
            {ColorMode.COLOR_TEMP} if zone == "bottom" else {ColorMode.RGB, ColorMode.COLOR_TEMP}
        )

    @property
    def assumed_state(self) -> bool:
        return not self.lamp.has_live_zones

    @property
    def _zone(self):
        return self.lamp.state.zones[self.zone]

    @property
    def is_on(self) -> bool | None:
        return self.lamp.zone_is_on(self.zone)

    @property
    def brightness(self) -> int:
        return _brightness_255(self._zone.brightness)

    @property
    def color_mode(self) -> ColorMode:
        if self.zone == "bottom" or self._zone.kelvin:
            return ColorMode.COLOR_TEMP
        return ColorMode.RGB

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        return None if self.color_mode is ColorMode.COLOR_TEMP else self._zone.rgb

    @property
    def color_temp_kelvin(self) -> int | None:
        return self._zone.kelvin if self.color_mode is ColorMode.COLOR_TEMP else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs: dict[str, Any] = {
            "state_source": "esphome_push" if self.lamp.has_live_zones else "last_set",
            "zone": self.lamp.zone_attributes()[self.zone],
        }
        if self.zone == self.lamp.segmented_zone:
            attrs["segment_count"] = self.lamp.segment_count
            attrs["segment_colors"] = self.lamp.segment_colors()
        return attrs

    async def async_turn_on(self, **kwargs: Any) -> None:
        rgb = tuple(kwargs[ATTR_RGB_COLOR]) if ATTR_RGB_COLOR in kwargs else None
        brightness = _brightness_pct(kwargs)
        kelvin = kwargs.get(ATTR_COLOR_TEMP_KELVIN)
        await self.lamp.async_zone_set(
            self.zone,
            on=True if rgb is None and brightness is None and kelvin is None else None,
            brightness_pct=brightness,
            rgb=rgb,
            kelvin=kelvin,
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.lamp.async_zone_set(self.zone, on=False)
