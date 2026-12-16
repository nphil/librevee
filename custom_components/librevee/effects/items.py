"""One "item" (a catalogue scene, a saved look, a palette, an AI spec, or what is playing now),
as the card names it. Two things are done with an item: draw it as a loop of colours
(`loop_for`) and play it on the lamp (`prepare_apply`, used by the preview)."""

from __future__ import annotations

import base64
import binascii
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from ..ai import AiError
from ..ai.context import build_context
from ..ai.render import Render, async_apply, render
from ..ai.spec import validate_spec
from ..lamp import LampState, LibreveeLamp, approx_rgb
from ..looks import KIND_DIY
from ..palettes.layout import parse_stops, render_palette
from ..stream_engine import normalize_stream_spec, render_stream_preview_frames
from . import codec
from .sim import FPS, Loop, Rgb, render_effects

_CACHE: OrderedDict[tuple[str, int, str, int], Loop] = OrderedDict()
_CACHE_SIZE = 64


def hex_of(c: Rgb) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(v))) for v in c)


def result(loop: Loop) -> dict[str, Any]:
    out: dict[str, Any] = {
        "fps": FPS,
        "loop_ms": loop.loop_ms,
        "frames": [[hex_of(c) for c in frame] for frame in loop.frames],
        "approximate": loop.approximate,
    }
    if loop.ripple is not None:
        out["ripple"] = [[hex_of(c)] for c in loop.ripple]
    return out


# -- native effects (catalogue scenes and DIY streams) -------------------------------------


def _decode_raw(opcode: int, data: bytes, sku: str) -> tuple[list[codec.Effect], list[codec.Ripple] | None]:
    try:
        if opcode == 0x5A:
            scene = codec.decode_5a(data)
            return scene.effects, scene.ripples
        if data[:1] == b"\x51":
            scene = codec.decode_h60b0(data, exact=False)
            return scene.effects, scene.ripples
        effects = codec.parse_block(data, ext=opcode == 0x0A, exact=False)
        return effects, [] if sku == "H60B0" else None
    except (ValueError, IndexError) as err:
        raise AiError("not_renderable", f"the effect data cannot be read: {err}") from err



def _decode(opcode: int, data: bytes, sku: str) -> tuple[list[codec.Effect], list[codec.Ripple] | None]:
    effects, ripples = _decode_raw(opcode, data, sku)
    if not effects:
        raise AiError("not_renderable", "the effect data holds no effect")
    return effects, ripples


def scene_loop(lamp: LibreveeLamp, scene) -> Loop:
    """The loop of a catalogue scene (kept per scene code)."""
    key = (lamp.sku, scene.code, scene.param, lamp.segment_count)
    if (hit := _CACHE.get(key)) is not None:
        _CACHE.move_to_end(key)
        return hit
    try:
        param = base64.b64decode(scene.param + "=" * (-len(scene.param) % 4), validate=True)
    except (binascii.Error, ValueError) as err:
        raise AiError("not_renderable", "the scene data is not valid") from err
    if not param:
        raise AiError("not_renderable", "this scene has no effect data to draw")
    effects, ripples = _decode(0x02, param, lamp.sku)
    loop = render_effects(effects, ripples, lamp.segment_count)
    _CACHE[key] = loop
    while len(_CACHE) > _CACHE_SIZE:
        _CACHE.popitem(last=False)
    return loop


def frames_loop(lamp: LibreveeLamp, frames: list[bytes]) -> Loop:
    """A saved look: its effect stream drawn as a loop, or its colours as a still."""
    stream = codec.stream_from_frames(frames)
    if stream is not None and stream[0] in (0x01, 0x02, 0x0A, 0x5A):
        effects, ripples = _decode(stream[0], stream[1], lamp.sku)
        return render_effects(effects, ripples, lamp.segment_count)
    return state_loop(lamp, lamp.state_after(frames))


# -- stills from the lamp model --------------------------------------------------------------


def state_loop(lamp: LibreveeLamp, state: LampState) -> Loop:
    """What the model says is shown, as one frame (no brightness: the card scales it)."""
    n = lamp.segment_count
    ripple: list[Rgb] | None = None
    if lamp.model.zones:
        side = state.zones["side"]
        base = approx_rgb(side.kelvin) if side.kelvin else side.rgb
        on = side.on is not False
        colours = [base if on else (0, 0, 0)] * n
        zone = state.zones["ripple"]
        if zone.on:
            ripple = [approx_rgb(zone.kelvin) if zone.kelvin else zone.rgb]
        override = on
    else:
        base = approx_rgb(state.kelvin) if state.kelvin else state.rgb
        colours = [base] * n
        override = True
    if override:
        for i, seg in enumerate(state.segments[:n]):
            shade = seg.shade()
            level = (seg.brightness if seg.brightness is not None else 100) / 100
            if shade is not None or seg.brightness is not None:
                c = shade if shade is not None else colours[i]
                colours[i] = (round(c[0] * level), round(c[1] * level), round(c[2] * level))
    return Loop([colours], ripple, 0, approximate=False)


def _still(preview: dict[str, Any]) -> Loop:
    """One frame of a render's preview: the body colours (dark when it is off) and the ripple."""
    base = [tuple(c) for c in preview["body"]["colors"]]
    if not preview["body"]["on"]:
        base = [(0, 0, 0)] * len(base)
    ripple = [tuple(p["color"])] if (p := preview.get("projector")) and p["on"] else None
    return Loop([base], ripple, 0, approximate=False)


def render_loop(lamp: LibreveeLamp, rendered: Render) -> Loop:
    """What a render looks like on the lamp: the encoded effect itself, or the still look."""
    if rendered.engine == "native":
        return frames_loop(lamp, rendered.frames)
    return _still(rendered.preview)


def _motion_of(item: dict[str, Any]) -> dict[str, Any] | None:
    kind = item.get("motion", "static")
    if kind in ("static", "none", "still"):
        return None
    return {"type": kind, **{k: item[k] for k in ("speed", "depth", "dir") if k in item}}


# -- the item types --------------------------------------------------------------------------


def _scene(lamp: LibreveeLamp, name: str):
    scene = lamp.catalogue.get(name)
    if scene is None:
        raise AiError("not_found", f"unknown scene {name!r}")
    return scene


def _look_frames(lamp: LibreveeLamp, item: dict[str, Any]) -> tuple[str, list[bytes]]:
    name = item.get("name") or ""
    for kind in ([item["kind"]] if item.get("kind") else ["snapshot", "diy"]):
        frames = lamp.looks.frames(lamp.device_id, kind, name)
        if frames is not None:
            return kind, frames
    raise AiError("not_found", f"no saved look named {name!r}")


def _palette(lamp: LibreveeLamp, item: dict[str, Any]):
    try:
        stops, gradient = parse_stops(item.get("colors"), item.get("stops"))
    except ValueError as err:
        raise AiError("invalid_format", str(err)) from err
    options = {
        k: item[k]
        for k in (
            "layout",
            "reverse",
            "mirror",
            "rotate",
            "boost_saturation",
            "warm_white",
            "cold_white",
            "ripple_warm_white",
            "ripple_cold_white",
        )
        if k in item
    }
    return stops, gradient, options


def _spec(hass: HomeAssistant, lamp: LibreveeLamp, item: dict[str, Any]) -> dict[str, Any]:
    try:
        spec, _ = validate_spec(
            item.get("spec"),
            lamp.sku,
            night=build_context(hass).night,
            hd=lamp.supports_hd_stream,
        )
    except ValueError as err:
        raise AiError("invalid_format", f"not a usable look: {err}") from err
    return spec


def _stream_spec(item: dict[str, Any]):
    raw = item.get("spec")
    if not isinstance(raw, dict):
        raise AiError("invalid_format", "stream item requires a spec object")
    try:
        return normalize_stream_spec(raw)
    except ValueError as err:
        raise AiError("invalid_format", str(err)) from err


def frames_result_for(hass: HomeAssistant, lamp: LibreveeLamp, item: dict[str, Any]) -> dict[str, Any]:
    """Return the `librevee/effects/frames` response dict for `item` (stream-aware for patched lamps)."""
    kind = item["type"]
    px = 8 if lamp.model.zones else 24
    is_h60b0 = bool(lamp.model.zones)
    if kind == "stream":
        return render_stream_preview_frames(_stream_spec(item), num_pixels=px, h60b0=is_h60b0)
    if kind == "active" and lamp.state.active_stream is not None:
        return render_stream_preview_frames(
            normalize_stream_spec(lamp.state.active_stream), num_pixels=px, h60b0=is_h60b0
        )
    if kind == "look":
        look_kind, frames = _look_frames(lamp, item)
        name = item.get("name") or ""
        if look_kind == KIND_DIY and lamp.supports_hd_stream:
            saved_stream = lamp.looks.stream(lamp.device_id, name)
            if saved_stream is not None:
                return render_stream_preview_frames(
                    normalize_stream_spec(saved_stream), num_pixels=px, h60b0=is_h60b0
                )
        return result(frames_loop(lamp, frames))
    if kind == "palette" and lamp.supports_hd_stream:
        stops, gradient, options = _palette(lamp, item)
        rendered = render_palette(lamp, stops, gradient=gradient, motion=_motion_of(item), **options)
        if rendered.stream_spec is not None:
            return render_stream_preview_frames(
                normalize_stream_spec(rendered.stream_spec), num_pixels=px, h60b0=is_h60b0
            )
    if kind == "spec" and lamp.supports_hd_stream:
        rendered = render(_spec(hass, lamp, item), lamp)
        if rendered.stream_spec is not None:
            return render_stream_preview_frames(
                normalize_stream_spec(rendered.stream_spec), num_pixels=px, h60b0=is_h60b0
            )
    return result(loop_for(hass, lamp, item))


def loop_for(hass: HomeAssistant, lamp: LibreveeLamp, item: dict[str, Any]) -> Loop:
    kind = item["type"]
    if kind == "scene":
        return scene_loop(lamp, _scene(lamp, item.get("name") or ""))
    if kind == "look":
        return frames_loop(lamp, _look_frames(lamp, item)[1])
    if kind == "active":
        active = lamp.state.active
        if active and active["kind"] == "scene" and (scene := lamp.catalogue.get(active["name"])):
            return scene_loop(lamp, scene)
        if active and active["kind"] == "native":
            return frames_loop(lamp, [bytes.fromhex(h) for h in active["frames"]])
        if active and active["kind"] in ("diy", "snapshot"):
            if (frames := lamp.looks.frames(lamp.device_id, active["kind"], active["name"])) is not None:
                return frames_loop(lamp, frames)
        return state_loop(lamp, lamp.state)
    if kind == "palette":
        stops, gradient, options = _palette(lamp, item)
        return render_loop(lamp, render_palette(lamp, stops, gradient=gradient, motion=_motion_of(item), **options))
    return render_loop(lamp, render(_spec(hass, lamp, item), lamp))


# -- playing an item (the preview) -----------------------------------------------------------


def prepare_apply(
    hass: HomeAssistant, lamp: LibreveeLamp, item: dict[str, Any]
) -> tuple[str, Callable[[], Awaitable[None]]]:
    """Check the item and return its name and a coroutine function that plays it on `lamp`.
    Everything that can be refused is refused here, before the lamp is touched."""
    kind = item["type"]
    if kind == "stream":
        if not lamp.supports_hd_stream:
            raise AiError("unsupported_lamp", f"{lamp.name} does not support live HD pixel streaming")
        spec = _stream_spec(item)
        default_name = "3-Zone Stream" if lamp.is_h60b0_stream else "132-LED Stream"
        name = (item.get("name") or "").strip() or default_name

        async def _play_stream() -> None:
            await lamp.async_start_stream_effect(spec, name=name)

        return name, _play_stream
    if kind == "scene":
        name = item.get("name") or ""
        try:
            lamp.check_scene(name)
        except HomeAssistantError as err:
            raise AiError("not_found" if "Unknown" in str(err) else "invalid_format", str(err)) from err
        return name, lambda: lamp.async_apply_scene(name)
    if kind == "look":
        look_kind, _ = _look_frames(lamp, item)
        return item["name"], lambda: lamp.async_apply_look(look_kind, item["name"])
    if kind == "palette":
        stops, gradient, options = _palette(lamp, item)
        rendered = render_palette(lamp, stops, gradient=gradient, motion=_motion_of(item), **options)
        rendered.name = item.get("name") or "Palette"
        return rendered.name, lambda: async_apply(lamp, rendered)
    if kind == "spec":
        spec = _spec(hass, lamp, item)
        rendered = render(spec, lamp)
        return str(spec.get("name") or "AI look"), lambda: async_apply(lamp, rendered)
    raise AiError("invalid_format", f"a {kind!r} cannot be previewed")
