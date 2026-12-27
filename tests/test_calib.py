"""Calibration math (server/calib.py) on synthetic images with known geometry."""
import math, os, sys
import numpy as np
import cv2
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import calib as cb

RNG = np.random.default_rng(1234)
REPORT = {}          # achieved numbers, printed with -s (docs/CALIBRATION.md)


def _report(k, v):
    REPORT[k] = v
    print(f"[calib] {k}: {v}")


# ----------------------------------------------------------------------------- renderers
def _supersample(w, h, ss, value_of_px, chunk=48):
    """Average of value_of_px over ss x ss sub-samples per pixel (pixel centres at integer coords)."""
    out = np.empty((h, w), np.float64)
    off = (np.arange(ss) + 0.5) / ss - 0.5
    for y0 in range(0, h, chunk):
        y1 = min(h, y0 + chunk)
        ys = (np.arange(y0, y1)[:, None] + off[None, :]).ravel()
        xs = (np.arange(w)[:, None] + off[None, :]).ravel()
        X, Y = np.meshgrid(xs, ys)
        v = value_of_px(np.c_[X.ravel(), Y.ravel()]).reshape(len(ys), len(xs))
        out[y0:y1] = v.reshape(y1 - y0, ss, w, ss).mean(axis=(1, 3))
    return out


def _finish(img, blur=0.8, noise=3.0):
    if blur:
        img = cv2.GaussianBlur(img, (0, 0), blur)
    img = img + RNG.normal(0, noise, img.shape)
    return np.clip(np.round(img), 0, 255).astype(np.uint8)


def _pattern_value(pattern, pitch, cols, rows, world):
    X, Y = world[:, 0] / pitch, world[:, 1] / pitch
    if pattern == "checker":
        ix, iy = np.floor(X), np.floor(Y)
        inside = (ix >= -1) & (ix <= cols - 1) & (iy >= -1) & (iy <= rows - 1)
        black = inside & (((ix + iy) % 2) == 0)
    else:
        nx, ny = np.round(X), np.round(Y)
        inside = (nx >= 0) & (nx <= cols - 1) & (ny >= 0) & (ny <= rows - 1)
        black = inside & (np.hypot(X - nx, Y - ny) < 0.3)
    return np.where(black, 30.0, 220.0)


def render_grid(pattern, w, h, px_to_world, pitch, cols, rows, ss=4, blur=0.8, noise=3.0):
    v = _supersample(w, h, ss, lambda p: _pattern_value(pattern, pitch, cols, rows, px_to_world(p)))
    return _finish(v, blur, noise)


# ----------------------------------------------------------------------------- 1. ruler
P_TRUE = 23.37                     # px per 0.1 mm tick
ANG = 3.0


def _ruler_image(w=900, h=260, P=P_TRUE):
    c = np.array([(w - 1) / 2, (h - 1) / 2])
    a = math.radians(ANG)
    ca, sa = math.cos(a), math.sin(a)
    s_off = 4.21

    def val(p):
        d = p - c
        s = d[:, 0] * ca + d[:, 1] * sa
        t = -d[:, 0] * sa + d[:, 1] * ca
        k = np.round((s - s_off) / P)
        near = np.abs(s - s_off - k * P) < 1.6          # 3.2 px wide ticks
        top = np.where(k % 10 == 0, 50, np.where(k % 5 == 0, 35, 20))
        tick = near & (t >= -40) & (t <= top) & (np.abs(k) <= 17)
        return np.where(tick, 40.0, 210.0)

    img = _supersample(w, h, 4, val)
    img = _finish(img, blur=1.2, noise=8.0)

    def s_of(q):
        d = np.asarray(q, float) - c
        return d[..., 0] * ca + d[..., 1] * sa

    return img, c, (ca, sa), s_of, s_off


@pytest.mark.parametrize("aligned", [False, True])
def test_ruler_subpixel_period(aligned):
    img, c, (ca, sa), s_of, s_off = _ruler_image()
    if aligned:   # the user's line follows the ruler axis
        u, n = np.array([ca, sa]), np.array([-sa, ca])
        p1, p2 = c - 330 * u - 10 * n, c + 330 * u - 10 * n
    else:         # a horizontal line on a ruler turned 3 deg -> tilt correction
        p1, p2 = c + [-330, -10], c + [330, -10]
    r = cb.detect_ruler(img, p1, p2, 0.1, band_px=12)
    true = 0.1 / P_TRUE
    err = abs(r["mm_per_px"] - true) / true * 100
    s = s_of(np.array(r["ticks_px"]))
    off = s - s_off
    tick_err = np.abs(off - np.round(off / P_TRUE) * P_TRUE)
    _report(f"ruler{'_aligned' if aligned else '_horiz'}",
            dict(err_pct=round(err, 4), period=r["period_px"], tilt=r["tilt_deg"], angle=r["angle_deg"],
                 n=r["n_ticks"], max_tick_err_px=round(float(tick_err.max()), 3), spread_pct=r["spread_pct"]))
    assert err < 0.2
    assert r["n_ticks"] >= 25
    assert tick_err.max() < 0.5
    assert r["spread_pct"] < 2.0
    assert abs(r["angle_deg"] - ANG) < 0.5
    assert r["polarity"] == "dark"


def test_ruler_fine_pitch_line_overruns_ruler():
    """6.13 px period (barely resolved 3.2 px ticks) and a line 3x longer than the 35-tick ruler."""
    P = 6.13
    img, c, (ca, sa), s_of, s_off = _ruler_image(P=P)
    u, n = np.array([ca, sa]), np.array([-sa, ca])
    r = cb.detect_ruler(img, c - 300 * u - 10 * n, c + 300 * u - 10 * n, 0.1)
    err = abs(r["mm_per_px"] - 0.1 / P) / (0.1 / P) * 100
    _report("ruler_fine_overrun", dict(err_pct=round(err, 4), n=r["n_ticks"], spread_pct=r["spread_pct"]))
    assert r["n_ticks"] == 35            # only the real ticks, none from the empty part of the line
    assert err < 0.2


def test_ruler_rejects_blank():
    img = np.full((200, 400), 128, np.uint8)
    with pytest.raises(cb.CalibError):
        cb.detect_ruler(img, (20, 100), (380, 100), 0.1)


def test_combine_ruler():
    h = {"mm_per_px": 0.0100, "angle_deg": 2.0, "spread_pct": 0.3}
    v = {"mm_per_px": 0.0101, "angle_deg": 92.0, "spread_pct": 0.3}
    m, warns = cb.combine_ruler(h, v)
    assert m["mm_per_px_x"] == pytest.approx(0.0100, rel=2e-3)
    assert m["mm_per_px_y"] == pytest.approx(0.0101, rel=2e-3)
    assert any("differ" in w for w in warns)          # 1 % > 0.5 %: warned, both kept
    m2, w2 = cb.combine_ruler(h, dict(v, mm_per_px=0.01002))
    assert not any("differ" in w for w in w2)
    m3, w3 = cb.combine_ruler(h)
    assert m3["mm_per_px_x"] == m3["mm_per_px_y"] and w3


# ----------------------------------------------------------------------------- 2. grid + distortion
W, H = 1024, 768
SCALE = 41.2            # px/mm
ROT = 7.0
DIST = {"k1": -0.06, "k2": 0.0, "cx": (W - 1) / 2, "cy": (H - 1) / 2, "f": math.hypot(W, H) / 2}


def _grid_case(pattern):
    cols, rows, pitch = (9, 6, 1.5) if pattern == "checker" else (9, 7, 1.5)
    R = cb._rot(ROT)
    centre_w = np.array([(cols - 1) * pitch / 2, (rows - 1) * pitch / 2])
    t0 = np.array([(W - 1) / 2, (H - 1) / 2]) + [25, -18]       # board a little off-centre

    def px_to_world(p):
        ideal = cb.undistort_points(DIST, p)
        return ((ideal - t0) @ R) / SCALE + centre_w                 # R^-1 = R^T

    img = render_grid(pattern, W, H, px_to_world, pitch, cols, rows)
    return img, cols, rows, pitch


@pytest.mark.parametrize("pattern", ["checker", "dots"])
def test_grid_scale_with_distortion(pattern):
    img, cols, rows, pitch = _grid_case(pattern)
    rec = cb.detect_grid(img, pattern, cols, rows, pitch, model="scale", distortion=True)
    rec0 = cb.detect_grid(img, pattern, cols, rows, pitch, model="scale", distortion=False)
    m = rec["model"]
    true = 1 / SCALE
    ex = abs(m["mm_per_px_x"] - true) / true * 100
    ey = abs(m["mm_per_px_y"] - true) / true * 100
    erot = abs(m["rotation_deg"] - (-ROT))
    _report(f"grid_{pattern}", dict(err_x_pct=round(ex, 4), err_y_pct=round(ey, 4), rot=round(m["rotation_deg"], 4),
                                    rms_um=rec["rms_um"], max_um=rec["max_um"], k1=round(rec["distortion"]["k1"], 5),
                                    rms_um_no_dist=rec0["rms_um"], n=rec["n_points"]))
    assert rec["n_points"] == cols * rows and rec["id"] is None
    assert ex < 0.3 and ey < 0.3
    assert erot < 0.2
    assert rec["rms_um"] < 3.0
    assert rec["distortion"]["k1"] == pytest.approx(DIST["k1"], abs=0.01)
    assert rec0["rms_um"] > 4 * rec["rms_um"]          # without the lens model the fit is visibly worse
    assert rec0["distortion"] is None
    assert len(rec["residuals"]) == cols * rows and len(rec["residuals"][0]) == 3
    # px_to_mm through the distortion: distance between the outer corners of the grid
    pts = np.array(rec["points_px"])
    d = cb.distance_mm(rec, pts[0], pts[-1])
    assert d == pytest.approx(math.hypot((cols - 1) * pitch, (rows - 1) * pitch), rel=1e-3)


def test_grid_not_found_message():
    img = np.full((480, 640), 200, np.uint8)
    with pytest.raises(cb.CalibError, match="no grid found"):
        cb.detect_grid(img, "checker", 9, 6, 1.0)
    with pytest.raises(cb.CalibError, match="no grid found"):
        cb.detect_grid(img, "dots", 9, 7, 1.0)


def test_fit_scale_anisotropic_and_roundtrip():
    sx, sy, th = 0.0100, 0.0103, 12.0
    world = np.array([[x, y] for x in range(0, 10) for y in range(0, 8)], float)
    A = cb._rot(th) @ np.diag([sx, sy])
    img = (world - [3, 2]) @ np.linalg.inv(A).T + [400, 300]
    model, rms, mx, res = cb.fit_scale(img, world)
    assert model["mm_per_px_x"] == pytest.approx(sx, rel=1e-6)
    assert model["mm_per_px_y"] == pytest.approx(sy, rel=1e-6)
    assert model["rotation_deg"] == pytest.approx(th, abs=1e-5)
    assert rms < 1e-3
    cal = {"model": model, "distortion": DIST, "w": W, "h": H}
    p = np.array([[10.0, 20.0], [500.5, 300.25], [1000, 700]])
    assert np.allclose(cb.mm_to_px(cal, cb.px_to_mm(cal, p)), p, atol=1e-6)


# ----------------------------------------------------------------------------- 3. perspective
PW, PH = 1280, 720


def _persp_case():
    cols, rows, pitch = 9, 6, 10.0
    wq = np.float32([[-15, -15], [95, -15], [95, 65], [-15, 65]])
    iq = np.float32([[330, 120], [950, 120], [1150, 640], [130, 640]])
    G = cv2.getPerspectiveTransform(wq, iq)               # world mm -> image px
    Gi = np.linalg.inv(G)
    img = render_grid("checker", PW, PH, lambda p: cb._apply_h(Gi, p), pitch, cols, rows)
    return img, G, cols, rows, pitch


def test_perspective_plane_beats_scale():
    img, G, cols, rows, pitch = _persp_case()
    plane = cb.detect_grid(img, "checker", cols, rows, pitch, model="plane")
    scale = cb.detect_grid(img, "checker", cols, rows, pitch, model="scale")
    wp = np.array([[0, 0], [80, 0], [80, 50], [0, 50], [40, 25]], float)     # known world points
    ip = cb._apply_h(G, wp)
    pairs = [(0, 1), (1, 2), (0, 2), (3, 1), (4, 0), (2, 3)]

    def worst(cal):
        return max(abs(cb.distance_mm(cal, ip[a], ip[b]) - np.hypot(*(wp[a] - wp[b])))
                   / np.hypot(*(wp[a] - wp[b])) * 100 for a, b in pairs)

    ep, es = worst(plane), worst(scale)
    _report("perspective", dict(plane_worst_pct=round(float(ep), 4), scale_worst_pct=round(float(es), 2),
                                plane_rms_um=plane["rms_um"], scale_rms_um=scale["rms_um"]))
    assert ep < 0.5
    assert es > 2.0 and es > 10 * ep
    assert scale["rms_um"] > 20 * plane["rms_um"]
    # rectify: the top-down view is a square-pixel checker again
    m = 0.2
    top = cb.rectify(img, plane, m, [-12, -12, 92, 62])
    rec = cb.detect_grid(top, "checker", cols, rows, pitch, model="scale")
    _report("rectify", dict(mm_per_px_x=rec["model"]["mm_per_px_x"], mm_per_px_y=rec["model"]["mm_per_px_y"],
                            rot=rec["model"]["rotation_deg"], rms_um=rec["rms_um"]))
    assert rec["model"]["mm_per_px_x"] == pytest.approx(m, rel=3e-3)
    assert rec["model"]["mm_per_px_y"] == pytest.approx(m, rel=3e-3)
    assert abs(rec["model"]["rotation_deg"]) < 0.2


def test_fit_plane_ransac_outlier():
    world = np.array([[x, y] for x in range(0, 50, 10) for y in range(0, 40, 10)], float)
    G = np.array([[8.0, 1.0, 100], [0.3, 7.0, 80], [0.001, 0.0005, 1]])
    img = cb._apply_h(G, world)
    img[3] += [25, -30]                                    # one bad point
    m, rms, mx, res = cb.fit_plane(img, world, ransac=True, ransac_thresh_mm=0.5)
    good = np.delete(np.arange(len(world)), 3)
    assert np.allclose(cb.px_to_mm({"model": m}, img[good]), world[good], atol=1e-6)
    assert res[3][2] > 1000                                # the outlier's residual is reported


# ----------------------------------------------------------------------------- 4. compatible
def test_compatible():
    cal = {"camera": "scope-4k", "w": 1920, "h": 1080, "model": {"kind": "scale", "mm_per_px_x": 0.01,
                                                                 "mm_per_px_y": 0.01, "rotation_deg": 0}}
    assert cb.compatible(cal, "scope-4k", 1920, 1080) == (True, "ok")
    ok, why = cb.compatible(cal, "scope-4k", 1280, 720)
    assert not ok and "resolution" in why
    ok, why = cb.compatible(cal, "scope-4k", 1440, 1080)
    assert not ok and "aspect" in why
    ok, why = cb.compatible(cal, "webcam", 1920, 1080)
    assert not ok and "camera" in why


# ----------------------------------------------------------------------------- 5. recompute
def _scale_cal(cid, mmpp, rms_um=1.0, pitch=1.0):
    return cb.make_record({"kind": "scale", "mm_per_px_x": mmpp, "mm_per_px_y": mmpp, "rotation_deg": 0.0},
                          1920, 1080, "test", {"kind": "checker", "pitch_mm": pitch}, rms_um=rms_um,
                          camera="scope", with_id=False) | {"id": cid}


def test_recompute_proportional():
    a, b = _scale_cal("cal_a", 0.0100), _scale_cal("cal_b", 0.0102)
    ms = [
        {"id": "m1", "kind": "line", "points_px": [[100, 100], [400, 500]], "calibration_id": "cal_a"},
        {"id": "m2", "kind": "rect", "points_px": [[10, 10], [210, 110]], "calibration_id": "cal_a"},
        {"id": "m3", "kind": "circle", "points_px": [[500, 500], [530, 540]], "calibration_id": "cal_a"},
        {"id": "m4", "kind": "line", "units": "norm", "points": [[0.25, 0.5], [0.75, 0.5]], "calibration_id": "cal_a",
         "w": 1920, "h": 1080, "camera": "scope"},
        {"id": "m5", "kind": "line", "points_px": [[0, 0], [10, 0]], "w": 1280, "h": 720, "camera": "scope"},
    ]
    old = cb.recompute(ms, a)
    new = cb.recompute(old, b)
    assert old[0]["values"]["length_mm"] == pytest.approx(5.0)
    assert new[0]["values"]["length_mm"] == pytest.approx(5.0 * 1.02)
    assert new[1]["values"]["w_mm"] / old[1]["values"]["w_mm"] == pytest.approx(1.02)
    assert new[1]["values"]["h_mm"] / old[1]["values"]["h_mm"] == pytest.approx(1.02)
    assert new[2]["values"]["diameter_mm"] / old[2]["values"]["diameter_mm"] == pytest.approx(1.02)
    assert new[3]["values"]["length_mm"] == pytest.approx(960 * 0.0102)
    assert new[0]["calibration_id"] == "cal_b" and new[0]["previous_calibration_id"] == "cal_a"
    assert new[0]["previous_values"]["length_mm"] == pytest.approx(5.0)
    assert "error" in new[4] and "resolution" in new[4]["error"]


# ----------------------------------------------------------------------------- 6. uncertainty, two-point, check, edge snap
def test_uncertainty_grows_for_short_lengths():
    cal = _scale_cal("c", 0.01, rms_um=1.0, pitch=1.0)          # e_cal = 0.1 %, 1 px = 10 um
    pct = [cb.uncertainty_mm(cal, [L, 0]) / (L * 0.01) * 100 for L in (20, 100, 1000, 5000)]
    assert all(a > b for a, b in zip(pct, pct[1:]))
    assert cb.uncertainty_mm(cal, [100, 0]) == pytest.approx(math.hypot(0.001 * 1.0, 0.01), rel=1e-6)
    m = cb.measure(cal, "line", [[0, 0], [300, 400]])
    assert m["length_mm"] == pytest.approx(5.0) and m["uncertainty_mm"] == pytest.approx(math.hypot(0.005, 0.01), rel=1e-4)
    a = cb.measure(cal, "angle", [[100, 0], [0, 0], [0, 100]])
    assert a["angle_deg"] == pytest.approx(90.0)
    p = cb.measure(cal, "polygon", [[0, 0], [100, 0], [100, 100], [0, 100]])
    assert p["length_mm"] == pytest.approx(4.0) and p["area_mm2"] == pytest.approx(1.0)
    e = cb.measure(cal, "ellipse", [[500, 500], [600, 550]])
    assert e["dx_mm"] == pytest.approx(2.0) and e["dy_mm"] == pytest.approx(1.0)
    assert cb.measure(None, "line", [[0, 0], [3, 4]])["length_px"] == pytest.approx(5.0)


def test_angle_in_mm_space_anisotropic():
    cal = {"model": {"kind": "scale", "mm_per_px_x": 0.01, "mm_per_px_y": 0.02, "rotation_deg": 0.0}}
    a = cb.measure(cal, "angle", [[100, 0], [0, 0], [100, 50]])    # 50 px in y = 1 mm = 100 px in x
    assert a["angle_deg"] == pytest.approx(45.0)


def test_two_point_mean_spread():
    tp = cb.two_point((0, 0), (100, 0), 1.0, repeats=[((0, 0), (101, 0)), ((5, 5), (5, 104))])
    v = [1 / 100, 1 / 101, 1 / 99]
    assert tp["n"] == 3
    assert tp["mm_per_px"] == pytest.approx(np.mean(v))
    assert tp["spread_mm_per_px"] == pytest.approx(np.std(v, ddof=1))
    assert tp["spread_pct"] == pytest.approx(np.std(v, ddof=1) / np.mean(v) * 100)
    rec = cb.record_from_two_point(tp, 1920, 1080, camera="scope")
    assert rec["method"] == "two_point" and rec["rms_um"] > 0
    rp = cb.record_from_two_point(cb.two_point((0, 0), (254, 0), cb.PRESETS["header_2_54"]), 1920, 1080,
                                  preset="header_2_54")
    assert rp["target"]["rough"] is True and cb.PRESET_INFO["header_2_54"]["rough"]


def test_check_pass_fail():
    cal = _scale_cal("c", 0.01)
    assert cb.check(cal, 10.05, 10.0)["pass"] is True
    r = cb.check(cal, 10.2, 10.0, tol_pct=1.0)
    assert r["pass"] is False and r["error_pct"] == pytest.approx(2.0)
    assert r["correction_factor"] == pytest.approx(10.0 / 10.2)


def test_edge_snap():
    x_edge = 100.3
    img = _supersample(200, 100, 8, lambda p: np.where(p[:, 0] < x_edge, 40.0, 200.0))
    img = _finish(img, blur=1.0, noise=2.0)
    q = cb.edge_snap(img, (96.0, 50.0), (1, 0))
    assert q[0] == pytest.approx(x_edge, abs=0.15) and q[1] == pytest.approx(50.0, abs=1e-9)
    q2 = cb.edge_snap(img, (104.0, 50.0), 180.0)                 # angle form, from the other side
    assert q2[0] == pytest.approx(x_edge, abs=0.15)
    _report("edge_snap", dict(x=round(q[0], 3), x_from_right=round(q2[0], 3), true=x_edge))
    flat = np.full((100, 200), 120, np.uint8)
    assert cb.edge_snap(flat, (50, 50), (1, 0)) == [50.0, 50.0]


def test_json_serializable():
    import json
    img, cols, rows, pitch = _grid_case("checker")
    rec = cb.detect_grid(img, "checker", cols, rows, pitch, model="plane", distortion=True)
    json.dumps(rec)
    json.dumps(cb.measure(rec, "rect", [[100, 100], [300, 200]]))


def test_calibration_rejects_invalid_or_degenerate_inputs():
    blank = np.zeros((48, 60), dtype=np.uint8)
    with pytest.raises(cb.CalibError, match=">= 3"):
        cb.detect_grid(blank, "checker", 2, 4, 1)
    with pytest.raises(cb.CalibError, match="at least 5"):
        cb.detect_grid(blank, "dots", 2, 2, 1, model="plane", distortion=True)
    with pytest.raises(cb.CalibError, match="band_px"):
        cb.detect_ruler(blank, (0, 10), (50, 10), 1, band_px=-4)
    with pytest.raises(cb.CalibError, match="collinear"):
        cb.fit_scale([[0, 0], [1, 0], [2, 0]], [[0, 0], [1, 0], [2, 0]])
    for length in (float("inf"), float("nan"), -1, 0):
        with pytest.raises(cb.CalibError):
            cb.two_point((0, 0), (100, 0), length)
        with pytest.raises(cb.CalibError):
            cb.check(None, length, 10)
    assert cb._norm_rot({"rotation_deg": -45.0})["rotation_deg"] == 45.0


def test_recompute_retry_drops_old_error_and_preserves_history():
    cal = _scale_cal("c", 0.01)
    item = {"kind": "line", "points_px": [[0, 0], [100, 0]], "w": 1920, "h": 1080, "camera": "other"}
    failed, = cb.recompute([item], cal)
    assert "error" in failed
    retry, = cb.recompute([failed], dict(cal, camera="other"))
    assert "error" not in retry and retry["values"]["length_mm"] == 1
    done, = cb.recompute([retry], dict(cal, camera="other"))
    retry["values"]["length_mm"] = 999
    assert done["previous_values"]["length_mm"] == 1
