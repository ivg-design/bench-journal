"""Calibration API (server/calapi.py + overlays.py + extras.py) against the real app with aiohttp's test client.

A fake camera client joins over /ws like the browser does, announces its frame size and answers each
frame_request by uploading a synthetic PNG to /api/upload/frame (checkerboard / ruler / edge, rendered as in
test_calib.py). Never real hardware; config, sessions and calibrations live in the conftest temp dir.
"""
import asyncio
import json
import math
import os

import cv2
import numpy as np
import pytest
from api_body import BENCH
from aiohttp.test_utils import TestClient, TestServer

import config
import calib as cb
import test_calib as tc

CAL_PATH = os.path.join(config.CONFIG_DIR, "calibrations.json")
W, H = 1280, 720
SCALE = 40.0        # px/mm of the synthetic checker
ROT = 4.0


def hosth():
    """The app only answers its own Host. Read the port from the app when a request is made, not from the
    environment at import time: another test module may set BJ_PORT after this one has been collected."""
    import app as appmod
    return {"Host": f"127.0.0.1:{appmod.PORT}"}


# ----------------------------------------------------------------------------- synthetic frames (cached)
_CACHE = {}


def checker_frame():
    if "checker" not in _CACHE:
        cols, rows, pitch = 9, 6, 1.0
        R = cb._rot(ROT)
        centre_w = np.array([(cols - 1) * pitch / 2, (rows - 1) * pitch / 2])
        t0 = np.array([(W - 1) / 2, (H - 1) / 2]) + [20, -10]
        _CACHE["checker"] = tc.render_grid("checker", W, H, lambda p: ((p - t0) @ R) / SCALE + centre_w, pitch, cols, rows, ss=3)
    return _CACHE["checker"]


def oblique_frame():
    if "oblique" not in _CACHE:
        wq = np.float32([[-1.5, -1.5], [9.5, -1.5], [9.5, 6.5], [-1.5, 6.5]])
        iq = np.float32([[330, 120], [950, 120], [1150, 640], [130, 640]])
        G = cv2.getPerspectiveTransform(wq, iq)
        Gi = np.linalg.inv(G)
        _CACHE["oblique"] = tc.render_grid("checker", W, H, lambda p: cb._apply_h(Gi, p), 1.0, 9, 6, ss=2)
    return _CACHE["oblique"]


def ruler_frame():
    if "ruler" not in _CACHE:
        _CACHE["ruler"] = tc._ruler_image()[0]       # 900 x 260, 23.37 px per 0.1 mm tick, turned 3 deg
    return _CACHE["ruler"]


def edge_frame(x_edge=640.3):
    k = ("edge", x_edge)
    if k not in _CACHE:
        img = tc._supersample(W, H, 4, lambda p: np.where((p[:, 0] < x_edge) | (p[:, 0] > x_edge + 400), 40.0, 200.0))
        _CACHE[k] = tc._finish(img, blur=1.0, noise=2.0)
    return _CACHE[k]


# ----------------------------------------------------------------------------- app + fake camera
class FakeCam:
    def __init__(self, client):
        self.client, self.img, self.ws, self.task, self.device = client, None, None, None, "fake-cam"

    async def start(self, img, device="fake-cam"):
        self.img, self.device = img, device
        self.ws = await self.client.ws_connect("/ws", headers=hosth())
        self.task = asyncio.ensure_future(self._loop())
        await self.announce()

    async def announce(self, img=None):
        if img is not None:
            self.img = img
        h, w = self.img.shape[:2]
        await self.ws.send_str(json.dumps({"type": "camera", "live": True, "device": self.device, "w": w, "h": h}))
        app_bench = self.client.server.app[BENCH]
        for _ in range(100):
            if app_bench.frame.get("w") == w and app_bench.frame.get("h") == h and app_bench.frame.get("camera") == self.device:
                return
            await asyncio.sleep(0.02)
        raise AssertionError("camera announce not seen by the server")

    async def _loop(self):
        async for msg in self.ws:
            d = json.loads(msg.data)
            if d.get("type") == "frame_request":
                png = cv2.imencode(".png", self.img)[1].tobytes()
                await self.client.post(f"/api/upload/frame?req={d['id']}", data=png,
                                       headers={**hosth(), "X-Bench-UI": "1", "Content-Type": "image/png"})

    async def stop(self):
        await self.ws.close()
        self.task.cancel()


class Env:
    def __init__(self, client, cam):
        self.client, self.cam = client, cam
        self.bench = client.server.app[BENCH]

    async def req(self, method, path, body=None, author="agent"):
        b = None if body is None else {"author": author, **body}
        r = await self.client.request(method, path, json=b, headers=hosth())
        return r.status, await r.json()

    async def post(self, path, body=None, **kw):
        return await self.req("POST", path, body or {}, **kw)

    async def get(self, path):
        return await self.req("GET", path)

    async def events(self):
        return (await self.get("/api/events?limit=500"))[1]["events"]


async def make_env(img=None, legacy=None):
    if os.path.exists(CAL_PATH):
        os.remove(CAL_PATH)
    for f in (CAL_PATH + ".v1.bak",):
        if os.path.exists(f):
            os.remove(f)
    if legacy is not None:
        os.makedirs(os.path.dirname(CAL_PATH), exist_ok=True)
        with open(CAL_PATH, "w") as f:
            json.dump(legacy, f)
    import app as appmod
    client = TestClient(TestServer(appmod.make_app()))
    await client.start_server()
    cam = FakeCam(client)
    if img is not None:
        await cam.start(img)
    return Env(client, cam)


async def close_env(e):
    if e.cam.ws is not None:
        await e.cam.stop()
    await e.client.close()


def run(coro):
    return asyncio.run(coro)


# ----------------------------------------------------------------------------- tests
def test_legacy_migration_kept_and_flagged():
    legacy = {"items": [{"id": "cal_aa11bb", "camera": "fake-cam", "w": W, "h": H, "optics": "4.5x ring", "px_per_mm": 100.0,
                         "ref_px": 1000.0, "ref_mm": 10.0, "author": "user", "created": 1700000000.0}], "active": "cal_aa11bb"}

    async def go():
        e = await make_env(checker_frame(), legacy=legacy)
        try:
            st, r = await e.get("/api/scope/calibrations")
            c = r["items"][0]
            assert c["id"] == "cal_aa11bb" and c["method"] == "legacy" and c["name"] == "4.5x ring" and c["optics"] == "4.5x ring"
            assert c["model"] == {"kind": "scale", "mm_per_px_x": 0.01, "mm_per_px_y": 0.01, "rotation_deg": 0.0}
            assert c["px_per_mm"] == pytest.approx(100.0) and c["ref_px"] == 1000.0      # old fields kept
            assert c["target"]["rough"] is True and "rough" in c["flags"] and "old" in c["flags"]
            assert r["resolved"]["id"] == "cal_aa11bb" and r["warning"] is None
            assert os.path.exists(CAL_PATH + ".v1.bak")                                    # the original file is kept
            assert json.load(open(CAL_PATH + ".v1.bak"))["items"][0]["px_per_mm"] == 100.0
            assert json.load(open(CAL_PATH))["items"][0]["model"]["kind"] == "scale"
            st, r = await e.post("/api/scope/overlays", {"kind": "line", "points": [[100, 100], [400, 500]], "units": "px", "log": False})
            o = r["overlay"]
            assert o["measure_text"] == "5.000 mm"
            assert o["measure"]["uncertainty_mm"] > 0 and o["uncertainty"]["text"].startswith("± ")
            assert o["measure_text_u"].startswith("5.000 mm ± ")
        finally:
            await close_env(e)
    run(go())


def test_grid_calibrate_measure_and_timeline():
    async def go():
        e = await make_env(checker_frame())
        try:
            st, r = await e.post("/api/scope/calibrate/grid", {"pattern": "checker", "cols": 9, "rows": 6, "pitch_mm": 1.0, "name": "bench 1x"})
            assert st == 200 and r["ok"], r
            c = r["calibration"]
            assert c["name"] == "bench 1x" and c["method"] == "grid_checker" and c["author"] == "agent" and c["camera"] == "fake-cam"
            assert c["w"] == W and c["h"] == H
            assert c["model"]["mm_per_px_x"] == pytest.approx(1 / SCALE, rel=3e-3)
            assert c["model"]["mm_per_px_y"] == pytest.approx(1 / SCALE, rel=3e-3)
            assert abs(abs(c["model"]["rotation_deg"]) - ROT) < 0.3
            assert r["rms_um"] < 5 and len(r["points"]) == 54 and len(r["points_px"]) == 54
            assert all(0 <= u <= 1 and 0 <= v <= 1 for u, v in r["points"])
            assert "residuals" not in c and c["flags"] == []
            # active, and overlays measure with it (mm + uncertainty)
            st, ov = await e.get("/api/scope/overlays")
            assert ov["calibration"]["id"] == c["id"] and ov["calibration_warning"] is None and ov["calibration_flags"] == []
            st, r2 = await e.post("/api/scope/overlays", {"kind": "line", "points": [[100, 360], [500, 360]], "units": "px"})
            m = r2["overlay"]["measure"]
            assert m["length_mm"] == pytest.approx(400 / SCALE, rel=4e-3) and 0 < m["uncertainty_mm"] < 0.05
            st, r3 = await e.post("/api/scope/overlays", {"kind": "rect", "points": [[100, 100], [300, 200]], "units": "px"})
            assert r3["overlay"]["measure"]["uncertainty_w_mm"] > 0 and r3["overlay"]["uncertainty"]["mm"] > 0
            evs = await e.events()
            assert any(x["type"] == "calibration" and "grid checker 9×6" in x["text"] and x["source"] == "api:agent" for x in evs)
            st, show = await e.get(f"/api/scope/calibration/{c['id']}")
            assert show["calibration"]["compatible"] is True and show["calibration"]["active"] is True
            st, show = await e.get(f"/api/scope/calibration/{c['id']}?residuals=1")
            assert len(show["calibration"]["residuals"]) == 54
            st, nf = await e.get("/api/scope/calibration/cal_nope")
            assert st == 404
        finally:
            await close_env(e)
    run(go())


def test_grid_refusals():
    async def go():
        e = await make_env(np.full((H, W), 200, np.uint8))
        try:
            st, r = await e.post("/api/scope/calibrate/grid", {"cols": 9, "rows": 6, "pitch_mm": 1.0})
            assert st == 422 and r["error"] == "not_found" and "no grid found" in r["message"]
            await e.cam.announce(oblique_frame())
            st, r = await e.post("/api/scope/calibrate/grid", {"cols": 9, "rows": 6, "pitch_mm": 1.0})
            assert st == 422 and r["error"] == "rms_too_high" and "plane" in r["message"] and len(r["points"]) == 54
            st, r = await e.post("/api/scope/calibrate/grid", {"cols": 9, "rows": 6, "pitch_mm": 1.0, "model": "plane"})
            assert st == 200 and r["calibration"]["model"]["kind"] == "plane" and r["rms_pct"] < 1
            st, r = await e.get("/api/scope/calibrations")
            assert len(r["items"]) == 1                     # the refused fits were not stored
            st, r = await e.post("/api/scope/calibrate/grid", {"cols": "x", "rows": 6, "pitch_mm": 1.0})
            assert st == 400
        finally:
            await close_env(e)
        e = await make_env()                               # no camera window at all
        try:
            st, r = await e.post("/api/scope/calibrate/grid", {"cols": 9, "rows": 6, "pitch_mm": 1.0})
            assert st == 409 and r["error"] == "no_frame"
        finally:
            await close_env(e)
    run(go())


def test_ruler_endpoint_ticks_and_scale():
    async def go():
        img = ruler_frame()
        e = await make_env(img)
        try:
            h, w = img.shape
            c = np.array([(w - 1) / 2, (h - 1) / 2])
            p1, p2 = (c + [-330, -10]).tolist(), (c + [330, -10]).tolist()
            st, r = await e.post("/api/scope/calibrate/ruler", {"p1": p1, "p2": p2, "units": "px", "pitch_mm": 0.1, "name": "stage µm"})
            assert st == 200 and r["ok"], r
            true = 0.1 / tc.P_TRUE
            assert r["mm_per_px"] == pytest.approx(true, rel=2e-3)
            run0 = r["runs"][0]
            assert run0["n_ticks"] >= 25 and len(run0["ticks"]) == run0["n_ticks"] and len(run0["ticks_px"]) == run0["n_ticks"]
            assert r["spread_pct"] < 2 and any("single ruler run" in x for x in r["warnings"])
            assert r["calibration"]["method"] == "ruler" and r["calibration"]["rel_err_pct"] < 1
            # norm units give the same answer
            st, r2 = await e.post("/api/scope/calibrate/ruler", {"p1": [p1[0] / w, p1[1] / h], "p2": [p2[0] / w, p2[1] / h],
                                                                 "pitch_mm": 0.1, "save": False})
            assert r2["mm_per_px"] == pytest.approx(r["mm_per_px"], rel=1e-6) and r2["pending_id"]
            st, r3 = await e.post("/api/scope/calibrate/ruler", {"p1": [10, 10], "p2": [200, 12], "units": "px", "pitch_mm": 0.1})
            assert st == 422
        finally:
            await close_env(e)
    run(go())


def test_two_point_repeats_snap_and_presets():
    async def go():
        e = await make_env(edge_frame())
        try:
            st, r = await e.post("/api/scope/calibrate/two-point", {"p1": [100, 300], "p2": [1100, 300], "units": "px", "length_mm": 10,
                                                                    "repeats": [[[100, 320], [1101, 320]], {"p1": [99, 340], "p2": [1100, 340]}]})
            assert st == 200 and r["n"] == 3 and r["spread_pct"] > 0
            assert r["mm_per_px"] == pytest.approx(np.mean([10 / 1000, 10 / 1001, 10 / 1001]))
            c = r["calibration"]
            assert c["method"] == "two_point" and c["rel_err_pct"] > 0 and "rough" not in c["flags"]
            # snap: picks 3 px off the two edges (640.3 and 1040.3) move onto them
            st, r = await e.post("/api/scope/calibrate/two-point", {"p1": [637, 360], "p2": [1043, 360], "units": "px", "length_mm": 4.0, "snap": True})
            assert st == 200 and r["snapped"]
            (a, z), = r["pairs_px"]
            assert a[0] == pytest.approx(640.3, abs=0.2) and z[0] == pytest.approx(1040.3, abs=0.2)
            assert r["mm_per_px"] == pytest.approx(4.0 / 400.0, rel=1e-3)
            # presets: listed as rough; a preset calibration is flagged rough in the overlay payload (chip)
            st, p = await e.get("/api/scope/calibration/presets")
            assert all(x["rough"] for x in p["items"]) and any(x["name"] == "header_2_54" for x in p["items"])
            st, r = await e.post("/api/scope/calibrate/two-point", {"p1": [100, 100], "p2": [354, 100], "units": "px", "preset": "header_2_54"})
            assert st == 200 and r["calibration"]["target"]["rough"] is True and "rough" in r["calibration"]["flags"]
            assert r["calibration"]["rel_err_pct"] >= 0.5 and any("rough" in x for x in r["warnings"])
            st, ov = await e.get("/api/scope/overlays")
            assert "rough" in ov["calibration_flags"]
            st, r = await e.post("/api/scope/calibrate/two-point", {"p1": [1, 1], "p2": [2, 2], "units": "px", "preset": "nope"})
            assert st == 422 and "unknown preset" in r["message"]
            st, r = await e.post("/api/scope/calibrate/two-point", {"p1": [1, 1], "p2": [1, 1], "units": "px", "length_mm": 1})
            assert st == 422
        finally:
            await close_env(e)
    run(go())


def test_check_pass_fail_never_applied_and_explicit_correct():
    async def go():
        e = await make_env(edge_frame())
        try:
            st, r = await e.post("/api/scope/calibrate/two-point", {"p1": [0, 100], "p2": [1000, 100], "units": "px", "length_mm": 10})
            cid = r["calibration"]["id"]
            st, ok = await e.post("/api/scope/calibration/check", {"p1": [100, 200], "p2": [600, 200], "units": "px", "true_mm": 5.02})
            assert st == 200 and ok["pass"] is True and ok["error_pct"] == pytest.approx((5.0 - 5.02) / 5.02 * 100, rel=1e-6)
            assert ok["uncertainty_mm"] > 0 and ok["suggestion"] is None
            st, bad = await e.post("/api/scope/calibration/check", {"id": cid, "p1": [100, 200], "p2": [600, 200], "units": "px", "true_mm": 5.2})
            assert bad["pass"] is False and bad["correction_factor"] == pytest.approx(5.2 / 5.0) and "Not applied" in bad["suggestion"]
            assert bad["can_correct"] and not ok["can_correct"]
            st, cur = await e.get(f"/api/scope/calibration/{cid}")
            assert cur["calibration"]["model"]["mm_per_px_x"] == pytest.approx(0.01)              # never applied silently
            assert cur["calibration"]["last_check"]["pass"] is False and len(cur["calibration"]["checks"]) == 2
            evs = await e.events()
            texts = [x["text"] for x in evs if x["type"] == "calibration"]
            assert any("PASS" in t for t in texts) and any("FAIL" in t and "not applied" in t for t in texts)
            # explicit correction: a NEW calibration, the old one kept
            st, cr = await e.post("/api/scope/calibration/correct", {"id": cid, "factor": bad["correction_factor"]})
            assert st == 200 and cr["calibration"]["id"] != cid and cr["calibration"]["corrected_from"] == cid
            assert cr["calibration"]["model"]["mm_per_px_x"] == pytest.approx(0.0104)
            st, lst = await e.get("/api/scope/calibrations")
            assert {c["id"] for c in lst["items"]} >= {cid, cr["calibration"]["id"]} and lst["active"] == cr["calibration"]["id"]
            st, bad2 = await e.post("/api/scope/calibration/correct", {"id": cid, "factor": 3})
            assert st == 400
            st, large = await e.post("/api/scope/calibration/check", {"id": cid, "p1": [100, 200], "p2": [600, 200], "units": "px", "true_mm": 15})
            assert st == 200 and not large["can_correct"] and "Recalibrate" in large["suggestion"]
        finally:
            await close_env(e)
    run(go())


def test_recompute_keeps_previous_values():
    async def go():
        e = await make_env(edge_frame())
        try:
            st, r = await e.post("/api/scope/calibrate/two-point", {"p1": [0, 100], "p2": [1000, 100], "units": "px", "length_mm": 10, "name": "A"})
            a = r["calibration"]["id"]
            st, o1 = await e.post("/api/scope/overlays", {"kind": "line", "points": [[100, 100], [400, 500]], "units": "px", "label": "L1"})
            st, o2 = await e.post("/api/scope/overlays", {"kind": "circle", "points": [[600, 300], [650, 300]], "units": "px"})
            await e.post("/api/scope/overlays", {"kind": "pin", "points": [[0.5, 0.5]]})
            assert o1["overlay"]["values"]["length_mm"] == pytest.approx(5.0) and o1["overlay"]["calibration_id"] == a
            st, r = await e.post("/api/scope/calibrate/two-point", {"p1": [0, 100], "p2": [1000, 100], "units": "px", "length_mm": 10.2, "name": "B"})
            b = r["calibration"]["id"]
            st, rc = await e.post("/api/scope/calibration/recompute", {"all": True})
            assert st == 200 and rc["calibration_id"] == b and len(rc["changes"]) == 2 and rc["errors"] == []
            ch = {c["id"]: c for c in rc["changes"]}[o1["overlay"]["id"]]
            assert ch["previous_values"]["length_mm"] == pytest.approx(5.0) and ch["values"]["length_mm"] == pytest.approx(5.1)
            assert ch["previous_calibration_id"] == a and ch["before"] == "5.000 mm" and ch["after"] == "5.100 mm"
            st, ov = await e.get("/api/scope/overlays")
            it = {o["id"]: o for o in ov["items"]}[o1["overlay"]["id"]]
            assert it["previous_values"]["length_mm"] == pytest.approx(5.0) and it["values"]["length_mm"] == pytest.approx(5.1)
            assert it["previous_calibration_id"] == a and it["calibration_id"] == b
            evs = await e.events()
            assert any(x["type"] == "calibration" and x["text"].startswith("recomputed 2") and "L1 5.000 mm → 5.100 mm" in x["text"] for x in evs)
            st, rc = await e.post("/api/scope/calibration/recompute", {"ids": [o2["overlay"]["id"]], "calibration_id": a})
            assert len(rc["changes"]) == 1 and rc["changes"][0]["previous_calibration_id"] == b
            st, rc = await e.post("/api/scope/calibration/recompute", {})
            assert st == 400
            st, rc = await e.post("/api/scope/calibration/recompute", {"ids": ["ov_000000"]})
            assert st == 404
        finally:
            await close_env(e)
    run(go())


def test_mismatch_guard_px_only_with_warning():
    async def go():
        e = await make_env(edge_frame())
        try:
            st, r = await e.post("/api/scope/calibrate/two-point", {"p1": [0, 100], "p2": [1000, 100], "units": "px", "length_mm": 10})
            st, o = await e.post("/api/scope/overlays", {"kind": "line", "points": [[0.1, 0.5], [0.5, 0.5]]})
            assert o["overlay"]["measure"]["length_mm"] is not None
            await e.cam.announce(np.full((360, 640), 128, np.uint8))          # the camera now gives 640x360 (same aspect)
            st, ov = await e.get("/api/scope/overlays")
            it = ov["items"][0]
            assert ov["calibration"] is None and "NOT shown" in ov["calibration_warning"] and "resolution" in ov["calibration_warning"]
            assert it["measure"]["length_mm"] is None and it["measure_text"].endswith(" px") and it["uncertainty"] is None
            assert "incompatible" in [c for c in ov["calibrations"] if c["id"] == r["calibration"]["id"]][0]["flags"]
            st, bad = await e.post("/api/scope/overlays", {"kind": "pin", "points": [[1, 1]], "units": "mm"})
            assert st == 400 and "mm coordinates refused" in bad["message"]
            st, ck = await e.post("/api/scope/calibration/check", {"p1": [10, 10], "p2": [110, 10], "units": "px", "true_mm": 1})
            assert st == 409
            st, ck = await e.post("/api/scope/calibration/check", {"id": r["calibration"]["id"], "p1": [10, 10], "p2": [110, 10], "units": "px", "true_mm": 1})
            assert st == 409 and "resolution" in ck["message"]
            await e.cam.announce(np.full((H, 960), 128, np.uint8))             # other aspect ratio
            st, ov = await e.get("/api/scope/overlays")
            assert ov["calibration"] is None and "aspect" in ov["calibration_warning"]
            e.cam.device = "other-cam"
            await e.cam.announce(edge_frame())                                   # right size, other camera
            st, ov = await e.get("/api/scope/overlays")
            assert ov["calibration"] is None and "camera" in ov["calibration_warning"]
            e.cam.device = "fake-cam"
            await e.cam.announce(edge_frame())
            st, ov = await e.get("/api/scope/overlays")
            assert ov["calibration"]["id"] == r["calibration"]["id"] and ov["items"][0]["measure"]["length_mm"] is not None
        finally:
            await close_env(e)
    run(go())


def test_use_delete_pending_save_events():
    async def go():
        e = await make_env(edge_frame())
        try:
            await e.post("/api/session/start", {"name": "cal events"})
            st, r = await e.post("/api/scope/calibrate/two-point", {"p1": [0, 100], "p2": [500, 100], "units": "px", "length_mm": 5, "save": False})
            assert r["pending_id"] and r["calibration"]["id"] is None
            st, lst = await e.get("/api/scope/calibrations")
            assert lst["items"] == []
            st, sv = await e.post("/api/scope/calibration/save", {"pending_id": r["pending_id"], "name": "saved later"})
            assert st == 200 and sv["calibration"]["name"] == "saved later"
            cid = sv["calibration"]["id"]
            st, again = await e.post("/api/scope/calibration/save", {"pending_id": r["pending_id"]})
            assert st == 404
            st, u = await e.post("/api/scope/calibration/use", {"id": None})
            st, ov = await e.get("/api/scope/overlays")
            assert ov["calibration"] is None and "pick one" in ov["calibration_warning"]
            st, u = await e.post("/api/scope/calibration/use", {"id": cid})
            assert u["resolved"]["id"] == cid
            st, d = await e.req("DELETE", f"/api/scope/calibrations/{cid}")
            assert st == 200 and d["deleted"] == cid
            st, d = await e.req("DELETE", f"/api/scope/calibrations/{cid}")
            assert st == 404
            texts = [x["text"] for x in await e.events() if x["type"] == "calibration"]
            assert any(t.startswith("calibrated (two-point") for t in texts)
            assert any(t.startswith("using calibration none") for t in texts) and any(t.startswith("using calibration saved later") for t in texts)
            assert any(t.startswith("deleted calibration saved later") for t in texts)
            # the original endpoint still works and its record carries the new model
            st, old = await e.post("/api/scope/calibrations", {"points": [[100, 100], [1100, 100]], "units": "px", "length": 10, "unit": "mm", "optics": "legacy api"})
            assert old["calibration"]["px_per_mm"] == pytest.approx(100) and old["calibration"]["model"]["kind"] == "scale"
            assert old["calibration"]["rel_err_pct"] == pytest.approx(math.sqrt(2) / 1000 * 100, rel=1e-3)
        finally:
            await close_env(e)
    run(go())


def test_overlay_from_another_camera_never_gets_mm():
    async def go():
        e = await make_env(edge_frame())
        try:
            st, a = await e.post("/api/scope/overlays", {"kind": "line", "points": [[100, 100], [600, 100]], "units": "px", "label": "on A"})
            e.cam.device = "camera-b"
            await e.cam.announce(edge_frame())
            st, r = await e.post("/api/scope/calibrate/two-point", {"p1": [0, 100], "p2": [1000, 100], "units": "px", "length_mm": 10})
            st, b = await e.post("/api/scope/overlays", {"kind": "line", "points": [[100, 100], [600, 100]], "units": "px", "label": "on B"})
            st, ov = await e.get("/api/scope/overlays")
            it = {o["label"]: o for o in ov["items"]}
            assert ov["calibration"]["id"] == r["calibration"]["id"]
            assert it["on B"]["measure_text"] == "5.000 mm" and it["on B"]["measure_warning"] is None
            assert it["on A"]["measure"]["length_mm"] is None and it["on A"]["measure_text"] == "500.0 px"
            assert "camera" in it["on A"]["measure_warning"] and it["on A"]["uncertainty"] is None
            path = f"/api/scope/overlays/{it['on A']['id']}"
            st, moved = await e.req("PATCH", path, {"dx": 0.1, "units": "norm"})
            assert st == 200 and "values" not in moved["overlay"] and moved["overlay"]["measured_with"] is None
            st, refused = await e.req("PATCH", path, {"dx": 1.0, "units": "mm"})
            assert st == 400 and "mm coordinates refused" in refused["message"]
        finally:
            await close_env(e)
    run(go())


def test_pending_save_checks_camera_and_survives_failed_attempt():
    async def go():
        e = await make_env(edge_frame())
        try:
            _, result = await e.post("/api/scope/calibrate/two-point",
                                     {"p1": [0, 0], "p2": [100, 0], "units": "px", "length_mm": 1, "save": False})
            request = {"pending_id": result["pending_id"]}
            e.cam.device = "other"
            await e.cam.announce()
            st, refused = await e.post("/api/scope/calibration/save", request)
            assert st == 409 and refused["error"] == "incompatible" and not e.bench.cals.items
            e.cam.device = "fake-cam"
            await e.cam.announce()
            st, saved = await e.post("/api/scope/calibration/save", request)
            assert st == 200 and saved["calibration"]["camera"] == "fake-cam"
        finally:
            await close_env(e)
    run(go())


def test_validation_never_partially_edits_calibration_or_overlays():
    async def go():
        e = await make_env(edge_frame())
        try:
            for method, data in (
                ("calibrations", {"points": [[0, 0]], "length": 1}),
                ("calibrations", {"px_length": 100, "length": 1, "unit": "m"}),
                ("calibrate/grid", {"cols": 2, "rows": 6, "pitch_mm": 1}),
                ("calibrate/grid", {"cols": 3, "rows": 4.3, "pitch_mm": 1}),
                ("calibrate/grid", {"cols": 9, "rows": 6, "pitch_mm": 1, "model": "unknown"}),
                ("calibrate/ruler", {"pitch_mm": 1, "p1": [0, 0], "p2": [1, 0], "band_px": -1}),
                ("calibrate/two-point", {"p1": [0, 0], "p2": [1, 0], "length_mm": 4, "repeats": [[]]}),
                ("calibrate/two-point", {"p1": [0, 0], "p2": [1, 0], "length_mm": "Infinity"}),
                ("calibrate/two-point", {"p1": [0, 0], "p2": [1, 0], "length_mm": 1, "name": []}),
                ("calibrate/two-point", {"p1": [0, 0], "p2": [1, 0], "length_mm": 1, "save": "false"}),
            ):
                st, bad = await e.post(f"/api/scope/{method}", data)
                assert st in (400, 422) and bad["ok"] is False, bad
            assert not e.bench.cals.items
            await e.post("/api/scope/calibrations", {"px_length": 100, "length": 1})
            for z, value, tol in (([0, 0], 1, 1), ([1, 0], -1, 1), ([1, 0], 1, -1)):
                st, bad = await e.post("/api/scope/calibration/check",
                                       {"p1": [0, 0], "p2": z, "true_mm": value, "tol_pct": tol})
                assert st in (400, 422) and not bad["ok"]
            assert "last_check" not in e.bench.cals.items[0]
            _, made = await e.post("/api/scope/overlays", {"kind": "line", "points": [[0, 0], [0.2, 0.2]], "label": "L"})
            path = f"/api/scope/overlays/{made['overlay']['id']}"
            for edit in ({"dx": 0.1, "color": "bad"}, {"dx": "nan"}, {"points": [[0.5, 0.5]]}, {"stroke": "bad"}):
                st, bad = await e.req("PATCH", path, edit)
                assert st == 400 and bad["error"] == "bad_overlay"
            for clear in ({"only": ""}, {"author_filter": []}, {"include_locked": "false"}, {"agents_only": 1}):
                st, bad = await e.post("/api/scope/overlays/clear", clear)
                assert st == 400 and not bad["ok"]
            _, after = await e.get("/api/scope/overlays")
            assert after["items"] == [made["overlay"]]
            await e.post("/api/scope/calibration/use", {"id": None})
            st, moved = await e.req("PATCH", path, {"dx": 0.1, "label": None})
            assert st == 200 and "values" not in moved["overlay"] and moved["overlay"]["label"] is None
        finally:
            await close_env(e)
    run(go())
