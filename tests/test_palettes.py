"""Palette gallery: sources over a fake HTTP server (no network), caching, the layout rules and
painting a palette on both lamps through the WebSocket commands."""

from __future__ import annotations

import asyncio
import time
from typing import Any
from unittest.mock import MagicMock, PropertyMock, patch

from aiohttp import web
from aiohttp.test_utils import TestServer

from custom_components.librevee import frames as fr
from custom_components.librevee.ai import DATA_KEY as AI_KEY, AiManager, palette as pal
from custom_components.librevee.palettes import DATA_KEY, PaletteManager
from custom_components.librevee.palettes import layout
from custom_components.librevee.palettes import sources
from custom_components.librevee.palettes.ws_api import ws_apply, ws_search
from custom_components.librevee.stream_engine import still_colors

from .fake_http import use_plain_session
from .lamp_harness import LampTestCase
from .test_lamp_platform import ID, PlatformTestCase

RED, GREEN, BLUE = (255, 0, 0), (0, 255, 0), (0, 0, 255)


def wled_file(n: int = 3) -> list[dict[str, Any]]:
    rows = [
        {"name": f"Pal {i:02d}", "author": "Ann" if i % 2 else "Bob", "class": "pastel" if i % 3 else "striped",
         "colors": [0, "ff0000", 128, "00ff00", 255, "0000ff"]}
        for i in range(n)
    ]
    rows += [
        {"name": "Broken", "colors": [0, "zzzzzz", 255, "000000"]},  # bad hex
        {"name": "One", "colors": [0, "ffffff"]},  # one stop is not a gradient
        {"colors": "nope"},
        "text",
    ]
    return rows


def hunt_item(code: str, likes: str = "1,234") -> dict[str, str]:
    return {"code": code, "likes": likes, "date": "2 hours"}


class FakeSources:
    """The two network sources, on loopback."""

    def __init__(self) -> None:
        self.wled_status = 200
        self.wled_body: Any = wled_file(90)
        self.hunt_status = 200
        self.hunt_items = 40
        self.hits = {"wled": 0, "hunt": 0}
        self.forms: list[dict[str, str]] = []
        self.agents: list[str] = []
        app = web.Application()
        app.router.add_get("/wled.json", self._wled)
        app.router.add_post("/feed.php", self._hunt)
        self.server = TestServer(app)

    async def _wled(self, request: web.Request) -> web.Response:
        self.hits["wled"] += 1
        self.agents.append(request.headers.get("User-Agent", ""))
        return web.json_response(self.wled_body, status=self.wled_status)

    async def _hunt(self, request: web.Request) -> web.Response:
        self.hits["hunt"] += 1
        self.forms.append(dict(await request.post()))
        step = int(self.forms[-1]["step"])
        items = [hunt_item(f"{step:02x}{i:02x}".ljust(6, "0") + "ffffff" + "000000" + "123456") for i in range(self.hunt_items)]
        items.append({"code": "short"})  # skipped
        return web.json_response(items, status=self.hunt_status)

    async def start(self) -> None:
        await self.server.start_server()

    def url(self, path: str) -> str:
        return str(self.server.make_url(path))


class SearchTest(LampTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.src = FakeSources()
        await self.src.start()
        self.addAsyncCleanup(self.src.server.close)
        await use_plain_session(self)
        self.manager = self.new_manager()

    def new_manager(self) -> PaletteManager:
        m = PaletteManager(self.hass)
        m.urls = {"wled": self.src.url("/wled.json"), "colorhunt": self.src.url("/feed.php")}
        m.colorhunt_gap = 0.0
        return m

    async def search(self, **kw: Any) -> dict[str, Any]:
        return await self.manager.async_search(**kw)

    async def test_wled_items_pages_sort_filter(self) -> None:
        res = await self.search(source="wled")
        self.assertEqual(len(res["items"]), 40)
        self.assertTrue(res["has_more"])
        first = res["items"][0]
        self.assertEqual(first["id"], "wled:pal-00")
        self.assertEqual(first["source"], "wled")
        self.assertEqual(first["colors"], ["#ff0000", "#00ff00", "#0000ff"])
        self.assertEqual(first["stops"], [{"pos": 0.0, "hex": "#ff0000"}, {"pos": 0.502, "hex": "#00ff00"}, {"pos": 1.0, "hex": "#0000ff"}])
        self.assertEqual(first["tags"], ["striped"])
        self.assertIn("cpt-city", first["attribution"])
        self.assertIn("Bob", first["attribution"])
        last = await self.search(source="wled", page=2)
        self.assertEqual((len(last["items"]), last["has_more"]), (10, False))  # 90 good rows, bad ones skipped
        self.assertEqual((await self.search(source="wled", page=9))["items"], [])
        pastel = await self.search(source="wled", tag="PASTEL", query="pal 1")
        self.assertTrue(pastel["items"] and all("pastel" in p["tags"] and "pal 1" in p["title"].lower() for p in pastel["items"]))
        by_author = await self.search(source="wled", sort="author")
        self.assertEqual(by_author["items"][0]["author"], "Ann")
        by_class = await self.search(source="wled", sort="class")
        self.assertEqual(by_class["items"][0]["tags"], ["pastel"])
        self.assertEqual(self.src.hits["wled"], 1)  # one download served all of that
        self.assertIn("librevee", self.src.agents[0])

    async def test_wled_cached_seven_days_in_storage(self) -> None:
        await self.search(source="wled")
        await self.hass.async_block_till_done()
        other = self.new_manager()  # a restart: the list comes from .storage
        await other.async_search(source="wled")
        self.assertEqual(self.src.hits["wled"], 1)
        other._wled["fetched"] = time.time() - 8 * 86400  # stale
        await other.async_search(source="wled")
        self.assertEqual(self.src.hits["wled"], 2)

    async def test_wled_file_bigger_than_one_network_buffer_is_read_whole(self) -> None:
        self.src.wled_body = wled_file(2500)  # ~330 kB: several buffers on loopback
        res = await self.search(source="wled", page=62)
        self.assertEqual(len(res["items"]), 20)  # 2500 good rows: page 62 is the last, rows 2480-2499

    async def test_wled_failure_keeps_old_list_or_reports(self) -> None:
        self.src.wled_status = 500
        with self.assertRaises(Exception) as ctx:
            await self.search(source="wled")
        self.assertEqual(ctx.exception.code, "source_unavailable")
        hits = self.src.hits["wled"]
        with self.assertRaises(Exception):
            await self.search(source="wled")
        self.assertEqual(self.src.hits["wled"], hits)  # not hammered after a failure
        self.src.wled_status, self.src.wled_body = 200, {"not": "a list"}
        self.manager._wled_failed = 0
        with self.assertRaises(Exception):
            await self.search(source="wled")
        self.src.wled_body = wled_file(3)
        self.manager._wled_failed = 0
        self.assertEqual(len((await self.search(source="wled"))["items"]), 3)
        self.src.wled_status = 503  # and later a failed refresh keeps serving the old list
        self.manager._wled["fetched"] = 0
        self.manager._wled_failed = 0
        self.assertEqual(len((await self.search(source="wled"))["items"]), 3)

    async def test_colorhunt_feed_cache_tags_and_experimental(self) -> None:
        res = await self.search(source="colorhunt", sort="popular_year", tag="neon", page=1)
        self.assertTrue(res["experimental"])
        self.assertTrue(res["has_more"])
        self.assertEqual(len(res["items"]), 40)  # the bad row is skipped
        item = res["items"][0]
        self.assertEqual(item["id"], "colorhunt:" + item["id"].split(":")[1])
        self.assertEqual(item["colors"], ["#010000", "#ffffff", "#000000", "#123456"])
        self.assertEqual((item["likes"], item["tags"], item["source"]), (1234, ["neon"], "colorhunt"))
        self.assertEqual(self.src.forms[-1], {"step": "1", "sort": "popular", "tags": "neon", "timeframe": "365"})
        await self.search(source="colorhunt", sort="popular_year", tag="neon", page=1)
        self.assertEqual(self.src.hits["hunt"], 1)  # an hour of cache
        await self.search(source="colorhunt", sort="new")
        self.assertEqual(self.src.forms[-1], {"step": "0", "sort": "new", "tags": "", "timeframe": "9999"})
        await self.search(source="colorhunt")  # default: popular, all time
        self.assertEqual(self.src.forms[-1]["timeframe"], "9999")
        self.src.hunt_items = 3
        self.assertFalse((await self.search(source="colorhunt", sort="popular_month"))["has_more"])
        with self.assertRaises(Exception) as ctx:  # no free text into the site's form
            await self.search(source="colorhunt", tag="x&sort=evil")
        self.assertEqual(ctx.exception.code, "invalid_format")
        self.assertEqual((await self.search(source="colorhunt", page=99))["items"], [])  # page cap

    async def test_colorhunt_is_rate_limited_and_fails_quietly(self) -> None:
        self.manager.colorhunt_gap = 0.25
        start = time.monotonic()
        await asyncio.gather(*(self.search(source="colorhunt", page=p) for p in range(3)))
        self.assertGreaterEqual(time.monotonic() - start, 0.45)  # one request at a time, a gap between
        self.manager.colorhunt_gap = 0
        self.src.hunt_status = 500
        with self.assertRaises(Exception) as ctx:
            await self.search(source="colorhunt", sort="new")
        self.assertEqual(ctx.exception.code, "source_unavailable")
        key = ("popular", "", 0)  # an expired answer still beats an error
        old_at, items = self.manager._hunt[key]
        self.manager._hunt[key] = (old_at - 7200, items)
        self.assertEqual((await self.search(source="colorhunt"))["items"], items)

    async def test_lifx_is_bundled_and_credited(self) -> None:
        res = await self.search(source="lifx", sort="name")
        self.assertEqual(len(res["items"]), 24)
        self.assertFalse(res["has_more"])
        self.assertEqual(res["items"][0]["title"], "Autumn")
        self.assertEqual(res["items"][0]["colors"][0], "#804200")
        self.assertIn("MIT", res["items"][0]["attribution"])
        featured = await self.search(source="lifx", sort="featured", query="holly")
        self.assertEqual([i["title"] for i in featured["items"]], ["Holly"])
        self.assertEqual(self.src.hits, {"wled": 0, "hunt": 0})  # offline

    async def test_unknown_source_and_sort(self) -> None:
        for kw in ({"source": "nope"}, {"source": "lifx", "sort": "popular"}, {"source": "wled", "sort": "new"}):
            with self.assertRaises(Exception) as ctx:
                await self.search(**kw)
            self.assertEqual(ctx.exception.code, "invalid_format")


class LayoutTest(LampTestCase):
    def stops(self, *colors, gradient=False):
        return layout.parse_stops(None, [{"pos": i / (len(colors) - 1), "hex": pal.to_hex(c)} for i, c in enumerate(colors)]) if gradient else layout.parse_stops([pal.to_hex(c) for c in colors], None)

    def test_parse_stops(self) -> None:
        stops, gradient = layout.parse_stops(["#f00", "nope", "#00f"], None)
        self.assertEqual((stops, gradient), ([(0.0, RED), (1.0, BLUE)], False))
        stops, gradient = layout.parse_stops(None, [{"pos": 1, "hex": "#00f"}, {"pos": 0, "hex": "#f00"}, {"pos": 0.5, "hex": "?"}])
        self.assertEqual((stops, gradient), ([(0.0, RED), (1.0, BLUE)], True))
        for bad in (([], None), (["x"], None), (None, [{"pos": 0, "hex": "#fff"}])):
            with self.assertRaises(ValueError):
                layout.parse_stops(*bad)

    def test_bands_for_few_swatches_smooth_for_many(self) -> None:
        four, _ = self.stops(RED, GREEN, BLUE, (255, 255, 0)), None
        bands = layout.segment_colors(four[0], 8, gradient=False, ring=False)
        self.assertEqual(bands, [RED, RED, GREEN, GREEN, BLUE, BLUE, (255, 255, 0), (255, 255, 0)])
        five = self.stops(RED, GREEN, BLUE, (255, 255, 0), (255, 0, 255))[0]
        smooth = layout.segment_colors(five, 8, gradient=False, ring=False)
        self.assertEqual((smooth[0], smooth[-1]), (RED, (255, 0, 255)))
        self.assertEqual(len(set(smooth)), 8)
        forced = layout.segment_colors(five, 8, gradient=False, ring=False, layout="bands")
        self.assertEqual(forced[0], forced[1])

    def test_streamed_bands_match_the_static_ones(self) -> None:
        stops = self.stops(RED, GREEN, BLUE, (255, 255, 0))[0]
        for kw in ({}, {"mirror": True}, {"rotate": 2}, {"reverse": True}):
            spec = layout.palette_to_stream_spec(stops, gradient=False, **kw)
            want = layout.segment_colors(stops, 8, gradient=False, ring=False, **kw)
            self.assertEqual(still_colors(spec, 8), want, kw)

    def test_ring_has_no_seam(self) -> None:
        stops = self.stops(RED, BLUE, gradient=True)[0]
        bar = layout.segment_colors(stops, 8, gradient=True, ring=False)
        ring = layout.segment_colors(stops, 8, gradient=True, ring=True)
        self.assertEqual((bar[0], bar[-1]), (RED, BLUE))  # a bar ends where it ends
        self.assertEqual(ring[0], RED)
        self.assertLess(pal.distance(ring[0], ring[-1]), 0.25)  # the ring comes back towards its start
        looped = self.stops(RED, BLUE, RED, gradient=True)[0]
        loop = layout.segment_colors(looped, 8, gradient=True, ring=True)
        self.assertLess(pal.distance(loop[-1], loop[0]), pal.distance(loop[0], loop[4]))

    def test_reverse_mirror_rotate_boost_floor(self) -> None:
        stops = self.stops(RED, GREEN, BLUE, (255, 255, 0))[0]
        base = layout.segment_colors(stops, 8, gradient=False, ring=False)
        self.assertEqual(layout.segment_colors(stops, 8, gradient=False, ring=False, reverse=True), base[::-1])
        self.assertEqual(layout.segment_colors(stops, 8, gradient=False, ring=False, rotate=2), base[-2:] + base[:-2])
        mirrored = layout.segment_colors(stops, 7, gradient=False, ring=False, mirror=True)
        self.assertEqual(mirrored, mirrored[::-1])
        dull = self.stops((120, 100, 110), (110, 120, 100))[0]
        plain = layout.segment_colors(dull, 4, gradient=False, ring=False)
        boosted = layout.segment_colors(dull, 4, gradient=False, ring=False, boost_saturation=True)
        self.assertGreater(pal.to_lch(boosted[0])[1], pal.to_lch(plain[0])[1])
        near_black = layout.floor((2, 0, 1))
        self.assertEqual(max(near_black), layout.FLOOR)
        self.assertEqual(near_black[0] / near_black[2], 2.0)  # the hue is kept
        self.assertEqual(layout.floor((0, 0, 0)), (8, 8, 8))


class ApplyTest(PlatformTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.hass.data[DATA_KEY] = PaletteManager(self.hass)
        self.hass.data[AI_KEY] = AiManager(self.hass)

    async def ws(self, handler, **msg: Any) -> MagicMock:
        msg = handler._ws_schema({"id": 1, **msg})
        conn = MagicMock()
        handler(self.hass, conn, msg)
        for _ in range(300):  # the handler runs as a background task
            if conn.send_result.called or conn.send_error.called:
                break
            await asyncio.sleep(0.01)
        return conn

    async def lamp(self, sku: str, **kw: Any):
        lamp, fake = await self.make(sku, **kw)
        await self.load_platforms(lamp, self.add_entry("librevee", unique_id=ID))
        return lamp, fake

    async def test_h6072_gets_eight_segments_and_brightness_is_kept(self) -> None:
        lamp, fake = await self.lamp("H6072")
        brightness = lamp.state.brightness
        conn = await self.ws(ws_apply, **{"type": "librevee/palettes/apply", "entity_id": "light.test_lamp",
                                          "stops": [{"pos": 0, "hex": "#ff0000"}, {"pos": 1, "hex": "#0000ff"}]})
        result = conn.send_result.call_args.args[1]
        colors = result["preview"]["body"]["colors"]
        self.assertEqual((len(colors), colors[0], colors[-1]), (8, [255, 0, 0], [0, 0, 255]))
        self.assertEqual(set(result["preview"]), {"body"})
        self.assertTrue(result["undo_token"])
        from .fake_lamp import until
        self.assertTrue(await until(lambda: len(fake.frames()) >= 8))
        self.assertEqual(lamp.state.brightness, brightness)
        self.assertEqual(lamp.state.power, True)
        self.assertEqual(lamp.state.active, None)
        seg = self.hass.states.get("light.test_lamp").attributes["segment_colors"]
        self.assertEqual((seg[0], seg[7]), ([255, 0, 0], [0, 0, 255]))

    async def test_h60b0_ring_ripple_and_two_of_three(self) -> None:
        lamp, fake = await self.lamp("H60B0")
        conn = await self.ws(ws_apply, **{"type": "librevee/palettes/apply", "entity_id": "light.test_lamp_side",
                                          "colors": ["#ff3000", "#ffd9a0", "#1030ff"]})
        result = conn.send_result.call_args.args[1]
        preview = result["preview"]
        self.assertEqual(len(preview["body"]["colors"]), 8)
        self.assertEqual(preview["projector"]["on"], True)
        self.assertEqual(preview["projector"]["color"], [16, 48, 255])  # the most colourful swatch
        self.assertEqual(preview["base"]["on"], False)
        self.assertIn("two of three", result["report"]["approximated"][0])
        from .fake_lamp import until
        self.assertTrue(await until(lambda: lamp.zone_is_on("side") and lamp.zone_is_on("ripple")))
        self.assertFalse(lamp.zone_is_on("bottom"))
        self.assertTrue(await until(lambda: fr.ripple_speed(30) in fake.frames()))
        self.assertEqual(self.hass.states.get("light.test_lamp_side").attributes["segment_colors"][0], [255, 48, 0])

    async def test_grey_palette_uses_the_bottom_white(self) -> None:
        lamp, fake = await self.lamp("H60B0")
        conn = await self.ws(ws_apply, **{"type": "librevee/palettes/apply", "entity_id": "light.test_lamp",
                                          "colors": ["#fff1e4", "#d0d0d0"]})
        preview = conn.send_result.call_args.args[1]["preview"]
        self.assertEqual((preview["projector"]["on"], preview["base"]["on"]), (False, True))
        self.assertTrue(2700 <= preview["base"]["kelvin"] <= 6500)
        from .fake_lamp import until
        self.assertTrue(await until(lambda: lamp.zone_is_on("bottom")))
        self.assertFalse(lamp.zone_is_on("ripple"))

    async def test_undo_restores_the_look(self) -> None:
        lamp, fake = await self.lamp("H6072")
        await lamp.async_set_segments([0, 1], rgb=(0, 255, 0))
        before = lamp.snapshot_frames()
        conn = await self.ws(ws_apply, **{"type": "librevee/palettes/apply", "entity_id": "light.test_lamp",
                                          "colors": ["#ff0000", "#0000ff"]})
        token = conn.send_result.call_args.args[1]["undo_token"]
        await self.hass.async_block_till_done()
        self.assertNotEqual(lamp.snapshot_frames(), before)
        await self.hass.data[AI_KEY].async_revert(token)
        self.assertEqual(lamp.snapshot_frames(), before)

    async def test_errors_and_schema(self) -> None:
        lamp, _ = await self.lamp("H6072")
        conn = await self.ws(ws_apply, **{"type": "librevee/palettes/apply", "entity_id": "light.nothing", "colors": ["#fff"]})
        self.assertEqual(conn.send_error.call_args.args[1], "not_found")
        conn = await self.ws(ws_apply, **{"type": "librevee/palettes/apply", "entity_id": "light.test_lamp", "colors": ["zz", "yy"]})
        self.assertEqual(conn.send_error.call_args.args[1], "invalid_format")
        import voluptuous as vol
        for bad in (
            {"entity_id": "light.test_lamp"},  # no palette
            {"entity_id": "light.test_lamp", "colors": ["#fff"], "stops": [{"pos": 0, "hex": "#fff"}, {"pos": 1, "hex": "#000"}]},
            {"entity_id": "light.test_lamp", "colors": ["#fff"], "motion": "ripple"},  # not a body motion
            {"entity_id": "light.test_lamp", "stops": [{"pos": 3, "hex": "#fff"}, {"pos": 1, "hex": "#000"}]},
        ):
            with self.assertRaises(vol.Invalid):
                ws_apply._ws_schema({"id": 1, "type": "librevee/palettes/apply", **bad})
        with patch.object(type(lamp), "connected", new_callable=PropertyMock, return_value=False):
            conn = await self.ws(ws_apply, **{"type": "librevee/palettes/apply", "entity_id": "light.test_lamp", "colors": ["#fff"]})
        self.assertEqual(conn.send_error.call_args.args[1], "lamp_unavailable")

    async def test_search_over_ws(self) -> None:
        conn = await self.ws(ws_search, **{"type": "librevee/palettes/search", "source": "lifx", "query": "holly"})
        result = conn.send_result.call_args.args[1]
        self.assertEqual([i["title"] for i in result["items"]], ["Holly"])
        self.assertFalse(result["has_more"])
        conn = await self.ws(ws_search, **{"type": "librevee/palettes/search", "source": "lifx", "sort": "popular"})
        self.assertEqual(conn.send_error.call_args.args[1], "invalid_format")
        self.assertEqual(sources.COLORHUNT_URL.split("/")[2], "colorhunt.co")  # the real addresses stay https
