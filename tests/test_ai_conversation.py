"""The conversation-agent provider and the settings defaults. The `conversation.process`
service is a scripted stand-in: no real agent is called."""

from __future__ import annotations

import json
from typing import Any

import voluptuous as vol
from homeassistant.core import ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError

from custom_components.librevee.ai.providers import AiSettings, ProviderError
from custom_components.librevee.ai.providers.ha_conversation import flatten
from custom_components.librevee.config_flow import _async_check_ai, control_warning, default_ai_choice

from .test_ai_api import GOOD, AiCase

AGENT = "conversation.librevee_lights_designer"


def speech(text: str, kind: str = "query_answer") -> dict[str, Any]:
    return {"response": {"response_type": kind, "speech": {"plain": {"speech": text}}}, "conversation_id": "x"}


class ConversationCase(AiCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.calls: list[dict[str, Any]] = []
        self.replies: list[Any] = [speech(json.dumps(GOOD))]

        async def process(call: ServiceCall) -> Any:
            self.calls.append(dict(call.data))
            reply = self.replies[min(len(self.calls), len(self.replies)) - 1]
            if isinstance(reply, Exception):
                raise reply
            return reply

        self.hass.services.async_register("conversation", "process", process, supports_response=SupportsResponse.ONLY)
        self.ai.configure(AiSettings(kind="conversation", entity_id=AGENT, timeout=5))


class ConversationProviderTest(ConversationCase):
    async def test_look_through_the_agent_with_fresh_conversations(self) -> None:
        lamp, _ = await self.lamp()
        self.replies = [speech("<think>hmm, colours</think>Sure!\n```json\n" + json.dumps(GOOD) + "\n```")]
        res = await self.generate(lamp, mode="prompt", prompt="sunset", seed=3)
        self.assertEqual((res["source"], res["provider"], res["fallback_reason"]), ("ai", "conversation", None))
        self.assertEqual(res["spec"]["name"], "Amber Dusk")
        res2 = await self.generate(lamp, mode="prompt", prompt="forest", seed=4)
        self.assertEqual(res2["source"], "ai")
        self.assertEqual({c["agent_id"] for c in self.calls}, {AGENT})
        self.assertEqual(len({c["conversation_id"] for c in self.calls}), 2)  # never a shared conversation
        text = self.calls[0]["text"]
        self.assertIn("never call a tool", text)
        self.assertIn("sunset", text)

    async def test_one_repair_then_rules(self) -> None:
        lamp, _ = await self.lamp()
        self.replies = [speech("I would pick warm colours!"), speech(json.dumps(GOOD))]
        res = await self.generate(lamp, mode="prompt", prompt="x", seed=1)
        self.assertEqual((res["source"], len(self.calls)), ("ai", 2))
        self.assertIn("I would pick warm colours!", self.calls[1]["text"])  # the repair carries the bad answer
        self.calls.clear()
        self.replies = [speech("no json here")]
        res = await self.generate(lamp, mode="prompt", prompt="x", seed=2)
        self.assertEqual((res["source"], res["fallback_reason"], len(self.calls)), ("rules", "ai_invalid", 2))

    async def test_action_done_text_reply_is_a_normal_answer(self) -> None:
        # Agents without control also answer plain text with `action_done` (seen on a real llama.cpp agent).
        lamp, _ = await self.lamp()
        self.replies = [speech(json.dumps(GOOD), kind="action_done")]
        res = await self.generate(lamp, mode="prompt", prompt="warm light", seed=1)
        self.assertEqual((res["source"], res["fallback_reason"], len(self.calls)), ("ai", None, 1))

    async def test_an_agent_with_control_is_flagged_not_refused(self) -> None:
        lamp, _ = await self.lamp()
        self.hass.states.async_set(AGENT, "unknown", {"supported_features": 1})
        self.assertTrue(self.ai.status()["provider"]["control"])
        res = await self.generate(lamp, mode="prompt", prompt="x", seed=1)
        self.assertEqual(res["source"], "ai")
        self.hass.states.async_set(AGENT, "unknown", {"supported_features": 0})
        self.assertFalse(self.ai.status()["provider"]["control"])

    async def test_errors_and_timeout_fall_back(self) -> None:
        lamp, _ = await self.lamp()
        for reply, reason in ((speech("sorry", kind="error"), "ai_error"), (HomeAssistantError("agent down"), "ai_error")):
            self.replies = [reply]
            res = await self.generate(lamp, mode="prompt", prompt="x", seed=1)
            self.assertEqual((res["source"], res["fallback_reason"]), ("rules", reason))

    async def test_a_missing_agent_falls_back_to_the_rules(self) -> None:
        # `conversation.process` validates the agent id and raises voluptuous.Invalid, not a HA error.
        lamp, _ = await self.lamp()
        self.replies = [vol.Invalid("invalid agent ID")]
        res = await self.generate(lamp, mode="prompt", prompt="x", seed=1)
        self.assertEqual((res["source"], res["fallback_reason"]), ("rules", "ai_error"))
        self.assertEqual((await self.ai.provider.async_test())["code"], "ai_error")

    async def test_photo_uses_the_local_extractor_and_sends_no_image(self) -> None:
        provider = self.ai.provider
        self.assertFalse(provider.vision)
        with self.assertRaises(ProviderError):
            await provider.async_complete([{"role": "user", "content": "u"}], schema={}, temperature=0, seed=1, image="data:x")
        self.assertEqual(self.calls, [])

    async def test_local_flag_controls_the_rate_limit(self) -> None:
        self.assertFalse(self.ai.provider.local)
        self.ai.configure(AiSettings(kind="conversation", entity_id=AGENT, local=True))
        self.assertTrue(self.ai.provider.local)

    async def test_settings_test_button(self) -> None:
        self.replies = [speech('{"ok": true}')]
        self.assertTrue((await self.ai.provider.async_test())["ok"])
        self.replies = [speech("Hello! How can I help?")]
        result = await self.ai.provider.async_test()
        self.assertEqual((result["ok"], result["code"]), (False, "ai_invalid"))

    def test_flatten_keeps_roles_readable(self) -> None:
        text = flatten([{"role": "system", "content": "S"}, {"role": "user", "content": "U"}, {"role": "assistant", "content": "A"}])
        self.assertLess(text.index("S"), text.index("REQUEST:\nU"))
        self.assertIn("YOUR ANSWER:\nA", text)


class SettingsDefaultsTest(AiCase):
    async def test_default_choice(self) -> None:
        self.assertEqual(default_ai_choice(self.hass), {"ai_kind": "ai_task"})
        self.hass.states.async_set("conversation.home_assistant", "unknown")
        self.assertEqual(default_ai_choice(self.hass), {"ai_kind": "ai_task"})  # the built-in agent cannot do JSON
        self.hass.states.async_set("conversation.with_control", "unknown", {"supported_features": 1})
        self.assertEqual(default_ai_choice(self.hass), {"ai_kind": "ai_task"})  # an agent with control is not picked
        self.hass.states.async_set("conversation.z_no_control", "unknown", {"supported_features": 0})
        self.hass.states.async_set(AGENT, "unknown")  # no feature attribute: no control
        self.assertEqual(default_ai_choice(self.hass)["ai_entity"], AGENT)
        self.assertEqual(control_warning(self.hass, {"ai_kind": "conversation", "ai_entity": AGENT}), "")
        self.assertIn("with_control", control_warning(self.hass, {"ai_kind": "conversation", "ai_entity": "conversation.with_control"}))
        self.hass.states.async_set("ai_task.b", "unknown")
        self.hass.states.async_set("ai_task.a", "unknown")
        self.assertEqual(default_ai_choice(self.hass), {"ai_kind": "ai_task", "ai_entity": "ai_task.a"})

    async def test_entity_must_match_the_provider(self) -> None:
        _, errors = await _async_check_ai(self.hass, {"ai_kind": "conversation", "ai_entity": "ai_task.a"})
        self.assertEqual(errors, {"ai_entity": "entity_wrong_kind"})
        _, errors = await _async_check_ai(self.hass, {"ai_kind": "ai_task", "ai_entity": "conversation.x"})
        self.assertEqual(errors, {"ai_entity": "entity_wrong_kind"})
