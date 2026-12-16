"""Palette gallery: browse free palette libraries and paint one on a lamp.

Backend only (the browser never talks to these sites). WLED's list is fetched and kept 7 days
in `.storage`, Color Hunt's feed is fetched politely (cached 1 h, one request a second) and
marked experimental, the LIFX themes ship with the integration. A failing source raises
`source_unavailable`; the other sources keep working.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from ..ai import AiError, AiManager
from ..ai.render import async_apply
from ..lamp import LibreveeLamp
from . import sources
from .layout import parse_stops, render_palette

_LOGGER = logging.getLogger(__name__)

DATA_KEY = "librevee_palettes"
PAGE_SIZE = 40
WLED_TTL_S = 7 * 86400
WLED_RETRY_S = 300  # after a failed download, do not ask again for this long
COLORHUNT_TTL_S = 3600
COLORHUNT_MIN_GAP_S = 1.0
COLORHUNT_MAX_PAGE = 25
COLORHUNT_CACHE_MAX = 64
FETCH_TIMEOUT_S = 12
MAX_BYTES = 2_000_000
SOURCES = ("wled", "colorhunt", "lifx")
SORTS = {
    "wled": ("name", "class", "author"),
    "colorhunt": ("popular", "popular_month", "popular_year", "new"),
    "lifx": ("name", "featured"),
}
_TIMEFRAME = {"popular": "9999", "popular_month": "30", "popular_year": "365", "new": "9999"}


class PaletteManager:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.urls = {"wled": sources.WLED_URL, "colorhunt": sources.COLORHUNT_URL}
        self.colorhunt_gap = COLORHUNT_MIN_GAP_S
        self._store: Store[dict[str, Any]] = Store(hass, 1, "librevee.palettes")
        self._wled: dict[str, Any] | None = None  # {"fetched": epoch, "items": [...]}
        self._wled_failed = 0.0
        self._wled_lock = asyncio.Lock()
        self._lifx: list[dict[str, Any]] | None = None
        self._hunt: dict[tuple[str, str, int], tuple[float, list[dict[str, Any]]]] = {}
        self._hunt_lock = asyncio.Lock()
        self._hunt_last = 0.0

    # -- search ------------------------------------------------------------------------

    async def async_search(
        self,
        *,
        source: str,
        sort: str | None = None,
        query: str | None = None,
        tag: str | None = None,
        page: int = 0,
    ) -> dict[str, Any]:
        if source not in SOURCES:
            raise AiError("invalid_format", f"unknown palette source {source}")
        sort = sort or SORTS[source][0]
        if sort not in SORTS[source]:
            raise AiError("invalid_format", f"{source} cannot sort by {sort}")
        tag = (tag or "").strip().lower()
        query = (query or "").strip().lower()
        if source == "colorhunt":
            if tag and tag not in sources.COLORHUNT_TAGS:
                raise AiError("invalid_format", f"unknown Color Hunt tag {tag}")
            items = await self._colorhunt(sort, tag, page)
            return {"items": items, "has_more": len(items) >= PAGE_SIZE and page < COLORHUNT_MAX_PAGE - 1, "experimental": True}
        pool = await (self._wled_items() if source == "wled" else self._lifx_items())
        if tag:
            pool = [p for p in pool if tag in p["tags"]]
        if query:
            pool = [p for p in pool if query in p["title"].lower() or query in p.get("author", "").lower()]
        if sort == "name":
            pool = sorted(pool, key=lambda p: p["title"].lower())
        elif sort == "class":
            pool = sorted(pool, key=lambda p: (p["tags"][:1] or ["~"], p["title"].lower()))
        elif sort == "author":
            pool = sorted(pool, key=lambda p: (p.get("author", "").lower() or "~", p["title"].lower()))
        start = page * PAGE_SIZE
        chunk = pool[start : start + PAGE_SIZE]
        return {"items": chunk, "has_more": start + PAGE_SIZE < len(pool)}

    async def _lifx_items(self) -> list[dict[str, Any]]:
        if self._lifx is None:
            self._lifx = await self.hass.async_add_executor_job(sources.load_lifx)
        return self._lifx

    async def _get(self, method: str, url: str, **kw: Any) -> Any:
        session = async_get_clientsession(self.hass)
        headers = {"User-Agent": "librevee (Home Assistant integration)"}
        async with session.request(
            method, url, headers=headers, timeout=aiohttp.ClientTimeout(total=FETCH_TIMEOUT_S), **kw
        ) as resp:
            resp.raise_for_status()
            body = bytearray()
            async for chunk in resp.content.iter_chunked(65536):
                body += chunk
                if len(body) > MAX_BYTES:
                    raise ValueError("response too large")
        return json.loads(body)

    async def _wled_items(self) -> list[dict[str, Any]]:
        async with self._wled_lock:
            if self._wled is None:
                self._wled = await self._store.async_load() or {"fetched": 0, "items": []}
            now = time.time()
            fresh = self._wled["items"] and now - self._wled["fetched"] < WLED_TTL_S
            if fresh:
                return self._wled["items"]
            if now - self._wled_failed > WLED_RETRY_S:
                try:
                    items = sources.parse_wled(await self._get("GET", self.urls["wled"]))
                    if not items:
                        raise ValueError("no palettes in the file")
                except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                    _LOGGER.debug("WLED palette list not available: %s", err)
                    self._wled_failed = now
                else:
                    self._wled = {"fetched": now, "items": items}
                    await self._store.async_save(self._wled)
                    return items
            if self._wled["items"]:  # an old list is better than none
                return self._wled["items"]
            raise AiError("source_unavailable", "the WLED palette list could not be downloaded")

    async def _colorhunt(self, sort: str, tag: str, page: int) -> list[dict[str, Any]]:
        if page >= COLORHUNT_MAX_PAGE:
            return []
        key = (sort, tag, page)
        now = time.monotonic()
        cached = self._hunt.get(key)
        if cached and now - cached[0] < COLORHUNT_TTL_S:
            return cached[1]
        async with self._hunt_lock:  # one request at a time, one a second
            wait = self._hunt_last + self.colorhunt_gap - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._hunt_last = time.monotonic()
            try:
                form = {"step": str(page), "sort": "new" if sort == "new" else "popular", "tags": tag, "timeframe": _TIMEFRAME[sort]}
                items = sources.parse_colorhunt(await self._get("POST", self.urls["colorhunt"], data=form), tag)
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                _LOGGER.debug("Color Hunt not available: %s", err)
                if cached:
                    return cached[1]
                raise AiError("source_unavailable", "Color Hunt is not answering right now") from err
        self._hunt[key] = (time.monotonic(), items)
        while len(self._hunt) > COLORHUNT_CACHE_MAX:
            self._hunt.pop(next(iter(self._hunt)))
        return items

    # -- apply -------------------------------------------------------------------------

    async def async_apply(self, lamp: LibreveeLamp, ai: AiManager, msg: dict[str, Any]) -> dict[str, Any]:
        if not lamp.connected:
            raise AiError("lamp_unavailable", "the lamp is not answering on the network")
        try:
            stops, gradient = parse_stops(msg.get("colors"), msg.get("stops"))
        except ValueError as err:
            raise AiError("invalid_format", str(err)) from err
        options = {
            "layout": msg.get("layout"),
            "reverse": msg.get("reverse", False),
            "mirror": msg.get("mirror", False),
            "rotate": msg.get("rotate", 0),
            "boost_saturation": msg.get("boost_saturation", False),
            "warm_white": msg.get("warm_white", 0),
            "cold_white": msg.get("cold_white", 0),
            "ripple_warm_white": msg.get("ripple_warm_white", 0),
            "ripple_cold_white": msg.get("ripple_cold_white", 0),
        }
        motion = None if msg.get("motion", "static") in ("static", "still", "none") else {
            "type": msg["motion"], **{k: msg[k] for k in ("speed", "depth", "dir") if k in msg}
        }
        rendered = render_palette(lamp, stops, gradient=gradient, motion=motion, **options)
        rendered.name = msg.get("name") or "Palette"
        token = await ai.async_undoable(lamp, lambda: async_apply(lamp, rendered))
        out: dict[str, Any] = {
            "entity_id": msg["entity_id"],
            "preview": rendered.preview,
            "report": rendered.report,
            "undo_token": token,
        }
        if rendered.stream_spec is not None:
            out["stream_spec"] = rendered.stream_spec
        return out
