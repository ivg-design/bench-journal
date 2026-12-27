"""Offline journal, export and chart tests. All attachments and sessions are synthetic."""
import csv
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from api_body import BENCH
from PIL import Image

import checklist
import extras
import report
import session


@pytest.fixture
def journal(tmp_path):
    s = session.Session.create("Rail <A>", root=tmp_path / "sessions")
    yield s
    if s.stopped is None:
        s.close()


def test_session_isolation(journal, tmp_path):
    root = Path(journal.folder).parent
    assert datetime.fromisoformat(session.iso(0)).timestamp() == 0
    other = session.Session.create(journal.name, root=root)
    other.close()
    assert other.id != journal.id
    (root / "other").symlink_to(other.folder, target_is_directory=True)
    assert {s["id"] for s in session.list_sessions(root)} == {other.id, journal.id}
    with pytest.raises(ValueError):
        journal.path("..", other.id, "events.jsonl")


def test_render_dark_report_from_moved_session(journal, tmp_path, monkeypatch):
    journal.dps_row(journal.started + 15, {"vout": 3.3})
    journal.dmm_row(journal.started + 16, {"function": "DCV", "value": 3.3, "unit": "V"}, "DMM")
    for kind, folder, key in [("snapshot", "images", "file"), ("composite", "images", "file"),
                              ("chart_export", "charts", "png"), ("o2_capture", "scope", "png")]:
        dest = Path(journal.path(folder, kind + ".png"))
        dest.parent.mkdir(exist_ok=True)
        Image.new("RGB", (100, 80), "#555555").save(dest)
        journal.event({"type": kind, "ts": journal.started + 1, "t": session.iso(journal.started + 1),
                       "data": {key: "/different/computer/" + dest.name,
                                "measurements": [{"kind": "line", "measure": "2 mm", "uncertainty": "± 1 µm"}]}})
    d = checklist.load_definition(Path(__file__).resolve().parents[1] / "checklist" / "example-first-power-up.json")
    ck = checklist.ChecklistState(journal.folder, d)
    ck.record("B3", "v33", 3.3, "V", {"source": "manual"})
    monkeypatch.setattr(checklist, "load_definition", lambda: {"id": "other", "sections": []})
    journal.close()
    r = report.export(journal.folder, tmp_path / "out")
    assert (r["images"], r["plots"]) == (4, 2)
    doc = Path(r["html"]).read_text()
    assert "color-scheme:dark" in doc and "data:image/svg+xml;base64," in doc
    assert "Rail &lt;A&gt;" in doc and "0:00:16" in doc
    assert "2 mm ± 1 µm" in doc and "B3 3.3 V rail" in doc and "3.3 V → pass" in doc
    assert "Vout 3.300" in doc and "Iout" not in doc.split("<h2>Summary</h2>")[1].split("</ul>")[0]
    assert "B3 3.3 V rail" in Path(r["md"]).read_text()
    for name in ("dps", "dmm"):
        with Image.open(Path(r["dir"]) / "plots" / (name + ".png")) as img:
            assert max(img.getpixel((0, 0))[:3]) < 60


def test_export_does_not_erase_session_or_previous_report(journal, tmp_path, monkeypatch):
    journal.close()
    with pytest.raises(ValueError):
        report.export(journal.folder, Path(journal.folder).parent)
    assert Path(journal.path("session.json")).exists()
    dest = tmp_path / "out"
    r = report.export(journal.folder, dest)
    path = Path(r["html"])
    keep = path.parent / "personal.txt"
    keep.write_text("keep")
    report.export(journal.folder, dest)
    before = path.read_bytes()
    monkeypatch.setattr(report, "_MASTHEAD", tmp_path / "missing.svg")
    with pytest.raises(FileNotFoundError):
        report.export(journal.folder, dest)
    assert path.read_bytes() == before and keep.read_text() == "keep"


@pytest.fixture
def chart(journal):
    return SimpleNamespace(
        session=journal,
        state={"scope": {"channels": {"ch1": {"t": [0], "v": [0]}}}},
        scope_full={"ch1": {"t": [0, 1], "v": [1, 2]}, "ch2": {"t": [0, 0.5, 1.0, 1.5], "v": [3, 4, 5, 6]}},
        markers=[], annotations=[], levels=[], hist_dps=[], hist_dmm=[], cursors={},
        ensure_session=lambda *_: journal, event=lambda *_a, **_kw: {}, broadcast=lambda *_: None,
    )


def test_scope_export_uses_all_samples_and_distinct_timestamps(chart):
    a, b = [extras.export_chart(chart, "scope", 0, 2) for _ in range(2)]
    assert a != b and all(Path(p).is_file() for p in a + b)
    with open(a[0]) as f:
        assert list(csv.reader(f)) == [["t_s", "ch1_v", "ch2_v"], ["0", "1", "3"],
                                      ["0.5", "", "4"], ["1", "2", "5"], ["1.5", "", "6"]]
    assert extras.marker_values(chart, "scope", 0.5)["ch1_v"] == 1.5
    assert extras._value_at(chart, "scope", 0, "ch1") == 1
    assert extras._value_at(chart, "scope", 1, "ch1") == 2
    assert extras._value_at(chart, "scope", 1.1, "ch1") is None


def request_for(bench, **payload):
    async def read():
        return json.dumps(payload).encode()
    return SimpleNamespace(app={BENCH: bench}, headers={}, method="POST", can_read_body=True, read=read)


@pytest.mark.asyncio
async def test_chart_markers_unique_and_cursor_validation_atomic(chart):
    async def marker(kind):
        r = await extras.api_chart_marker(request_for(chart, chart=kind, t=0))
        return json.loads(r.body)["marker"]["name"]
    assert await marker("dps") == "D1"
    assert await marker("dps") == "D2"
    assert await marker("dmm") == "M1"
    chart.markers.pop(0)
    assert await marker("dps") == "D3"
    assert await marker("scope") == "S1"
    assert (await extras.api_chart_marker(request_for(chart, chart="scope", t="nan"))).status == 400
    assert (await extras.api_chart_level(request_for(chart, chart="dps", y="inf"))).status == 400
    assert (await extras.api_chart_export(request_for(chart, chart="dps", t0=30, t1=20))).status == 400
    assert (await extras.api_chart_cursor(request_for(chart, chart="scope", x1=1, x2="bad"))).status == 400
    assert chart.cursors == {}


def test_dmm_delta_rejects_incompatible_readings():
    with pytest.raises(ValueError):
        extras.delta({"chart": "dmm", "t": 0, "values": {"value": 1, "unit": "V"}},
                     {"chart": "dmm", "t": 1, "values": {"value": 2, "unit": "A"}})


@pytest.mark.asyncio
async def test_multipart_images_reject_bad_metadata_and_layout(chart):
    import io
    from aiohttp import FormData, web
    from aiohttp.test_utils import TestClient, TestServer

    png = io.BytesIO()
    Image.new("RGB", (8, 8), "#333333").save(png, "PNG")
    chart.pending_snaps = {}
    chart.settings = {"composite": {"current": {"main": "cam", "pips": []}}}
    app = web.Application()
    app[BENCH] = chart
    app.router.add_post("/composite", extras.api_upload_composite)
    async with TestClient(TestServer(app)) as client:
        for meta in ("broken", "[]", '{"req": []}', '{"layout":{"main":"cam","pips":[1]}}', '{}'):
            data = FormData()
            data.add_field("meta", meta)
            data.add_field("composite", png.getvalue(), filename="camera.png")
            response = await client.post("/composite", data=data)
            result = await response.json()
            if meta == "{}":
                assert response.status == 200 and Path(result["file"]).read_bytes() == png.getvalue()
            else:
                assert response.status == 400 and not result["ok"]
                assert not list(Path(chart.session.path("images")).iterdir())


@pytest.mark.parametrize("tile", [{"src": "cam", "x": 1}, {"src": "cam", "x": "nan", "y": 0}, "cam"])
def test_layout_validates_tiles(tile):
    with pytest.raises(ValueError):
        extras.norm_layout({"main": "scope", "pips": [tile]})
