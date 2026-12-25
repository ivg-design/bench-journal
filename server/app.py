"""Bench Journal server: http://127.0.0.1:8787

Polls the DPS-150 and 2C23T apps over their Unix sockets (never the serial ports), pushes live state
to the browser over a WebSocket, records sessions to ~/Bench Sessions, and exposes a small localhost
API for agents. See README.md.
"""
import asyncio
import json
import logging
import os
import secrets
import sys
import time
from collections import deque
from datetime import datetime

from aiohttp import WSMsgType, web

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import checklist as ckl  # noqa: E402
import extras  # noqa: E402
import guards  # noqa: E402
import scopemeas  # noqa: E402
import sync as syncmod  # noqa: E402
import overlays as ovl  # noqa: E402
import report  # noqa: E402
from instruments import DPS, O2C23T  # noqa: E402
from session import SESSIONS_DIR, Session, iso, list_sessions, safe_join  # noqa: E402

HOST = "127.0.0.1"
PORT = int(os.environ.get("BJ_PORT", "8787"))
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "static")
HIST = 1800  # points kept for the live charts (~15 min at 2 Hz); older: session CSV via /api/history
VERSION = "0.3.0"

log = logging.getLogger("bench")


def now():
    return time.time()


class Bench:
    def __init__(self):
        self.settings = extras.load_settings()
        self.dps = extras.Facade("dps")
        self.o2 = extras.Facade("o2")
        self.link = {"dps": {}, "o2": {}}
        self.markers, self.annotations, self.levels = [], [], []
        self.overlays = ovl.Overlays()
        self.cals = ovl.Calibrations()
        self.frame = {}
        self.pending_frames = {}
        self.scope_full = {}
        self.cursors = {}
        self.settings.setdefault("projects", {"active": None, "items": {}})
        self.sync = syncmod.SyncManager(self, SESSIONS_DIR, self.settings["projects"])
        syncmod.write_askpass()
        self.state = {"dps": {"reachable": False, "connected": False, "error": "starting"},
                      "o2": {"reachable": False, "connected": False, "error": "starting"},
                      "scope": None}
        self.hist_dps = deque(maxlen=HIST)
        self.hist_dmm = deque(maxlen=HIST)
        self.session: Session | None = None
        self.last_session_id = None
        self.o2_control = False
        self.clients = {}  # ws -> {"camera": bool, "device": str, "since": ts}
        self.pending_snaps = {}  # id -> (future, author, label)
        self.on_tokens = {}
        self.recs = {}  # rec id -> dict
        self.dps_lock = asyncio.Lock()
        self.o2_lock = asyncio.Lock()
        self.own_dps_write_until = 0.0  # output changes seen before this are our own (no 'device' event)
        self.own_o2_write_until = 0.0
        self.last_dmm_at = None
        self.last_scope_fetch = 0.0
        self.checklist_def = ckl.load_definition()
        self.checklist = None

    def driver_event(self, kind, ev):
        name = "DPS-150" if kind == "dps" else "2C23T"
        if ev.get("type") == "protection" and ev.get("value") not in (None, "", "OK"):
            self.event("dps_change", "device", text=f"PROTECTION TRIP {ev.get('value')}", data=ev, need_session=False)
        elif ev.get("type") in ("output", "mode", "lost"):
            self.event(f"{kind}_change" if kind == "dps" else "o2_change", "device", text=f"{name} {ev.get('type')} → {ev.get('value')}", data=ev, need_session=False)

    def write_scope_meas(self, meas, event, label=""):
        write_scope_meas(self.session, meas, event, label)

    def camera_clients(self):
        cams = [ws for ws, c in self.clients.items() if c.get("camera") and not ws.closed]
        cams.sort(key=lambda w: self.clients[w].get("since", 0), reverse=True)
        return cams

    # ------------------------------------------------------------------ events / sessions
    def event(self, type_, source="server", text=None, data=None, need_session=True):
        ev = {"t": iso(), "ts": round(now(), 3), "type": type_, "source": source}
        if text:
            ev["text"] = text
        if data:
            ev["data"] = data
        if self.session:
            ev["t_rel"] = self.session.t_rel(ev["ts"])
            self.session.event(ev)
            if self.session.folder.startswith((self.sync.session_base() or "\0") + os.sep):
                self.sync.on_event(ev)
        elif need_session:
            return None
        self.broadcast({"type": "event", "event": ev})
        return ev

    def instrument_meta(self):
        d = (self.state["dps"].get("status") or {})
        o = (self.state["o2"].get("status") or {})
        return {"dps": {"connected": self.state["dps"].get("connected"), "port": d.get("port"),
                        "emulator": d.get("emulator"), "fw": d.get("fw")},
                "o2c23t": {"connected": self.state["o2"].get("connected"), "port": o.get("port"),
                           "simulated": (o.get("app") or {}).get("simulated"),
                           "fw": (o.get("firmware") or {}).get("version")}}

    def start_session(self, name, source):
        self.session = Session.create(name, meta=self.instrument_meta(), root=self.sync.session_base())
        self.last_session_id = self.session.id
        self.checklist = ckl.ChecklistState(self.session.folder, self.checklist_def)
        self.markers, self.annotations, self.levels = [], [], []
        self.broadcast({"type": "chart_marks", "markers": [], "annotations": [], "levels": []})
        self.event("session_start", source, text=name, data={"folder": self.session.folder})
        self.broadcast_state()
        return self.session

    def stop_session(self, source):
        s = self.session
        if not s:
            return None
        for rid in list(self.recs):
            self.close_rec(rid, source="server", reason="session stopped")
        self.event("session_stop", source, data={"counts": dict(s.counts)})
        s.close()
        self.session = None
        self.checklist = None
        self.broadcast_state()
        return s

    def ensure_session(self, source, why):
        if not self.session:
            self.start_session("quick", source)
            self.event("note", "server", text=f"Session auto-started for: {why}")
        return self.session

    # ------------------------------------------------------------------ websocket push
    def public_state(self):
        return {"type": "state", "t": now(), "dps": self.state["dps"], "o2": self.state["o2"],
                "o2_control": self.o2_control,
                "session": self.session.info() if self.session else None,
                "last_session": self.last_session_id,
                "camera_tabs": sum(1 for c in self.clients.values() if c.get("camera")),
                "recording": [{"rec": k, "file": v["file"], "started": v["started"]} for k, v in self.recs.items()],
                "link": {"dps": extras.link_info(self, "dps"), "o2": extras.link_info(self, "o2")},
                "follow_agent": self.settings.get("follow_agent", False),
                "popouts": sorted({(c.get("diag") or {}).get("solo") for c in self.clients.values() if (c.get("diag") or {}).get("solo")}),
                "frame": self.frame, "user_name": __import__("config").USER_NAME,
                "sync": self.sync.info()["status"] | {"project": (self.sync.active().name if self.sync.active() else None)}}

    def broadcast(self, msg):
        if not self.clients:
            return
        data = json.dumps(msg)
        for ws in list(self.clients):
            if not ws.closed:
                asyncio.ensure_future(self._send(ws, data))

    @staticmethod
    async def _send(ws, data):
        try:
            await ws.send_str(data)
        except Exception:  # noqa: BLE001
            pass

    def broadcast_state(self):
        self.broadcast(self.public_state())

    # ------------------------------------------------------------------ pollers
    async def dps_loop(self):
        prev = {"connected": None, "reachable": None, "output": None, "protection": None, "port": None}
        while True:
            t0 = now()
            r = await self.dps.status()
            t = now()
            if r.get("ok"):
                st = r.get("status") or {}
                self.state["dps"] = {"reachable": True, "connected": True, "status": st, "at": t, "link": extras.link_info(self, "dps")}
                self.hist_dps.append([round(t, 2), st.get("vout"), st.get("iout"), st.get("pout")])
                if self.session:
                    self.session.dps_row(t, st)
                if prev["connected"] is False or prev["port"] not in (None, st.get("port")):
                    self.event("dps_link", "device", text=f"connected: {st.get('port')}"
                               + (" (emulator)" if st.get("emulator") else ""), data={"port": st.get("port"), "emulator": st.get("emulator")})
                if prev["output"] is not None and st.get("output") != prev["output"] and t > self.own_dps_write_until:
                    self.event("dps_change", "device", text=f"output {prev['output']} → {st.get('output')} (not from Bench Journal)",
                               data={"output": st.get("output"), "protection": st.get("protection")})
                if prev["protection"] is not None and st.get("protection") != prev["protection"]:
                    self.event("dps_change", "device", text=f"protection {prev['protection']} → {st.get('protection')}",
                               data={"protection": st.get("protection")})
                prev.update(connected=True, reachable=True, output=st.get("output"),
                            protection=st.get("protection"), port=st.get("port"))
            else:
                reachable = r.get("error") not in ("app_not_running",)
                self.state["dps"] = {"reachable": reachable, "connected": False, "error": r.get("error"),
                                     "message": r.get("message"), "at": t, "link": extras.link_info(self, "dps")}
                if prev["connected"] or (prev["reachable"] and not reachable):
                    self.event("dps_link", "device", text=f"{r.get('error')}: {r.get('message')}")
                prev.update(connected=False, reachable=reachable, output=None, protection=None)
            self.broadcast({"type": "dps", "dps": self.state["dps"]})
            await asyncio.sleep(max(0.05, (0.5 if r.get("ok") else 1.5) - (now() - t0)))

    async def o2_loop(self):
        prev = {"connected": None, "mode": None, "reachable": None}
        while True:
            t0 = now()
            r = await self.o2.status()
            t = now()
            if r.get("ok") and r.get("connected", True):
                self.state["o2"] = {"reachable": True, "connected": True, "status": r, "at": t, "link": extras.link_info(self, "o2")}
                d = r.get("dmm") or {}
                mode = str(r.get("mode") or "")
                if d.get("at") and d.get("at") != self.last_dmm_at and (d.get("age_ms") or 0) < 3000:
                    self.last_dmm_at = d.get("at")
                    self.hist_dmm.append([round(t, 2), d.get("value"), d.get("unit"), d.get("function")])
                    if self.session:
                        self.session.dmm_row(t, d, mode)
                if prev["connected"] is False:
                    self.event("o2_link", "device", text=f"connected: {r.get('port')}", data={"port": r.get("port")})
                if prev["mode"] and mode != prev["mode"] and t > self.own_o2_write_until:
                    self.event("o2_change", "device", text=f"mode {prev['mode']} → {mode}")
                prev.update(connected=True, reachable=True, mode=mode)
                if mode.upper() == "SCOPE" and t - self.last_scope_fetch >= 1.0:
                    self.last_scope_fetch = t
                    asyncio.ensure_future(self.fetch_scope())
            else:
                reachable = r.get("error") != "app_not_running"
                self.state["o2"] = {"reachable": reachable, "connected": False, "error": r.get("error"),
                                    "message": r.get("message"), "app": r.get("app"), "at": t, "link": extras.link_info(self, "o2")}
                if prev["connected"] or (prev["reachable"] and not reachable):
                    self.event("o2_link", "device", text=f"{r.get('error')}: {r.get('message')}")
                prev.update(connected=False, reachable=reachable, mode=None)
            self.broadcast({"type": "o2", "o2": self.state["o2"]})
            await asyncio.sleep(max(0.05, (0.5 if r.get("ok") else 1.5) - (now() - t0)))

    async def fetch_scope(self):
        r = await self.o2.scope()
        if not r.get("ok"):
            self.state["scope"] = {"ok": False, "error": r.get("error"), "message": r.get("message"), "at": now()}
        else:
            chans, full = {}, {}
            for name, c in (r.get("channels") or {}).items():
                if not c:
                    continue
                v = c.get("volts") or []
                dt0 = c.get("dt_s") or 0
                full[name] = {"t": [k * dt0 for k in range(len(v))], "v": v}
                step = max(1, len(v) // 1200)
                dt = c.get("dt_s") or 0
                chans[name] = {"t": [round(k * dt, 12) for k in range(0, len(v), step)], "v": v[::step],
                               "vdiv": c.get("vdiv"), "samples": c.get("samples"), "dt_s": dt}
            st = (self.state["o2"].get("status") or {}).get("scope_state")
            meas = scopemeas.measure_frame({"ok": True, "settings": r.get("scope") or {}, "scope_state": st, "full": full})
            self.scope_full = full
            self.state["scope"] = {"ok": True, "settings": r.get("scope"), "channels": chans, "measure": meas, "at": now()}
        self.broadcast({"type": "scope", "scope": self.state["scope"]})

    # ------------------------------------------------------------------ recordings
    def close_rec(self, rid, source="ui", seconds=None, reason=None):
        rec = self.recs.pop(rid, None)
        if not rec:
            return None
        rec["fh"].close()
        size = os.path.getsize(rec["path"]) if os.path.exists(rec["path"]) else 0
        secs = seconds if seconds is not None else now() - rec["started"]
        data = {"file": rec["path"], "bytes": size, "seconds": round(secs, 1), "mime": rec["mime"], "chunks": rec["seq"], "kind": rec.get("kind", "microscope")}
        if rec.get("kind") == "composite" and self.session:
            # the raw data alongside: chart CSV/PNG for the recorded interval
            lay = rec.get("layout") or {}
            for ch in [x for x in [lay.get("main")] + [p.get("src") for p in lay.get("pips", [])] if x in ("dps", "dmm", "scope")]:
                try:
                    c_csv, c_png = extras.export_chart(self, ch, rec["started"] if ch != "scope" else -1e9, now() if ch != "scope" else 1e9, "composite recording")
                    data[f"{ch}_csv"] = c_csv
                except Exception as e:  # noqa: BLE001
                    data[f"{ch}_error"] = str(e)
        if reason:
            data["reason"] = reason
        self.event("rec_stop", source, data=data)
        self.broadcast_state()
        return data


bench = None


# ====================================================================== HTTP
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


def src_of(request, b):
    a = (b.get("author") or request.headers.get("X-Author") or "").strip()[:40]
    if request.headers.get("X-Bench-UI") == "1":
        return "ui"
    return f"api:{a}" if a else "api"


@web.middleware
async def local_only(request, handler):
    # DNS-rebinding / cross-site guard: only this host name, and no foreign Origin (curl sends none).
    allowed = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
    if request.host not in allowed:
        return jerr(403, "forbidden_host", f"Host {request.host!r} not allowed")
    origin = request.headers.get("Origin")
    if origin and origin not in {f"http://{h}" for h in allowed}:
        return jerr(403, "forbidden_origin", f"Origin {origin!r} not allowed")
    return await handler(request)


async def index(request):
    return web.FileResponse(os.path.join(STATIC, "index.html"), headers={"Cache-Control": "no-store"})


async def api_state(request):
    s = bench.public_state()
    s["ok"] = True
    s["version"] = VERSION
    s["scope"] = ({k: v for k, v in bench.state["scope"].items() if k != "channels"} if bench.state["scope"] else None)
    s["sessions_dir"] = SESSIONS_DIR
    if request.query.get("history"):
        s["history"] = {"dps": list(bench.hist_dps), "dmm": list(bench.hist_dmm)}
    if bench.checklist:
        s["checklist"] = bench.checklist.data
    return web.json_response(s)


# ---- sessions
async def api_session_start(request):
    b = await body(request)
    name = (b.get("name") or "").strip()
    if not name:
        return jerr(400, "no_name", "give the session a name")
    if bench.session:
        return jerr(409, "session_running", f"session '{bench.session.name}' is running: stop it first",
                    session=bench.session.info())
    s = bench.start_session(name, src_of(request, b))
    return web.json_response({"ok": True, "session": s.info()})


async def api_session_stop(request):
    b = await body(request)
    s = bench.stop_session(src_of(request, b))
    if not s:
        return jerr(409, "no_session", "no session is running")
    return web.json_response({"ok": True, "session": s.info()})


async def api_sessions(request):
    return web.json_response({"ok": True, "dir": SESSIONS_DIR, "sessions": list_sessions(),
                              "running": bench.session.id if bench.session else None})


async def api_session_export(request):
    b = await body(request)
    sid = b.get("id") or (bench.session.id if bench.session else bench.last_session_id)
    if not sid:
        ids = [s["id"] for s in list_sessions()]
        sid = ids[0] if ids else None
    if not sid:
        return jerr(409, "no_session", "no session to export")
    try:
        folder = safe_join(SESSIONS_DIR, sid) if os.path.isdir(os.path.join(SESSIONS_DIR, sid)) else \
            (bench.session.folder if bench.session and bench.session.id == sid else safe_join(bench.sync.session_base() or SESSIONS_DIR, sid))
    except ValueError as e:
        return jerr(400, "bad_id", str(e))
    if not os.path.isfile(os.path.join(folder, "session.json")):
        return jerr(404, "not_found", f"no session {sid}")
    if bench.session and bench.session.id == sid:
        bench.session.write_json()
    try:
        proj = bench.sync.active()
        out_root = os.path.join(proj.folder, "reports") if proj and folder.startswith(proj.folder + os.sep) else None
        res = await asyncio.get_running_loop().run_in_executor(None, report.export, folder, out_root)
    except Exception as e:  # noqa: BLE001
        log.exception("export failed")
        return jerr(500, "export_failed", f"{type(e).__name__}: {e}")
    bench.event("export", src_of(request, b), text=res["dir"], data=res, need_session=True)
    return web.json_response(res)


async def api_events(request):
    """Events of the running session (or ?id=<session folder name>), oldest first. ?limit=N keeps the last N."""
    sid = request.query.get("id") or (bench.session.id if bench.session else None)
    if not sid:
        return web.json_response({"ok": True, "session": None, "events": []})
    try:
        p = safe_join(SESSIONS_DIR, sid, "events.jsonl")
    except ValueError as e:
        return jerr(400, "bad_id", str(e))
    evs = []
    if os.path.isfile(p):
        with open(p, encoding="utf-8") as f:
            for line in f:
                try:
                    evs.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    lim = int(request.query.get("limit", "500"))
    return web.json_response({"ok": True, "session": sid, "events": evs[-lim:]})


# ---- notes / markers
async def api_note(request):
    b = await body(request)
    text = (b.get("text") or "").strip()
    if not text:
        return jerr(400, "empty", "note text is empty")
    src = src_of(request, b)
    bench.ensure_session(src, "note")
    ev = bench.event("note", src, text=text[:4000])
    return web.json_response({"ok": True, "event": ev})


async def api_marker(request):
    b = await body(request)
    label = (b.get("label") or b.get("text") or "marker").strip()[:200]
    src = src_of(request, b)
    bench.ensure_session(src, "marker")
    ev = bench.event("marker", src, text=label)
    return web.json_response({"ok": True, "event": ev})


# ---- microscope
async def api_snapshot(request):
    b = await body(request)
    cams = [ws for ws, c in bench.clients.items() if c.get("camera") and not ws.closed]
    if not cams:
        return jerr(409, "no_camera_tab", "no Bench Journal tab has a live microscope view open")
    cams.sort(key=lambda w: bench.clients[w].get("since", 0), reverse=True)
    rid = secrets.token_hex(6)
    fut = asyncio.get_running_loop().create_future()
    bench.pending_snaps[rid] = (fut, src_of(request, b), (b.get("label") or "").strip()[:200])
    await Bench._send(cams[0], json.dumps({"type": "snapshot_request", "id": rid, "label": b.get("label") or ""}))
    try:
        ev = await asyncio.wait_for(fut, 12)
    except asyncio.TimeoutError:
        return jerr(504, "timeout", "the browser tab did not send a snapshot within 12 s")
    finally:
        bench.pending_snaps.pop(rid, None)
    return web.json_response({"ok": True, "event": ev, "file": ev["data"]["file"]})


async def api_clients(request):
    """Open Bench Journal pages: shell (browser/tauri), solo panel, camera state, recorder support."""
    out = [{"camera": c.get("camera"), "device": c.get("device"), "since": c.get("since"), **(c.get("diag") or {})}
           for c in bench.clients.values()]
    return web.json_response({"ok": True, "clients": out})


async def api_record(request):
    """Agent API: ask the tab with the live microscope to start or stop recording."""
    b = await body(request)
    action = b.get("action")
    if action not in ("start", "stop"):
        return jerr(400, "bad_action", "action must be start or stop")
    cams = [ws for ws, c in bench.clients.items() if c.get("camera") and not ws.closed]
    if not cams:
        return jerr(409, "no_camera_tab", "no Bench Journal window has a live microscope view open")
    cams.sort(key=lambda w: bench.clients[w].get("since", 0), reverse=True)
    await Bench._send(cams[0], json.dumps({"type": "record_request", "action": action, "author": src_of(request, b)}))
    return web.json_response({"ok": True, "sent": action})


async def api_camera(request):
    """Ask open pages to start/stop their microscope camera (?shell=tauri pages first). Used by tests and agents."""
    b = await body(request)
    action = b.get("action")
    if action not in ("start", "stop"):
        return jerr(400, "bad_action", "action must be start or stop")
    targets = [ws for ws, c in bench.clients.items() if not ws.closed and (c.get("diag") or {}).get("shell") == (b.get("shell") or "tauri")]
    for ws in targets:
        await Bench._send(ws, json.dumps({"type": "camera_request", "action": action}))
    return web.json_response({"ok": True, "sent_to": len(targets)})


async def api_upload_image(request):
    data = await request.read()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return jerr(400, "not_png", "body must be a PNG")
    rid = request.query.get("req")
    pending = bench.pending_snaps.get(rid) if rid else None
    src = pending[1] if pending else ("ui" if request.headers.get("X-Bench-UI") == "1" else "api")
    label = pending[2] if pending else (request.query.get("label") or "").strip()[:200]
    s = bench.ensure_session(src, "microscope snapshot")
    name = datetime.now().strftime("snap_%H%M%S_%f")[:-3] + ".png"
    path = s.path("images", name)
    with open(path, "wb") as f:
        f.write(data)
    s.counts["images"] += 1
    ev = bench.event("snapshot", src, text=label or None,
                     data={"file": path, "bytes": len(data), "device": request.query.get("device"),
                           "w": request.query.get("w"), "h": request.query.get("h")})
    if pending and not pending[0].done():
        pending[0].set_result(ev)
    return web.json_response({"ok": True, "file": path, "event": ev})


async def api_rec_start(request):
    b = await body(request)
    mime = (b.get("mime") or "video/webm")[:100]
    ext = "mp4" if "mp4" in mime else "webm"
    src = src_of(request, b)
    s = bench.ensure_session(src, "microscope recording")
    rid = secrets.token_hex(6)
    kind = "composite" if b.get("kind") == "composite" else "microscope"
    path = s.path("video", datetime.now().strftime("composite_%H%M%S" if kind == "composite" else "rec_%H%M%S") + f"_{rid[:4]}.{ext}")
    bench.recs[rid] = {"fh": open(path, "wb"), "path": path, "file": path, "seq": 0, "mime": mime, "started": now(), "kind": kind,
                       "layout": b.get("layout")}
    s.counts["videos"] += 1
    bench.event("rec_start", src, text=f"{kind} recording", data={"file": path, "mime": mime, "device": b.get("device"), "kind": kind, "layout": b.get("layout")})
    bench.broadcast_state()
    return web.json_response({"ok": True, "rec": rid, "file": path})


async def api_rec_chunk(request):
    rid = request.query.get("rec")
    rec = bench.recs.get(rid)
    if not rec:
        return jerr(404, "no_recording", "unknown or finished recording")
    seq = int(request.query.get("seq", "-1"))
    if seq != rec["seq"]:
        return jerr(409, "bad_seq", f"expected chunk {rec['seq']}, got {seq}")
    rec["fh"].write(await request.read())
    rec["fh"].flush()
    rec["seq"] += 1
    return web.json_response({"ok": True, "seq": seq})


async def api_rec_stop(request):
    b = await body(request)
    d = bench.close_rec(b.get("rec"), source=src_of(request, b), seconds=b.get("seconds"))
    if not d:
        return jerr(404, "no_recording", "unknown or finished recording")
    return web.json_response({"ok": True, **d})


# ---- DPS (writes only through the app; the app enforces its guards)
def dps_val(r, k):
    if k in r:
        return r[k]
    return (r.get("status") or {}).get(k)


async def api_dps_set(request):
    b = await body(request)
    v, i = b.get("v"), b.get("i")
    try:
        v = None if v in (None, "") else float(v)
        i = None if i in (None, "") else float(i)
    except (TypeError, ValueError):
        return jerr(400, "bad_value", "V and I must be numbers")
    if v is None and i is None:
        return jerr(400, "bad_value", "give V and/or I")
    src = src_of(request, b)
    req = {"v": v, "i": i}
    req_txt = "set " + " ".join(f"{k.upper()}={x:g}" for k, x in req.items() if x is not None)
    g = guards.check_setpoints(v, i)
    if g:
        r = {"ok": False, "cmd": "set", "error": g[0], "message": g[1], "guard": "server"}
        bench.event("dps_refused", src, data={"request": req_txt, "error": g[0], "message": g[1]})
        return web.json_response(r, status=409)
    async with bench.dps_lock:
        r = await bench.dps.set(v, i)
    if r.get("ok"):
        bench.event("dps_set", src, text=(b.get("label") or "")[:80] or None,
                    data={**req, "vset": dps_val(r, "vset"), "iset": dps_val(r, "iset")})
    else:
        bench.event("dps_refused", src, data={"request": req_txt, "error": r.get("error"), "message": r.get("message")})
    return web.json_response(r, status=200 if r.get("ok") else 409)


async def api_dps_prepare_on(request):
    """Fresh read-back for the confirm dialog. Returns a token the ON call must present (30 s)."""
    r = await bench.dps.status()
    if not r.get("ok"):
        return web.json_response(r, status=409)
    st = r["status"]
    g = guards.check_on_readback(st)
    if g:
        return jerr(409, g[0], g[1], status=st, guard="server")
    tok = secrets.token_hex(8)
    bench.on_tokens = {k: v for k, v in bench.on_tokens.items() if v["exp"] > now()}
    bench.on_tokens[tok] = {"vset": st.get("vset"), "iset": st.get("iset"), "port": st.get("port"), "exp": now() + 30}
    return web.json_response({"ok": True, "token": tok, "status": st, "expires_s": 30})


async def api_dps_on(request):
    b = await body(request)
    src = src_of(request, b)
    tok = bench.on_tokens.pop(b.get("token") or "", None)
    if not tok or tok["exp"] < now():
        return jerr(409, "no_confirmation", "ON needs a fresh confirmation (POST /api/dps/prepare_on, then confirm within 30 s)")
    async with bench.dps_lock:
        r = await bench.dps.status()
        if not r.get("ok"):
            bench.event("dps_refused", src, data={"request": "on", "error": r.get("error"), "message": r.get("message")})
            return web.json_response(r, status=409)
        st = r["status"]
        if (st.get("port") != tok["port"] or abs((st.get("vset") or 0) - (tok["vset"] or 0)) > 1e-3
                or abs((st.get("iset") or 0) - (tok["iset"] or 0)) > 1e-4):
            msg = (f"setpoints changed since you confirmed (confirmed {tok['vset']} V / {tok['iset']} A on {tok['port']}, "
                   f"now {st.get('vset')} V / {st.get('iset')} A on {st.get('port')}); output not switched on")
            bench.event("dps_refused", src, data={"request": "on", "error": "changed", "message": msg})
            return jerr(409, "changed", msg)
        bench.own_dps_write_until = now() + 15
        r = await bench.dps.on()
        bench.own_dps_write_until = now() + 1.5
    if not r.get("ok"):
        bench.event("dps_refused", src, data={"request": "on", "error": r.get("error"), "message": r.get("message")})
        return web.json_response(r, status=409)
    vs, is_ = dps_val(r, "vset"), dps_val(r, "iset")
    if vs is not None and is_ is not None and (abs(vs - tok["vset"]) > 1e-3 or abs(is_ - tok["iset"]) > 1e-4):
        off = await bench.dps.off()
        msg = f"device reported {vs} V / {is_} A at ON, not the confirmed {tok['vset']} V / {tok['iset']} A: switched OFF again"
        bench.event("dps_refused", src, data={"request": "on", "error": "readback_differs", "message": msg, "off": off.get("ok")})
        return jerr(409, "readback_differs", msg)
    bench.event("dps_on", src, data={"vset": vs, "iset": is_, "port": st.get("port"), "emulator": st.get("emulator")})
    return web.json_response(r)


async def api_dps_off(request):
    b = await body(request)
    bench.own_dps_write_until = now() + 10
    r = await bench.dps.off()
    bench.own_dps_write_until = now() + 1.5  # deliberately not behind dps_lock: OFF never waits for another write
    if r.get("ok"):
        bench.event("dps_off", src_of(request, b), data={"reply": {k: v for k, v in r.items() if k != "status"}})
    else:
        bench.event("dps_refused", src_of(request, b), data={"request": "off", "error": r.get("error"), "message": r.get("message")})
    return web.json_response(r, status=200 if r.get("ok") else 409)


async def api_dps_protect(request):
    b = await body(request)
    which = str(b.get("which") or "").lower()
    if which not in ("ovp", "ocp", "opp", "otp", "lvp"):
        return jerr(400, "bad_request", "which must be ovp, ocp, opp, otp or lvp")
    try:
        v = float(b.get("value"))
    except (TypeError, ValueError):
        return jerr(400, "bad_value", "value must be a number")
    unit = {"ovp": "V", "ocp": "A", "opp": "W", "otp": "°C", "lvp": "V"}[which]
    g = guards.check_protect(which, v) or guards.check_protect_sanity(which, v, (bench.state["dps"].get("status") or {}))
    if g:
        return _guard_refusal(request, b, "protect", g, f"{which.upper()} → {v:g} {unit}")
    return await _dps_write_b(request, b, {"cmd": "protect", "which": which, "value": v}, f"{which.upper()} → {v:g} {unit}")


async def api_dps_preset_save(request):
    b = await body(request)
    try:
        n, v, i = int(b.get("n")), float(b.get("v")), float(b.get("i"))
    except (TypeError, ValueError):
        return jerr(400, "bad_value", "n, v and i must be numbers")
    g = guards.check_preset(n, v, i)
    if g:
        return _guard_refusal(request, b, "preset_save", g, f"save M{n} = {v:g} V / {i:g} A")
    return await _dps_write_b(request, b, {"cmd": "preset_save", "n": n, "v": v, "i": i}, f"save M{n} = {v:g} V / {i:g} A")


async def api_dps_metering(request):
    b = await body(request)
    on = bool(b.get("on"))
    return await _dps_write_b(request, b, {"cmd": "metering", "on": on}, "Ah/Wh counter " + ("started (reset)" if on else "stopped"))


async def api_dps_device(request):
    b = await body(request)
    what = b.get("what")
    if what not in ("brightness", "volume"):
        return jerr(400, "bad_request", "what must be brightness or volume")
    try:
        v = int(b.get("value"))
    except (TypeError, ValueError):
        return jerr(400, "bad_value", "value must be an integer")
    g = guards.check_device(what, v)
    if g:
        return _guard_refusal(request, b, what, g, f"{what} → {v}")
    return await _dps_write_b(request, b, {"cmd": what, "value": v}, f"{what} → {v}")


def _guard_refusal(request, b, cmd, g, label):
    bench.event("dps_refused", src_of(request, b), data={"request": label, "error": g[0], "message": g[1]})
    return web.json_response({"ok": False, "cmd": cmd, "error": g[0], "message": g[1], "guard": "server"}, status=409)


async def _dps_write_b(request, b, req, label, event_type="dps_config"):
    src = src_of(request, b)
    async with bench.dps_lock:
        r = await bench.dps.call(req)
    if r.get("ok"):
        bench.event(event_type, src, text=label, data={k: v for k, v in r.items() if k not in ("ok", "cmd")})
    else:
        bench.event("dps_refused", src, data={"request": label, "error": r.get("error"), "message": r.get("message")})
    return web.json_response(r, status=200 if r.get("ok") else 409)


# ---- 2C23T
async def _o2_write(request, b, req, label):
    """2C23T write behind the 'enable control' gate; serialized; device read-back is in the app's reply."""
    if not bench.o2_control:
        return jerr(403, "read_only", "2C23T control is off: turn on 'enable control' first")
    src = src_of(request, b)
    bench.own_o2_write_until = now() + 25
    async with bench.o2_lock:
        r = await bench.o2.call(req)
    bench.own_o2_write_until = now() + 1.5
    if r.get("ok"):
        bench.event("o2_set", src, text=label, data={k: v for k, v in r.items() if k not in ("ok", "cmd", "tables", "reading")})
    else:
        bench.event("o2_refused", src, data={"request": label, "error": r.get("error"), "message": r.get("message")})
    return web.json_response(r, status=200 if r.get("ok") else 409)


async def api_o2_dmm(request):
    b = await body(request)
    what = str(b.get("what") or "")
    return await _o2_write(request, b, {"cmd": "dmmset", "what": what, "value": b.get("value")}, f"DMM {what} → {b.get('value')}")


async def api_o2_scope(request):
    b = await body(request)
    req = {"cmd": "scopeset", **{k: b[k] for k in ("what", "ch", "value", "mode", "src", "edge", "level") if k in b}}
    lab = " ".join(str(b[k]) for k in ("what", "ch", "value", "mode", "src", "edge", "level") if k in b)
    return await _o2_write(request, b, req, f"scope {lab}")


async def api_o2_gen(request):
    b = await body(request)
    action = str(b.get("action") or "state")
    req = {"cmd": "gen", "action": action}
    if "value" in b:
        req["value"] = b["value"]
    if action == "state":
        r = await bench.o2.call(req)
        return web.json_response(r, status=200 if r.get("ok") else 409)
    return await _o2_write(request, b, req, f"generator {action}" + (f" → {b['value']}" if "value" in b else ""))


# ---- 2C23T
async def api_o2_control(request):
    b = await body(request)
    bench.o2_control = bool(b.get("enabled"))
    bench.event("o2_control", src_of(request, b), text="control enabled" if bench.o2_control else "read-only",
                need_session=True)
    bench.broadcast_state()
    return web.json_response({"ok": True, "enabled": bench.o2_control})


async def api_o2_mode(request):
    b = await body(request)
    mode = str(b.get("mode") or "").lower()
    if mode not in ("dmm", "scope", "gen"):
        return jerr(400, "bad_mode", "mode must be dmm, scope or gen")
    if not bench.o2_control:
        return jerr(403, "read_only", "2C23T control is off: turn on 'enable control' first")
    src = src_of(request, b)
    bench.own_o2_write_until = now() + 25
    async with bench.o2_lock:
        r = await bench.o2.mode(mode)
    bench.own_o2_write_until = now() + 1.5
    if r.get("ok"):
        bench.event("o2_mode", src, text=f"mode → {r.get('mode')}", data={"mode": r.get("mode"), "confirmed": r.get("confirmed")})
    else:
        bench.event("o2_refused", src, data={"request": f"mode {mode}", "error": r.get("error"), "message": r.get("message")})
    return web.json_response(r, status=200 if r.get("ok") else 409)


async def api_o2_capture(request):
    """Read-only on the device: asks the app to write its CSV/PNG of the last waveform."""
    b = await body(request)
    src = src_of(request, b)
    s = bench.ensure_session(src, "scope capture")
    stem = datetime.now().strftime("scope_%H%M%S")
    csv_p, png_p = s.path("scope", stem + ".csv"), s.path("scope", stem + ".png")
    async with bench.o2_lock:
        r = await bench.o2.scope(csv=csv_p, png=png_p)
    if not r.get("ok"):
        bench.event("o2_refused", src, data={"request": "scope capture", "error": r.get("error"), "message": r.get("message")})
        return web.json_response(r, status=409)
    sc = r.get("scope") or {}
    summary = (f"TB {sc.get('timebase')}, CH1 {sc.get('ch1_vdiv')}/div {sc.get('ch1_freq_hz')} Hz {sc.get('ch1_vpp_v')} Vpp"
               + (f", CH2 {sc.get('ch2_vdiv')}/div" if sc.get("ch2_enabled") else ""))
    s.counts["scope"] += 1
    meas = (bench.state.get("scope") or {}).get("measure")
    label = (b.get("label") or "").strip()[:200]
    ev = bench.event("o2_capture", src, text=(label + " — " if label else "") + scopemeas.text(meas),
                     data={"csv": r.get("csv"), "png": r.get("png"), "summary": summary, "scope": sc, "measure": meas})
    write_scope_meas(s, meas, f"capture {os.path.basename(png_p)}", label)
    return web.json_response({"ok": True, "csv": r.get("csv"), "png": r.get("png"), "event": ev})


def write_scope_meas(s, meas, event, label=""):
    """Append the per-channel scope readouts to <session>/scope_measurements.csv."""
    import csv as _csv
    if not s or not meas:
        return
    p = s.path("scope_measurements.csv")
    new = not os.path.exists(p)
    with open(p, "a", newline="", encoding="utf-8") as f:
        w = _csv.writer(f)
        if new:
            w.writerow(scopemeas.CSV_HEADER)
        for row in scopemeas.csv_rows(meas, iso(), s.t_rel(now()), event, label):
            w.writerow(row)


async def api_o2_measure(request):
    sc = bench.state.get("scope") or {}
    if not sc.get("ok"):
        return jerr(409, "no_scope", sc.get("message") or "no scope frame yet (is the 2C23T in scope mode?)")
    return web.json_response({"ok": True, "at": sc.get("at"), "age_s": round(now() - (sc.get("at") or 0), 2),
                              "settings": sc.get("settings"), "measure": sc.get("measure")})


# ---- checklist (reads instrument state only; no instrument writes anywhere in here)
async def api_checklist(request):
    return web.json_response({"ok": True, "definition": bench.checklist_def,
                              "state": bench.checklist.data if bench.checklist else None,
                              "session": bench.session.id if bench.session else None})


def _need_checklist():
    if not bench.checklist:
        raise web.HTTPConflict(text=json.dumps({"ok": False, "error": "no_session",
                                                "message": "start a session first: the checklist is recorded into it"}),
                               content_type="application/json")
    return bench.checklist


async def api_checklist_step(request):
    b = await body(request)
    cs = _need_checklist()
    try:
        st, _ = ckl.find(bench.checklist_def, b.get("step"))
    except KeyError as e:
        return jerr(404, "not_found", str(e))
    s = cs.step(st["id"])
    src = src_of(request, b)
    changes = []
    if "done" in b and bool(b["done"]) != s["done"]:
        s["done"] = bool(b["done"])
        changes.append("done" if s["done"] else "un-ticked")
    if "verdict" in b:
        v = b["verdict"] or None
        if v not in ckl.VERDICTS:
            return jerr(400, "bad_verdict", "verdict must be pass, fail, skip or null")
        if v != s["verdict"]:
            s["verdict"] = v
            changes.append(f"verdict {v or 'cleared'}")
    if "note" in b and (b["note"] or "").strip() != s["note"]:
        s["note"] = (b["note"] or "").strip()[:2000]
        changes.append(f"note: {s['note']}" if s["note"] else "note cleared")
    if not changes:
        return web.json_response({"ok": True, "step": s, "unchanged": True})
    cs.save()
    bench.event("checklist", src, text=f"{st['id']} {st['title']}: " + "; ".join(changes),
                data={"step": st["id"], "done": s["done"], "verdict": s["verdict"], "note": s["note"]})
    bench.broadcast({"type": "checklist", "state": cs.data})
    return web.json_response({"ok": True, "step": s})


async def api_checklist_reading(request):
    b = await body(request)
    cs = _need_checklist()
    try:
        st, c = ckl.find(bench.checklist_def, b.get("step"), b.get("check"))
    except KeyError as e:
        return jerr(404, "not_found", str(e))
    src = src_of(request, b)
    try:
        if b.get("source", "live") == "live":
            if not c.get("reading"):
                return jerr(400, "manual_only", "this check has no instrument reading: type the value")
            raw = ckl.live_reading(c["reading"], bench.state, now())
            if c.get("require_rel") and not raw.get("rel"):
                return jerr(409, "leads_not_nulled", "the 2C23T REL is off: null the leads first (the pass limit assumes nulled leads)",
                            reading=raw)
            val = ckl.convert(raw["value"], raw["unit"], c["unit"])
            origin = {"source": c["reading"], **raw}
        else:
            val = float(b.get("value"))
            if b.get("unit") and b["unit"] != c["unit"]:
                val = ckl.convert(val, b["unit"], c["unit"])
            origin = {"source": "manual"}
    except (TypeError, ValueError) as e:
        return jerr(409, "reading_refused", str(e))
    try:
        rec, _ = cs.record(st["id"], c["id"], round(val, 9), c["unit"], origin)
    except ValueError as e:
        return jerr(409, "reading_refused", str(e))
    lim = c.get("expect_text") or ""
    rel = f" (Δ {rec['compared']:.4g} {c['unit']} vs {c['relative_to']})" if c.get("relative_to") else ""
    bench.event("checklist", src,
                text=f"{st['id']} {c['label']}: {val:.6g} {c['unit']}{rel} [{origin['source']}] → {rec['verdict'] or 'recorded'} (expect {lim})",
                data={"step": st["id"], "check": c["id"], "value": val, "unit": c["unit"], "verdict": rec["verdict"],
                      "compared": rec["compared"], "expect": {k: c.get(k) for k in ("nominal", "min", "max", "expect_text")},
                      "origin": origin})
    bench.broadcast({"type": "checklist", "state": cs.data})
    return web.json_response({"ok": True, "check": rec})


# ---- files from session folders (for thumbnails in the UI)
async def files(request):
    sid = request.match_info["sid"]
    base = bench.session.folder.rsplit(os.sep, 1)[0] if bench.session and bench.session.id == sid else SESSIONS_DIR
    try:
        p = safe_join(base, sid, request.match_info["path"])
    except ValueError:
        raise web.HTTPForbidden()
    if not os.path.isfile(p):
        raise web.HTTPNotFound()
    return web.FileResponse(p)


# ---- websocket
async def ws_handler(request):
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 20)
    await ws.prepare(request)
    bench.clients[ws] = {"camera": False, "since": now()}
    st = bench.public_state()
    st["history"] = {"dps": list(bench.hist_dps), "dmm": list(bench.hist_dmm)}
    st["scope"] = bench.state["scope"]
    await ws.send_str(json.dumps(st))
    await ws.send_str(json.dumps({"type": "overlays", **extras.overlay_payload(bench)}))
    await ws.send_str(json.dumps({"type": "chart_marks", **extras.chart_marks(bench)}))
    for chart, cur in bench.cursors.items():
        await ws.send_str(json.dumps({"type": "chart_cursor", "chart": chart, "cursor": cur}))
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                m = json.loads(msg.data)
            except json.JSONDecodeError:
                continue
            if m.get("type") == "camera":
                bench.clients[ws].update(camera=bool(m.get("live")), device=m.get("device"), since=now())
                if m.get("live") and m.get("w"):
                    nf = {"camera": m.get("device"), "w": int(m["w"]), "h": int(m["h"])}
                    if nf != bench.frame:
                        bench.frame = nf
                        extras.broadcast_overlays(bench)
                bench.broadcast_state()
            elif m.get("type") == "diag":
                bench.clients[ws]["diag"] = {k: m.get(k) for k in ("ua", "shell", "solo", "mp4", "webm", "media", "cams", "camera", "error", "rec")}
            elif m.get("type") == "comp_stats":
                bench.clients[ws]["comp"] = {k: m.get(k) for k in ("fps", "target", "reduced", "w", "h", "recording", "mode")}
            elif m.get("type") == "shell_snapshot_done":
                f = bench.pending_frames.get("shell_" + str(m.get("id")))
                if f and not f.done():
                    f.set_result({"ok": bool(m.get("ok")), **(m.get("result") or {}), **({"error": "snapshot_failed", "message": m.get("error")} if not m.get("ok") else {})})
            elif m.get("type") == "snapshot_failed":
                p = bench.pending_snaps.get(m.get("id"))
                if p and not p[0].done():
                    p[0].set_exception(asyncio.TimeoutError())
    finally:
        bench.clients.pop(ws, None)
        bench.broadcast_state()
    return ws


async def on_startup(app):
    global bench
    bench = Bench()
    app["bench"] = bench
    await extras.apply_backend(bench, "dps")
    await extras.apply_backend(bench, "o2")
    async def sync_loop():
        while True:
            await asyncio.sleep(1)
            try:
                await bench.sync.tick()
            except Exception:  # noqa: BLE001
                log.exception("sync tick")
    app["tasks"] = [asyncio.ensure_future(sync_loop()), asyncio.ensure_future(bench.dps_loop()), asyncio.ensure_future(bench.o2_loop()),
                    asyncio.ensure_future(extras.auto_connect_loop(bench)), asyncio.ensure_future(extras.overlay_expiry_loop(bench))]
    log.info("Bench Journal %s on http://%s:%d  sessions: %s  reports: %s", VERSION, HOST, PORT, SESSIONS_DIR, report.REPORT_DIR)


async def on_shutdown(app):
    for t in app["tasks"]:
        t.cancel()
    if bench and bench.session:
        bench.stop_session("server")
    for f in (bench.dps, bench.o2):
        try:
            await f.backend.release()
        except Exception:  # noqa: BLE001
            pass
    for ws in list(bench.clients):
        await ws.close()


def make_app():
    app = web.Application(middlewares=[local_only], client_max_size=64 * 1024 * 1024)
    r = app.router
    r.add_get("/", index)
    r.add_get("/ws", ws_handler)
    r.add_get("/api/state", api_state)
    r.add_post("/api/session/start", api_session_start)
    r.add_post("/api/session/stop", api_session_stop)
    r.add_post("/api/session/export", api_session_export)
    r.add_get("/api/sessions", api_sessions)
    r.add_get("/api/events", api_events)
    r.add_post("/api/note", api_note)
    r.add_post("/api/marker", api_marker)
    r.add_post("/api/snapshot", api_snapshot)
    r.add_post("/api/upload/image", api_upload_image)
    r.add_get("/api/clients", api_clients)
    r.add_post("/api/record", api_record)
    r.add_post("/api/camera", api_camera)
    r.add_post("/api/rec/start", api_rec_start)
    r.add_post("/api/rec/chunk", api_rec_chunk)
    r.add_post("/api/rec/stop", api_rec_stop)
    r.add_post("/api/dps/set", api_dps_set)
    r.add_post("/api/dps/prepare_on", api_dps_prepare_on)
    r.add_post("/api/dps/on", api_dps_on)
    r.add_post("/api/dps/off", api_dps_off)
    r.add_post("/api/dps/protect", api_dps_protect)
    r.add_post("/api/dps/preset/save", api_dps_preset_save)
    r.add_post("/api/dps/metering", api_dps_metering)
    r.add_post("/api/dps/device", api_dps_device)
    r.add_post("/api/o2/dmm", api_o2_dmm)
    r.add_post("/api/o2/scope", api_o2_scope)
    r.add_post("/api/o2/gen", api_o2_gen)
    r.add_post("/api/o2/control", api_o2_control)
    r.add_post("/api/o2/mode", api_o2_mode)
    r.add_post("/api/o2/capture", api_o2_capture)
    r.add_get("/api/o2/measure", api_o2_measure)
    r.add_get("/api/checklist", api_checklist)
    r.add_post("/api/checklist/step", api_checklist_step)
    r.add_post("/api/checklist/reading", api_checklist_reading)
    extras.add_routes(r)
    r.add_get("/files/{sid}/{path:.*}", files)
    r.add_static("/static/", STATIC)
    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    web.run_app(make_app(), host=HOST, port=PORT, access_log=None, print=None)
