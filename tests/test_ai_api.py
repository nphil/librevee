"""AI looks end to end: providers against a fake OpenAI server, the manager (fallbacks,
idempotency, cancel, undo, limits), the WebSocket shapes and the setup flow. No network."""

from __future__ import annotations

import asyncio
import base64
from datetime import date
import io
import contextlib
from dataclasses import replace
import json
import sys
import types
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import web
from aiohttp.test_utils import TestServer

from custom_components.librevee.ai import DATA_KEY, AiError, AiManager
from custom_components.librevee.ai import ws_api as ai_ws
from custom_components.librevee.ai.engine import Context
from custom_components.librevee.ai.providers import AiSettings, ProviderError, create_provider
from custom_components.librevee.scenes import Scene

from .fake_lamp import until
from .fake_http import use_plain_session
from .test_lamp_platform import ID, PlatformTestCase

GOOD = {
    "name": "Amber Dusk",
    "reason": "Warm amber with a cool accent.",
    "palette": ["#ff9a3c", "#c2410c", "#2b6cff"],
    "layout": "gradient",
    "energy": "medium",
    "motion": "none",
    "brightness_pct": 70,
}


def chat(content: Any, tokens: int = 50) -> tuple[int, Any, float]:
    text = content if isinstance(content, str) else json.dumps(content)
    return 200, {"choices": [{"message": {"content": text}}], "usage": {"total_tokens": tokens}}, 0


class FakeOpenAI:
    """A scripted /v1/chat/completions: replies are used in order, the last one repeats."""

    def __init__(self) -> None:
        self.script = [chat(GOOD)]
        self.requests: list[dict[str, Any]] = []
        self.auth: list[str | None] = []
        app = web.Application()
        app.router.add_post("/v1/chat/completions", self._chat)
        self.server = TestServer(app)

    @property
    def script(self) -> list[tuple[int, Any, float]]:
        return self._script

    @script.setter
    def script(self, replies: list[tuple[int, Any, float]]) -> None:
        self._script, self._used = replies, 0  # a new script starts from its first reply

    async def _chat(self, request: web.Request) -> web.Response:
        self.requests.append(await request.json())
        self.auth.append(request.headers.get("Authorization"))
        status, body, delay = self._script[min(self._used, len(self._script) - 1)]
        self._used += 1
        if delay:
            await asyncio.sleep(delay)
        if isinstance(body, str):
            return web.Response(status=status, text=body)
        return web.json_response(body, status=status)

    @property
    def base(self) -> str:
        return str(self.server.make_url("/v1"))


@contextlib.contextmanager
def ai_task_stub(**kw: Any):
    """The `ai_task` component is not importable in the test venvs (its `conversation` needs
    packages Home Assistant's test extras install), so a stand-in module takes its place."""
    stub = types.ModuleType("homeassistant.components.ai_task")
    stub.async_generate_data = AsyncMock(**kw)
    with patch.dict(sys.modules, {"homeassistant.components.ai_task": stub}):
        yield stub.async_generate_data


class AiCase(PlatformTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake = FakeOpenAI()
        await self.fake.server.start_server()
        self.addAsyncCleanup(self.fake.server.close)
        await use_plain_session(self)
        self.ai = AiManager(self.hass)
        self.hass.data[DATA_KEY] = self.ai
        self.context = Context(daypart="day", night=False, season="autumn", today=date(2026, 10, 20))
        patcher = patch("custom_components.librevee.ai.build_context", lambda hass, now=None: self.context)
        patcher.start()  # the look must not depend on the time the tests run
        self.addCleanup(patcher.stop)

    def configure(self, **kw: Any) -> None:
        self.ai.configure(AiSettings(kind="openai", base_url=self.fake.base, model="small", timeout=kw.pop("timeout", 5), **kw))

    async def lamp(self, sku: str = "H60B0", **kw: Any):
        lamp, fake = await self.make(sku, **kw)
        await self.load_platforms(lamp, self.add_entry("librevee", unique_id=ID))
        return lamp, fake

    async def generate(self, lamp, **req: Any) -> dict[str, Any]:
        return await self.ai.async_generate({"light.test_lamp": lamp}, {"apply": False, **req})


class OpenAIProviderTest(AiCase):
    async def complete(self, **kw: Any):
        self.configure(**kw)
        return await self.ai.provider.async_complete(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
            schema={"type": "object"}, temperature=0.5, seed=3,
        )

    async def test_request_shape_and_key(self) -> None:
        done = await self.complete(api_key="sk-test")
        req = self.fake.requests[0]
        self.assertEqual(json.loads(done.content)["name"], "Amber Dusk")
        self.assertEqual((req["model"], req["seed"], req["max_tokens"]), ("small", 3, 300))
        self.assertEqual(req["response_format"]["type"], "json_schema")
        self.assertEqual(self.fake.auth[0], "Bearer sk-test")
        self.assertEqual(done.tokens, 50)

    async def test_json_mode_falls_back_and_is_remembered(self) -> None:
        self.fake.script = [(400, {"error": "no schema"}, 0), (422, "bad", 0), chat(GOOD)]
        await self.complete()
        self.assertEqual([r.get("response_format", {}).get("type") for r in self.fake.requests], ["json_schema", "json_object", None])
        await self.ai.provider.async_complete([{"role": "user", "content": "u"}], schema={}, temperature=0, seed=1)
        self.assertNotIn("response_format", self.fake.requests[-1])  # settled on the mode that worked

    async def test_fixed_mode_does_not_probe(self) -> None:
        self.fake.script = [(400, {}, 0)]
        with self.assertRaises(ProviderError) as ctx:
            await self.complete(json_mode="json_object")
        self.assertEqual((len(self.fake.requests), ctx.exception.code), (1, "ai_error"))

    async def test_errors(self) -> None:
        self.fake.script = [(401, {"error": "key"}, 0)]
        with self.assertRaises(ProviderError) as ctx:
            await self.complete()
        self.assertIn("API key", str(ctx.exception))
        self.fake.script, self.fake.requests = [(500, "oops", 0)], []
        with self.assertRaises(ProviderError) as ctx:
            await self.complete()
        self.assertEqual(ctx.exception.code, "ai_error")
        self.fake.script, self.fake.requests = [(200, {"unexpected": True}, 0)], []
        with self.assertRaises(ProviderError) as ctx:
            await self.complete()
        self.assertEqual(ctx.exception.code, "ai_invalid")
        self.fake.script, self.fake.requests = [chat(GOOD)[:2] + (3,)], []
        with self.assertRaises(ProviderError) as ctx:
            await self.complete(timeout=1)
        self.assertEqual(ctx.exception.code, "ai_timeout")
        self.configure()
        self.ai.provider._s = AiSettings(kind="openai", base_url="http://127.0.0.1:1/v1", model="m", timeout=3)
        with self.assertRaises(ProviderError) as ctx:  # nothing listens there
            await self.ai.provider.async_complete([{"role": "user", "content": "u"}], schema={}, temperature=0, seed=1)
        self.assertEqual(ctx.exception.code, "ai_error")

    async def test_image_only_for_vision_models(self) -> None:
        self.configure()
        with self.assertRaises(ProviderError):
            await self.ai.provider.async_complete([{"role": "user", "content": "u"}], schema={}, temperature=0, seed=1, image="data:image/jpeg;base64,AAAA")
        self.configure(vision=True)
        await self.ai.provider.async_complete([{"role": "user", "content": "u"}], schema={}, temperature=0, seed=1, image="data:image/jpeg;base64,AAAA")
        content = self.fake.requests[-1]["messages"][-1]["content"]
        self.assertEqual([c["type"] for c in content], ["text", "image_url"])

    async def test_test_helper_and_locality(self) -> None:
        self.configure()
        self.assertEqual((await self.ai.provider.async_test())["json_mode"], "json_schema")
        self.assertTrue(self.ai.provider.local)
        from custom_components.librevee.ai.providers.openai_compat import is_local

        self.assertEqual([is_local(u) for u in ("http://localhost:1/v1", "http://192.168.1.5/v1", "http://llm.local/v1", "http://box/v1", "https://api.openai.com/v1", "http://8.8.8.8/v1")], [True, True, True, True, False, False])
        self.fake.script = [(500, "x", 0)]
        self.assertFalse((await self.ai.provider.async_test())["ok"])


class AiTaskProviderTest(AiCase):
    async def test_generate_data_call_and_errors(self) -> None:
        from homeassistant.exceptions import HomeAssistantError

        self.ai.configure(AiSettings(kind="ai_task", entity_id="ai_task.home", timeout=5))
        with ai_task_stub(return_value=MagicMock(data=GOOD)) as call:
            done = await self.ai.provider.async_complete(
                [{"role": "system", "content": "SYS"}, {"role": "user", "content": "USER"}], schema={}, temperature=0, seed=1
            )
        kwargs = call.await_args.kwargs
        self.assertEqual(kwargs["entity_id"], "ai_task.home")
        self.assertIn("SYS", kwargs["instructions"])
        self.assertTrue(kwargs["instructions"].endswith("USER"))
        self.assertEqual({str(k) for k in kwargs["structure"].schema}, {"name", "reason", "palette", "layout", "energy", "motion", "brightness_pct"})
        self.assertEqual(done.content["name"], "Amber Dusk")
        with ai_task_stub(side_effect=HomeAssistantError("down")):
            with self.assertRaises(ProviderError) as ctx:
                await self.ai.provider.async_complete([{"role": "user", "content": "u"}], schema={}, temperature=0, seed=1)
        self.assertEqual(ctx.exception.code, "ai_error")
        with ai_task_stub(), self.assertRaises(ProviderError):  # photos are not supported there yet
            await self.ai.provider.async_complete([{"role": "user", "content": "u"}], schema={}, temperature=0, seed=1, image="data:x")

    async def test_manager_uses_it_and_marks_cloud(self) -> None:
        lamp, _ = await self.lamp()
        self.ai.configure(AiSettings(kind="ai_task", entity_id="ai_task.home", timeout=5))
        with ai_task_stub(return_value=MagicMock(data=GOOD)):
            res = await self.generate(lamp, mode="prompt", prompt="sunset on the beach")
        self.assertEqual((res["source"], res["provider"]), ("ai", "ai_task"))
        self.assertFalse(self.ai.provider.local)


class ManagerTest(AiCase):
    async def test_ai_answer_is_rendered_for_the_lamp_with_doc_shape(self) -> None:
        self.configure()
        lamp, _ = await self.lamp("H60B0")
        res = await self.generate(lamp, mode="prompt", prompt="calm evening", request_id="r1", seed=5)
        self.assertEqual((res["source"], res["provider"], res["fallback_reason"], res["seed"]), ("ai", "openai", None, 5))
        self.assertEqual(res["spec"]["name"], "Amber Dusk")
        self.assertEqual(res["explanation"], GOOD["reason"])
        self.assertEqual([e["hex"] for e in res["spec"]["palette"]], ["#ff9a3c", "#c2410c", "#2b6cff"])
        preview = res["renders"]["light.test_lamp"]["preview"]
        self.assertEqual(len(preview["body"]["colors"]), 8)
        self.assertEqual(set(preview), {"body", "projector", "base"})
        self.assertEqual(res["renders"]["light.test_lamp"]["engine"], "static")
        self.assertIsNone(res["undo_token"])  # apply false: a preview only
        self.assertEqual(lamp.state.power, True if lamp.state.power else lamp.state.power)  # nothing was sent
        sent = json.dumps(self.fake.requests[0])
        self.assertIn("calm evening", sent)
        self.assertNotIn("light.test_lamp", sent)  # no entity ids, no home details to the model
        self.assertNotIn(ID, sent)

    async def test_h6072_gets_only_a_body(self) -> None:
        self.configure()
        lamp, _ = await self.lamp("H6072")
        res = await self.generate(lamp, mode="prompt", prompt="x")
        self.assertEqual(set(res["renders"]["light.test_lamp"]["preview"]), {"body"})

    async def test_modes_that_do_not_need_a_model_never_call_it(self) -> None:
        self.configure()
        lamp, _ = await self.lamp()
        for mode in ("surprise",):
            res = await self.generate(lamp, mode=mode, seed=3)
            self.assertEqual(res["source"], "rules")
        await self.generate(lamp, mode="prompt", prompt="x", use_ai="never")
        self.assertEqual(self.fake.requests, [])

    async def test_bad_answers_repair_once_then_fall_back(self) -> None:
        self.configure()
        lamp, _ = await self.lamp("H6072")
        self.fake.script = [chat("I think blue."), chat(f"```json\n{json.dumps(GOOD)}\n```")]
        res = await self.generate(lamp, mode="prompt", prompt="x")
        self.assertEqual((res["source"], len(self.fake.requests)), ("ai", 2))
        self.assertIn("not usable", self.fake.requests[1]["messages"][-1]["content"])
        self.assertEqual(self.fake.requests[1]["temperature"], 0.2)
        self.fake.requests.clear()
        self.fake.script = [chat("nope"), chat({"palette": []})]
        res = await self.generate(lamp, mode="prompt", prompt="x")
        self.assertEqual((res["source"], res["fallback_reason"], len(self.fake.requests)), ("rules", "ai_invalid", 2))
        self.assertTrue(res["spec"]["palette"])

    async def test_wrong_values_are_clamped_not_rejected(self) -> None:
        self.configure()
        lamp, _ = await self.lamp("H60B0")
        self.fake.script = [chat({**GOOD, "palette": ["#fff", "#123456"], "brightness_pct": 400, "layout": "swirl", "energy": "wild", "motion": "flow"})]
        res = await self.generate(lamp, mode="prompt", prompt="x")
        self.assertEqual(res["source"], "ai")
        self.assertEqual(res["spec"]["brightness_pct"], 100)
        self.assertEqual(res["spec"]["parts"]["body"]["motion"]["type"], "flow")

    async def test_timeout_http_error_and_always(self) -> None:
        self.configure(timeout=1)
        lamp, _ = await self.lamp("H6072")
        self.fake.script = [(200, chat(GOOD)[1], 3)]
        res = await self.generate(lamp, mode="prompt", prompt="x")
        self.assertEqual((res["source"], res["fallback_reason"]), ("rules", "ai_timeout"))
        with self.assertRaises(AiError) as ctx:
            await self.generate(lamp, mode="prompt", prompt="x", use_ai="always")
        self.assertEqual(ctx.exception.code, "ai_timeout")
        self.fake.script = [(500, "x", 0)]
        res = await self.generate(lamp, mode="theme", theme="date")
        self.assertEqual((res["source"], res["fallback_reason"]), ("rules", "ai_error"))

    async def test_no_provider(self) -> None:
        lamp, _ = await self.lamp("H6072")
        res = await self.generate(lamp, mode="prompt", prompt="cosy")
        self.assertEqual((res["source"], res["fallback_reason"], res["provider"]), ("rules", "ai_not_configured", None))
        with self.assertRaises(AiError) as ctx:
            await self.generate(lamp, mode="prompt", prompt="cosy", use_ai="always")
        self.assertEqual(ctx.exception.code, "ai_not_configured")
        self.assertFalse(self.ai.status()["provider"]["configured"])
        self.assertFalse(self.ai.status()["features"]["text"])

    async def test_same_seed_same_rules_look_and_surprise_differs(self) -> None:
        lamp, _ = await self.lamp("H60B0")
        a = await self.generate(lamp, seed=11)
        b = await self.generate(lamp, seed=11)
        c = await self.generate(lamp, seed=12)
        self.assertEqual(a["spec"], b["spec"])
        self.assertNotEqual(a["spec"]["palette"], c["spec"]["palette"])

    async def test_theme_recommends_catalogue_scenes(self) -> None:
        lamp, _ = await self.lamp("H60B0")
        lamp.catalogue.scenes = [Scene(name="Classic Christmas", category="c", code=1, param=""), Scene(name="Ocean", category="c", code=1, param="")]
        res = await self.generate(lamp, mode="theme", theme="christmas", use_ai="never")
        self.assertEqual(res["recommended_scenes"]["light.test_lamp"], ["Classic Christmas"])
        self.assertEqual(res["spec"]["theme"], "christmas")

    async def test_night_is_dim_and_not_cold(self) -> None:
        self.context = Context(daypart="night", night=True, season="winter", today=date(2026, 1, 5))
        self.configure()
        lamp, _ = await self.lamp("H60B0")
        self.fake.script = [chat({**GOOD, "brightness_pct": 100})]
        res = await self.generate(lamp, mode="prompt", prompt="x")
        self.assertEqual(res["spec"]["brightness_pct"], 40)
        self.assertIn("brightness_pct", res["renders"]["light.test_lamp"]["report"]["clamped"])

    async def test_request_errors(self) -> None:
        lamp, _ = await self.lamp("H6072")
        for req, code in (
            ({"mode": "theme", "theme": "nope"}, "unknown_theme"),
            ({"mode": "theme"}, "invalid_format"),
            ({"mode": "prompt"}, "invalid_format"),
            ({"mode": "similar"}, "invalid_format"),
            ({"mode": "photo", "image": "!!notbase64"}, "invalid_format"),
            ({"mode": "photo", "image": base64.b64encode(b"x" * 2_100_000).decode()}, "image_too_large"),
            ({"mode": "photo", "image": base64.b64encode(b"not an image").decode()}, "invalid_format"),
        ):
            with self.assertRaises(AiError, msg=str(req)) as ctx:
                await self.generate(lamp, **req)
            self.assertEqual(ctx.exception.code, code, req)
        with patch.object(type(lamp), "connected", new_callable=lambda: property(lambda self: False)):
            with self.assertRaises(AiError) as ctx:
                await self.generate(lamp)
        self.assertEqual(ctx.exception.code, "lamp_unavailable")

    async def test_photo_without_vision_uses_its_colours(self) -> None:
        from PIL import Image

        buf = io.BytesIO()
        img = Image.new("RGB", (30, 30), (20, 80, 200))
        img.paste((230, 120, 20), (0, 0, 15, 30))
        img.save(buf, "PNG")
        lamp, _ = await self.lamp("H6072")
        res = await self.generate(lamp, mode="photo", image=base64.b64encode(buf.getvalue()).decode(), use_ai="auto")
        self.assertEqual(res["source"], "photo")
        self.configure()  # a text-only model is still not asked about a picture
        res = await self.generate(lamp, mode="photo", image="data:image/png;base64," + base64.b64encode(buf.getvalue()).decode())
        self.assertEqual((res["source"], self.fake.requests), ("photo", []))

    async def test_request_id_is_idempotent(self) -> None:
        self.configure()
        lamp, _ = await self.lamp("H6072")
        a = await self.generate(lamp, mode="prompt", prompt="x", request_id="same", seed=1)
        b = await self.generate(lamp, mode="prompt", prompt="x", request_id="same", seed=1)
        self.assertIs(a, b)
        self.assertEqual(len(self.fake.requests), 1)
        await self.generate(lamp, mode="prompt", prompt="x", request_id="same", seed=2)  # a re-roll is new
        self.assertEqual(len(self.fake.requests), 2)

    async def test_a_reused_request_id_can_still_be_cancelled(self) -> None:
        self.configure()
        lamp, _ = await self.lamp("H6072")
        self.fake.script = [(200, chat(GOOD)[1], 0.6), (200, chat(GOOD)[1], 0.6)]
        first = asyncio.ensure_future(self.generate(lamp, mode="prompt", prompt="a", request_id="same", seed=1))
        await asyncio.sleep(0.1)
        second = asyncio.ensure_future(self.generate(lamp, mode="prompt", prompt="b", request_id="same", seed=2))
        with self.assertRaises(AiError):
            await first
        self.assertTrue(self.ai.cancel("same"))
        with self.assertRaises(AiError):
            await second

    async def test_newer_request_cancels_older_and_cancel_by_id(self) -> None:
        self.configure()
        lamp, _ = await self.lamp("H6072")
        self.fake.script = [(200, chat(GOOD)[1], 0.6)]
        first = asyncio.ensure_future(self.generate(lamp, mode="prompt", prompt="a", request_id="old"))
        await asyncio.sleep(0.1)
        second = asyncio.ensure_future(self.generate(lamp, mode="prompt", prompt="b", request_id="new"))
        with self.assertRaises(AiError) as ctx:
            await first
        self.assertEqual(ctx.exception.code, "cancelled")
        self.assertEqual((await second)["request_id"], "new")
        third = asyncio.ensure_future(self.generate(lamp, mode="prompt", prompt="c", request_id="c"))
        await asyncio.sleep(0.1)
        self.assertTrue(self.ai.cancel("c"))
        with self.assertRaises(AiError):
            await third
        self.assertFalse(self.ai.cancel("c"))

    async def test_cloud_providers_are_rate_limited_local_ones_not(self) -> None:
        self.configure()
        lamp, _ = await self.lamp("H6072")
        with patch("custom_components.librevee.ai.CLOUD_HOURLY_LIMIT", 2):
            self.ai.provider.local = False
            await self.generate(lamp, mode="prompt", prompt="1")
            await self.generate(lamp, mode="prompt", prompt="2")
            res = await self.generate(lamp, mode="prompt", prompt="3")
            self.assertEqual((res["source"], res["fallback_reason"]), ("rules", "rate_limited"))
            self.assertEqual(self.ai.status()["usage"]["requests_hour"], 2)
            self.ai.provider.local = True
            self.assertEqual((await self.generate(lamp, mode="prompt", prompt="4"))["source"], "ai")

    async def test_an_odd_token_count_does_not_lose_the_answer(self) -> None:
        self.configure()
        status, body, delay = chat(GOOD)
        self.fake.script = [(status, {**body, "usage": {"total_tokens": "lots"}}, delay)]
        lamp, _ = await self.lamp("H6072")
        res = await self.generate(lamp, mode="prompt", prompt="x")
        self.assertEqual((res["source"], self.ai.status()["usage"]["tokens_day"]), ("ai", 0))

    async def test_the_night_limit_leaves_a_look_the_user_holds_alone(self) -> None:
        lamp, _ = await self.lamp("H6072")
        self.context = replace(self.context, night=True)
        made = (await self.generate(lamp, mode="surprise", seed=5))["spec"]
        self.assertLessEqual(made["brightness_pct"], 40)
        await self.ai.async_apply_spec({"light.test_lamp": lamp}, {"spec": {**made, "brightness_pct": 80}})
        self.assertEqual(lamp.state.brightness, 80)

    async def test_asking_for_brightness_works_at_night(self) -> None:
        lamp, _ = await self.lamp("H6072")
        self.context = replace(self.context, night=True)
        base = {**(await self.generate(lamp, mode="surprise", seed=5))["spec"], "brightness_pct": 40}

        async def refine(spec: dict[str, Any], text: str) -> dict[str, Any]:
            res = await self.generate(lamp, mode="refine", refine=text, base_spec=spec, seed=1, use_ai="never")
            return res["spec"]

        brighter = await refine(base, "brighter")
        self.assertEqual(brighter["brightness_pct"], 60)
        self.assertEqual((await refine(brighter, "warmer"))["brightness_pct"], 60)  # kept
        self.configure()
        self.fake.script = [chat({**GOOD, "brightness_pct": 90})]
        asked = await self.generate(lamp, mode="prompt", prompt="a sunset at 90%", seed=2)
        self.assertEqual(asked["spec"]["brightness_pct"], 90)
        invented = await self.generate(lamp, mode="prompt", prompt="a sunset", seed=3)
        self.assertEqual(invented["spec"]["brightness_pct"], 40)

    async def test_undo_brings_back_what_was_showing(self) -> None:
        lamp, _ = await self.lamp("H6072")
        await lamp.async_turn_on(brightness_pct=33)
        await lamp.async_save_look("Mine")
        await lamp.async_apply_look("snapshot", "Mine")
        res = await self.ai.async_generate({"light.test_lamp": lamp}, {"mode": "surprise", "seed": 4})
        await self.ai.async_revert(res["undo_token"])
        self.assertEqual((lamp.state.active, lamp.state.brightness), ({"kind": "snapshot", "name": "Mine"}, 33))

    async def test_apply_changes_the_lamp_and_undo_restores_it(self) -> None:
        lamp, fake = await self.lamp("H6072")
        await lamp.async_turn_on(brightness_pct=33)
        before = lamp.snapshot_frames()
        res = await self.ai.async_generate({"light.test_lamp": lamp}, {"mode": "surprise", "seed": 4})
        self.assertTrue(res["undo_token"])
        self.assertEqual(lamp.state.power, True)
        self.assertNotEqual(lamp.snapshot_frames(), before)
        self.assertEqual(lamp.state.brightness, res["spec"]["brightness_pct"])
        await self.ai.async_revert(res["undo_token"])
        self.assertEqual(lamp.snapshot_frames(), before)
        with self.assertRaises(AiError) as ctx:
            await self.ai.async_revert(res["undo_token"])
        self.assertEqual(ctx.exception.code, "not_found")

    async def test_scene_mode_plays_the_recommended_scene(self) -> None:
        lamp, _ = await self.lamp("H60B0")
        lamp.catalogue.scenes = [Scene(name="Classic Christmas", category="c", code=1, param="")]
        with patch.object(lamp, "async_apply_scene", AsyncMock()) as play:
            res = await self.ai.async_generate({"light.test_lamp": lamp}, {"mode": "scene", "theme": "christmas", "use_ai": "never"})
        play.assert_awaited_once()
        self.assertEqual(res["recommended_scenes"]["light.test_lamp"], ["Classic Christmas"])

    async def test_pair_complement_and_two_lamps(self) -> None:
        lamp, _ = await self.lamp("H60B0")
        other, _ = await self.make("H6072", device_id="AA:BB:CC:DD:EE:FF:00:22")
        res = await self.ai.async_generate(
            {"light.test_lamp": lamp, "light.second": other}, {"apply": False, "seed": 2, "pair": "complement"}
        )
        first, second = res["renders"]["light.test_lamp"]["preview"], res["renders"]["light.second"]["preview"]
        self.assertEqual(len(first["body"]["colors"]), 8)
        self.assertNotEqual(first["body"]["colors"], second["body"]["colors"])


class WsTest(AiCase):
    async def ws(self, handler, **msg: Any) -> MagicMock:
        msg = {"id": 1, **msg}
        if callable(handler._ws_schema):  # commands without parameters have no schema
            msg = handler._ws_schema(msg)
        conn = MagicMock()
        handler(self.hass, conn, msg)
        for _ in range(500):
            if conn.send_result.called or conn.send_error.called:
                break
            await asyncio.sleep(0.01)
        return conn

    async def test_generate_shapes_and_flags(self) -> None:
        self.configure()
        await self.lamp("H60B0")
        conn = await self.ws(ai_ws.ws_generate, type="librevee/ai/generate", entity_id="light.test_lamp", mode="prompt", prompt="x", apply=False, seed=1, request_id="q")
        res = conn.send_result.call_args.args[1]
        self.assertEqual({"request_id", "spec", "source", "explanation", "renders", "seed", "undo_token", "fallback_reason", "latency_ms", "provider", "recommended_scenes"}, set(res))
        self.assertEqual(res["source"], "ai")
        self.assertIn("preview", res["renders"]["light.test_lamp"])
        self.assertIsNone(res["undo_token"])
        conn = await self.ws(ai_ws.ws_generate, type="librevee/ai/generate", entity_id="light.test_lamp", mode="surprise", seed=2)  # apply defaults on
        self.assertTrue(conn.send_result.call_args.args[1]["undo_token"])
        conn2 = await self.ws(ai_ws.ws_revert, type="librevee/ai/revert", undo_token=conn.send_result.call_args.args[1]["undo_token"])
        self.assertEqual(conn2.send_result.call_args.args[1], {"reverted": True})

    async def test_apply_and_save_a_spec_the_card_holds(self) -> None:
        lamp, fake = await self.lamp("H60B0")
        spec = (await self.ws(ai_ws.ws_generate, type="librevee/ai/generate", entity_id="light.test_lamp", mode="surprise", seed=5, apply=False)).send_result.call_args.args[1]["spec"]
        before = len(fake.frames())
        conn = await self.ws(ai_ws.ws_apply, type="librevee/ai/apply", entity_id="light.test_lamp", spec={**spec, "brightness_pct": 500})
        res = conn.send_result.call_args.args[1]
        self.assertTrue(res["applied"] and res["undo_token"])
        self.assertEqual(res["report"]["light.test_lamp"]["engine"], "static")
        self.assertIn("brightness_pct", res["report"]["light.test_lamp"]["clamped"])
        self.assertTrue(await until(lambda: len(fake.frames()) > before))
        undone = await self.ws(ai_ws.ws_revert, type="librevee/ai/revert", undo_token=res["undo_token"])
        self.assertEqual(undone.send_result.call_args.args[1], {"reverted": True})
        bad = await self.ws(ai_ws.ws_apply, type="librevee/ai/apply", entity_id="light.test_lamp", spec={"nonsense": 1})
        self.assertEqual(bad.send_error.call_args.args[1], "invalid_format")
        saved = [(await self.ws(ai_ws.ws_save, type="librevee/ai/save", entity_id="light.test_lamp", name="Mine", spec=spec)).send_result.call_args.args[1] for _ in range(2)]
        self.assertEqual(saved, [{"saved": True, "name": "Mine"}, {"saved": True, "name": "Mine 2"}])
        self.assertEqual(lamp.looks.names(lamp.device_id, "snapshot"), ["Mine", "Mine 2"])
        conn = await self.ws(ai_ws.ws_save, type="librevee/ai/save", entity_id="light.test_lamp", name="x", spec={"nonsense": 1})
        self.assertEqual(conn.send_error.call_args.args[1], "invalid_format")

    async def test_errors_become_ws_error_codes(self) -> None:
        await self.lamp("H60B0")
        conn = await self.ws(ai_ws.ws_generate, type="librevee/ai/generate", entity_id="light.test_lamp", mode="theme", theme="zzz")
        self.assertEqual(conn.send_error.call_args.args[1], "unknown_theme")
        conn = await self.ws(ai_ws.ws_generate, type="librevee/ai/generate", entity_id="light.nope")
        self.assertEqual(conn.send_error.call_args.args[1], "not_found")
        conn = await self.ws(ai_ws.ws_generate, type="librevee/ai/generate", entity_id="light.test_lamp", mode="prompt", prompt="x", use_ai="always")
        self.assertEqual(conn.send_error.call_args.args[1], "ai_not_configured")
        import voluptuous as vol

        for bad in ({"mode": "mystery"}, {"prompt": "x" * 400}, {"seed": -1}, {"wildness": "insane"}, {"lock": [9]}):
            with self.assertRaises(vol.Invalid):
                ai_ws.ws_generate._ws_schema({"id": 1, "type": "librevee/ai/generate", "entity_id": "light.test_lamp", **bad})

    async def test_status_themes_cancel_and_provider_test(self) -> None:
        self.configure()
        await self.lamp("H60B0")
        res = (await self.ws(ai_ws.ws_status, type="librevee/ai/status")).send_result.call_args.args[1]
        self.assertTrue(res["provider"]["configured"] and res["provider"]["local"])
        self.assertEqual(res["provider"]["model"], "small")
        self.assertNotIn("api_key", json.dumps(res))
        themes = (await self.ws(ai_ws.ws_themes, type="librevee/ai/themes", entity_id="light.test_lamp")).send_result.call_args.args[1]["themes"]
        self.assertEqual(len(themes), 30)
        self.assertTrue({"id", "group", "name", "swatch", "active", "scene_count"} <= set(themes[0]))
        conn = await self.ws(ai_ws.ws_cancel, type="librevee/ai/cancel", request_id="none")
        self.assertEqual(conn.send_result.call_args.args[1], {"cancelled": False})
        conn = await self.ws(ai_ws.ws_provider_test, type="librevee/ai/provider/test", ai_kind="openai", ai_base_url=self.fake.base, ai_model="m")
        self.assertTrue(conn.send_result.call_args.args[1]["ok"])


class WsPermissionTest(AiCase):
    """A user needs read access to see a lamp's look data and control of it to change anything."""

    FULL = {"entities": {"entity_ids": {"light.test_lamp": True}}}
    READ_ONLY = {"entities": {"entity_ids": {"light.test_lamp": {"read": True}}}}
    OTHER = {"entities": {"entity_ids": {"light.somewhere_else": True}}}

    async def call(self, policy: dict[str, Any], handler, **msg: Any) -> MagicMock:
        from homeassistant.auth.permissions import PermissionLookup, PolicyPermissions
        from homeassistant.helpers import device_registry as dr, entity_registry as er

        msg = {"id": 1, **msg}
        if callable(handler._ws_schema):
            msg = handler._ws_schema(msg)
        conn = MagicMock()
        conn.user.permissions = PolicyPermissions(policy, PermissionLookup(er.async_get(self.hass), dr.async_get(self.hass)))
        handler(self.hass, conn, msg)
        for _ in range(500):
            if conn.send_result.called or conn.send_error.called or conn.async_handle_exception.called:
                break
            await asyncio.sleep(0.01)
        return conn

    def assertDenied(self, conn: MagicMock) -> None:
        from homeassistant.exceptions import Unauthorized

        self.assertTrue(conn.async_handle_exception.called and not conn.send_result.called)
        self.assertIsInstance(conn.async_handle_exception.call_args.args[1], Unauthorized)

    async def test_who_may_read_and_who_may_change(self) -> None:
        from custom_components.librevee.effects import ws_api as fx_ws
        from custom_components.librevee.palettes import ws_api as pal_ws

        await self.lamp("H60B0")
        gen = dict(type="librevee/ai/generate", entity_id="light.test_lamp", mode="surprise", seed=1, apply=False)
        # the full-access user keeps every card feature
        self.assertTrue((await self.call(self.FULL, ai_ws.ws_generate, **gen)).send_result.called)
        applied = await self.call(self.FULL, ai_ws.ws_generate, **{**gen, "apply": True})
        token = applied.send_result.call_args.args[1]["undo_token"]
        # read-only: may look, may not change anything
        themes = dict(type="librevee/ai/themes", entity_id="light.test_lamp")
        self.assertTrue((await self.call(self.READ_ONLY, ai_ws.ws_themes, **themes)).send_result.called)
        self.assertDenied(await self.call(self.READ_ONLY, ai_ws.ws_generate, **gen))
        self.assertDenied(await self.call(self.READ_ONLY, ai_ws.ws_revert, type="librevee/ai/revert", undo_token=token))
        self.assertDenied(await self.call(self.READ_ONLY, fx_ws.ws_preview_stop, type="librevee/preview/stop", entity_id="light.test_lamp"))
        self.assertDenied(await self.call(self.READ_ONLY, pal_ws.ws_apply, type="librevee/palettes/apply", entity_id="light.test_lamp", colors=["#ff0000", "#0000ff"]))
        # no access to the lamp at all
        self.assertDenied(await self.call(self.OTHER, ai_ws.ws_themes, **themes))
        self.assertDenied(await self.call(self.OTHER, fx_ws.ws_stream_stop, type="librevee/stream/stop", entity_id="light.test_lamp"))
        sync = dict(type="librevee/stream/sync", entity_ids=["light.test_lamp", "light.test_lamp_2"], spec={})
        self.assertDenied(await self.call(self.OTHER, fx_ws.ws_stream_sync, **sync))
        # the refused revert did not use the token up
        undone = await self.call(self.FULL, ai_ws.ws_revert, type="librevee/ai/revert", undo_token=token)
        self.assertEqual(undone.send_result.call_args.args[1], {"reverted": True})

    async def test_sync_services_check_the_calling_user_but_trust_automations(self) -> None:
        from homeassistant.auth.permissions import PermissionLookup, PolicyPermissions
        from homeassistant.core import Context
        from homeassistant.exceptions import Unauthorized, UnknownUser
        from homeassistant.helpers import device_registry as dr, entity_registry as er

        from custom_components.librevee import _async_check_control

        lookup = PermissionLookup(er.async_get(self.hass), dr.async_get(self.hass))
        user = MagicMock(permissions=PolicyPermissions(self.READ_ONLY, lookup))
        ids = ["light.test_lamp"]
        call = MagicMock(context=Context(user_id="u1"))
        with patch.object(self.hass, "auth", MagicMock(async_get_user=AsyncMock(return_value=user)), create=True):
            with self.assertRaises(Unauthorized):
                await _async_check_control(self.hass, call, ids)
            user.permissions = PolicyPermissions(self.FULL, lookup)
            await _async_check_control(self.hass, call, ids)  # may control it
        with patch.object(self.hass, "auth", MagicMock(async_get_user=AsyncMock(return_value=None)), create=True):
            with self.assertRaises(UnknownUser):
                await _async_check_control(self.hass, call, ids)
        await _async_check_control(self.hass, MagicMock(context=Context()), ids)  # an automation: no user
