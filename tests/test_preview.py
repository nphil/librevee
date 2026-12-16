"""The temporary preview: play, revert later, and every way it can end."""

from __future__ import annotations

import base64
from unittest.mock import MagicMock, patch

import voluptuous as vol

from custom_components.librevee.effects import codec as c
from custom_components.librevee.effects import ws_api as fx_ws
from custom_components.librevee.scenes import Scene

from .fake_lamp import until
from .test_lamp_platform import ID, PlatformTestCase
from .ws_call import call_ws, error_code, result

ENTITY = "light.test_lamp"
RED = [(255, 0, 0)]


def scene(name: str, sku: str, colours=RED) -> Scene:
    effect = c.make_effect(colours, dwell=30, ext=c.EXT_BOTH if sku == "H60B0" else None)
    raw = c.encode_h60b0(c.SceneH60B0([effect], [])) if sku == "H60B0" else c.encode_block([effect])
    return Scene(name=name, category="c", code=21, param=base64.b64encode(raw).decode())


class PreviewCase(PlatformTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.timers: list[tuple[float, object, MagicMock]] = []

        def later(hass, delay, action):
            cancel = MagicMock()
            self.timers.append((delay, action, cancel))
            return cancel

        patcher = patch("custom_components.librevee.preview.async_call_later", later)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def lamp(self, sku: str = "H6072", power: bool = True):
        lamp, fake = await self.make(sku)
        await self.load_platforms(lamp, self.add_entry("librevee", unique_id=ID))
        lamp.catalogue.scenes = [scene("Red", sku), scene("Blue", sku, [(0, 0, 255)])]
        lamp.catalogue._by_name = {s.name: s for s in lamp.catalogue.scenes}
        await lamp.async_turn_on(brightness_pct=40, rgb=(10, 200, 30)) if power else await lamp.async_turn_off()
        if sku == "H60B0" and power:
            await lamp.async_zone_set("ripple", on=True, rgb=(5, 6, 7))
        await self.settle(fake)
        return lamp, fake

    async def settle(self, fake) -> None:
        n = -1
        while n != len(fake.received):
            n = len(fake.received)
            await until(lambda: False, 0.45)

    async def start(self, item, seconds=None, entity=ENTITY):
        msg = {"type": "librevee/preview/start", "entity_id": entity, "item": item}
        if seconds is not None:
            msg["seconds"] = seconds
        return await call_ws(self.hass, fx_ws.ws_preview_start, **msg)

    def fire(self, index: int = -1) -> None:
        self.timers[index][1](None)

    async def drain_tasks(self, lamp, fake) -> None:
        await self.hass.async_block_till_done()
        await self.settle(fake)


class PreviewFlowTest(PreviewCase):
    async def flow(self, sku: str) -> None:
        lamp, fake = await self.lamp(sku)
        before = lamp.state.as_dict()
        res = result(await self.start({"type": "scene", "name": "Blue"}))
        self.assertEqual(self.timers[-1][0], 20)  # the default
        self.assertTrue(res["preview_id"] and res["until"])
        self.assertEqual(lamp.preview.info["name"], "Blue")
        self.assertEqual(lamp.state.active, {"kind": "scene", "name": "Blue"})
        self.fire()
        await self.drain_tasks(lamp, fake)
        self.assertEqual(lamp.state.as_dict(), before)
        self.assertIsNone(lamp.preview.info)
        self.assertTrue(await until(lambda: self.hass.states.get(ENTITY).attributes.get("preview") is None))

    async def test_start_and_expiry_h6072(self) -> None:
        await self.flow("H6072")

    async def test_start_and_expiry_h60b0(self) -> None:
        await self.flow("H60B0")

    async def test_the_attribute_shows_name_and_end(self) -> None:
        lamp, fake = await self.lamp()
        await self.start({"type": "scene", "name": "Blue"}, seconds=30)
        self.assertEqual(self.timers[-1][0], 30)
        self.assertTrue(await until(lambda: (self.hass.states.get(ENTITY).attributes.get("preview") or {}).get("name") == "Blue"))
        self.assertEqual(set(self.hass.states.get(ENTITY).attributes["preview"]), {"name", "until"})

    async def test_a_second_preview_replaces_the_first_and_keeps_the_original_way_back(self) -> None:
        lamp, fake = await self.lamp()
        before = lamp.state.as_dict()
        await self.start({"type": "scene", "name": "Red"})
        first_cancel = self.timers[-1][2]
        await self.start({"type": "scene", "name": "Blue"})
        first_cancel.assert_called_once()  # the first timer is gone
        self.assertEqual(lamp.preview.info["name"], "Blue")
        self.fire()
        await self.drain_tasks(lamp, fake)
        self.assertEqual(lamp.state.as_dict(), before)  # not back to the first preview

    async def test_keep_makes_it_the_state(self) -> None:
        lamp, fake = await self.lamp()
        pid = result(await self.start({"type": "scene", "name": "Blue"}))["preview_id"]
        kept = result(await call_ws(self.hass, fx_ws.ws_preview_keep, type="librevee/preview/keep", entity_id=ENTITY, preview_id=pid))
        self.assertEqual(kept, {"kept": True})
        self.timers[-1][2].assert_called_once()
        self.assertIsNone(lamp.preview.info)
        self.assertEqual(lamp.state.active, {"kind": "scene", "name": "Blue"})
        self.assertEqual(result(await call_ws(self.hass, fx_ws.ws_preview_keep, type="librevee/preview/keep", entity_id=ENTITY)), {"kept": False})

    async def test_stop_reverts_now(self) -> None:
        lamp, fake = await self.lamp()
        before = lamp.state.as_dict()
        await self.start({"type": "scene", "name": "Blue"})
        self.assertEqual(result(await call_ws(self.hass, fx_ws.ws_preview_stop, type="librevee/preview/stop", entity_id=ENTITY)), {"stopped": True})
        self.assertEqual(lamp.state.as_dict(), before)
        self.timers[-1][2].assert_called_once()
        self.assertEqual(result(await call_ws(self.hass, fx_ws.ws_preview_stop, type="librevee/preview/stop", entity_id=ENTITY)), {"stopped": False})

    async def test_a_palette_and_an_ai_look_preview_too(self) -> None:
        lamp, fake = await self.lamp("H60B0")
        before = lamp.state.as_dict()
        await self.start({"type": "palette", "name": "Sunset", "colors": ["#ff5500", "#3300ff"]})
        self.assertEqual(lamp.preview.info["name"], "Sunset")
        spec = {"name": "Mine", "palette": [{"hex": "#ff9a3c"}, {"hex": "#2b6cff"}], "brightness_pct": 50}
        await self.start({"type": "spec", "spec": spec})
        self.assertEqual(lamp.preview.info["name"], "Mine")
        self.fire()
        await self.drain_tasks(lamp, fake)
        self.assertEqual(lamp.state.as_dict(), before)

    async def test_a_saved_look_previews(self) -> None:
        lamp, fake = await self.lamp()
        await lamp.async_set_segments([0], rgb=(0, 0, 255))
        await lamp.async_save_look("Blue top", lamp.snapshot_frames(), "snapshot")
        await lamp.async_set_segments([0], rgb=(255, 0, 0))
        before = lamp.state.as_dict()
        await self.start({"type": "look", "name": "Blue top"})
        self.assertEqual(lamp.state.active, {"kind": "snapshot", "name": "Blue top"})
        self.fire()
        await self.drain_tasks(lamp, fake)
        self.assertEqual(lamp.state.as_dict(), before)


class PreviewEndsTest(PreviewCase):
    CHANGES = {
        "H6072": {
            "turn_on": lambda lamp: lamp.async_turn_on(brightness_pct=80),
            "turn_off": lambda lamp: lamp.async_turn_off(),
            "scene": lambda lamp: lamp.async_apply_scene("Red"),
            "clear": lambda lamp: lamp.async_clear_effect(),
            "segments": lambda lamp: lamp.async_set_segments([1], rgb=(1, 2, 3)),
            "frames": lambda lamp: lamp.async_send_frames([bytes(20)]),
        },
        "H60B0": {
            "zone": lambda lamp: lamp.async_zone_set("side", rgb=(9, 9, 9)),
            "ripple_speed": lambda lamp: lamp.async_set_ripple_speed(50),
            "music": lambda lamp: lamp.async_set_music(on=True),
            "scene": lambda lamp: lamp.async_apply_scene("Red"),
        },
    }

    async def changes(self, sku: str) -> None:
        lamp, fake = await self.lamp(sku)
        for label, change in self.CHANGES[sku].items():
            with self.subTest(sku=sku, change=label):
                self.timers.clear()
                await self.start({"type": "scene", "name": "Blue"})
                await change(lamp)
                self.assertIsNone(lamp.preview.info)
                self.timers[-1][2].assert_called_once()
                mine = lamp.state.as_dict()
                self.fire()  # even a late timer must not undo it
                await self.drain_tasks(lamp, fake)
                self.assertEqual(lamp.state.as_dict(), mine)

    async def test_any_change_drops_the_revert_h6072(self) -> None:
        await self.changes("H6072")

    async def test_any_change_drops_the_revert_h60b0(self) -> None:
        await self.changes("H60B0")

    async def test_a_refused_segment_call_keeps_the_preview(self) -> None:
        from homeassistant.exceptions import ServiceValidationError

        lamp, _fake = await self.lamp("H6072")
        await self.start({"type": "scene", "name": "Blue"})
        for bad in (
            dict(segments=[99], rgb=(1, 2, 3)),
            dict(segments=[0]),
            dict(segments=[0], rgb=(1, 2, 3), kelvin=3000),
        ):
            with self.assertRaises(ServiceValidationError):
                await lamp.async_set_segments(**bad)
            self.assertIsNotNone(lamp.preview.info)  # nothing changed, so the way back stays

    async def test_the_lamps_own_button_ends_it(self) -> None:
        lamp, fake = await self.lamp("H6072")
        await self.start({"type": "scene", "name": "Blue"})
        lamp.preview._session.applied_at -= 30  # the report is not an echo of our own commands
        lamp._handle_status({"onOff": 0})
        self.assertIsNone(lamp.preview.info)
        self.assertFalse(lamp.state.power)  # the user's change stays

    async def test_our_own_commands_do_not_end_it(self) -> None:
        lamp, fake = await self.lamp("H6072")
        await self.start({"type": "scene", "name": "Blue"})
        lamp._handle_status({"onOff": 0})  # right after our own commands: an echo
        self.assertIsNotNone(lamp.preview.info)

    async def test_unload_and_ha_stop_put_the_lamp_back_first(self) -> None:
        lamp, fake = await self.lamp("H6072")
        before = lamp.state.as_dict()
        await self.start({"type": "scene", "name": "Blue"})
        await lamp.async_stop()
        self.assertEqual(lamp.state.as_dict(), before)
        self.assertIsNone(lamp.preview.info)
        self.timers[-1][2].assert_called_once()
        self.assertTrue(await until(lambda: any(f[0] == 0x33 and f[1] == 0x04 for f in fake.frames())))  # brightness went out
        await lamp.async_stop()  # a second stop is harmless


class OffBeforeTest(PreviewCase):
    async def off_again(self, sku: str) -> None:
        lamp, fake = await self.lamp(sku, power=False)
        await self.start({"type": "scene", "name": "Blue"})
        self.assertTrue(lamp.state.power)  # it was switched on to show it
        self.fire()
        await self.drain_tasks(lamp, fake)
        self.assertIs(lamp.state.power, False)
        last = fake.actuations()[-1]
        self.assertEqual((last["cmd"], last["data"]["value"]), ("turn", 0))

    async def test_a_lamp_that_was_off_goes_off_again_h6072(self) -> None:
        await self.off_again("H6072")

    async def test_a_lamp_that_was_off_goes_off_again_h60b0(self) -> None:
        await self.off_again("H60B0")


class PreviewApiTest(PreviewCase):
    async def test_validation_and_errors(self) -> None:
        lamp, fake = await self.lamp()
        schema = fx_ws.ws_preview_start._ws_schema
        base = {"id": 1, "type": "librevee/preview/start", "entity_id": ENTITY, "item": {"type": "scene", "name": "Red"}}
        for seconds in (0, 121):
            with self.assertRaises(vol.Invalid):
                schema({**base, "seconds": seconds})
        self.assertEqual(schema(base)["seconds"], 20)
        self.assertEqual(error_code(await self.start({"type": "scene", "name": "Nope"})), "not_found")
        self.assertEqual(error_code(await self.start({"type": "look", "name": "Nope"})), "not_found")
        self.assertEqual(error_code(await self.start({"type": "active"})), "invalid_format")
        self.assertEqual(error_code(await self.start({"type": "scene", "name": "Red"}, entity="light.nope")), "not_found")
        self.assertIsNone(lamp.preview.info)  # a refused item changed nothing
        await self.start({"type": "scene", "name": "Red"})
        stale = await call_ws(self.hass, fx_ws.ws_preview_stop, type="librevee/preview/stop", entity_id=ENTITY, preview_id="old")
        self.assertEqual(error_code(stale), "not_found")
        self.assertIsNotNone(lamp.preview.info)

    async def test_an_unreachable_lamp_is_refused(self) -> None:
        lamp, fake = await self.lamp()
        lamp._lan.identity_ok = False
        with patch.object(type(lamp), "connected", property(lambda self: False)):
            self.assertEqual(error_code(await self.start({"type": "scene", "name": "Red"})), "lamp_unavailable")
        self.assertIsNone(lamp.preview.info)
