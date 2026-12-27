"""End-to-end HTTP/WS contracts using in-memory instruments and temporary session folders."""
import asyncio
import json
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


async def test_manual_timeline_removal_and_undo(api):
    c, b = api
    await post(c, "project/create", name="edits")
    s = (await post(c, "session/start", name="journal"))["session"]
    target = {"session_id": s["id"], "started_ts": s["started_ts"]}
    path = Path(s["folder"]) / "events.jsonl"

    async def manual(kind, text):
        r = await c.post("/api/" + kind, headers={**H, "X-Bench-UI": "1"}, json={"text": text})
        return (await r.json())["event"]

    note = await manual("note", "wrong Ω value")
    marker = await manual("marker", "mistaken marker")
    original = path.read_bytes()
    result = await post(c, "events/remove", seq=marker["seq"], **target)
    assert result["timeline"]["undo"] == {"seq": marker["seq"], "type": "marker"}
    assert result["counts"]["events"] == 2
    assert (await manual("note", "keep this"))["seq"] == marker["seq"] + 1
    await post(c, "events/remove", seq=note["seq"], **target)
    assert "wrong" not in b.sync.message(b.sync.active()) and "mistaken" not in b.sync.message(b.sync.active())
    assert "wrong" not in path.read_text() and "mistaken" not in path.read_text()
    history = await (await c.get("/api/events?limit=2", headers=H)).json()
    assert [e["seq"] for e in history["events"]] == [1, 4]
    assert history["counts"]["notes"] == 1 and history["timeline"]["undo"]["seq"] == note["seq"]
    await post(c, "events/restore", 409, seq=marker["seq"], **target)
    assert (await post(c, "events/restore", seq=note["seq"], **target))["restored"] == note
    assert (await post(c, "events/restore", seq=marker["seq"], **target))["restored"] == marker
    assert path.read_bytes().startswith(original)
    assert b.session.counts["events"] == 4 and b.session.counts["notes"] == 2
    await post(c, "events/remove", seq=note["seq"], **target)
    await post(c, "events/remove", seq=marker["seq"], **target)
    await post(c, "session/stop")
    await post(c, "events/restore", 409, seq=marker["seq"], **target)
    saved = await (await c.get("/api/events?id=" + s["id"], headers=H)).json()
    assert [e["seq"] for e in saved["events"]] == [1, 4, 5]
    export = await post(c, "session/export", id=s["id"])
    for key in ("md", "html"):
        doc = Path(export[key]).read_text()
        assert "keep this" in doc and "wrong" not in doc and "mistaken" not in doc


async def test_timeline_protects_automatic_history_and_stale_sessions(api):
    c, b = api
    agent = (await post(c, "note", text="external", author="other"))["event"]
    s = b.session
    target = {"session_id": s.id, "started_ts": s.started}
    device = b.event("dps_set", "ui", data={"v": 5})
    chart = b.event("chart_marker", "ui", text="D1")
    note = b.event("note", "ui", text="editable")
    path = Path(s.folder) / "events.jsonl"
    original = path.read_bytes()
    for seq in [1, 2, agent["seq"], device["seq"], chart["seq"]]:
        await post(c, "events/remove", 409, seq=seq, **target)
    for seq in (True, 0, 1.5, "3", 100):
        await post(c, "events/remove", 400, seq=seq, **target)
    await post(c, "events/remove", 409, session_id=s.id, started_ts=0, seq=note["seq"])
    await post(c, "events/remove", 409, session_id="other", started_ts=s.started, seq=note["seq"])
    assert path.read_bytes() == original


async def test_timeline_failure_keeps_append_stream(api, monkeypatch):
    c, b = api
    await post(c, "session/start", name="errors")
    s = b.session
    note = b.event("note", "ui", text="preserve me")
    path = Path(s.folder) / "events.jsonl"
    original = path.read_bytes()
    with monkeypatch.context() as m:
        def fail(*args):
            raise OSError("cannot replace")
        m.setattr(session.os, "replace", fail)
        await post(c, "events/remove", 500, session_id=s.id, started_ts=s.started, seq=note["seq"])
    assert s.timeline_state()["undo"] is None and s.counts["notes"] == 1
    assert path.read_bytes() == original and not list(path.parent.glob("*.tmp"))
    assert b.event("marker", "ui", text="after failure")["seq"] == 3
    assert "after failure" in path.read_text()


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


@pytest.mark.parametrize("field", ["channels", "capture_channels"])
@pytest.mark.parametrize("span", [1, 2, 3])
async def test_low_adc_span_preserves_volts_without_spurious_timing(field, span):
    raw = ([132] * 5 + [132 + span] * 5) * 30
    volts = [round((sample - 128) * .01885, 4) for sample in raw]
    reply = {field: {"ch1": {"raw": raw, "volts": volts, "dt_s": .00001}},
             "scope": {"ch1_enabled": True, "ch1_vpp_v": 1.547, "ch1_freq_hz": 0}}
    _, _, meas = app.Bench.scope_data(reply)
    calc = meas["ch1"]["calc"]
    assert meas["ch1"]["fw"]["vpp"] == 1.547
    assert calc["vpp"] == pytest.approx(max(volts) - min(volts))
    if span < 3:
        assert calc["timing_unresolved"] and calc["cycles"] == 0
        assert all(calc[k] is None for k in ("freq", "period", "duty_pos", "duty_neg", "rise", "fall"))
    else:
        assert calc["freq"] == pytest.approx(10000)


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


async def test_full_dmm_history_retains_single_sample_contact(api):
    c, b = api
    await post(c, "session/start", name="Long meter run")
    start = 1_700_000_000
    opened = {"function": "DIODE", "unit": "V", "overload": True, "status": "OK"}
    contact = {**opened, "unit": "Ω", "overload": False, "value": 0}
    for i in range(8002):
        b.session.dmm_row(start + i, contact if i == 1 else opened, "DMM")

    url = "/api/history?chart=dmm"
    preview = (await (await c.get(url, headers=H)).json())["rows"]
    assert [row[0] for row in preview] == list(range(start, start + 8002, 3))
    full = (await (await c.get(url + "&full=1", headers=H)).json())["rows"]
    assert [row[0] for row in full] == list(range(start, start + 8002))
    assert full[:3] == [[start, None, "V", "DIODE", True, "OK"],
                        [start + 1, 0, "Ω", "DIODE", False, "OK"],
                        [start + 2, None, "V", "DIODE", True, "OK"]]
    interval = await c.get(f"{url}&full=1&t0={start + 1}&t1={start + 2}", headers=H)
    assert (await interval.json())["rows"] == full[1:3]


async def test_full_dmm_history_never_falls_back_to_recent_telemetry(api):
    c, b = api
    url = "/api/history?chart=dmm"
    previous = [1_700_000_000, 0, "Ω", "DIODE", False, "OK"]
    b.hist_dmm.append(previous)
    assert (await (await c.get(url + "&full=1", headers=H)).json())["rows"] == []
    await post(c, "session/start", name="Empty meter run")
    assert (await (await c.get(url, headers=H)).json())["rows"] == [previous]
    assert (await (await c.get(url + "&full=1", headers=H)).json())["rows"] == []
    b.session.dmm_row(previous[0] + 1, {"function": "DCV", "value": 5, "unit": "V"}, "DMM")
    empty_range = await c.get(f"{url}&full=1&t1={previous[0]}", headers=H)
    assert (await empty_range.json())["rows"] == []


async def test_meter_short_touch_and_resume(api, monkeypatch):
    """Three serial lines in one event-loop turn, including the brief contact."""
    from drivers.o2c23t import O2C23TDirect
    c, b = api
    session_info = (await post(c, "session/start", name="Contact test", checklist="instruments"))["session"]
    sid = session_info["id"]
    await post(c, "session/resume", 409, id=sid)
    await post(c, "checklist/step", step="M1", note="Continuity")
    b.state["o2"] = {"connected": True, "status": {"port": "mock"}}
    driver = O2C23TDirect(on_event=lambda ev: b.driver_event("o2", ev))
    driver._bind_loop()
    driver._port = "mock"
    received = []
    monkeypatch.setattr(b, "broadcast", lambda msg: received.append(msg))
    for line in ["$DMM,DIODE,OPEN,V,OK", "$DMM,DIODE,0.0,OHM,OK", "$DMM,DIODE,OPEN,V,OK"]:
        driver._on_line(line)
    await asyncio.sleep(0)
    rows = [m["o2"]["status"]["dmm"] for m in received if m["type"] == "o2"]
    assert [(r["value"], r["unit"], r["overload"]) for r in rows] == [
        (None, "V", True), (0.0, "Ω", False), (None, "V", True)]
    assert len(b.hist_dmm) == 3
    assert b.session.counts["dmm_rows"] == 3
    driver._on_line("$DMM,DIODE,1,OHM,OK")
    driver._reset_telemetry()
    await asyncio.sleep(0)
    assert len(b.hist_dmm) == 3
    await post(c, "chart/marker", chart="dmm", t=b.hist_dmm[1][0], label="touch")
    await post(c, "session/stop")
    await post(c, "session/resume", 409, id="../outside")
    b.hist_dmm.clear()
    resumed = (await post(c, "session/resume", id=sid))["session"]
    assert resumed["running"] and resumed["counts"]["dmm_rows"] == 3
    assert b.checklist.step("M1")["note"] == "Continuity"
    assert b.markers[0]["values"]["unit"] == "Ω" and b.markers[0]["values"]["value"] == 0
    assert [r[1:] for r in b.hist_dmm] == [[None, "V", "DIODE", True, "OK"],
                                        [0, "Ω", "DIODE", False, "OK"], [None, "V", "DIODE", True, "OK"]]
    assert not b.o2_control
    assert (await post(c, "note", text="Continue"))["event"]["seq"] == resumed["counts"]["events"] + 1
    await post(c, "session/stop")
    folder = Path(resumed["folder"])
    events = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]
    assert [e["data"]["app_version"] for e in events if e["type"] in ("session_start", "session_resume")] == [
        app.VERSION, app.VERSION]
    (folder / "untrusted").symlink_to(folder / "dmm.csv")
    await post(c, "session/resume", 409, id=sid)
    assert not b.session


async def test_versioned_ui(api):
    c, _ = api
    r = await c.get("/", headers=H)
    page = await r.text()
    version = (await (await c.get("/api/state", headers=H)).json())["version"]
    assert r.status == 200 and r.headers["Cache-Control"] == "no-store"
    assert "__BJ_VERSION__" not in page
    assert f'title="Bench Journal {version}"' in page
    assert f'/static/js/core.js?v={version}"' in page
    assert f'/static/style.css?v={version}"' in page


async def test_project_layout_selection(api, monkeypatch):
    c, b = api
    monkeypatch.setattr(b.sync, "root", app.SESSIONS_DIR)
    monkeypatch.setattr(app.syncmod, "token_get", lambda: None)
    await post(c, "project/create", 400, name="Invalid", layout="garbage")
    result = await post(c, "project/create", name="Scope test", layout="shared")
    assert result["project"]["branch"] == "projects/scope-test"
    assert result["project"]["layout"] == "shared"
    result = await post(c, "project/create", name="Separate test")
    assert result["project"]["branch"] == "main"
    assert result["project"]["layout"] == "separate"


async def test_bench_is_configured_locally_and_only_for_scope(api, monkeypatch):
    client, bench = api
    monkeypatch.setattr(extras, "bench_configured", lambda: False)
    await post(client, "o2/link/settings", 409, backend="bench")
    monkeypatch.setattr(extras, "bench_configured", lambda: True)
    await post(client, "dps/link/settings", 400, backend="bench")
    await post(client, "o2/link/settings", backend="bench")
    assert extras.load_settings()["o2"]["backend"] == "bench"
    assert bench.settings["dps"]["backend"] == "direct"
    await post(client, "o2/link/settings", backend="direct")
    assert extras.load_settings()["o2"]["backend"] == "direct"


async def test_release_wins_when_a_connect_is_in_flight(api):
    client, bench = api
    started, finish = asyncio.Event(), asyncio.Event()

    async def slow_connect(port):
        started.set()
        await finish.wait()
        return {"ok": True}

    bench.o2.backend.connect = slow_connect
    bench.o2.backend.release.return_value = {"ok": True}
    pending = asyncio.create_task(post(client, "o2/link/connect"))
    await asyncio.wait_for(started.wait(), 1)
    await post(client, "o2/control", 409, enabled=True)
    await post(client, "o2/link/release")
    finish.set()
    assert (await pending)["error"] == "superseded"
    assert bench.link["o2"]["released"] and not bench.o2_control
    await post(client, "o2/control", 409, enabled=True)
