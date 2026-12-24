"""LAN layer against a fake UDP lamp: discovery, pacing, batching, polling, connectivity."""

from __future__ import annotations

import asyncio
import base64
import unittest
from unittest.mock import patch

from custom_components.librevee import frames as fr
from custom_components.librevee.lan import LanLamp, msg_brightness, msg_turn

from .fake_lamp import FakeLamp, Ports


async def until(predicate, timeout: float = 3.0) -> bool:
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return predicate()


class LanTestBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.ports = Ports()
        self.client = self.ports.client()
        await self.client.async_start()
        self.lamps: list[FakeLamp] = []
        self.addAsyncCleanup(self.client.async_stop)

    async def fake(self, **kw) -> FakeLamp:
        lamp = FakeLamp(self.ports, **kw)
        await lamp.start()
        self.lamps.append(lamp)
        self.addCleanup(lamp.stop)
        return lamp

    async def lan_lamp(self, ip="127.0.0.1", **kw) -> LanLamp:
        lamp = LanLamp(self.client, ip, **kw)
        self.client.register(lamp)
        lamp.start()
        self.addAsyncCleanup(lamp.async_stop)
        return lamp


class DiscoveryTest(LanTestBase):
    async def test_unicast_scan_finds_lamps_and_versions(self) -> None:
        a = await self.fake(ip="127.0.0.1", device_id="AA:01", sku="H6072")
        b = await self.fake(ip="127.0.0.2", device_id="AA:02", sku="H60B0")
        found = await self.client.async_scan(0.4, ["127.0.0.1", "127.0.0.2", "127.0.0.3"])
        self.assertEqual(set(found), {"AA:01", "AA:02"})
        self.assertEqual(found["AA:01"].ip, "127.0.0.1")
        self.assertEqual(found["AA:02"].sku, "H60B0")
        self.assertEqual(found["AA:01"].versions["wifi_sw"], "2.06.02")
        # scanned twice per round so a single lost packet does not hide a lamp
        self.assertEqual(len(a.commands("scan")), 2)
        self.assertEqual(len(b.commands("scan")), 2)

    async def test_scan_with_nobody_there(self) -> None:
        self.assertEqual(await self.client.async_scan(0.2, ["127.0.0.1"]), {})

    async def test_a_scan_reply_cannot_name_another_address(self) -> None:
        heard = []
        self.client._scan_listeners.append(heard.append)
        reply = b'{"msg":{"cmd":"scan","data":{"ip":"10.9.9.9","device":"AA:01","sku":"H6072"}}}'
        self.client._on_datagram(reply, ("127.0.0.7", 4002))
        self.assertEqual([d.ip for d in heard], ["127.0.0.7"])


class PacingTest(LanTestBase):
    async def test_messages_are_spaced_and_frames_batched(self) -> None:
        fake = await self.fake()
        lamp = await self.lan_lamp(poll_interval=60, post_command_status_delay=60)
        frames = [fr.zone_power(1, True)] * 30
        # Times are taken where the queue sends: a loaded machine delivers the packets unevenly.
        loop = asyncio.get_running_loop()
        sent: list[float] = []
        send = self.client.send

        def timed_send(ip, payload, port=None):
            if payload["msg"]["cmd"] != "devStatus":
                sent.append(loop.time())
            send(ip, payload, port)

        with patch.object(self.client, "send", timed_send):
            lamp.send_frames(frames)
            lamp.send_message(msg_turn(True))
            await until(lambda: len(fake.actuations()) >= 4)
        sizes = [len(m["data"]["command"]) for m in fake.actuations() if m["cmd"] == "ptReal"]
        self.assertEqual(sizes, [12, 12, 6])
        self.assertEqual(len(sent), 4)
        gaps = [b - a for a, b in zip(sent, sent[1:])]
        self.assertTrue(all(g >= 0.145 for g in gaps), gaps)
        self.assertEqual(fake.actuations()[-1]["cmd"], "turn")  # order kept

    async def test_unstarted_item_with_same_key_is_replaced(self) -> None:
        fake = await self.fake()
        lamp = await self.lan_lamp(poll_interval=60, post_command_status_delay=60)
        for pct in (10, 20, 30):
            lamp.send_message(msg_brightness(pct), key="brightness")
        await until(lambda: fake.actuations())
        await asyncio.sleep(0.4)
        values = [m["data"]["value"] for m in fake.actuations()]
        self.assertEqual(values, [30])

    async def test_frames_roundtrip(self) -> None:
        fake = await self.fake()
        lamp = await self.lan_lamp(poll_interval=60, post_command_status_delay=60)
        frame = fr.ripple_speed(40)
        lamp.send_frames([frame])
        await until(lambda: fake.frames())
        self.assertEqual(fake.frames(), [frame])
        self.assertEqual(
            fake.actuations()[0]["data"]["command"], [base64.b64encode(frame).decode()]
        )


class StaleCommandTest(LanTestBase):
    async def test_commands_that_waited_for_the_lamp_are_dropped_not_sent_late(self) -> None:
        expired: list[int] = []
        lamp = await self.lan_lamp(device_id="AA:01", poll_interval=0.5, on_expired=expired.append)
        with patch("custom_components.librevee.lan.QUEUE_TTL_S", 0.3):
            lamp.send_message(msg_turn(False), key="power")
            lamp.send_message(msg_brightness(30), key="brightness")
            await asyncio.sleep(0.7)  # the lamp is not there: identity is unproven, nothing may go out
            fake = await self.fake(device_id="AA:01")
            self.assertTrue(await until(lambda: expired, 3.0))
            self.assertTrue(await until(lambda: lamp.connected, 5.0))
        await asyncio.sleep(0.5)
        self.assertEqual(expired, [2])
        self.assertEqual(fake.actuations(), [])  # the lamp never heard the stale off or dim
        self.assertGreaterEqual(len(fake.commands("devStatus")), 1)  # the lamp's own state is read instead


class PollingTest(LanTestBase):
    async def test_polls_status_and_reports_connected(self) -> None:
        fake = await self.fake()
        seen: list[dict] = []
        changes: list[bool] = []
        lamp = await self.lan_lamp(
            poll_interval=0.1, on_status=seen.append, on_connected=changes.append
        )
        self.assertTrue(await until(lambda: lamp.connected))
        self.assertTrue(await until(lambda: len(fake.commands("devStatus")) >= 3))
        self.assertEqual(seen[0]["brightness"], 80)
        self.assertEqual(changes[0], True)

    async def test_status_reply_to_listen_port_is_accepted(self) -> None:
        await self.fake(reply_to="listen")
        lamp = await self.lan_lamp(poll_interval=0.1)
        self.assertTrue(await lamp.async_wait_first_reply(2.0))
        self.assertTrue(lamp.connected)

    async def test_status_is_asked_soon_after_a_command(self) -> None:
        fake = await self.fake()
        lamp = await self.lan_lamp(poll_interval=60, post_command_status_delay=0.1)
        await lamp.async_wait_first_reply(2.0) if False else None
        before = len(fake.commands("devStatus"))
        lamp.send_message(msg_turn(True))
        self.assertTrue(await until(lambda: len(fake.commands("devStatus")) > before, 2.0))

    async def test_disconnects_after_missed_polls_and_recovers(self) -> None:
        fake = await self.fake()
        lamp = await self.lan_lamp(poll_interval=0.1, max_missed_polls=3)
        self.assertTrue(await until(lambda: lamp.connected))
        fake.answer = False
        self.assertTrue(await until(lambda: not lamp.connected, 3.0))
        fake.answer = True
        self.assertTrue(await until(lambda: lamp.connected, 3.0))


if __name__ == "__main__":
    unittest.main()
