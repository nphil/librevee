"""Regressions from the review of the lamp code: identity, shared state, queue keys, looks,
segments, effects, service routing and legacy entity ids."""

from __future__ import annotations

import asyncio
import socket
from unittest.mock import MagicMock, patch

from homeassistant.config_entries import ConfigEntries
from homeassistant.exceptions import ConfigEntryNotReady, ServiceValidationError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.entity import Entity

import custom_components.librevee as integration
from custom_components.librevee import frames as fr
from custom_components.librevee import lan
from custom_components.librevee.light import LibreveeLampLight, _lamp_service
from custom_components.librevee.migration import async_assign_entity_ids, find_device
from custom_components.librevee.lamp import approx_rgb
from custom_components.librevee.models import MODELS, lamp_entity_specs

from .fake_lamp import FakeLamp, until
from .lamp_harness import LampTestCase
from .test_lamp_platform import ID, PlatformTestCase
from .test_lan import LanTestBase


def hexes(frames: list[bytes]) -> list[str]:
    return [f.hex() for f in frames]


def frame(hex_body: str) -> bytes:
    """A valid 20-byte frame: the bytes given, zero padded, with the XOR checksum."""
    return fr.xor_frame(bytes.fromhex(hex_body).ljust(19, b"\x00"))


class IdentityTest(LanTestBase):
    async def test_a_different_device_at_the_address_gets_no_commands(self) -> None:
        fake = await self.fake(ip="127.0.0.1", device_id="BB:99", sku="H6072")
        lamp = await self.lan_lamp(device_id="AA:01", poll_interval=60)
        lamp.send_message(msg_turn_on())
        await asyncio.sleep(0.6)
        self.assertFalse(lamp.connected)
        self.assertEqual(fake.actuations(), [])
        self.assertEqual(fake.commands("devStatus"), [])  # a status reply could not be trusted either
        # the real lamp takes the address over: the queued command now goes out
        fake.device_id = "AA:01"
        lamp.request_status()
        self.assertTrue(await until(lambda: len(fake.actuations()) == 1))
        self.assertTrue(await until(lambda: lamp.connected))

    async def test_device_swapped_while_connected_stops_writes(self) -> None:
        fake = await self.fake(ip="127.0.0.1", device_id="AA:01", sku="H6072")
        lamp = await self.lan_lamp(device_id="AA:01", poll_interval=60)
        self.assertTrue(await lamp.async_wait_first_reply(2))
        self.assertTrue(lamp.connected)
        fake.device_id = "BB:99"
        self.client._send_scan(["127.0.0.1"])
        self.assertTrue(await until(lambda: not lamp.connected))
        lamp.send_message(msg_turn_on())
        await asyncio.sleep(0.4)
        self.assertEqual(fake.actuations(), [])

    async def test_scan_reply_from_another_address_is_routed_by_device_id(self) -> None:
        seen: list[lan.LanDevice] = []
        await self.fake(ip="127.0.0.2", device_id="AA:01", sku="H6072")
        lamp = await self.lan_lamp(
            ip="127.0.0.9", device_id="AA:01", poll_interval=60, on_seen=seen.append
        )
        await self.client.async_scan(0.4, ["127.0.0.2"])
        self.assertTrue(any(d.ip == "127.0.0.2" for d in seen))
        self.assertFalse(lamp.connected)  # heard of, not verified at the old address


def msg_turn_on() -> dict:
    return lan.msg_turn(True)


class SharedClientTest(LampTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.hass.config_entries = ConfigEntries(self.hass, {})

    def factory(self):
        calls = []

        def make(interfaces=()):
            client = self.ports.client()
            real_start = client.async_start

            async def counted() -> None:
                calls.append(1)
                await asyncio.sleep(0.05)  # a slow start: concurrent callers must wait for it
                await real_start()

            client.async_start = counted
            return client

        return make, calls

    async def test_concurrent_acquire_shares_one_started_client(self) -> None:
        make, calls = self.factory()
        with patch.object(lan, "LanClient", make):
            clients = await asyncio.gather(*(lan.async_acquire_client(self.hass) for _ in range(4)))
            self.assertEqual(len({id(c) for c in clients}), 1)
            self.assertEqual(len(calls), 1)
            self.assertTrue(clients[0].started)
            self.assertEqual(self.hass.data[lan.DATA_LAN][1], 4)
            for _ in range(3):
                await lan.async_release_client(self.hass)
            self.assertTrue(clients[0].started)
            await lan.async_release_client(self.hass)
        self.assertFalse(clients[0].started)
        self.assertNotIn(lan.DATA_LAN, self.hass.data)

    async def test_failed_start_leaves_nothing_behind_and_can_be_retried(self) -> None:
        blocker = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        blocker.bind(("", 0))  # plain bind: the lamp client cannot share this port
        busy = blocker.getsockname()[1]
        try:
            clients = []
            real = lan.LanClient

            def make(interfaces=()):
                client = real(
                    listen_port=busy, scan_port=self.ports.scan, command_port=self.ports.command,
                    multicast_group=None, bind_host="127.0.0.1",
                )
                clients.append(client)
                return client

            with patch.object(lan, "LanClient", make):
                with self.assertRaises(OSError):
                    await lan.async_acquire_client(self.hass)
                self.assertNotIn(lan.DATA_LAN, self.hass.data)
                self.assertFalse(clients[0].started)
                blocker.close()
                client = await lan.async_acquire_client(self.hass)
                self.assertTrue(client.started)
                await lan.async_release_client(self.hass)
        finally:
            blocker.close()

    async def test_setup_waits_and_config_flow_explains_when_the_port_is_taken(self) -> None:
        entry = MagicMock(data={}, options={})
        with patch.object(integration, "async_acquire_client", side_effect=OSError("in use")):
            with self.assertRaises(ConfigEntryNotReady):
                await integration._async_setup_lamp(self.hass, entry)

        from custom_components.librevee.config_flow import LibreveeConfigFlow

        flow = LibreveeConfigFlow()
        flow.hass = self.hass
        flow.context = {"source": "user"}
        with patch.object(flow, "_async_scan", side_effect=OSError("in use")):
            self.assertEqual((await flow.async_step_lamp())["reason"], "cannot_listen")
            form = await flow.async_step_ip({"host": "127.0.0.9"})
            self.assertEqual(form["errors"], {"base": "cannot_listen"})


class LooksStoreTest(LampTestCase):
    async def test_concurrent_setups_get_the_same_loaded_store(self) -> None:
        self.hass.data.pop("librevee_looks", None)
        stores = await asyncio.gather(*(integration._async_get_looks(self.hass) for _ in range(3)))
        self.assertEqual(len({id(s) for s in stores}), 1)
        await stores[0].async_save("A", "snapshot", "Mine", [frame("33300101")])
        again = await integration._async_get_looks(self.hass)
        self.assertEqual(again.names("A", "snapshot"), ["Mine"])


class QueueKeyTest(LampTestCase):
    async def test_colour_plus_brightness_is_not_swallowed_by_a_later_colour(self) -> None:
        lamp, fake = await self.make("H60B0")
        await lamp.async_zone_set("side", on=True, rgb=(10, 10, 10))
        await lamp.async_zone_set("side", rgb=(1, 2, 3), brightness_pct=30)
        await lamp.async_zone_set("side", rgb=(9, 9, 9))
        await self.flush(fake, 3)
        got = hexes(fake.frames())
        self.assertIn(fr.side_brightness(30, 0xFF).hex(), got)
        self.assertEqual(got[-1], fr.side_color((9, 9, 9), None, 0xFF).hex())

    async def test_slider_drags_still_coalesce(self) -> None:
        lamp, fake = await self.make("H60B0")
        await lamp.async_zone_set("side", on=True)
        for pct in (10, 20, 30, 40):
            await lamp.async_zone_set("side", brightness_pct=pct)
        await self.flush(fake, 2)
        await asyncio.sleep(0.4)
        brightness = [f for f in fake.frames() if f[:5] == b"\x33\x05\x2c\x02\x02"]
        self.assertEqual([f[5] for f in brightness], [40])


class LookStateTest(LampTestCase):
    SIDE = "ffae54"

    def look_frames(self) -> list[bytes]:
        return [
            fr.master_brightness(57),
            fr.zone_power(3, False),
            fr.zone_power(1, True),
            fr.zone_power(2, True),
            fr.ripple_speed(40),
            frame("33052c050301" + self.SIDE * 4),  # the app's per-slot form, slots 0-3
            frame("33052c050302" + self.SIDE * 4),
            frame("33052c0502" + "34" * 8),
        ]

    async def test_applying_a_look_updates_the_model(self) -> None:
        lamp, fake = await self.make("H60B0")
        await lamp.async_zone_set("bottom", on=True)
        await lamp.async_save_look("Cosy", self.look_frames())
        await lamp.async_apply_look("snapshot", "Cosy")
        s = lamp.state
        self.assertEqual(
            (lamp.zone_is_on("ripple"), lamp.zone_is_on("side"), lamp.zone_is_on("bottom")),
            (True, True, False),
        )
        self.assertEqual((s.brightness, s.ripple_speed), (57, 40))
        self.assertTrue(all(seg.rgb == (255, 174, 84) and seg.brightness == 52 for seg in s.segments))

    async def test_state_saved_from_a_look_rebuilds_the_same_state(self) -> None:
        lamp, _ = await self.make("H60B0")
        await lamp.async_save_look("Cosy", self.look_frames())
        await lamp.async_apply_look("snapshot", "Cosy")
        lamp.state.active = None
        mask = lamp.segment_mask(list(range(8)))
        self.assertEqual(
            hexes(lamp._segment_override_frames()),
            hexes([fr.side_color((255, 174, 84), None, mask), fr.side_brightness(52, mask)]),
        )
        frames = lamp.snapshot_frames()
        # a fresh model that receives the rebuilt frames ends up identical
        other, _ = await self.make("H60B0", device_id="AA:BB:CC:DD:EE:FF:00:22")
        other._interpret_frames(frames)
        # an all-segments override is the whole ring, so it comes back as the ring's colour
        side = other.state.zones["side"]
        self.assertEqual((side.rgb, side.brightness), ((255, 174, 84), 52))
        self.assertEqual((other.state.brightness, other.state.ripple_speed), (57, 40))
        self.assertEqual(
            [other.zone_is_on(z) for z in ("ripple", "side", "bottom")], [True, True, False]
        )

    async def test_unreadable_frames_make_zone_power_unknown(self) -> None:
        lamp, _ = await self.make("H60B0")
        await lamp.async_zone_set("side", on=True)
        await lamp.async_send_frames([frame("337f01")])
        self.assertIsNone(lamp.zone_is_on("side"))
        self.assertIsNone(lamp.zone_is_on("ripple"))

    async def test_scene_frames_do_not_disturb_known_state(self) -> None:
        lamp, _ = await self.make("H60B0")
        await lamp.async_zone_set("ripple", on=True)
        lamp._interpret_frames([frame("a3000102"), frame("33050492")])
        self.assertTrue(lamp.zone_is_on("ripple"))


class SegmentSnapshotTest(LampTestCase):
    async def test_h60b0_segments_keep_colour_white_and_brightness(self) -> None:
        lamp, _ = await self.make("H60B0")
        await lamp.async_zone_set("side", on=True, rgb=(5, 6, 7), brightness_pct=80)
        await lamp.async_set_segments([0, 1], rgb=(255, 0, 0))
        await lamp.async_set_segments([2], kelvin=3000)
        await lamp.async_set_segments([3], brightness_pct=40)
        got = hexes(lamp.snapshot_frames())
        base = got.index(fr.side_color((5, 6, 7), None, 0xFF).hex())
        for wanted in (
            fr.side_color((255, 0, 0), None, 0x03),
            fr.side_color(approx_rgb(3000), 3000, 0x04),
            fr.side_brightness(40, 0x08),
        ):
            self.assertGreater(got.index(wanted.hex()), base)  # overrides come after the base
        # a whole-ring colour replaces the overrides
        await lamp.async_zone_set("side", rgb=(0, 0, 255))
        self.assertTrue(all(seg.rgb is None and seg.kelvin is None for seg in lamp.state.segments))
        self.assertEqual(lamp.state.segments[3].brightness, 40)  # brightness is separate

    async def test_h6072_base_colour_is_always_included(self) -> None:
        lamp, _ = await self.make("H6072")
        await lamp.async_set_segments([0], rgb=(255, 0, 0))
        await lamp.async_set_segments([1], rgb=(0, 0, 255), brightness_pct=30)
        got = hexes(lamp.snapshot_frames())
        base = lamp.h6072_color_frame(lamp.state.rgb, lamp.state.kelvin, lamp.all_segments_mask).hex()
        self.assertEqual(got[1], base)
        self.assertIn(fr.segments_color((255, 0, 0), None, (0, 0, 0), 0x80).hex(), got)
        self.assertIn(fr.segments_brightness(30, 0x40).hex(), got)
        await lamp.async_turn_on(rgb=(1, 2, 3))
        self.assertTrue(all(seg.rgb is None and seg.kelvin is None for seg in lamp.state.segments))


class EffectTest(LampTestCase):
    async def test_unknown_effect_has_no_side_effects(self) -> None:
        lamp, fake = await self.make("H6072")
        await lamp.async_turn_off()
        await self.flush(fake, 1)
        light = LibreveeLampLight(lamp)
        level = lamp.state.brightness
        with self.assertRaises(ServiceValidationError):
            await light.async_turn_on(effect="Nope", brightness=200)
        await asyncio.sleep(0.4)
        self.assertEqual(len(fake.actuations()), 1)  # only the turn-off
        self.assertFalse(lamp.state.power)
        self.assertEqual(lamp.state.brightness, level)


class ServiceRoutingTest(PlatformTestCase):
    async def test_device_target_runs_whole_lamp_services_once_and_heater_is_rejected(self) -> None:
        lamp, fake = await self.make("H60B0")
        await self.load_platforms(lamp, self.add_entry("librevee", unique_id=ID))
        device = find_device(self.hass, "librevee", ID)
        frames = ["33 30 03 00"]
        await self.hass.services.async_call(
            "librevee", "send_frames", {"device_id": device.id, "frames": frames}, blocking=True
        )
        await self.hass.services.async_call(
            "librevee", "set_segments",
            {"device_id": device.id, "segments": [1], "rgb_color": [1, 2, 3]}, blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertTrue(await until(lambda: len(fake.frames()) >= 2))
        await asyncio.sleep(0.4)
        got = fake.frames()
        self.assertEqual(sum(1 for f in got if f == fr.zone_power(3, False)), 1)
        self.assertEqual(sum(1 for f in got if f[:5] == b"\x33\x05\x2c\x02\x01"), 1)

        heater = Entity()
        heater.entity_id = "light.heater_night"
        handler = _lamp_service("async_send_frames")
        with self.assertRaises(ServiceValidationError):
            await handler(heater, MagicMock(data={"frames": frames}))


class LegacyEntityIdTest(PlatformTestCase):
    async def setUp_lamp(self, sku: str):
        await ir.async_load(self.hass)
        lamp, _ = await self.make(sku)
        entry = self.add_entry("librevee", unique_id=ID)
        areas = ar.async_get(self.hass)
        area = areas.async_get_area_by_name("Dining Room") or areas.async_create("Dining Room")
        dev_reg = dr.async_get(self.hass)
        device = dev_reg.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={("librevee", ID)}, name="Dining Room Floor Lamp"
        )
        dev_reg.async_update_device(device.id, area_id=area.id)
        return lamp, entry, device

    def expected(self, sku: str, base: str) -> set[str]:
        return {
            f"{domain}.{base}_{suffix}" if suffix else f"{domain}.{base}"
            for domain, _, suffix in lamp_entity_specs(MODELS[sku])
        }

    async def assign(self, entry, device, pending=None):
        return async_assign_entity_ids(
            self.hass,
            config_entry_id=entry.entry_id,
            lamp_device_id=ID,
            registry_device_id=device.id,
            name="Dining Room Floor Lamp",
            specs=lamp_entity_specs(MODELS[self._sku]),
            pending=pending or {},
        )

    async def test_ids_are_the_legacy_ones_even_with_an_area(self) -> None:
        for sku in ("H6072", "H60B0"):
            with self.subTest(sku=sku):
                self._sku = sku
                lamp, entry, device = await self.setUp_lamp(sku)
                self.assertEqual(await self.assign(entry, device), {})
                await self.load_platforms(lamp, entry)
                self.assertEqual(self.librevee_entities(), self.expected(sku, "dining_room_floor_lamp"))
                self.assertIsNotNone(self.hass.states.get("light.dining_room_floor_lamp"))
                await self._reset(entry)

    async def _reset(self, entry) -> None:
        er.async_get(self.hass).async_clear_config_entry(entry.entry_id)
        dr.async_get(self.hass).async_clear_config_entry(entry.entry_id)
        for lamp in self._lamps:
            await lamp.async_stop()
        for fake in self._fakes:
            fake.stop()
        self._lamps.clear()
        self._fakes.clear()
        await self.hass.async_block_till_done()
        for entity_id in list(self.hass.states.async_entity_ids()):
            self.hass.states.async_remove(entity_id)

    async def test_an_occupied_id_is_reported_not_worked_around_and_fixed_later(self) -> None:
        self._sku = "H6072"
        lamp, entry, device = await self.setUp_lamp("H6072")
        ent_reg = er.async_get(self.hass)
        old = ent_reg.async_get_or_create(
            "light", "govee", "old-uid", suggested_object_id="dining_room_floor_lamp"
        )
        self.assertEqual(old.entity_id, "light.dining_room_floor_lamp")
        waiting = await self.assign(entry, device)
        self.assertEqual(waiting, {f"{ID}_light": "light.dining_room_floor_lamp"})
        mine = ent_reg.async_get_entity_id("light", "librevee", f"{ID}_light")
        self.assertNotEqual(mine, "light.dining_room_floor_lamp")
        self.assertIsNotNone(
            ir.async_get(self.hass).async_get_issue("librevee", f"entity_ids_taken_{ID}")
        )
        # the other entities still got their ids
        self.assertEqual(
            ent_reg.async_get_entity_id("select", "librevee", f"{ID}_scene"),
            "select.dining_room_floor_lamp_scene",
        )
        ent_reg.async_remove(old.entity_id)
        self.assertEqual(await self.assign(entry, device, waiting), {})
        self.assertEqual(
            ent_reg.async_get_entity_id("light", "librevee", f"{ID}_light"),
            "light.dining_room_floor_lamp",
        )
        self.assertIsNone(
            ir.async_get(self.hass).async_get_issue("librevee", f"entity_ids_taken_{ID}")
        )

    async def test_an_id_the_user_changed_is_left_alone(self) -> None:
        self._sku = "H6072"
        lamp, entry, device = await self.setUp_lamp("H6072")
        ent_reg = er.async_get(self.hass)
        await self.assign(entry, device)
        ent_reg.async_update_entity("light.dining_room_floor_lamp", new_entity_id="light.mine")
        await self.assign(entry, device)
        self.assertEqual(ent_reg.async_get_entity_id("light", "librevee", f"{ID}_light"), "light.mine")
