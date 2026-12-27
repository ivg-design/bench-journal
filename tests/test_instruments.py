"""Bridge protocol tests with in-memory streams. No socket is opened."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio

import instruments


@pytest_asyncio.fixture
async def bridge(monkeypatch):
    reader = asyncio.StreamReader()
    writer = Mock(drain=AsyncMock(), wait_closed=AsyncMock())
    connect = AsyncMock(return_value=(reader, writer))
    monkeypatch.setattr(asyncio, "open_unix_connection", connect)
    return reader, writer, connect


@pytest.mark.asyncio
async def test_bridge_requires_valid_final_reply(bridge):
    reader, writer, _ = bridge
    reader.feed_data(b'{"progress":2}\n{"ok":"false"}\n{"ok":true,"status":{"vset":1e999}}\n')
    reader.feed_data(b'{"ok":false,"error":"refused"}\n')
    reader.feed_eof()
    assert await instruments.DPS().status() == {"ok": False, "error": "refused"}
    writer.write.assert_called_once_with(b'{"cmd": "status"}\n')
    writer.close.assert_called_once()


@pytest.mark.asyncio
async def test_bridge_deadline_covers_drain(bridge):
    reader, writer, _ = bridge
    reader.feed_eof()

    async def blocked():
        await asyncio.sleep(0.2)

    writer.drain.side_effect = blocked
    r = await instruments.O2C23T().call({"cmd": "status"}, timeout=0.02)
    assert r["error"] == "timeout"
    writer.wait_closed.assert_awaited_once()


@pytest.mark.asyncio
async def test_bridge_set_checks_limits_before_connecting(bridge):
    _, _, connect = bridge
    r = await instruments.DPS().set(21, 1)
    assert not r["ok"] and r["error"] == "guard_v"
    connect.assert_not_awaited()
