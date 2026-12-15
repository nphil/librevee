"""Call a WebSocket handler the way Home Assistant would, with a mock connection."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock


async def call_ws(hass: Any, handler: Any, **msg: Any) -> MagicMock:
    msg = {"id": 1, **msg}
    if callable(handler._ws_schema):  # commands without parameters have no schema
        msg = handler._ws_schema(msg)
    conn = MagicMock()
    handler(hass, conn, msg)
    for _ in range(500):
        if conn.send_result.called or conn.send_error.called:
            break
        await asyncio.sleep(0.01)
    return conn


def result(conn: MagicMock) -> Any:
    assert conn.send_result.called, conn.send_error.call_args
    return conn.send_result.call_args.args[1]


def error_code(conn: MagicMock) -> str:
    assert conn.send_error.called, "expected an error"
    return conn.send_error.call_args.args[1]
