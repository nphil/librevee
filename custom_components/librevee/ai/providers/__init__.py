"""Model providers: a Home Assistant AI Task entity, a Home Assistant conversation agent, or
(advanced) any OpenAI-compatible server."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.core import HomeAssistant

from ...const import (
    AI_KIND_CONVERSATION,
    AI_KIND_OPENAI,
    AI_KIND_TASK,
    CONF_AI_API_KEY,
    CONF_AI_BASE_URL,
    CONF_AI_ENTITY,
    CONF_AI_JSON_MODE,
    CONF_AI_KIND,
    CONF_AI_LOCAL,
    CONF_AI_MODEL,
    CONF_AI_TIMEOUT,
    CONF_AI_VISION,
    DEFAULT_AI_TIMEOUT_S,
)
from .base import Completion, Provider, ProviderError, parse_model_json

__all__ = ["AiSettings", "Completion", "Provider", "ProviderError", "create_provider", "parse_model_json"]


@dataclass(frozen=True)
class AiSettings:
    kind: str
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    entity_id: str = ""
    timeout: int = DEFAULT_AI_TIMEOUT_S
    json_mode: str = "auto"  # auto | json_schema | json_object | none
    vision: bool = False
    local: bool = False  # AI Task / conversation: where it runs is the user's word

    @classmethod
    def from_config(cls, cfg: dict[str, Any]) -> AiSettings:
        return cls(
            kind=cfg.get(CONF_AI_KIND, AI_KIND_OPENAI),
            base_url=str(cfg.get(CONF_AI_BASE_URL, "")).strip().rstrip("/"),
            model=str(cfg.get(CONF_AI_MODEL, "")).strip(),
            api_key=str(cfg.get(CONF_AI_API_KEY, "")).strip(),
            entity_id=str(cfg.get(CONF_AI_ENTITY, "")).strip(),
            timeout=int(cfg.get(CONF_AI_TIMEOUT, DEFAULT_AI_TIMEOUT_S)),
            json_mode=str(cfg.get(CONF_AI_JSON_MODE, "auto")),
            vision=bool(cfg.get(CONF_AI_VISION, False)),
            local=bool(cfg.get(CONF_AI_LOCAL, False)),
        )


def create_provider(hass: HomeAssistant, settings: AiSettings) -> Provider:
    if settings.kind == AI_KIND_TASK:
        from .ha_ai_task import HaAiTaskProvider

        return HaAiTaskProvider(hass, settings)
    if settings.kind == AI_KIND_CONVERSATION:
        from .ha_conversation import HaConversationProvider

        return HaConversationProvider(hass, settings)
    if settings.kind == AI_KIND_OPENAI:
        from .openai_compat import OpenAICompatProvider

        return OpenAICompatProvider(hass, settings)
    raise ValueError(f"unknown AI provider {settings.kind}")
