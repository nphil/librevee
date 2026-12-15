"""Shared set-up for tests of `LibreveeLamp` and its entities: real Home Assistant core + fake lamp."""

from __future__ import annotations

import asyncio
import tempfile
from typing import Any
import unittest

from homeassistant.config_entries import ConfigEntries
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    label_registry as lr,
)

from custom_components.librevee.const import CONF_POLL_INTERVAL
from custom_components.librevee.lamp import LibreveeLamp
from custom_components.librevee.looks import LooksStore

from .fake_lamp import FakeLamp, Ports, until

SLOW = {"post_command_status_delay": 60.0}


def store_key(device_id: str) -> str:
    return f"librevee.lamp_{device_id.replace(':', '').lower()}"


async def load_registries(hass: HomeAssistant) -> None:
    """Load the registries the way Home Assistant's own start-up does, on old and new versions."""
    from homeassistant.helpers import frame

    if hasattr(frame, "async_setup"):  # newer Home Assistant needs these set up first
        frame.async_setup(hass)
    if hasattr(dr, "async_setup"):
        dr.async_setup(hass)
        hass.config_entries = ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
    for registry in (fr, lr, ar, dr, er):
        await registry.async_load(hass)


class LampTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        hass = HomeAssistant(self._tmp.name)
        await load_registries(hass)
        hass.set_state(CoreState.running)
        self.hass = hass
        self.ports = Ports()
        self.client = self.ports.client()
        await self.client.async_start()
        self.looks = LooksStore(hass)
        await self.looks.async_load()
        self._lamps: list[LibreveeLamp] = []
        self._fakes: list[FakeLamp] = []

    async def asyncTearDown(self) -> None:
        for lamp in self._lamps:
            await lamp.async_stop()
        for fake in self._fakes:
            fake.stop()
        await self.client.async_stop()
        await self.hass.async_stop(force=True)
        self._tmp.cleanup()

    async def make(
        self,
        sku: str = "H6072",
        device_id: str = "AA:BB:CC:DD:EE:FF:00:11",
        *,
        options: dict[str, Any] | None = None,
        answer: bool = True,
        start: bool = True,
        auto_fetch_scenes: bool = False,
    ) -> tuple[LibreveeLamp, FakeLamp]:
        ip = f"127.0.0.{len(self._fakes) + 1}"
        fake = FakeLamp(self.ports, ip=ip, sku=sku, device_id=device_id)
        fake.answer = answer
        await fake.start()
        self._fakes.append(fake)
        lamp = LibreveeLamp(
            self.hass,
            device_id=device_id,
            sku=sku,
            name="Test Lamp",
            host=ip,
            client=self.client,
            looks=self.looks,
            options={CONF_POLL_INTERVAL: 60, **(options or {})},
            auto_fetch_scenes=auto_fetch_scenes,
            rediscover_interval=0.2,
            lan_kwargs=dict(SLOW),
        )
        self._lamps.append(lamp)
        if start:
            await lamp.async_start(first_reply_timeout=1.0)
        return lamp, fake

    async def flush(self, fake: FakeLamp, messages: int) -> None:
        """Wait until the fake lamp received `messages` actuating messages."""
        self.assertTrue(
            await until(lambda: len(fake.actuations()) >= messages),
            f"expected {messages} messages, got {fake.actuations()}",
        )
        await asyncio.sleep(0.05)
