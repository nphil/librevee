"""Entities of a lamp in a real entity platform (ids, availability, services) and the
take-over of names/areas from the old `govee` integration."""

from __future__ import annotations

from datetime import timedelta
import logging
from types import MappingProxyType
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntries, ConfigEntry
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_platform,
    entity_registry as er,
)
from homeassistant.helpers.entity_platform import EntityPlatform

from custom_components.librevee import (
    binary_sensor,
    button,
    light,
    number,
    select,
    sensor,
    switch,
)
from custom_components.librevee import frames as fr
from custom_components.librevee.migration import (
    apply_device_snapshot,
    apply_entity_snapshot,
    collect_govee_snapshot,
    find_device,
)

from .lamp_harness import LampTestCase

ID = "AA:BB:CC:DD:EE:FF:00:11"

COMMON = {
    "light.test_lamp",
    "select.test_lamp_scene",
    "select.test_lamp_diy_scene",
    "select.test_lamp_snapshot",
    "select.test_lamp_music_mode",
    "switch.test_lamp_music_mode",
    "switch.test_lamp_gradient",
    "number.test_lamp_music_sensitivity",
    "button.test_lamp_refresh_scenes",
    "binary_sensor.test_lamp_connected",
    "sensor.test_lamp_wi_fi_firmware",
    "sensor.test_lamp_controller_firmware",
}
ZONES = {
    "light.test_lamp_ripple",
    "light.test_lamp_side",
    "light.test_lamp_bottom",
    "switch.test_lamp_ripple_light",
    "switch.test_lamp_side_light",
    "switch.test_lamp_bottom_light",
    "number.test_lamp_ripple_flow",
}


class PlatformTestCase(LampTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.hass.config_entries = ConfigEntries(self.hass, {})

    def add_entry(self, domain: str, **kw: Any) -> ConfigEntry:
        entry = ConfigEntry(
            version=1,
            minor_version=1,
            domain=domain,
            title=kw.pop("title", domain),
            data=kw.pop("data", {}),
            source="user",
            unique_id=kw.pop("unique_id", None),
            options={},
            discovery_keys=MappingProxyType({}),
            subentries_data=None,
        )
        self.hass.config_entries._entries[entry.entry_id] = entry
        return entry

    async def load_platforms(self, lamp, entry) -> None:
        entry.runtime_data = lamp
        modules = {
            "light": light,
            "switch": switch,
            "select": select,
            "number": number,
            "button": button,
            "sensor": sensor,
            "binary_sensor": binary_sensor,
        }
        for domain, module in modules.items():
            platform = EntityPlatform(
                hass=self.hass,
                logger=logging.getLogger(__name__),
                domain=domain,
                platform_name="librevee",
                platform=None,
                scan_interval=timedelta(seconds=60),
                entity_namespace=None,
            )
            platform.config_entry = entry
            token = entity_platform.current_platform.set(platform)
            try:
                await module.async_setup_entry(
                    self.hass, entry, platform._async_schedule_add_entities_for_entry
                )
            finally:
                entity_platform.current_platform.reset(token)
            await self.hass.async_block_till_done()

    def build_old_device(self, *, area: bool = True):
        old_entry = self.add_entry("govee")
        areas = ar.async_get(self.hass)
        dining = areas.async_create("Dining") if area else None
        dev_reg, ent_reg = dr.async_get(self.hass), er.async_get(self.hass)
        old = dev_reg.async_get_or_create(
            config_entry_id=old_entry.entry_id,
            identifiers={("govee", ID)},
            name="H6072 1234",
            model="H6072",
        )
        dev_reg.async_update_device(
            old.id, name_by_user="Dining Floor Lamp", area_id=dining.id if dining else None
        )
        for domain, unique, obj, name, icon in (
            ("light", "a", "dining_floor_lamp", None, None),
            ("select", "b", "dining_floor_lamp_scene", "Moods", "mdi:star"),
            ("switch", "c", "dining_floor_lamp_music_mode", None, "mdi:music-note"),
            ("light", "d", "unrelated_lamp", "Other", None),
        ):
            ent_reg.async_get_or_create(
                domain, "govee", unique, suggested_object_id=obj,
                config_entry=old_entry, device_id=old.id if obj != "unrelated_lamp" else None,
            )
            ent_reg.async_update_entity(f"{domain}.{obj}", name=name, icon=icon)
        return dining

    def librevee_entities(self) -> set[str]:
        reg = er.async_get(self.hass)
        return {e.entity_id for e in reg.entities.values() if e.platform == "librevee"}


class EntityIdsTest(PlatformTestCase):
    async def test_h6072_entities(self) -> None:
        lamp, _ = await self.make("H6072")
        entry = self.add_entry("librevee", unique_id=ID)
        await self.load_platforms(lamp, entry)
        self.assertEqual(self.librevee_entities(), COMMON)
        state = self.hass.states.get("light.test_lamp")
        self.assertEqual(state.state, "on")
        self.assertEqual(state.attributes["segment_count"], 8)
        self.assertEqual(state.attributes["min_color_temp_kelvin"], 2000)
        self.assertEqual(state.attributes["max_color_temp_kelvin"], 9000)
        device = find_device(self.hass, "librevee", ID)
        self.assertEqual(device.model, "H6072")
        self.assertEqual(device.name, "Test Lamp")

    async def test_h60b0_entities_and_attributes(self) -> None:
        lamp, _ = await self.make("H60B0")
        entry = self.add_entry("librevee", unique_id=ID)
        await self.load_platforms(lamp, entry)
        self.assertEqual(self.librevee_entities(), COMMON | ZONES)
        await lamp.async_zone_set("side", on=True, rgb=(255, 0, 0))
        await lamp.async_zone_set("ripple", on=True)
        await self.hass.async_block_till_done()
        side = self.hass.states.get("light.test_lamp_side")
        self.assertEqual(side.state, "on")
        self.assertEqual(side.attributes["rgb_color"], (255, 0, 0))
        self.assertTrue(side.attributes["assumed_state"])
        self.assertEqual(self.hass.states.get("switch.test_lamp_ripple_light").state, "on")
        self.assertEqual(self.hass.states.get("light.test_lamp_ripple").state, "on")
        main = self.hass.states.get("light.test_lamp")
        self.assertEqual(main.attributes["zones"]["side"]["rgb"], [255, 0, 0])
        self.assertEqual(main.attributes["zones"]["ripple"]["on"], True)
        self.assertEqual(main.attributes["zones"]["bottom"]["on"], False)
        self.assertEqual(self.hass.states.get("light.test_lamp_bottom").state, "off")
        bottom = self.hass.states.get("light.test_lamp_bottom")
        self.assertEqual(bottom.attributes["supported_color_modes"], ["color_temp"])

    async def test_unavailable_when_silent_but_connected_sensor_stays(self) -> None:
        lamp, _ = await self.make("H6072", answer=False)
        entry = self.add_entry("librevee", unique_id=ID)
        await self.load_platforms(lamp, entry)
        self.assertEqual(self.hass.states.get("light.test_lamp").state, "unavailable")
        self.assertEqual(self.hass.states.get("binary_sensor.test_lamp_connected").state, "off")


class ServiceTest(PlatformTestCase):
    async def _setup(self, sku: str = "H60B0"):
        lamp, fake = await self.make(sku)
        await self.load_platforms(lamp, self.add_entry("librevee", unique_id=ID))
        return lamp, fake

    async def call(self, service: str, entity: str, **data: Any) -> None:
        await self.hass.services.async_call(
            "librevee", service, {"entity_id": entity, **data}, blocking=True
        )

    async def test_save_rename_apply_delete(self) -> None:
        lamp, fake = await self._setup()
        await self.call("save_look", "light.test_lamp", name="Mine", frames=["33 30 01 01", "33 05 2c 01 03 28"])
        self.assertEqual(self.hass.states.get("light.test_lamp").attributes["looks"], {"snapshot": ["Mine"], "diy": []})
        self.assertEqual(self.hass.states.get("select.test_lamp_snapshot").attributes["options"], ["None", "Mine"])
        await self.call("rename_look", "light.test_lamp", name="Mine", new_name="Yours")
        await self.call("apply_look", "light.test_lamp", name="Yours")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("select.test_lamp_snapshot").state, "Yours")
        from .fake_lamp import until

        self.assertTrue(await until(lambda: fake.frames()))
        self.assertEqual(fake.frames(), [fr.zone_power(1, True), fr.ripple_speed(40)])
        with self.assertRaises(ServiceValidationError):
            await self.call("rename_look", "light.test_lamp", name="Mine", new_name="X")
        await self.call("save_look", "light.test_lamp", name="Other", frames=["33 30 02 01"], kind="diy")
        self.assertEqual(self.hass.states.get("select.test_lamp_diy_scene").attributes["options"], ["None", "Other"])
        shown = self.hass.states.get("select.test_lamp_diy_scene").attributes["previews"]["Other"]  # for the card's tile
        self.assertTrue(shown and all(len(c) == 3 and all(isinstance(x, int) for x in c) for c in shown), shown)
        await self.call("delete_look", "light.test_lamp", name="Yours")
        self.assertEqual(self.hass.states.get("select.test_lamp_snapshot").attributes["options"], ["None"])

    async def test_save_from_current_and_argument_rules(self) -> None:
        lamp, _ = await self._setup()
        await lamp.async_zone_set("ripple", on=True)
        await self.call("save_look", "light.test_lamp", name="Now", from_current=True)
        self.assertIn("Now", lamp.looks.names(ID, "snapshot"))
        await self.call("save_look", "light.test_lamp", name="Now2")  # default: from current
        self.assertIn("Now2", lamp.looks.names(ID, "snapshot"))
        with self.assertRaises(vol.Invalid):  # either frames or from_current
            await self.call("save_look", "light.test_lamp", name="Bad", frames=["33 30 01 01"], from_current=True)
        with self.assertRaises(ServiceValidationError):
            await self.call("save_look", "light.test_lamp", name="Bad", frames=["33 30 01 01" + " 00" * 15 + " 07"])  # wrong XOR
        with self.assertRaises(ServiceValidationError):
            await self.call("save_look", "light.test_lamp", name="None", frames=["33 30 01 01"])

    async def test_set_segments_and_send_frames(self) -> None:
        lamp, fake = await self._setup()
        await self.call("set_segments", "light.test_lamp_side", segments=[0, 3], rgb_color=[0, 255, 0])
        await self.call("send_frames", "light.test_lamp", frames=["33 30 03 00"])
        from .fake_lamp import until

        self.assertTrue(await until(lambda: len(fake.frames()) >= 2))
        self.assertEqual(fake.frames()[0], fr.side_color((0, 255, 0), None, 0x09))
        self.assertEqual(fake.frames()[1], fr.zone_power(3, False))
        colors = self.hass.states.get("light.test_lamp_side").attributes["segment_colors"]
        self.assertEqual((colors[0], colors[1], colors[3]), ([0, 255, 0], None, [0, 255, 0]))

    async def test_a_frame_list_that_would_block_the_lamp_for_long_is_refused(self) -> None:
        lamp, fake = await self._setup()
        with self.assertRaises(vol.Invalid):
            await self.call("send_frames", "light.test_lamp", frames=["33 30 03 00"] * 1201)
        await self.hass.async_block_till_done()
        self.assertEqual(fake.frames(), [])


class WholeLampToZonesTest(PlatformTestCase):
    """A grow-light automation: bottom and side on, then one colour temperature and brightness for the lamp."""

    async def _on(self, *zones: str, **light: Any):
        lamp, fake = await self.make("H60B0")
        await self.load_platforms(lamp, self.add_entry("librevee", unique_id=ID))
        for zone in zones:
            await lamp.async_zone_set(zone, on=True)  # what switch.<lamp>_<zone>_light does
        await lamp.async_turn_on(**light)  # what light.<lamp> does
        await self.hass.async_block_till_done()
        return lamp, fake

    async def test_colour_temperature_and_brightness_reach_every_lit_zone(self) -> None:
        from .fake_lamp import until

        lamp, fake = await self._on("side", "bottom", kelvin=5000, brightness_pct=100)  # bottom after side: side-on would turn the bottom off
        self.assertTrue(await until(lambda: "colorwc" in [m["cmd"] for m in fake.actuations()]))
        # What the lamp gets: both zones on, then the lamp-wide brightness and colour temperature (no zone frames).
        self.assertEqual(fake.frames(), [fr.zone_power(2, True), fr.zone_power(3, True)])
        self.assertEqual([m["cmd"] for m in fake.actuations()][-2:], ["brightness", "colorwc"])
        zones = lamp.state.zones
        self.assertEqual([(zones[z].kelvin, zones[z].brightness) for z in ("side", "bottom")], [(5000, 100)] * 2)
        self.assertEqual((zones["ripple"].on, zones["ripple"].kelvin), (False, None))
        self.assertEqual(self.hass.states.get("light.test_lamp_bottom").attributes["color_temp_kelvin"], 5000)
        self.assertEqual(self.hass.states.get("light.test_lamp_side").attributes["color_mode"], "color_temp")

    async def test_rgb_goes_to_ripple_and_side_not_the_white_bottom(self) -> None:
        lamp, _ = await self._on("ripple", "side", rgb=(255, 0, 0), brightness_pct=40)
        zones = lamp.state.zones
        self.assertEqual([(zones[z].rgb, zones[z].kelvin, zones[z].brightness) for z in ("ripple", "side")], [((255, 0, 0), None, 40)] * 2)
        self.assertEqual((zones["bottom"].rgb, zones["bottom"].kelvin, zones["bottom"].brightness), ((255, 255, 255), 2700, 100))

    async def test_unlit_zone_is_left_alone(self) -> None:
        lamp, _ = await self._on("side", kelvin=4000, brightness_pct=30)
        self.assertEqual((lamp.state.zones["side"].kelvin, lamp.state.zones["side"].brightness), (4000, 30))
        self.assertEqual((lamp.state.zones["bottom"].kelvin, lamp.state.zones["bottom"].brightness), (2700, 100))


class BasicModelTest(PlatformTestCase):
    """H6095 (Star Light Projector Nebula): researched, never run. Power, brightness and colour only."""

    async def _lamp(self):
        lamp, fake = await self.make("H6095")
        await self.load_platforms(lamp, self.add_entry("librevee", unique_id=ID))
        return lamp, fake

    async def test_entities_are_the_basic_set(self) -> None:
        from custom_components.librevee.models import MODELS, lamp_entity_specs

        await self._lamp()
        self.assertEqual(
            self.librevee_entities(),
            {"light.test_lamp", "binary_sensor.test_lamp_connected", "sensor.test_lamp_wi_fi_firmware", "sensor.test_lamp_controller_firmware"},
        )
        self.assertEqual(len(lamp_entity_specs(MODELS["H6095"])), 4)
        main = self.hass.states.get("light.test_lamp")
        self.assertEqual(main.attributes["supported_color_modes"], ["rgb"])
        self.assertEqual(main.attributes["supported_features"], 0)  # no effect list
        self.assertTrue(main.attributes["experimental"])
        self.assertNotIn("segment_count", main.attributes)

    async def test_only_power_brightness_colour_reach_the_lamp(self) -> None:
        from .fake_lamp import until

        lamp, fake = await self._lamp()
        await lamp.async_turn_on(brightness_pct=60, rgb=(255, 0, 0))
        self.assertTrue(await until(lambda: "colorwc" in [m["cmd"] for m in fake.actuations()]))
        self.assertEqual(fake.frames(), [])  # nothing but LAN brightness and colour messages
        self.assertEqual({m["cmd"] for m in fake.actuations()} - {"turn"}, {"brightness", "colorwc"})
        await self.hass.async_block_till_done()
        main = self.hass.states.get("light.test_lamp")
        self.assertEqual((main.attributes["rgb_color"], main.attributes["color_mode"]), ((255, 0, 0), "rgb"))
        self.assertEqual(lamp.catalogue.scenes, [])  # no scene list is downloaded

    async def test_status_white_is_shown_as_colour(self) -> None:
        lamp, _ = await self._lamp()
        lamp._handle_status({"onOff": 1, "brightness": 50, "colorTemInKelvin": 4000, "color": {"r": 9, "g": 8, "b": 7}})
        self.assertEqual((lamp.state.kelvin, lamp.state.rgb), (None, (9, 8, 7)))

    async def test_services_and_ws_refuse_it(self) -> None:
        from unittest.mock import MagicMock

        from custom_components.librevee.effects import ws_api as fx_ws
        from custom_components.librevee.light import LibreveeLampLight, _lamp_service

        from .ws_call import call_ws, error_code

        lamp, fake = await self._lamp()
        call = MagicMock(data={"frames": ["33 30 01 01"]})
        for name in ("send_frames", "set_segments", "save_look"):
            with self.assertRaises(ServiceValidationError):
                await _lamp_service(f"async_{name}")(LibreveeLampLight(lamp), call)
        conn = await call_ws(self.hass, fx_ws.ws_preview_start, type="librevee/preview/start", entity_id="light.test_lamp", item={"type": "scene", "name": "x"})
        self.assertEqual(error_code(conn), "unsupported_lamp")
        self.assertEqual(fake.frames(), [])

    def test_flow_marks_it_untested(self) -> None:
        from custom_components.librevee.models import MODELS

        self.assertFalse(MODELS["H6095"].verified)
        self.assertTrue(MODELS["H6072"].verified and MODELS["H60B0"].verified)


class MigrationTest(PlatformTestCase):
    async def test_snapshot_reads_name_area_and_customised_entities(self) -> None:
        dining = self.build_old_device()
        snap = collect_govee_snapshot(self.hass, ID)
        self.assertEqual(snap["name"], "Dining Floor Lamp")
        self.assertEqual(snap["area_id"], dining.id)
        self.assertCountEqual(
            snap["entities"],
            [
                {"domain": "select", "suffix": "scene", "name": "Moods", "icon": "mdi:star"},
                {"domain": "switch", "suffix": "music_mode", "name": None, "icon": "mdi:music-note"},
            ],
        )
        self.assertIsNone(collect_govee_snapshot(self.hass, "FF:FF"))

    async def test_copied_onto_the_new_device_and_entities(self) -> None:
        dining = self.build_old_device()
        snap = collect_govee_snapshot(self.hass, ID)
        lamp, _ = await self.make("H6072")
        lamp.name = snap["name"]
        entry = self.add_entry("librevee", unique_id=ID)
        # as __init__ does: device first, then area, platforms, then entity names/icons
        dr.async_get(self.hass).async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={("librevee", ID)},
            manufacturer="Govee",
            model="H6072",
            name=lamp.name,
        )
        apply_device_snapshot(self.hass, ID, snap)
        await self.load_platforms(lamp, entry)
        self.assertEqual(apply_entity_snapshot(self.hass, ID, snap), 2)
        # new entity ids follow the copied device name
        reg = er.async_get(self.hass)
        device = find_device(self.hass, "librevee", ID)
        self.assertEqual(device.name, "Dining Floor Lamp")
        self.assertEqual(device.area_id, dining.id)
        scene = reg.async_get("select.dining_floor_lamp_scene")
        self.assertEqual((scene.name, scene.icon), ("Moods", "mdi:star"))
        music = reg.async_get("switch.dining_floor_lamp_music_mode")
        self.assertEqual((music.name, music.icon), (None, "mdi:music-note"))
        self.assertIsNone(reg.async_get("light.dining_floor_lamp").name)

    async def test_existing_area_is_not_overwritten(self) -> None:
        self.build_old_device()
        snap = collect_govee_snapshot(self.hass, ID)
        entry = self.add_entry("librevee", unique_id=ID)
        dev_reg = dr.async_get(self.hass)
        new = dev_reg.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={("librevee", ID)}, name="x"
        )
        kitchen = ar.async_get(self.hass).async_create("Kitchen")
        dev_reg.async_update_device(new.id, area_id=kitchen.id)
        apply_device_snapshot(self.hass, ID, snap)
        self.assertEqual(dev_reg.async_get(new.id).area_id, kitchen.id)

    async def test_nothing_to_copy(self) -> None:
        self.assertIsNone(collect_govee_snapshot(self.hass, ID))
        self.assertEqual(apply_entity_snapshot(self.hass, ID, None), 0)
        apply_device_snapshot(self.hass, ID, None)


class SetupAndFlowTest(PlatformTestCase):
    """`_async_setup_lamp` (platform forwarding stubbed) and the lamp steps of the config flow."""

    def share_client(self) -> None:
        from custom_components.librevee.lan import DATA_LAN

        self.hass.data[DATA_LAN] = [self.client, 1]  # the test owns the client's lifetime

    async def test_setup_copies_old_device_once_and_unload_is_clean(self) -> None:
        from unittest.mock import AsyncMock, patch

        import custom_components.librevee as integration
        from custom_components.librevee.lamp import LibreveeLamp

        dining = self.build_old_device()
        self.share_client()
        fake_lamp, fake = await self.make("H6072", start=False)
        self._lamps.clear()  # `_async_setup_lamp` builds its own lamp
        entry = self.add_entry(
            "librevee",
            unique_id=ID,
            data={
                "host": fake.ip,
                "device_id": ID,
                "sku": "H6072",
                "name": "Whatever",
                "versions": {},
                "migration": None,
            },
        )
        forward = AsyncMock()
        card = AsyncMock()
        with (
            patch.object(integration, "_async_register_card", card),
            patch.object(self.hass.config_entries, "async_forward_entry_setups", forward),
            patch.object(
                self.hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)
            ),
        ):
            self.assertTrue(await integration._async_setup_lamp(self.hass, entry))
            lamp = entry.runtime_data
            self.assertIsInstance(lamp, LibreveeLamp)
            self.assertEqual(lamp.name, "Dining Floor Lamp")
            device = find_device(self.hass, "librevee", ID)
            self.assertEqual((device.name, device.area_id), ("Dining Floor Lamp", dining.id))
            self.assertTrue(lamp.state.migrated)
            self.assertEqual(forward.await_args.args[1], integration.LAMP_PLATFORMS)
            card.assert_awaited_once_with(self.hass, integration.CARD_LIGHT_URL)
            self.assertEqual(fake.actuations(), [])  # setting up never actuates
            self.assertTrue(await integration.async_unload_entry(self.hass, entry))

    async def test_flow_by_ip_then_name_with_old_name_offered(self) -> None:
        from custom_components.librevee.config_flow import LibreveeConfigFlow

        self.build_old_device()
        self.share_client()
        fake = await self._fake_for_flow()
        flow = LibreveeConfigFlow()
        flow.hass = self.hass
        flow.context = {"source": "user"}
        menu = await flow.async_step_user()
        self.assertEqual(menu["type"].value, "menu")
        form = await flow.async_step_ip({"host": "127.0.0.77"})
        self.assertEqual(form["errors"], {"base": "cannot_connect"})
        form = await flow.async_step_ip({"host": fake.ip})
        self.assertEqual(form["step_id"], "name")
        self.assertEqual(
            next(iter(form["data_schema"].schema)).default(), "Dining Floor Lamp"
        )
        result = await flow.async_step_name({"name": "Floor Lamp"})
        self.assertEqual(result["type"].value, "create_entry")
        self.assertEqual(result["data"]["device_id"], ID)
        self.assertEqual(result["data"]["sku"], "H6072")
        self.assertEqual(result["data"]["name"], "Floor Lamp")
        self.assertEqual(result["data"]["migration"]["name"], "Dining Floor Lamp")

    async def _fake_for_flow(self):
        from .fake_lamp import FakeLamp

        fake = FakeLamp(self.ports, ip="127.0.0.5", device_id=ID, sku="H6072")
        await fake.start()
        self._fakes.append(fake)
        return fake

    async def test_flow_lists_found_lamps_and_skips_configured(self) -> None:
        from unittest.mock import AsyncMock, patch

        from custom_components.librevee.config_flow import MANUAL, LibreveeConfigFlow
        from custom_components.librevee.lan import LanDevice

        self.share_client()
        found = {
            "A": LanDevice(ip="10.0.0.1", device_id="A", sku="H60B0"),
            ID: LanDevice(ip="10.0.0.2", device_id=ID, sku="H6072"),
        }
        self.add_entry("librevee", unique_id=ID)
        flow = LibreveeConfigFlow()
        flow.hass = self.hass
        flow.context = {"source": "user"}
        with patch.object(self.client, "async_scan", AsyncMock(return_value=found)):
            form = await flow.async_step_lamp()
        options = form["data_schema"].schema["device"].container
        self.assertEqual(set(options), {"A", MANUAL})
