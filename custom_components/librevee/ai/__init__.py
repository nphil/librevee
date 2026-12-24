"""AI looks: effect specs from a model or from rules, checked and rendered for each lamp.

`AiManager` is the one object behind the `librevee/ai/*` WebSocket commands. It always exists
(the rules engine needs no setup); an optional "Librevee AI" config entry adds a model provider.
"""

from __future__ import annotations

import asyncio
import base64
from collections import OrderedDict, deque
from dataclasses import dataclass
import logging
import random
import re
import time
from typing import Any, Awaitable, Callable
import uuid

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from ..lamp import LibreveeLamp
from . import engine, prompts, themes
from .context import build_context
from .providers import AiSettings, Provider, ProviderError, create_provider, parse_model_json
from .render import Render, async_apply, async_save_render, render
from .spec import llm_schema, spec_from_model, validate_spec

_LOGGER = logging.getLogger(__name__)

DATA_KEY = "librevee_ai"
MODES = ("surprise", "theme", "prompt", "photo", "similar", "refine", "scene")
MODEL_MODES = ("theme", "prompt", "photo", "refine")  # the others never need a model
MAX_IMAGE_BYTES = 2_000_000
UNDO_TTL_S = 600
UNDO_MAX = 20
CACHE_MAX = 30
CLOUD_HOURLY_LIMIT = 30
CLOUD_DAILY_LIMIT = 150
TEMPERATURE = {"create": 0.8, "refine": 0.4}


class AiError(Exception):
    """A request the caller must see as an error (`code` is the WebSocket error code)."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


@dataclass
class _Undo:
    expires: float
    lamps: list[tuple[LibreveeLamp, bool | None, list[bytes] | None, dict[str, Any] | None, str | None]]


def _decode_image(image: Any) -> bytes:
    data = image.get("data") if isinstance(image, dict) else image
    if not isinstance(data, str):
        raise AiError("invalid_format", "image must be base64 data")
    data = re.sub(r"^data:[^,]*,", "", data.strip())
    try:
        raw = base64.b64decode(data, validate=False)
    except ValueError as err:
        raise AiError("invalid_format", "image is not valid base64") from err
    if len(raw) > MAX_IMAGE_BYTES:
        raise AiError("image_too_large", "the image is over 2 MB; send a smaller one")
    return raw


class AiManager:
    """Holds the provider settings, the undo list, the idempotency cache and in-flight requests."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.settings: AiSettings | None = None
        self.provider: Provider | None = None
        self._undo: OrderedDict[str, _Undo] = OrderedDict()
        self._cache: OrderedDict[tuple[str, int], dict[str, Any]] = OrderedDict()
        self._inflight: dict[str, asyncio.Task[Any]] = {}  # request_id -> task
        self._by_lamp: dict[str, asyncio.Task[Any]] = {}  # device_id -> latest task
        self._calls: deque[float] = deque()  # model calls to non-local providers
        self.tokens_day = 0
        self.last: dict[str, Any] = {"ok": None, "latency_ms": None}

    # -- configuration -----------------------------------------------------------------

    def configure(self, settings: AiSettings | None) -> None:
        self.settings = settings
        self.provider = create_provider(self.hass, settings) if settings else None

    def status(self) -> dict[str, Any]:
        provider = self.provider
        s = self.settings
        now = time.time()
        return {
            "provider": {
                "configured": provider is not None,
                "kind": s.kind if s else None,
                "label": (s.model or s.entity_id) if s else None,
                "local": provider.local if provider else None,
                "model": s.model if s else None,
                "vision": bool(provider and getattr(provider, "vision", False)),
                "json_schema": bool(s and s.json_mode in ("auto", "json_schema")),
                "control": getattr(provider, "control", None),  # conversation agent that can control the home
                "last_ok": self.last["ok"],
                "last_latency_ms": self.last["latency_ms"],
            },
            "features": {
                "text": provider is not None,
                "photo": True,
                "suggest": False,
                "taste": False,
                "native_effects": True,
                "stream_effects": True,
                "stepped_effects": False,
            },
            "usage": {
                "requests_hour": sum(1 for t in self._calls if now - t < 3600),
                "requests_day": sum(1 for t in self._calls if now - t < 86400),
                "tokens_day": self.tokens_day,
            },
        }

    # -- themes -------------------------------------------------------------------------

    async def async_themes(self, lamp: LibreveeLamp) -> list[dict[str, Any]]:
        catalogue = await self.hass.async_add_executor_job(themes.load_themes)
        ctx = build_context(self.hass)
        out = []
        for t in catalogue:
            active = themes.window(t, ctx.today, southern=ctx.southern)
            out.append(
                {
                    "id": t["id"],
                    "group": t["group"],
                    "name": t["name"],
                    "swatch": themes.swatch(t),
                    "scene_count": len(themes.scene_names(t, lamp.catalogue.scenes)),
                    "active": active,
                    "suggested": bool(active and t["group"] == "holidays"),
                    "pinned": False,
                }
            )
        # what is happening now first, then by group
        order = {"holidays": 0, "moments": 1, "moods": 2, "seasons": 3}
        out.sort(key=lambda t: (t["active"] is None, order.get(t["group"], 9), t["name"]))
        return out

    # -- generate -----------------------------------------------------------------------

    async def async_generate(
        self, lamps: dict[str, LibreveeLamp], req: dict[str, Any]
    ) -> dict[str, Any]:
        """`lamps` maps each requested entity id to its lamp. Raises AiError."""
        request_id = req.get("request_id") or uuid.uuid4().hex
        seed = req.get("seed")
        if seed is None:
            seed = random.randrange(2**31)
        key = (request_id, seed)
        if req.get("request_id") and key in self._cache:  # a double tap or a reconnect
            self._cache.move_to_end(key)
            return self._cache[key]

        distinct = {lamp.device_id: lamp for lamp in lamps.values()}
        inner = self.hass.async_create_task(self._generate(lamps, req, request_id, seed))
        for device_id in distinct:
            if (old := self._by_lamp.get(device_id)) and not old.done():
                old.cancel()  # one look at a time per lamp: the newest request wins
            self._by_lamp[device_id] = inner
        self._inflight[request_id] = inner
        try:
            await asyncio.wait({inner})
        except asyncio.CancelledError:  # the caller went away
            inner.cancel()
            raise
        finally:
            if self._inflight.get(request_id) is inner:  # not a newer request under the same id
                del self._inflight[request_id]
            for device_id in distinct:
                if self._by_lamp.get(device_id) is inner:
                    del self._by_lamp[device_id]
        if inner.cancelled():
            raise AiError("cancelled", "a newer request replaced this one")
        result = inner.result()
        if req.get("request_id"):
            self._cache[key] = result
            while len(self._cache) > CACHE_MAX:
                self._cache.popitem(last=False)
        return result

    def cancel(self, request_id: str) -> bool:
        task = self._inflight.get(request_id)
        if task and not task.done():
            task.cancel()
            return True
        return False

    async def _generate(
        self, lamps: dict[str, LibreveeLamp], req: dict[str, Any], request_id: str, seed: int
    ) -> dict[str, Any]:
        mode = req.get("mode", "surprise")
        use_ai = req.get("use_ai", "auto")
        for lamp in lamps.values():
            if not lamp.connected:
                raise AiError("lamp_unavailable", "the lamp is not answering on the network")
        if use_ai == "always" and self.provider is None:
            raise AiError("ai_not_configured", "no AI model is set up")
        await self.hass.async_add_executor_job(themes.load_themes)
        theme_id = req.get("theme")
        if theme_id and themes.get_theme(theme_id) is None:
            raise AiError("unknown_theme", f"no theme called {theme_id}")
        if mode == "theme" and not theme_id:
            raise AiError("invalid_format", "mode theme needs a theme")
        if mode in ("prompt", "refine") and not (req.get("prompt") or req.get("refine")):
            raise AiError("invalid_format", f"mode {mode} needs text")
        if mode in ("similar", "refine") and not req.get("base_spec"):
            raise AiError("invalid_format", f"mode {mode} needs base_spec")

        ctx = build_context(self.hass)
        first = next(iter(lamps.values()))
        photo: list | None = None
        image_url: str | None = None
        if mode == "photo" or req.get("image"):
            raw = _decode_image(req.get("image"))
            try:
                photo = await self.hass.async_add_executor_job(engine.photo_palette, raw)
            except ValueError as err:
                raise AiError("invalid_format", str(err)) from err
            image_url = "data:image/jpeg;base64," + base64.b64encode(raw).decode()

        meta: dict[str, Any] = {"source": "rules", "provider": None, "fallback_reason": None, "latency_ms": 0}
        started = time.monotonic()
        make: Callable[[str, bool], tuple[dict[str, Any], dict[str, list[str]]]] | None = None
        any_hd = any(lamp.supports_hd_stream for lamp in lamps.values())
        want_model = (mode in MODEL_MODES or use_ai == "always") and use_ai != "never"
        if photo and not getattr(self.provider, "vision", False) and use_ai != "always":
            want_model = False  # without a vision model the photo's own colours are the answer
        if want_model and self.provider is not None:
            try:
                make = await self._model_maker(
                    first.sku, req, ctx, seed, theme_id, image_url, meta, hd=any_hd
                )
            except ProviderError as err:
                meta["fallback_reason"] = err.code
                _LOGGER.info("AI look fell back to rules: %s (%s)", err.code, err)
                if use_ai == "always":
                    raise AiError(err.code, str(err)) from err
        elif want_model:
            meta["fallback_reason"] = "ai_not_configured"
        if make is None:
            make = self._rules_maker(req, ctx, seed, theme_id, photo)
            if photo and meta["fallback_reason"] is None:
                meta["source"] = "photo"
        meta["latency_ms"] = round((time.monotonic() - started) * 1000)

        renders, rendered_by_lamp, primary_spec = self._render_all(lamps, make, req.get("pair"), ctx)

        recommended: dict[str, list[str]] = {}
        theme = themes.get_theme(primary_spec.get("theme") or "") or (
            themes.match_prompt(req.get("prompt") or "") if req.get("prompt") else None
        )
        if theme:
            for entity_id, lamp in lamps.items():
                recommended[entity_id] = themes.scene_names(theme, lamp.catalogue.scenes)[:5]

        undo_token = None
        if req.get("apply", True):
            undo_token = await self._apply(lamps, rendered_by_lamp, mode, recommended)
        return {
            "request_id": request_id,
            "spec": primary_spec,
            "source": meta["source"],
            "provider": meta["provider"],
            "latency_ms": meta["latency_ms"],
            "seed": seed,
            "fallback_reason": meta["fallback_reason"],
            "explanation": primary_spec.get("reason", ""),
            "renders": renders,
            "recommended_scenes": recommended,
            "undo_token": undo_token,
        }

    def _render_all(self, lamps, make, pair, ctx):
        """Spec and render for every distinct lamp. Returns (renders by entity, (render, spec) by
        lamp, the first lamp's spec). `make(sku, hd)` gives a validated spec and its report."""
        renders: dict[str, Any] = {}
        rendered_by_lamp: dict[str, tuple[Render, dict[str, Any]]] = {}
        primary_spec: dict[str, Any] | None = None
        for i, (entity_id, lamp) in enumerate(lamps.items()):
            if lamp.device_id not in rendered_by_lamp:
                hd = lamp.supports_hd_stream
                spec, vreport = make(lamp.sku, hd)
                if i > 0 and pair in ("complement", "echo"):
                    spec = (engine.complement if pair == "complement" else engine.echo)(spec)
                    spec, vreport = validate_spec(spec, lamp.sku, night=ctx.night, hd=hd)
                rendered_by_lamp[lamp.device_id] = (render(spec, lamp), spec)
                for k, v in vreport.items():
                    rendered_by_lamp[lamp.device_id][0].report[k].extend(v)
            rendered, spec = rendered_by_lamp[lamp.device_id]
            primary_spec = primary_spec or spec
            entry: dict[str, Any] = {
                "engine": rendered.engine,
                "preview": rendered.preview,
                "report": rendered.report,
            }
            if rendered.stream_spec is not None:
                entry["stream_spec"] = rendered.stream_spec
            renders[entity_id] = entry
        assert primary_spec is not None
        return renders, rendered_by_lamp, primary_spec

    # -- a spec the card already has: apply it or save it ---------------------------------

    def _spec_maker(self, spec: Any, ctx):
        def make(sku: str, hd: bool = False) -> tuple[dict[str, Any], dict[str, list[str]]]:
            try:
                return validate_spec(spec, sku, night=ctx.night, hd=hd)
            except ValueError as err:
                raise AiError("invalid_format", f"not a usable look: {err}") from err

        return make

    async def async_apply_spec(self, lamps: dict[str, LibreveeLamp], req: dict[str, Any]) -> dict[str, Any]:
        """`librevee/ai/apply`: play a spec the card holds (clamped for each lamp). Raises AiError."""
        for lamp in lamps.values():
            if not lamp.connected:
                raise AiError("lamp_unavailable", "the lamp is not answering on the network")
        ctx = build_context(self.hass)
        renders, rendered_by_lamp, _ = self._render_all(
            lamps, self._spec_maker(req["spec"], ctx), req.get("pair"), ctx
        )
        token = await self._apply(lamps, rendered_by_lamp, "apply", {})
        return {
            "applied": True,
            "undo_token": token,
            "report": {e: {**r["report"], "engine": r["engine"]} for e, r in renders.items()},
        }

    async def async_save_spec(
        self, lamp: LibreveeLamp, name: str, spec: Any, kind: str = "snapshot"
    ) -> dict[str, Any]:
        """`librevee/ai/save`: store a spec's frames (and 132-LED stream on patched lamps) as a look."""
        ctx = build_context(self.hass)
        checked, _ = self._spec_maker(spec, ctx)(lamp.sku, lamp.supports_hd_stream)
        rendered = render(checked, lamp)
        taken = set(lamp.looks.names(lamp.device_id, kind))
        base = name.strip()[:60] or checked["name"]
        final, n = base, 1
        while final in taken:
            n += 1
            final = f"{base} {n}"
        try:
            await async_save_render(lamp, final, rendered, kind=kind)
        except HomeAssistantError as err:
            raise AiError("invalid_format", str(err)) from err
        return {"saved": True, "name": final}

    # -- makers: how a spec for a given lamp model is produced ----------------------------

    def _rules_maker(self, req, ctx, seed, theme_id, photo):
        def make(sku: str, hd: bool = False) -> tuple[dict[str, Any], dict[str, list[str]]]:
            raw = engine.generate(
                sku=sku,
                ctx=ctx,
                seed=seed,
                mode=req.get("mode", "surprise"),
                prompt=req.get("prompt") or "",
                theme_id=theme_id,
                wildness=req.get("wildness", "balanced"),
                base_spec=req.get("base_spec"),
                refine=req.get("refine") or "",
                lock=req.get("lock") or [],
                colours=photo,
                hd=hd,
            )
            return validate_spec(raw, sku, night=ctx.night, hd=hd)

        return make

    async def _model_maker(self, sku, req, ctx, seed, theme_id, image_url, meta, *, hd: bool = False):
        """Ask the model once; the answer then serves every lamp model. Raises ProviderError."""
        assert self.provider is not None
        provider = self.provider
        mode = req.get("mode", "surprise")
        theme = themes.get_theme(theme_id) if theme_id else (
            themes.match_prompt(req["prompt"]) if req.get("prompt") else None
        )
        tail = prompts.user_prompt(
            mode=mode,
            prompt=req.get("prompt") or "",
            theme=theme,
            ctx=ctx,
            base_spec=req.get("base_spec"),
            refine=req.get("refine") or "",
            wildness=req.get("wildness", "balanced"),
            has_image=image_url is not None and getattr(provider, "vision", False),
        )
        use_image = image_url if getattr(provider, "vision", False) else None
        self._take_slot(provider)
        messages = prompts.build_messages(sku, tail, hd=hd)
        temperature = TEMPERATURE["refine" if mode == "refine" else "create"]
        schema = llm_schema(hd=hd, sku=sku)
        raw: dict[str, Any] | None = None
        for attempt in range(2):  # one repair retry, then give up
            try:
                done = await provider.async_complete(
                    messages, schema=schema, temperature=temperature, seed=seed, image=use_image
                )
            except ProviderError as err:
                self.last = {"ok": False, "latency_ms": None}
                raise err
            self.tokens_day += done.tokens
            try:
                raw = parse_model_json(done.content)
                spec_from_model(raw, sku, theme=theme["id"] if theme else None, night=ctx.night, hd=hd)
                break
            except ValueError as err:
                raw = None
                _LOGGER.debug("Model answer rejected (attempt %s): %s", attempt + 1, err)
                text = done.content if isinstance(done.content, str) else str(done.content)
                messages = [
                    *messages,
                    {"role": "assistant", "content": text[:600]},
                    {"role": "user", "content": "That was not usable. Reply with only the JSON object, with every field."},
                ]
                temperature = 0.2
                self._take_slot(provider)
        if raw is None:
            self.last = {"ok": False, "latency_ms": None}
            raise ProviderError("ai_invalid", "the model did not return a usable look")
        self.last = {"ok": True, "latency_ms": done.latency_ms}
        meta.update(source="ai", provider=provider.kind)
        model_raw = raw

        def make(for_sku: str, for_hd: bool = False) -> tuple[dict[str, Any], dict[str, list[str]]]:
            return spec_from_model(
                model_raw, for_sku, theme=theme["id"] if theme else None, night=ctx.night, hd=for_hd
            )

        return make

    def _take_slot(self, provider: Provider) -> None:
        """Count a call to a cloud provider against its hourly and daily limits."""
        if provider.local:
            return
        now = time.time()
        while self._calls and now - self._calls[0] > 86400:
            self._calls.popleft()
        hour = sum(1 for t in self._calls if now - t < 3600)
        if hour >= CLOUD_HOURLY_LIMIT or len(self._calls) >= CLOUD_DAILY_LIMIT:
            raise ProviderError("rate_limited", "too many AI requests; try again later")
        self._calls.append(now)

    # -- apply and undo --------------------------------------------------------------------

    async def _apply(self, lamps, rendered_by_lamp, mode, recommended) -> str:
        undo: list[tuple[LibreveeLamp, bool | None, list[bytes] | None, dict[str, Any] | None, str | None]] = []
        done: set[str] = set()
        for entity_id, lamp in lamps.items():
            if lamp.device_id in done:
                continue
            done.add(lamp.device_id)
            try:
                before: list[bytes] | None = lamp.snapshot_frames()
            except HomeAssistantError:
                before = None
            before_stream = dict(lamp.state.active_stream) if lamp.state.active_stream is not None else None
            before_name = (lamp.state.active or {}).get("name")
            undo.append((lamp, lamp.state.power, before, before_stream, before_name))
            scenes = recommended.get(entity_id) or []
            if mode == "scene" and scenes:
                await lamp.async_apply_scene(scenes[0])
            else:
                await async_apply(lamp, rendered_by_lamp[lamp.device_id][0])
        return self._remember(undo)

    async def async_undoable(self, lamp: LibreveeLamp, action: Callable[[], Awaitable[None]]) -> str:
        """Run `action` on `lamp` and return an undo token for it (used by palette apply)."""
        try:
            before: list[bytes] | None = lamp.snapshot_frames()
        except HomeAssistantError:
            before = None
        power = lamp.state.power
        before_stream = dict(lamp.state.active_stream) if lamp.state.active_stream is not None else None
        before_name = (lamp.state.active or {}).get("name")
        await action()
        return self._remember([(lamp, power, before, before_stream, before_name)])

    def _remember(
        self,
        undo: list[tuple[LibreveeLamp, bool | None, list[bytes] | None, dict[str, Any] | None, str | None]],
    ) -> str:
        token = uuid.uuid4().hex
        now = time.monotonic()
        for old in [t for t, u in self._undo.items() if u.expires < now]:
            del self._undo[old]
        self._undo[token] = _Undo(now + UNDO_TTL_S, undo)
        while len(self._undo) > UNDO_MAX:
            self._undo.popitem(last=False)
        return token

    async def async_revert(self, token: str) -> None:
        undo = self._undo.pop(token, None)
        if undo is None or undo.expires < time.monotonic():
            raise AiError("not_found", "nothing to undo (it expired, or was already undone)")
        for lamp, power, frames, before_stream, before_name in undo.lamps:
            if before_stream is not None and lamp.supports_hd_stream and power is not False:
                await lamp.async_start_stream_effect(before_stream, name=before_name)
                continue
            if frames:
                await lamp.async_send_frames(frames)
            elif lamp.stream_runner.active:
                await lamp.async_stop_stream_effect(send_stop=True)
            if power is False:
                await lamp.async_turn_off()
