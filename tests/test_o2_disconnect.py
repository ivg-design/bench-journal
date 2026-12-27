"""2C23T link transitions with an in-memory status source only."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

import app


@pytest.fixture
def bench():
    b = app.Bench()
    b.o2.backend = Mock()
    b.o2.backend.info.return_value = {"mode": "direct", "connected": False}
    b.o2.status = AsyncMock(return_value={"ok": True, "port": "mock", "mode": "DMM"})
    b.broadcast = Mock()
    return b


@pytest.mark.asyncio
async def test_reader_disconnect_invalidates_inflight_poll_and_preserves_history(bench):
    b = bench
    b.state["o2"] = {"connected": True, "status": {"port": "mock"}}
    b.o2_control = True
    b.state["scope"] = {"ok": True}
    b.scope_full = {"ch1": {"v": [1]}}
    b.hist_dmm.append([1, 5, "V", "DCV"])
    epoch = b.control_epoch["o2"]
    started = asyncio.Event()
    reply = asyncio.get_running_loop().create_future()

    async def pending():
        started.set()
        return await reply

    b.o2.status.side_effect = pending
    poll = asyncio.create_task(b.o2_loop())
    try:
        await asyncio.wait_for(started.wait(), 1)
        b.driver_event("o2", {"type": "disconnected", "port": "mock", "message": "USB vanished"})
        assert not b.o2_control and b.control_epoch["o2"] == epoch + 1
        assert b.state["scope"] is None and not b.scope_full
        assert not b.state["o2"]["connected"] and b.state["o2"]["message"] == "USB vanished"
        reply.set_result({"ok": True, "port": "mock", "mode": "DMM",
                          "dmm": {"at": "stale", "value": 12}})
        await asyncio.sleep(0)
        assert list(b.hist_dmm) == [[1, 5, "V", "DCV"]]
        messages = [c.args[0] for c in b.broadcast.call_args_list]
        states = [m for m in messages if m["type"] == "state"]
        assert len(states) == 1 and not states[0]["o2_control"] and not states[0]["o2"]["connected"]
        assert [m["event"]["type"] for m in messages if m["type"] == "event"] == ["o2_link"]
        assert not any(m["type"] == "o2" and m["o2"]["connected"] for m in messages)
        b.o2.status.assert_awaited_once()
    finally:
        poll.cancel()
        await asyncio.gather(poll, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["connecting", "releasing", "released"])
async def test_poll_waits_for_direct_link_and_resumes_read_only(bench, phase):
    b = bench
    b.link["o2"].update(connecting=phase == "connecting", released=phase == "released")
    b.state["o2"] = {"connected": False, "error": "connecting" if phase == "connecting" else "released"}
    if phase != "connecting":
        b.driver_event("o2", {"type": "disconnected", "port": "mock"})
        assert b.state["o2"]["error"] == "released"
    live = asyncio.Event()
    b.broadcast.side_effect = lambda msg: live.set() if msg["type"] == "o2" else None
    poll = asyncio.create_task(b.o2_loop())
    try:
        await asyncio.sleep(0)
        b.o2.status.assert_not_awaited()
        assert not b.state["o2"]["connected"]
        # connect_backend replaces the state at connect start and clears
        # both flags once the handshake has completed.
        b.state["o2"] = {"connected": False, "error": "connecting"}
        b.link["o2"].update(connecting=False, released=False)
        await asyncio.wait_for(live.wait(), 1)
        assert b.state["o2"]["connected"] and not b.o2_control
    finally:
        poll.cancel()
        await asyncio.gather(poll, return_exceptions=True)


def test_previous_port_disconnect_cannot_replace_newer_device(bench):
    bench.state["o2"] = {"connected": True, "status": {"port": "new"}}
    bench.driver_event("o2", {"type": "disconnected", "port": "old"})
    assert bench.state["o2"]["connected"]
    bench.broadcast.assert_not_called()


@pytest.mark.asyncio
async def test_poll_only_loss_broadcasts_offline_state_with_control_off(bench):
    bench.o2_control = True
    bench.o2.status.side_effect = [{"ok": True, "port": "mock", "mode": "DMM"},
                                   {"ok": False, "error": "not_connected"}]
    offline = asyncio.Event()
    bench.broadcast.side_effect = lambda msg: offline.set() if msg["type"] == "state" else None
    poll = asyncio.create_task(bench.o2_loop())
    try:
        await asyncio.wait_for(offline.wait(), 2)
        state = next(c.args[0] for c in bench.broadcast.call_args_list if c.args[0]["type"] == "state")
        assert not state["o2"]["connected"] and not state["o2_control"]
    finally:
        poll.cancel()
        await asyncio.gather(poll, return_exceptions=True)
