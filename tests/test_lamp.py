"""Lamp state model and commands against a fake lamp and a real Home Assistant core."""

from __future__ import annotations

import asyncio
import base64
from unittest.mock import AsyncMock, patch

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.storage import Store

from custom_components.librevee import frames as fr
from custom_components.librevee.button import LampRefreshScenes
from custom_components.librevee.light import LibreveeLampLight, LibreveeZoneLight
from custom_components.librevee.number import LampMusicSensitivity, LampRippleFlow
from custom_components.librevee.looks import LooksStore
from custom_components.librevee.scenes import SceneCatalogue
from custom_components.librevee.select import LampLookSelect, LampMusicSelect, LampSceneSelect
from custom_components.librevee.switch import LampGradientSwitch, LampMusicSwitch, LampZoneSwitch

from .fake_lamp import until
from .lamp_harness import LampTestCase, store_key
from .test_lamp_frames import APP_SCENE_SELECT, APP_SCENE_STREAM

ID = "AA:BB:CC:DD:EE:FF:00:11"


def hexes(frames: list[bytes]) -> list[str]:
    return [f.hex() for f in frames]


def on_zones(lamp) -> set[str]:
    return {z for z in ("ripple", "side", "bottom") if lamp.state.zones[z].on}


class ZoneTest(LampTestCase):
    async def test_two_of_three_rule_is_mirrored(self) -> None:
        lamp, _ = await self.make("H60B0")
        await lamp.async_zone_set("ripple", on=True)
        await lamp.async_zone_set("side", on=True)
        self.assertEqual(on_zones(lamp), {"ripple", "side"})
        await lamp.async_zone_set("bottom", on=True)  # the lamp drops the ripple
        self.assertEqual(on_zones(lamp), {"side", "bottom"})
        await lamp.async_zone_set("ripple", on=True)  # the lamp drops the bottom light
        self.assertEqual(on_zones(lamp), {"side", "ripple"})
        await lamp.async_zone_set("side", on=False)
        await lamp.async_zone_set("bottom", on=True)
        self.assertEqual(on_zones(lamp), {"ripple", "bottom"})
        await lamp.async_zone_set("side", on=True)  # H60B0 0x0100B9F4 drops bottom
        self.assertEqual(on_zones(lamp), {"ripple", "side"})
        await lamp.async_zone_set("bottom", on=True)
        await lamp.async_zone_set("side", on=False)
        self.assertEqual(on_zones(lamp), {"bottom"})
        for _ in range(3):
            self.assertLessEqual(len(on_zones(lamp)), 2)

    async def test_switch_and_light_share_one_state(self) -> None:
        lamp, _ = await self.make("H60B0")
        for zone in ("ripple", "side", "bottom"):
            self.assertIsNone(LampZoneSwitch(lamp, zone).is_on)  # never set: unknown, not "off"
        for zone in ("ripple", "side", "bottom"):
            switch, light = LampZoneSwitch(lamp, zone), LibreveeZoneLight(lamp, zone)
            await switch.async_turn_on()
            self.assertTrue(switch.is_on)
            self.assertEqual(light.is_on, switch.is_on)
            await light.async_turn_off()
            self.assertFalse(switch.is_on)
            self.assertEqual(light.is_on, switch.is_on)
        a, b, c = (LampZoneSwitch(lamp, z) for z in ("ripple", "bottom", "side"))
        await a.async_turn_on()
        await b.async_turn_on()
        self.assertTrue(a.is_on and b.is_on)  # two zones (Govee's "upper and lower") stay on
        await c.async_turn_off()
        await a.async_turn_off()
        await c.async_turn_on()
        await b.async_turn_on()
        self.assertTrue(c.is_on and b.is_on)  # side + bottom, the grow-light pair
        await a.async_turn_on()
        self.assertFalse(b.is_on)  # a third zone on: the lamp drops the bottom
        self.assertTrue(a.is_on and c.is_on)

    async def test_zone_frames(self) -> None:
        lamp, fake = await self.make("H60B0")
        await lamp.async_turn_on()
        await lamp.async_zone_set("ripple", on=True)
        await lamp.async_zone_set("ripple", brightness_pct=40)  # only the brightness frame
        await lamp.async_zone_set("ripple", rgb=(255, 0, 0), brightness_pct=70)
        await lamp.async_zone_set("bottom", kelvin=9000)  # clamped
        await lamp.async_zone_set("side", rgb=(1, 2, 3))
        await self.flush(fake, 6)
        sent = [m for m in fake.actuations() if m["cmd"] == "ptReal"]
        got = [[base64.b64decode(c).hex() for c in m["data"]["command"]] for m in sent]
        self.assertEqual(got[0], hexes([fr.zone_power(1, True)]))
        self.assertEqual(got[1], hexes([fr.ripple_brightness(40)]))
        self.assertEqual(got[2], hexes([fr.ripple_color((255, 0, 0), None), fr.ripple_brightness(70)]))
        self.assertEqual(
            got[3], hexes([fr.zone_power(3, True), fr.bottom_color_temp(6500)])
        )
        self.assertEqual(got[4][0], fr.zone_power(2, True).hex())
        self.assertEqual(got[4][1], fr.side_color((1, 2, 3), None, 0xFF).hex())

    async def test_bottom_is_white_only_and_h6072_has_no_zones(self) -> None:
        lamp, _ = await self.make("H60B0")
        with self.assertRaises(ServiceValidationError):
            await lamp.async_zone_set("bottom", rgb=(1, 2, 3))
        plain, _ = await self.make("H6072", device_id="AA:01")
        with self.assertRaises(ServiceValidationError):
            await plain.async_zone_set("ripple", on=True)

    async def test_zone_on_while_lamp_is_off_turns_it_on_first(self) -> None:
        lamp, fake = await self.make("H60B0")
        await lamp.async_turn_off()
        await lamp.async_zone_set("side", on=True)
        await self.flush(fake, 2)
        # the queued "off" is superseded by the "on"; the zone frame follows it
        self.assertEqual([m["cmd"] for m in fake.actuations()], ["turn", "ptReal"])
        self.assertEqual(fake.actuations()[0]["data"]["value"], 1)

    async def test_ripple_speed(self) -> None:
        lamp, fake = await self.make("H60B0")
        number = LampRippleFlow(lamp)
        await number.async_set_native_value(40)
        await self.flush(fake, 1)
        self.assertEqual(fake.frames(), [fr.ripple_speed(40)])
        self.assertEqual(number.native_value, 40)


class RestoreTest(LampTestCase):
    async def test_restore_sends_nothing_to_the_lamp(self) -> None:
        saved = {
            "power": True,
            "brightness": 42,
            "rgb": [1, 2, 3],
            "kelvin": None,
            "active": {"kind": "scene", "name": "Sunrise"},
            "zones": {
                "ripple": {"on": True, "brightness": 30, "rgb": [9, 9, 9], "kelvin": None},
                "side": {"on": True, "brightness": 60, "rgb": [255, 0, 0], "kelvin": None},
                "bottom": {"on": False, "brightness": 100, "rgb": [255, 255, 255], "kelvin": 3000},
            },
            "ripple_speed": 77,
            "music_on": True,
            "music_mode": "Rhythm",
            "music_sensitivity": 10,
            "segments": [],
            "migrated": True,
        }
        await Store(self.hass, 1, store_key(ID)).async_save(saved)
        lamp, fake = await self.make("H60B0")
        await asyncio.sleep(0.6)
        self.assertEqual(fake.actuations(), [])
        self.assertEqual(lamp.state.ripple_speed, 77)
        self.assertEqual(on_zones(lamp), {"ripple", "side"})
        self.assertEqual(lamp.state.zones["side"].rgb, (255, 0, 0))
        self.assertTrue(LampZoneSwitch(lamp, "side").is_on)
        self.assertEqual(LampMusicSelect(lamp).current_option, "Rhythm")
        self.assertEqual(LampMusicSensitivity(lamp).native_value, 10)

    async def test_state_survives_a_restart(self) -> None:
        lamp, fake = await self.make("H60B0")
        await lamp.async_zone_set("side", on=True, rgb=(5, 6, 7))
        await lamp.async_stop()
        again, fake2 = await self.make("H60B0", device_id=ID)
        self.assertEqual(again.state.zones["side"].rgb, (5, 6, 7))
        self.assertTrue(again.state.zones["side"].on)


class StatusTest(LampTestCase):
    async def test_h6072_follows_devstatus(self) -> None:
        lamp, fake = await self.make("H6072")
        fake.status.update(onOff=0, brightness=33, color={"r": 7, "g": 8, "b": 9})
        lamp._lan.request_status()
        self.assertTrue(await until(lambda: lamp.state.brightness == 33))
        self.assertEqual(lamp.state.power, False)
        self.assertEqual(lamp.state.rgb, (7, 8, 9))
        light = LibreveeLampLight(lamp)
        self.assertEqual(light.extra_state_attributes["state_source"], "devStatus")
        self.assertFalse(light.assumed_state)

    async def test_h60b0_devstatus_only_bootstraps_power(self) -> None:
        lamp, fake = await self.make("H60B0")
        self.assertTrue(lamp.state.power)  # first reply said on
        fake.status.update(onOff=0, brightness=5)
        lamp._lan.request_status()
        await asyncio.sleep(0.3)
        self.assertTrue(lamp.state.power)
        self.assertEqual(lamp.state.brightness, 100)
        light = LibreveeLampLight(lamp)
        self.assertEqual(light.extra_state_attributes["state_source"], "last_set")
        self.assertTrue(light.assumed_state)

    async def test_unavailable_when_silent(self) -> None:
        lamp, fake = await self.make("H6072", answer=False)
        self.assertFalse(lamp.connected)
        self.assertFalse(LibreveeLampLight(lamp).available)

    async def test_whole_lamp_commands(self) -> None:
        lamp, fake = await self.make("H6072")
        light = LibreveeLampLight(lamp)
        await light.async_turn_on(brightness=128, rgb_color=(10, 20, 30))
        await self.flush(fake, 2)
        msgs = [(m["cmd"], m["data"]) for m in fake.actuations()]
        self.assertEqual(msgs[0], ("brightness", {"value": 50}))
        self.assertEqual(msgs[1][0], "colorwc")
        self.assertEqual(msgs[1][1]["color"], {"r": 10, "g": 20, "b": 30})
        await light.async_turn_on(color_temp_kelvin=1000)  # clamped to the lamp's range
        await light.async_turn_off()
        await self.flush(fake, 4)
        self.assertEqual(fake.actuations()[2]["data"]["colorTemInKelvin"], 2000)
        self.assertEqual(fake.actuations()[-1], {"cmd": "turn", "data": {"value": 0}})
        self.assertEqual(light.color_temp_kelvin, 2000)
        self.assertFalse(light.is_on)


class SegmentTest(LampTestCase):
    async def test_h6072_segments(self) -> None:
        lamp, fake = await self.make("H6072")
        light = LibreveeLampLight(lamp)
        await light.async_set_segments([0, 1], rgb_color=(255, 0, 0))
        await light.async_set_segments([7], rgb_color=(0, 0, 255), brightness_pct=50)
        await self.flush(fake, 2)
        got = hexes(fake.frames())
        self.assertEqual(got[0], fr.segments_color((255, 0, 0), None, (0, 0, 0), 0xC0).hex())
        self.assertEqual(got[-1], fr.segments_brightness(50, 0x01).hex())
        self.assertEqual(lamp.state.segments[0].rgb, (255, 0, 0))
        attrs = light.extra_state_attributes
        self.assertEqual(attrs["segment_count"], 8)
        self.assertEqual(attrs["segment_colors"][1], [255, 0, 0])
        self.assertIsNone(attrs["segment_colors"][2])
        # Kelvin on H6072 drives whole-bar white PWM and clears all RGB segments
        await light.async_set_segments([7], color_temp_kelvin=2700, brightness_pct=50)
        self.assertEqual(lamp.state.kelvin, 2700)
        self.assertTrue(all(seg.rgb is None for seg in lamp.state.segments))
        # Setting all segments back to RGB clears whole-bar kelvin
        await light.async_set_segments(list(range(8)), rgb_color=(0, 255, 0))
        self.assertIsNone(lamp.state.kelvin)
        self.assertEqual(lamp.state.segments[0].rgb, (0, 255, 0))
        with self.assertRaises(ServiceValidationError):
            await light.async_set_segments([8], rgb_color=(1, 1, 1))
        with self.assertRaises(ServiceValidationError):
            await light.async_set_segments([1])

    async def test_h60b0_segments_go_to_the_side_ring_from_any_light(self) -> None:
        lamp, fake = await self.make("H60B0")
        main, side = LibreveeLampLight(lamp), LibreveeZoneLight(lamp, "side")
        await main.async_set_segments([2], rgb_color=(0, 0, 255))
        await side.async_set_segments([1], rgb_color=(255, 0, 0))
        await self.flush(fake, 1)
        await until(lambda: len(fake.frames()) >= 2)
        got = hexes(fake.frames())
        self.assertIn("33052c0201ff00000000020000000000000000e4", got)
        self.assertIn(fr.side_color((0, 0, 255), None, 0x04).hex(), got)
        self.assertEqual(side.extra_state_attributes["segment_colors"][1], [255, 0, 0])
        self.assertEqual(side.extra_state_attributes["segment_count"], 8)

    async def test_h6072_segment_count_option(self) -> None:
        lamp, _ = await self.make("H6072", options={"segment_count": 5})
        self.assertEqual(lamp.segment_count, 5)
        with self.assertRaises(ServiceValidationError):
            await lamp.async_set_segments([5], rgb=(1, 2, 3))


class SceneTest(LampTestCase):
    PAYLOAD = {
        "data": {
            "categories": [
                {
                    "categoryName": "Life",
                    "scenes": [
                        {
                            "sceneName": "Sunrise",
                            "lightEffects": [{"sceneCode": 402, "scenceParam": ""}],
                        }
                    ],
                },
                {
                    "categoryName": "Mood",
                    "scenes": [
                        {
                            "sceneName": "Sunrise",
                            "lightEffects": [{"sceneCode": 5, "scenceParam": "AQID"}],
                        },
                        {"sceneName": "No code", "lightEffects": [{}]},
                    ],
                },
            ]
        }
    }

    async def test_refresh_caches_and_works_offline(self) -> None:
        lamp, _ = await self.make("H6072")
        with patch.object(SceneCatalogue, "_download", AsyncMock(return_value=self.PAYLOAD)):
            self.assertEqual(await lamp.async_refresh_scenes(), 2)
        self.assertEqual(lamp.catalogue.names, ["Sunrise", "Sunrise (Mood)"])
        self.assertEqual(lamp.catalogue.categories, {"Life": ["Sunrise"], "Mood": ["Sunrise (Mood)"]})
        offline = SceneCatalogue(self.hass, "H6072")
        await offline.async_load()  # no network involved
        self.assertEqual(offline.names, ["Sunrise", "Sunrise (Mood)"])
        # a failing download keeps what we have
        with patch.object(SceneCatalogue, "_download", AsyncMock(side_effect=OSError("down"))):
            with self.assertRaises(OSError):
                await lamp.async_refresh_scenes()
            with self.assertRaises(HomeAssistantError):
                await LampRefreshScenes(lamp).async_press()
        self.assertEqual(lamp.catalogue.names, ["Sunrise", "Sunrise (Mood)"])
        with patch.object(SceneCatalogue, "_download", AsyncMock(return_value={"data": {}})):
            with self.assertRaises(ValueError):
                await lamp.async_refresh_scenes()

    async def test_select_and_effect_apply_the_same_scene(self) -> None:
        lamp, fake = await self.make("H6072")
        stream = b"".join(bytes.fromhex(h)[2:19] for h in APP_SCENE_STREAM)
        param = base64.b64encode(stream[3:]).decode()
        payload = {
            "data": {
                "categories": [
                    {
                        "categoryName": "Life",
                        "scenes": [
                            {"sceneName": "Stream", "lightEffects": [{"sceneCode": 402, "scenceParam": param}]}
                        ],
                    }
                ]
            }
        }
        with patch.object(SceneCatalogue, "_download", AsyncMock(return_value=payload)):
            await lamp.async_refresh_scenes()
        select, light = LampSceneSelect(lamp), LibreveeLampLight(lamp)
        self.assertEqual(select.options, ["None", "Stream"])
        self.assertEqual(light.effect_list, ["Stream"])
        self.assertEqual(select.extra_state_attributes["categories"], {"Life": ["Stream"]})
        await select.async_select_option("Stream")
        await self.flush(fake, 1)  # ONE message with all 9 frames
        ptreal = [m for m in fake.actuations() if m["cmd"] == "ptReal"]
        self.assertEqual(len(ptreal), 1)
        sent = [base64.b64decode(c).hex() for c in ptreal[0]["data"]["command"]]
        self.assertEqual(sent[:-1], APP_SCENE_STREAM)
        self.assertEqual(sent[-1], APP_SCENE_SELECT)  # code 402 = 0x0192, low byte first
        self.assertEqual(select.current_option, "Stream")
        self.assertEqual(light.effect, "Stream")
        with self.assertRaises(ServiceValidationError):
            await lamp.async_apply_scene("Nope")

    async def test_none_re_sends_colour_and_brightness(self) -> None:
        lamp, fake = await self.make("H6072")
        await lamp.async_turn_on(brightness_pct=30, rgb=(1, 2, 3))
        with patch.object(SceneCatalogue, "_download", AsyncMock(return_value=self.PAYLOAD)):
            await lamp.async_refresh_scenes()
        await lamp.async_apply_scene("Sunrise")
        await self.flush(fake, 3)
        before = len(fake.actuations())
        await LampSceneSelect(lamp).async_select_option("None")
        await self.flush(fake, before + 2)
        tail = [(m["cmd"], m["data"]) for m in fake.actuations()[before:]]
        self.assertEqual([c for c, _ in tail], ["brightness", "colorwc"])
        self.assertEqual(tail[0][1], {"value": 30})
        self.assertIsNone(lamp.state.active)
        # nothing to undo now: "None" sends nothing
        await LampSceneSelect(lamp).async_select_option("None")
        await asyncio.sleep(0.4)
        self.assertEqual(len(fake.actuations()), before + 2)


class LookTest(LampTestCase):
    async def test_save_apply_delete(self) -> None:
        lamp, fake = await self.make("H60B0")
        look = [fr.zone_power(1, True), fr.ripple_speed(40)]
        await lamp.async_save_look("Isabel’s", look)
        select = LampLookSelect(lamp, "snapshot", "snapshot", "Snapshot")
        diy = LampLookSelect(lamp, "diy", "diy_scene", "DIY Scene")
        self.assertEqual(select.options, ["None", "Isabel’s"])
        self.assertEqual(diy.options, ["None"])
        await select.async_select_option("Isabel’s")
        await self.flush(fake, 1)
        self.assertEqual(fake.frames(), look)
        self.assertEqual(select.current_option, "Isabel’s")
        self.assertEqual(diy.current_option, "None")
        again = LooksStore(self.hass)  # saved to disk, not just remembered
        await again.async_load()
        self.assertEqual(again.names(lamp.device_id, "snapshot"), ["Isabel’s"])
        await lamp.async_delete_look("Isabel’s")
        self.assertEqual(select.options, ["None"])
        with self.assertRaises(ServiceValidationError):
            await lamp.async_delete_look("Isabel’s")
        with self.assertRaises(ServiceValidationError):
            await lamp.async_apply_look("snapshot", "Isabel’s")

    async def test_save_without_frames_saves_the_last_set_state(self) -> None:
        lamp, fake = await self.make("H60B0")
        with self.assertRaises(ServiceValidationError):
            await lamp.async_save_look("Empty")  # nothing set yet
        await lamp.async_turn_on(brightness_pct=57)
        await lamp.async_zone_set("ripple", on=True)
        await lamp.async_zone_set("side", on=True, rgb=(255, 0, 0), brightness_pct=60)
        await lamp.async_set_ripple_speed(40)
        frames = await lamp.async_save_look("Now")
        self.assertEqual(frames[0], fr.master_brightness(57))
        self.assertIn(fr.zone_power(1, True), frames)
        self.assertIn(fr.zone_power(3, False), frames)
        self.assertIn(fr.ripple_speed(40), frames)
        self.assertIn(fr.side_color((255, 0, 0), None, 0xFF), frames)
        self.assertEqual(lamp.looks.frames(lamp.device_id, "snapshot", "Now"), frames)

    async def test_h6072_snapshot_and_bad_input(self) -> None:
        lamp, _ = await self.make("H6072")
        await lamp.async_set_segments([0], rgb=(1, 2, 3))
        frames = await lamp.async_save_look("Seg", kind="snapshot")
        self.assertIn(fr.segments_color((1, 2, 3), None, (0, 0, 0), 0x80), frames)
        with self.assertRaises(ServiceValidationError):
            await lamp.async_save_look("x", [b"short"])
        with self.assertRaises(ServiceValidationError):
            await lamp.async_save_look("x", [fr.zone_power(1, True)], kind="bogus")

    async def test_send_frames_is_paced_and_batched(self) -> None:
        lamp, fake = await self.make("H60B0")
        await lamp.async_send_frames([fr.zone_power(1, True)] * 14)
        await self.flush(fake, 2)
        self.assertEqual([len(m["data"]["command"]) for m in fake.actuations()], [12, 2])


class MusicTest(LampTestCase):
    async def test_music_frames_and_exit(self) -> None:
        lamp, fake = await self.make("H60B0")
        select, switch, sens = LampMusicSelect(lamp), LampMusicSwitch(lamp), LampMusicSensitivity(lamp)
        self.assertEqual(select.options, list(lamp.model.music_modes))
        await select.async_select_option("Rhythm")
        self.assertTrue(switch.is_on)
        code = lamp.model.music_code("Rhythm")
        await self.flush(fake, 1)
        await sens.async_set_native_value(80)
        await self.flush(fake, 2)
        await switch.async_turn_off()
        await self.flush(fake, 3)
        self.assertEqual(fake.frames(), [fr.music(code, 50), fr.music(code, 80)])
        self.assertEqual(fake.actuations()[-1]["cmd"], "brightness")
        self.assertFalse(switch.is_on)
        await switch.async_turn_on()
        await self.flush(fake, 4)
        self.assertEqual(fake.frames()[-1], fr.music(code, 80))

    async def test_colour_leaves_music(self) -> None:
        lamp, fake = await self.make("H6072")
        await lamp.async_set_music(mode="Dynamic", sensitivity=60)
        await self.flush(fake, 1)
        self.assertTrue(lamp.state.music_on)
        self.assertEqual(fake.frames()[-1], fr.music_h6072(4, 60, b"\x01\x00"))
        await lamp.async_set_music(mode="Calm", sensitivity=40)
        await self.flush(fake, 2)
        self.assertEqual(fake.frames()[-1], fr.music_h6072(4, 40, b"\x00\x00"))
        await lamp.async_set_music(mode="Bounce", sensitivity=70)
        await self.flush(fake, 3)
        self.assertEqual(fake.frames()[-1], fr.music_h6072(8, 70, b"\x00"))
        await lamp.async_turn_on(rgb=(1, 2, 3))
        self.assertFalse(lamp.state.music_on)
        with self.assertRaises(ServiceValidationError):
            await lamp.async_set_music(mode="Nope")

    async def test_gradient_switch_and_snapshot(self) -> None:
        lamp, fake = await self.make("H6072")
        sw = LampGradientSwitch(lamp)
        self.assertIsNone(sw.is_on)
        await sw.async_turn_on()
        await self.flush(fake, 1)
        self.assertTrue(sw.is_on)
        self.assertEqual(fake.frames()[-1], fr.gradient(True))
        self.assertIn(fr.gradient(True), lamp.snapshot_frames())
        await sw.async_turn_off()
        await self.flush(fake, 2)
        self.assertFalse(sw.is_on)
        self.assertEqual(fake.frames()[-1], fr.gradient(False))

    async def test_h6072_kelvin_clears_rgb_segments_and_interprets_all_seg_brightness(self) -> None:
        lamp, _ = await self.make("H6072")
        await lamp.async_set_segments([0, 1], rgb=(255, 0, 0))
        self.assertEqual(lamp.state.segments[0].rgb, (255, 0, 0))
        await lamp.async_set_segments([0], kelvin=3000)
        self.assertEqual(lamp.state.kelvin, 3000)
        self.assertTrue(all(seg.rgb is None and seg.kelvin is None for seg in lamp.state.segments))
        # Firmware 0x010041A4: 33 05 15 03 sets all 8 segment brightnesses in one frame
        all_bri = fr.xor_frame(bytes([0x33, 0x05, 0x15, 0x03, 10, 20, 30, 40, 50, 60, 70, 80]))
        after = lamp.state_after([all_bri])
        self.assertEqual([seg.brightness for seg in after.segments], [10, 20, 30, 40, 50, 60, 70, 80])

    async def test_h60b0_interprets_2c_04_and_03_03(self) -> None:
        lamp, _ = await self.make("H60B0")
        await lamp.async_zone_set("ripple", on=True)
        await lamp.async_zone_set("side", on=True)
        # 33 05 2C 03 03 sets bottom kelvin + activates bottom (dropping ripple)
        bottom_act = fr.xor_frame(bytes([0x33, 0x05, 0x2C, 0x03, 0x03, 0x0F, 0xA0]))
        after = lamp.state_after([bottom_act])
        self.assertTrue(after.zones["bottom"].on)
        self.assertFalse(after.zones["ripple"].on)
        self.assertEqual(after.zones["bottom"].kelvin, 4000)
        # 33 05 2C 04 02 sets all segment brightnesses + activates side & ripple (dropping bottom)
        top_side_bri = fr.xor_frame(bytes([0x33, 0x05, 0x2C, 0x04, 0x02, 55, 56, 57, 58, 59, 60, 61, 62]))
        after2 = lamp.state_after([bottom_act, top_side_bri])
        self.assertTrue(after2.zones["side"].on)
        self.assertTrue(after2.zones["ripple"].on)
        self.assertFalse(after2.zones["bottom"].on)
        self.assertEqual([seg.brightness for seg in after2.segments], [55, 56, 57, 58, 59, 60, 61, 62])
        # Unhandled 33 05 2C 04 01 subcommand must not mutate zones
        unknown_2c04 = fr.xor_frame(bytes([0x33, 0x05, 0x2C, 0x04, 0x01, 0x00]))
        after3 = lamp.state_after([bottom_act, unknown_2c04])
        self.assertIsNone(after3.zones["side"].on)
        self.assertIsNone(after3.zones["ripple"].on)
        self.assertIsNone(after3.zones["bottom"].on)

    async def test_gradient_toggle_updates_active_look_snapshot(self) -> None:
        lamp, fake = await self.make("H6072")
        await lamp.async_save_look(
            "Blendy",
            frames=[fr.master_brightness(80), fr.gradient(True)],
            kind="snapshot",
        )
        await lamp.async_apply_look("snapshot", "Blendy")
        self.assertTrue(lamp.state.gradient)
        await lamp.async_set_gradient(False)
        await self.flush(fake, 2)
        snap = lamp.snapshot_frames()
        grad_frames = [f for f in snap if f[:2] == b"\x33\xa3"]
        self.assertEqual(grad_frames, [fr.gradient(False)])


class RediscoveryTest(LampTestCase):
    async def test_lamp_found_again_at_a_new_address(self) -> None:
        from custom_components.librevee.lan import LanDevice

        moved: list[str] = []
        lamp, fake = await self.make("H6072", start=False)
        lamp._on_host_changed = moved.append
        lamp.host = "127.0.0.9"  # stale address: nobody there
        lamp._lan.set_ip("127.0.0.9")
        found = {lamp.device_id: LanDevice(ip=fake.ip, device_id=lamp.device_id, sku="H6072")}
        with patch.object(self.client, "async_scan", AsyncMock(return_value=found)):
            await lamp.async_start(first_reply_timeout=0.1)
            self.assertFalse(lamp.connected)
            self.assertTrue(await until(lambda: moved == [fake.ip], 5.0))
        self.assertEqual(lamp.host, fake.ip)
        self.assertTrue(await until(lambda: lamp.connected, 3.0))
