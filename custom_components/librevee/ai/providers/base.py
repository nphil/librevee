"""What every model provider offers, and the tolerant reader for what small models answer."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
import json
import logging
import re
from typing import Any

_LOGGER = logging.getLogger(__name__)


class ProviderError(Exception):
    """A provider call failed. `code` is `ai_timeout`, `ai_invalid` or `ai_error`."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


@dataclass
class Completion:
    content: Any  # text, or an already parsed object (AI Task)
    latency_ms: int
    tokens: int = 0


class Provider(ABC):
    kind: str
    local: bool = True  # local providers are not rate limited

    async def async_complete(
        self,
        messages: list[dict[str, Any]],
        *,
        schema: dict[str, Any],
        temperature: float,
        seed: int,
        image: str | None = None,
    ) -> Completion:
        """One model call. `image` is a data URL (JPEG). Raises ProviderError only."""
        try:
            return await self._async_complete(
                messages, schema=schema, temperature=temperature, seed=seed, image=image
            )
        except ProviderError:
            raise
        except Exception as err:  # noqa: BLE001 - e.g. a missing agent raises voluptuous.Invalid
            _LOGGER.warning("The AI provider (%s) failed", self.kind, exc_info=True)
            raise ProviderError(
                "ai_error",
                "the AI service failed; check that it is still set up and running "
                "(the Home Assistant log has the cause)",
            ) from err

    @abstractmethod
    async def _async_complete(
        self,
        messages: list[dict[str, Any]],
        *,
        schema: dict[str, Any],
        temperature: float,
        seed: int,
        image: str | None = None,
    ) -> Completion:
        """The provider's own call; anything it raises reaches the caller as a ProviderError."""

    @abstractmethod
    async def async_test(self) -> dict[str, Any]:
        """A tiny round trip for the settings page: `{ok, latency_ms, ...}`. Never raises."""


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S | re.I)


def parse_model_json(text: Any) -> dict[str, Any]:
    """Read the JSON object in a model's answer: fences, prose around it, trailing commas and a
    cut-off tail are tolerated. Raises ValueError if no object can be recovered."""
    if isinstance(text, dict):
        return text
    if not isinstance(text, str):
        raise ValueError("model answer is not text")
    body = text.strip()
    if m := _FENCE.search(body):
        body = m.group(1).strip()
    start = body.find("{")
    if start < 0:
        raise ValueError("no JSON object in the answer")
    body = body[start:]
    end = body.rfind("}")
    candidates = [body[: end + 1]] if end >= 0 else []
    candidates.append(_close(body))
    for cand in candidates:
        for variant in (cand, re.sub(r",\s*([}\]])", r"\1", cand)):
            try:
                value = json.loads(variant)
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    raise ValueError("could not read the model's JSON")


def _close(body: str) -> str:
    """Close what a truncated answer left open (string, arrays, objects)."""
    stack: list[str] = []
    in_str = escaped = False
    for ch in body:
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack:
            stack.pop()
    out = body.rstrip().rstrip(",")
    if in_str:
        out += '"'
    return out + "".join(reversed(stack))
