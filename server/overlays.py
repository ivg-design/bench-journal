"""Microscope overlays and calibrations.

Coordinates: every shape point is stored NORMALIZED to the camera image, (u, v) in 0..1, so it stays
attached to the image under digital zoom, pan, flip and rotate (those are display transforms only).
Pixel input is converted with the current frame size; mm input with the active calibration.

Calibration: a calib.py record (scale X/Y + rotation, or a plane homography, optional lens distortion)
measured in IMAGE (source) pixels, so digital zoom never changes it. It is bound to camera + resolution
and has a free name (the old "optics" label: the microscope's own zoom ring is not visible to software,
so the panel always names the active calibration and warns when none matches). A calibration that does
not fit the live camera/resolution is never applied: sizes fall back to px with a warning.
Old stores ({px_per_mm, w, h, camera, optics}) are migrated on load to a scale model (method "legacy").
"""
import json
import math
import re
import os
import secrets
import time

import calib as cb  # noqa: E402
from config import CONFIG_DIR as STORE_DIR  # noqa: E402

KINDS = {"line", "caliper", "rect", "circle", "ellipse", "angle", "text", "arrow", "path", "polygon", "pin", "crosshair"}
NPOINTS = {"line": 2, "caliper": 2, "rect": 2, "circle": 2, "ellipse": 2, "angle": 3, "text": 1, "arrow": 2,
           "pin": 1, "crosshair": 1}
COLORS = {"attention": "#ff3b6b", "amber": "#f2b84b", "cyan": "#52c1d8", "green": "#7fd492", "white": "#f4f6f8",
          "violet": "#b9a2ff"}


# ------------------------------------------------------------------ math (calib.py; mirrored in static/js/cam.js)
MEASURING = {"line", "caliper", "arrow", "rect", "circle", "ellipse", "angle", "path", "polygon"}
MM_KEYS = {"line": ("length_mm",), "caliper": ("length_mm",), "arrow": ("length_mm",), "rect": ("w_mm", "h_mm"),
           "circle": ("diameter_mm",), "ellipse": ("dx_mm", "dy_mm"), "path": ("length_mm",), "polygon": ("length_mm",)}


def to_px(pt, w, h):
    return (pt[0] * w, pt[1] * h)


def dist_px(a, b, w, h):
    ax, ay = to_px(a, w, h)
    bx, by = to_px(b, w, h)
    return math.hypot(bx - ax, by - ay)


def scale_model(px_per_mm):
    s = 1.0 / float(px_per_mm)
    return {"kind": "scale", "mm_per_px_x": s, "mm_per_px_y": s, "rotation_deg": 0.0}


def as_cal(cal):
    """A calib.py calibration from: a record (new or legacy px_per_mm form), a bare px_per_mm number, or None."""
    if cal is None or cal is False:
        return None
    if isinstance(cal, (int, float)):
        return {"model": scale_model(cal)} if cal > 0 else None
    if "model" in cal:
        return cal
    if cal.get("px_per_mm"):
        return migrate(cal)
    return None


def measure(kind, pts, w, h, cal=None):
    """Measurement of a shape (normalized points) in image px and, when calibrated, mm with a 1-sigma
    uncertainty (calib.measure). ``cal``: calibration record, px_per_mm number, or None (px only).
    Returns {} for non-measuring kinds. mm keys are present (None) when uncalibrated."""
    if not pts or not w or not h or kind not in MEASURING:
        return {}
    if kind in ("path", "polygon") and len(pts) < 2:
        return {}
    if kind == "angle" and len(pts) < 3:
        return {}
    m = cb.measure(as_cal(cal), kind, [[p[0] * w, p[1] * h] for p in pts])
    m.pop("kind", None)
    for k in MM_KEYS.get(kind, ()):
        m.setdefault(k, None)
    return m


def foreign_frame(drawn, now):
    """Why an overlay drawn on frame ``drawn`` must not get mm on frame ``now`` (None when it may).
    Points are normalized, so a resolution change on the same camera keeps them on the same spot; another
    camera or another aspect ratio (a different sensor crop) does not."""
    if not drawn or not now or not drawn.get("w") or not now.get("w"):
        return None
    if drawn.get("camera") and now.get("camera") and drawn["camera"] != now["camera"]:
        return f"drawn on camera '{drawn['camera']}', not the live one: sizes in px only"
    if int(drawn["w"]) * int(now["h"]) != int(drawn["h"]) * int(now["w"]):
        return f"drawn at {drawn['w']}×{drawn['h']} (other aspect ratio): sizes in px only"
    return None


def _u(x):
    if x is None:
        return None
    return f"{x * 1000:.0f} µm" if round(x, 6) < 1 else f"{x:.3f} mm"


def fmt_measure(m):
    if "length_px" in m:
        return _u(m.get("length_mm")) or f"{m['length_px']:.1f} px"
    if "w_px" in m:
        return f"{_u(m['w_mm'])} × {_u(m['h_mm'])}" if m.get("w_mm") is not None else f"{m['w_px']:.0f} × {m['h_px']:.0f} px"
    if "diameter_px" in m:
        return f"Ø {_u(m['diameter_mm'])}" if m.get("diameter_mm") is not None else f"Ø {m['diameter_px']:.1f} px"
    if "rx_px" in m:
        return f"{_u(m['dx_mm'])} × {_u(m['dy_mm'])}" if m.get("dx_mm") is not None else f"{2*m['rx_px']:.0f} × {2*m['ry_px']:.0f} px"
    if "angle_deg" in m:
        return f"{m['angle_deg']:.1f}°"
    return ""


def fmt_unc(m):
    """'± 12 µm' / '± 0.3°' (1 sigma) or None."""
    if m.get("uncertainty_mm") is not None:
        u = m["uncertainty_mm"]
        return f"± {u * 1000:.1f} µm" if u < 0.01 else f"± {u * 1000:.0f} µm" if u < 1 else f"± {u:.3f} mm"
    if m.get("uncertainty_deg") is not None and "angle_deg" in m:
        return f"± {m['uncertainty_deg']:.1f}°"
    return None


# ------------------------------------------------------------------ input conversion
class InputError(ValueError):
    pass


def _number(value, name):
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        raise InputError(f"{name} must be a number") from None
    if not math.isfinite(n) or isinstance(value, bool):
        raise InputError(f"{name} must be a finite number")
    return n


def normalize_points(points, units, frame, cal):
    """points in units 'norm' | 'px' | 'mm' → normalized. mm: relative to the image's top-left corner."""
    if not isinstance(points, (list, tuple)) or not points:
        raise InputError("points must be a non-empty list of [x, y]")
    out = []
    w, h = (frame or {}).get("w"), (frame or {}).get("h")
    for p in points:
        if not (isinstance(p, (list, tuple)) and len(p) == 2):
            raise InputError("each point is [x, y]")
        x, y = _number(p[0], "x"), _number(p[1], "y")
        if units == "norm":
            u, v = x, y
        elif units == "px":
            if not (w and h):
                raise InputError("no live camera frame: pixel coordinates need the frame size (use norm)")
            u, v = x / w, y / h
        elif units == "mm":
            if not (w and h):
                raise InputError("no live camera frame")
            c = as_cal(cal)
            if not c:
                raise InputError("no active calibration for this camera/resolution: mm coordinates refused")
            o = cb.px_to_mm(c, [[0.0, 0.0]])[0]          # mm origin = the image's top-left corner
            q = cb.mm_to_px(c, [[o[0] + x, o[1] + y]])[0]
            u, v = float(q[0]) / w, float(q[1]) / h
        else:
            raise InputError("units must be norm, px or mm")
        if not (-0.5 <= u <= 1.5 and -0.5 <= v <= 1.5):
            raise InputError(f"point ({x}, {y}) {units} is far outside the image")
        out.append([round(u, 9), round(v, 9)])
    return out


def translate_points(points, dx, dy, units, frame, cal):
    """Translate each point in the requested space, including perspective and lens corrections."""
    dx, dy = _number(dx, "dx"), _number(dy, "dy")
    if units == "mm":
        if not cal or not frame or not frame.get("w"):
            raise InputError("no active calibration for this camera/resolution: mm coordinates refused")
        w, h = frame["w"], frame["h"]
        src = [to_px(p, w, h) for p in points]
        moved = cb.mm_to_px(cal, cb.px_to_mm(cal, src) + [dx, dy])
        return normalize_points(moved.tolist(), "px", frame, cal)
    if units == "px":
        if not frame or not frame.get("w"):
            raise InputError("pixel coordinates need the live frame size")
        dx, dy = dx / frame["w"], dy / frame["h"]
    elif units != "norm":
        raise InputError("units must be norm, px or mm")
    return normalize_points([[x + dx, y + dy] for x, y in points], "norm", frame, cal)


# ------------------------------------------------------------------ stores
OLD_DAYS = 7               # a calibration older than this is flagged "old" (re-check it)
RMS_FLAG_PCT = 1.0         # relative scale uncertainty above this is flagged "rms_high"
PRESET_TOL = 0.005         # 0.5 %: tolerance assumed for a preset object (real parts vary 0.1-1 %)


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts))


def _ts(iso):
    try:
        return time.mktime(time.strptime(str(iso)[:19], "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return time.time()


def migrate(c):
    """Old store record {px_per_mm, w, h, camera, optics, ref_px, ref_mm, ...} -> calib.py record.
    Keeps every old field; scale model sx = sy = 1/px_per_mm, rotation 0, method "legacy", target rough."""
    if "model" in c:
        return c
    r = dict(c)
    ppm = float(c["px_per_mm"])
    ref_px = float(c.get("ref_px") or 0)
    created = c.get("created")
    ts = float(created) if isinstance(created, (int, float)) else (_ts(created) if created else time.time())
    r.update(model=scale_model(ppm), method="legacy", distortion=None,
             target={"kind": "legacy", "length_mm": c.get("ref_mm"), "rough": True},
             rel_err=(math.sqrt(2) / ref_px) if ref_px > 0 else 0.01, rms_um=None, max_um=None, n_points=1,
             created=_iso(ts), created_ts=ts, name=c.get("optics") or "default", migrated_from="px_per_mm")
    return r


def derive(rec):
    """Fill the derived, display-only fields: name/optics, px_per_mm and mm_per_px (at the frame centre),
    rel_err_pct, created_ts. px_per_mm stays for older clients and the scale bar."""
    rec.setdefault("name", rec.get("optics") or "default")
    rec["optics"] = rec["name"]
    if not rec.get("created_ts"):
        rec["created_ts"] = _ts(rec.get("created")) if rec.get("created") else time.time()
    if not rec.get("created"):
        rec["created"] = _iso(rec["created_ts"])
    m = rec["model"]
    if m.get("kind") == "scale":
        mmpp = (m["mm_per_px_x"] + m["mm_per_px_y"]) / 2
    else:
        ctr = [((rec.get("w") or 1) - 1) / 2, ((rec.get("h") or 1) - 1) / 2]
        mmpp = (cb.local_scale(rec, ctr, [1, 0]) + cb.local_scale(rec, ctr, [0, 1])) / 2
    rec["mm_per_px"] = mmpp
    rec["px_per_mm"] = 1.0 / mmpp if mmpp else None
    rec["rel_err_pct"] = round(cb._rel_err(rec) * 100, 4)
    return rec


def flags(rec, frame=None, now=None):
    """Reasons to distrust a calibration, for the chip: rough, rms_high, old, incompatible."""
    out = []
    t = rec.get("target") or {}
    if t.get("rough") or rec.get("method") == "legacy":
        out.append("rough")
    if (rec.get("rel_err_pct") or 0) > RMS_FLAG_PCT:
        out.append("rms_high")
    if ((now or time.time()) - (rec.get("created_ts") or 0)) > OLD_DAYS * 86400:
        out.append("old")
    if frame and frame.get("w"):
        ok, _ = cb.compatible(rec, frame.get("camera"), frame["w"], frame["h"])
        if not ok:
            out.append("incompatible")
    return out


def public(rec, frame=None):
    """Record for the API: without the bulky residuals, plus flags and age."""
    if rec is None:
        return None
    r = {k: v for k, v in rec.items() if k != "residuals"}
    r["flags"] = flags(rec, frame)
    r["age_days"] = round((time.time() - (rec.get("created_ts") or time.time())) / 86400, 2)
    return r


def correct_model(model, factor):
    """The same model with every mm scaled by ``factor`` (check() correction)."""
    m = dict(model)
    if m["kind"] == "scale":
        m["mm_per_px_x"] *= factor
        m["mm_per_px_y"] *= factor
    else:
        H = [list(r) for r in m["H"]]
        H[0] = [x * factor for x in H[0]]
        H[1] = [x * factor for x in H[1]]
        m["H"] = H
    return m


class Calibrations:
    def __init__(self, path=None):
        self.path = path or os.path.join(STORE_DIR, "calibrations.json")
        self.items = []
        self.active = None
        if os.path.isfile(self.path):
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            raw, self.active = d.get("items", []), d.get("active")
            legacy = [c for c in raw if "model" not in c]
            self.items = [derive(migrate(c)) for c in raw]
            if legacy:   # keep the original file once, then store the migrated form
                bak = self.path + ".v1.bak"
                if not os.path.exists(bak):
                    with open(bak, "w", encoding="utf-8") as f:
                        json.dump(d, f, indent=2)
                self.save()

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": 2, "items": self.items, "active": self.active}, f, indent=2)
        os.replace(tmp, self.path)

    def add(self, camera, w, h, optics, px_len, real_len, unit, author):
        """Two-point calibration from one drawn length (the original API)."""
        if unit not in ("mm", "um"):
            raise InputError("unit must be mm or um")
        if not (math.isfinite(px_len) and math.isfinite(real_len) and px_len > 0 and real_len > 0):
            raise InputError("calibration needs a drawn length > 0 and a real length > 0")
        mm = real_len / 1000.0 if unit == "um" else real_len
        tp = cb.two_point((0.0, 0.0), (float(px_len), 0.0), mm)
        rec = cb.record_from_two_point(tp, w, h, with_id=False)
        rec.update(ref_px=float(px_len), ref_mm=mm, rel_err=math.sqrt(2) / float(px_len))
        return self.add_record(rec, camera, author, optics)

    def add_record(self, rec, camera, author, name=None, activate=True):
        rec = dict(rec)
        rec["id"] = rec.get("id") or "cal_" + secrets.token_hex(3)
        if rec.get("camera") is None:
            rec["camera"] = camera
        rec["author"] = rec.get("author") or author
        if name is not None and not isinstance(name, str):
            raise InputError("name must be a string")
        rec["name"] = (name or rec.get("name") or "default").strip()[:40] or "default"
        rec["created_ts"] = time.time()
        rec["created"] = _iso(rec["created_ts"])
        derive(rec)
        self.items.append(rec)
        if activate:
            self.active = rec["id"]
        self.save()
        return rec

    def get(self, cid):
        return next((c for c in self.items if c["id"] == cid), None)

    def use(self, cid):
        if cid is not None and not self.get(cid):
            raise InputError(f"no calibration {cid}")
        self.active = cid
        self.save()

    def delete(self, cid):
        n = len(self.items)
        self.items = [c for c in self.items if c["id"] != cid]
        if self.active == cid:
            self.active = None
        self.save()
        return len(self.items) < n

    def set_check(self, cid, result):
        c = self.get(cid)
        if c:
            c["last_check"] = result
            c.setdefault("checks", []).append(result)
            c["checks"] = c["checks"][-20:]
            self.save()

    def resolve(self, frame):
        """The active calibration if it fits the live camera and resolution; else (None, reason).
        A mismatch never yields mm: the caller shows px only with the reason."""
        c = self.get(self.active) if self.active else None
        if not frame or not frame.get("w"):
            return None, ("no live camera frame" if c else "no calibration selected")
        if not c:
            same = [x for x in self.items if cb.compatible(x, frame.get("camera"), frame["w"], frame["h"])[0]]
            return None, ("not calibrated: calibrate with a grid, a ruler or two points" if not same
                          else f"{len(same)} calibration(s) for this camera/resolution: pick one")
        ok, why = cb.compatible(c, frame.get("camera"), frame["w"], frame["h"])
        if not ok:
            return None, (f"active calibration {c['name']} was made at {c['w']}×{c['h']} on {c.get('camera')}; "
                          f"the camera now gives {frame['w']}×{frame['h']} on {frame.get('camera')} — sizes are NOT shown ({why})")
        return c, None


def _validate_overlay(kind, points, color, stroke, ttl):
    if not isinstance(kind, str) or kind not in KINDS:
        raise InputError(f"kind must be one of {sorted(KINDS)}")
    n = NPOINTS.get(kind)
    if n and len(points) != n:
        raise InputError(f"{kind} needs {n} point(s)")
    if kind in ("path", "polygon") and len(points) < 2:
        raise InputError(f"{kind} needs at least 2 points")
    if not isinstance(color, str) or (color not in COLORS and not re.fullmatch(r"#(?:[0-9a-fA-F]{3}){1,2}", color)):
        raise InputError(f"color must be one of {sorted(COLORS)} or #rrggbb")
    stroke = _number(stroke, "stroke")
    if not 0.5 <= stroke <= 12:
        raise InputError("stroke must be 0.5..12")
    if ttl is not None:
        ttl = _number(ttl, "ttl")
        if not 0 < ttl <= 86400:
            raise InputError("ttl must be in (0, 86400] s")
    return stroke, ttl


class Overlays:
    def __init__(self):
        self.items = {}

    def add(self, kind, points, author, color="amber", stroke=2, label=None, blink=False, ttl=None, text=None,
            number=None, source="ui", closed=False, oid=None, locked=False, frame=None, visible=True):
        stroke, ttl = _validate_overlay(kind, points, color, stroke, ttl)
        if oid is not None and (not isinstance(oid, str) or not re.fullmatch(r"ov_[0-9a-f]{6}", oid) or oid in self.items):
            raise InputError("bad or duplicate overlay id")
        o = {"id": oid or "ov_" + secrets.token_hex(3), "kind": kind, "points": points, "author": (author or "user")[:24],
             "color": color, "stroke": stroke, "label": (label or None) and str(label)[:120],
             "text": (text or None) and str(text)[:200], "number": number, "blink": bool(blink), "closed": bool(closed),
             "created": time.time(), "expires": time.time() + ttl if ttl else None, "source": source, "visible": bool(visible),
             "locked": bool(locked), "frame": frame}   # frame: source size {w, h, camera} it was drawn on
        self.items[o["id"]] = o
        return o

    def update(self, oid, **kw):
        o = self.items.get(oid)
        if not o:
            raise KeyError(oid)
        # Validate the complete candidate before touching shared state. A malformed
        # shape here would break measurement and all later overlay broadcasts.
        edit = {k: kw[k] for k in ("kind", "points", "color", "stroke", "number") if k in kw and kw[k] is not None}
        for k in ("blink", "visible", "locked"):
            if kw.get(k) is not None:
                edit[k] = bool(kw[k])
        for k, limit in (("label", 120), ("text", 200)):
            if k in kw:
                edit[k] = str(kw[k])[:limit] if kw[k] else None
        candidate = {**o, **edit}
        edit["stroke"], ttl = _validate_overlay(candidate["kind"], candidate["points"], candidate["color"],
                                                candidate["stroke"], kw.get("ttl"))
        if ttl is not None:
            edit["expires"] = time.time() + ttl
        o.update(edit)
        return o

    def move(self, oid, du, dv):
        o = self.items.get(oid)
        if not o:
            raise KeyError(oid)
        return self.update(oid, points=translate_points(o["points"], du, dv, "norm", None, None))

    def delete(self, oid):
        return self.items.pop(oid, None)

    def clear(self, author=None, agents_only=False, user="user", include_locked=False):
        gone = [k for k, o in self.items.items()
                if (author is None or o["author"] == author) and (not agents_only or o["author"] != user)
                and (include_locked or not o.get("locked"))]
        for k in gone:
            del self.items[k]
        return gone

    def expire(self, now=None):
        now = now or time.time()
        gone = [k for k, o in self.items.items() if o["expires"] and o["expires"] <= now]
        for k in gone:
            del self.items[k]
        return gone

    def list(self, author=None):
        return [o for o in self.items.values() if author is None or o["author"] == author]
