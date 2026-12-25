"""Round-2 features: instrument backends (direct driver or app bridge), settings, chart markers and
annotations, chart view/export, microscope overlays + calibrations, frame grabs, agent pointing.

Handlers reach the live Bench object through request.app["bench"].
"""
import asyncio
import base64
import re
import urllib.request
import csv
import io
import json
import os
import secrets
import time
from datetime import datetime

from aiohttp import web

import overlays as ovl
from instruments import DPS, O2C23T
from session import iso

STATE_DIR = ovl.STORE_DIR
SETTINGS_PATH = os.path.join(STATE_DIR, "settings.json")
DEFAULT_SETTINGS = {
    "dps": {"backend": "direct", "auto_connect": False, "panel_free": True},
    "o2": {"backend": "direct", "auto_connect": False},
    "follow_agent": False,
    "composite": {
        "current": {"main": "scope", "pips": [{"src": "cam", "corner": "br", "w": 0.3, "opacity": 1.0}, {"src": "dps", "corner": "tr", "w": 0.24, "opacity": 0.92}], "label": ""},
        "presets": {
            "Scope + microscope PiP + DPS": {"main": "scope", "pips": [{"src": "cam", "corner": "br", "w": 0.3, "opacity": 1.0}, {"src": "dps", "corner": "tr", "w": 0.24, "opacity": 0.92}]},
            "Microscope + DPS": {"main": "cam", "pips": [{"src": "dps", "corner": "tr", "w": 0.26, "opacity": 0.9}]},
            "DPS + DMM + microscope": {"main": "dps", "pips": [{"src": "dmm", "corner": "tr", "w": 0.24, "opacity": 0.92}, {"src": "cam", "corner": "br", "w": 0.28, "opacity": 1.0}]},
        },
        "default": "Scope + microscope PiP + DPS",
    },
}
APP_NAMES = {"dps": "DPS-150 Control (CLI)", "o2": "Open2C23T-Oscilloscope (CLI)"}


def jerr(status, error, message, **extra):
    return web.json_response({"ok": False, "error": error, "message": message, **extra}, status=status)


async def body(request):
    if request.content_length:
        try:
            return await request.json()
        except Exception:  # noqa: BLE001
            raise web.HTTPBadRequest(text=json.dumps({"ok": False, "error": "bad_json", "message": "body is not JSON"}),
                                     content_type="application/json")
    return {}


def author_of(request, b):
    if request.headers.get("X-Bench-UI") == "1":
        import config
        return config.USER_NAME
    return ((b.get("author") or request.headers.get("X-Author") or "agent").strip().lower()[:24]) or "agent"


def src_of(request, b):
    a = author_of(request, b)
    return "ui" if request.headers.get("X-Bench-UI") == "1" else f"api:{a}"


# ====================================================================== settings
def load_settings():
    s = json.loads(json.dumps(DEFAULT_SETTINGS))
    if os.path.isfile(SETTINGS_PATH):
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                d = json.load(f)
            for k in ("dps", "o2"):
                s[k].update(d.get(k) or {})
            s["follow_agent"] = bool(d.get("follow_agent", False))
            if isinstance(d.get("projects"), dict):
                s["projects"] = d["projects"]
            if d.get("oauth_client_id"):
                s["oauth_client_id"] = d["oauth_client_id"]
            if isinstance(d.get("composite"), dict):
                s["composite"].update(d["composite"])
        except Exception:  # noqa: BLE001
            pass
    return s


def save_settings(s):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = SETTINGS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=2)
    os.replace(tmp, SETTINGS_PATH)


# ====================================================================== backends
class Bridge:
    """The original app's control socket (fallback mode). The app owns the port."""

    def __init__(self, kind):
        self.kind = kind
        self.client = DPS() if kind == "dps" else O2C23T()

    async def connect(self, port=None):
        return {"ok": True, "message": f"bridge mode: {APP_NAMES[self.kind]} owns the port; connect it in the app"}

    async def release(self):
        return {"ok": True, "message": "bridge mode: nothing to release (the app owns the port)"}

    def info(self):
        return {"mode": "bridge", "app": APP_NAMES[self.kind]}

    async def set_panel_free(self, on):
        return {"ok": False, "error": "unsupported", "message": "panel-free mode is a direct-driver setting"}

    async def call(self, req):
        return await self.client.call(req)


def make_backend(kind, settings, on_event):
    mode = settings[kind]["backend"]
    if mode == "bridge":
        return Bridge(kind), None
    try:
        if kind == "dps":
            from drivers.dps150 import DPS150Direct
            return DPS150Direct(panel_free=settings["dps"].get("panel_free", True), on_event=on_event), None
        from drivers.o2c23t import O2C23TDirect
        return O2C23TDirect(on_event=on_event), None
    except Exception as e:  # noqa: BLE001  (driver missing or broken: fall back, say so)
        return Bridge(kind), f"direct driver unavailable ({type(e).__name__}: {e}); using the app bridge"


class Facade:
    """What app.py calls (status/set/on/off/scope/mode/call) on top of whichever backend is active."""

    def __init__(self, kind):
        self.kind = kind
        self.backend = None

    async def call(self, req, timeout=None):
        try:
            return await asyncio.wait_for(self.backend.call(req), timeout or 20)
        except asyncio.TimeoutError:
            return {"ok": False, "error": "timeout", "message": "no reply within the timeout"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": "driver_error", "message": f"{type(e).__name__}: {e}"}

    async def status(self):
        return await self.call({"cmd": "status"}, 6)

    async def set(self, v=None, i=None):
        req = {"cmd": "set"}
        if v is not None:
            req["v"] = float(v)
        if i is not None:
            req["i"] = float(i)
        return await self.call(req)

    async def on(self):
        return await self.call({"cmd": "on"})

    async def off(self):
        return await self.call({"cmd": "off"}, 10)

    async def scope(self, csv=None, png=None):
        req = {"cmd": "scope"}
        if csv:
            req["csv"] = csv
        if png:
            req["png"] = png
        return await self.call(req, 15)

    async def mode(self, m):
        return await self.call({"cmd": "mode", "mode": m}, 20)


def link_info(bench, kind):
    f = bench.dps if kind == "dps" else bench.o2
    info = {}
    try:
        info = dict(f.backend.info())
    except Exception:  # noqa: BLE001
        pass
    info.update(bench.link[kind])
    info["settings"] = bench.settings[kind]
    return info


async def apply_backend(bench, kind):
    old = (bench.dps if kind == "dps" else bench.o2).backend
    if old is not None:
        try:
            await old.release()
        except Exception:  # noqa: BLE001
            pass
    be, warn = make_backend(kind, bench.settings, lambda ev, k=kind: bench.driver_event(k, ev))
    (bench.dps if kind == "dps" else bench.o2).backend = be
    bench.link[kind] = {"last_error": warn, "held_by": None, "released": False, "connecting": False}


async def connect_backend(bench, kind, port=None, source="ui"):
    f = bench.dps if kind == "dps" else bench.o2
    bench.link[kind]["connecting"] = True
    try:
        r = await asyncio.wait_for(f.backend.connect(port), 15)
    except Exception as e:  # noqa: BLE001
        r = {"ok": False, "error": "connect_failed", "message": f"{type(e).__name__}: {e}"}
    bench.link[kind]["connecting"] = False
    bench.link[kind]["released"] = False
    hb = r.get("held_by")
    if isinstance(hb, dict):
        hb = f"{hb.get('name') or 'another process'} (pid {hb.get('pid')})"
    bench.link[kind]["held_by"] = hb
    bench.link[kind]["last_error"] = None if r.get("ok") else f"{r.get('error')}: {r.get('message')}"
    name = "DPS-150" if kind == "dps" else "2C23T"
    bench.event(f"{kind}_link", source, text=(f"{name} connected ({r.get('port') or link_info(bench, kind).get('port')})"
                                               if r.get("ok") else f"{name} connect refused: {r.get('error')}: {r.get('message')}"))
    bench.broadcast_state()
    return r


async def auto_connect_loop(bench):
    while True:
        await asyncio.sleep(5)
        for kind in ("dps", "o2"):
            st = bench.settings[kind]
            lk = bench.link[kind]
            if st["backend"] != "direct" or not st.get("auto_connect") or lk.get("released") or lk.get("connecting"):
                continue
            if bench.state[kind].get("connected"):
                continue
            await connect_backend(bench, kind, source="server")


async def api_link(request):
    bench = request.app["bench"]
    kind = request.match_info["kind"]
    action = request.match_info["action"]
    if kind not in ("dps", "o2"):
        raise web.HTTPNotFound()
    b = await body(request)
    src = src_of(request, b)
    f = bench.dps if kind == "dps" else bench.o2
    if action == "connect":
        return web.json_response(await connect_backend(bench, kind, b.get("port"), src))
    if action == "release":
        if kind == "o2":
            bench.o2_control = False
        r = await f.backend.release()
        bench.link[kind].update(released=True, held_by=None)
        bench.event(f"{kind}_link", src, text=f"{'DPS-150' if kind == 'dps' else '2C23T'} port released"
                    + (" (output left as it is)" if kind == "dps" else ""))
        bench.broadcast_state()
        return web.json_response(r)
    if action == "settings":
        st = bench.settings[kind]
        changed = []
        if "backend" in b:
            if b["backend"] not in ("direct", "bridge"):
                return jerr(400, "bad_backend", "backend must be direct or bridge")
            if b["backend"] != st["backend"]:
                st["backend"] = b["backend"]
                changed.append("backend")
        if "auto_connect" in b:
            st["auto_connect"] = bool(b["auto_connect"])
        if "panel_free" in b and kind == "dps":
            st["panel_free"] = bool(b["panel_free"])
            await f.backend.set_panel_free(st["panel_free"])
        save_settings(bench.settings)
        if changed:
            await apply_backend(bench, kind)
        bench.event(f"{kind}_link", src, text=f"settings: {json.dumps(st)}")
        bench.broadcast_state()
        return web.json_response({"ok": True, "settings": st, "link": link_info(bench, kind)})
    raise web.HTTPNotFound()


# ====================================================================== chart markers / annotations / view / export
CHARTS = ("dps", "dmm", "scope")


def _nearest(hist, t):
    best = None
    for row in hist:
        if best is None or abs(row[0] - t) < abs(best[0] - t):
            best = row
    return best


def marker_values(bench, chart, t):
    if chart == "dps":
        row = _nearest(bench.hist_dps, t)
        return ({"t": row[0], "vout": row[1], "iout": row[2], "pout": row[3]} if row else {})
    if chart == "dmm":
        row = _nearest(bench.hist_dmm, t)
        return ({"t": row[0], "value": row[1], "unit": row[2], "function": row[3]} if row else {})
    sc = bench.state.get("scope") or {}
    out = {"t": t}
    for ch, c in (sc.get("channels") or {}).items():
        if c and c.get("t"):
            k = min(range(len(c["t"])), key=lambda j: abs(c["t"][j] - t))
            out[f"{ch}_v"] = c["v"][k]
    return out


def marker_text(m):
    v = m["values"]
    if m["chart"] == "dps":
        s = f"Vout {v.get('vout')} V, Iout {v.get('iout')} A"
    elif m["chart"] == "dmm":
        s = f"{v.get('function')} {v.get('value')} {v.get('unit')}"
    else:
        s = f"t {m['t'] * 1e3:.4g} ms " + ", ".join(f"{k[:3].upper()} {v[k]:.4g} V" for k in v if k.endswith("_v"))
    when = datetime.fromtimestamp(m["t"]).strftime("%H:%M:%S.%f")[:-3] if m["chart"] != "scope" else ""
    return f"{m['chart'].upper()} marker {m['name']} {when} {s}" + (f" — {m['label']}" if m.get("label") else "")


def delta(a, b):
    if a["chart"] != b["chart"]:
        raise ValueError("markers are on different charts")
    dt = b["t"] - a["t"]
    out = {"dt_s": dt}
    va, vb = a["values"], b["values"]
    for k in ("vout", "iout", "pout", "value", "ch1_v", "ch2_v"):
        if isinstance(va.get(k), (int, float)) and isinstance(vb.get(k), (int, float)):
            out[f"d_{k}"] = vb[k] - va[k]
    if a["chart"] == "scope" and dt:
        out["freq_hz"] = 1.0 / abs(dt)
    return out


def persist_markers(bench):
    if bench.session:
        with open(bench.session.path("markers.json"), "w", encoding="utf-8") as f:
            json.dump({"markers": bench.markers, "annotations": bench.annotations, "levels": bench.levels}, f, indent=1)


async def api_chart_marker(request):
    bench = request.app["bench"]
    b = await body(request)
    chart = b.get("chart")
    if chart not in CHARTS:
        return jerr(400, "bad_chart", "chart must be dps, dmm or scope")
    if chart == "scope" and b.get("t") is None:
        return jerr(400, "need_t", "scope markers need t (seconds within the frame)")
    t = float(b["t"]) if b.get("t") is not None else time.time()
    src = src_of(request, b)
    bench.ensure_session(src, "chart marker")
    n = sum(1 for m in bench.markers if m["chart"] == chart) + 1
    m = {"id": "mk_" + secrets.token_hex(3), "name": f"{chart[0].upper()}{n}", "chart": chart, "t": t,
         "values": marker_values(bench, chart, t), "label": (b.get("label") or "")[:120] or None,
         "author": author_of(request, b), "created": time.time()}
    meas = None
    if chart == "scope":
        import scopemeas
        meas = (bench.state.get("scope") or {}).get("measure")
        m["measure"] = meas
    bench.markers.append(m)
    persist_markers(bench)
    bench.event("chart_marker", src, text=marker_text(m) + (f" | {scopemeas.text(meas)}" if meas else ""), data=m)
    if meas and bench.session:
        bench.write_scope_meas(meas, f"marker {m['name']}", m.get("label") or "")

    bench.broadcast({"type": "chart_marks", **chart_marks(bench)})
    return web.json_response({"ok": True, "marker": m})


def chart_marks(bench):
    return {"markers": bench.markers, "annotations": bench.annotations, "levels": bench.levels}


async def api_chart_marks(request):
    return web.json_response({"ok": True, **chart_marks(request.app["bench"])})


async def api_chart_marker_delete(request):
    bench = request.app["bench"]
    mid = request.match_info["id"]
    for coll in (bench.markers, bench.annotations, bench.levels):
        for x in list(coll):
            if x["id"] == mid:
                coll.remove(x)
                persist_markers(bench)
                bench.event("chart_marker", src_of(request, {}), text=f"removed {x.get('name') or x['id']}")
                bench.broadcast({"type": "chart_marks", **chart_marks(bench)})
                return web.json_response({"ok": True})
    return jerr(404, "not_found", f"no marker {mid}")


async def api_chart_delta(request):
    bench = request.app["bench"]
    ids = [request.query.get("a"), request.query.get("b")]
    ms = [next((m for m in bench.markers if m["id"] == i or m["name"] == i), None) for i in ids]
    if not all(ms):
        return jerr(404, "not_found", "both markers (a, b) must exist (id or name)")
    try:
        return web.json_response({"ok": True, "a": ms[0]["name"], "b": ms[1]["name"], **delta(ms[0], ms[1])})
    except ValueError as e:
        return jerr(409, "different_charts", str(e))


async def api_chart_annotate(request):
    bench = request.app["bench"]
    b = await body(request)
    chart = b.get("chart")
    if chart not in CHARTS:
        return jerr(400, "bad_chart", "chart must be dps, dmm or scope")
    try:
        t0, t1 = float(b["t0"]), float(b["t1"])
    except (KeyError, TypeError, ValueError):
        return jerr(400, "bad_range", "t0 and t1 are required numbers (epoch s; scope: s within the frame)")
    if t1 < t0:
        t0, t1 = t1, t0
    src = src_of(request, b)
    bench.ensure_session(src, "chart annotation")
    a = {"id": "an_" + secrets.token_hex(3), "chart": chart, "t0": t0, "t1": t1,
         "label": (b.get("label") or "")[:120] or None, "author": author_of(request, b), "color": b.get("color") or "amber"}
    bench.annotations.append(a)
    persist_markers(bench)
    bench.event("chart_marker", src, text=f"{chart.upper()} range {a['label'] or ''} ({t1 - t0:.3g} s)", data=a)
    bench.broadcast({"type": "chart_marks", **chart_marks(bench)})
    return web.json_response({"ok": True, "annotation": a})


async def api_chart_level(request):
    """Horizontal cursor line at a level (a value on one trace)."""
    bench = request.app["bench"]
    b = await body(request)
    chart = b.get("chart")
    if chart not in CHARTS:
        return jerr(400, "bad_chart", "chart must be dps, dmm or scope")
    try:
        y = float(b["y"])
    except (KeyError, TypeError, ValueError):
        return jerr(400, "bad_level", "y is required")
    lv = {"id": "lv_" + secrets.token_hex(3), "chart": chart, "y": y, "scale": b.get("scale") or "y",
          "label": (b.get("label") or "")[:80] or None, "author": author_of(request, b)}
    bench.levels.append(lv)
    persist_markers(bench)
    bench.event("chart_marker", src_of(request, b), text=f"{chart.upper()} level {y:g} {lv['scale']}" + (f" — {lv['label']}" if lv["label"] else ""), data=lv)
    bench.broadcast({"type": "chart_marks", **chart_marks(bench)})
    return web.json_response({"ok": True, "level": lv})


async def api_chart_view(request):
    """Change a chart's view in the open windows (window, Y range, hold). Applied by the UI."""
    bench = request.app["bench"]
    b = await body(request)
    if b.get("chart") not in CHARTS:
        return jerr(400, "bad_chart", "chart must be dps, dmm or scope")
    view = {k: b[k] for k in ("chart", "window", "y", "trace", "hold", "reset", "xrange", "yrange", "ch", "auto") if k in b}
    for k in ("xrange", "yrange"):
        if k in view:
            try:
                a, z = (float(x) for x in view[k])
                assert z > a
                view[k] = [a, z]
            except Exception:  # noqa: BLE001
                return jerr(400, "bad_range", f"{k} must be [low, high] with high > low")
    if "window" in view and view["window"] not in ("10s", "1m", "5m", "15m", "session"):
        return jerr(400, "bad_window", "window must be 10s, 1m, 5m, 15m or session")
    bench.broadcast({"type": "chart_view", "view": view})
    return web.json_response({"ok": True, "view": view})


def _history_rows(bench, chart, t0, t1):
    rows = []
    if bench.session:
        p = bench.session.path(f"{chart}.csv")
        if os.path.isfile(p):
            with open(p, newline="", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    try:
                        ts = datetime.fromisoformat(r["t_iso"]).timestamp()
                    except Exception:  # noqa: BLE001
                        continue
                    if t0 <= ts <= t1:
                        rows.append((ts, r))
    if not rows:
        hist = bench.hist_dps if chart == "dps" else bench.hist_dmm
        for h in hist:
            if t0 <= h[0] <= t1:
                rows.append((h[0], {"vout": h[1], "iout": h[2], "pout": h[3]} if chart == "dps"
                             else {"value": h[1], "unit": h[2], "function": h[3]}))
    return rows


async def api_history(request):
    bench = request.app["bench"]
    chart = request.query.get("chart")
    if chart not in ("dps", "dmm"):
        return jerr(400, "bad_chart", "chart must be dps or dmm")
    t0 = float(request.query.get("t0") or 0)
    t1 = float(request.query.get("t1") or time.time() + 1)
    rows = _history_rows(bench, chart, t0, t1)
    step = max(1, len(rows) // 4000)
    if chart == "dps":
        out = [[ts, _f(r.get("vout")), _f(r.get("iout")), _f(r.get("pout"))] for ts, r in rows[::step]]
    else:
        out = [[ts, _f(r.get("value")), r.get("unit"), r.get("function")] for ts, r in rows[::step]]
    return web.json_response({"ok": True, "chart": chart, "rows": out})


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def export_chart(bench, chart, t0, t1, label=None):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    s = bench.session
    os.makedirs(s.path("charts"), exist_ok=True)
    stem = datetime.now().strftime(f"{chart}_%H%M%S")
    csv_p, png_p = s.path("charts", stem + ".csv"), s.path("charts", stem + ".png")
    fig, ax = plt.subplots(figsize=(10, 3.6), dpi=130)
    if chart == "scope":
        sc = bench.state.get("scope") or {}
        chans = sc.get("channels") or {}
        with open(csv_p, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["t_s", "ch1_v", "ch2_v"])
            c1, c2 = chans.get("ch1") or {}, chans.get("ch2") or {}
            n = max(len(c1.get("t") or []), len(c2.get("t") or []))
            for k in range(n):
                t = (c1.get("t") or c2.get("t"))[k]
                if t0 <= t <= t1:
                    w.writerow([t, (c1.get("v") or [None] * n)[k] if k < len(c1.get("v") or []) else None,
                                (c2.get("v") or [None] * n)[k] if k < len(c2.get("v") or []) else None])
        for name, c, col in (("CH1", chans.get("ch1"), "#c9a400"), ("CH2", chans.get("ch2"), "#1f8fa6")):
            if c and c.get("t"):
                pts = [(t, v) for t, v in zip(c["t"], c["v"]) if t0 <= t <= t1]
                ax.plot([p[0] * 1e3 for p in pts], [p[1] for p in pts], color=col, lw=1.2, label=name)
        ax.set_xlabel("ms")
        marks = [m for m in bench.markers if m["chart"] == "scope" and t0 <= m["t"] <= t1]
        for m in marks:
            ax.axvline(m["t"] * 1e3, color="#d04060", lw=1, ls="--")
            ax.text(m["t"] * 1e3, ax.get_ylim()[1], m["name"], color="#d04060", fontsize=8, va="bottom")
    else:
        rows = _history_rows(bench, chart, t0, t1)
        with open(csv_p, "w", newline="") as f:
            w = csv.writer(f)
            if chart == "dps":
                w.writerow(["t_iso", "vout", "iout", "pout"])
                for ts, r in rows:
                    w.writerow([iso(ts), r.get("vout"), r.get("iout"), r.get("pout")])
            else:
                w.writerow(["t_iso", "value", "unit", "function"])
                for ts, r in rows:
                    w.writerow([iso(ts), r.get("value"), r.get("unit"), r.get("function")])
        xs = [datetime.fromtimestamp(ts) for ts, _ in rows]
        if chart == "dps":
            ax.plot(xs, [_f(r.get("vout")) for _, r in rows], color="#c7831a", lw=1.3, label="Vout V")
            ax2 = ax.twinx()
            ax2.plot(xs, [_f(r.get("iout")) for _, r in rows], color="#1f8fa6", lw=1.3, label="Iout A")
            ax2.set_ylabel("A")
        else:
            ax.plot(xs, [_f(r.get("value")) for _, r in rows], color="#2f9e55", lw=1.3, label="DMM")
        for m in bench.markers:
            if m["chart"] == chart and t0 <= m["t"] <= t1:
                ax.axvline(datetime.fromtimestamp(m["t"]), color="#d04060", lw=1, ls="--")
                ax.text(datetime.fromtimestamp(m["t"]), ax.get_ylim()[1], m["name"], color="#d04060", fontsize=8, va="bottom")
        for a in bench.annotations:
            if a["chart"] == chart and a["t1"] >= t0 and a["t0"] <= t1:
                ax.axvspan(datetime.fromtimestamp(max(a["t0"], t0)), datetime.fromtimestamp(min(a["t1"], t1)), color="#f2b84b", alpha=0.18)
    for lv in bench.levels:
        if lv["chart"] == chart:
            ax.axhline(lv["y"], color="#7a5cc7", lw=0.9, ls=":")
    ax.grid(True, color="#e1e4e8", lw=0.6)
    ax.legend(loc="upper left", fontsize=8, frameon=False)
    ax.set_title(f"{chart.upper()} {label or ''}".strip(), loc="left", fontsize=10)
    fig.tight_layout()
    fig.savefig(png_p)
    plt.close(fig)
    return csv_p, png_p


async def api_chart_export(request):
    bench = request.app["bench"]
    b = await body(request)
    chart = b.get("chart")
    if chart not in CHARTS:
        return jerr(400, "bad_chart", "chart must be dps, dmm or scope")
    src = src_of(request, b)
    bench.ensure_session(src, "chart export")
    now = time.time()
    win = {"10s": 10, "1m": 60, "5m": 300, "15m": 900}.get(b.get("window"))
    if chart == "scope":
        t0, t1 = float(b.get("t0", -1e9)), float(b.get("t1", 1e9))
    elif b.get("window") == "session":
        t0, t1 = bench.session.started, now
    else:
        t0 = float(b["t0"]) if b.get("t0") is not None else now - (win or 120)
        t1 = float(b["t1"]) if b.get("t1") is not None else now
    csv_p, png_p = await asyncio.get_running_loop().run_in_executor(None, export_chart, bench, chart, t0, t1, b.get("label"))
    ev = bench.event("chart_export", src, text=f"{chart.upper()} chart → {os.path.basename(png_p)} + .csv",
                     data={"chart": chart, "png": png_p, "csv": csv_p, "t0": t0, "t1": t1})
    return web.json_response({"ok": True, "png": png_p, "csv": csv_p, "event": ev})


# ====================================================================== microscope overlays
def measure_item(o, frame, cal):
    """Overlay + its live measurement: measure (dict, with uncertainty_mm), measure_text (unchanged format),
    uncertainty {mm|deg, text} and measure_text_u ("5.000 mm ± 4.1 µm"). cal None -> px only."""
    o2 = dict(o)
    why = ovl.foreign_frame(o.get("frame"), frame)
    if why:              # drawn on another camera / sensor crop: its points do not cover the same plane -> px only
        cal = None
    o2["measure_warning"] = why
    m = ovl.measure(o["kind"], o["points"], frame.get("w"), frame.get("h"), cal)
    o2["measure"] = m
    o2["measure_text"] = ovl.fmt_measure(m) if m else None
    u = ovl.fmt_unc(m) if m else None
    o2["uncertainty"] = ({"mm": m.get("uncertainty_mm"), "deg": m.get("uncertainty_deg"), "text": u} if u else None)
    o2["measure_text_u"] = (f"{o2['measure_text']} {u}" if u and o2["measure_text"] else o2["measure_text"])
    o2["measured_with"] = cal["id"] if (cal and m) else None
    return o2


def overlay_payload(bench):
    frame = bench.frame
    cal, reason = bench.cals.resolve(frame)
    items = [measure_item(o, frame, cal) for o in bench.overlays.list()]
    pub = ovl.public(cal, frame)
    return {"items": items, "frame": frame, "calibration": pub, "calibration_warning": reason,
            "calibration_flags": pub["flags"] if pub else [],
            "calibrations": [ovl.public(c, frame) for c in bench.cals.items], "active_calibration": bench.cals.active}


def broadcast_overlays(bench):
    bench.broadcast({"type": "overlays", **overlay_payload(bench)})


def overlay_summary(o, payload_item=None):
    m = (payload_item or {}).get("measure_text")
    return (f"{o['author']} drew {o['kind']}" + (f" “{o['label']}”" if o.get("label") else "")
            + (f" “{o['text']}”" if o.get("text") else "") + (f" = {m}" if m else ""))


async def api_overlays_get(request):
    bench = request.app["bench"]
    p = overlay_payload(bench)
    a = request.query.get("author")
    if a:
        p["items"] = [o for o in p["items"] if o["author"] == a]
    return web.json_response({"ok": True, **p})


async def api_overlays_add(request):
    bench = request.app["bench"]
    b = await body(request)
    author = author_of(request, b)
    if b.get("restore_author") and request.headers.get("X-Bench-UI") == "1":
        author = str(b["restore_author"])[:24]          # undo of a delete brings the overlay back under its original author
    cal, _ = bench.cals.resolve(bench.frame)
    try:
        pts = ovl.normalize_points(b.get("points"), b.get("units", "norm"), bench.frame, cal)
        o = bench.overlays.add(b.get("kind"), pts, author, color=b.get("color") or ("amber" if request.headers.get("X-Bench-UI") == "1" else "attention"),
                               stroke=b.get("stroke", 2), label=b.get("label"), blink=b.get("blink", False),
                               ttl=b.get("ttl"), text=b.get("text"), number=b.get("number"),
                               source=src_of(request, b), closed=b.get("closed", False), oid=b.get("id"),
                               locked=b.get("locked", False), visible=b.get("visible", True), frame=dict(bench.frame) if bench.frame else None)
    except ovl.InputError as e:
        return jerr(400, "bad_overlay", str(e))
    if cal and o["kind"] in ovl.MEASURING:   # the values as recorded now (kept by recompute as previous_values)
        o["values"] = ovl.measure(o["kind"], o["points"], bench.frame.get("w"), bench.frame.get("h"), cal)
        o["calibration_id"] = cal["id"]
    payload = overlay_payload(bench)
    item = next(x for x in payload["items"] if x["id"] == o["id"])
    if b.get("log", True):
        bench.ensure_session(src_of(request, b), "microscope overlay")
        bench.event("overlay", src_of(request, b), text=overlay_summary(o, item), data={"overlay": item})
    bench.broadcast({"type": "overlays", **payload})
    if b.get("focus") and bench.settings.get("follow_agent"):
        bench.broadcast({"type": "focus", "panel": "cam", "by": author})
    return web.json_response({"ok": True, "overlay": item})


async def api_overlay_patch(request):
    bench = request.app["bench"]
    b = await body(request)
    oid = request.match_info["id"]
    cal, _ = bench.cals.resolve(bench.frame)
    try:
        if "dx" in b or "dy" in b:
            units = b.get("units", "norm")
            d = ovl.normalize_points([[b.get("dx", 0), b.get("dy", 0)]], units, bench.frame, cal)[0] if units != "norm" else [float(b.get("dx", 0)), float(b.get("dy", 0))]
            bench.overlays.move(oid, d[0], d[1])
        kw = {k: b.get(k) for k in ("color", "stroke", "label", "text", "blink", "visible", "number", "ttl", "locked")}
        if b.get("points") is not None:
            kw["points"] = ovl.normalize_points(b["points"], b.get("units", "norm"), bench.frame, cal)
        o = bench.overlays.update(oid, **kw)
        if cal and o["kind"] in ovl.MEASURING and ("dx" in b or "dy" in b or b.get("points") is not None):
            o["values"] = ovl.measure(o["kind"], o["points"], bench.frame.get("w"), bench.frame.get("h"), cal)
            o["calibration_id"] = cal["id"]
    except KeyError:
        return jerr(404, "not_found", f"no overlay {oid}")
    except ovl.InputError as e:
        return jerr(400, "bad_overlay", str(e))
    payload = overlay_payload(bench)
    item = next(x for x in payload["items"] if x["id"] == oid)
    if b.get("log", False) and bench.session:
        bench.event("overlay", src_of(request, b), text=f"edited: {overlay_summary(o, item)}", data={"overlay": item})
    bench.broadcast({"type": "overlays", **payload})
    return web.json_response({"ok": True, "overlay": item})


async def api_overlay_delete(request):
    bench = request.app["bench"]
    cur = bench.overlays.items.get(request.match_info["id"])
    if cur and cur.get("locked") and request.query.get("force") != "1":
        return jerr(409, "locked", "this overlay is locked: unlock it first")
    o = bench.overlays.delete(request.match_info["id"])
    if not o:
        return jerr(404, "not_found", "no such overlay")
    if bench.session:
        who = author_of(request, {})
        bench.event("overlay", src_of(request, {}), text=f"{who} removed {o['author']}'s {o['kind']}" + (f" “{o['label']}”" if o.get("label") else ""),
                    data={"removed": o})
    broadcast_overlays(bench)
    return web.json_response({"ok": True, "deleted": o["id"]})


async def api_overlays_clear(request):
    bench = request.app["bench"]
    b = await body(request)
    gone = bench.overlays.clear(author=b.get("author_filter") or b.get("only"), agents_only=bool(b.get("agents_only")),
                                user=__import__("config").USER_NAME, include_locked=bool(b.get("include_locked")))
    if bench.session and gone:
        bench.event("overlay", src_of(request, b), text=f"cleared {len(gone)} overlay(s)"
                    + (f" by {b.get('author_filter') or b.get('only')}" if (b.get('author_filter') or b.get('only')) else ""))
    broadcast_overlays(bench)
    return web.json_response({"ok": True, "cleared": gone})


async def api_scope_point(request):
    """Agent: quick pulsing numbered pin (default TTL 12 s); brings the microscope to Focus if follow_agent is on."""
    bench = request.app["bench"]
    b = await body(request)
    n = 1 + sum(1 for o in bench.overlays.list() if o["kind"] == "pin")
    b2 = {"kind": "pin", "points": [[b.get("x"), b.get("y")]], "units": b.get("units", "norm"),
          "label": b.get("label"), "number": b.get("number") or n, "blink": True, "ttl": b.get("ttl", 12),
          "color": b.get("color") or "attention", "author": b.get("author"), "focus": True}

    cal, _ = bench.cals.resolve(bench.frame)
    try:
        pts = ovl.normalize_points(b2["points"], b2["units"], bench.frame, cal)
        o = bench.overlays.add("pin", pts, author_of(request, b), color=b2["color"], label=b2["label"],
                               blink=True, ttl=b2["ttl"], number=b2["number"], source=src_of(request, b))
    except (ovl.InputError, TypeError, ValueError) as e:
        return jerr(400, "bad_overlay", str(e))
    payload = overlay_payload(bench)
    item = next(x for x in payload["items"] if x["id"] == o["id"])
    bench.ensure_session(src_of(request, b), "microscope pointer")
    bench.event("overlay", src_of(request, b), text=overlay_summary(o, item), data={"overlay": item})
    bench.broadcast({"type": "overlays", **payload})
    if bench.settings.get("follow_agent"):
        bench.broadcast({"type": "focus", "panel": "cam", "by": author_of(request, b)})
    return web.json_response({"ok": True, "overlay": item, "followed": bool(bench.settings.get("follow_agent"))})


async def api_calibrations(request):
    bench = request.app["bench"]
    cal, reason = bench.cals.resolve(bench.frame)
    return web.json_response({"ok": True, "items": [ovl.public(c, bench.frame) for c in bench.cals.items], "active": bench.cals.active,
                              "resolved": ovl.public(cal, bench.frame), "warning": reason, "frame": bench.frame})


async def api_calibration_add(request):
    bench = request.app["bench"]
    b = await body(request)
    fr = bench.frame
    if not fr.get("w"):
        return jerr(409, "no_frame", "no live camera: calibrate with the microscope view open")
    try:
        if b.get("points"):
            pts = ovl.normalize_points(b["points"], b.get("units", "norm"), fr, None)
            px = ovl.dist_px(pts[0], pts[1], fr["w"], fr["h"])
        else:
            px = float(b["px_length"])
        c = bench.cals.add(fr.get("camera"), fr["w"], fr["h"], b.get("optics"), px, float(b["length"]),
                           b.get("unit", "mm"), author_of(request, b))
    except (KeyError, TypeError, ValueError, ovl.InputError) as e:
        return jerr(400, "bad_calibration", str(e))
    bench.ensure_session(src_of(request, b), "calibration")
    bench.event("calibration", src_of(request, b), text=f"calibrated {c['optics']} @ {c['w']}×{c['h']}: {c['px_per_mm']:.2f} px/mm "
                f"({c['ref_px']:.1f} px = {c['ref_mm']:g} mm) on {c['camera']}", data=ovl.public(c, fr))
    broadcast_overlays(bench)
    return web.json_response({"ok": True, "calibration": ovl.public(c, fr)})


async def api_calibration_use(request):
    bench = request.app["bench"]
    b = await body(request)
    try:
        bench.cals.use(b.get("id"))
    except ovl.InputError as e:
        return jerr(404, "not_found", str(e))
    cal, reason = bench.cals.resolve(bench.frame)
    c = bench.cals.get(b.get("id")) if b.get("id") else None
    flags = ovl.flags(c, bench.frame) if c else []
    bench.event("calibration", src_of(request, b), need_session=False,
                text=f"using calibration {(c['name'] + ' (' + c['id'] + ')') if c else 'none'}"
                + (f" [{', '.join(flags)}]" if flags else "") + (f" — warning: {reason}" if reason else ""),
                data={"active": bench.cals.active, "flags": flags})
    broadcast_overlays(bench)
    return web.json_response({"ok": True, "active": bench.cals.active, "resolved": ovl.public(cal, bench.frame),
                              "warning": reason, "flags": flags})


async def api_calibration_delete(request):
    bench = request.app["bench"]
    c = bench.cals.get(request.match_info["id"])
    if not c:
        return jerr(404, "not_found", f"no calibration {request.match_info['id']}")
    bench.cals.delete(c["id"])
    bench.event("calibration", src_of(request, {}), need_session=False, text=f"deleted calibration {c['name']} ({c['id']})",
                data={"deleted": ovl.public(c)})
    broadcast_overlays(bench)
    return web.json_response({"ok": True, "deleted": c["id"]})


class FrameError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


async def grab_frame(bench, with_overlays=False, timeout=12):
    """PNG bytes of the live camera frame at full source resolution, from the newest window with a live camera."""
    cams = bench.camera_clients()
    if not cams:
        raise FrameError(409, "no_camera_tab", "no Bench Journal window has a live microscope view open")
    rid = secrets.token_hex(6)
    fut = asyncio.get_running_loop().create_future()
    bench.pending_frames[rid] = fut
    await bench._send(cams[0], json.dumps({"type": "frame_request", "id": rid, "overlays": bool(with_overlays)}))
    try:
        return await asyncio.wait_for(fut, timeout)
    except asyncio.TimeoutError:
        raise FrameError(504, "timeout", f"the microscope window did not send a frame within {timeout} s") from None
    finally:
        bench.pending_frames.pop(rid, None)


async def api_scope_frame(request):
    """Current camera frame as PNG (clean, or with overlays burned in); headers carry size and calibration."""
    bench = request.app["bench"]
    b = await body(request)
    try:
        data = await grab_frame(bench, bool(b.get("with_overlays")))
    except FrameError as e:
        return jerr(e.status, e.code, e.message)
    cal, reason = bench.cals.resolve(bench.frame)
    cal = ovl.public(cal, bench.frame)
    meta = {"w": bench.frame.get("w"), "h": bench.frame.get("h"), "camera": bench.frame.get("camera"),
            "calibration": cal, "calibration_warning": reason, "with_overlays": bool(b.get("with_overlays"))}
    if b.get("format") == "json":
        return web.json_response({"ok": True, **meta, "png_base64": base64.b64encode(data).decode()})
    return web.Response(body=data, content_type="image/png", headers={"X-Frame-Meta": json.dumps(meta)})


async def api_upload_frame(request):
    bench = request.app["bench"]
    fut = bench.pending_frames.get(request.query.get("req"))
    data = await request.read()
    if not data.startswith(b"\x89PNG"):
        return jerr(400, "not_png", "body must be a PNG")
    if fut and not fut.done():
        fut.set_result(data)
    return web.json_response({"ok": True})


async def api_upload_snapshot(request):
    """Microscope snapshot: two PNGs (clean + overlays burned in) and the measurements, in one multipart post."""
    bench = request.app["bench"]
    reader = await request.multipart()
    parts = {}
    async for part in reader:
        parts[part.name] = await part.read(decode=False)
    clean, annotated = parts.get("clean"), parts.get("annotated")
    meta = json.loads((parts.get("meta") or b"{}").decode() or "{}")
    if not clean or not clean.startswith(b"\x89PNG"):
        return jerr(400, "not_png", "clean PNG missing")
    rid = meta.get("req")
    pending = bench.pending_snaps.get(rid) if rid else None
    src = pending[1] if pending else ("ui" if request.headers.get("X-Bench-UI") == "1" else "api")
    label = pending[2] if pending else (meta.get("label") or "")[:200]
    s = bench.ensure_session(src, "microscope snapshot")
    stem = datetime.now().strftime("snap_%H%M%S_%f")[:-3]
    p_clean = s.path("images", stem + "_clean.png")
    with open(p_clean, "wb") as f:
        f.write(clean)
    p_ann = None
    if annotated and annotated.startswith(b"\x89PNG"):
        p_ann = s.path("images", stem + "_overlay.png")
        with open(p_ann, "wb") as f:
            f.write(annotated)
    s.counts["images"] += 1
    payload = overlay_payload(bench)
    meas = [{"id": o["id"], "kind": o["kind"], "author": o["author"], "label": o.get("label"), "text": o.get("text"),
             "measure": o.get("measure_text"), "uncertainty": (o.get("uncertainty") or {}).get("text")}
            for o in payload["items"] if o.get("visible", True)]
    ev = bench.event("snapshot", src, text=label or None,
                     data={"file": p_ann or p_clean, "clean": p_clean, "annotated": p_ann, "w": meta.get("w"), "h": meta.get("h"),
                           "device": meta.get("device"), "calibration": payload["calibration"], "measurements": meas})
    if pending and not pending[0].done():
        pending[0].set_result(ev)
    return web.json_response({"ok": True, "file": p_ann or p_clean, "clean": p_clean, "annotated": p_ann, "event": ev})


async def api_ui(request):
    bench = request.app["bench"]
    b = await body(request)
    if "follow_agent" in b:
        bench.settings["follow_agent"] = bool(b["follow_agent"])
        save_settings(bench.settings)
    if b.get("popout") in ("dps", "o2", "cam"):
        bench.broadcast({"type": "popout", "panel": b["popout"], "close": bool(b.get("close"))})
    if b.get("focus") in ("dps", "o2", "cam", "all", "comp"):
        bench.broadcast({"type": "focus", "panel": b["focus"], "by": author_of(request, b)})
    bench.broadcast_state()
    return web.json_response({"ok": True, "follow_agent": bench.settings["follow_agent"]})


async def overlay_expiry_loop(bench):
    while True:
        await asyncio.sleep(1)
        if bench.overlays.expire():
            broadcast_overlays(bench)


async def api_shell_screenshot(request):
    """Ask a Bench Journal desktop (Tauri) window to snapshot its own web view to a PNG (for docs/tests)."""
    bench = request.app["bench"]
    b = await body(request)
    path = os.path.abspath(os.path.expanduser(b.get("path") or ""))
    if not path.endswith(".png") or not path.startswith(os.path.expanduser("~") + os.sep):
        return jerr(400, "bad_path", "path must be a .png under the home folder")
    want = b.get("window") or "main"
    solo = None if want == "main" else want.replace("solo-", "")
    targets = [ws for ws, c in bench.clients.items() if not ws.closed and (c.get("diag") or {}).get("shell") == "tauri"
               and (c.get("diag") or {}).get("solo") == solo]
    if not targets:
        return jerr(409, "no_window", f"no Bench Journal desktop window '{want}' is open")
    rid = secrets.token_hex(6)
    fut = asyncio.get_running_loop().create_future()
    bench.pending_frames["shell_" + rid] = fut
    await bench._send(targets[0], json.dumps({"type": "shell_snapshot", "id": rid, "path": path}))
    try:
        res = await asyncio.wait_for(fut, 15)
    except asyncio.TimeoutError:
        return jerr(504, "timeout", "the desktop window did not answer within 15 s")
    finally:
        bench.pending_frames.pop("shell_" + rid, None)
    return web.json_response(res, status=200 if res.get("ok") else 409)


# ---------------------------------------------------------------------- cursors (X1/X2 time, Y1/Y2 value)
CURSOR_KEYS = ("mode", "x1", "x2", "y1", "y2", "ych", "snap", "active")


def _value_at(bench, chart, x, ych):
    """Signal value at time x: scope → interpolated sample of the channel; dps/dmm → nearest logged point."""
    if x is None:
        return None
    if chart == "scope":
        c = (bench.scope_full or {}).get(ych or "ch1")
        if not c or not c.get("t"):
            return None
        t, v = c["t"], c["v"]
        if x <= t[0] or x >= t[-1]:
            return None
        lo, hi = 0, len(t) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            lo, hi = (mid, hi) if t[mid] <= x else (lo, mid)
        if v[lo] is None or v[hi] is None:
            return None
        return v[lo] + (v[hi] - v[lo]) * (x - t[lo]) / (t[hi] - t[lo])
    row = _nearest(bench.hist_dps if chart == "dps" else bench.hist_dmm, x)
    if not row:
        return None
    col = {"V": 1, "A": 2, "W": 3}.get(ych or "V", 1) if chart == "dps" else 1
    return row[col]


def cursor_readout(bench, chart):
    c = dict(bench.cursors.get(chart) or {"mode": "off"})
    out = {"chart": chart, **c}
    x1, x2, y1, y2 = c.get("x1"), c.get("x2"), c.get("y1"), c.get("y2")
    if x1 is not None and x2 is not None:
        out["dt"] = x2 - x1
        out["freq"] = (1.0 / abs(x2 - x1)) if x2 != x1 else None
    if y1 is not None and y2 is not None:
        out["dv"] = y2 - y1
    if chart == "scope":
        for k, x in (("x1", x1), ("x2", x2)):
            out[f"{k}_values"] = {ch: _value_at(bench, chart, x, ch) for ch in ("ch1", "ch2")}
    else:
        for k, x in (("x1", x1), ("x2", x2)):
            out[f"{k}_value"] = _value_at(bench, chart, x, c.get("ych"))
    return out


async def api_chart_cursor(request):
    bench = request.app["bench"]
    if request.method == "GET":
        chart = request.query.get("chart")
        if chart not in CHARTS:
            return jerr(400, "bad_chart", "chart must be dps, dmm or scope")
        return web.json_response({"ok": True, **cursor_readout(bench, chart)})
    b = await body(request)
    chart = b.get("chart")
    if chart not in CHARTS:
        return jerr(400, "bad_chart", "chart must be dps, dmm or scope")
    c = bench.cursors.setdefault(chart, {"mode": "off", "snap": "off", "ych": "ch1" if chart == "scope" else ("V" if chart == "dps" else "y")})
    if b.get("mode") is not None and b["mode"] not in ("off", "x", "y", "xy"):
        return jerr(400, "bad_mode", "mode must be off, x, y or xy")
    for k in CURSOR_KEYS:
        if k in b and b[k] is not None:
            if k in ("x1", "x2", "y1", "y2"):
                try:
                    c[k] = float(b[k])
                except (TypeError, ValueError):
                    return jerr(400, "bad_value", f"{k} must be a number")
            else:
                c[k] = b[k]
    if b.get("mode") is None and any(k in b for k in ("x1", "x2", "y1", "y2")) and c.get("mode") in (None, "off"):
        hasx, hasy = c.get("x1") is not None, c.get("y1") is not None
        c["mode"] = "xy" if hasx and hasy else "x" if hasx else "y"
    ro = cursor_readout(bench, chart)
    if request.headers.get("X-Bench-UI") != "1" or b.get("log"):
        bench.ensure_session(src_of(request, b), "cursor readout")
        bench.event("chart_marker", src_of(request, b), text=cursor_text(ro), data={"cursor": ro})
    bench.broadcast({"type": "chart_cursor", "chart": chart, "cursor": c, "origin": b.get("origin")})
    return web.json_response({"ok": True, **ro})


def cursor_text(ro):
    ch = ro["chart"].upper()
    def tf(x):
        if x is None:
            return "—"
        if ro["chart"] == "scope":
            return f"{x * 1e3:.4g} ms"
        return datetime.fromtimestamp(x).strftime("%H:%M:%S.%f")[:-4]
    p = [f"{ch} cursors {ro.get('mode')}"]
    if ro.get("x1") is not None or ro.get("x2") is not None:
        p.append(f"X1 {tf(ro.get('x1'))} X2 {tf(ro.get('x2'))}")
    if "dt" in ro:
        p.append(f"Δt {ro['dt'] * (1e3 if ro['chart'] == 'scope' else 1):.4g} {'ms' if ro['chart'] == 'scope' else 's'}"
                 + (f" 1/Δt {ro['freq']:.4g} Hz" if ro.get("freq") else ""))
    if ro.get("y1") is not None or ro.get("y2") is not None:
        p.append(f"Y1 {ro.get('y1')} Y2 {ro.get('y2')} ({ro.get('ych')})")
    if "dv" in ro:
        p.append(f"ΔY {ro['dv']:.4g}")
    return " · ".join(p)


# ---------------------------------------------------------------------- composite view (PiP) layouts / presets / capture
SOURCES = ("scope", "cam", "dps", "dmm")
CORNERS = ("tl", "tr", "bl", "br")


def norm_layout(d):
    """Validate a composite layout: main + up to 3 PiP tiles (16:9, width fraction, corner or x/y, opacity)."""
    main = d.get("main")
    if main not in SOURCES:
        raise ValueError(f"main must be one of {SOURCES}")
    pips = []
    for p in d.get("pips") or []:
        src = p.get("src")
        if src not in SOURCES or src == main:
            raise ValueError(f"pip source must be one of {SOURCES} and not the main view")
        w = float(p.get("w", 0.28))
        if not 0.1 <= w <= 0.6:
            raise ValueError("pip width must be 10–60 % of the frame")
        op = float(p.get("opacity", 1.0))
        if not 0.2 <= op <= 1.0:
            raise ValueError("opacity must be 0.2–1.0")
        q = {"src": src, "w": round(w, 4), "opacity": round(op, 3)}
        if p.get("x") is not None and p.get("y") is not None:
            q["x"], q["y"] = round(float(p["x"]), 4), round(float(p["y"]), 4)
        else:
            c = p.get("corner", "br")
            if c not in CORNERS:
                raise ValueError(f"corner must be one of {CORNERS}")
            q["corner"] = c
        pips.append(q)
    if len(pips) > 3:
        raise ValueError("at most 3 PiP tiles")
    if len({p["src"] for p in pips}) != len(pips):
        raise ValueError("each source at most once")
    return {"main": main, "pips": pips, "label": str(d.get("label") or "")[:80]}


async def api_view_layout(request):
    bench = request.app["bench"]
    comp = bench.settings["composite"]
    if request.method == "GET":
        return web.json_response({"ok": True, **comp})
    b = await body(request)
    try:
        lay = norm_layout({**comp["current"], **{k: b[k] for k in ("main", "pips", "label") if k in b}})
    except (ValueError, TypeError) as e:
        return jerr(400, "bad_layout", str(e))
    comp["current"] = lay
    save_settings(bench.settings)
    bench.broadcast({"type": "view_layout", "layout": lay, "by": author_of(request, b)})
    if b.get("show"):
        bench.broadcast({"type": "focus", "panel": "comp", "by": author_of(request, b)})
    return web.json_response({"ok": True, "layout": lay})


async def api_view_preset(request):
    bench = request.app["bench"]
    comp = bench.settings["composite"]
    action = request.match_info["action"]
    b = await body(request) if request.method == "POST" else {}
    name = (b.get("name") or "").strip()[:60]
    if action == "list":
        return web.json_response({"ok": True, "presets": comp["presets"], "default": comp.get("default"), "current": comp["current"]})
    if not name:
        return jerr(400, "no_name", "preset name required")
    if action == "save":
        try:
            comp["presets"][name] = {k: v for k, v in norm_layout(b.get("layout") or comp["current"]).items() if k != "label"}
        except (ValueError, TypeError) as e:
            return jerr(400, "bad_layout", str(e))
        if b.get("default"):
            comp["default"] = name
    elif action in ("use", "default"):
        if name not in comp["presets"]:
            return jerr(404, "not_found", f"no preset '{name}'")
        if action == "use":
            comp["current"] = {**comp["presets"][name], "label": comp["current"].get("label", "")}
            bench.broadcast({"type": "view_layout", "layout": comp["current"], "by": author_of(request, b)})
        else:
            comp["default"] = name
    elif action == "delete":
        comp["presets"].pop(name, None)
        if comp.get("default") == name:
            comp["default"] = None
    else:
        raise web.HTTPNotFound()
    save_settings(bench.settings)
    bench.broadcast({"type": "view_presets", "presets": comp["presets"], "default": comp.get("default")})
    return web.json_response({"ok": True, "presets": comp["presets"], "default": comp.get("default"), "current": comp["current"]})


def comp_windows(bench):
    """Windows that can render the composite (any Bench Journal page); desktop main window first."""
    ws = [w for w, c in bench.clients.items() if not w.closed and (c.get("diag") or {}).get("shell") is not None and not (c.get("diag") or {}).get("solo")]
    ws.sort(key=lambda w: (0 if (bench.clients[w].get("diag") or {}).get("shell") == "tauri" else 1, -bench.clients[w].get("since", 0)))
    return ws


async def api_comp_request(request):
    """Composite snapshot / record start|stop, executed by an open window. `preset` applies a preset first."""
    bench = request.app["bench"]
    b = await body(request)
    action = b.get("action")
    if action not in ("snapshot", "record_start", "record_stop"):
        return jerr(400, "bad_action", "action must be snapshot, record_start or record_stop")
    if b.get("preset"):
        comp = bench.settings["composite"]
        if b["preset"] not in comp["presets"]:
            return jerr(404, "not_found", f"no preset '{b['preset']}'")
        comp["current"] = {**comp["presets"][b["preset"]], "label": comp["current"].get("label", "")}
        bench.broadcast({"type": "view_layout", "layout": comp["current"], "by": author_of(request, b)})
    wins = comp_windows(bench)
    if not wins:
        return jerr(409, "no_window", "no Bench Journal window is open to render the composite")
    rid = secrets.token_hex(6)
    fut = asyncio.get_running_loop().create_future()
    bench.pending_snaps[rid] = (fut, src_of(request, b), (b.get("label") or "").strip()[:200])
    await bench._send(wins[0], json.dumps({"type": "comp_request", "id": rid, "action": action, "clean_video": bool(b.get("clean_video")), "label": b.get("label") or ""}))
    try:
        res = await asyncio.wait_for(fut, 20)
    except asyncio.TimeoutError:
        return jerr(504, "timeout", "the window did not answer within 20 s")
    finally:
        bench.pending_snaps.pop(rid, None)
    return web.json_response(res if isinstance(res, dict) and "ok" in res else {"ok": True, "event": res})


async def api_comp_ack(request):
    """Window → server: result of a comp_request that is not a snapshot upload (record start/stop)."""
    bench = request.app["bench"]
    b = await body(request)
    p = bench.pending_snaps.get(b.get("req"))
    if p and not p[0].done():
        p[0].set_result({"ok": bool(b.get("ok", True)), **{k: v for k, v in b.items() if k not in ("req",)}})
    return web.json_response({"ok": True})


async def api_upload_composite(request):
    """Composite snapshot: composite PNG + clean microscope PNG (if in the layout); chart sources exported as PNG + CSV."""
    bench = request.app["bench"]
    reader = await request.multipart()
    parts = {}
    async for part in reader:
        parts[part.name] = await part.read(decode=False)
    comp_png = parts.get("composite")
    meta = json.loads((parts.get("meta") or b"{}").decode() or "{}")
    if not comp_png or not comp_png.startswith(b"\x89PNG"):
        return jerr(400, "not_png", "composite PNG missing")
    rid = meta.get("req")
    pending = bench.pending_snaps.get(rid) if rid else None
    src = pending[1] if pending else ("ui" if request.headers.get("X-Bench-UI") == "1" else "api")
    label = pending[2] if pending else (meta.get("label") or "")[:200]
    s = bench.ensure_session(src, "composite snapshot")
    stem = datetime.now().strftime("composite_%H%M%S_%f")[:-3]
    files = {"composite": s.path("images", stem + ".png")}
    with open(files["composite"], "wb") as f:
        f.write(comp_png)
    if parts.get("cam") and parts["cam"].startswith(b"\x89PNG"):
        files["microscope_clean"] = s.path("images", stem + "_microscope_clean.png")
        with open(files["microscope_clean"], "wb") as f:
            f.write(parts["cam"])
    lay = meta.get("layout") or bench.settings["composite"]["current"]
    charts = [x for x in [lay.get("main")] + [p["src"] for p in lay.get("pips", [])] if x in ("scope", "dps", "dmm")]
    now_ = time.time()
    for ch in charts:
        try:
            if ch == "scope":
                csv_p, png_p = await asyncio.get_running_loop().run_in_executor(None, export_chart, bench, "scope", -1e9, 1e9, "composite source")
            else:
                csv_p, png_p = await asyncio.get_running_loop().run_in_executor(None, export_chart, bench, ch, now_ - 120, now_, "composite source")
            files[f"{ch}_png"], files[f"{ch}_csv"] = png_p, csv_p
        except Exception as e:  # noqa: BLE001
            files[f"{ch}_error"] = str(e)
    s.counts["images"] += 1
    ev = bench.event("composite", src, text=(label + " — " if label else "") + f"composite {lay.get('main')} + {', '.join(p['src'] for p in lay.get('pips', [])) or 'no PiP'}",
                     data={"file": files["composite"], "files": files, "layout": lay, "w": meta.get("w"), "h": meta.get("h")})
    if pending and not pending[0].done():
        pending[0].set_result({"ok": True, "event": ev, "file": files["composite"], "files": files})
    return web.json_response({"ok": True, "file": files["composite"], "files": files, "event": ev})


async def api_view_stats(request):
    bench = request.app["bench"]
    out = [{"shell": (c.get("diag") or {}).get("shell"), **(c.get("comp") or {})} for c in bench.clients.values() if c.get("comp")]
    return web.json_response({"ok": True, "windows": out})


# ---------------------------------------------------------------------- projects + sync
def _ui_only(request):
    if request.headers.get("X-Bench-UI") != "1":
        raise web.HTTPForbidden(text=json.dumps({"ok": False, "error": "ui_only", "message": "credentials and repo creation are set in the Bench Journal window only"}),
                                content_type="application/json")


def _sync_json(bench, extra=None):
    import sync as S
    out = bench.sync.info()
    # device-code sign-in needs an OAuth app client id; none ships with Bench Journal, so the UI hides it unless one is set
    out["device_flow"] = bool(os.environ.get("BJ_GITHUB_OAUTH_CLIENT_ID") or __import__("config").OAUTH_CLIENT_ID)
    if extra:
        out.update(extra)
    bench.broadcast({"type": "sync", "info": out})
    return web.json_response({"ok": True, **json.loads(S.scrub(json.dumps(out)))})


async def api_project(request):
    bench = request.app["bench"]
    action = request.match_info.get("action", "info")
    b = await body(request) if request.method == "POST" else {}
    try:
        if action == "create":
            meta = bench.sync.create(b.get("name") or "")
            if b.get("use", True):
                bench.sync.use(meta["slug"])
        elif action == "use":
            if bench.session:
                return jerr(409, "session_running", "stop the running session before switching projects")
            bench.sync.use(b.get("slug") or None)
        elif action not in ("info", "list"):
            raise web.HTTPNotFound()
    except ValueError as e:
        return jerr(400, "bad_project", str(e))
    save_settings(bench.settings)
    if action in ("create", "use"):
        bench.event("sync", src_of(request, b), text=f"project {action}: {b.get('name') or b.get('slug') or 'none'}", need_session=False)
    return _sync_json(bench)


async def api_sync(request):
    import sync as S
    bench = request.app["bench"]
    action = request.match_info["action"]
    b = await body(request) if request.method == "POST" else {}
    p = bench.sync.active()
    if action == "status":
        return _sync_json(bench)
    if not p:
        return jerr(409, "no_project", "no active project: create or pick one first")
    if action == "now":
        await bench.sync.tick(force=True)
    elif action in ("pause", "resume"):
        p.sync["paused"] = action == "pause"
        if action == "resume" and bench.sync.status.get("state") == "diverged":
            bench.sync.status.update(state="pending", error=None)
    elif action == "config":
        if any(k in b for k in ("token", "password", "secret", "credential", "auth")):
            return jerr(403, "no_credentials_here", "credentials are entered in the Bench Journal window only (Journal › Project & sync)")
        if "interval" in b:
            iv = float(b["interval"])
            if not 10 <= iv <= 3600:
                return jerr(400, "range", "interval must be 10–3600 s")
            p.sync["interval"] = iv
        inc = p.sync.setdefault("include", dict(S.CATEGORIES))
        for k, v in (b.get("include") or {}).items():
            if k not in S.CATEGORIES:
                return jerr(400, "bad_category", f"category must be one of {sorted(S.CATEGORIES)}")
            inc[k] = bool(v)
        if "videos" in b:
            inc["videos"] = bool(b["videos"])
        if inc.get("videos"):
            import shutil as _sh
            if not _sh.which("git-lfs") and not os.path.exists("/opt/homebrew/bin/git-lfs"):
                inc["videos"] = False
                return jerr(409, "no_lfs", "videos sync through Git LFS, which is not installed")
            S.git(p.folder, "lfs", "install", "--local")
        p.write_meta_files()
    elif action == "credential":
        _ui_only(request)
        if request.method == "DELETE" or b.get("remove"):
            S.token_delete(); p.sync["auth"] = None
        elif b.get("auth") == "gh":
            if not (S.gh_status().get("logged_in") and b.get("confirm")):
                return jerr(409, "confirm", "confirm that Bench Journal may use the existing gh login")
            p.sync["auth"] = "gh"
        elif b.get("auth") == "token":
            tok = str(b.get("token") or "").strip()
            if len(tok) < 20 or any(c.isspace() for c in tok):
                return jerr(400, "bad_token", "that does not look like a GitHub token")
            S.token_set(tok); p.sync["auth"] = "token"
        else:
            return jerr(400, "bad_auth", "auth must be gh or token")
    elif action == "gh":
        return web.json_response({"ok": True, **S.gh_status()})
    elif action in ("create", "link"):
        _ui_only(request)
        owner, name = (b.get("owner") or "").strip(), (b.get("name") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9-]{1,39}", owner) or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", name):
            return jerr(400, "bad_repo", "owner and repo name look wrong")
        tok = S.current_token(p.sync.get("auth"))
        if not tok:
            return jerr(409, "no_credential", "set a credential first (gh login or a fine-grained token)")
        if action == "create":
            private = b.get("private", True) is not False
            if not private and not b.get("confirm_public"):
                return jerr(409, "confirm_public", "a public repo publishes your bench data (it can reveal unreleased hardware): confirm explicitly")
            loop = asyncio.get_running_loop()
            st0, me = await loop.run_in_executor(None, bench.sync.gh_api, "GET", "/user", tok)
            path = "/user/repos" if st0 == 200 and (me.get("login") or "").lower() == owner.lower() else f"/orgs/{owner}/repos"
            st, res = await loop.run_in_executor(None, bench.sync.gh_api, "POST", path, tok, {"name": name, "private": private, "auto_init": False,
                                                                                         "description": f"Bench Journal project: {p.name}"})
            if st not in (200, 201):
                return jerr(409, "github", S.scrub(res.get("message") or f"HTTP {st}"))
        else:
            st, res = await asyncio.get_running_loop().run_in_executor(None, bench.sync.gh_api, "GET", f"/repos/{owner}/{name}", tok)
            if st != 200:
                return jerr(409, "github", S.scrub(res.get("message") or f"HTTP {st}"))
        bench.sync.set_remote(p, owner, name)
        bench.event("sync", src_of(request, b), text=f"{p.name}: GitHub repo {owner}/{name} {'created' if action == 'create' else 'linked'}"
                    + (" (private)" if action == "create" and b.get("private", True) is not False else ""), need_session=False)
        await bench.sync.tick(force=True)
    elif action == "device":
        _ui_only(request)
        cid = os.environ.get("BJ_GITHUB_OAUTH_CLIENT_ID") or __import__("config").OAUTH_CLIENT_ID
        if not cid:
            return jerr(409, "no_client_id", "device sign-in needs an OAuth app client ID in the settings (none is registered by default)")
        import urllib.parse as _up
        web_base = os.environ.get("BJ_GITHUB_WEB", "https://github.com")
        def post_form(path, data):
            req = urllib.request.Request(web_base + path, data=_up.urlencode(data).encode(), headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read() or b"{}")
        try:
            if b.get("step", "start") == "start":
                res = await asyncio.get_running_loop().run_in_executor(None, post_form, "/login/device/code", {"client_id": cid, "scope": "repo"})
                bench.device_flow = {"device_code": res.get("device_code"), "interval": res.get("interval", 5)}
                return web.json_response({"ok": True, "user_code": res.get("user_code"), "verification_uri": res.get("verification_uri"), "interval": res.get("interval", 5)})
            df = getattr(bench, "device_flow", None)
            if not df:
                return jerr(409, "no_flow", "start the device sign-in first")
            res = await asyncio.get_running_loop().run_in_executor(None, post_form, "/login/oauth/access_token",
                                                                   {"client_id": cid, "device_code": df["device_code"], "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
        except Exception as e:  # noqa: BLE001
            return jerr(502, "github", S.scrub(str(e)))
        if res.get("access_token"):
            S.token_set(res["access_token"]); p.sync["auth"] = "token"; bench.device_flow = None
        elif res.get("error") in ("authorization_pending", "slow_down"):
            return web.json_response({"ok": True, "pending": True, "error": res.get("error")})
        else:
            return jerr(409, "github", S.scrub(res.get("error_description") or res.get("error") or "device sign-in failed"))
    else:
        raise web.HTTPNotFound()
    save_settings(bench.settings)
    return _sync_json(bench)


def add_routes(r):
    r.add_get("/api/project", api_project)
    r.add_post("/api/project/{action}", api_project)
    r.add_get("/api/sync/{action}", api_sync)
    r.add_post("/api/sync/{action}", api_sync)
    r.add_delete("/api/sync/{action}", api_sync)
    r.add_get("/api/view/layout", api_view_layout)
    r.add_post("/api/view/layout", api_view_layout)
    r.add_get("/api/view/preset/{action}", api_view_preset)
    r.add_post("/api/view/preset/{action}", api_view_preset)
    r.add_post("/api/view/composite", api_comp_request)
    r.add_post("/api/view/composite/ack", api_comp_ack)
    r.add_post("/api/upload/composite", api_upload_composite)
    r.add_get("/api/view/stats", api_view_stats)
    r.add_post("/api/chart/cursor", api_chart_cursor)
    r.add_get("/api/chart/cursor", api_chart_cursor)
    r.add_post("/api/shell/screenshot", api_shell_screenshot)
    r.add_post("/api/{kind}/link/{action}", api_link)
    r.add_post("/api/chart/marker", api_chart_marker)
    r.add_get("/api/chart/marks", api_chart_marks)
    r.add_delete("/api/chart/marker/{id}", api_chart_marker_delete)
    r.add_get("/api/chart/delta", api_chart_delta)
    r.add_post("/api/chart/annotate", api_chart_annotate)
    r.add_post("/api/chart/level", api_chart_level)
    r.add_post("/api/chart/view", api_chart_view)
    r.add_post("/api/chart/export", api_chart_export)
    r.add_get("/api/history", api_history)
    r.add_get("/api/scope/overlays", api_overlays_get)
    r.add_post("/api/scope/overlays", api_overlays_add)
    r.add_patch("/api/scope/overlays/{id}", api_overlay_patch)
    r.add_delete("/api/scope/overlays/{id}", api_overlay_delete)
    r.add_post("/api/scope/overlays/clear", api_overlays_clear)
    r.add_post("/api/scope/point", api_scope_point)
    r.add_get("/api/scope/calibrations", api_calibrations)
    r.add_post("/api/scope/calibrations", api_calibration_add)
    r.add_post("/api/scope/calibration/use", api_calibration_use)
    r.add_delete("/api/scope/calibrations/{id}", api_calibration_delete)
    import calapi  # noqa: E402  (imports from this module)
    calapi.add_routes(r)
    r.add_post("/api/scope/frame", api_scope_frame)
    r.add_post("/api/upload/frame", api_upload_frame)
    r.add_post("/api/upload/snapshot", api_upload_snapshot)
    r.add_post("/api/ui", api_ui)
