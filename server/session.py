"""Session folders: ~/Bench Sessions/YYYY-MM-DD_HHMM_<name>/

  session.json   name, times, instruments seen, counts
  events.jsonl   one JSON object per line: every setpoint, output change, capture, note, ...
  dps.csv        DPS-150 read-back at ~2 Hz while the session runs
  dmm.csv        2C23T DMM readings at ~2 Hz while the session runs
  images/        microscope snapshots (PNG)
  scope/         2C23T scope captures (CSV + PNG, the app's own formats)
  video/         microscope recordings (WebM or MP4)
"""
import csv
import json
import os
import re
import time
from datetime import datetime

from config import SESSIONS_DIR  # noqa: E402

DPS_COLS = ["t_iso", "t_s", "vin", "vset", "iset", "vout", "iout", "pout",
            "mode", "output", "protection", "temp", "emulator"]
DMM_COLS = ["t_iso", "t_s", "function", "value", "unit", "range", "status", "overload", "device_mode", "age_ms"]


def iso(ts=None):
    return datetime.fromtimestamp(time.time() if ts is None else ts).astimezone().isoformat(timespec="milliseconds")


def slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", (name or "").strip()).strip("-.")
    return (s or "session")[:60]


def safe_join(base: str, *parts: str) -> str:
    p = os.path.realpath(os.path.join(base, *parts))
    if not (p == os.path.realpath(base) or p.startswith(os.path.realpath(base) + os.sep)):
        raise ValueError("path escapes the session folder")
    return p


class Session:
    def __init__(self, name: str, folder: str, started: float, meta: dict | None = None):
        self.name = name
        self.folder = folder
        self.started = started
        self.stopped = None
        self.meta = meta or {}
        self.counts = {"events": 0, "dps_rows": 0, "dmm_rows": 0, "images": 0, "scope": 0, "videos": 0, "notes": 0}
        for d in ("images", "scope", "video"):
            os.makedirs(os.path.join(folder, d), exist_ok=True)
        self._dps = self._csv("dps.csv", DPS_COLS)
        self._dmm = self._csv("dmm.csv", DMM_COLS)
        self._events = open(os.path.join(folder, "events.jsonl"), "a", buffering=1, encoding="utf-8")

    @property
    def id(self):
        return os.path.basename(self.folder)

    def _csv(self, fname, cols):
        path = os.path.join(self.folder, fname)
        new = not os.path.exists(path)
        f = open(path, "a", newline="", buffering=1, encoding="utf-8")
        w = csv.writer(f)
        if new:
            w.writerow(cols)
        return (f, w)

    @classmethod
    def create(cls, name: str, meta=None, root=None):
        now = time.time()
        root = root or SESSIONS_DIR          # a project's folder when a project is active
        os.makedirs(root, exist_ok=True)
        base = datetime.fromtimestamp(now).strftime("%Y-%m-%d_%H%M") + "_" + slug(name)
        folder = os.path.join(root, base)
        k = 2
        while True:
            try:
                os.mkdir(folder)
                break
            except FileExistsError:
                folder = os.path.join(root, f"{base}-{k}")
                k += 1
        s = cls(name, folder, now, meta)
        s.write_json()
        return s

    def t_rel(self, ts):
        return round(ts - self.started, 3)

    def event(self, ev: dict):
        self._events.write(json.dumps(ev, ensure_ascii=False) + "\n")
        self.counts["events"] += 1
        if ev.get("type") == "note":
            self.counts["notes"] += 1

    def dps_row(self, ts, st: dict):
        self._dps[1].writerow([iso(ts), self.t_rel(ts)] + [st.get(c) for c in DPS_COLS[2:]])
        self.counts["dps_rows"] += 1

    def dmm_row(self, ts, r: dict, device_mode):
        self._dmm[1].writerow([iso(ts), self.t_rel(ts), r.get("function"), r.get("value"), r.get("unit"),
                               r.get("range"), r.get("status"), r.get("overload"), device_mode, r.get("age_ms")])
        self.counts["dmm_rows"] += 1

    def path(self, *parts):
        return safe_join(self.folder, *parts)

    def info(self):
        return {"name": self.name, "id": self.id, "folder": self.folder, "started": iso(self.started),
                "started_ts": self.started, "stopped": iso(self.stopped) if self.stopped else None,
                "running": self.stopped is None, "counts": dict(self.counts), "meta": self.meta}

    def write_json(self):
        tmp = os.path.join(self.folder, ".session.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.info(), f, indent=2, ensure_ascii=False)
        os.replace(tmp, os.path.join(self.folder, "session.json"))

    def close(self):
        if self.stopped is None:
            self.stopped = time.time()
        try:
            self.write_json()
        finally:
            for f in (self._dps[0], self._dmm[0], self._events):
                f.close()


def list_sessions(root=None):
    root = root or SESSIONS_DIR
    out = []
    if not os.path.isdir(root):
        return out
    for d in sorted(os.listdir(root), reverse=True):
        folder = os.path.join(root, d)
        p = os.path.join(folder, "session.json")
        if not os.path.islink(folder) and not os.path.islink(p) and os.path.isfile(p):
            try:
                with open(p, encoding="utf-8") as f:
                    j = json.load(f)
                out.append({"id": d, "name": j.get("name"), "started": j.get("started"),
                            "stopped": j.get("stopped"), "counts": j.get("counts")})
            except Exception:  # noqa: BLE001
                out.append({"id": d})
    return out
