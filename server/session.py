"""Session folders: ~/Bench Sessions/YYYY-MM-DD_HHMM_<name>/

  session.json   name, times, instruments seen, counts
  events.jsonl   one JSON object per line: every setpoint, output change, capture, note, ...
  dps.csv        DPS-150 read-back at ~2 Hz while the session runs
  dmm.csv        2C23T readings as received from the direct driver or polled bridge
  images/        microscope snapshots (PNG)
  scope/         2C23T scope captures (CSV + PNG, the app's own formats)
  video/         microscope recordings (WebM or MP4)
"""
import csv
import json
import os
import re
import tempfile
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
        self.last_seq = 0  # Never reuse the identity of a removed entry.
        self.timeline_revision = 0
        self._removed = []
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
        self.last_seq += 1
        self.counts["events"] += 1
        if ev.get("type") == "note":
            self.counts["notes"] += 1

    def timeline_state(self):
        undo = self._removed[-1] if self._removed else None
        return {"revision": self.timeline_revision, "started_ts": self.started, "last_seq": self.last_seq,
                "undo": {"seq": undo["seq"], "type": undo["type"]} if undo else None}

    def edit_entry(self, seq, restore):
        """Edit the active journal on its single writer thread, preserving all other lines verbatim."""
        if restore and (not self._removed or self._removed[-1]["seq"] != seq):
            raise ValueError("That removal is no longer the latest one.")
        entry = self._removed[-1] if restore else None
        path = os.path.join(self.folder, "events.jsonl")
        original = os.fstat(self._events.fileno())
        if not os.path.samestat(original, os.stat(path, follow_symlinks=False)):
            raise ValueError("Journal changed on disk. No entries changed.")
        # Keep the old append handle usable until the complete replacement is ready.
        tmp = tempfile.NamedTemporaryFile(mode="a", dir=self.folder, suffix=".tmp", delete=False,
                                          encoding="utf-8", newline="")
        try:
            previous = count = 0
            inserted = False
            with open(path, encoding="utf-8", newline="") as src:
                for line in src:
                    ev = json.loads(line)
                    n = ev.get("seq") if isinstance(ev, dict) else None
                    if (type(n) is not int or not previous < n <= self.last_seq
                            or ev.get("session_id") != self.id or not line.endswith("\n")):
                        raise ValueError("Unexpected journal contents. No entries changed.")
                    previous = n
                    count += 1
                    if n == seq:
                        if restore or ev.get("source") != "ui" or ev.get("type") not in ("note", "marker"):
                            raise ValueError("Only notes and markers added in the Journal can be removed.")
                        entry = ev
                        continue
                    if restore and n > seq and not inserted:
                        tmp.write(json.dumps(entry, ensure_ascii=False) + "\n")
                        inserted = True
                    tmp.write(line)
            if not entry:
                raise ValueError("This entry is no longer in the timeline.")
            if restore and not inserted:
                tmp.write(json.dumps(entry, ensure_ascii=False) + "\n")
            tmp.reconfigure(line_buffering=True)  # flush the rewrite and resume line-buffered appends
            os.fsync(tmp.fileno())
            current = os.stat(path, follow_symlinks=False)
            if (count != self.counts["events"] or not os.path.samestat(original, current)
                    or original.st_size != current.st_size or original.st_mtime_ns != current.st_mtime_ns):
                raise ValueError("Journal changed on disk. No entries changed.")
            os.replace(tmp.name, path)
        except Exception:
            tmp.close()
            os.unlink(tmp.name)
            raise
        self._events.close()
        self._events = tmp
        if restore:
            self._removed.pop()
        else:
            self._removed.append(entry)
            del self._removed[:-100]
        self.timeline_revision += 1
        self.counts["events"] += 1 if restore else -1
        if entry["type"] == "note":
            self.counts["notes"] += 1 if restore else -1
        return entry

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
