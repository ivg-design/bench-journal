"""Overlay coordinates, calibration and measurement math (server/overlays.py; the UI mirrors it in cam.js)."""
import os, sys, time
import numpy as np
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import overlays as ovl

FR = {"camera": "fake", "w": 1920, "h": 1080}


@pytest.fixture
def cals(tmp_path):
    return ovl.Calibrations(path=str(tmp_path / "cal.json"))


def test_px_norm_roundtrip():
    pts = ovl.normalize_points([[960, 540], [0, 1080]], "px", FR, None)
    assert pts == [[0.5, 0.5], [0.0, 1.0]]


def test_calibration_and_mm(cals):
    c = cals.add("fake", 1920, 1080, "4.5x", px_len=1000, real_len=10, unit="mm", author="user")
    assert c["px_per_mm"] == pytest.approx(100.0)
    cal, warn = cals.resolve(FR)
    assert cal and warn is None
    # line 300 x 400 px → 500 px → 5.000 mm
    pts = ovl.normalize_points([[200, 200], [500, 600]], "px", FR, cal)
    m = ovl.measure("line", pts, 1920, 1080, cal["px_per_mm"])
    assert m["length_px"] == pytest.approx(500, abs=0.02) and m["length_mm"] == pytest.approx(5.0, abs=1e-3)
    assert ovl.fmt_measure(m) == "5.000 mm"
    # mm coordinates: (2.5 mm, 1 mm) from the top-left → (250 px, 100 px)
    p = ovl.normalize_points([[2.5, 1.0]], "mm", FR, cal)[0]
    assert p[0] * 1920 == pytest.approx(250, abs=0.01) and p[1] * 1080 == pytest.approx(100, abs=0.01)
    # µm calibration unit
    c2 = cals.add("fake", 1920, 1080, "10x", px_len=500, real_len=200, unit="um", author="user")
    assert c2["px_per_mm"] == pytest.approx(2500.0)


def test_rect_circle_angle(cals):
    cal = cals.add("fake", 1920, 1080, "x", 1000, 10, "mm", "user")
    pp = lambda pts: ovl.normalize_points(pts, "px", FR, cal)
    r = ovl.measure("rect", pp([[100, 100], [400, 250]]), 1920, 1080, 100)
    assert r["w_mm"] == pytest.approx(3.0, abs=1e-5) and r["h_mm"] == pytest.approx(1.5, abs=1e-5)
    c = ovl.measure("circle", pp([[500, 500], [550, 500]]), 1920, 1080, 100)
    assert c["diameter_mm"] == pytest.approx(1.0)
    a = ovl.measure("angle", pp([[600, 300], [500, 300], [500, 200]]), 1920, 1080, None)
    assert a["angle_deg"] == pytest.approx(90.0)
    assert ovl.fmt_measure(ovl.measure("line", pp([[0, 0], [30, 40]]), 1920, 1080, 100)) == "500 µm"


def test_resolution_change_refuses_mm(cals):
    cals.add("fake", 1920, 1080, "x", 1000, 10, "mm", "user")
    cal, warn = cals.resolve({"camera": "fake", "w": 1280, "h": 720})
    assert cal is None and "NOT shown" in warn
    with pytest.raises(ovl.InputError):
        ovl.normalize_points([[1, 1]], "mm", {"camera": "fake", "w": 1280, "h": 720}, cal)


def test_ttl_and_clear_per_author():
    o = ovl.Overlays()
    a = o.add("arrow", [[0.1, 0.1], [0.2, 0.2]], "agent", color="attention", ttl=1)
    b = o.add("pin", [[0.5, 0.5]], "agent-b", number=1)
    c = o.add("line", [[0.1, 0.1], [0.3, 0.3]], "user")
    assert len(o.list()) == 3
    assert o.expire(time.time() + 2) == [a["id"]]
    o.add("circle", [[0.4, 0.4], [0.45, 0.4]], "agent")
    assert sorted(x["author"] for x in o.list()) == ["agent", "agent-b", "user"]
    o.clear(author="agent")
    assert sorted(x["author"] for x in o.list()) == ["agent-b", "user"]
    o.clear(agents_only=True)
    assert [x["id"] for x in o.list()] == [c["id"]]


def test_bad_inputs():
    o = ovl.Overlays()
    with pytest.raises(ovl.InputError):
        o.add("blob", [[0, 0]], "x")
    with pytest.raises(ovl.InputError):
        o.add("line", [[0, 0]], "x")
    with pytest.raises(ovl.InputError):
        o.add("pin", [[0, 0]], "x", color="neon")
    with pytest.raises(ovl.InputError):
        ovl.normalize_points([[0, 0]], "px", {}, None)   # no frame
    with pytest.raises(ovl.InputError):
        ovl.normalize_points([[9, 9]], "norm", FR, None)  # far outside


def test_invalid_updates_are_atomic():
    ovs = ovl.Overlays()
    o = ovs.add("line", [[0.1, 0.1], [0.2, 0.2]], "user", label="keep")
    original = dict(o)
    for bad in ({"points": [[0, 0]]}, {"color": "#nope!!"}, {"color": []}, {"stroke": "nan"},
                {"kind": "angle"}, {"ttl": 0}, {"ttl": "invalid"}):
        with pytest.raises(ovl.InputError):
            ovs.update(o["id"], label="changed", **bad)
        assert o == original
    ovs.update(o["id"], visible=False)
    assert o["label"] == "keep"
    ovs.update(o["id"], label=None)
    assert o["label"] is None


def test_translation_in_world_space_preserves_length():
    cal = {"model": {"kind": "plane", "H": [[0.02, 0, 4], [0, 0.02, 3], [0, 0.0005, 1]]}}
    points = [[0.1, 0.2], [0.6, 0.7]]
    moved = ovl.translate_points(points, 1, 2, "mm", FR, cal)
    world = lambda pts: ovl.cb.px_to_mm(cal, [ovl.to_px(p, FR["w"], FR["h"]) for p in pts])
    assert np.allclose(world(moved) - world(points), [[1, 2], [1, 2]], atol=1e-6)
    assert ovl.translate_points(points, -192, -108, "px", FR, None) == [[0, 0.1], [0.5, 0.6]]
