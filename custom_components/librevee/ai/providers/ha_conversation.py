"""A Home Assistant conversation agent (for example a local llama.cpp model), asked through the
`conversation.process` service.

A conversation agent is built for talking, so three things differ from the other providers:

* every call is a fresh conversation (a new `conversation_id`), and the whole prompt, with the
  examples and a repair request, goes in as one text;
* the answer is text: the first JSON object in it is used, and `<think>` blocks are dropped;
* an agent with "Control Home Assistant" switched on can act on devices. Our prompt tells it
  not to, which is not a guarantee, so the settings page and `ai/status` warn when the agent's
  `supported_features` has CONTROL. The reply's `response_type` says nothing about this: agents
  without control also answer plain text with `action_done`, so it is not used.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import ulid as ulid_util

from . import AiSettings
from .base import Completion, Provider, ProviderError, parse_model_json

_LOGGER = logging.getLogger(__name__)

CONTROL = 1  # ConversationEntityFeature.CONTROL (a plain number: the enum needs the whole component)
BUILT_IN_AGENT = "conversation.home_assistant"  # answers commands only, never JSON

_THINK = re.compile(r"<think>.*?(?:</think>|$)", re.S | re.I)
_LABELS = {"system": "", "user": "REQUEST:\n", "assistant": "YOUR ANSWER:\n"}


def has_control(hass: HomeAssistant, entity_id: str) -> bool | None:
    """True when the agent can control Home Assistant, None when the entity is not known."""
    state = hass.states.get(entity_id)
    if state is None:
        return None
    return bool(int(state.attributes.get("supported_features") or 0) & CONTROL)


def flatten(messages: list[dict[str, Any]]) -> str:
    """The chat as one text: the agent has no way to take a system part and an example list."""
    parts = [f"{_LABELS.get(m['role'], '')}{m['content']}" for m in messages]
    return "\n\n".join(parts) + "\n\nYOUR ANSWER (the JSON object only):"


class HaConversationProvider(Provider):
    kind = "conversation"
    vision = False  # photos are turned into colours by Librevee itself; no image reaches the agent

    def __init__(self, hass: HomeAssistant, settings: AiSettings) -> None:
        self._hass = hass
        self._s = settings
        self.local = settings.local
        self._warned = False

    @property
    def control(self) -> bool | None:
        return has_control(self._hass, self._s.entity_id)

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
            raise ProviderError("ai_error", "a conversation agent cannot take photos")
        started = time.monotonic()
        if self.control and not self._warned:
            self._warned = True
            _LOGGER.warning(
                "The conversation agent %s can control Home Assistant. Librevee only asks it for colours, "
                "but an agent with 'Control Home Assistant' switched off is safer.",
                self._s.entity_id,
            )
        try:
            async with asyncio.timeout(self._s.timeout):
                reply = await self._hass.services.async_call(
                    "conversation",
                    "process",
                    {
                        "text": flatten(messages),
                        "agent_id": self._s.entity_id,
                        "conversation_id": ulid_util.ulid_now(),
                        "language": self._hass.config.language,
                    },
                    blocking=True,
                    return_response=True,
                )
        except TimeoutError as err:
            raise ProviderError("ai_timeout", "the conversation agent took too long") from err
        except HomeAssistantError as err:
            raise ProviderError("ai_error", str(err)) from err
        text = self._speech(reply)
        return Completion(_THINK.sub("", text).strip(), round((time.monotonic() - started) * 1000))

    def _speech(self, reply: Any) -> str:
        response = (reply or {}).get("response") or {}
        kind = response.get("response_type")
        speech = ((response.get("speech") or {}).get("plain") or {}).get("speech") or ""
        if kind == "error":
            raise ProviderError("ai_error", speech or "the conversation agent reported an error")
        return speech

    async def async_test(self) -> dict[str, Any]:
        started = time.monotonic()
        try:
            done = await self.async_complete(
                [{"role": "user", "content": 'Reply with exactly this JSON object and nothing else: {"ok": true}'}],
                schema={},
                temperature=0.0,
                seed=1,
            )
            parse_model_json(done.content)
        except ProviderError as err:
            return {"ok": False, "code": err.code, "error": str(err)}
        except ValueError:
            return {"ok": False, "code": "ai_invalid", "error": "the agent did not answer with JSON"}
        return {"ok": True, "latency_ms": round((time.monotonic() - started) * 1000)}
