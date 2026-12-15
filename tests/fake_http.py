"""A plain aiohttp session in place of Home Assistant's (which needs the network and zeroconf
integrations), so tests can talk to a fake server on loopback."""

from __future__ import annotations

from unittest.mock import patch

import aiohttp
import unittest

SESSION_USERS = (
    "custom_components.librevee.palettes.async_get_clientsession",
    "custom_components.librevee.ai.providers.openai_compat.async_get_clientsession",
)


async def use_plain_session(case: unittest.IsolatedAsyncioTestCase) -> aiohttp.ClientSession:
    session = aiohttp.ClientSession()
    case.addAsyncCleanup(session.close)
    for target in SESSION_USERS:
        patcher = patch(target, lambda hass: session)
        patcher.start()
        case.addCleanup(patcher.stop)
    return session
