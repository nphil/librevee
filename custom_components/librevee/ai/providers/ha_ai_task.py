"""A Home Assistant AI Task entity (`ai_task.generate_data` with a structure)."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import voluptuous as vol

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import selector

from . import AiSettings
from ..spec import (
    ENERGIES,
    H60B0_HD_MIN_BRIGHTNESS,
    HD_MODEL_MOTIONS,
    LAYOUTS,
    MIN_BRIGHTNESS,
    MOTOR_FREQ_MAX,
    MOTOR_MODES,
    MOTOR_OSC_DEFAULT_S,
    MOTOR_OSC_MAX_S,
    MOTOR_OSC_MIN_S,
)
from .base import Completion, Provider, ProviderError


def _structure(*, hd: bool = False, h60b0: bool = False) -> vol.Schema:
    text = selector.TextSelector()
    min_bri = H60B0_HD_MIN_BRIGHTNESS if (hd and h60b0) else MIN_BRIGHTNESS
    fields: dict[Any, Any] = {
        vol.Required("name", description="A short name, 2 to 4 words"): text,
        vol.Required("reason", description="One short sentence, at most 90 characters"): text,
        vol.Required(
            "palette", description="3 to 5 colours as #RRGGBB, the main colour first"
        ): selector.TextSelector(selector.TextSelectorConfig(multiple=True)),
        vol.Required("layout"): selector.SelectSelector(
            selector.SelectSelectorConfig(options=list(LAYOUTS))
        ),
        vol.Required("energy"): selector.SelectSelector(
            selector.SelectSelectorConfig(options=list(ENERGIES))
        ),
        vol.Required(
            "motion",
            description=(
                f"One of {', '.join(HD_MODEL_MOTIONS)}" if hd else 'Always "none"'
            ),
        ): (
            selector.SelectSelector(selector.SelectSelectorConfig(options=list(HD_MODEL_MOTIONS)))
            if hd
            else text
        ),
        vol.Required("brightness_pct"): selector.NumberSelector(
            selector.NumberSelectorConfig(min=min_bri, max=100)
        ),
    }
    if hd:
        fields[vol.Optional("white_blend")] = vol.Schema(
            {
                vol.Optional("warm_white", default=0): selector.NumberSelector(
                    selector.NumberSelectorConfig(min=0, max=100)
                ),
                vol.Optional("cold_white", default=0): selector.NumberSelector(
                    selector.NumberSelectorConfig(min=0, max=100)
                ),
            }
        )
        if h60b0:
            fields[vol.Optional("ripple_white_blend")] = vol.Schema(
                {
                    vol.Optional("warm_white", default=0): selector.NumberSelector(
                        selector.NumberSelectorConfig(min=0, max=100)
                    ),
                    vol.Optional("cold_white", default=0): selector.NumberSelector(
                        selector.NumberSelectorConfig(min=0, max=100)
                    ),
                }
            )
            fields[vol.Optional("motor")] = vol.Schema(
                {
                    vol.Optional("mode", default="stock"): selector.SelectSelector(
                        selector.SelectSelectorConfig(options=list(MOTOR_MODES))
                    ),
                    vol.Optional("freq_hz", default=0): selector.NumberSelector(
                        selector.NumberSelectorConfig(min=0, max=MOTOR_FREQ_MAX)
                    ),
                    vol.Optional(
                        "osc_period_s", default=MOTOR_OSC_DEFAULT_S
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(min=MOTOR_OSC_MIN_S, max=MOTOR_OSC_MAX_S)
                    ),
                }
            )
        fields[vol.Optional("stops")] = selector.ObjectSelector()
        fields[vol.Optional("smooth")] = selector.BooleanSelector()
    return vol.Schema(fields)


class HaAiTaskProvider(Provider):
    kind = "ai_task"
    vision = False

    def __init__(self, hass: HomeAssistant, settings: AiSettings) -> None:
        self._hass = hass
        self._s = settings
        self.local = settings.local  # unknown where it runs: the user says; else rate limited

    async def _async_complete(
        self,
        messages: list[dict[str, Any]],
        *,
        schema: dict[str, Any],
        temperature: float,
        seed: int,
        image: str | None = None,
    ) -> Completion:
        from homeassistant.components import ai_task

        if image:
            raise ProviderError("ai_error", "AI Task photos are not supported yet")
        # AI Task takes one instruction text: the system part, then the request.
        instructions = "\n\n".join(m["content"] for m in messages if m["role"] in ("system",)) + (
            "\n\n" + messages[-1]["content"]
        )
        props = schema.get("properties") if isinstance(schema, dict) else None
        hd = isinstance(props, dict) and "white_blend" in props
        h60b0 = isinstance(props, dict) and ("motor" in props or "ripple_white_blend" in props)
        started = time.monotonic()
        try:
            async with asyncio.timeout(self._s.timeout):
                result = await ai_task.async_generate_data(
                    self._hass,
                    task_name="Librevee look",
                    entity_id=self._s.entity_id or None,
                    instructions=instructions,
                    structure=_structure(hd=hd, h60b0=h60b0),
                )
        except TimeoutError as err:
            raise ProviderError("ai_timeout", "the AI task took too long") from err
        except HomeAssistantError as err:
            raise ProviderError("ai_error", str(err)) from err
        return Completion(result.data, round((time.monotonic() - started) * 1000))

    async def async_test(self) -> dict[str, Any]:
        from homeassistant.components import ai_task  # noqa: F401  (raises if missing)

        started = time.monotonic()
        try:
            await self.async_complete(
                [{"role": "user", "content": "Make a calm warm look called Test."}],
                schema={},
                temperature=0.0,
                seed=1,
            )
        except ProviderError as err:
            return {"ok": False, "code": err.code, "error": str(err)}
        return {"ok": True, "latency_ms": round((time.monotonic() - started) * 1000)}
