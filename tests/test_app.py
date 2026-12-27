"""End-to-end HTTP/WS contracts using in-memory instruments and temporary session folders."""
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from api_body import BENCH
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer

import app
import extras
import session

pytestmark = pytest.mark.asyncio
H = {"Host": f"127.0.0.1:{app.PORT}"}
SETTINGS = {"port": "mock", "vset": 5.0, "iset": .25, "protection": "OK", "output": "STOP"}


@pytest_asyncio.fixture
async def api(monkeypatch, tmp_path):
    monkeypatch.setattr(app, "SESSIONS_DIR", str(tmp_path))
    monkeypatch.setattr(session, "SESSIONS_DIR", str(tmp_path))
    monkeypatch.setattr(extras, "SETTINGS_PATH", str(tmp_path / "settings.json"))
    # Never create a serial driver or let background polls consume a test reply.
    async def idle(*args):
        await asyncio.Event().wait()
    for name in ("dps_loop", "o2_loop"):
        monkeypatch.setattr(app.Bench, name, idle)
    monkeypatch.setattr(extras, "make_backend", lambda *args: (AsyncMockBackend(), None))
    async with TestClient(TestServer(app.make_app())) as client:
        yield client, client.server.app[BENCH]


class AsyncMockBackend:
    def __init__(self):
        self.call = AsyncMock(return_value={"ok": True, "status": SETTINGS.copy()})
        self.release = AsyncMock()

    def info(self):
        return {"mode": "direct"}


async def post(client, path, status=200, **body):
    response = await client.post("/api/" + path, json=body, headers=H)
    data = await response.json()
    assert response.status == status, data
    return data


async def test_input_contract(api):
    c, b = api
    for raw in ('[1]', 'null', '{"v":1e400}', '{"v":NaN}', '{"author":[]}', '{"label":1}'):
        r = await c.post("/api/dps/set", data=raw, headers=H)
        assert r.status == 400 and (await r.json())["error"] == "bad_json"
    for path, payload in [
        ("dps/set", {"i": False}), ("dps/device", {"what": "volume", "value": 1.2}),
        ("dps/protect", {"which": "ovp", "value": True}), ("dps/metering", {"on": "false"}),
        ("dps/preset/save", {"n": 1.5, "v": 5, "i": .2}), ("o2/control", {"enabled": "false"}),
        ("ui", {"follow_agent": "false"}), ("ui", {"close": 1, "popout": "dps"}),
        ("ui", {"focus": "unknown"}), ("scope/frame", {"with_overlays": "false"}),
        ("view/composite", {"action": "record_start", "clean_video": "false"}),
        ("project/create", {"name": "disabled", "use": "false"}),
    ]:
        assert (await c.post("/api/" + path, json=payload, headers=H)).status in (400, 409)
    assert not b.o2_control
    b.dps.backend.call.assert_not_called()
    b.o2.backend.call.assert_not_called()
    assert (await c.get("/api/state", headers={**H, "Origin": "https://example.invalid"})).status == 403
    assert (await c.get("/api/state", headers={"Host": "example.invalid"})).status == 403


async def test_confirm_rechecks_and_requires_post_on_readback(api):
    c, b = api
    driver = b.dps.backend.call
    driver.return_value = {"ok": True, "status": {**SETTINGS, "vset": 25}}
    assert (await post(c, "dps/prepare_on", 409))["error"] == "guard_v"
    driver.return_value = {"ok": True, "status": SETTINGS.copy()}
    token = (await post(c, "dps/prepare_on"))["token"]
    driver.return_value["status"]["protection"] = "OVP"
    assert (await post(c, "dps/on", 409, token=token))["error"] == "protection"
    assert all(k.args[0]["cmd"] == "status" for k in driver.await_args_list)
    driver.return_value = {"ok": True, "status": SETTINGS.copy()}
    token = (await post(c, "dps/prepare_on"))["token"]
    driver.side_effect = [driver.return_value, {"ok": True, "output": "RUN"}, {"ok": False}]
    result = await post(c, "dps/on", 409, token=token)
    assert result["error"] == "readback_differs" and "unconfirmed" in result["message"]
    req = driver.await_args_list[-2].args[0]
    assert req["expected_vset"] == 5 and req["expected_iset"] == .25 and req["expected_port"] == "mock"
    assert driver.call_args.args[0] == {"cmd": "off"}
    assert (await post(c, "dps/on", 409, token=token))["error"] == "no_confirmation"


@pytest.mark.parametrize("stage", ["prepare", "confirm"])
async def test_off_wins_while_readback_pending(api, stage):
    c, b = api
    token = (await post(c, "dps/prepare_on"))["token"]
    started, finish = asyncio.Event(), asyncio.Event()

    async def slow_read(req):
        if req["cmd"] == "status":
            started.set()
            await finish.wait()
            return {"ok": True, "status": SETTINGS}
        assert req["cmd"] == "off"
        return {"ok": True, "output": "STOP"}

    b.dps.backend.call.side_effect = slow_read
    command = "dps/prepare_on" if stage == "prepare" else "dps/on"
    pending = asyncio.create_task(post(c, command, 409, token=token))
    await asyncio.wait_for(started.wait(), 2)
    await asyncio.wait_for(post(c, "dps/off"), 2)
    finish.set()
    assert (await pending)["error"] in ("superseded", "no_confirmation")
    assert not b.on_tokens


async def test_gate_revoked_while_waiting_and_generator_values_forwarded(api):
    c, b = api
    await post(c, "o2/control", enabled=True)
    async with b.o2_lock:
        task = asyncio.create_task(post(c, "o2/mode", 403, mode="gen"))
        async with asyncio.timeout(2):
            while not b.o2_lock._waiters:
                await asyncio.sleep(.005)
        await post(c, "o2/control", enabled=False)
        await post(c, "o2/control", enabled=True)
    assert (await task)["error"] == "read_only"
    b.o2.backend.call.assert_not_called()
    await post(c, "o2/gen", action="fm", values=[1, 2, 5])
    assert b.o2.backend.call.call_args.args[0]["values"] == [1, 2, 5]


async def test_session_project_history_and_files(api):
    c, b = api
    await post(c, "project/create", name="project")
    sid = (await post(c, "session/start", name="work"))["session"]["id"]
    await post(c, "note", text="one")
    await post(c, "session/stop")
    sessions = await (await c.get("/api/sessions", headers=H)).json()
    assert sessions["dir"] == b.sync.session_base() and sessions["sessions"][0]["id"] == sid
    events = (await (await c.get(f"/api/events?id={sid}", headers=H)).json())["events"]
    assert [e["seq"] for e in events] == [1, 2, 3] and all(e["session_id"] == sid for e in events)
    assert (await c.get(f"/files/{sid}/events.jsonl", headers=H)).status == 200
    assert (await c.get("/api/events?id=bad/path", headers=H)).status == 400
    assert (await c.get(f"/api/events?id={sid}&limit=oops", headers=H)).status == 400
    report = await post(c, "session/export", id=sid)
    assert Path(report["dir"]).parent == Path(b.sync.session_base()) / "reports"
    assert b.sync.dirty


async def test_checklist_edits_are_atomic(api):
    c, b = api
    await post(c, "session/start", name="checklist")
    await post(c, "checklist/step", 400, step="A1", done=True, verdict="wrong")
    assert b.checklist.step("A1")["done"] is False
    await post(c, "checklist/reading", 400, step="A2")
    for v in (False, "NaN", "inf"):
        await post(c, "checklist/reading", 409, step="A2", check="vin_gnd", source="manual", value=v)


async def test_recording_finalization_and_chunk_order(api):
    c, b = api
    rec = await post(c, "rec/start", mime="video/mp4")
    rid = rec["rec"]
    url = f"/api/rec/chunk?rec={rid}&seq="
    await post(c, "session/stop", 409)
    assert (await c.post(url + "x", headers=H, data=b"x")).status == 400
    assert (await c.post(url + "1", headers=H, data=b"y")).status == 409
    assert (await c.post(url + "0", headers=H, data=b"first")).status == 200
    await post(c, "rec/stop", 400, rec=rid, seconds="wrong")
    assert rid in b.recs
    await post(c, "rec/stop", rec=rid, seconds=1.2)
    await post(c, "session/stop")
    assert Path(rec["file"]).read_bytes() == b"first"


async def test_camera_metadata_follows_live_tab(api):
    c, b = api
    async def wait_for(name):
        async with asyncio.timeout(2):
            while b.frame.get("camera") != name:
                await asyncio.sleep(.01)
    first = await c.ws_connect("/ws", headers=H)
    second = await c.ws_connect("/ws", headers=H)
    await first.send_json([])
    await first.send_json({"type": "camera", "live": True, "w": 12})
    for ws, name in ((first, "A"), (second, "B")):
        await ws.send_json({"type": "camera", "live": True, "device": name, "w": 640, "h": 480})
        await wait_for(name)
    await second.close()
    await wait_for("A")
    await first.send_json({"type": "camera", "live": False})
    await wait_for(None)
    await first.close()


async def test_capture_measures_saved_frame_and_errors_clear_history(api):
    c, b = api
    b.state["scope"] = {"ok": True, "measure": {"stale": True}}
    b.o2.backend.call.return_value = {"ok": True, "capture_channels": {
        "ch1": {"dt_s": .01, "volts": [0., 2., 0., -2.] * 30}}}
    event = (await post(c, "o2/capture"))["event"]
    assert event["data"]["measure"]["ch1"]["calc"]["vpp"] == 4
    b.scope_full = {"stale": True}
    b.o2.backend.call.return_value = {"ok": False, "error": "no_scope"}
    await b.fetch_scope()
    assert b.scope_full == {}


async def test_no_false_off_confirmation(api):
    c, b = api
    b.dps.backend.call.return_value = {"ok": True}
    result = await post(c, "dps/off", 409)
    assert result["error"] == "no_readback" and "unconfirmed" in result["message"]


async def test_waiting_dps_writes_cancelled_by_off(api):
    c, b = api
    b.dps.backend.call.return_value = {"ok": True, "output": "STOP"}
    async with b.dps_lock:
        change = asyncio.create_task(post(c, "dps/set", 409, v=5))
        async with asyncio.timeout(2):
            while not b.dps_lock._waiters:
                await asyncio.sleep(.005)
        await post(c, "dps/off")
    assert (await change)["error"] == "superseded"
    b.dps.backend.call.assert_awaited_once_with({"cmd": "off"})


async def test_no_unintended_auto_connect_from_bad_settings(api):
    Path(extras.SETTINGS_PATH).write_text('{"dps":{"auto_connect":"false"},"o2":{"auto_connect":1}}')
    settings = extras.load_settings()
    assert all(settings[k]["auto_connect"] is False for k in ("dps", "o2"))


async def test_instrument_checklist_is_session_local_and_read_only(api, tmp_path, monkeypatch):
    import report
    c, bench = api
    monkeypatch.setattr(report, "REPORT_DIR", str(tmp_path / "reports"))
    original = bench.checklist_def
    await post(c, "session/start", 400, name="unknown", checklist="../other")
    assert bench.session is None
    work = (await post(c, "session/start", name="Instrument checks", checklist="instruments"))["session"]
    assert bench.checklist_def["id"] == "instruments"
    await post(c, "session/start", 409, name="replacement")
    assert not bench.o2_control and not bench.recs
    # Meter values must come from the selected function with HOLD and REL off.
    st = {"mode": "DMM", "dmm_state": {"hold": False, "rel": False},
          "dmm": {"function": "ACV", "age_ms": 0, "unit": "V", "value": 1.55}}
    bench.state["o2"] = {"connected": True, "at": app.now(), "status": st}
    await post(c, "checklist/reading", 409, step="M2", check="cell")
    st["dmm"]["function"] = "DCV"
    for key in ("hold", "rel"):
        st["dmm_state"][key] = True
        await post(c, "checklist/reading", 409, step="M2", check="cell")
        st["dmm_state"][key] = False
    cell = await post(c, "checklist/reading", step="M2", check="cell")
    assert cell["check"]["verdict"] == "pass"
    dps = {"output": "STOP", "mode": "CV", "vset": 3, "iout": .030, "protection": "OK"}
    bench.state["dps"] = {"connected": True, "at": app.now(), "status": dps}
    setting = await post(c, "checklist/reading", step="P1", check="vset")
    assert setting["check"]["verdict"] == "pass"
    await post(c, "checklist/reading", 409, step="P3", check="iout")
    dps["output"] = "RUN"
    await post(c, "checklist/reading", 409, step="P1", check="vset")
    await post(c, "checklist/reading", 409, step="P4", check="iout")
    loaded = await post(c, "checklist/reading", step="P3", check="iout")
    assert loaded["check"]["value"] == 30 and loaded["check"]["verdict"] == "pass"
    dps["output"] = "STOP"
    bad = await post(c, "checklist/reading", step="S1", check="freq", source="manual", value=1.2, unit="kHz")
    assert bad["check"]["verdict"] == "fail"
    await post(c, "session/stop")
    assert bench.checklist_def is original
    exported = await post(c, "session/export", id=work["id"])
    for key in ("md", "html"):
        doc = Path(exported[key]).read_text()
        assert "Session checklist" in doc and "S1 Channel 1" in doc and "1200 Hz" in doc
        assert doc.index("S1 Channel 1") < doc.index("P3 Loaded voltage")
    await post(c, "session/start", name="normal")
    assert bench.checklist.defn is original
    bench.dps.backend.call.assert_not_called()
    bench.o2.backend.call.assert_not_called()
