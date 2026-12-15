"""What the Librevee light card relies on: scene pictures, `active` cleared by manual edits,
a zone light that turns its zone on, and the card's Lovelace resource. Plus the AI setup flow."""

from __future__ import annotations

import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.librevee import _async_add_resource, _async_register_card
from custom_components.librevee import frames as fr
from custom_components.librevee.config_flow import LibreveeAiOptionsFlow, LibreveeConfigFlow
from custom_components.librevee.const import CARD_LIGHT_URL, CARD_URL
from custom_components.librevee.scenes import SceneCatalogue
from custom_components.librevee.light import LibreveeZoneLight
from custom_components.librevee.select import LampSceneSelect

from .fake_http import use_plain_session
from .fake_lamp import until
from .test_ai_api import FakeOpenAI
from .test_lamp_platform import ID, PlatformTestCase

PAYLOAD = {
    "data": {
        "categories": [
            {
                "categoryName": "Life",
                "scenes": [
                    {
                        "sceneName": "Sunrise",
                        "iconUrls": ["https://img.example/sunrise.png", "https://img.example/press.png"],
                        "lightEffects": [{"sceneCode": 1, "scenceParam": base64.b64encode(b"x").decode()}],
                    },
                    {
                        "sceneName": "No picture",
                        "lightEffects": [{"sceneCode": 2, "scenceParam": ""}],
                    },
                ],
            }
        ]
    }
}


class SceneIconsTest(PlatformTestCase):
    async def test_icons_attribute_is_cache_only_and_persisted(self) -> None:
        lamp, _ = await self.make("H6072")
        with patch.object(SceneCatalogue, "_download", AsyncMock(return_value=PAYLOAD)) as download:
            await lamp.async_refresh_scenes()
        self.assertEqual(download.await_count, 1)
        attrs = LampSceneSelect(lamp).extra_state_attributes
        self.assertEqual(attrs["icons"], {"Sunrise": "https://img.example/sunrise.png"})  # only scenes that have one
        self.assertIn("icons", LampSceneSelect._unrecorded_attributes)
        with patch.object(SceneCatalogue, "_download", AsyncMock(side_effect=AssertionError("no fetching"))):
            fresh = SceneCatalogue(self.hass, "H6072")
            await fresh.async_load()  # a restart reads the saved copy, never the internet
        self.assertEqual({s.name: s.icon for s in fresh.scenes}, {"Sunrise": "https://img.example/sunrise.png", "No picture": ""})

    async def test_cache_written_before_icons_existed_still_loads(self) -> None:
        old = SceneCatalogue(self.hass, "H6072")
        await old._store.async_save(
            {"scenes": [{"name": "Old", "category": "Life", "code": 1, "param": ""}], "fetched": 1}
        )
        loaded = SceneCatalogue(self.hass, "H6072")
        await loaded.async_load()
        self.assertEqual([(s.name, s.icon) for s in loaded.scenes], [("Old", "")])


class ManualEditsTest(PlatformTestCase):
    async def test_every_manual_edit_clears_the_active_look(self) -> None:
        lamp, _ = await self.make("H60B0")
        await self.load_platforms(lamp, self.add_entry("librevee", unique_id=ID))
        edits = (
            lambda: lamp.async_turn_on(brightness_pct=40),
            lambda: lamp.async_turn_on(rgb=(1, 2, 3)),
            lambda: lamp.async_zone_set("side", on=True, rgb=(9, 9, 9)),
            lambda: lamp.async_set_ripple_speed(50),
            lambda: lamp.async_set_segments([0], rgb=(5, 5, 5)),
            lambda: lamp.async_send_frames([fr.zone_power(3, False)]),
        )
        for edit in edits:
            lamp.state.active = {"kind": "scene", "name": "Aurora"}
            await edit()
            self.assertIsNone(lamp.state.active, edit)
            self.assertIsNone(self.hass.states.get("light.test_lamp").attributes.get("active_look"))

    async def test_save_look_from_current_captures_a_studio_edit(self) -> None:
        lamp, _ = await self.make("H60B0")
        await self.load_platforms(lamp, self.add_entry("librevee", unique_id=ID))
        lamp.state.active = {"kind": "scene", "name": "Aurora"}
        await lamp.async_zone_set("side", on=True, rgb=(10, 200, 30))
        await self.hass.services.async_call(
            "librevee", "save_look", {"entity_id": "light.test_lamp", "name": "Studio", "from_current": True}, blocking=True
        )
        self.assertIn("Studio", lamp.looks.names(ID, "snapshot"))  # saved from what is on now,
        self.assertIsNone(lamp.state.active)  # not mistaken for the scene it started from


class ZoneLightTurnOnTest(PlatformTestCase):
    async def test_turn_on_of_an_off_zone_switches_it_on_and_keeps_two_of_three(self) -> None:
        lamp, fake = await self.make("H60B0")
        await self.load_platforms(lamp, self.add_entry("librevee", unique_id=ID))
        def call(entity: str, **kw):  # what `light.turn_on` hands the zone light
            return LibreveeZoneLight(lamp, entity.rsplit("_", 1)[1]).async_turn_on(**kw)

        await call("light.test_lamp_side", rgb_color=[10, 20, 30])
        self.assertTrue(lamp.zone_is_on("side"))
        await call("light.test_lamp_ripple")  # no colour: still switches the zone on
        self.assertTrue(lamp.zone_is_on("ripple"))
        await call("light.test_lamp_bottom", color_temp_kelvin=3000)  # the lamp drops the ripple
        self.assertEqual([lamp.zone_is_on(z) for z in ("ripple", "side", "bottom")], [False, True, True])
        await call("light.test_lamp_ripple")  # and the other way round
        self.assertEqual([lamp.zone_is_on(z) for z in ("ripple", "side", "bottom")], [True, True, False])
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("light.test_lamp_bottom").state, "off")
        self.assertEqual(self.hass.states.get("light.test_lamp_ripple").state, "on")
        self.assertTrue(await until(lambda: fr.zone_power(1, True) in fake.frames()))

    async def test_last_set_entities_say_so(self) -> None:
        lamp, _ = await self.make("H60B0")
        await self.load_platforms(lamp, self.add_entry("librevee", unique_id=ID))
        for entity in ("light.test_lamp", "light.test_lamp_side", "light.test_lamp_ripple", "light.test_lamp_bottom"):
            self.assertTrue(self.hass.states.get(entity).attributes["assumed_state"], entity)
        side = self.hass.states.get("light.test_lamp_side").attributes
        self.assertEqual(side["segment_count"], 8)
        self.assertEqual(len(side["segment_colors"]), 8)
        h6072, _ = await self.make("H6072", device_id="AA:BB:CC:DD:EE:FF:00:22")
        entry = self.add_entry("librevee", unique_id="AA:BB:CC:DD:EE:FF:00:22")
        await self.load_platforms(h6072, entry)
        attrs = [s for s in self.hass.states.async_all("light") if s.attributes.get("segment_colors") and s.entity_id != "light.test_lamp_side"]
        self.assertTrue(attrs and attrs[0].attributes["segment_count"] == 8)


class CardResourceTest(PlatformTestCase):
    def lovelace(self, items):
        resources = MagicMock(loaded=True)
        resources.async_items = lambda: list(items)
        resources.async_create_item = AsyncMock()
        resources.async_update_item = AsyncMock()
        self.hass.data["lovelace"] = SimpleNamespace(resources=resources, resource_mode="storage")
        return resources

    async def add(self, url: str) -> None:
        with patch("custom_components.librevee.async_get_integration", AsyncMock(return_value=SimpleNamespace(version="9.9.9"))):
            await _async_add_resource(self.hass, url)

    async def test_light_card_is_registered_like_the_heater_card(self) -> None:
        self.assertEqual(CARD_LIGHT_URL, "/librevee/librevee-light-card.js")
        for url in (CARD_URL, CARD_LIGHT_URL):
            resources = self.lovelace([])
            await self.add(url)
            resources.async_create_item.assert_awaited_once_with({"res_type": "module", "url": f"{url}?v=9.9.9"})

    async def test_old_version_is_updated_and_current_one_left_alone(self) -> None:
        resources = self.lovelace([{"id": "a", "url": f"{CARD_LIGHT_URL}?v=0.1.0"}, {"id": "b", "url": f"{CARD_URL}?v=9.9.9"}])
        await self.add(CARD_LIGHT_URL)
        resources.async_update_item.assert_awaited_once_with("a", {"url": f"{CARD_LIGHT_URL}?v=9.9.9"})
        resources.async_create_item.assert_not_awaited()
        resources = self.lovelace([{"id": "b", "url": f"{CARD_URL}?v=9.9.9"}])
        await self.add(CARD_URL)  # exactly one entry per card: nothing to do
        resources.async_update_item.assert_not_awaited()
        resources.async_create_item.assert_not_awaited()

    async def test_static_path_is_served_once_for_both_cards(self) -> None:
        self.hass.http = MagicMock(async_register_static_paths=AsyncMock())
        with patch("custom_components.librevee._async_add_resource", AsyncMock()) as add:
            await _async_register_card(self.hass, CARD_URL)
            await _async_register_card(self.hass, CARD_LIGHT_URL)
        self.hass.http.async_register_static_paths.assert_awaited_once()
        config = self.hass.http.async_register_static_paths.await_args.args[0][0]
        self.assertEqual(config.url_path, "/librevee")
        self.assertTrue((__import__("pathlib").Path(config.path) / "librevee-light-card.js").exists())
        self.assertEqual([c.args[1] for c in add.await_args_list], [CARD_URL, CARD_LIGHT_URL])


class AiFlowTest(PlatformTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake = FakeOpenAI()
        await self.fake.server.start_server()
        self.addAsyncCleanup(self.fake.server.close)
        await use_plain_session(self)

    def flow(self, entries=()):
        flow = LibreveeConfigFlow()
        flow.hass = self.hass
        flow.context = {"source": "user"}
        flow._async_current_entries = lambda: list(entries)
        return flow

    def form(self, **over):
        base = {"ai_kind": "openai", "ai_base_url": self.fake.base, "ai_model": "small", "ai_api_key": "", "ai_entity": "", "ai_json_mode": "auto", "ai_vision": False, "ai_timeout": 5}
        return {**base, **over}

    async def test_menu_offers_ai_until_it_exists_and_hub_only_once(self) -> None:
        menu = await self.flow().async_step_user()
        self.assertEqual(menu["menu_options"], ["hub", "lamp", "ai"])
        have_ai = SimpleNamespace(unique_id="librevee_ai")
        have_hub = SimpleNamespace(unique_id="librevee")
        self.assertEqual((await self.flow([have_hub]).async_step_user())["menu_options"], ["lamp", "ai"])
        self.assertEqual((await self.flow([have_ai]).async_step_user())["menu_options"], ["hub", "lamp"])
        lamp_form = await self.flow([have_ai, have_hub]).async_step_user()  # nothing else to choose: straight to the lamp
        self.assertEqual(lamp_form["step_id"], "lamp")

    async def test_form_tests_the_model_then_creates_the_entry(self) -> None:
        flow = self.flow()
        flow.async_set_unique_id = AsyncMock()
        flow._abort_if_unique_id_configured = MagicMock()
        form = await flow.async_step_ai()
        self.assertEqual(form["step_id"], "ai")
        bad = await flow.async_step_ai(self.form(ai_base_url="ftp://x", ai_model=""))
        self.assertEqual(set(bad["errors"]), {"ai_base_url", "ai_model"})
        self.assertEqual((await flow.async_step_ai(self.form(ai_kind="ai_task")))["errors"], {"ai_entity": "entity_required"})
        self.fake.script = [(500, "down", 0)]
        down = await flow.async_step_ai(self.form())
        self.assertEqual(down["errors"], {"base": "ai_failed"})
        self.fake.script = [(401, {"error": "key"}, 0)]
        self.assertEqual((await flow.async_step_ai(self.form()))["errors"], {"base": "ai_failed"})
        from .test_ai_api import GOOD, chat

        self.fake.script = [(400, {}, 0), chat(GOOD)]  # a server that wants json_object
        done = await flow.async_step_ai(self.form(ai_api_key="sk-1"))
        self.assertEqual(done["type"].value, "create_entry")
        self.assertEqual(done["data"], {"ai": True})
        self.assertEqual(done["options"]["ai_json_mode"], "json_object")  # the detected mode is kept
        self.assertEqual((done["options"]["ai_model"], done["options"]["ai_api_key"]), ("small", "sk-1"))
        self.assertEqual(done["title"], "Librevee AI")

    async def test_options_flow_edits_and_retests(self) -> None:
        entry = self.add_entry("librevee", unique_id="librevee_ai", data={"ai": True})
        self.hass.config_entries.async_update_entry(
            entry, options={"ai_kind": "openai", "ai_base_url": self.fake.base, "ai_model": "small"}
        )
        flow = LibreveeAiOptionsFlow()
        flow.hass = self.hass
        with patch.object(LibreveeAiOptionsFlow, "config_entry", entry, create=True):
            form = await flow.async_step_init()
            defaults = {str(k): k.default() if callable(k.default) else None for k in form["data_schema"].schema}
            self.assertEqual(defaults["ai_model"], "small")
            self.fake.script = [(500, "x", 0)]
            self.assertEqual((await flow.async_step_init(self.form(ai_model="big")))["errors"], {"base": "ai_failed"})
            from .test_ai_api import GOOD, chat

            self.fake.script = [chat(GOOD)]
            done = await flow.async_step_init(self.form(ai_model="big"))
        self.assertEqual((done["type"].value, done["data"]["ai_model"]), ("create_entry", "big"))

    async def test_options_flow_class_follows_the_entry_kind(self) -> None:
        for data, name in (({"ai": True}, "LibreveeAiOptionsFlow"), ({"device_id": "x"}, "LibreveeLampOptionsFlow"), ({}, "LibreveeOptionsFlow")):
            entry = self.add_entry("librevee", data=data)
            self.assertEqual(type(LibreveeConfigFlow.async_get_options_flow(entry)).__name__, name)
