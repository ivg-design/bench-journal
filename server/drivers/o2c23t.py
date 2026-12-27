"""Direct driver for the FNIRSI 2C23T running OpenScope firmware (USB CDC text protocol).

Talks to the device itself. Its replies have the same shape as the bridge backend (instruments.O2C23T),
so the server can swap the two without changing anything else:

    drv = O2C23TDirect(on_event=callback)
    await drv.connect()            # or connect("/dev/cu.usbmodemXXXX"); /dev/ttys* ptys for tests only
    await drv.call({"cmd": "status"})
    await drv.release()

Where the protocol knowledge comes from (docs/PROTOCOLS.md has the list, table by table):
  - Open2C23T Studio's client code (MIT, see THIRD_PARTY_NOTICES.md): the line formats and their ranges
    (src/renderer/cdc_meta.js, app.js), sample scaling and measurements (src/renderer/scope_math.js), the
    commands the client sends and their value limits, key names, DMM functions, waveform numbers, the USB id
    (src/serial_ports.js) and the output path rules (src/storage_safety.js).
  - The OpenScope README: VER?, UPD?, SCOPE:FREQ?, GEN:DUTY.
  - The OpenScope firmware source (GPL), as facts about the device's behaviour only and without any of its
    code: that $MODE is sent only when the mode changes, and that the device takes one command per USB packet.

Guards:
  - the port is chosen by USB VID:PID 2E3C:5720 without opening anything; only /dev/cu.* names
  - a port another process holds (lsof, /dev/cu.X and /dev/tty.X) is never opened; it is opened with TIOCEXCL
  - no raw, flash, update, firmware download or direct filesystem access. The dedicated screen-save
    method requests a single SHOT; the firmware chooses the file and writes it on the instrument
  - key names are the ones the Open2C23T client sends; DMM functions and generator values are range-checked
    before anything is sent
  - timebase and V/div are changed with the client's step commands only (SCOPE:TB:+/-, SCOPE:CH<n>:+/-). A
    value such as "1ms" is reached by stepping until the label the device reports in $SCOPE matches
  - host files are written only as .png / .csv, never under /Volumes, never with F2C23T in the name
  - write commands run one at a time, in order; each line is its own USB write with a short gap
    (the device takes one command per USB packet)

Blocking serial I/O runs in a reader thread and in worker threads; the event loop is never blocked.
"""
from __future__ import annotations

import asyncio
import inspect
import math
import os
import re
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone

USB_VID = 0x2E3C
USB_PID = 0x5720
USB_ID = "2E3C:5720"
BAUD = 115200
WRITE_GAP_S = 0.03
STATUS_PROBE_TIMEOUT_S = 0.1
STATUS_RETRY_S = 15.0
SILENCE_PROBE_S = 8.0
PROBE_RETRY_S = 3.0
APP_NAME = "Bench Journal direct"

# KEY:<name> values the Open2C23T client sends: its 14 remote keys (index.html data-key) and the long presses
# it offers (app.js REMOTE_LONG_PRESS_KEYS). On the device MOVE is also labelled F1, F2 CURSOR, F3 TRIGGER,
# F4 PRM/MEAS and OK PLAY, so these names reach every front-panel key.
KEY_NAMES = (
    "MENU", "OK", "UP", "DOWN", "LEFT", "RIGHT", "AUTO", "MOVE", "SAVE", "CH1", "CH2", "F2", "F3", "F4",
    "AUTO_LONG", "SAVE_LONG", "MOVE_LONG", "F2_LONG", "F3_LONG", "F4_LONG", "CH1_LONG",
)
MODES = {"dmm": "DMM", "scope": "SCOPE", "gen": "GEN"}
# DMM functions, sent as MODE:<FUNC> (the Open2C23T Android client's DmmFunction list)
DMM_FUNCS = ("AUTO", "DCV", "ACV", "RES", "DIODE", "CAP", "CONT", "TEMP", "TEMPF", "DCA", "ACA", "DCMA", "ACMA", "LIVE")
# waveform numbers 0..15 for GEN:WAVE:<n>, as in the Open2C23T client's waveform list
GEN_WAVES = ("sine", "square", "sawtooth", "half-sine", "full-wave", "stair+", "stair-", "exp-rise",
             "exp-fall", "dc", "multi-audio", "sinker-pulse", "lorentz", "triangle", "noise", "arb")
WRITE_CMDS = {"mode", "key", "gen", "query", "dmmset", "scopeset"}
APP_ONLY = {"raw", "devshot", "screenshot", "log", "flash", "update"}

# screen geometry and raw-count scaling: Open2C23T Studio's src/renderer/scope_math.js
X_DIVS = 12
Y_DIVS = 8
RAW_ZERO = 128
RAW_MV_NUM = 754
RAW_MV_DEN = 20000
COUNTS_PER_DIV = RAW_MV_DEN / RAW_MV_NUM

_PTY_RE = re.compile(r"^/dev/ttys\d+$")


class Refusal(Exception):
    def __init__(self, code, message, extra=None):
        super().__init__(message)
        self.code = code
        self.extra = extra or {}


# ---------------------------------------------------------------- pure helpers (after Open2C23T's scope_math.js, cdc_meta.js)

def js_round(x: float) -> float:
    """Math.round: halves go up (towards +inf), unlike Python's round()."""
    return math.floor(x + 0.5)


def parse_vdiv_mv(label):
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(M|MV|V)$", str(label or "").strip(), re.I)
    if not m:
        return None
    value = float(m.group(1)) * (1 if m.group(2)[0] in "mM" else 1000)
    return value if 0 < value and math.isfinite(value) else None


def parse_timebase_ns(label):
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(N|U|M|S)S?$", str(label or "").strip(), re.I)
    if not m:
        return None
    value = float(m.group(1)) * {"N": 1, "U": 1e3, "M": 1e6, "S": 1e9}[m.group(2).upper()]
    return value if 0 < value and math.isfinite(value) else None


def target_ns(v):
    """A timebase asked for by a person or a program -> nanoseconds per division, or None.
    Accepts 1ms, 500us, 50 ns, 2s, and the device's own labels (1M, 500U, 50N, 2S)."""
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*(ns|us|µs|μs|ms|s|n|u|m)\s*(?:/div)?\s*$", str(v if v is not None else ""), re.I)
    if not m:
        return None
    return float(m.group(1)) * {"n": 1, "u": 1e3, "µ": 1e3, "μ": 1e3, "m": 1e6, "s": 1e9}[m.group(2)[0].lower()]


def target_mv(v):
    """A V/div asked for -> millivolts per division, or None. Accepts 500mV, 1V, 0.5 V, and the device's labels (500M, 1V)."""
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*(mv|m|v)\s*(?:/div)?\s*$", str(v if v is not None else ""), re.I)
    if not m:
        return None
    return float(m.group(1)) * (1.0 if m.group(2)[0].lower() == "m" else 1000.0)


def raw_to_mv(raw, vdiv_mv):
    return (raw - RAW_ZERO) * vdiv_mv * RAW_MV_NUM / RAW_MV_DEN


def parse_ver(line):
    p = line.strip().split(",")
    if len(p) < 3 or not p[1].strip() or not p[2].strip():
        return None
    return {"version": p[1].strip(), "hw": p[2].strip()}


UPD_STATES = ("idle", "staging", "ready", "error", "applying")


def parse_upd(line):
    p = line.strip().split(",")
    if len(p) < 5:
        return None
    try:
        state, error, nbytes, expected = (int(x.strip()) for x in p[1:5])
    except ValueError:
        return None
    if state < 0:
        return None
    return {"state": state, "stateName": UPD_STATES[state] if state < len(UPD_STATES) else "unknown",
            "error": error, "bytes": nbytes, "expected": expected}


def parse_dmm_state(line):
    p = line.strip().split(",")
    if len(p) < 3:
        return None
    h, r = p[1].strip(), p[2].strip()
    if h not in ("0", "1") or r not in ("0", "1"):
        return None
    ref = 0
    if r == "1" and len(p) >= 4:
        try:
            ref = float(p[3].strip().replace(",", "."))
        except ValueError:
            return None
        if not math.isfinite(ref):
            return None
    return {"hold": h == "1", "rel": r == "1", "ref": ref}


def _ints(parts):
    out = []
    for x in parts:
        x = x.strip()
        if not re.fullmatch(r"-?\d+", x):
            return None
        out.append(int(x))
    return out


def parse_gen_mod(line):
    p = line.strip().split(",")
    if len(p) < 8:
        return None
    n = _ints(p[1:8])
    if n is None:
        return None
    sm, ms, a, b, fm, fw, fh = n
    if not (0 <= sm <= 2 and 1 <= ms <= 9999 and 1 <= a <= 2000000 and 1 <= b <= 2000000
            and 0 <= fm <= 1 and 0 <= fw <= 2 and 1 <= fh <= 10):
        return None
    return {"sweepMode": sm, "sweepMs": ms, "startHz": a, "stopHz": b, "fmMode": fm, "fmWave": fw, "fmHz": fh}


def parse_scope_state(line):
    p = line.strip().split(",")
    if len(p) < 13:
        return None
    n = _ints(p[1:13])
    if n is None:
        return None
    tb, v1, v2, c1, c2, e1, e2, tm, ts, te, tl, run = n
    if tb < 0 or v1 < 0 or v2 < 0:
        return None
    if c1 not in (0, 1) or c2 not in (0, 1) or e1 not in (0, 1) or e2 not in (0, 1):
        return None
    if not (0 <= tm <= 3) or ts not in (1, 2) or te not in (0, 1) or not (0 <= tl <= 255) or run not in (0, 1):
        return None
    return {"tb": tb, "vdiv1": v1, "vdiv2": v2, "coup1": c1 == 1, "coup2": c2 == 1, "en1": e1 == 1, "en2": e2 == 1,
            "trigMode": tm, "trigSrc": ts, "trigEdge": te, "trigLevel": tl, "running": run == 1}


def _js_int(s):
    """parseInt(s, 10) || 0"""
    m = re.match(r"^\s*[+-]?\d+", str(s or ""))
    return int(m.group(0)) if m else 0


_UNITS = {"MV": "mV", "V": "V", "A": "A", "MA": "mA", "UA": "µA", "OHM": "Ω", "KOHM": "kΩ", "MOHM": "MΩ",
          "PF": "pF", "NF": "nF", "UF": "µF", "MF": "mF", "DEGC": "°C", "DEGF": "°F", "DEG": "°C"}


def parse_dmm(parts, now):
    raw = parts[2]
    try:
        num = float(raw) if raw.strip() != "" else None
        if num is not None and not math.isfinite(num):
            num = None
    except ValueError:
        num = None
    return {"function": parts[1].upper(), "raw": raw, "value": num,
            "overload": bool(re.match(r"^-?(OPEN|O\.L|0\.L)$", raw, re.I)),
            "unit": _UNITS.get(str(parts[3]).upper(), parts[3]), "unit_raw": parts[3], "status": parts[4],
            "at": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z"), "_at": now}


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _now_ms():
    return time.time() * 1000


def public_dmm(d):
    out = {k: v for k, v in d.items() if k != "_at"}
    out["range"] = f"{d['function']} {d['unit']}"
    out["age_ms"] = int(_now_ms() - d["_at"] * 1000)
    return out


def public_scope(s):
    out = {k: v for k, v in s.items() if k != "_at"}
    out["age_ms"] = int(_now_ms() - s["_at"] * 1000)
    return out


def channel_data(snap):
    out = {}
    tb_ns = parse_timebase_ns(snap["tb"] or "")
    for ch, en, w, vd in ((1, snap["ch1En"], snap["wave1"], snap["v1"]), (2, snap["ch2En"], snap["wave2"], snap["v2"])):
        if not w:
            out[f"ch{ch}"] = None
            continue
        mv = parse_vdiv_mv(vd or "")
        out[f"ch{ch}"] = {
            "enabled": bool(en), "vdiv": vd, "samples": len(w),
            "dt_s": (X_DIVS * tb_ns * 1e-9) / (len(w) - 1) if tb_ns and len(w) > 1 else None,
            "raw": list(w),
            "volts": [js_round(raw_to_mv(r, mv) * 10) / 10000 for r in w] if mv else None,
        }
    return out


def _js_num(x):
    """String(Math.round(x * 10) / 10) with a decimal comma (scope_captures.js)."""
    v = js_round(x * 10) / 10
    if v == 0:
        return "0"
    s = str(int(v)) if v == int(v) else f"{v:.1f}"
    return s.replace(".", ",")


def capture_to_csv(snap):
    """scope_captures.js captureToCsv: Zeit_ns;CH1_mV;CH2_mV, semicolons, decimal commas, CRLF."""
    tb_ns = parse_timebase_ns(snap["tb"]) or 0
    chans = [(ch, w, v) for ch, w, v in ((1, snap["ch1En"] and snap["wave1"], snap["v1"]),
                                         (2, snap["ch2En"] and snap["wave2"], snap["v2"])) if w]
    n = len(chans[0][1]) if chans else 0
    rows = [";".join(["Zeit_ns"] + [f"CH{ch}_mV" for ch, _, _ in chans])]
    for i in range(n):
        t = int(js_round((i / (n - 1)) * X_DIVS * tb_ns)) if n > 1 else 0
        rows.append(";".join([str(t)] + [_js_num(raw_to_mv(w[i], parse_vdiv_mv(v) or 0)) for _, w, v in chans]))
    return "\r\n".join(rows) + "\r\n"


def render_scope_png(snap, path):
    """The app's renderScopePng, drawn with matplotlib's Agg canvas (no global backend change)."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    W, H, pad = 1200, 800, 40
    fig = Figure(figsize=(W / 100, H / 100), dpi=100, facecolor="#0a0d14")
    FigureCanvasAgg(fig)
    ph = H - 2 * pad - 30
    ax = fig.add_axes((pad / W, (H - pad - ph) / H, (W - 2 * pad) / W, ph / H))
    ax.set_facecolor("#0a0d14")
    ax.set_xlim(0, X_DIVS)
    ax.set_ylim(-Y_DIVS / 2, Y_DIVS / 2)
    for i in range(X_DIVS + 1):
        ax.axvline(i, color="#1e293b", lw=1)
    for j in range(Y_DIVS + 1):
        ax.axhline(j - Y_DIVS / 2, color="#1e293b", lw=1)
    ax.axhline(0, color="#334155", lw=1)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.set_xticks([])
    ax.set_yticks([])
    w1 = snap["wave1"] if snap["ch1En"] and snap["wave1"] else None
    w2 = snap["wave2"] if snap["ch2En"] and snap["wave2"] else None
    for w, col in ((w1, "#facc15"), (w2, "#22d3ee")):
        if w and len(w) >= 2:
            n = len(w)
            xs = [i / (n - 1) * X_DIVS for i in range(n)]
            ys = [(r - RAW_ZERO) / COUNTS_PER_DIV for r in w]
            ax.plot(xs, ys, color=col, lw=2, clip_on=True)
    font = {"family": "monospace", "size": 12}
    fig.text(pad / W, 1 - 26 / H, f"2C23T ({APP_NAME})  {_iso(snap['takenAt'])}   timebase {snap['tb'] or '?'}/div",
             color="#e2e8f0", fontdict=font, va="baseline")
    if w1:
        fig.text(pad / W, 18 / H, f"CH1 {snap['v1'] or '?'}/div", color="#facc15", fontdict=font, va="baseline")
    if w2:
        fig.text((pad + 220) / W, 18 / H, f"CH2 {snap['v2'] or '?'}/div", color="#22d3ee", fontdict=font, va="baseline")
    fig.savefig(path, format="png", facecolor=fig.get_facecolor())


def safe_out_path(p, ext):
    """Where a capture file may go, after Open2C23T Studio's src/storage_safety.js: never onto a mounted volume
    (the 2C23T's own drive is one), never a firmware-like name, only the expected extension."""
    if not isinstance(p, str) or not p.strip():
        raise Refusal("bad_request", "a file path is needed")
    ab = os.path.abspath(os.path.expanduser(p))
    if os.path.splitext(ab)[1].lower() != ext:
        raise Refusal("bad_path", f"the file must end in {ext}")
    if re.search("F2C23T", os.path.basename(ab), re.I):
        raise Refusal("bad_path", "firmware-like file names are not written")
    try:
        parent = os.path.realpath(os.path.dirname(ab), strict=True)
    except (OSError, ValueError):
        raise Refusal("bad_path", f"refusing to write {ab}: destination is UNVERIFIED (device drive or unverified volume)")
    # Include dangling links (exists() is false for those) and the macOS Data
    # volume alias. A capture must not follow an existing name onto a device.
    if (not os.path.isdir(parent) or os.path.islink(ab) or "\0" in ab
            or re.match(r"^/(?:system/volumes/data/)?volumes(?:/|$)", parent, re.I)):
        raise Refusal("bad_path", f"refusing to write {ab}: destination is UNVERIFIED (device drive or unverified volume)")
    return ab


def _write_capture(path, save):
    """Finish the file before replacing its name. Never truncate a link target."""
    parent = os.path.realpath(os.path.dirname(path), strict=True)
    destination = safe_out_path(os.path.join(parent, os.path.basename(path)), os.path.splitext(path)[1].lower())
    with tempfile.NamedTemporaryFile(dir=parent, delete=False) as f:
        tmp = f.name
    try:
        save(tmp)
        os.replace(tmp, destination)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# ---------------------------------------------------------------- port selection (never opens a port)

def _hex4(v):
    if v is None:
        return None
    if isinstance(v, int):
        return f"{v:04X}"
    s = str(v).strip().upper()
    if s.startswith("0X"):
        s = s[2:]
    return s.zfill(4) if re.fullmatch(r"[0-9A-F]{1,4}", s) else None


def usb_id_of(entry):
    vid, pid = _hex4(entry.get("vid")), _hex4(entry.get("pid"))
    return f"{vid}:{pid}" if vid and pid else None


def select_port(ports):
    """Pick the 2C23T from [{"device", "vid", "pid"}, ...]. Pure: nothing is opened.

    Only VID:PID 2E3C:5720 and only /dev/cu.* names count. One → {"ok": True, "port", "usb_id"};
    none → no_device; several → ambiguous."""
    found = sorted({e["device"] for e in ports or []
                    if usb_id_of(e) == USB_ID and str(e.get("device", "")).startswith("/dev/cu.")})
    if not found:
        return {"ok": False, "error": "no_device",
                "message": f"no 2C23T (USB {USB_ID}) serial port found; is it plugged in (or shared over USB-over-network)?"}
    if len(found) > 1:
        return {"ok": False, "error": "ambiguous", "candidates": found,
                "message": f"{len(found)} 2C23T serial ports found ({', '.join(found)}); pass the port explicitly"}
    return {"ok": True, "port": found[0], "usb_id": USB_ID}


def check_explicit_port(port, ports):
    """An explicit port must be a 2C23T /dev/cu.* port, or a /dev/ttys* pty (emulator, tests). Pure."""
    if _PTY_RE.match(str(port or "")):
        return {"ok": True, "port": port, "usb_id": None, "emulator": True}
    if not str(port or "").startswith("/dev/cu."):
        return {"ok": False, "error": "not_2c23t", "message": f"{port} is not a /dev/cu.* port"}
    for e in ports or []:
        if e.get("device") == port:
            if usb_id_of(e) == USB_ID:
                return {"ok": True, "port": port, "usb_id": USB_ID, "emulator": False}
            return {"ok": False, "error": "not_2c23t",
                    "message": f"{port} is USB {usb_id_of(e) or 'unknown'}, not the 2C23T ({USB_ID})"}
    return {"ok": False, "error": "not_2c23t", "message": f"{port} is not a listed 2C23T ({USB_ID}) port"}


def parse_ioreg(text):
    """Map IOCalloutDevice paths to the VID/PID of the USB device above them in `ioreg -l -w0` output."""
    out = []
    stack = []  # (indent, vid, pid)
    cur_vid = cur_pid = None
    for line in str(text or "").splitlines():
        m = re.match(r"^([ |]*)\+-o ", line)
        if m:
            ind = len(m.group(1))
            while stack and stack[-1][0] >= ind:
                stack.pop()
            stack.append([ind, None, None])
            continue
        mv = re.search(r'"idVendor" = (\d+)', line)
        mp = re.search(r'"idProduct" = (\d+)', line)
        if stack and mv:
            stack[-1][1] = int(mv.group(1))
        if stack and mp:
            stack[-1][2] = int(mp.group(1))
        mc = re.search(r'"IOCalloutDevice" = "([^"]+)"', line)
        if mc:
            cur_vid = cur_pid = None
            for _, v, p in reversed(stack):
                if v is not None and p is not None:
                    cur_vid, cur_pid = v, p
                    break
            out.append({"device": mc.group(1), "vid": cur_vid, "pid": cur_pid})
    return out


def list_serial_ports():
    """Serial ports with USB VID/PID, from pyserial's list_ports (IOKit; opens nothing), ioreg as fallback."""
    ports = []
    try:
        from serial.tools import list_ports
        for p in list_ports.comports():
            ports.append({"device": p.device, "vid": p.vid, "pid": p.pid})
    except Exception:  # noqa: BLE001
        ports = []
    if not any(p.get("vid") for p in ports):
        try:
            txt = subprocess.run(["/usr/sbin/ioreg", "-l", "-w0", "-r", "-c", "IOUSBHostDevice"],
                                 capture_output=True, text=True, timeout=5).stdout
            extra = parse_ioreg(txt)
            ports = [p for p in ports if p["device"] not in {e["device"] for e in extra}] + extra
        except Exception:  # noqa: BLE001
            pass
    return ports


def _port_twins(port):
    return sorted({port, port.replace("/dev/cu.", "/dev/tty."), port.replace("/dev/tty.", "/dev/cu.")})


def port_holders(port):
    """PIDs of other processes holding the port or its cu./tty. twin (lsof -t). Blocking."""
    paths = [p for p in _port_twins(port) if os.path.exists(p)]
    if not paths:
        return []
    try:
        r = subprocess.run(["/usr/sbin/lsof", "-t", *paths], capture_output=True, text=True, timeout=4)
    except Exception:  # noqa: BLE001
        return ["unknown"]
    if r.returncode not in (0, 1):
        return ["unknown"]
    me = str(os.getpid())
    return sorted({x for x in r.stdout.split() if x and x != me})


def process_name(pid):
    try:
        r = subprocess.run(["/bin/ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True, timeout=2)
        name = r.stdout.strip()
    except Exception:  # noqa: BLE001
        name = ""
    if not name:
        return "unknown process"
    m = re.search(r"/([^/]+)\.app/", name)
    return m.group(1) if m else os.path.basename(name)


# ---------------------------------------------------------------- the driver

class O2C23TDirect:
    def __init__(self, on_event=None, *, bench_pc=False):
        self.on_event = on_event
        self._bench_pc = bench_pc
        self._ser = None
        self._port = None
        self._usb_id = None
        self._emulator = False
        self._held = None
        self._loop = None
        self._reader = None
        self._stop = threading.Event()
        self._tlock = threading.Lock()
        self._wlock = threading.Lock()
        self._last_write = 0.0
        self._queue = None  # asyncio.Lock for write commands, made on the loop
        self._conn_lock = None
        self._waiters = set()
        self._reset_telemetry()

    # ---- public
    def info(self):
        link = {"mode": "bench" if self._bench_pc else "direct", "connected": self._connected(),
                "port": self._port, "usb_id": self._usb_id, "emulator": self._emulator}
        if self._bench_pc:
            link["usb_instance"] = getattr(self._ser, "identity", None)
            link["leased"] = getattr(self._ser, "leased", False)
        return link

    async def connect(self, port=None):
        self._bind_loop()
        async with self._conn_lock, self._queue:
            if self._connected():
                if port is None or port == self._port:
                    return {"ok": True, "cmd": "connect", "already": True, **self.info()}
                return {"ok": False, "cmd": "connect", "error": "busy",
                        "message": f"already connected to {self._port}; release it first"}
            if self._bench_pc:
                from .bench_serial import PORT
                if port is not None and port != PORT:
                    return {"ok": False, "cmd": "connect", "error": "bad_port",
                            "message": "Bench PC mode only accepts the configured scope"}
                pick = {"ok": True, "port": PORT, "usb_id": USB_ID}
                emulator = False
            elif port is None:
                pick = select_port(await asyncio.to_thread(list_serial_ports))
                emulator = False
            else:
                ports = [] if _PTY_RE.match(str(port)) else await asyncio.to_thread(list_serial_ports)
                pick = check_explicit_port(port, ports)
                emulator = bool(pick.get("emulator"))
            if not pick["ok"]:
                return {"cmd": "connect", **pick}
            p = pick["port"]
            holders = [] if self._bench_pc else await asyncio.to_thread(port_holders, p)
            if holders:
                names = [f"{await asyncio.to_thread(process_name, x) if x != 'unknown' else 'unknown process'} (pid {x})"
                         for x in holders]
                held_by = ", ".join(names)
                self._held = {"port": p, "pids": holders}
                return {"ok": False, "cmd": "connect", "error": "held", "port": p, "held_by": held_by,
                        "pids": holders, "message": f"{p} is held by {held_by}; close it or press Retry"}
            self._held = None
            try:
                opening = asyncio.create_task(asyncio.to_thread(self._open, p))
                ser = await asyncio.shield(opening)
            except asyncio.CancelledError:
                # A cancelled worker can still finish opening its exclusive port.
                def release_late(task):
                    if not task.cancelled() and task.exception() is None:
                        asyncio.create_task(asyncio.to_thread(task.result().close))
                opening.add_done_callback(release_late)
                raise
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "cmd": "connect", "error": "open_failed", "port": p,
                        "message": f"cannot open {p}: {e}"}
            with self._tlock:
                self._ser = ser
                self._port = p
                self._usb_id = pick.get("usb_id")
                self._emulator = emulator
                self._reset_telemetry()
                self._stop.clear()
            self._reader = threading.Thread(target=self._read_loop, args=(ser,), name="o2c23t-reader", daemon=True)
            self._reader.start()
            # As the app does on connect: identity and generator state.
            try:
                if not await self._query_state("VER?", "$VER,") or not self.t["ver"]:
                    raise Refusal("timeout", "no valid OpenScope version reply within 2 s")
                if not await self._query_state("GEN:?", "$GEN,") or not self.t["gen"]:
                    raise Refusal("timeout", "no valid generator state reply within 2 s")
                self._require_connected()
            except asyncio.CancelledError:
                await asyncio.to_thread(self._close)
                raise
            except Refusal as e:
                await asyncio.to_thread(self._close)
                return {"ok": False, "cmd": "connect", "error": e.code, "message": str(e), "port": p}
            self._emit({"type": "connected", "port": p})
            t = self.t
            return {"ok": True, "cmd": "connect", **self.info(),
                    "firmware": {"version": t["ver"]["version"], "hw": t["ver"]["hw"]} if t["ver"] else None}

    async def release(self):
        self._bind_loop()
        async with self._conn_lock, self._queue:
            port = self._port
            await asyncio.to_thread(self._close)
            return {"ok": True, "cmd": "release", "released": port}

    async def save_device_screen(self):
        """Ask the firmware to save its LCD once. Only an acknowledgement travels over CDC."""
        self._bind_loop()
        ser = self._ser
        try:
            async with self._queue:
                if self._ser is not ser:
                    raise Refusal("not_connected", "the 2C23T connection changed")
                self._require_connected()
                # A lost reply can still mean a file was saved. Never retry this write.
                reply = await self._query_state("SHOT", "$SHOT,", timeout=5.0)
                if reply == "$SHOT,OK":
                    return {"ok": True, "confirmed": True}
                if reply is None:
                    self._require_connected()
                    raise Refusal("timeout", "No SHOT reply within 5 s. Check the 2C23T drive before trying again.")
                if reply == "$SHOT,ERR,BUSY":
                    raise Refusal("busy", "The 2C23T is busy. Wait for it to finish before trying again.")
                if reply == "$SHOT,ERR,NOFS":
                    raise Refusal("no_fs", "The 2C23T cannot access its screenshot storage.")
                raise Refusal("no_confirm", "The 2C23T did not confirm the screen save.")
        except Refusal as e:
            return {"ok": False, "error": e.code, "message": str(e), **e.extra}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": "failed", "message": f"{type(e).__name__}: {e}"}

    async def call(self, req):
        self._bind_loop()
        if not isinstance(req, dict):
            return {"ok": False, "error": "bad_request", "message": "expected one JSON object"}
        cmd = str(req.get("cmd") or "")
        try:
            if cmd in WRITE_CMDS:
                ser = self._ser
                async with self._queue:
                    if self._ser is not ser:
                        raise Refusal("not_connected", "the 2C23T connection changed")
                    r = await self._run(cmd, req)
            else:
                r = await self._run(cmd, req)
            return {"ok": True, "cmd": cmd, **r}
        except Refusal as e:
            return {"ok": False, "cmd": cmd, "error": e.code, "message": str(e), **e.extra}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "cmd": cmd, "error": "failed", "message": f"{type(e).__name__}: {e}"}

    # ---- serial (blocking parts run in threads)
    def _open(self, port):
        if self._bench_pc:
            from .bench_serial import BenchSerial
            return BenchSerial(port)
        import fcntl
        import termios
        import serial
        ser = serial.Serial()
        ser.port = port
        ser.baudrate = BAUD
        ser.bytesize = serial.EIGHTBITS
        ser.parity = serial.PARITY_NONE
        ser.stopbits = serial.STOPBITS_ONE
        ser.timeout = 0.1
        ser.write_timeout = 2
        ser.exclusive = True  # flock(LOCK_EX|LOCK_NB), as node-serialport's lock does
        ser.open()
        try:
            fcntl.ioctl(ser.fd, termios.TIOCEXCL)  # real ttys: further opens fail with EBUSY (ptys ignore it)
        except OSError:
            ser.close()
            raise
        ser.reset_input_buffer()
        return ser

    def _close(self):
        self._stop.set()
        ser, self._ser = self._ser, None
        if ser is not None:
            try:
                ser.close()
            except Exception:  # noqa: BLE001
                pass
        r = self._reader
        if r and r is not threading.current_thread():
            r.join(2)
        self._reader = None
        self._port = None
        self._usb_id = None
        self._emulator = False
        self._reset_telemetry()

    def _connected(self):
        s = self._ser
        return bool(s is not None and s.is_open and not self._stop.is_set())

    def _read_loop(self, ser):
        buf = ""
        err = None
        while self._ser is ser and not self._stop.is_set():
            try:
                data = ser.read(ser.in_waiting or 1)
            except Exception as e:  # noqa: BLE001  (unplugged, network USB link dropped, closed)
                err = e
                break
            if not data:
                continue
            buf += data.decode("utf-8", errors="replace")
            parts = re.split(r"\r\n|\n|\r", buf)
            buf = parts.pop()
            if len(buf) > 4096:
                buf = ""  # recover if a corrupt stream loses line delimiters
            for line in parts:
                line = line.strip()
                if line and len(line) <= 4096:
                    try:
                        self._on_line(line, ser)
                    except (ValueError, OverflowError):
                        continue  # ignore malformed numeric telemetry, keep the reader alive
        if err is not None and not self._stop.is_set() and self._ser is ser:
            self._call_loop(self._lost, ser, str(err))
            try:
                ser.close()
            except Exception:  # noqa: BLE001
                pass

    def _lost(self, ser, message):
        # A new connection can have the same port name as the previous reader.
        # Finish on the event loop, guarded by the exact transport instance.
        with self._tlock:
            if ser is not self._ser or self._stop.is_set():
                return
            self._stop.set()
            self._reset_telemetry()
        self._emit({"type": "disconnected", "port": self._port, "message": message})

    def _write_line(self, cmd):
        with self._wlock:
            ser = self._ser
            if ser is None or not ser.is_open or self._stop.is_set():
                raise Refusal("send_failed", "port is closed")
            gap = WRITE_GAP_S - (time.monotonic() - self._last_write)
            if gap > 0:
                time.sleep(gap)
            try:
                ser.write((cmd + "\n").encode("ascii"))
                ser.flush()
            except Exception as e:  # noqa: BLE001
                raise Refusal("send_failed", f"{type(e).__name__}: {e}")
            finally:
                self._last_write = time.monotonic()

    async def _send(self, cmd):
        await asyncio.to_thread(self._write_line, cmd)

    # ---- telemetry
    def _reset_telemetry(self):
        self.t = {"probeAt": time.monotonic() + SILENCE_PROBE_S, "missed": False,
                  "ver": None, "upd": None, "mode": None, "modeAt": 0, "lastDataMode": None, "dataAt": 0,
                  "dmm": None, "dmmState": None, "scope": None, "scopeState": None, "stateRetryAt": {},
                  "wave": {1: None, 2: None}, "waveAt": 0, "frame": None, "pending": None,
                  "gen": None, "genAt": 0, "genMod": None, "duty": None, "dutyAt": 0, "freq": None, "shot": None}

    def _on_line(self, line, ser=None):
        """Reader thread: parse, keep the latest state, then hand the line to the loop for waiters/events."""
        now = time.time()
        parts = [s.strip() for s in line.split(",")]
        ev = None
        with self._tlock:
            if ser is not None and (self._ser is not ser or self._stop.is_set()):
                return
            t = self.t
            if line.startswith("$MODE,"):
                m = parts[1].upper() if len(parts) > 1 else ""
                if m not in MODES.values():
                    return
                if m != t["mode"]:
                    ev = {"type": "mode", "value": m}
                    t["pending"] = None
                    t["stateRetryAt"].clear()
                    if m == "SCOPE":
                        t["frame"] = None
                        t["scope"] = None
                        t["scopeState"] = None
                        t["wave"] = {1: None, 2: None}
                    elif m == "DMM":
                        t["dmmState"] = None
                t["mode"], t["modeAt"] = m, now
            elif line.startswith("$VER,"):
                t["ver"] = parse_ver(line)
            elif line.startswith("$UPD,"):
                t["upd"] = parse_upd(line)
            elif line.startswith("$DMMSTATE,"):
                t["dmmState"] = parse_dmm_state(line)
            elif line.startswith("$SCOPESTATE,"):
                t["scopeState"] = parse_scope_state(line)
            elif line.startswith("$GENMOD,"):
                t["genMod"] = parse_gen_mod(line)
            elif line.startswith("$GEN,"):
                values = _ints(parts[1:5])
                if not values or len(values) != 4:
                    return
                run, freq, wave, amp = values
                if not (run in (0, 1) and 1 <= freq <= 2000000 and 0 <= wave < len(GEN_WAVES) and 1 <= amp <= 33):
                    return
                t["gen"] = {"running": bool(run), "freq_hz": freq, "wave": wave,
                            "wave_name": GEN_WAVES[wave], "amp_v": amp / 10,
                            "duty_pct": t["duty"], "at": _iso(now)}
                t["genAt"] = now
            elif line.startswith("$DUTY,"):
                if not parts[1].isdigit() or not 1 <= int(parts[1]) <= 99:
                    return
                t["duty"] = int(parts[1])
                t["dutyAt"] = now
                if t["gen"]:
                    t["gen"] = {**t["gen"], "duty_pct": t["duty"]}
            elif line.startswith("$FREQ,"):
                t["freq"] = {"ch1": parts[1] if len(parts) > 1 and parts[1] else None,
                             "ch2": parts[2] if len(parts) > 2 and parts[2] else None}
            elif line.startswith("$SHOT,"):
                t["shot"] = {"status": parts[1] if len(parts) > 1 else "", "at": now}
            elif line.startswith("$DMM,") and len(parts) >= 5:
                t["lastDataMode"], t["dataAt"] = "DMM", now
                t["dmm"] = parse_dmm(parts, now)
                # A touch and release can share one serial read. Keep each
                # frame, not a reference to the latest value in the cache.
                if t["mode"] in (None, "DMM"):
                    ev = {"type": "dmm", "port": self._port, "at": now,
                          "reading": public_dmm(t["dmm"]), "state": t["dmmState"]}
            elif line.startswith("$SCOPE,"):
                t["pending"] = None
                if (len(parts) < 11 or not parse_timebase_ns(parts[1]) or any(x not in ("0", "1") for x in parts[8:11])
                        or any(parts[8 + ch] == "1" and not parse_vdiv_mv(parts[1 + ch]) for ch in (1, 2))):
                    return
                t["lastDataMode"], t["dataAt"] = "SCOPE", now
                t["scope"] = {
                    "timebase": parts[1], "ch1_vdiv": parts[2], "ch2_vdiv": parts[3],
                    "ch1_freq_hz": _js_int(parts[4]), "ch1_vpp_v": _js_int(parts[5]) / 1000,
                    "ch2_freq_hz": _js_int(parts[6]), "ch2_vpp_v": _js_int(parts[7]) / 1000,
                    "running": parts[8] == "1", "ch1_enabled": parts[9] == "1", "ch2_enabled": parts[10] == "1",
                    "at": _iso(now), "_at": now}
                # A new header starts a new frame. Until all its enabled traces
                # arrive, do not scale old samples with these new settings.
                t["pending"] = {1: None, 2: None}
                if not (t["scope"]["ch1_enabled"] or t["scope"]["ch2_enabled"]):
                    t["wave"], t["frame"] = t["pending"], None
                    t["pending"] = None
            elif line.startswith("$WAVE,") and len(parts) >= 3:
                w, s = t["pending"], t["scope"]
                if (w is None or parts[1] not in ("1", "2") or not s[f"ch{parts[1]}_enabled"]
                        or not re.fullmatch(r"[0-9a-fA-F]{600}", parts[2])):
                    return
                w[int(parts[1])] = list(bytes.fromhex(parts[2]))
                if all(w[ch] or not s[f"ch{ch}_enabled"] for ch in (1, 2)):
                    t["wave"], t["pending"] = w, None
                    t["waveAt"] = now
                    t["frame"] = {"scope": s, "state": t["scopeState"], "takenAt": now,
                                  "tb": s["timebase"], "v1": s["ch1_vdiv"], "v2": s["ch2_vdiv"],
                                  "ch1En": s["ch1_enabled"], "ch2En": s["ch2_enabled"],
                                  "wave1": w[1], "wave2": w[2]}
            if line.startswith(("$SCOPE,", "$WAVE,", "$DMM,", "$GEN,", "$MODE,", "$SHOT,",
                                "$DMMSTATE,", "$SCOPESTATE,", "$DUTY,")) or (line.startswith("$VER,") and t["ver"]):
                t["probeAt"] = time.monotonic() + SILENCE_PROBE_S
                t["missed"] = False
        self._call_loop(self._dispatch, line, ev, t, now)

    def _call_loop(self, fn, *args):
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(fn, *args)
        except RuntimeError:
            pass

    def _dispatch(self, line, ev, telemetry, received):
        if telemetry is not self.t:
            return
        claimed = False
        for w in list(self._waiters):
            fut, match, registered = w
            # The reader can already have received a reply that's still
            # queued when a new command registers its waiter.
            if received < registered:
                continue
            if fut.done():
                self._waiters.discard(w)
                continue
            try:
                hit = match(line)
            except Exception:  # noqa: BLE001
                hit = False
            if hit:
                claimed = True
                self._waiters.discard(w)
                fut.set_result(line)
        # The front-panel shortcut and SHOT share a success indication. A
        # pending request owns its own import, never attach that image twice.
        if not claimed and line == "$SHOT,OK":
            self._emit({"type": "screen_saved", "port": self._port, "at": received})
        if ev:
            self._emit(ev)

    def _emit(self, ev):
        cb = self.on_event
        if not cb:
            return
        try:
            r = cb(ev)
            if inspect.isawaitable(r):
                asyncio.ensure_future(r)
        except Exception:  # noqa: BLE001
            pass

    def _wait_for(self, match, timeout):
        """Register before sending; await the result: the line or None."""
        fut = self._loop.create_future()
        w = (fut, match, time.time())
        self._waiters.add(w)

        async def waiter():
            try:
                return await asyncio.wait_for(asyncio.shield(fut), timeout)
            except asyncio.TimeoutError:
                return None
            finally:
                self._waiters.discard(w)
                if not fut.done():
                    fut.cancel()
        return asyncio.ensure_future(waiter())

    def _bind_loop(self):
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop
            self._queue = asyncio.Lock()
            self._conn_lock = asyncio.Lock()
            self._waiters = set()

    # ---- request helpers
    def _app_block(self):
        h = self._held
        return {"name": APP_NAME, "mode": "bench" if self._bench_pc else "direct", "simulated": self._emulator,
                "test_port": self._port if self._emulator else None,
                "port_held": {"port": h["port"], "pids": h["pids"]} if h else None}

    def _require_connected(self):
        if self._connected():
            return
        h = self._held
        msg = (f"no device connected: {h['port']} is held by pid {', '.join(h['pids'])} (another app, e.g. Open2C23T)"
               if h else "no device connected (direct driver)")
        raise Refusal("not_connected", msg, {"app": self._app_block()})

    def _current_mode(self):
        return self.t["mode"] or self.t["lastDataMode"]

    async def _query_state(self, q, prefix, timeout=2.0):
        if q in ("DMM:?", "SCOPE:STATE?"):
            # Explicit queries always run, but a missing reply should not trigger
            # another automatic request on the very next status poll.
            self.t["stateRetryAt"][q] = time.monotonic() + STATUS_RETRY_S
        w = self._wait_for(lambda l: l.startswith(prefix), timeout)
        try:
            await self._send(q)
            return await w
        finally:
            if not w.done():
                w.cancel()

    def _snapshot(self):
        with self._tlock:
            return self.t["frame"]

    async def _refresh_generator(self, t):
        # A front-panel change can announce only $MODE. Unlike DMM and
        # scope frames, generator settings need explicit read-only queries.
        for query, prefix in (("GEN:?", "$GEN,"), ("GEN:DUTY:?", "$DUTY,")):
            if self.t is not t or self._current_mode() != "GEN":
                return
            if time.monotonic() < t["stateRetryAt"].get(query, 0):
                continue
            reply = await self._query_state(query, prefix, timeout=STATUS_PROBE_TIMEOUT_S)
            if self._current_mode() == "GEN":
                delay = 0.8 if reply else (STATUS_RETRY_S if prefix == "$DUTY," else 1.5)
                t["stateRetryAt"][query] = time.monotonic() + delay

    async def _check_silence(self, t):
        # A quiet HOLD or DMM is legitimate. Only probe idle links, never
        # interrupt SHOT or use the optional extended status queries as proof.
        if self._queue.locked() or time.monotonic() < t["probeAt"]:
            return
        async with self._queue:
            ser = self._ser
            if t is not self.t or not self._connected():
                return
            await self._query_state("VER?", "$VER,", timeout=1.0)
            with self._tlock:
                if t is not self.t or time.monotonic() < t["probeAt"]:
                    return  # A version reply or other telemetry proved liveness.
                if not t["missed"]:
                    t.update(missed=True, probeAt=time.monotonic() + PROBE_RETRY_S)
                    return
            self._lost(ser, "No telemetry or reply to two 2C23T version queries")
            await asyncio.to_thread(self._close)

    async def _run(self, cmd, req):
        t = self.t
        if cmd == "ping":
            return {"app": self._app_block()}

        if cmd == "status":
            self._require_connected()
            await self._check_silence(t)
            self._require_connected()
            # Some firmware streams data but omits the optional state replies.
            # Leave those settings unknown. The reader still accepts late replies.
            mode = self._current_mode()
            if not self._queue.locked() and mode == "GEN":
                async with self._queue:
                    await self._refresh_generator(t)
                self._require_connected()
            elif not self._queue.locked() and mode in ("DMM", "SCOPE"):
                async with self._queue:
                    if mode == "SCOPE":
                        key, q, prefix = "scopeState", "SCOPE:STATE?", "$SCOPESTATE,"
                    else:
                        key, q, prefix = "dmmState", "DMM:?", "$DMMSTATE,"
                    if t[key] is None and time.monotonic() >= t["stateRetryAt"].get(q, 0):
                        await self._query_state(q, prefix, timeout=STATUS_PROBE_TIMEOUT_S)
                self._require_connected()
            with self._tlock:
                gen = t["gen"]
                if self._current_mode() == "GEN":
                    # Never display an old STOP or duty setting as a fresh
                    # observation when the device stops answering.
                    cutoff = max(t["modeAt"], time.time() - 3)
                    if t["genAt"] < cutoff:
                        gen = None
                    elif gen and t["dutyAt"] < cutoff:
                        gen = {**gen, "duty_pct": None}
                return {
                    "app": self._app_block(), "connected": True, "port": self._port,
                    "firmware": {"version": t["ver"]["version"], "hw": t["ver"]["hw"]} if t["ver"] else None,
                    "update_state": t["upd"], "mode": self._current_mode(), "mode_announced": bool(t["mode"]),
                    "dmm": public_dmm(t["dmm"]) if t["dmm"] else None, "dmm_state": t["dmmState"],
                    "scope": public_scope(t["scope"]) if t["scope"] else None, "scope_state": t["scopeState"],
                    "gen": gen, "gen_mod": t["genMod"], "logging": None}

        if cmd == "dmm":
            self._require_connected()
            count = max(0, min(100, _js_int(req.get("watch"))))
            if not count:
                if not t["dmm"]:
                    raise Refusal("no_data", "no $DMM frame received yet (is the device in DMM mode?)")
                return {"reading": public_dmm(t["dmm"])}
            items = []
            while len(items) < count:
                line = await self._wait_for(lambda l: l.startswith("$DMM,"), 3.0)
                if not line:
                    raise Refusal("timeout", f"no $DMM frame within 3 s (got {len(items)} of {count})")
                if not self._connected():
                    raise Refusal("not_connected", "device disconnected")
                items.append(public_dmm(self.t["dmm"]))
            return {"readings": len(items), "items": items}

        if cmd == "scope":
            self._require_connected()
            snap = self._snapshot()
            if not snap:
                raise Refusal("no_data", "no complete $SCOPE/$WAVE frame with an enabled channel")
            csv_p = safe_out_path(req["csv"], ".csv") if req.get("csv") else None
            png_p = safe_out_path(req["png"], ".png") if req.get("png") else None
            out = {"scope": public_scope(snap["scope"]), "scope_state": snap["state"], "frame_ts": snap["takenAt"],
                   "wave_age_ms": int(_now_ms() - snap["takenAt"] * 1000)}
            if csv_p:
                data = capture_to_csv(snap)
                await asyncio.to_thread(_write_capture, csv_p, lambda p: _write_text(p, data))
                out["csv"] = csv_p
            if png_p:
                await asyncio.to_thread(_write_capture, png_p, lambda p: render_scope_png(snap, p))
                out["png"] = png_p
            out["capture_channels" if csv_p or png_p else "channels"] = channel_data(snap)
            return out

        if cmd == "mode":
            self._require_connected()
            m = MODES.get(str(req.get("mode") or "").lower())
            if not m:
                raise Refusal("bad_request", "mode dmm|scope|gen")
            for attempt in range(3):
                w = self._wait_for(lambda l, m=m: l.upper() == f"$MODE,{m}", 1.5)
                await self._send(f"MODE:{m}")
                announced = await w
                # The device only announces a change: already there → no $MODE line.
                if announced or self._already_in(m):
                    if m == "SCOPE":
                        await self._query_state("SCOPE:STATE?", "$SCOPESTATE,")
                    elif m == "DMM":
                        await self._query_state("DMM:?", "$DMMSTATE,")
                    # The generator can be enabled yet stopped in DMM mode.
                    await self._query_state("GEN:?", "$GEN,")
                    return {"mode": m, "confirmed": True, "attempts": attempt + 1,
                            **({} if announced else {"already": True})}
            raise Refusal("no_confirm", f"device did not answer $MODE,{m} after 3 tries")

        if cmd == "key":
            self._require_connected()
            name = str(req.get("key") or "").upper()
            if req.get("long") and not name.endswith("_LONG"):
                name += "_LONG"
            if name not in KEY_NAMES:
                raise Refusal("bad_key", f"unknown key '{name}'. Known: {' '.join(KEY_NAMES)}")
            await self._send(f"KEY:{name}")
            return {"key": name}

        if cmd == "gen":
            self._require_connected()
            return await self._gen(req)

        if cmd == "dmmset":
            self._require_connected()
            return await self._dmmset(req)

        if cmd == "scopeset":
            self._require_connected()
            return await self._scopeset(req)

        if cmd == "query":
            self._require_connected()
            q = {"ver": ("VER?", "$VER,"), "upd": ("UPD?", "$UPD,"), "freq": ("SCOPE:FREQ?", "$FREQ,"),
                 "scope_state": ("SCOPE:STATE?", "$SCOPESTATE,"), "gen": ("GEN:?", "$GEN,"),
                 "dmm_state": ("DMM:?", "$DMMSTATE,")}.get(req.get("what"))
            if not q:
                raise Refusal("bad_request", "query ver|upd|freq|scope_state|gen|dmm_state")
            line = await self._query_state(*q)
            if not line:
                raise Refusal("timeout", f"no {q[1]} reply within 2 s")
            return {"sent": q[0], "reply": line}

        if cmd in APP_ONLY:
            raise Refusal("unsupported", f"'{cmd}' is not available in the direct driver")
        raise Refusal("bad_request", f"unknown command '{cmd}'")

    def _already_in(self, m):
        t = self.t
        if t["mode"] == m:
            return True
        fresh = time.time() - (t["dataAt"] or 0) < 1.5
        return fresh and t["lastDataMode"] == m

    async def _dmmset(self, req):
        what = str(req.get("what") or "").lower()
        if what == "func":
            f = str(req.get("value") or "").upper()
            if f not in DMM_FUNCS:
                raise Refusal("range", f"func must be one of {' '.join(DMM_FUNCS)}")

            def confirms(reported, status):
                # HW4.0 OpenScope 2026.12.10 reports combined continuity/diode as
                # DIODE. Wait past the empty HOLD frame for the mode read-back.
                if f == "CONT" and reported == "DIODE":
                    return status.upper() == "OK"
                return f in ("AUTO", "LIVE") or reported == f

            def match(l):
                if not l.startswith("$DMM,"):
                    return False
                p = l.split(",")
                return len(p) >= 5 and confirms(p[1].strip().upper(), p[4].strip())

            w = self._wait_for(match, 3.0)
            await self._send(f"MODE:{f}")
            if not await w:
                raise Refusal("no_confirm", f"no $DMM frame in {f} within 3 s")
            await self._query_state("DMM:?", "$DMMSTATE,")
            frame = self.t["dmm"]
            if not frame or not confirms(frame["function"], frame["status"]):
                raise Refusal("no_confirm", f"latest $DMM frame does not confirm {f}")
            reading = public_dmm(frame)
            if f == "CONT" and reading["function"] == "DIODE":
                return {"func": "DIODE", "requested_func": f, "reading": reading}
            return {"func": f, "reading": reading}
        if what in ("hold", "rel"):
            v = req.get("value")
            v = "" if v is None else (("1" if v else "0") if isinstance(v, bool) else str(v).lower())
            arg = {"1": "1", "on": "1", "true": "1", "0": "0", "off": "0", "false": "0", "toggle": "toggle"}.get(v)
            if not arg:
                raise Refusal("range", f"{what} needs 1|0|toggle")
            if arg == "toggle":
                # The device is told 1 or 0 explicitly (as the Open2C23T client does): ask its state first.
                if not await self._query_state("DMM:?", "$DMMSTATE,") or not self.t["dmmState"]:
                    raise Refusal("timeout", "no $DMMSTATE reply within 2 s")
                arg = "0" if self.t["dmmState"][what] else "1"
            await self._send(f"DMM:{what.upper()}:{arg}")
            await asyncio.sleep(0.12)
            line = await self._query_state("DMM:?", "$DMMSTATE,")
            if not line:
                raise Refusal("timeout", "no $DMMSTATE reply within 2 s")
            want = arg == "1"
            st = self.t["dmmState"]
            if not st:
                raise Refusal("no_confirm", "invalid $DMMSTATE reply")
            if st[what] != want:
                raise Refusal("no_confirm", f"device reports {what} {'on' if st[what] else 'off'}")
            return {"dmm_state": st}
        raise Refusal("bad_request", "dmmset func FUNC | hold 1|0|toggle | rel 1|0|toggle")

    async def _scope_readback(self, *, required=False):
        # Some firmware only streams $SCOPE. Keep the full reply window for
        # extended controls and devices that have answered SCOPE:STATE? before.
        previous = self.t["scopeState"]
        timeout = 2.0 if required or previous else STATUS_PROBE_TIMEOUT_S
        line = await self._query_state("SCOPE:STATE?", "$SCOPESTATE,", timeout=timeout)
        if self._current_mode() != "SCOPE":
            raise Refusal("no_state", "the device is not in scope mode")
        if not line:
            # A pre-write reply must not reappear in status as confirmation.
            # Keep any late reply the reader has accepted in the meantime.
            with self._tlock:
                if self.t["scopeState"] is previous:
                    self.t["scopeState"] = None
            if not required:
                return None
        state = parse_scope_state(line) if line else None
        if not state:
            raise Refusal("no_state", "no valid $SCOPESTATE for this control")
        return state

    async def _fresh_scope(self, since, timeout=1.0):
        # _on_line only dispatches valid headers. A header may already have
        # arrived while we were waiting for an optional SCOPE:STATE? reply.
        sc = self.t["scope"]
        if not sc or sc["_at"] < since:
            await self._wait_for(lambda l: l.startswith("$SCOPE,"), timeout)
            sc = self.t["scope"]
        if self._current_mode() != "SCOPE" or not sc or sc["_at"] < since:
            raise Refusal("no_state", "no fresh $SCOPE settings in scope mode")
        return sc

    async def _scopeset(self, req):
        what = str(req.get("what") or "").lower()

        def step(v):
            return v if v in ("+", "-") else None

        check = None
        if what == "run":
            cmd = "SCOPE:RUN"
            check = lambda s: bool(s["running"])  # noqa: E731
        elif what == "stop":
            cmd = "SCOPE:STOP"
            check = lambda s: not s["running"]  # noqa: E731
        elif what == "auto":
            await self._scope_readback(required=True)
            cmd = "SCOPE:AUTO"
        elif what == "single":
            st0 = await self._scope_readback(required=True)
            await self._send(f"SCOPE:TRIG:2,{st0['trigSrc']},{st0['trigEdge']},{st0['trigLevel']}")
            await asyncio.sleep(0.12)
            cmd = "SCOPE:RUN"
            check = lambda s: s["trigMode"] == 2  # noqa: E731
        elif what in ("tb", "vdiv"):
            if what == "tb":
                key, prefix, parse, name, target, eg = "timebase", "SCOPE:TB:", parse_timebase_ns, "timebase", target_ns(req.get("value")), "1ms"
            else:
                ch = _int_in(req.get("ch"), 1, 2, "ch")
                key, prefix, parse, name, target, eg = f"ch{ch}_vdiv", f"SCOPE:CH{ch}:", parse_vdiv_mv, f"CH{ch} V/div", target_mv(req.get("value")), "500mV"
            d = step(req.get("value"))
            if d:
                before = parse((await self._fresh_scope(time.time()))[key])
                if before is None:
                    raise Refusal("no_state", f"{name}: cannot read the device's label")
                cmd = prefix + d
            elif target is None or not math.isfinite(target) or target <= 0:
                raise Refusal("range", f"{name}: give + or - for one step, or a value with its unit such as {eg} "
                                       "(there is no setting by index)")
            else:
                return await self._step_to(key, prefix, parse, target, name, str(req.get("value")).strip())
        elif what == "coup":
            ch = _int_in(req.get("ch"), 1, 2, "ch")
            dc = _int_in(req.get("value"), 0, 1, "coupling (1 = DC)")
            await self._scope_readback(required=True)
            cmd = f"SCOPE:COUP:{ch},{dc}"
            check = lambda s: int(s[f"coup{ch}"]) == dc  # noqa: E731
        elif what == "ch":
            ch = _int_in(req.get("ch"), 1, 2, "ch")
            en = _int_in(req.get("value"), 0, 1, "enable")
            cmd = f"SCOPE:CH:{ch},{en}"
            check = lambda s: int(s[f"en{ch}"]) == en  # noqa: E731
        elif what == "trig":
            m = None if req.get("mode") is None else _int_in(req["mode"], 0, 3, "trigger mode (0 AUTO, 1 NORM, 2 SNGL, 3 FREE)")
            sr = None if req.get("src") is None else _int_in(req["src"], 1, 2, "trigger source")
            e = None if req.get("edge") is None else _int_in(req["edge"], 0, 1, "edge (0 rising, 1 falling)")
            lv = None if req.get("level") is None else _int_in(req["level"], 0, 255, "trigger level (raw)")
            base = await self._scope_readback(required=True)
            m = base["trigMode"] if m is None else m
            sr = base["trigSrc"] if sr is None else sr
            e = base["trigEdge"] if e is None else e
            lv = base["trigLevel"] if lv is None else lv
            cmd = f"SCOPE:TRIG:{m},{sr},{e},{lv}"
            check = lambda s: (s["trigMode"], s["trigSrc"], s["trigEdge"], s["trigLevel"]) == (m, sr, e, lv)  # noqa: E731
        else:
            raise Refusal("bad_request", "scopeset run|stop|single|auto | tb +|-|VALUE | vdiv CH +|-|VALUE | "
                                         "coup CH 0|1 | ch CH 0|1 | trig [mode M] [src S] [edge E] [level L]")
        if self._current_mode() != "SCOPE":
            raise Refusal("no_state", "the device is not in scope mode")
        await self._send(cmd)
        sent_at = time.time()
        await asyncio.sleep(0.15)
        st = await self._scope_readback(required=what in ("single", "auto", "coup", "trig"))
        if st and check and not check(st):
            raise Refusal("no_confirm", f"$SCOPESTATE does not confirm {cmd}")
        if what in ("tb", "vdiv"):
            sc = await self._fresh_scope(sent_at)
            if parse(sc[key]) == before:  # a header in transit can still carry the old label
                sc = await self._fresh_scope(time.time())
            if parse(sc[key]) in (None, before):
                raise Refusal("no_confirm", f"no change in {name} after {cmd}")
        elif st is None:
            sc = await self._fresh_scope(sent_at)
            confirmed = sc[f"ch{ch}_enabled"] == en if what == "ch" else check(sc)
            if not confirmed:
                raise Refusal("no_confirm", f"$SCOPE does not confirm {cmd}")
        else:
            sc = self.t["scope"] or {}
        return {"sent": cmd, "scope_state": st, "settings": self._scope_labels(sc, st)}

    @staticmethod
    def _scope_labels(sc, st):
        """Keep extended state separate from the fields confirmed by $SCOPE."""
        keys = ("timebase", "ch1_vdiv", "ch2_vdiv")
        if st is None:
            keys += ("running", "ch1_enabled", "ch2_enabled")
        return {k: sc.get(k) for k in keys}

    async def _step_to(self, key, prefix, parse, target, name, asked):
        """Timebase or V/div to a value, using only the step commands the Open2C23T client sends: step, read the
        label the device reports in $SCOPE, repeat. Nothing is assumed about which settings the device has: a
        value it does not offer is refused where the stepping stops or jumps over it."""
        since = time.time()
        cur = (await self._fresh_scope(since, 1.5))[key]
        cur_v = parse(cur or "")
        if cur_v is None:
            raise Refusal("no_state", f"{name}: cannot read the device's label {cur!r}")
        sent, d, flipped = [], ("+" if target > cur_v else "-"), False
        while cur_v != target:
            if len(sent) >= 40:
                raise Refusal("range", f"{name}: {asked} not reached in 40 steps (now {cur})")
            before, before_v = cur, cur_v
            await self._send(prefix + d)
            since = time.time()
            sent.append(prefix + d)
            await asyncio.sleep(0.15)
            for _ in range(3):                       # a line already on its way may still carry the old label
                cur = (await self._fresh_scope(time.time()))[key]
                if cur != before:
                    break
            cur_v = parse(cur or "")
            if cur_v is None:
                raise Refusal("no_state", f"{name}: cannot read the device's label {cur!r}")
            if cur_v == target:
                break
            if cur == before:
                raise Refusal("range", f"{name}: the device has no {asked} setting (it stops at {cur})")
            if (cur_v - target) * (before_v - target) < 0:
                raise Refusal("range", f"{name}: the device has no {asked} setting (it steps from {before} to {cur})")
            if abs(cur_v - target) > abs(before_v - target):     # + and - run the other way on this device
                if flipped:
                    raise Refusal("range", f"{name}: {asked} cannot be reached (now {cur})")
                d, flipped = ("-" if d == "+" else "+"), True
        st = await self._scope_readback()
        sc = await self._fresh_scope(since)
        if parse(sc[key]) != target:
            raise Refusal("no_confirm", f"{name} changed after stepping to {asked}")
        return {"sent": sent, "steps": len(sent), "value": sc[key], "scope_state": st, "settings": self._scope_labels(sc, st)}

    async def _gen(self, req):
        a = str(req.get("action") or "").lower()
        if a in ("", "state"):
            cmd = None
        elif a in ("run", "on"):
            cmd = "GEN:RUN"
        elif a in ("stop", "off"):
            cmd = "GEN:STOP"
        elif a == "wave":
            v = req.get("value")
            w = "" if v is None else str(v).lower()
            idx = int(w) if re.fullmatch(r"\d+", w) else (GEN_WAVES.index(w) if w in GEN_WAVES else -1)
            if not 0 <= idx <= 15:
                raise Refusal("range", f"wave 0..15 or {'|'.join(GEN_WAVES)}")
            cmd = f"GEN:WAVE:{idx}"
        elif a == "freq":
            cmd = f"GEN:FREQ:{int(js_round(_num_in(req.get('value'), 1, 2000000, 'freq (Hz)')))}"
        elif a == "amp":
            cmd = f"GEN:AMP:{int(js_round(_num_in(req.get('value'), 0.1, 3.3, 'amp (V)') * 10))}"
        elif a == "duty":
            cmd = f"GEN:DUTY:{int(js_round(_num_in(req.get('value'), 1, 99, 'duty (%)')))}"
        elif a == "sweep":
            v = req.get("values")
            if not isinstance(v, (tuple, list)) or len(v) != 4:
                raise Refusal("range", "sweep needs [mode, ms, start Hz, stop Hz]")
            cmd = (f"GEN:SWEEP:{_int_in(v[0], 0, 2, 'sweep mode')},"
                   f"{_int_in(v[1], 1, 9999, 'sweep ms')},"
                   f"{_int_in(v[2], 1, 2000000, 'start Hz')},"
                   f"{_int_in(v[3], 1, 2000000, 'stop Hz')}")
        elif a == "fm":
            v = req.get("values")
            if not isinstance(v, (tuple, list)) or len(v) != 3:
                raise Refusal("range", "FM needs [mode, wave, Hz]")
            cmd = (f"GEN:FM:{_int_in(v[0], 0, 1, 'fm mode')},"
                   f"{_int_in(v[1], 0, 2, 'fm wave')},"
                   f"{_int_in(v[2], 1, 10, 'fm Hz')}")
        elif a == "offset":
            raise Refusal("unsupported", "the OpenScope firmware has no generator offset command")
        else:
            raise Refusal("bad_request", "gen [state|run|stop|wave W|freq HZ|amp V|duty PCT|"
                                         "sweep MODE MS START STOP|fm MODE WAVE HZ]")
        if cmd:
            await self._send(cmd)
            await asyncio.sleep(0.15)
        if a == "duty":
            duty = await self._query_state("GEN:DUTY:?", "$DUTY,")
            if not duty or self.t["duty"] != int(cmd.split(":")[-1]):
                raise Refusal("no_confirm", "generator duty was not confirmed", {"sent": cmd, "readback": False})
        line = await self._query_state("GEN:?", "$GEN,")
        if not line or not self.t["gen"]:
            raise Refusal("no_confirm", "no valid $GEN reply within 2 s", {"sent": cmd, "readback": False})
        return {"sent": cmd, "gen": self.t["gen"], "readback": True}


def _write_text(p, data):
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(data)


def _to_number(v):
    if isinstance(v, bool) or v is None:
        return None
    try:
        x = float(v)
    except (ValueError, TypeError, OverflowError):
        return None
    return x if math.isfinite(x) else None


def _num_in(v, lo, hi, what):
    x = _to_number(v)
    if x is None or x < lo or x > hi:
        raise Refusal("range", f"{what} must be in [{_fmt(lo)}, {_fmt(hi)}]")
    return x


def _int_in(v, lo, hi, name):
    x = _to_number(v)
    if x is None or not x.is_integer() or x < lo or x > hi:
        raise Refusal("range", f"{name} must be an integer in [{lo}, {hi}]")
    return int(x)


def _fmt(x):
    return str(int(x)) if float(x).is_integer() else str(x)
