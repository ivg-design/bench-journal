"""Bench Journal calibration math: source pixels -> millimetres on the work plane.

Pure Python + numpy/scipy/OpenCV, no web code. Everything returned is JSON-serializable
(plain dicts, lists, floats) except ``px_to_mm`` / ``mm_to_px`` / ``rectify`` which return numpy arrays.

Coordinates
-----------
All image points are SOURCE pixels of the stream's native frame (W x H), OpenCV convention:
x right, y down, pixel centres on integer coordinates (the centre of the frame is ((W-1)/2, (H-1)/2)).
Zoom / pan / flip / rotate in the UI are display-only and never enter this module.

Models (``cal["model"]``)
-------------------------
scale:  {"kind": "scale", "mm_per_px_x": sx, "mm_per_px_y": sy, "rotation_deg": th}
        mm = R(th) . diag(sx, sy) . p     (scale along the IMAGE axes first, then rotate into the plane frame;
        translation is discarded, so mm coordinates are relative: px (0,0) -> mm (0,0)).
plane:  {"kind": "plane", "H": 3x3}       mm ~ H . [x, y, 1]  (homography source px -> bench plane mm).
distortion (optional, applied FIRST): {"k1", "k2", "cx", "cy", "f"}
        OpenCV-style radial model.  With normalized coordinates n = (p - c) / f the camera maps an ideal
        (undistorted) point u to the observed point  d = u . (1 + k1 |u|^2 + k2 |u|^4).
        ``undistort`` inverts that by fixed-point iteration.  When estimated here, c = frame centre and
        f = hypot(W, H) / 2 (so |n| ~ 1 in the frame corners; k1 = -0.01 is ~1 % barrel at the corners).

Calibration record
------------------
{"id", "camera", "w", "h", "method", "model", "distortion"|None, "target": {"kind", "pitch_mm", ...},
 "rms_um", "max_um", "n_points", "created", "author", "notes", "residuals": [[x_px, y_px, err_um], ...]}
Optional: "rel_err" (explicit relative scale uncertainty, overrides the rms/spacing estimate).
Every function taking ``cal`` also accepts a bare model dict.
"""
from __future__ import annotations

import copy
import math
import secrets
import time

import cv2
import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.optimize import least_squares

__all__ = [
    "CalibError", "PRESETS", "PRESET_INFO",
    "px_to_mm", "mm_to_px", "undistort_points", "distort_points", "model_matrix", "local_scale",
    "distance_mm", "measure", "uncertainty_mm",
    "fit_scale", "fit_plane", "detect_grid", "detect_ruler", "combine_ruler", "two_point", "edge_snap",
    "check", "compatible", "recompute", "rectify", "make_record", "record_from_ruler", "record_from_two_point",
]


class CalibError(ValueError):
    """Calibration input or detection failure; the message is meant for the user."""


# Known objects. Values in mm.  All of these are "rough": real parts have tolerances of 0.1-1 %.
PRESETS = {
    "header_2_54": 2.54,      # 0.1" pin header pitch
    "header_1_27": 1.27,      # 0.05" header / SOIC pitch
    "ic_0_65": 0.65,          # TSSOP / QFN pitch
    "ic_0_5": 0.5,            # QFN / QFP fine pitch
    "ic_0_4": 0.4,            # WLCSP / fine QFN pitch
    "card_85_60": 85.60,      # ID-1 card (credit card) width
    "card_53_98": 53.98,      # ID-1 card height
    "coin_us_penny": 19.05,
    "coin_us_nickel": 21.21,
    "coin_us_dime": 17.91,
    "coin_us_quarter": 24.26,
    "coin_eur_1": 23.25,
    "coin_eur_2": 25.75,
}
PRESET_INFO = {k: {"mm": v, "rough": True} for k, v in PRESETS.items()}
for _k, _lbl in {"header_2_54": '2.54 mm (0.1") header pitch', "header_1_27": "1.27 mm pitch",
                 "ic_0_65": "0.65 mm IC pitch", "ic_0_5": "0.5 mm IC pitch", "ic_0_4": "0.4 mm IC pitch",
                 "card_85_60": "ID card width 85.60 mm", "card_53_98": "ID card height 53.98 mm",
                 "coin_us_penny": "US 1c dia 19.05 mm", "coin_us_nickel": "US 5c dia 21.21 mm",
                 "coin_us_dime": "US 10c dia 17.91 mm", "coin_us_quarter": "US 25c dia 24.26 mm",
                 "coin_eur_1": "1 EUR dia 23.25 mm", "coin_eur_2": "2 EUR dia 25.75 mm"}.items():
    PRESET_INFO[_k]["label"] = _lbl


# ------------------------------------------------------------------------------------------ helpers
def _f(x, nd=6):
    return None if x is None else float(round(float(x), nd))


def _pts(pts):
    a = np.asarray(pts, dtype=np.float64)
    if a.ndim == 1:
        a = a.reshape(1, -1)
    if a.ndim == 3:            # OpenCV (N,1,2)
        a = a.reshape(-1, a.shape[-1])
    if a.ndim != 2 or a.shape[-1] != 2 or not np.isfinite(a).all():
        raise CalibError("points must be finite [x, y] pairs")
    return a


def _split(cal):
    """(model, distortion) from a calibration record or a bare model."""
    if cal is None:
        raise CalibError("no calibration")
    if "model" in cal:
        return cal["model"], cal.get("distortion")
    return cal, None


def _rot(th_deg):
    t = math.radians(th_deg)
    c, s = math.cos(t), math.sin(t)
    return np.array([[c, -s], [s, c]])


def model_matrix(model):
    """3x3 homogeneous matrix mapping UNDISTORTED source px -> mm for either model kind."""
    if model.get("kind") == "plane":
        return np.asarray(model["H"], dtype=np.float64)
    if model.get("kind") == "scale":
        A = _rot(model.get("rotation_deg", 0.0)) @ np.diag([model["mm_per_px_x"], model["mm_per_px_y"]])
        M = np.eye(3)
        M[:2, :2] = A
        return M
    raise CalibError(f"unknown model kind {model.get('kind')!r}")


def _apply_h(H, p):
    q = np.c_[p, np.ones(len(p))] @ np.asarray(H).T
    return q[:, :2] / q[:, 2:3]


def undistort_points(dist, pts_px, iters=25):
    """Observed (distorted) px -> ideal px.  ``dist`` None or k1=k2=0 -> unchanged."""
    p = _pts(pts_px)
    if not dist or (not dist.get("k1") and not dist.get("k2")):
        return p.copy()
    c = np.array([dist["cx"], dist["cy"]], dtype=np.float64)
    f, k1, k2 = float(dist["f"]), float(dist.get("k1", 0)), float(dist.get("k2", 0))
    d = (p - c) / f
    u = d.copy()
    for _ in range(iters):
        r2 = (u * u).sum(1, keepdims=True)
        u = d / (1 + k1 * r2 + k2 * r2 * r2)
    return u * f + c


def distort_points(dist, pts_px):
    """Ideal px -> observed px (the camera's forward model)."""
    p = _pts(pts_px)
    if not dist or (not dist.get("k1") and not dist.get("k2")):
        return p.copy()
    c = np.array([dist["cx"], dist["cy"]], dtype=np.float64)
    f, k1, k2 = float(dist["f"]), float(dist.get("k1", 0)), float(dist.get("k2", 0))
    u = (p - c) / f
    r2 = (u * u).sum(1, keepdims=True)
    return u * (1 + k1 * r2 + k2 * r2 * r2) * f + c


def px_to_mm(cal, pts_px):
    """Nx2 source px -> Nx2 mm on the plane (undistort, then scale/rotation or homography)."""
    model, dist = _split(cal)
    return _apply_h(model_matrix(model), undistort_points(dist, pts_px))


def mm_to_px(cal, pts_mm):
    """Inverse of px_to_mm (for drawing mm-space geometry back onto the image)."""
    model, dist = _split(cal)
    return distort_points(dist, _apply_h(np.linalg.inv(model_matrix(model)), _pts(pts_mm)))


def local_scale(cal, at_px, direction):
    """mm per px along ``direction`` (2-vector, any length) at source pixel ``at_px``."""
    d = np.asarray(direction, dtype=np.float64)
    n = float(np.hypot(*d))
    if n == 0:
        return 0.0
    d = d / n
    a = np.asarray(at_px, dtype=np.float64)
    h = 0.5
    q = px_to_mm(cal, np.array([a - h * d, a + h * d]))
    return float(np.hypot(*(q[1] - q[0])) / (2 * h))


def _frame_centre(cal):
    w, h = (cal.get("w"), cal.get("h")) if isinstance(cal, dict) else (None, None)
    return np.array([((w or 1) - 1) / 2.0, ((h or 1) - 1) / 2.0])


def distance_mm(cal, p1, p2):
    q = px_to_mm(cal, [p1, p2])
    return float(np.hypot(*(q[1] - q[0])))


# ------------------------------------------------------------------------------------------ uncertainty
def _rel_err(cal):
    """Relative scale uncertainty of the calibration (fraction)."""
    if not isinstance(cal, dict) or "model" not in cal:
        return 0.0
    if cal.get("rel_err") is not None:
        return float(cal["rel_err"])
    rms = cal.get("rms_um")
    t = cal.get("target") or {}
    spacing = t.get("pitch_mm") or t.get("length_mm") or t.get("spacing_mm")
    if not rms or not spacing:
        return 0.0
    return float(rms) / 1000.0 / float(spacing)


def _unc(cal, length_mm, dir_scales, pick_px=1.0):
    rel = _rel_err(cal)
    pick2 = sum((pick_px * s) ** 2 for s in dir_scales)
    return math.sqrt((rel * length_mm) ** 2 + pick2)


def uncertainty_mm(cal, length_px_vec, at=None, pick_px=1.0):
    """1-sigma uncertainty (mm) of a length given as a px displacement vector [dx, dy].

        u = sqrt( (e_cal * L)^2 + (pick_px * s_dir)^2 )
        e_cal = cal["rel_err"] if set, else rms_um / 1000 / spacing_mm   (spacing = target pitch_mm / length_mm)
        L     = |length_px_vec| converted to mm with the local scale at ``at`` (default frame centre)
        s_dir = local mm-per-px along the vector (from the calibration Jacobian)
    The picking term is constant in mm, so the relative uncertainty grows as the length shrinks.
    """
    v = np.asarray(length_px_vec, dtype=np.float64).reshape(2)
    at = _frame_centre(cal) if at is None else np.asarray(at, dtype=np.float64)
    s = local_scale(cal, at, v) if np.hypot(*v) > 0 else local_scale(cal, at, [1, 0])
    return float(_unc(cal, float(np.hypot(*v)) * s, [s], pick_px))


# ------------------------------------------------------------------------------------------ measure
def _seg_mm(cal, a, b):
    q = px_to_mm(cal, [a, b])
    return float(np.hypot(*(q[1] - q[0])))


def _seg_unc_scale(cal, a, b):
    a, b = np.asarray(a, float), np.asarray(b, float)
    return local_scale(cal, (a + b) / 2, b - a) if np.hypot(*(b - a)) > 0 else 0.0


def _shoelace(p):
    x, y = p[:, 0], p[:, 1]
    return float(abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))) / 2)


def measure(cal, kind, pts_px, pick_px=1.0):
    """Measurement of an overlay shape in mm (cal may be None -> px values only).

    kinds and point conventions (same as server/overlays.py, but in SOURCE px):
      line/caliper/arrow [a, b]            -> length_mm
      rect [corner, opposite corner]       -> w_mm, h_mm (mean of the mm-plane polygon's opposite sides), area_mm2
      circle [centre, rim]                 -> diameter_mm (2 x |mm(rim) - mm(centre)|)
      ellipse [centre, bbox corner]        -> dx_mm, dy_mm (full axes along the image axes, mapped)
      angle [a, vertex, b]                 -> angle_deg measured in mm space (+ uncertainty_deg)
      path / polygon [p0, p1, ...]         -> length_mm (perimeter for polygon), polygon also area_mm2
    Every mm result carries "uncertainty_mm" (see uncertainty_mm); rect also uncertainty_w_mm/_h_mm.
    """
    p = _pts(pts_px)
    out = {"kind": kind}
    has = cal is not None
    if kind in ("line", "caliper", "arrow"):
        out["length_px"] = _f(np.hypot(*(p[1] - p[0])), 4)
        if has:
            L = _seg_mm(cal, p[0], p[1])
            out["length_mm"] = _f(L)
            out["uncertainty_mm"] = _f(_unc(cal, L, [_seg_unc_scale(cal, p[0], p[1])], pick_px))
        return out
    if kind == "rect":
        (x0, y0), (x1, y1) = p[0], p[1]
        out["w_px"], out["h_px"] = _f(abs(x1 - x0), 4), _f(abs(y1 - y0), 4)
        if has:
            c = np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
            q = px_to_mm(cal, c)
            side = [float(np.hypot(*(q[(i + 1) % 4] - q[i]))) for i in range(4)]
            w, h = (side[0] + side[2]) / 2, (side[1] + side[3]) / 2
            uw = _unc(cal, w, [_seg_unc_scale(cal, c[0], c[1])], pick_px)
            uh = _unc(cal, h, [_seg_unc_scale(cal, c[1], c[2])], pick_px)
            out.update(w_mm=_f(w), h_mm=_f(h), area_mm2=_f(_shoelace(q)), uncertainty_w_mm=_f(uw),
                       uncertainty_h_mm=_f(uh), uncertainty_mm=_f(max(uw, uh)))
        return out
    if kind == "circle":
        out["diameter_px"] = _f(2 * np.hypot(*(p[1] - p[0])), 4)
        if has:
            d = 2 * _seg_mm(cal, p[0], p[1])
            s = _seg_unc_scale(cal, p[0], p[1])
            out["diameter_mm"] = _f(d)
            out["uncertainty_mm"] = _f(_unc(cal, d, [2 * s], pick_px))   # radius picked once, doubled
        return out
    if kind == "ellipse":
        (cx, cy), (ex, ey) = p[0], p[1]
        rx, ry = abs(ex - cx), abs(ey - cy)
        out["rx_px"], out["ry_px"] = _f(rx, 4), _f(ry, 4)
        if has:
            a1, a2 = [cx - rx, cy], [cx + rx, cy]
            b1, b2 = [cx, cy - ry], [cx, cy + ry]
            dx, dy = _seg_mm(cal, a1, a2), _seg_mm(cal, b1, b2)
            ux = _unc(cal, dx, [2 * _seg_unc_scale(cal, a1, a2)], pick_px)
            uy = _unc(cal, dy, [2 * _seg_unc_scale(cal, b1, b2)], pick_px)
            out.update(dx_mm=_f(dx), dy_mm=_f(dy), area_mm2=_f(math.pi * dx * dy / 4),
                       uncertainty_dx_mm=_f(ux), uncertainty_dy_mm=_f(uy), uncertainty_mm=_f(max(ux, uy)))
        return out
    if kind == "angle":
        q = px_to_mm(cal, p[:3]) if has else p[:3]
        a, v, b = q
        v1, v2 = a - v, b - v
        ang = math.degrees(math.atan2(abs(v1[0] * v2[1] - v1[1] * v2[0]), float(np.dot(v1, v2))))
        out["angle_deg"] = _f(ang, 4)
        la, lb = np.hypot(*(p[0] - p[1])), np.hypot(*(p[2] - p[1]))
        if la > 0 and lb > 0:   # +-pick_px at each arm end, perpendicular to the arm
            out["uncertainty_deg"] = _f(math.degrees(math.hypot(pick_px / la, pick_px / lb)), 4)
        return out
    if kind in ("path", "polygon"):
        if len(p) < 2:
            return out
        idx = list(range(len(p) - 1)) + ([len(p) - 1] if kind == "polygon" else [])
        segs_px = [np.hypot(*(p[(i + 1) % len(p)] - p[i])) for i in idx]
        out["length_px"] = _f(sum(segs_px), 4)
        if has:
            q = px_to_mm(cal, p)
            L = sum(float(np.hypot(*(q[(i + 1) % len(p)] - q[i]))) for i in idx)
            scales = [_seg_unc_scale(cal, p[i], p[(i + 1) % len(p)]) for i in idx]
            out["length_mm"] = _f(L)
            out["uncertainty_mm"] = _f(_unc(cal, L, scales, pick_px))
            if kind == "polygon" and len(p) >= 3:
                out["area_mm2"] = _f(_shoelace(q))
        return out
    return out


# ------------------------------------------------------------------------------------------ fitting
def _residuals_out(img, pred, world):
    e = np.hypot(*(pred - world).T) * 1000.0
    res = [[_f(x, 3), _f(y, 3), _f(v, 3)] for (x, y), v in zip(img, e)]
    return float(np.sqrt(np.mean(e ** 2))), float(e.max()), res


def _scale_init(img, world):
    A = np.c_[img, np.ones(len(img))]
    sol, *_ = np.linalg.lstsq(A, world, rcond=None)
    M = sol[:2].T          # world = M @ p + t
    return M, sol[2]


def _scale_params_to_model(th, sx, sy):
    if sx < 0 and sy < 0:           # R(th+180) diag(|sx|,|sy|) is the same map
        sx, sy, th = -sx, -sy, th + 180.0
    th = (th + 180.0) % 360.0 - 180.0
    return {"kind": "scale", "mm_per_px_x": float(sx), "mm_per_px_y": float(sy), "rotation_deg": float(th)}


def _norm_rot(model):
    """Rotation of a scale model reduced to (-45, 45] (a 90-degree turn of the plane frame does not change
    distances; grid detection has no preferred corner)."""
    m = dict(model)
    m["rotation_deg"] = float(45.0 - (45.0 - m["rotation_deg"]) % 90.0)
    return m


def fit_scale(img_pts_px, world_pts_mm, distortion=None, _fit_distortion=False, frame=None):
    """Least-squares similarity with separate X/Y scale + rotation (+ translation, discarded).

    Returns (model, rms_um, max_um, residuals).  A mirrored point correspondence (left-handed world) is
    reflected first; that changes no distance.  ``distortion`` (dict) undistorts the image points first.
    """
    img = _pts(img_pts_px)
    world = _pts(world_pts_mm).copy()
    if len(img) != len(world) or len(img) < 3:
        raise CalibError("need >= 3 matching image/world points")
    ideal = undistort_points(distortion, img)
    if any(np.linalg.matrix_rank(p - p.mean(0)) < 2 for p in (ideal, world)):
        raise CalibError("scale fit requires non-collinear image and world points")
    M0, _ = _scale_init(ideal, world)
    if np.linalg.det(M0) < 0:
        world[:, 1] = -world[:, 1]
        M0, _ = _scale_init(ideal, world)
    th0 = math.degrees(math.atan2(M0[1, 0], M0[0, 0]))
    x0 = [th0, np.hypot(*M0[:, 0]), np.hypot(*M0[:, 1])]
    dist = dict(distortion) if distortion else None
    if _fit_distortion:
        w, h = frame
        dist = {"k1": 0.0, "k2": 0.0, "cx": (w - 1) / 2.0, "cy": (h - 1) / 2.0, "f": math.hypot(w, h) / 2.0}

    def mapped(x):
        th, sx, sy = x[:3]
        d = dist
        if _fit_distortion:
            d = dict(dist, k1=x[3], k2=x[4])
        u = undistort_points(d, img)
        A = _rot(th) @ np.diag([sx, sy])
        return u @ A.T

    def resid(x):
        q = mapped(x)
        t = (world - q).mean(0)      # translation solved in closed form
        return (q + t - world).ravel()

    x_init = x0 + ([0.0, 0.0] if _fit_distortion else [])
    sol = least_squares(resid, x_init, x_scale="jac", method="lm", xtol=1e-14, ftol=1e-14)
    q = mapped(sol.x)
    q = q + (world - q).mean(0)
    rms, mx, res = _residuals_out(img, q, world)
    model = _scale_params_to_model(*sol.x[:3])
    if _fit_distortion:
        dist = {k: float(v) for k, v in dict(dist, k1=sol.x[3], k2=sol.x[4]).items()}
        return model, rms, mx, res, dist
    return model, rms, mx, res


def fit_plane(img_pts_px, world_pts_mm, distortion=None, ransac=False, ransac_thresh_mm=0.5,
              _fit_distortion=False, frame=None):
    """Homography source px -> mm (cv2.findHomography, least squares + LM; RANSAC optional).

    Returns (model, rms_um, max_um, residuals).  Residuals of RANSAC outliers are still reported.
    """
    img = _pts(img_pts_px)
    world = _pts(world_pts_mm)
    if len(img) != len(world) or len(img) < 4:
        raise CalibError("need >= 4 matching image/world points for a plane calibration")
    u = undistort_points(distortion, img)
    H, _ = cv2.findHomography(u.reshape(-1, 1, 2), world.reshape(-1, 1, 2),
                              cv2.RANSAC if ransac else 0, ransac_thresh_mm)
    if H is None or not np.isfinite(H).all() or H[2, 2] == 0 or np.linalg.matrix_rank(H) < 3:
        raise CalibError("homography fit failed (points collinear or degenerate)")
    H = H / H[2, 2]
    dist = distortion
    if _fit_distortion:
        w, h = frame
        f = math.hypot(w, h) / 2.0
        c = np.array([(w - 1) / 2.0, (h - 1) / 2.0])
        N = np.array([[1 / f, 0, -c[0] / f], [0, 1 / f, -c[1] / f], [0, 0, 1]])
        Hn0 = H @ np.linalg.inv(N)
        Hn0 = Hn0 / Hn0[2, 2]
        base = {"cx": float(c[0]), "cy": float(c[1]), "f": float(f)}

        def resid(x):
            Hn = np.append(x[:8], 1.0).reshape(3, 3)
            d = dict(base, k1=x[8], k2=x[9])
            un = (undistort_points(d, img) - c) / f
            return (_apply_h(Hn, un) - world).ravel()

        sol = least_squares(resid, np.r_[Hn0.ravel()[:8], 0.0, 0.0], x_scale="jac", method="lm",
                            xtol=1e-14, ftol=1e-14)
        Hn = np.append(sol.x[:8], 1.0).reshape(3, 3)
        H = Hn @ N
        H = H / H[2, 2]
        dist = dict(base, k1=float(sol.x[8]), k2=float(sol.x[9]))
        u = undistort_points(dist, img)
    pred = _apply_h(H, u)
    rms, mx, res = _residuals_out(img, pred, world)
    model = {"kind": "plane", "H": [[float(v) for v in row] for row in H]}
    if _fit_distortion:
        return model, rms, mx, res, dist
    return model, rms, mx, res


# ------------------------------------------------------------------------------------------ grid
def _gray(img):
    if img is None:
        raise CalibError("no image")
    a = np.asarray(img)
    if a.ndim == 3:
        a = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY if a.shape[2] == 3 else cv2.COLOR_BGRA2GRAY)
    if a.dtype != np.uint8:
        a = a.astype(np.float64)
        lo, hi = float(a.min()), float(a.max())
        a = np.clip((a - lo) / max(hi - lo, 1e-9) * 255, 0, 255).astype(np.uint8)
    return a


def _blob_detector(w, h):
    p = cv2.SimpleBlobDetector_Params()
    p.minArea = 8
    p.maxArea = 0.05 * w * h
    p.minDistBetweenBlobs = 3
    p.filterByConvexity = False
    p.filterByInertia = True
    p.minInertiaRatio = 0.2
    p.minCircularity = 0.5
    return cv2.SimpleBlobDetector_create(p)


def _refine_dots(g, pts, cols, rows):
    """Intensity-weighted centroid (half-level threshold) of each dark dot, window = 0.45 x local spacing."""
    gf = g.astype(np.float64)
    P = pts.reshape(rows, cols, 2).copy()
    out = P.copy()
    H, W = g.shape
    for r in range(rows):
        for c in range(cols):
            nb = [P[r + dr, c + dc] for dr, dc in ((0, 1), (0, -1), (1, 0), (-1, 0))
                  if 0 <= r + dr < rows and 0 <= c + dc < cols]
            sp = min(np.hypot(*(n - P[r, c])) for n in nb)
            R = max(2.0, 0.45 * sp)
            cx, cy = P[r, c]
            for _ in range(3):
                x0, x1 = int(max(0, math.floor(cx - R))), int(min(W - 1, math.ceil(cx + R)))
                y0, y1 = int(max(0, math.floor(cy - R))), int(min(H - 1, math.ceil(cy + R)))
                win = gf[y0:y1 + 1, x0:x1 + 1]
                yy, xx = np.mgrid[y0:y1 + 1, x0:x1 + 1]
                inside = (xx - cx) ** 2 + (yy - cy) ** 2 <= R * R
                vals = win[inside]
                bg, fg = np.percentile(vals, 90), vals.min()
                wgt = np.clip((bg + fg) / 2 - win, 0, None) * inside
                s = wgt.sum()
                if s <= 0:
                    break
                cx, cy = float((wgt * xx).sum() / s), float((wgt * yy).sum() / s)
            out[r, c] = (cx, cy)
    return out.reshape(-1, 2)


def _find_checker(g, cols, rows):
    size = (cols, rows)
    flags = cv2.CALIB_CB_NORMALIZE_IMAGE | cv2.CALIB_CB_EXHAUSTIVE | cv2.CALIB_CB_ACCURACY
    try:
        ok, c = cv2.findChessboardCornersSB(g, size, flags=flags)
    except cv2.error:
        ok, c = False, None
    if not ok:
        ok, c = cv2.findChessboardCorners(g, size, flags=cv2.CALIB_CB_ADAPTIVE_THRESH | cv2.CALIB_CB_NORMALIZE_IMAGE)
    if not ok:
        return None
    # SB corners are ~0.2 px; the gradient-orthogonality refinement brings them to a few 1/100 px.
    # Window half-size ~ 30 % of the smallest square side so it never reaches a neighbouring corner.
    c = c.reshape(rows, cols, 2).astype(np.float32)
    sp = min(np.hypot(*np.diff(c, axis=1).reshape(-1, 2).T).min(), np.hypot(*np.diff(c, axis=0).reshape(-1, 2).T).min())
    hw = int(max(2, min(15, 0.3 * sp)))
    c = cv2.cornerSubPix(g, c.reshape(-1, 1, 2), (hw, hw), (-1, -1),
                         (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 100, 1e-5))
    return c.reshape(-1, 2).astype(np.float64)


def _find_dots(g, cols, rows):
    H, W = g.shape
    det = _blob_detector(W, H)
    for img in (g, 255 - g):          # dark dots on light, then light dots on dark
        ok, c = cv2.findCirclesGrid(img, (cols, rows), flags=cv2.CALIB_CB_SYMMETRIC_GRID, blobDetector=det)
        if ok:
            return _refine_dots(img, c.reshape(-1, 2).astype(np.float64), cols, rows)
    return None


def detect_grid(gray, pattern, cols, rows, pitch_mm, model="scale", distortion=False):
    """Detect a checkerboard / dot grid and fit a calibration.  Returns a record without id/camera/author.

    cols/rows = INNER corners for "checker", dot counts for "dots".  distortion=True estimates radial
    k1, k2 (centre = frame centre, f = hypot(W,H)/2) jointly with the model by direct least squares.
    """
    g = _gray(gray)
    if pattern not in ("checker", "dots"):
        raise CalibError("pattern must be 'checker' or 'dots'")
    if model not in ("scale", "plane"):
        raise CalibError("model must be 'scale' or 'plane'")
    cols, rows = int(cols), int(rows)
    minimum = 3 if pattern == "checker" else 2
    if cols < minimum or rows < minimum or not math.isfinite(pitch_mm) or pitch_mm <= 0:
        raise CalibError(f"need cols, rows >= {minimum} and a finite pitch_mm > 0")
    if max(cols, rows) > max(g.shape) or cols * rows > g.size:
        raise CalibError("grid dimensions exceed the image")
    if model == "plane" and distortion and cols * rows < 5:
        raise CalibError("need at least 5 grid points to fit a plane with lens distortion")
    pts = _find_checker(g, cols, rows) if pattern == "checker" else _find_dots(g, cols, rows)
    if pts is None:
        if pattern == "checker":
            raise CalibError(f"no grid found: expected a checkerboard with {cols}x{rows} INNER corners "
                             f"({cols + 1}x{rows + 1} squares). Keep the whole board in view with a light border "
                             "around it, focus, avoid glare; check the corner count (squares - 1).")
        raise CalibError(f"no grid found: expected a symmetric grid of {cols}x{rows} dots (tried dark-on-light "
                         "and light-on-dark). Keep every dot in view, focus, even lighting; check the dot count.")
    idx = np.arange(cols * rows)
    world = np.c_[(idx % cols) * pitch_mm, (idx // cols) * pitch_mm].astype(np.float64)
    # give the plane frame the image's handedness (x right, y down) whatever corner the detector started at,
    # so rotation_deg has a stable sign and rectify() is never mirrored
    M0, _ = _scale_init(world, pts)
    if np.linalg.det(M0) < 0:
        world[:, 1] = (rows - 1) * pitch_mm - world[:, 1]
    H, W = g.shape
    dist = None
    if model == "scale":
        if distortion:
            m, rms, mx, res, dist = fit_scale(pts, world, _fit_distortion=True, frame=(W, H))
        else:
            m, rms, mx, res = fit_scale(pts, world)
        m = _norm_rot(m)
    else:
        if distortion:
            m, rms, mx, res, dist = fit_plane(pts, world, _fit_distortion=True, frame=(W, H))
        else:
            m, rms, mx, res = fit_plane(pts, world)
    return make_record(m, W, H, method=f"grid_{pattern}", distortion=dist,
                       target={"kind": pattern, "pitch_mm": float(pitch_mm), "cols": cols, "rows": rows},
                       rms_um=rms, max_um=mx, n_points=len(pts), residuals=res,
                       points_px=[[_f(x, 4), _f(y, 4)] for x, y in pts], with_id=False)


# ------------------------------------------------------------------------------------------ ruler
def _band(g, p1, u, n, L, band_px, ds, t_lo, t_hi):
    s = np.arange(0.0, L + 1e-9, ds)
    t = np.arange(t_lo, t_hi + 1e-9, 1.0)
    S, T = np.meshgrid(s, t)
    mx = (p1[0] + S * u[0] + T * n[0]).astype(np.float32)
    my = (p1[1] + S * u[1] + T * n[1]).astype(np.float32)
    v = cv2.remap(g, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    return s, v.mean(0).astype(np.float64)


def _tick_centroid(g, i0, half):
    """Half-level centroid of the positive peak nearest index i0 (float index)."""
    n = len(g)
    a, b = max(0, int(round(i0 - half))), min(n - 1, int(round(i0 + half)))
    if b - a < 2:
        return None, 0.0
    w = g[a:b + 1]
    k = int(np.argmax(w))
    peak, base = w[k], w.min()
    amp = peak - base
    if amp <= 0:
        return None, 0.0
    thr = base + 0.5 * amp
    lo = k
    while lo > 0 and w[lo - 1] > thr:
        lo -= 1
    hi = k
    while hi < len(w) - 1 and w[hi + 1] > thr:
        hi += 1
    seg = w[lo:hi + 1] - thr
    pos = np.arange(lo, hi + 1) + a
    return float((seg * pos).sum() / seg.sum()), float(amp)


def _locate_ticks(prof, ds, period, phase, L):
    """Tick centroids (in s units) for every predicted tick; returns arrays (k, s, amp)."""
    kmin = int(math.ceil((0 - phase) / period))
    kmax = int(math.floor((L - phase) / period))
    ks, ss, amps = [], [], []
    half = 0.35 * period / ds
    for k in range(kmin, kmax + 1):
        s_pred = phase + k * period
        i0 = s_pred / ds
        pos = i0
        amp = 0.0
        for _ in range(2):
            c, amp = _tick_centroid(prof, pos, half)
            if c is None:
                break
            pos = c
        if c is None:
            continue
        ks.append(k)
        ss.append(pos * ds)
        amps.append(amp)
    return np.array(ks), np.array(ss), np.array(amps)


def detect_ruler(gray, p1, p2, pitch_mm, band_px=12):
    """Measure a ruler / stage micrometer along the user's line p1 -> p2 (source px).

    Samples a band of ``band_px`` across the line (bilinear, averaged perpendicular), detrends, finds the
    tick period by autocorrelation (smallest strong lag) refined by a fine DFT peak with parabolic
    interpolation, then locates each tick (half-level centroid) and fits tick index vs position.
    The two half-bands give the tick tilt relative to the line; the period is corrected by cos(tilt), so a
    line drawn a few degrees off the ruler axis still measures the true pitch.

    Returns {"period_px", "mm_per_px", "n_ticks", "ticks_px", "spread_pct", "angle_deg", ...}:
      period_px    tick spacing in source px along the ruler axis
      ticks_px     [[x, y], ...] where each tick crosses the drawn line
      spread_pct   std of the tick residuals from the linear fit, in % of the period
      angle_deg    direction of the ruler axis in the image (atan2(dy, dx), y down)
    """
    g = _gray(gray).astype(np.float32)
    p1 = np.asarray(p1, dtype=np.float64)
    p2 = np.asarray(p2, dtype=np.float64)
    L = float(np.hypot(*(p2 - p1)))
    if L < 20:
        raise CalibError("ruler line too short (draw it across at least ~5 ticks)")
    if not math.isfinite(pitch_mm) or pitch_mm <= 0:
        raise CalibError("pitch_mm must be finite and > 0")
    if not (0 < band_px <= max(g.shape)):
        raise CalibError("band_px must be positive and fit in the image")
    u = (p2 - p1) / L
    n = np.array([-u[1], u[0]])
    ds = 0.5
    hb = band_px / 2.0
    s, prof = _band(g, p1, u, n, L, band_px, ds, -hb, hb)
    N = len(prof)
    # detrend (quadratic) for the period search
    x = np.linspace(-1, 1, N)
    d = prof - np.polyval(np.polyfit(x, prof, 2), x)
    if d.std() < 1e-6:
        raise CalibError("no tick contrast along the line")
    # autocorrelation
    m = 1 << int(math.ceil(math.log2(2 * N)))
    F = np.fft.rfft(d, m)
    ac = np.fft.irfft(F * np.conj(F), m)[:N]
    ac = ac / ac[0]
    lag_min, lag_max = int(3.0 / ds), int(N / 3)
    if lag_max <= lag_min + 2:
        raise CalibError("ruler line too short for the tick spacing")
    seg = ac[lag_min:lag_max]
    peaks = [i for i in range(1, len(seg) - 1) if seg[i] >= seg[i - 1] and seg[i] > seg[i + 1] and seg[i] > 0]
    if not peaks:
        raise CalibError("no periodic ticks found along the line (check focus and that the line crosses the ticks)")
    best = max(seg[i] for i in peaks)
    i = next(i for i in peaks if seg[i] >= 0.5 * best)
    a_, b_, c_ = seg[i - 1], seg[i], seg[i + 1]
    den = a_ - 2 * b_ + c_
    lag = (i + lag_min + (0.5 * (a_ - c_) / den if den != 0 else 0.0)) * ds
    # fine DFT refinement around 1/lag
    win = np.hanning(N)
    fr = np.linspace(0.85 / lag, 1.15 / lag, 1201)
    # Avoid allocating a full 1201 x (2 * line length) complex matrix for a 4K frame.
    spec = np.empty_like(fr)
    for j in range(0, len(fr), 64):
        E = np.exp(-2j * np.pi * np.outer(fr[j:j + 64], s))
        spec[j:j + 64] = np.abs(E @ (d * win))
    j = int(np.argmax(spec))
    if 0 < j < len(fr) - 1:
        la, lb, lc = np.log(spec[j - 1:j + 2] + 1e-12)
        den = la - 2 * lb + lc
        f0 = fr[j] + (0.5 * (la - lc) / den if den != 0 else 0.0) * (fr[1] - fr[0])
    else:
        f0 = 1.0 / lag
    period = 1.0 / f0
    # polarity + phase from the folded profile
    hp = prof - gaussian_filter1d(prof, sigma=2.0 * period / ds, mode="nearest")
    nb = max(8, int(round(period / ds)))
    bins = ((s % period) / period * nb).astype(int) % nb
    tmpl = np.bincount(bins, weights=hp, minlength=nb) / np.maximum(np.bincount(bins, minlength=nb), 1)
    med = np.median(tmpl)
    k_ext = int(np.argmax(np.abs(tmpl - med)))
    sign = 1.0 if tmpl[k_ext] > med else -1.0
    sig = gaussian_filter1d(sign * hp, sigma=0.5 / ds)
    phase = (k_ext + 0.5) / nb * period
    # locate ticks, iterate the linear fit
    for _ in range(3):
        ks, ts, amps = _locate_ticks(sig, ds, period, phase, L)
        if len(ks) < 3:
            raise CalibError("fewer than 3 ticks located along the line")
        # real ticks vs noise where the line runs past the ruler: gate on the strong ticks, not the median
        keep = amps >= 0.4 * np.percentile(amps, 90)
        for _r in range(2):
            if keep.sum() < 3:
                raise CalibError("fewer than 3 consistent ticks along the line")
            A = np.c_[np.ones(keep.sum()), ks[keep]]
            coef, *_ = np.linalg.lstsq(A, ts[keep], rcond=None)
            r = ts - (coef[0] + coef[1] * ks)
            rk = r[keep]
            sd = 1.4826 * float(np.median(np.abs(rk - np.median(rk)))) if keep.sum() > 2 else 0.0   # robust sigma
            keep = keep & (np.abs(r) <= max(3 * sd, 0.02 * coef[1]))
        phase, period = float(coef[0]), float(coef[1])
    ks, ts = ks[keep], ts[keep]
    if len(ks) < 3:
        raise CalibError("fewer than 3 consistent ticks along the line")
    res = ts - (phase + period * ks)
    rms_px = float(np.sqrt(np.mean(res ** 2)))
    # tick tilt from the two half bands
    tilt = 0.0
    if band_px >= 4:
        sA, pA = _band(g, p1, u, n, L, band_px, ds, -hb, 0.0)
        sB, pB = _band(g, p1, u, n, L, band_px, ds, 0.0, hb)
        half = 0.35 * period / ds
        sigA = gaussian_filter1d(sign * (pA - gaussian_filter1d(pA, 2.0 * period / ds, mode="nearest")), 0.5 / ds)
        sigB = gaussian_filter1d(sign * (pB - gaussian_filter1d(pB, 2.0 * period / ds, mode="nearest")), 0.5 / ds)
        found = []
        for t in ts:
            ca, aa = _tick_centroid(sigA, t / ds, half)
            cb_, ab = _tick_centroid(sigB, t / ds, half)
            if ca is not None and cb_ is not None:
                found.append(((cb_ - ca) * ds, aa, ab))
        diffs = []
        if len(found) >= 3:
            fa = np.array(found)
            ok = (fa[:, 1] >= 0.4 * np.percentile(fa[:, 1], 90)) & (fa[:, 2] >= 0.4 * np.percentile(fa[:, 2], 90))
            # a tick seen in only one half (band over the tick ends) gives no tilt information
            ok &= (np.minimum(fa[:, 1], fa[:, 2]) >= 0.5 * np.maximum(fa[:, 1], fa[:, 2]))
            diffs = list(fa[ok, 0])
        if len(diffs) >= 3:
            dd = np.array(diffs)
            dd = dd[np.abs(dd - np.median(dd)) <= max(3 * dd.std(), 1e-9)]
            tilt = math.atan2(float(np.mean(dd)), hb)    # half-band centres are hb apart
    period_true = period * math.cos(tilt)
    rdir = u - math.tan(tilt) * n
    angle = math.degrees(math.atan2(rdir[1], rdir[0]))
    mmpp = float(pitch_mm) / period_true
    ticks = [[_f(p1[0] + t * u[0], 3), _f(p1[1] + t * u[1], 3)] for t in ts]
    return {
        "period_px": _f(period_true, 6),
        "period_along_line_px": _f(period, 6),
        "mm_per_px": _f(mmpp, 9),
        "pitch_mm": float(pitch_mm),
        "n_ticks": int(len(ks)),
        "ticks_px": ticks,
        "spread_pct": _f(rms_px / period * 100.0, 4),
        "rms_px": _f(rms_px, 4),
        "rms_um": _f(rms_px * mmpp * 1000.0, 4),
        "max_um": _f(float(np.abs(res).max()) * mmpp * 1000.0, 4),
        "tilt_deg": _f(math.degrees(tilt), 4),
        "angle_deg": _f(angle, 4),
        "line_angle_deg": _f(math.degrees(math.atan2(u[1], u[0])), 4),
        "polarity": "dark" if sign < 0 else "light",
    }


def combine_ruler(h, v=None):
    """Horizontal (+ optional vertical) ruler runs -> scale model with separate X/Y mm/px.

    Each run measures s(alpha) = |diag(sx, sy) . d(alpha)| = sqrt(sx^2 cos^2 + sy^2 sin^2) along its angle;
    two runs give sx, sy exactly (not just assigned by name).  Rotation makes the first run the plane X axis.
    Returns (model, warnings).  Disagreement > 0.5 % is reported but both values are kept.
    """
    warns = []
    m1, a1 = float(h["mm_per_px"]), math.radians(h.get("angle_deg", 0.0) or 0.0)
    if v is None:
        sx = sy = m1
        warns.append("single ruler run: assumed square pixels (mm_per_px_x = mm_per_px_y)")
    else:
        m2 = float(v["mm_per_px"])
        a2 = math.radians(v.get("angle_deg", 90.0) if v.get("angle_deg") is not None else 90.0)
        A = np.array([[math.cos(a1) ** 2, math.sin(a1) ** 2], [math.cos(a2) ** 2, math.sin(a2) ** 2]])
        sol = None
        if abs(np.linalg.det(A)) > 0.25:
            sol = np.linalg.solve(A, [m1 * m1, m2 * m2])
        if sol is None or (sol <= 0).any():
            sx = sy = (m1 + m2) / 2
            warns.append("ruler runs are not near-perpendicular / near the image axes: used the mean mm/px for X and Y")
        else:
            sx, sy = float(math.sqrt(sol[0])), float(math.sqrt(sol[1]))
        dang = abs(((math.degrees(a2 - a1)) + 90) % 180 - 90)
        if abs(dang - 90) > 2:
            warns.append(f"ruler runs are {dang:.1f} deg apart, not 90 deg: check the ruler placement")
        diff = abs(sx - sy) / ((sx + sy) / 2) * 100
        if diff > 0.5:
            warns.append(f"X and Y scales differ by {diff:.2f} % (kept both: non-square pixels, or a misread run?)")
    for name, r in (("horizontal", h), ("vertical", v)):
        if r is not None and (r.get("spread_pct") or 0) > 5:
            warns.append(f"{name} run: tick spread {r['spread_pct']:.1f} % of the period (focus / wrong pitch?)")
    th = -math.degrees(math.atan2(sy * math.sin(a1), sx * math.cos(a1)))
    th = (th + 90) % 180 - 90
    return {"kind": "scale", "mm_per_px_x": float(sx), "mm_per_px_y": float(sy), "rotation_deg": float(th)}, warns


# ------------------------------------------------------------------------------------------ two point
def two_point(p1, p2, length_mm, repeats=()):
    """mm/px from a known length picked once or several times.

    repeats: extra picks as (p1, p2) or (p1, p2, length_mm).  Returns mean mm/px +- sample std (spread).
    """
    picks = [(p1, p2, length_mm)] + [tuple(r) if len(r) == 3 else (r[0], r[1], length_mm) for r in repeats]
    vals, lens = [], []
    for a, b, Lmm in picks:
        Lpx = float(np.hypot(*(np.asarray(b, float) - np.asarray(a, float))))
        if not (math.isfinite(Lpx) and math.isfinite(Lmm) and Lpx > 0 and Lmm > 0):
            raise CalibError("two-point pick requires positive finite lengths")
        scale = Lmm / Lpx
        if not (scale > 0 and math.isfinite(scale) and math.isfinite(1 / scale)):
            raise CalibError("two-point scale is out of range")
        vals.append(scale)
        lens.append(Lpx)
    v = np.array(vals)
    mean = float(v.mean())
    sd = float(v.std(ddof=1)) if len(v) > 1 else 0.0
    return {
        "mm_per_px": mean, "spread_mm_per_px": sd, "spread_pct": sd / mean * 100.0, "n": len(v),
        "values": [float(x) for x in v], "length_px_mean": float(np.mean(lens)), "length_mm": float(length_mm),
        "model": {"kind": "scale", "mm_per_px_x": mean, "mm_per_px_y": mean, "rotation_deg": 0.0},
    }


def edge_snap(gray, p, direction, search_px=8.0, min_contrast=8.0):
    """Move ``p`` to the nearest strong edge along ``direction`` (2-vector or angle in degrees), sub-pixel.

    Samples +-search_px along the direction (bilinear, 3 px wide), takes |gradient|, keeps local maxima
    >= 50 % of the strongest and picks the one nearest ``p``; parabolic peak refinement.  Returns [x, y]
    (unchanged when the strongest step is below ``min_contrast`` grey levels).
    """
    g = _gray(gray).astype(np.float32)
    if np.isscalar(direction):
        a = math.radians(float(direction))
        d = np.array([math.cos(a), math.sin(a)])
    else:
        d = np.asarray(direction, dtype=np.float64)
        d = d / max(float(np.hypot(*d)), 1e-12)
    n = np.array([-d[1], d[0]])
    p = np.asarray(p, dtype=np.float64)
    ds = 0.25
    s = np.arange(-search_px, search_px + 1e-9, ds)
    t = np.array([-1.0, 0.0, 1.0])
    S, T = np.meshgrid(s, t)
    mx = (p[0] + S * d[0] + T * n[0]).astype(np.float32)
    my = (p[1] + S * d[1] + T * n[1]).astype(np.float32)
    prof = cv2.remap(g, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE).mean(0).astype(np.float64)
    prof = gaussian_filter1d(prof, 0.5 / ds)
    gr = np.abs(np.gradient(prof, ds))
    if gr.max() * 1.0 < min_contrast / 2.0:      # roughly: a step of min_contrast over ~2 px
        return [float(p[0]), float(p[1])]
    cand = [i for i in range(1, len(gr) - 1) if gr[i] >= gr[i - 1] and gr[i] > gr[i + 1] and gr[i] >= 0.5 * gr.max()]
    if not cand:
        return [float(p[0]), float(p[1])]
    i = min(cand, key=lambda i: abs(s[i]))
    a_, b_, c_ = gr[i - 1], gr[i], gr[i + 1]
    den = a_ - 2 * b_ + c_
    off = s[i] + (0.5 * (a_ - c_) / den if den != 0 else 0.0) * ds
    q = p + off * d
    return [float(q[0]), float(q[1])]


# ------------------------------------------------------------------------------------------ checks / records
def check(cal, measured_mm, true_mm, tol_pct=1.0):
    """Verify against a known reference.  error_pct = (measured - true) / true * 100."""
    if not (math.isfinite(true_mm) and true_mm > 0 and math.isfinite(measured_mm) and measured_mm > 0):
        raise CalibError("true and measured lengths must be positive and finite")
    if not math.isfinite(tol_pct) or tol_pct < 0:
        raise CalibError("tolerance must be non-negative and finite")
    err = (float(measured_mm) - float(true_mm)) / float(true_mm) * 100.0
    return {"pass": bool(abs(err) <= tol_pct), "error_pct": float(err), "measured_mm": float(measured_mm),
            "true_mm": float(true_mm), "tol_pct": float(tol_pct),
            "correction_factor": float(true_mm) / float(measured_mm),
            "calibration_id": cal.get("id") if isinstance(cal, dict) else None}


def _aspect(w, h):
    g = math.gcd(int(w), int(h)) or 1
    return f"{int(w) // g}:{int(h) // g}"


def compatible(cal, camera, w, h):
    """(ok, reason): a calibration is only usable on the same camera at the same source resolution."""
    if cal is None:
        return False, "no calibration"
    cc = (cal.get("camera") or "").strip()
    if cc and camera is not None and cc != str(camera).strip():
        return False, f"calibration is for camera '{cc}', this frame is from '{camera}'"
    cw, ch = cal.get("w"), cal.get("h")
    if not cw or not ch:
        return False, "calibration has no frame size"
    if int(cw) * int(h) != int(ch) * int(w):
        return False, (f"aspect ratio differs ({_aspect(cw, ch)} calibrated vs {_aspect(w, h)} now): the sensor "
                       "crop changed, recalibrate")
    if (int(cw), int(ch)) != (int(w), int(h)):
        return False, (f"resolution differs ({cw}x{ch} calibrated vs {w}x{h} now): source pixels have a different "
                       "size, recalibrate at this resolution")
    return True, "ok"


def recompute(measurements, cal):
    """Recompute stored measurements with (a corrected) calibration.

    Each measurement: {"kind", "points_px": [[x, y], ...], "calibration_id", ...}.  Points may instead be
    "points" with "units": "norm" (0..1, as server/overlays.py stores them) -> scaled by cal w/h.
    Returns new dicts: "values" = measure(...), "calibration_id" = cal id, "previous_values" and
    "previous_calibration_id" keep the old ones.  A measurement whose stored frame (w, h) is incompatible
    gets "error" instead of new values.
    """
    out = []
    for m in measurements:
        r = copy.deepcopy(m)
        if "points_px" in m:
            pts = m["points_px"]
        elif m.get("units") == "norm":
            pts = [[u * cal["w"], v * cal["h"]] for u, v in m["points"]]
        else:
            pts = m.get("points")
        if m.get("w") and m.get("h"):
            ok, why = compatible(cal, m.get("camera"), m["w"], m["h"])
            if not ok:
                r["error"] = why
                out.append(r)
                continue
        r.pop("error", None)
        r["previous_values"] = r.get("values")
        r["previous_calibration_id"] = m.get("calibration_id")
        r["values"] = measure(cal, m["kind"], pts)
        r["calibration_id"] = cal.get("id")
        r["recomputed"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        out.append(r)
    return out


def rectify(img, cal, mm_per_out_px, bounds_mm, max_side=8000):
    """Top-down view of the plane: output pixel (j, i) shows mm (x0 + j*m, y0 + i*m), bounds = [x0, y0, x1, y1].

    Uses cv2.warpPerspective (cv2.remap when the calibration has lens distortion).
    """
    model, dist = _split(cal)
    x0, y0, x1, y1 = map(float, bounds_mm)
    m = float(mm_per_out_px)
    if m <= 0 or x1 <= x0 or y1 <= y0:
        raise CalibError("bad rectify bounds / resolution")
    W, H = int(math.ceil((x1 - x0) / m)) + 1, int(math.ceil((y1 - y0) / m)) + 1
    if max(W, H) > max_side:
        raise CalibError(f"rectified image would be {W}x{H} px; raise mm_per_out_px")
    out_from_mm = np.array([[1 / m, 0, -x0 / m], [0, 1 / m, -y0 / m], [0, 0, 1]])
    T = out_from_mm @ model_matrix(model)         # undistorted src px -> output px
    if not dist or (not dist.get("k1") and not dist.get("k2")):
        return cv2.warpPerspective(img, T, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
    jj, ii = np.meshgrid(np.arange(W, dtype=np.float64), np.arange(H, dtype=np.float64))
    src = _apply_h(np.linalg.inv(T), np.c_[jj.ravel(), ii.ravel()])
    src = distort_points(dist, src)
    mx = src[:, 0].reshape(H, W).astype(np.float32)
    my = src[:, 1].reshape(H, W).astype(np.float32)
    return cv2.remap(img, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)


def make_record(model, w, h, method, target, rms_um=None, max_um=None, n_points=None, distortion=None,
                residuals=None, camera=None, author=None, notes="", with_id=True, **extra):
    """Assemble a calibration record (JSON-serializable).  with_id=False leaves "id" None for the store."""
    rec = {
        "id": ("cal_" + secrets.token_hex(4)) if with_id else None,
        "camera": camera, "w": int(w), "h": int(h), "method": method,
        "model": model, "distortion": distortion, "target": target,
        "rms_um": _f(rms_um, 4), "max_um": _f(max_um, 4), "n_points": n_points,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "author": author, "notes": notes,
        "residuals": residuals,
    }
    rec.update(extra)
    return rec


def record_from_ruler(hrun, vrun, w, h, **kw):
    """Record from one or two detect_ruler results (combine_ruler); warnings go into "warnings"."""
    model, warns = combine_ruler(hrun, vrun)
    runs = [r for r in (hrun, vrun) if r is not None]
    rms = math.sqrt(sum((r.get("rms_um") or 0) ** 2 for r in runs) / len(runs))
    return make_record(model, w, h, "ruler", {"kind": "ruler", "pitch_mm": float(hrun["pitch_mm"])},
                       rms_um=rms, max_um=max(r.get("max_um") or 0 for r in runs),
                       n_points=sum(r["n_ticks"] for r in runs), warnings=warns, **kw)


def record_from_two_point(tp, w, h, preset=None, **kw):
    """Record from a two_point() result.  rms_um = pick spread x length; presets are flagged rough."""
    rough = preset is not None and preset in PRESETS
    target = {"kind": "preset" if preset else "two_point", "length_mm": tp["length_mm"], "rough": rough}
    if preset:
        target["preset"] = preset
    rms_um = tp["spread_mm_per_px"] * tp["length_px_mean"] * 1000.0
    return make_record(tp["model"], w, h, "two_point", target, rms_um=rms_um, max_um=None, n_points=tp["n"], **kw)
