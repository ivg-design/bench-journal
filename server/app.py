"""Bench Journal server: http://127.0.0.1:8787

Polls the DPS-150 and 2C23T through direct serial drivers or app bridges, pushes live state
to the browser over a WebSocket, records sessions to ~/Bench Sessions, and exposes a small localhost
API for agents. See README.md.
"""
import asyncio
import csv
import json
import logging
import math
import os
import secrets
import sys
import time
from collections import deque
from datetime import datetime

from aiohttp import WSMsgType, web

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from api_body import BENCH, body, json_object  # noqa: E402
import checklist as ckl  # noqa: E402
import device_screen  # noqa: E402
import extras  # noqa: E402
import guards  # noqa: E402
import scopemeas  # noqa: E402
import sync as syncmod  # noqa: E402
import overlays as ovl  # noqa: E402
import report  # noqa: E402
from session import SESSIONS_DIR, Session, iso, list_sessions, safe_join  # noqa: E402

HOST = "127.0.0.1"
PORT = int(os.environ.get("BJ_PORT", "8787"))
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "static")
HIST = 1800  # points kept for the live charts (~15 min at 2 Hz); older: session CSV via /api/history
VERSION = "0.8.1"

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
        self.control_epoch = {"o2": 0, "dps": 0}
        self.scope_task = None
        self.lcd_token = None
        self.lcd_baseline_task = None
        self.lcd_import_task = None
        self.lcd_generation = 0
        self.capturing = 0
        self.recs = {}  # rec id -> dict
        self.dps_lock = asyncio.Lock()
        self.o2_lock = asyncio.Lock()
        self.own_dps_write_until = 0.0  # output changes seen before this are our own (no 'device' event)
        self.own_o2_write_until = 0.0
        self.last_dmm_at = None
        self.last_scope_fetch = 0.0
        self.default_checklist = ckl.load_definition()
        self.checklist = None

    @property
    def checklist_def(self):
        return self.checklist.defn if self.checklist else self.default_checklist

    def invalidate_control(self, kind):
        # A queued action must never survive an OFF, release or change of instrument.
        self.control_epoch[kind] += 1
        if kind == "dps":
            self.on_tokens.clear()
        else:
            self.o2_control = False
            self.reset_lcd()
            self.clear_scope()

    def reset_lcd(self):
        self.lcd_generation += 1
        self.lcd_token = None
        if self.lcd_baseline_task:
            self.lcd_baseline_task.cancel()
            self.lcd_baseline_task = None

    def watch_lcd(self, delay=0):
        """One listing per session/connection. Save notifications drive later reads."""
        self.reset_lcd()
        driver = self.o2.backend
        if not self.session or driver is None:
            return
        info = driver.info()
        if not info.get("connected") or not info.get("port") or info.get("emulator"):
            return

        async def arm():
            if delay:
                await asyncio.sleep(delay)
            token = await asyncio.to_thread(device_screen.baseline, info)
            if driver is self.o2.backend and driver.info() == info:
                self.lcd_token = token

        self.lcd_baseline_task = asyncio.create_task(arm())

    def device_lcd(self, ev):
        """A save was observed without our own pending SHOT. Never start a session here."""
        if not self.session or ev["at"] < self.session.started:
            return
        driver = self.o2.backend
        info = driver.info()
        if not info.get("connected") or ev.get("port") != info.get("port") or self.link["o2"].get("released"):
            return
        timestamp = iso(ev["at"])
        token = self.lcd_token
        if self.capturing or token is None:
            # No trustworthy before/after pair, or two saves in the same
            # media refresh. Preserve the observation, never guess a filename.
            self.watch_lcd(delay=6.25 if info.get("mode") == "bench" else 2.25)
            self.event("o2_screen", "device", text="LCD save observed. Cannot identify a unique image.",
                       data={"timestamp": timestamp, "time_source": "observed", "png": None, "saved_on_device": True})
            return
        self.reset_lcd()
        generation = self.lcd_generation
        self.capturing += 1

        async def receive():
            try:
                await import_lcd(self, driver, info, token, "device", timestamp, generation)
            except Exception:
                log.exception("Importing the observed 2C23T screenshot")
            finally:
                self.capturing -= 1

        self.lcd_import_task = asyncio.create_task(receive())

    def refresh_frame(self):
        cams = self.camera_clients()
        frame = self.clients[cams[0]].get("frame", {}) if cams else {}
        if self.frame != frame:
            self.frame = frame
            extras.broadcast_overlays(self)

    def driver_event(self, kind, ev):
        if kind == "o2" and ev.get("type") == "connected":
            self.watch_lcd()
            return
        if kind == "o2" and ev.get("type") == "screen_saved":
            self.device_lcd(ev)
            return
        if kind == "o2" and ev.get("type") == "disconnected":
            current = self.state["o2"]
            port = (current.get("status") or {}).get("port")
            # A late reader callback must not replace a release or a different device.
            if (current.get("error") in ("released", "disconnected") or self.link["o2"].get("released")
                    or (port and ev.get("port") and port != ev["port"])):
                return
            self.invalidate_control("o2")
            message = ev.get("message") or "2C23T serial connection lost"
            self.state["o2"] = {"reachable": True, "connected": False, "error": "disconnected",
                                "message": message, "at": now(), "link": extras.link_info(self, "o2")}
            self.broadcast_state()
            self.event("o2_link", "device", text=f"disconnected: {message}", data=ev, need_session=False)
            return
        if kind == "o2" and ev.get("type") == "dmm":
            link = self.state["o2"]
            status = link.get("status") or {}
            if not link.get("connected") or ev["port"] != status.get("port"):
                return
            # Forward each change directly. A poll can span the entire time
            # the probes were touching, including the return to OPEN.
            ts = ev["at"]
            reading = ev["reading"]
            if self.last_dmm_at == reading["at"]:
                return
            self.record_dmm(ts, reading, "DMM")
            status = dict(status, mode="DMM", dmm=reading, dmm_state=ev["state"])
            self.state["o2"] = dict(link, status=status, at=ts)
            self.broadcast({"type": "o2", "o2": self.state["o2"]})
            return
        if ev.get("type") == "lost":
            self.invalidate_control(kind)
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
            ev["session_id"] = self.session.id
            ev["seq"] = self.session.last_seq + 1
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

    def start_session(self, name, source, definition=None):
        self.session = Session.create(name, meta=self.instrument_meta(), root=self.sync.session_base())
        self.watch_lcd()
        self.last_session_id = self.session.id
        self.checklist = ckl.ChecklistState(self.session.folder, definition or self.default_checklist)
        self.markers, self.annotations, self.levels = [], [], []
        self.broadcast({"type": "chart_marks", "markers": [], "annotations": [], "levels": []})
        self.event("session_start", source, text=name,
                   data={"folder": self.session.folder, "checklist": self.checklist_def["id"], "app_version": VERSION})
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
        self.reset_lcd()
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
                "sync": dict(self.sync.status) | {"project": (self.sync.active().name if self.sync.active() else None)}}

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
            epoch = self.control_epoch["dps"]
            r = await self.dps.status()
            if epoch != self.control_epoch["dps"]:
                continue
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
                    self.invalidate_control("dps")
                    self.event("dps_link", "device", text=f"{r.get('error')}: {r.get('message')}")
                prev.update(connected=False, reachable=reachable, output=None, protection=None)
            self.broadcast({"type": "dps", "dps": self.state["dps"]})
            await asyncio.sleep(max(0.05, (0.5 if r.get("ok") else 1.5) - (now() - t0)))

    def record_dmm(self, ts, reading, mode):
        self.last_dmm_at = reading["at"]
        self.hist_dmm.append([ts, reading.get("value"), reading.get("unit"), reading.get("function"),
                              reading.get("overload"), reading.get("status")])
        if self.session and ts >= self.session.started:
            self.session.dmm_row(ts, reading, mode)

    async def o2_loop(self):
        prev = {"connected": None, "mode": None, "reachable": None}
        while True:
            # A direct port can report open during the handshake or while release
            # waits for the command queue. Only a new connect clears these states.
            link = self.link["o2"]
            offline = self.state["o2"].get("error") in ("released", "disconnected") or link.get("released")
            if link.get("connecting") or (offline and not isinstance(self.o2.backend, extras.Bridge)):
                prev.update(connected=False, mode=None)
                await asyncio.sleep(0.25)
                continue
            t0 = now()
            epoch = self.control_epoch["o2"]
            r = await self.o2.status()
            if epoch != self.control_epoch["o2"]:
                continue
            if (self.state["o2"].get("at") or 0) > t0 and r.get("ok"):
                # A newer streamed sample arrived while this snapshot was in flight.
                # Never rewind the readout or append the poll's older sample again.
                await asyncio.sleep(0.05)
                continue
            t = now()
            if r.get("ok") and r.get("connected", True):
                self.state["o2"] = {"reachable": True, "connected": True, "status": r, "at": t, "link": extras.link_info(self, "o2")}
                d = r.get("dmm") or {}
                mode = str(r.get("mode") or "")
                if (mode.upper() == "DMM" and d.get("at") and d.get("at") != self.last_dmm_at
                        and (d.get("age_ms") or 0) < 3000):
                    self.record_dmm(t, d, mode)
                if prev["connected"] is False:
                    self.event("o2_link", "device", text=f"connected: {r.get('port')}", data={"port": r.get("port")})
                if prev["mode"] and mode != prev["mode"] and t > self.own_o2_write_until:
                    self.event("o2_change", "device", text=f"mode {prev['mode']} → {mode}")
                prev.update(connected=True, reachable=True, mode=mode)
                if mode.upper() != "SCOPE":
                    self.clear_scope()
                elif t - self.last_scope_fetch >= 1.0 and (not self.scope_task or self.scope_task.done()):
                    self.last_scope_fetch = t
                    self.scope_task = asyncio.create_task(self.fetch_scope())
            else:
                self.clear_scope()
                reachable = r.get("error") != "app_not_running"
                self.state["o2"] = {"reachable": reachable, "connected": False, "error": r.get("error"),
                                    "message": r.get("message"), "app": r.get("app"), "at": t, "link": extras.link_info(self, "o2")}
                if prev["connected"]:
                    self.invalidate_control("o2")
                    self.broadcast_state()
                if prev["connected"] or (prev["reachable"] and not reachable):
                    self.event("o2_link", "device", text=f"{r.get('error')}: {r.get('message')}")
                prev.update(connected=False, reachable=reachable, mode=None)
            self.broadcast({"type": "o2", "o2": self.state["o2"]})
            await asyncio.sleep(max(0.05, (0.5 if r.get("ok") else 1.5) - (now() - t0)))

    def clear_scope(self):
        if self.scope_task and not self.scope_task.done():
            self.scope_task.cancel()
        self.scope_task = None
        self.scope_full = {}
        self.last_scope_fetch = 0
        if self.state["scope"] is not None:
            self.state["scope"] = None
            self.broadcast({"type": "scope", "scope": {"ok": False, "error": "no_scope"}})

    @staticmethod
    def scope_data(r):
        full, chans = {}, {}
        for name, c in (r.get("capture_channels") or r.get("channels") or {}).items():
            if not c:
                continue
            v = c.get("volts") or []
            dt = c.get("dt_s") or 0
            full[name] = {"t": [k * dt for k in range(len(v))], "v": v}
            raw = c.get("raw")
            if raw and len(raw) == len(v) and all(type(x) is int and 0 <= x <= 255 for x in raw):
                full[name]["span_counts"] = max(raw) - min(raw)
            step = max(1, math.ceil(len(v) / 1200))
            chans[name] = {"t": [round(k * dt, 12) for k in range(0, len(v), step)], "v": v[::step],
                           "vdiv": c.get("vdiv"), "samples": c.get("samples"), "dt_s": dt}
        meas = scopemeas.measure_frame({"ok": True, "settings": r.get("scope") or {},
                                        "scope_state": r.get("scope_state"), "full": full}) if full else None
        return full, chans, meas

    async def fetch_scope(self):
        r = await self.o2.scope()
        if not r.get("ok"):
            self.scope_full = {}
            self.state["scope"] = {"ok": False, "error": r.get("error"), "message": r.get("message"), "at": now()}
        else:
            r.setdefault("scope_state", (self.state["o2"].get("status") or {}).get("scope_state"))
            self.scope_full, chans, meas = self.scope_data(r)
            self.state["scope"] = {"ok": True, "settings": r.get("scope"), "channels": chans, "measure": meas,
                                   "at": r.get("frame_ts") or now()}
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


TASKS = web.AppKey("tasks", list)


# ====================================================================== HTTP
def jerr(http_status, error, message, **extra):
    return web.json_response({"ok": False, "error": error, "message": message, **extra}, status=http_status)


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
    with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as f:
        page = f.read().replace("__BJ_VERSION__", VERSION)
    return web.Response(text=page, content_type="text/html", headers={"Cache-Control": "no-store"})


async def api_state(request):
    bench = request.app[BENCH]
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
    bench = request.app[BENCH]
    b = await body(request)
    name = b["name"].strip() if isinstance(b.get("name"), str) else ""
    if not name:
        return jerr(400, "no_name", "give the session a name")
    if bench.session:
        return jerr(409, "session_running", f"session '{bench.session.name}' is running: stop it first",
                    session=bench.session.info())
    if b.get("checklist") not in (None, "instruments"):
        return jerr(400, "bad_checklist", "choose instruments or omit checklist for the default")
    definition = ckl.load_definition(ckl.INSTRUMENT_PATH) if b.get("checklist") == "instruments" else None
    s = bench.start_session(name, src_of(request, b), definition)
    return web.json_response({"ok": True, "session": s.info()})


async def api_session_stop(request):
    bench = request.app[BENCH]
    b = await body(request)
    if bench.capturing:
        return jerr(409, "capture_active", "wait for the scope capture to finish")
    if bench.recs and b.get("force") is not True:
        return jerr(409, "recording_active", "stop the recording first to finish saving video")
    s = bench.stop_session(src_of(request, b))
    if not s:
        return jerr(409, "no_session", "no session is running")
    return web.json_response({"ok": True, "session": s.info()})


def session_root(bench):
    return bench.sync.session_base() or SESSIONS_DIR


def session_folder(bench, sid):
    if not isinstance(sid, str) or not sid or sid in (".", "..") or "\0" in sid or os.path.basename(sid) != sid:
        raise ValueError("expected a session folder name")
    root = session_root(bench)
    if os.path.islink(os.path.join(root, sid)):
        raise ValueError("session folder cannot be a symlink")
    return safe_join(root, sid)


def _read_closed_session(folder, sid, default_definition):
    """Read a completed local journal before opening any of its files for append."""
    for entry in os.scandir(folder):
        if entry.is_symlink() or not (entry.is_file() or entry.is_dir()):
            raise ValueError("unexpected session entry")

    def load(name):
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            return json.load(f)

    info = load("session.json")
    if info["id"] != sid or info["running"] is not False or not info["stopped"]:
        raise ValueError("choose a stopped session")
    if not isinstance(info["name"], str) or not math.isfinite(info["started_ts"]):
        raise ValueError("invalid session metadata")
    definition = default_definition
    if os.path.exists(os.path.join(folder, "checklist.json")):
        saved = load("checklist.json")
        if saved["checklist"] == "instruments":
            definition = ckl.load_definition(ckl.INSTRUMENT_PATH)
        if (saved["checklist"], saved["version"]) != (definition["id"], definition["version"]):
            raise ValueError("the original checklist is unavailable")
    checklist = ckl.ChecklistState(folder, definition)
    marks = load("markers.json") if os.path.exists(os.path.join(folder, "markers.json")) else {}
    if not all(isinstance(marks.get(key, []), list) for key in ("markers", "annotations", "levels")):
        raise ValueError("invalid chart metadata")
    seq = count = 0
    with open(os.path.join(folder, "events.jsonl"), encoding="utf-8") as f:
        for line in f:
            event = json.loads(line)
            if event["session_id"] != sid or type(event["seq"]) is not int or event["seq"] <= seq:
                raise ValueError("invalid event sequence")
            seq = event["seq"]
            count += 1
    counts = info["counts"]
    if (not count or count != counts["events"] or event["type"] != "session_stop" or
            not all(type(v) is int and v >= 0 for v in counts.values())):
        raise ValueError("incomplete journal")
    history = deque(maxlen=HIST)
    with open(os.path.join(folder, "dmm.csv"), newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            history.append([datetime.fromisoformat(r["t_iso"]).timestamp(), extras._f(r["value"]),
                            r["unit"], r["function"], r["overload"] == "True", r["status"]])
    return info, checklist, marks, history, seq


async def api_session_resume(request):
    bench = request.app[BENCH]
    b = await body(request)
    sid = b.get("id")
    if bench.session:
        return jerr(409, "session_running", "stop the current session first")
    try:
        folder = session_folder(bench, sid)
        info, checklist, marks, history, seq = await asyncio.to_thread(
            _read_closed_session, folder, sid, bench.default_checklist)
        if bench.session or session_folder(bench, sid) != folder:
            return jerr(409, "session_changed", "the active project or session changed")
        s = Session(info["name"], folder, info["started_ts"], info.get("meta"))
        s.counts.update(info["counts"])
        s.last_seq = seq
        s.write_json()
    except (ValueError, TypeError, KeyError, OSError, csv.Error, OverflowError) as exc:
        return jerr(409, "cannot_resume", str(exc))
    bench.session, bench.last_session_id, bench.checklist = s, s.id, checklist
    bench.watch_lcd()
    bench.markers, bench.annotations, bench.levels = (marks.get(k, []) for k in ("markers", "annotations", "levels"))
    bench.hist_dmm = history
    bench.event("session_resume", src_of(request, b), text="Resumed " + s.name, data={"app_version": VERSION})
    bench.broadcast({**bench.public_state(), "history": {"dps": list(bench.hist_dps), "dmm": list(history)}})
    bench.broadcast({"type": "chart_marks", **extras.chart_marks(bench)})
    return web.json_response({"ok": True, "session": s.info()})


async def api_sessions(request):
    bench = request.app[BENCH]
    root = session_root(bench)
    return web.json_response({"ok": True, "dir": root, "sessions": list_sessions(root),
                              "running": bench.session.id if bench.session else None})


async def api_session_export(request):
    bench = request.app[BENCH]
    b = await body(request)
    sid = b.get("id") or (bench.session.id if bench.session else bench.last_session_id)
    if not sid:
        sessions = list_sessions(session_root(bench))
        if not sessions:
            return jerr(409, "no_session", "no session to export")
        sid = sessions[0]["id"]
    try:
        folder = session_folder(bench, sid)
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
    if bench.session and os.path.realpath(bench.session.folder) == folder:
        bench.event("export", src_of(request, b), text=res["dir"], data=res)
    elif proj and bench.sync.session_base() == proj.folder:
        bench.sync.on_event({"type": "export"})
    return web.json_response(res)


async def api_events(request):
    """Events of the running session (or ?id=<session folder name>), oldest first. ?limit=N keeps the last N."""
    bench = request.app[BENCH]
    sid = request.query.get("id") or (bench.session.id if bench.session else None)
    if not sid:
        return web.json_response({"ok": True, "session": None, "events": []})
    try:
        folder = session_folder(bench, sid)
        p = safe_join(folder, "events.jsonl")
        limit = int(request.query.get("limit", "500"))
        if not 0 <= limit <= sys.maxsize:
            raise ValueError("limit must be a nonnegative integer in range")
    except ValueError as e:
        return jerr(400, "bad_query", str(e))
    evs = deque(maxlen=limit or None)
    if os.path.isfile(os.path.join(folder, "session.json")) and os.path.isfile(p):
        with open(p, encoding="utf-8") as f:
            for line in f:
                try:
                    evs.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    result = {"ok": True, "session": sid, "events": list(evs)}
    if bench.session and bench.session.id == sid:
        result["timeline"] = bench.session.timeline_state()
        result["counts"] = dict(bench.session.counts)
    return web.json_response(result)


# ---- notes / markers
async def api_note(request):
    bench = request.app[BENCH]
    b = await body(request)
    text = b["text"].strip() if isinstance(b.get("text"), str) else ""
    if not text:
        return jerr(400, "empty", "note text is empty")
    src = src_of(request, b)
    bench.ensure_session(src, "note")
    ev = bench.event("note", src, text=text[:4000])
    return web.json_response({"ok": True, "event": ev})


async def api_marker(request):
    bench = request.app[BENCH]
    b = await body(request)
    label = str(b.get("label") or b.get("text") or "marker").strip()[:200]
    src = src_of(request, b)
    bench.ensure_session(src, "marker")
    ev = bench.event("marker", src, text=label)
    return web.json_response({"ok": True, "event": ev})


async def api_edit_entry(request):
    bench = request.app[BENCH]
    b = await body(request)
    s = bench.session
    if not s or s.id != b.get("session_id") or s.started != b.get("started_ts"):
        return jerr(409, "session_changed", "This session is no longer active.")
    seq = b.get("seq")
    if type(seq) is not int or not 1 <= seq <= s.last_seq:
        return jerr(400, "bad_seq", "Expected an event number from the current session.")
    restore = request.match_info["action"] == "restore"
    try:
        entry = s.edit_entry(seq, restore)
    except ValueError as exc:
        return jerr(409, "cannot_edit", str(exc))
    except OSError:
        log.exception("could not update the timeline")
        return jerr(500, "journal_write", "Could not save the timeline. Check the session folder.")
    try:
        s.write_json()
    except OSError:
        # The timeline itself was saved. Export and session stop also refresh these counts.
        log.exception("could not refresh session counts")
    change = {"type": "timeline_changed", "session_id": s.id, "seq": seq,
              "timeline": s.timeline_state(), "counts": dict(s.counts)}
    if s.folder.startswith((bench.sync.session_base() or "\0") + os.sep):
        bench.sync.on_event(change)
    if restore:
        change["restored"] = entry
    bench.broadcast(change)
    return web.json_response({"ok": True, **change})


# ---- microscope
async def api_snapshot(request):
    bench = request.app[BENCH]
    b = await body(request)
    cams = bench.camera_clients()
    if not cams:
        return jerr(409, "no_camera_tab", "no Bench Journal tab has a live microscope view open")
    rid = secrets.token_hex(6)
    fut = asyncio.get_running_loop().create_future()
    bench.pending_snaps[rid] = (fut, src_of(request, b), (b.get("label") or "").strip()[:200])
    await Bench._send(cams[0], json.dumps({"type": "snapshot_request", "id": rid, "label": b.get("label") or ""}))
    try:
        ev = await asyncio.wait_for(fut, 12)
    except asyncio.TimeoutError:
        return jerr(504, "timeout", "the browser tab did not send a snapshot within 12 s")
    except RuntimeError as exc:
        return jerr(409, "snapshot_failed", str(exc))
    finally:
        bench.pending_snaps.pop(rid, None)
    return web.json_response({"ok": True, "event": ev, "file": ev["data"]["file"]})


async def api_clients(request):
    """Open Bench Journal pages: shell (browser/tauri), solo panel, camera state, recorder support."""
    bench = request.app[BENCH]
    out = [{"camera": c.get("camera"), "device": c.get("device"), "since": c.get("since"), **(c.get("diag") or {})}
           for c in bench.clients.values()]
    return web.json_response({"ok": True, "clients": out})


async def api_record(request):
    """Agent API: ask the tab with the live microscope to start or stop recording."""
    bench = request.app[BENCH]
    b = await body(request)
    action = b.get("action")
    if action not in ("start", "stop"):
        return jerr(400, "bad_action", "action must be start or stop")
    cams = bench.camera_clients()
    if not cams:
        return jerr(409, "no_camera_tab", "no Bench Journal window has a live microscope view open")
    await Bench._send(cams[0], json.dumps({"type": "record_request", "action": action, "author": src_of(request, b)}))
    return web.json_response({"ok": True, "sent": action})


async def api_camera(request):
    """Ask open pages to start/stop their microscope camera (?shell=tauri pages first). Used by tests and agents."""
    bench = request.app[BENCH]
    b = await body(request)
    action = b.get("action")
    if action not in ("start", "stop"):
        return jerr(400, "bad_action", "action must be start or stop")
    targets = [ws for ws, c in bench.clients.items() if not ws.closed
               and (c.get("diag") or {}).get("shell") == (b.get("shell") or "tauri")
               and (c.get("diag") or {}).get("solo") in (None, "cam")]
    if action == "start":
        popouts = [ws for ws in targets if bench.clients[ws]["diag"].get("solo") == "cam"]
        targets = popouts or targets
    for ws in targets:
        await Bench._send(ws, json.dumps({"type": "camera_request", "action": action}))
    return web.json_response({"ok": True, "sent_to": len(targets)})


async def api_upload_image(request):
    bench = request.app[BENCH]
    data = await request.read()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return jerr(400, "not_png", "body must be a PNG")
    rid = request.query.get("req")
    pending = bench.pending_snaps.get(rid) if rid else None
    src = pending[1] if pending else ("ui" if request.headers.get("X-Bench-UI") == "1" else "api")
    label = pending[2] if pending else (request.query.get("label") or "").strip()[:200]
    s = bench.ensure_session(src, "microscope snapshot")
    name = datetime.now().strftime("snap_%H%M%S_%f") + ".png"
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
    bench = request.app[BENCH]
    b = await body(request)
    if not isinstance(b.get("mime", ""), str):
        return jerr(400, "bad_mime", "mime must be a string")
    layout = b.get("layout") or {}
    if (not isinstance(layout, dict) or not isinstance(layout.get("pips", []), list)
            or not all(isinstance(p, dict) for p in layout.get("pips", []))):
        return jerr(400, "bad_layout", "expected a composite layout with a list of tiles")
    mime = (b.get("mime") or "video/webm")[:100]
    ext = "mp4" if "mp4" in mime else "webm"
    src = src_of(request, b)
    s = bench.ensure_session(src, "microscope recording")
    rid = secrets.token_hex(6)
    kind = "composite" if b.get("kind") == "composite" else "microscope"
    path = s.path("video", datetime.now().strftime("composite_%H%M%S" if kind == "composite" else "rec_%H%M%S") + f"_{rid}.{ext}")
    bench.recs[rid] = {"fh": open(path, "wb"), "path": path, "file": path, "seq": 0, "mime": mime, "started": now(), "kind": kind,
                       "layout": b.get("layout")}
    s.counts["videos"] += 1
    bench.event("rec_start", src, text=f"{kind} recording", data={"file": path, "mime": mime, "device": b.get("device"), "kind": kind, "layout": b.get("layout")})
    bench.broadcast_state()
    return web.json_response({"ok": True, "rec": rid, "file": path})


async def api_rec_chunk(request):
    bench = request.app[BENCH]
    rid = request.query.get("rec")
    rec = bench.recs.get(rid)
    if not rec:
        return jerr(404, "no_recording", "unknown or finished recording")
    try:
        seq = int(request.query.get("seq", "-1"))
    except ValueError:
        return jerr(400, "bad_seq", "seq must be an integer")
    data = await request.read()
    # Another upload or a stop may have completed while the body was arriving.
    if bench.recs.get(rid) is not rec:
        return jerr(404, "no_recording", "recording finished during upload")
    if seq != rec["seq"]:
        return jerr(409, "bad_seq", f"expected chunk {rec['seq']}, got {seq}")
    rec["fh"].write(data)
    rec["fh"].flush()
    rec["seq"] += 1
    return web.json_response({"ok": True, "seq": seq})


async def api_rec_stop(request):
    bench = request.app[BENCH]
    b = await body(request)
    seconds = b.get("seconds")
    if not isinstance(b.get("rec"), str) or (seconds is not None and
            (type(seconds) not in (int, float) or not 0 <= seconds <= 1e10)):
        return jerr(400, "bad_recording", "expected a recording ID and optional nonnegative seconds")
    d = bench.close_rec(b["rec"], source=src_of(request, b), seconds=seconds)
    if not d:
        return jerr(404, "no_recording", "unknown or finished recording")
    return web.json_response({"ok": True, **d})


# ---- DPS (same guards for direct and bridge writes)
def dps_val(r, k):
    if k in r:
        return r[k]
    return (r.get("status") or {}).get(k)


async def api_dps_set(request):
    bench = request.app[BENCH]
    b = await body(request)
    v, i = b.get("v"), b.get("i")
    try:
        if isinstance(v, bool) or isinstance(i, bool):
            raise ValueError
        v = None if v in (None, "") else float(v)
        i = None if i in (None, "") else float(i)
    except (TypeError, ValueError, OverflowError):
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
    epoch = bench.control_epoch["dps"]
    async with bench.dps_lock:
        if epoch != bench.control_epoch["dps"]:
            return jerr(409, "superseded", "OFF or a link change cancelled the setpoint update")
        r = await bench.dps.set(v, i)
    if r.get("ok"):
        bench.event("dps_set", src, text=(b.get("label") or "")[:80] or None,
                    data={**req, "vset": dps_val(r, "vset"), "iset": dps_val(r, "iset")})
    else:
        bench.event("dps_refused", src, data={"request": req_txt, "error": r.get("error"), "message": r.get("message")})
    return web.json_response(r, status=200 if r.get("ok") else 409)


async def api_dps_prepare_on(request):
    """Fresh read-back for the confirm dialog. Returns a token the ON call must present (30 s)."""
    bench = request.app[BENCH]
    epoch = bench.control_epoch["dps"]
    async with bench.dps_lock:
        r = await bench.dps.status()
        if epoch != bench.control_epoch["dps"]:
            return jerr(409, "superseded", "OFF or a link change cancelled preparation")
        if not r.get("ok"):
            return web.json_response(r, status=409)
        st = r.get("status")
        g = guards.check_on_readback(st)
        if g:
            return jerr(409, g[0], g[1], status=st, guard="server")
        tok = secrets.token_hex(16)
        t = time.monotonic()
        bench.on_tokens = {k: v for k, v in bench.on_tokens.items() if v["exp"] > t}
        bench.on_tokens[tok] = {"vset": st["vset"], "iset": st["iset"], "port": st.get("port"),
                                "exp": t + 30, "epoch": epoch}
    return web.json_response({"ok": True, "token": tok, "status": st, "expires_s": 30})


def _same_setpoints(v, i, tok):
    return (type(v) in (float, int) and type(i) in (float, int)
            and not guards.check_setpoints(v, i)
            and abs(v - tok["vset"]) <= 1e-3 and abs(i - tok["iset"]) <= 1e-4)


async def api_dps_on(request):
    bench = request.app[BENCH]
    b = await body(request)
    src = src_of(request, b)
    key = b.get("token")
    tok = bench.on_tokens.pop(key, None) if isinstance(key, str) else None

    def current():
        return tok and tok["epoch"] == bench.control_epoch["dps"] and time.monotonic() < tok["exp"]

    def refuse(error, message):
        bench.event("dps_refused", src, data={"request": "on", "error": error, "message": message})
        return jerr(409, error, message)

    async with bench.dps_lock:
        if not current():
            return refuse("no_confirmation", "ON needs a fresh confirmation within 30 s")
        r = await bench.dps.status()
        if not current():
            return refuse("no_confirmation", "confirmation expired or cancelled during read-back")
        if not r.get("ok"):
            return refuse(r.get("error"), r.get("message"))
        st = r.get("status")
        g = guards.check_on_readback(st)
        if g:
            return refuse(*g)
        if st.get("port") != tok["port"] or not _same_setpoints(st["vset"], st["iset"], tok):
            return refuse("changed", "setpoints or port changed since confirmation; output not switched on")
        bench.own_dps_write_until = now() + 15
        if isinstance(bench.dps.backend, extras.Bridge):
            r = await bench.dps.on()
        else:
            r = await bench.dps.call({"cmd": "on", "expected_vset": tok["vset"], "expected_iset": tok["iset"],
                                      "expected_port": tok["port"], "expected_until": tok["exp"]})
        bench.own_dps_write_until = now() + 1.5
        if not r.get("ok"):
            bench.event("dps_refused", src, data={"request": "on", "error": r.get("error"), "message": r.get("message")})
            return web.json_response(r, status=409)
        vs, is_ = dps_val(r, "vset"), dps_val(r, "iset")
        if (tok["epoch"] != bench.control_epoch["dps"] or not _same_setpoints(vs, is_, tok)
                or dps_val(r, "output") != "RUN" or dps_val(r, "protection") not in (None, "OK")):
            bench.invalidate_control("dps")
            off = await bench.dps.off()
            confirmed = off.get("ok") and dps_val(off, "output") == "STOP"
            msg = "ON cancelled or read-back differs. " + ("OFF confirmed." if confirmed else
                                                           "OFF unconfirmed. Check the supply immediately.")
            return refuse("readback_differs", msg)
        bench.event("dps_on", src, data={"vset": vs, "iset": is_, "port": st.get("port"), "emulator": st.get("emulator")})
        return web.json_response(r)


async def api_dps_off(request):
    # Never queue OFF behind a write. Invalidate pending confirmations before any I/O.
    bench = request.app[BENCH]
    bench.invalidate_control("dps")
    bench.own_dps_write_until = now() + 10
    r = await bench.dps.off()
    bench.own_dps_write_until = now() + 1.5
    try:
        b = await body(request)
    except web.HTTPBadRequest:
        b = {}  # an optional author is never a prerequisite for OFF
    if r.get("ok") and dps_val(r, "output") != "STOP":
        r = {"ok": False, "error": "no_readback", "message": "OFF unconfirmed. Check the supply immediately."}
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
    g = guards.check_protect(which, b.get("value"))
    if g:
        return _guard_refusal(request, b, "protect", g, which)
    v = float(b["value"])
    unit = {"ovp": "V", "ocp": "A", "opp": "W", "otp": "°C", "lvp": "V"}[which]
    return await _dps_write_b(request, b, {"cmd": "protect", "which": which, "value": v}, f"{which.upper()} → {v:g} {unit}")


async def api_dps_preset_save(request):
    b = await body(request)
    g = guards.check_preset(b.get("n"), b.get("v"), b.get("i"))
    if g:
        return _guard_refusal(request, b, "preset_save", g, "save preset")
    n, v, i = int(float(b["n"])), float(b["v"]), float(b["i"])
    return await _dps_write_b(request, b, {"cmd": "preset_save", "n": n, "v": v, "i": i}, f"save M{n} = {v:g} V / {i:g} A")


async def api_dps_metering(request):
    b = await body(request)
    on = b.get("on")
    if not isinstance(on, bool):
        return jerr(400, "bad_value", "on must be true or false")
    return await _dps_write_b(request, b, {"cmd": "metering", "on": on}, "Ah/Wh counter " + ("started (reset)" if on else "stopped"))


async def api_dps_device(request):
    b = await body(request)
    what = b.get("what")
    if what not in ("brightness", "volume"):
        return jerr(400, "bad_request", "what must be brightness or volume")
    g = guards.check_device(what, b.get("value"))
    if g:
        return _guard_refusal(request, b, what, g, what)
    v = int(float(b["value"]))
    return await _dps_write_b(request, b, {"cmd": what, "value": v}, f"{what} → {v}")


def _guard_refusal(request, b, cmd, g, label):
    bench = request.app[BENCH]
    bench.event("dps_refused", src_of(request, b), data={"request": label, "error": g[0], "message": g[1]})
    return web.json_response({"ok": False, "cmd": cmd, "error": g[0], "message": g[1], "guard": "server"}, status=409)


async def _dps_write_b(request, b, req, label, event_type="dps_config"):
    bench = request.app[BENCH]
    src = src_of(request, b)
    epoch = bench.control_epoch["dps"]
    async with bench.dps_lock:
        if epoch != bench.control_epoch["dps"]:
            return jerr(409, "superseded", "OFF or a link change cancelled the update")
        if req["cmd"] == "protect" and req["which"] in ("ovp", "ocp"):
            current = await bench.dps.status()
            if epoch != bench.control_epoch["dps"]:
                return jerr(409, "superseded", "OFF or a link change cancelled the update")
            if not current.get("ok") or not current.get("status"):
                return jerr(409, "no_readback", "cannot check the current setpoints")
            g = guards.check_protect_sanity(req["which"], req["value"], current["status"])
            if g:
                return _guard_refusal(request, b, "protect", g, label)
        r = await bench.dps.call(req)
    if r.get("ok"):
        bench.event(event_type, src, text=label, data={k: v for k, v in r.items() if k not in ("ok", "cmd")})
    else:
        bench.event("dps_refused", src, data={"request": label, "error": r.get("error"), "message": r.get("message")})
    return web.json_response(r, status=200 if r.get("ok") else 409)


# ---- 2C23T
async def _o2_write(request, b, req, label):
    """2C23T write behind the 'enable control' gate; serialized; device read-back is in the app's reply."""
    bench = request.app[BENCH]
    if not bench.o2_control:
        return jerr(403, "read_only", "2C23T control is off: turn on 'enable control' first")
    src = src_of(request, b)
    epoch = bench.control_epoch["o2"]
    async with bench.o2_lock:
        if not bench.o2_control or epoch != bench.control_epoch["o2"]:
            return jerr(403, "read_only", "2C23T control was disabled while waiting")
        bench.own_o2_write_until = now() + 25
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
    bench = request.app[BENCH]
    b = await body(request)
    action = str(b.get("action") or "state")
    req = {"cmd": "gen", "action": action}
    for key in ("value", "values"):
        if key in b:
            req[key] = b[key]
    if action == "state":
        r = await bench.o2.call(req)
        return web.json_response(r, status=200 if r.get("ok") else 409)
    return await _o2_write(request, b, req, f"generator {action}" + (f" → {b['value']}" if "value" in b else ""))


# ---- 2C23T
async def api_o2_control(request):
    bench = request.app[BENCH]
    b = await body(request)
    if not isinstance(b.get("enabled"), bool):
        return jerr(400, "bad_value", "enabled must be true or false")
    if b["enabled"]:
        link = extras.link_info(bench, "o2")
        if link.get("connecting") or link.get("released") or link.get("connected") is False:
            return jerr(409, "not_connected", "Connect the 2C23T before enabling control.")
    if not b["enabled"]:
        bench.control_epoch["o2"] += 1
    bench.o2_control = b["enabled"]
    bench.event("o2_control", src_of(request, b), text="control enabled" if bench.o2_control else "read-only",
                need_session=True)
    bench.broadcast_state()
    return web.json_response({"ok": True, "enabled": bench.o2_control})


async def api_o2_mode(request):
    bench = request.app[BENCH]
    b = await body(request)
    mode = str(b.get("mode") or "").lower()
    if mode not in ("dmm", "scope", "gen"):
        return jerr(400, "bad_mode", "mode must be dmm, scope or gen")
    if not bench.o2_control:
        return jerr(403, "read_only", "2C23T control is off: turn on 'enable control' first")
    src = src_of(request, b)
    epoch = bench.control_epoch["o2"]
    async with bench.o2_lock:
        if not bench.o2_control or epoch != bench.control_epoch["o2"]:
            return jerr(403, "read_only", "2C23T control was disabled while waiting")
        bench.own_o2_write_until = now() + 25
        r = await bench.o2.mode(mode)
    bench.own_o2_write_until = now() + 1.5
    if r.get("ok"):
        bench.event("o2_mode", src, text=f"mode → {r.get('mode')}", data={"mode": r.get("mode"), "confirmed": r.get("confirmed")})
    else:
        bench.event("o2_refused", src, data={"request": f"mode {mode}", "error": r.get("error"), "message": r.get("message")})
    return web.json_response(r, status=200 if r.get("ok") else 409)


async def api_o2_screen(request):
    """One LCD save on the existing direct connection. No port or disk handoff."""
    from drivers.o2c23t import O2C23TDirect
    bench = request.app[BENCH]
    b = await body(request)
    src = src_of(request, b)
    driver = bench.o2.backend
    epoch = bench.control_epoch["o2"]
    if not bench.o2_control:
        return jerr(403, "read_only", "Enable control to save a screenshot on the 2C23T.")
    if not isinstance(driver, O2C23TDirect):
        return jerr(409, "unsupported", "LCD capture requires a direct 2C23T connection.")
    if bench.capturing:
        return jerr(409, "busy", "A capture is already in progress.")
    bench.capturing += 1
    try:
        async with bench.o2_lock:
            info = driver.info()
            if not info.get("connected") or not info.get("port"):
                return jerr(409, "not_connected", "Connect the 2C23T first.")
            generation = bench.lcd_generation
            token = await asyncio.to_thread(device_screen.baseline, info)
            if info.get("mode") == "bench" and token is None:
                return jerr(409, "no_storage", "Bench PC cannot verify the scope drive. No screenshot requested.")
            if (not bench.o2_control or bench.control_epoch["o2"] != epoch or driver is not bench.o2.backend
                    or driver.info() != info or generation != bench.lcd_generation):
                return jerr(409, "superseded", "Control, connection or screenshot storage changed before capture.")
            timestamp = iso()
            result = await driver.save_device_screen()
        if not result.get("confirmed"):
            bench.event("o2_refused", src, data={"request": "LCD screenshot", "error": result.get("error"),
                                                "message": result.get("message")})
            return web.json_response(result, status=409)

        saved = await import_lcd(bench, driver, info, token, src, timestamp, generation)
        return web.json_response(saved)
    finally:
        bench.capturing -= 1


async def import_lcd(bench, driver, info, token, src, timestamp, generation):
    """An acknowledgement confirms storage only. Import a single proven new file."""
    source = "observed" if src == "device" else "requested"
    data = {"timestamp": timestamp, "time_source": source, "png": None, "saved_on_device": True}
    message = "Saved on the 2C23T. The new image is not visible to Bench Journal."

    def current():
        return generation == bench.lcd_generation and driver is bench.o2.backend and driver.info() == info

    if token is not None:
        # Allow two medium-absent notifications and one medium-change to settle.
        # Never remount, resend SHOT or block the serial queue during import.
        for pause in ((6.25, 1.0) if info.get("mode") == "bench" else (0.35, 0.7, 1.2)):
            await asyncio.sleep(pause)
            if not current():
                break
            shot = await asyncio.to_thread(device_screen.read_new, token)
            if not current():
                break
            if shot is None:
                continue
            session = bench.ensure_session(src, "2C23T LCD screenshot")
            bench.reset_lcd()
            bench.lcd_token = shot.after
            data["device_file"] = shot.name
            try:
                data["png"] = device_screen.save_png(session, shot, timestamp, source)
            except (OSError, ValueError):
                message = "Saved on the 2C23T. Could not save the session copy."
            else:
                message = f"{shot.name} · {source} {timestamp}"
            break
        else:
            # Skip ambiguous files permanently. Resume with a fresh baseline.
            if current():
                bench.watch_lcd()
    ev = bench.event("o2_screen", src, text=message, data=data)
    return {"ok": True, **data, "message": message, "event": ev}


async def api_o2_capture(request):
    """Read-only on the device: asks the app to write its CSV/PNG of the last waveform."""
    bench = request.app[BENCH]
    b = await body(request)
    src = src_of(request, b)
    s = bench.ensure_session(src, "scope capture")
    stem = datetime.now().strftime("scope_%H%M%S_%f")
    csv_p, png_p = s.path("scope", stem + ".csv"), s.path("scope", stem + ".png")
    bench.capturing += 1
    try:
        async with bench.o2_lock:
            r = await bench.o2.scope(csv=csv_p, png=png_p)
    finally:
        bench.capturing -= 1
    if not r.get("ok"):
        bench.event("o2_refused", src, data={"request": "scope capture", "error": r.get("error"), "message": r.get("message")})
        return web.json_response(r, status=409)
    sc = r.get("scope") or {}
    summary = (f"TB {sc.get('timebase')}, CH1 {sc.get('ch1_vdiv')}/div {sc.get('ch1_freq_hz')} Hz {sc.get('ch1_vpp_v')} Vpp"
               + (f", CH2 {sc.get('ch2_vdiv')}/div" if sc.get("ch2_enabled") else ""))
    s.counts["scope"] += 1
    _, _, meas = bench.scope_data(r)
    label = (b.get("label") or "").strip()[:200]
    ev = bench.event("o2_capture", src, text=(label + " — " if label else "") + (scopemeas.text(meas) if meas else summary),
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
    bench = request.app[BENCH]
    sc = bench.state.get("scope") or {}
    if not sc.get("ok"):
        return jerr(409, "no_scope", sc.get("message") or "no scope frame yet (is the 2C23T in scope mode?)")
    return web.json_response({"ok": True, "at": sc.get("at"), "age_s": round(now() - (sc.get("at") or 0), 2),
                              "settings": sc.get("settings"), "measure": sc.get("measure")})


# ---- checklist (reads instrument state only; no instrument writes anywhere in here)
async def api_checklist(request):
    bench = request.app[BENCH]
    return web.json_response({"ok": True, "definition": bench.checklist_def,
                              "state": bench.checklist.data if bench.checklist else None,
                              "session": bench.session.id if bench.session else None})


def _need_checklist(bench):
    if not bench.checklist:
        raise web.HTTPConflict(text=json.dumps({"ok": False, "error": "no_session",
                                                "message": "start a session first: the checklist is recorded into it"}),
                               content_type="application/json")
    return bench.checklist


async def api_checklist_step(request):
    bench = request.app[BENCH]
    b = await body(request)
    cs = _need_checklist(bench)
    try:
        st, _ = ckl.find(bench.checklist_def, b.get("step"))
    except KeyError as e:
        return jerr(404, "not_found", str(e))
    if "done" in b and not isinstance(b["done"], bool):
        return jerr(400, "bad_value", "done must be true or false")
    if "note" in b and b["note"] is not None and not isinstance(b["note"], str):
        return jerr(400, "bad_value", "note must be text")
    if b.get("verdict") not in tuple(ckl.VERDICTS):
        return jerr(400, "bad_verdict", "verdict must be pass, fail, skip or null")
    s = cs.step(st["id"])
    src = src_of(request, b)
    changes = []
    if "done" in b and bool(b["done"]) != s["done"]:
        s["done"] = bool(b["done"])
        changes.append("done" if s["done"] else "un-ticked")
    if "verdict" in b:
        v = b["verdict"]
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
    bench = request.app[BENCH]
    b = await body(request)
    cs = _need_checklist(bench)
    if not b.get("check") or b.get("source", "live") not in ("live", "manual"):
        return jerr(400, "bad_request", "provide a check and source live or manual")
    try:
        st, c = ckl.find(bench.checklist_def, b.get("step"), b.get("check"))
    except KeyError as e:
        return jerr(404, "not_found", str(e))
    src = src_of(request, b)
    try:
        if b.get("source", "live") == "live":
            if not c.get("reading"):
                return jerr(400, "manual_only", "this check has no instrument reading: type the value")
            raw = ckl.live_reading(c["reading"], bench.state, now(), c)
            if c.get("require_rel") and not raw.get("rel"):
                return jerr(409, "leads_not_nulled", "the 2C23T REL is off: null the leads first (the pass limit assumes nulled leads)",
                            reading=raw)
            val = ckl.convert(raw["value"], raw["unit"], c["unit"])
            origin = {"source": c["reading"], **raw}
        else:
            if isinstance(b.get("value"), bool):
                raise ValueError("expected a numeric reading")
            val = float(b.get("value"))
            if b.get("unit") and b["unit"] != c["unit"]:
                val = ckl.convert(val, b["unit"], c["unit"])
            origin = {"source": "manual"}
        if not math.isfinite(val):
            raise ValueError("expected a finite reading")
    except (TypeError, ValueError, OverflowError) as e:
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
                      "compared": rec["compared"], "expect": {k: c.get(k) for k in ("nominal", "min", "max", "exclusive_min", "exclusive_max", "expect_text")},
                      "origin": origin})
    bench.broadcast({"type": "checklist", "state": cs.data})
    return web.json_response({"ok": True, "check": rec})


# ---- files from session folders (for thumbnails in the UI)
async def files(request):
    bench = request.app[BENCH]
    sid = request.match_info["sid"]
    try:
        folder = session_folder(bench, sid)
        if not os.path.isfile(os.path.join(folder, "session.json")):
            raise web.HTTPNotFound()
        p = safe_join(folder, request.match_info["path"])
    except ValueError:
        raise web.HTTPForbidden()
    if not os.path.isfile(p):
        raise web.HTTPNotFound()
    return web.FileResponse(p, headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"})


# ---- websocket
async def ws_handler(request):
    bench = request.app[BENCH]
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 20)
    await ws.prepare(request)
    bench.clients[ws] = {"camera": False, "since": now()}
    try:
        st = bench.public_state()
        st["history"] = {"dps": list(bench.hist_dps), "dmm": list(bench.hist_dmm)}
        st["scope"] = bench.state["scope"]
        await ws.send_json(st)
        await ws.send_json({"type": "overlays", **extras.overlay_payload(bench)})
        await ws.send_json({"type": "chart_marks", **extras.chart_marks(bench)})
        for chart, cur in list(bench.cursors.items()):
            await ws.send_json({"type": "chart_cursor", "chart": chart, "cursor": cur})
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                m = json_object(msg.data)
            except (ValueError, RecursionError):
                continue
            if m.get("type") == "camera":
                live = m.get("live") is True
                frame = {}
                if live:
                    if any(type(m.get(k)) is not int or m[k] <= 0 for k in ("w", "h")):
                        continue
                    if not isinstance(m.get("device", ""), str):
                        continue
                    frame = {"camera": m.get("device"), "w": m["w"], "h": m["h"]}
                bench.clients[ws].update(camera=live, device=m.get("device"), since=now(), frame=frame)
                bench.refresh_frame()
                bench.broadcast_state()
            elif m.get("type") == "diag":
                if m.get("solo") not in (None, "", "cam", "dps", "o2"):
                    continue
                old_solo = (bench.clients[ws].get("diag") or {}).get("solo")
                bench.clients[ws]["diag"] = {k: m.get(k) for k in ("ua", "shell", "solo", "mp4", "webm", "media", "cams", "camera", "error", "rec")}
                if m.get("solo") != old_solo:
                    bench.broadcast_state()
            elif m.get("type") == "comp_stats":
                bench.clients[ws]["comp"] = {k: m.get(k) for k in ("fps", "target", "reduced", "w", "h", "recording", "mode")}
            elif m.get("type") == "shell_snapshot_done":
                f = bench.pending_frames.get("shell_" + str(m.get("id")))
                if f and not f.done() and isinstance(m.get("result") or {}, dict):
                    f.set_result({"ok": bool(m.get("ok")), **(m.get("result") or {}), **({"error": "snapshot_failed", "message": m.get("error")} if not m.get("ok") else {})})
            elif m.get("type") == "snapshot_failed":
                p = bench.pending_snaps.get(str(m.get("id")))
                if p and not p[0].done():
                    p[0].set_exception(RuntimeError("the camera window could not capture a snapshot"))
    finally:
        bench.clients.pop(ws, None)
        bench.refresh_frame()
        bench.broadcast_state()
    return ws


async def on_startup(app):
    bench = Bench()
    app[BENCH] = bench
    await extras.apply_backend(bench, "dps")
    await extras.apply_backend(bench, "o2")
    async def sync_loop():
        previous = None
        while True:
            await asyncio.sleep(1)
            try:
                await bench.sync.tick()
                sync = bench.sync
                project = sync.active()
                # Publish only changed fields. Rebuilding the full project descriptor
                # on every tick would repeatedly query the credential provider.
                progress = {"type": "sync_progress", "slug": project.meta["slug"] if project else None,
                            "project": project.name if project else None, "status": dict(sync.status),
                            "last_commit": sync.last_commit, "last_push": sync.last_push}
                if project and progress != previous and bench.clients:
                    sanitized = await asyncio.to_thread(syncmod.scrub, json.dumps(progress))
                    if sync.state.get("active") == progress["slug"]:
                        bench.broadcast(json.loads(sanitized))
                previous = progress
            except Exception:  # noqa: BLE001
                log.exception("sync tick")
    app[TASKS] = [asyncio.ensure_future(sync_loop()), asyncio.ensure_future(bench.dps_loop()), asyncio.ensure_future(bench.o2_loop()),
                    asyncio.ensure_future(extras.auto_connect_loop(bench)), asyncio.ensure_future(extras.overlay_expiry_loop(bench))]
    log.info("Bench Journal %s on http://%s:%d  sessions: %s  reports: %s", VERSION, HOST, PORT, SESSIONS_DIR, report.REPORT_DIR)


async def on_shutdown(app):
    bench = app[BENCH]
    tasks = list(app[TASKS])
    if bench.scope_task:
        tasks.append(bench.scope_task)
    tasks.extend(t for t in (bench.lcd_baseline_task, bench.lcd_import_task) if t)
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    try:
        if bench.session:
            bench.stop_session("server")
        await bench.sync.tick(commit_only=True)
    except Exception:
        log.exception("failed to save the final project commit")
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
    r.add_post("/api/session/resume", api_session_resume)
    r.add_post("/api/session/stop", api_session_stop)
    r.add_post("/api/session/export", api_session_export)
    r.add_get("/api/sessions", api_sessions)
    r.add_get("/api/events", api_events)
    r.add_post("/api/events/{action:remove|restore}", api_edit_entry)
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
    r.add_post("/api/o2/screen", api_o2_screen)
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
