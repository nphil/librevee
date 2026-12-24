"""Any OpenAI-compatible chat endpoint (llama.cpp, Ollama, LM Studio, vLLM, OpenAI, ...)."""

from __future__ import annotations

import asyncio
import ipaddress
import time
from typing import Any
from urllib.parse import urlparse

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import AiSettings
from .base import Completion, Provider, ProviderError

CONNECT_TIMEOUT_S = 3
MAX_TOKENS = 300
HD_MAX_TOKENS = 600
_MODES = ("json_schema", "json_object", "none")


def is_local(url: str) -> bool:
    """True for a server on this machine or the home network (not rate limited)."""
    host = urlparse(url).hostname or ""
    if host in ("localhost",) or host.endswith(".local") or "." not in host:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host.endswith((".lan", ".home", ".internal"))
    return ip.is_private or ip.is_loopback or ip.is_link_local


class OpenAICompatProvider(Provider):
    kind = "openai"

    def __init__(self, hass: HomeAssistant, settings: AiSettings) -> None:
        self._hass = hass
        self._s = settings
        self.local = is_local(settings.base_url)
        self._mode = settings.json_mode  # "auto" settles on the first mode the server accepts
        self.vision = settings.vision
        self._lock = asyncio.Lock()  # one request at a time to a local server

    def _format(self, mode: str, schema: dict[str, Any]) -> dict[str, Any] | None:
        if mode == "json_schema":
            return {
                "type": "json_schema",
                "json_schema": {"name": "look", "strict": True, "schema": schema},
            }
        if mode == "json_object":
            return {"type": "json_object"}
        return None

    async def _post(self, payload: dict[str, Any]) -> tuple[int, Any]:
        headers = {"Content-Type": "application/json"}
        if self._s.api_key:
            headers["Authorization"] = f"Bearer {self._s.api_key}"
        session = async_get_clientsession(self._hass)
        timeout = aiohttp.ClientTimeout(total=self._s.timeout, sock_connect=CONNECT_TIMEOUT_S)
        try:
            async with session.post(
                f"{self._s.base_url}/chat/completions", json=payload, headers=headers, timeout=timeout
            ) as resp:
                try:
                    body = await resp.json(content_type=None)
                except (aiohttp.ContentTypeError, ValueError):
                    body = None
                return resp.status, body
        except TimeoutError as err:
            raise ProviderError("ai_timeout", "the model took too long") from err
        except aiohttp.ClientError as err:
            raise ProviderError("ai_error", f"cannot reach the model server: {err}") from err

    async def _async_complete(
        self,
        messages: list[dict[str, Any]],
        *,
        schema: dict[str, Any],
        temperature: float,
        seed: int,
        image: str | None = None,
    ) -> Completion:
        if image:
            if not self.vision:
                raise ProviderError("ai_error", "this model is not set up for images")
            last = messages[-1]
            messages = [
                *messages[:-1],
                {
                    **last,
                    "content": [
                        {"type": "text", "text": last["content"]},
                        {"type": "image_url", "image_url": {"url": image}},
                    ],
                },
            ]
        modes = _MODES if self._mode == "auto" else (self._mode,)
        hd = isinstance(schema, dict) and "white_blend" in (schema.get("properties") or {})
        max_tokens = HD_MAX_TOKENS if hd else MAX_TOKENS
        started = time.monotonic()
        async with self._lock if self.local else _NoLock():
            for i, mode in enumerate(modes):
                payload: dict[str, Any] = {
                    "model": self._s.model,
                    "messages": messages,
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "seed": seed,
                }
                if (fmt := self._format(mode, schema)) is not None:
                    payload["response_format"] = fmt
                status, body = await self._post(payload)
                if status in (400, 404, 422) and i < len(modes) - 1:
                    continue  # this server does not know that response format: try a simpler one
                if status in (401, 403):
                    raise ProviderError("ai_error", "the model server refused the API key")
                if status != 200 or not isinstance(body, dict):
                    raise ProviderError("ai_error", f"the model server answered {status}")
                if self._mode == "auto":
                    self._mode = mode
                try:
                    content = body["choices"][0]["message"]["content"]
                except (KeyError, IndexError, TypeError) as err:
                    raise ProviderError("ai_invalid", "unexpected answer shape") from err
                usage = body.get("usage")  # only counted: an odd one must not lose a good answer
                tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
                tokens = tokens if isinstance(tokens, int) else 0
                return Completion(content, round((time.monotonic() - started) * 1000), tokens)
        raise ProviderError("ai_error", "no response format accepted")  # pragma: no cover

    async def async_test(self) -> dict[str, Any]:
        from ..spec import llm_schema

        try:
            done = await self.async_complete(
                [{"role": "user", "content": 'Reply with JSON: {"name":"Test","reason":"ok","palette":["#ff8800","#2244ff"],"layout":"gradient","energy":"calm","motion":"none","brightness_pct":50}'}],
                schema=llm_schema(),
                temperature=0.0,
                seed=1,
            )
        except ProviderError as err:
            return {"ok": False, "code": err.code, "error": str(err)}
        return {"ok": True, "latency_ms": done.latency_ms, "json_mode": self._mode}


class _NoLock:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: object) -> None:
        return None
