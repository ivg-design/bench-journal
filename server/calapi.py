"""Calibration endpoints: grid / ruler / two-point / preset calibration on the live microscope frame,
check against a known length, explicit correction, recompute of stored measurements.

The math is server/calib.py; the store and the overlay measurement are server/overlays.py.
Frames come from the browser window that has the live camera (the same frame_request / upload path as
/api/scope/frame). Detection runs in an executor, never on the event loop.
Every calibrate / use / check / correct / delete / recompute is a timeline event.
"""
import asyncio
import json
import math
import secrets
import time

import cv2
import numpy as np
from aiohttp import web
from api_body import BENCH

import calib as cb
import overlays as ovl
from extras import author_of, body, broadcast_overlays, grab_frame, jerr, src_of, FrameError

MAX_RMS_PCT = 5.0          # grid: refuse when rms / pitch is above this (default; max_rms_pct overrides)
MAX_SPREAD_PCT = 10.0      # ruler: refuse a run whose tick spread is above this
PENDING_MAX = 8


# ---------------------------------------------------------------------------- helpers
async def _body(request):
    b = await body(request)
    message = None
    if b.get("name") is not None and not isinstance(b["name"], str):
        message = "name must be a string"
    for key in ("save", "plane", "distortion", "snap"):
        if key in b and not isinstance(b[key], bool):
            message = f"{key} must be true or false"
    if message:
        raise web.HTTPBadRequest(text=json.dumps({"ok": False, "error": "bad_request", "message": message}),
                                 content_type="application/json")
    return b


def _finite(value, name):
    n = float(value)
    if isinstance(value, bool) or not math.isfinite(n):
        raise ValueError(f"{name} must be a finite number")
    return n


def _same_frame(bench, fr):
    if bench.frame != fr:
        raise FrameError(409, "frame_changed", "the camera or resolution changed during detection: try again")


def _frame(bench):
    fr = bench.frame or {}
    if not fr.get("w"):
        raise FrameError(409, "no_frame", "no live camera: calibrate with the microscope view open")
    return fr


def _pt(v, units, fr, name):
    """[x, y] in norm (0..1) or px -> source px."""
    if not (isinstance(v, (list, tuple)) and len(v) == 2):
        raise cb.CalibError(f"{name} must be [x, y]")
    x, y = _finite(v[0], name), _finite(v[1], name)
    if units == "norm":
        x, y = x * fr["w"], y * fr["h"]
    elif units != "px":
        raise cb.CalibError("units must be norm or px")
    if not (-0.5 * fr["w"] <= x <= 1.5 * fr["w"] and -0.5 * fr["h"] <= y <= 1.5 * fr["h"]):
        raise cb.CalibError(f"{name} ({v[0]}, {v[1]}) {units} is far outside the image")
    return [x, y]


def _norm(pts, fr):
    return [[round(p[0] / fr["w"], 7), round(p[1] / fr["h"], 7)] for p in pts]


async def _gray(bench):
    """The live frame as an 8-bit grey numpy image (decoded in an executor) + the frame meta."""
    fr = dict(_frame(bench))
    data = await grab_frame(bench)
    if not data:
        raise FrameError(502, "bad_frame", "the microscope window sent an empty frame")
    g = await asyncio.get_running_loop().run_in_executor(
        None, lambda: cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE))
    _same_frame(bench, fr)
    if g is None:
        raise FrameError(502, "bad_frame", "the microscope window sent an unreadable frame")
    if (g.shape[1], g.shape[0]) != (fr["w"], fr["h"]):
        raise FrameError(409, "frame_changed", f"the frame is {g.shape[1]}×{g.shape[0]} but the camera reports "
                                               f"{fr['w']}×{fr['h']}: the resolution is changing, try again")
    return g, fr


def _err(e):
    if isinstance(e, FrameError):
        return jerr(e.status, e.code, e.message)
    if isinstance(e, cb.CalibError):
        msg = str(e)
        return jerr(422, "not_found" if msg.startswith("no ") else "bad_calibration", msg)
    if isinstance(e, cv2.error):
        return jerr(422, "bad_calibration", "image processing failed: check the frame and target dimensions")
    if isinstance(e, (KeyError, TypeError, ValueError, OverflowError)):
        return jerr(400, "bad_request", f"{type(e).__name__}: {e}")
    raise e


def _fmt_scale(rec):
    mmpp = rec.get("mm_per_px") or 0
    return f"{mmpp * 1000:.4g} µm/px" if mmpp < 0.1 else f"{mmpp:.4g} mm/px"


def _desc(rec):
    t = rec.get("target") or {}
    rough = " (rough)" if "rough" in ovl.flags(rec) else ""
    return (f"{rec['name']} [{rec['method']}{'+dist' if rec.get('distortion') else ''}, {rec['model']['kind']}] "
            f"@ {rec['w']}×{rec['h']}: {_fmt_scale(rec)} ± {rec.get('rel_err_pct', 0):.2f} %{rough}"
            + (f", rms {rec['rms_um']:.2f} µm" if rec.get("rms_um") is not None and t.get("kind") not in ("two_point", "preset") else ""))


def _viz(bench, kind, pts_px, fr, by, ttl=30, extra=None):
    bench.broadcast({"type": "cal_viz", "kind": kind, "points": _norm(pts_px, fr), "ttl": ttl, "by": by, **(extra or {})})


def _pending(bench):
    p = getattr(bench, "cal_pending", None)
    if p is None:
        p = bench.cal_pending = {}
    now = time.time()
    for k in [k for k, v in p.items() if now - v["t"] > 600]:
        del p[k]
    return p


def _store_or_pend(request, bench, b, rec, fr, what):
    """save (default) → stored, made active and logged; save:false → kept 10 min for /calibration/save."""
    src = src_of(request, b)
    if b.get("save", True) is False:
        p = _pending(bench)
        while len(p) >= PENDING_MAX:
            p.pop(next(iter(p)))
        pid = "pend_" + secrets.token_hex(3)
        p[pid] = {"rec": rec, "camera": fr.get("camera"), "t": time.time(), "what": what, "name": b.get("name")}
        prev = ovl.derive(dict(rec, name=b.get("name") or "preview", camera=fr.get("camera"), id=None))
        return None, pid, ovl.public(prev, fr)
    c = bench.cals.add_record(rec, fr.get("camera"), author_of(request, b), b.get("name") or default_name(rec))
    bench.ensure_session(src, "calibration")
    bench.event("calibration", src, text=f"calibrated ({what}) {_desc(c)}", data={"calibration": ovl.public(c, fr)})
    broadcast_overlays(bench)
    return c, None, ovl.public(c, fr)


def default_name(rec):
    t = rec.get("target") or {}
    if t.get("preset"):
        return f"preset {t['preset']}"
    return {"grid_checker": "checker", "grid_dots": "dots", "ruler": "ruler", "two_point": "two-point"}.get(rec["method"], rec["method"])


# ---------------------------------------------------------------------------- calibrate
async def api_calibrate_grid(request):
    bench = request.app[BENCH]
    b = await _body(request)
    try:
        pattern = b.get("pattern", "checker")
        cols, rows = _finite(b["cols"], "cols"), _finite(b["rows"], "rows")
        if not cols.is_integer() or not rows.is_integer():
            raise ValueError("grid dimensions must be whole numbers")
        cols, rows = int(cols), int(rows)
        pitch = _finite(b["pitch_mm"], "pitch_mm")
        model = "plane" if b.get("plane") else b.get("model", "scale")
        if model not in ("scale", "plane") or pattern not in ("checker", "dots"):
            raise ValueError("model must be scale or plane and pattern must be checker or dots")
        dist = bool(b.get("distortion"))
        max_pct = _finite(b.get("max_rms_pct", MAX_RMS_PCT), "max_rms_pct")
        if pitch <= 0 or max_pct < 0:
            raise ValueError("pitch_mm must be positive and max_rms_pct non-negative")
        g, fr = await _gray(bench)
        rec = await asyncio.get_running_loop().run_in_executor(
            None, lambda: cb.detect_grid(g, pattern, cols, rows, pitch, model=model, distortion=dist))
        _same_frame(bench, fr)
    except Exception as e:  # noqa: BLE001
        return _err(e)
    rel_pct = (rec["rms_um"] or 0) / 1000.0 / pitch * 100
    pts = rec.get("points_px") or []
    out = {"rms_um": rec["rms_um"], "max_um": rec["max_um"], "rms_pct": round(rel_pct, 4), "n_points": rec["n_points"],
           "points_px": pts, "points": _norm(pts, fr)}
    warns = []
    if rel_pct > max_pct:
        _viz(bench, "grid_bad", pts, fr, author_of(request, b))
        hint = "" if model == "plane" else " Try model plane (the camera looks at the board at an angle)"
        hint += "" if dist else " or distortion on (lens barrel/pincushion)."
        return jerr(422, "rms_too_high", f"grid found but the fit is poor: rms {rec['rms_um']:.1f} µm = {rel_pct:.2f} % of the "
                                         f"{pitch:g} mm pitch (limit {max_pct:g} %).{hint}", **out)
    if rel_pct > ovl.RMS_FLAG_PCT:
        warns.append(f"rms {rel_pct:.2f} % of the pitch: usable but flagged; consider plane / distortion")
    c, pid, pub = _store_or_pend(request, bench, b, rec, fr, f"grid {pattern} {cols}×{rows} @ {pitch:g} mm")
    _viz(bench, "grid", pts, fr, author_of(request, b))
    return web.json_response({"ok": True, "calibration": pub, "pending_id": pid, "warnings": warns, **out})


async def api_calibrate_ruler(request):
    bench = request.app[BENCH]
    b = await _body(request)
    try:
        fr = _frame(bench)
        units = b.get("units", "norm")
        pitch = _finite(b["pitch_mm"], "pitch_mm")
        if pitch <= 0:
            raise cb.CalibError("pitch_mm must be > 0")
        band = _finite(b.get("band_px", 12), "band_px")
        if not 0 < band <= max(fr["w"], fr["h"]):
            raise ValueError("band_px must be positive and fit in the image")
        runs_in = [(_pt(b["p1"], units, fr, "p1"), _pt(b["p2"], units, fr, "p2"))]
        if b.get("p1b") is not None or b.get("p2b") is not None:
            runs_in.append((_pt(b["p1b"], units, fr, "p1b"), _pt(b["p2b"], units, fr, "p2b")))
        g, fr = await _gray(bench)
        loop = asyncio.get_running_loop()
        runs = []
        for a, z in runs_in:
            runs.append(await loop.run_in_executor(None, lambda a=a, z=z: cb.detect_ruler(g, a, z, pitch, band_px=band)))
            _same_frame(bench, fr)
        for i, r in enumerate(runs):
            if (r.get("spread_pct") or 0) > MAX_SPREAD_PCT:
                raise cb.CalibError(f"{'second' if i else 'first'} ruler run: tick spread {r['spread_pct']:.1f} % of the period "
                                    f"(limit {MAX_SPREAD_PCT:g} %): wrong pitch, out of focus, or the line is not on the ticks")
        rec = cb.record_from_ruler(runs[0], runs[1] if len(runs) > 1 else None, fr["w"], fr["h"], with_id=False)
    except Exception as e:  # noqa: BLE001
        return _err(e)
    warns = list(rec.get("warnings") or [])
    ticks = [t for r in runs for t in r["ticks_px"]]
    c, pid, pub = _store_or_pend(request, bench, b, rec, fr, f"ruler {pitch:g} mm pitch, {sum(r['n_ticks'] for r in runs)} ticks")
    _viz(bench, "ticks", ticks, fr, author_of(request, b))
    keep = ("mm_per_px", "period_px", "n_ticks", "spread_pct", "rms_um", "tilt_deg", "angle_deg", "polarity", "ticks_px")
    out_runs = [dict({k: r.get(k) for k in keep}, ticks=_norm(r["ticks_px"], fr)) for r in runs]
    return web.json_response({"ok": True, "calibration": pub, "pending_id": pid, "runs": out_runs, "warnings": warns,
                              "mm_per_px": pub["model"]["mm_per_px_x"] if len(runs) == 1 else None,
                              "spread_pct": max(r["spread_pct"] for r in runs)})


async def api_calibrate_two_point(request):
    bench = request.app[BENCH]
    b = await _body(request)
    try:
        fr = _frame(bench)
        units = b.get("units", "norm")
        preset = b.get("preset")
        if preset:
            if preset not in cb.PRESETS:
                raise cb.CalibError(f"unknown preset {preset!r}: see GET /api/scope/calibration/presets")
            length = cb.PRESETS[preset]
        elif b.get("length_mm") is not None:
            length = _finite(b["length_mm"], "length_mm")
        else:
            if b.get("unit", "mm") not in ("mm", "um"):
                raise ValueError("unit must be mm or um")
            length = _finite(b["length"], "length") / (1000.0 if b.get("unit") == "um" else 1.0)
        if not length > 0:
            raise cb.CalibError("length_mm must be > 0")
        pairs = [(_pt(b["p1"], units, fr, "p1"), _pt(b["p2"], units, fr, "p2"))]
        repeats = b.get("repeats", [])
        if not isinstance(repeats, list):
            raise ValueError("repeats must be a list of point pairs")
        for k, r in enumerate(repeats):
            if isinstance(r, dict):
                a, z = r["p1"], r["p2"]
            elif isinstance(r, list) and len(r) == 2:
                a, z = r
            else:
                raise ValueError(f"repeat {k + 1} must have two points")
            pairs.append((_pt(a, units, fr, f"repeat {k + 1} p1"), _pt(z, units, fr, f"repeat {k + 1} p2")))
        snapped = False
        if b.get("snap"):
            g, fr = await _gray(bench)

            def snap_all():
                out = []
                for a, z in pairs:
                    d = [z[0] - a[0], z[1] - a[1]]
                    out.append((cb.edge_snap(g, a, d), cb.edge_snap(g, z, d)))
                return out
            pairs = await asyncio.get_running_loop().run_in_executor(None, snap_all)
            _same_frame(bench, fr)
            snapped = True
        tp = cb.two_point(pairs[0][0], pairs[0][1], length, repeats=[(a, z) for a, z in pairs[1:]])
        rec = cb.record_from_two_point(tp, fr["w"], fr["h"], preset=preset, with_id=False)
    except Exception as e:  # noqa: BLE001
        return _err(e)
    # relative uncertainty of the mean scale: pick (±1 px at each end) and the spread between picks, over √n;
    # a preset adds its object tolerance
    n = tp["n"]
    pick = math.sqrt(2) / tp["length_px_mean"]
    rel = math.hypot(tp["spread_pct"] / 100, pick) / math.sqrt(n)
    if preset:
        rel = math.hypot(rel, ovl.PRESET_TOL)
    rec["rel_err"] = rel
    rec["snapped"] = snapped
    warns = []
    if n == 1:
        warns.append("single pick: add repeats to see the spread")
    if tp["spread_pct"] > 1:
        warns.append(f"picks spread {tp['spread_pct']:.2f} %: pick more carefully or use snap")
    if preset:
        warns.append("preset object: rough (real parts vary by 0.1–1 %)")
    what = f"{'preset ' + preset if preset else 'two-point'} {length:g} mm × {n}" + (" snapped" if snapped else "")
    c, pid, pub = _store_or_pend(request, bench, b, rec, fr, what)
    pts = [p for pr in pairs for p in pr]
    _viz(bench, "picks", pts, fr, author_of(request, b))
    return web.json_response({"ok": True, "calibration": pub, "pending_id": pid, "n": n, "mm_per_px": tp["mm_per_px"],
                              "spread_pct": tp["spread_pct"], "values": tp["values"], "warnings": warns, "snapped": snapped,
                              "pairs_px": [[list(a), list(z)] for a, z in pairs], "pairs": [_norm([a, z], fr) for a, z in pairs]})


async def api_calibration_save(request):
    bench = request.app[BENCH]
    b = await _body(request)
    pid = b.get("pending_id")
    if not isinstance(pid, str):
        return jerr(400, "bad_request", "pending_id must be a string")
    pending = _pending(bench)
    p = pending.get(pid)
    if not p:
        return jerr(404, "not_found", "no such pending calibration (they are kept 10 minutes)")
    fr = bench.frame or {}
    rec = p["rec"]
    if fr.get("w") and (p["camera"] != fr.get("camera") or (rec["w"], rec["h"]) != (fr["w"], fr["h"])):
        return jerr(409, "incompatible", "the camera or resolution changed since detection: return to the original camera or recalibrate")
    c = bench.cals.add_record(rec, p["camera"], author_of(request, b), b.get("name") or p.get("name") or default_name(rec))
    del pending[pid]
    src = src_of(request, b)
    bench.ensure_session(src, "calibration")
    bench.event("calibration", src, text=f"calibrated ({p['what']}) {_desc(c)}", data={"calibration": ovl.public(c, fr)})
    broadcast_overlays(bench)
    return web.json_response({"ok": True, "calibration": ovl.public(c, fr)})


async def api_presets(request):
    items = [{"name": k, "mm": v["mm"], "label": v.get("label", k), "rough": True} for k, v in cb.PRESET_INFO.items()]
    return web.json_response({"ok": True, "items": items, "note": "presets are rough: real parts vary by 0.1–1 %"})


async def api_calibration_show(request):
    bench = request.app[BENCH]
    c = bench.cals.get(request.match_info["id"])
    if not c:
        return jerr(404, "not_found", f"no calibration {request.match_info['id']}")
    fr = bench.frame or {}
    pub = ovl.public(c, fr)
    if fr.get("w"):
        ok, why = cb.compatible(c, fr.get("camera"), fr["w"], fr["h"])
        pub["compatible"], pub["compatible_reason"] = ok, why
    if request.query.get("residuals") == "1":
        pub["residuals"] = c.get("residuals")
    pub["active"] = bench.cals.active == c["id"]
    return web.json_response({"ok": True, "calibration": pub})


# ---------------------------------------------------------------------------- check / correct
async def api_calibration_check(request):
    bench = request.app[BENCH]
    b = await body(request)
    try:
        fr = _frame(bench)
        if b.get("id"):
            cal = bench.cals.get(b["id"])
            if not cal:
                return jerr(404, "not_found", f"no calibration {b['id']}")
            ok, why = cb.compatible(cal, fr.get("camera"), fr["w"], fr["h"])
            if not ok:
                return jerr(409, "incompatible", f"calibration {cal['id']} does not fit the live camera: {why}")
        else:
            cal, why = bench.cals.resolve(fr)
            if not cal:
                return jerr(409, "no_calibration", f"no usable calibration: {why}")
        units = b.get("units", "norm")
        a, z = _pt(b["p1"], units, fr, "p1"), _pt(b["p2"], units, fr, "p2")
        true_mm = _finite(b["true_mm"], "true_mm")
        tol = _finite(b.get("tol_pct", 1.0), "tol_pct")
        m = cb.measure(cal, "line", [a, z])
        r = cb.check(cal, m["length_mm"], true_mm, tol_pct=tol)
    except Exception as e:  # noqa: BLE001
        return _err(e)
    r.update(uncertainty_mm=m.get("uncertainty_mm"), length_px=m.get("length_px"), at=time.strftime("%Y-%m-%dT%H:%M:%S"),
             by=author_of(request, b), calibration_name=cal["name"])
    # within twice the measurement's own 1-sigma uncertainty? then a failed check may be just picking noise
    r["within_uncertainty"] = abs(r["measured_mm"] - true_mm) <= 2 * (m.get("uncertainty_mm") or 0)
    r["can_correct"] = not r["pass"] and 0.8 <= r["correction_factor"] <= 1.25
    r["suggestion"] = (None if r["pass"] else
                       "Outside the correction range (0.8–1.25). Recalibrate and check again." if not r["can_correct"] else
                       f"scale × {r['correction_factor']:.5f} would make this length read {true_mm:g} mm. Not applied: "
                       f"apply with POST /api/scope/calibration/correct {{id: {cal['id']}, factor}} or `benchctl scope calibration "
                       f"correct {cal['id']} --factor {r['correction_factor']:.5f}`, or recalibrate.")
    bench.cals.set_check(cal["id"], {k: r[k] for k in ("pass", "error_pct", "measured_mm", "true_mm", "tol_pct", "at", "by")})
    src = src_of(request, b)
    bench.ensure_session(src, "calibration check")
    bench.event("calibration", src, text=(f"check {cal['name']}: measured {r['measured_mm']:.4f} mm vs {true_mm:g} mm true → "
                                          f"{'PASS' if r['pass'] else 'FAIL'} ({r['error_pct']:+.2f} %, tol ±{tol:g} %)"
                                          + (f"; correction × {r['correction_factor']:.5f} offered, not applied" if r["can_correct"] else "")),
                data={"check": r})
    broadcast_overlays(bench)
    _viz(bench, "check", [a, z], fr, author_of(request, b), extra={"pass": r["pass"]})
    return web.json_response({"ok": True, "check": r, **r})


async def api_calibration_correct(request):
    """Apply a check()'s correction factor EXPLICITLY: a new calibration (the old one is kept)."""
    bench = request.app[BENCH]
    b = await _body(request)
    c = bench.cals.get(b.get("id"))
    if not c:
        return jerr(404, "not_found", f"no calibration {b.get('id')}")
    try:
        f = _finite(b["factor"], "factor")
        if not (0.8 <= f <= 1.25):
            raise ValueError("factor must be within 0.8..1.25 (a larger error means: recalibrate)")
    except (KeyError, TypeError, ValueError, OverflowError) as e:
        return jerr(400, "bad_request", str(e))
    rec = {k: v for k, v in c.items() if k not in ("id", "checks", "last_check", "created", "created_ts", "author")}
    rec["model"] = ovl.correct_model(c["model"], f)
    rec.update(corrected_from=c["id"], correction_factor=f)
    n = bench.cals.add_record(rec, c.get("camera"), author_of(request, b), b.get("name") or (c["name"][:28] + " corrected"))
    src = src_of(request, b)
    bench.ensure_session(src, "calibration")
    bench.event("calibration", src, text=f"corrected {c['name']} × {f:.5f} → new calibration {n['id']} {_desc(n)}",
                data={"calibration": ovl.public(n, bench.frame), "corrected_from": c["id"], "factor": f})
    broadcast_overlays(bench)
    return web.json_response({"ok": True, "calibration": ovl.public(n, bench.frame)})


# ---------------------------------------------------------------------------- recompute
async def api_calibration_recompute(request):
    bench = request.app[BENCH]
    b = await body(request)
    cid = b.get("calibration_id") or bench.cals.active
    cal = bench.cals.get(cid) if cid else None
    if not cal:
        return jerr(409, "no_calibration", "no calibration to recompute with (give calibration_id or select one)")
    ids = b.get("ids") or b.get("overlays")
    if ids is not None and (not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)):
        return jerr(400, "bad_request", "ids must be a list of overlay IDs")
    if "all" in b and not isinstance(b["all"], bool):
        return jerr(400, "bad_request", "all must be true or false")
    if not ids and not b.get("all"):
        return jerr(400, "bad_request", "give ids: [overlay ids] or all: true")
    items = [o for o in bench.overlays.list() if (b.get("all") or o["id"] in ids) and o["kind"] in ovl.MEASURING]
    if ids and not b.get("all"):
        missing = [i for i in ids if i not in bench.overlays.items]
        if missing:
            return jerr(404, "not_found", f"no overlay(s) {', '.join(missing)}")
    ms = []
    for o in items:
        fr = o.get("frame") or bench.frame or {}
        ms.append({"id": o["id"], "kind": o["kind"], "units": "norm", "points": o["points"], "w": fr.get("w"), "h": fr.get("h"),
                   "camera": fr.get("camera"), "values": o.get("values"), "calibration_id": o.get("calibration_id")})
    res = cb.recompute(ms, cal)
    changes, errors = [], []
    for r in res:
        o = bench.overlays.items[r["id"]]
        if r.get("error"):
            errors.append({"id": r["id"], "error": r["error"]})
            continue
        o.update(values=r["values"], calibration_id=r["calibration_id"], previous_values=r["previous_values"],
                 previous_calibration_id=r["previous_calibration_id"], recomputed=r["recomputed"])
        changes.append({"id": r["id"], "kind": r["kind"], "label": o.get("label"), "before": ovl.fmt_measure(r["previous_values"] or {}) or None,
                        "after": ovl.fmt_measure(r["values"]), "previous_calibration_id": r["previous_calibration_id"],
                        "previous_values": r["previous_values"], "values": r["values"]})
    src = src_of(request, b)
    bench.ensure_session(src, "recompute")
    summary = "; ".join(f"{c['label'] or c['id']} {c['before'] or '—'} → {c['after']}" for c in changes[:8])
    bench.event("calibration", src, text=f"recomputed {len(changes)} measurement(s) with {cal['name']}"
                + (f": {summary}" if summary else "") + (f"; {len(errors)} skipped (other resolution)" if errors else ""),
                data={"calibration_id": cal["id"], "changes": changes, "errors": errors})
    broadcast_overlays(bench)
    return web.json_response({"ok": True, "calibration_id": cal["id"], "changes": changes, "errors": errors})


def add_routes(r):
    r.add_post("/api/scope/calibrate/grid", api_calibrate_grid)
    r.add_post("/api/scope/calibrate/ruler", api_calibrate_ruler)
    r.add_post("/api/scope/calibrate/two-point", api_calibrate_two_point)
    r.add_get("/api/scope/calibration/presets", api_presets)
    r.add_post("/api/scope/calibration/save", api_calibration_save)
    r.add_post("/api/scope/calibration/check", api_calibration_check)
    r.add_post("/api/scope/calibration/correct", api_calibration_correct)
    r.add_post("/api/scope/calibration/recompute", api_calibration_recompute)
    r.add_get("/api/scope/calibration/{id}", api_calibration_show)
