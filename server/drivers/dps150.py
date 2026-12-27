"""Direct driver for the FNIRSI DPS-150 programmable power supply (USB CDC-ACM, binary frames).

Written clean-room from docs/PROTOCOLS.md (DPS-150 section) and Bench Journal's interface contract only.
It replaces the "DPS-150 Control (CLI)" app's socket bridge (instruments.DPS) one-for-one, so every reply
has the same shape whichever backend the server uses:

    drv = DPS150Direct(panel_free=True, on_event=callback)
    await drv.connect()             # or connect("/dev/cu.usbmodemXXXX"); /dev/ttys* ptys for tests only
    await drv.call({"cmd": "status"})
    await drv.release()             # closes session and port; the output is left as it is

Safety rules built in:
  - the port is chosen by USB VID:PID 2E3C:5740 without opening anything; only /dev/cu.* names
  - a port another process holds (lsof on /dev/cu.X and /dev/tty.X) is never opened; ours is opened
    exclusively (flock via pyserial exclusive=True, plus TIOCEXCL)
  - setpoint guards: V > 20 V and I > 5.1 A are always refused (there is no override), and nothing outside the
    supply's own 0-30 V / 0-5.1 A range
  - `on` re-reads the device's OWN setpoints from a fresh dump and applies the same guards, and refuses
    while the device reports a protection
  - `off` is always allowed while connected and never waits behind another command
  - every write is confirmed by fresh full dumps (GET FF) until the device reports the value
  - panel-free (default): the protocol session is opened only around each exchange, so the supply's own
    knob and buttons work between exchanges

Blocking serial I/O runs in a reader thread and in worker threads; the event loop is never blocked.
"""
from __future__ import annotations

import asyncio
import inspect
import math
import os
import re
import struct
import subprocess
import threading
import time
from contextlib import asynccontextmanager

from guards import check_device, check_on_readback, check_preset, check_protect, check_setpoints

USB_VID = 0x2E3C
USB_PID = 0x5740
USB_ID = "2E3C:5740"
BAUD = 115200
BAUD_INDEX = 5            # 1-based index into [9600, 19200, 38400, 57600, 115200]
FRAME_GAP_S = 0.05        # pause between frames we send
DUMP_LEN = 139

HDR_HOST = 0xF1
HDR_DEV = 0xF0
CMD_GET = 0xA1
CMD_SET = 0xB1
CMD_BAUD = 0xB0
CMD_SESSION = 0xC1

R_VIN, R_VSET, R_ISET, R_OUT, R_TEMP = 0xC0, 0xC1, 0xC2, 0xC3, 0xC4
R_PRESET0 = 0xC5          # C5..D0: V1, I1, V2, I2 ... V6, I6
R_PROT = {"ovp": 0xD1, "ocp": 0xD2, "opp": 0xD3, "otp": 0xD4, "lvp": 0xD5}
R_BRIGHT, R_VOLUME, R_METER = 0xD6, 0xD7, 0xD8
R_AH, R_WH = 0xD9, 0xDA
R_OUTPUT, R_PROTSTATE, R_MODE = 0xDB, 0xDC, 0xDD
R_MODEL, R_HW, R_FW = 0xDE, 0xDF, 0xE0
R_VMAX, R_IMAX = 0xE2, 0xE3
R_DUMP = 0xFF

PROTECTION_NAMES = ("OK", "OVP", "OCP", "OPP", "OTP", "LVP", "REP")

CONFIRM_EVERY_S = 0.5
CONFIRM_TIMEOUT_S = 4.0
STATUS_WAIT_S = 0.6       # one GET FF, then one retry
INFO_WAIT_S = 1.0
EXPECT_OUTPUT_S = 5.0     # an output change within this time of our own on/off is ours, not an event

CMDS = {"ping", "status", "set", "on", "off", "ovp", "ocp", "protect", "preset_save", "metering",
        "brightness", "volume"}

_PTY_RE = re.compile(r"^/dev/ttys\d+$")


class Refusal(Exception):
    def __init__(self, code, message, extra=None):
        super().__init__(message)
        self.code = code
        self.extra = extra or {}


# ---------------------------------------------------------------- frames (pure)

def checksum(reg: int, data: bytes) -> int:
    """CHK = (REG + LEN + sum(DATA)) mod 256; header and command are not part of the sum."""
    return (reg + len(data) + sum(data)) & 0xFF


def build_frame(cmd: int, reg: int, data: bytes, hdr: int = HDR_HOST) -> bytes:
    data = bytes(data)
    return bytes([hdr, cmd, reg, len(data)]) + data + bytes([checksum(reg, data)])


def get_frame(reg: int) -> bytes:
    return build_frame(CMD_GET, reg, b"\x00")


def set_f32_frame(reg: int, value: float) -> bytes:
    return build_frame(CMD_SET, reg, struct.pack("<f", float(value)))


def set_u8_frame(reg: int, value: int) -> bytes:
    return build_frame(CMD_SET, reg, bytes([int(value) & 0xFF]))


SESSION_OPEN = build_frame(CMD_SESSION, 0x00, b"\x01")     # F1 C1 00 01 01 02
SESSION_CLOSE = build_frame(CMD_SESSION, 0x00, b"\x00")    # F1 C1 00 01 00 01
BAUD_115200 = build_frame(CMD_BAUD, 0x00, bytes([BAUD_INDEX]))  # F1 B0 00 01 05 06


class FrameParser:
    """Byte stream → (cmd, reg, data) frames with the given header. Resyncs on garbage or a bad checksum."""

    def __init__(self, hdr=HDR_DEV):
        self.hdr = hdr
        self.buf = bytearray()
        self.bad = 0

    def feed(self, chunk: bytes):
        self.buf += chunk
        out = []
        b = self.buf
        while True:
            i = b.find(bytes([self.hdr]))
            if i < 0:
                b.clear()
                break
            if i:
                del b[:i]
            if len(b) < 5:
                break
            n = b[3]
            total = 5 + n
            if len(b) < total:
                break
            reg, data, chk = b[2], bytes(b[4:4 + n]), b[4 + n]
            if checksum(reg, data) != chk:
                self.bad += 1
                del b[:1]
                continue
            out.append((b[1], reg, data))
            del b[:total]
        return out


def _f32(data, off):
    return struct.unpack_from("<f", data, off)[0]


def r4(x):
    if x is None:
        return None
    x = float(x)
    if not math.isfinite(x):
        return None
    return round(x, 4)


def protection_name(code):
    return PROTECTION_NAMES[code] if 0 <= code < len(PROTECTION_NAMES) else f"P{code}"


def parse_dump(data: bytes) -> dict:
    """The 139-byte full state dump (GET FF), offsets as in docs/PROTOCOLS.md."""
    if len(data) != DUMP_LEN:
        raise ValueError(f"dump is {len(data)} bytes, expected {DUMP_LEN}")
    if data[107] not in (0, 1):
        raise ValueError("invalid output state in DPS-150 dump")
    presets = []
    for n in range(6):
        presets.append({"n": n + 1, "v": r4(_f32(data, 28 + 8 * n)), "i": r4(_f32(data, 32 + 8 * n))})
    return {
        "vin": r4(_f32(data, 0)), "vset": r4(_f32(data, 4)), "iset": r4(_f32(data, 8)),
        # Check the original values before rounding them for the public reply.
        "_vset": _f32(data, 4), "_iset": _f32(data, 8),
        "vout": r4(_f32(data, 12)), "iout": r4(_f32(data, 16)), "pout": r4(_f32(data, 20)),
        "temp": r4(_f32(data, 24)), "presets": presets,
        "ovp": r4(_f32(data, 76)), "ocp": r4(_f32(data, 80)), "opp": r4(_f32(data, 84)),
        "otp": r4(_f32(data, 88)), "lvp": r4(_f32(data, 92)),
        "brightness": data[96], "volume": data[97], "metering": data[98] == 1,
        "ah": r4(_f32(data, 99)), "wh": r4(_f32(data, 103)),
        "output_on": data[107] == 1, "protection_code": data[108], "mode_code": data[109],
        "vmax": r4(_f32(data, 111)), "imax": r4(_f32(data, 115)),
        "limits": {k: r4(_f32(data, 119 + 4 * j)) for j, k in enumerate(("ovp", "ocp", "opp", "otp", "lvp"))},
    }



# ---------------------------------------------------------------- port selection (never opens a port)

def _usb_id(vid, pid):
    def to_int(x):
        if isinstance(x, bool) or x is None:
            raise ValueError
        return x if isinstance(x, int) else int(str(x).strip(), 0)
    try:
        return f"{to_int(vid):04X}:{to_int(pid):04X}"
    except (TypeError, ValueError):
        return None


def pick_dps150_port(ports):
    """Pure. ports = [(device, vid, pid), ...]. Only VID:PID 2E3C:5740 and only /dev/cu.* names count.

    → ("one", path) | ("none", None) | ("ambiguous", [paths])"""
    found = sorted({str(d) for d, vid, pid in (ports or [])
                    if _usb_id(vid, pid) == USB_ID and str(d).startswith("/dev/cu.")})
    if not found:
        return ("none", None)
    if len(found) > 1:
        return ("ambiguous", found)
    return ("one", found[0])


def parse_ioreg(text):
    """[(IOCalloutDevice, vid, pid)] from `ioreg -l -w0` output (the USB device above each serial node)."""
    out = []
    stack = []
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
            vid = pid = None
            for _, v, p in reversed(stack):
                if v is not None and p is not None:
                    vid, pid = v, p
                    break
            out.append((mc.group(1), vid, pid))
    return out


def list_serial_ports():
    """[(device, vid, pid)] from pyserial's list_ports (IOKit, opens nothing); ioreg as fallback. Blocking."""
    ports = []
    try:
        from serial.tools import list_ports
        for p in list_ports.comports():
            ports.append((p.device, p.vid, p.pid))
    except Exception:  # noqa: BLE001
        ports = []
    if not any(vid for _, vid, _ in ports):
        try:
            txt = subprocess.run(["/usr/sbin/ioreg", "-l", "-w0", "-r", "-c", "IOUSBHostDevice"],
                                 capture_output=True, text=True, timeout=5).stdout
            extra = parse_ioreg(txt)
            seen = {d for d, _, _ in extra}
            ports = [p for p in ports if p[0] not in seen] + extra
        except Exception:  # noqa: BLE001
            pass
    return ports


def _port_twins(port):
    return sorted({port, port.replace("/dev/cu.", "/dev/tty."), port.replace("/dev/tty.", "/dev/cu.")})


def port_holders(port):
    """PIDs (ints) of other processes holding the port or its cu./tty. twin (lsof -t). Blocking."""
    paths = [p for p in _port_twins(port) if os.path.exists(p)]
    if not paths:
        return []
    try:
        r = subprocess.run(["/usr/sbin/lsof", "-t", *paths], capture_output=True, text=True, timeout=4)
    except Exception:  # noqa: BLE001
        return [-1]
    if r.returncode not in (0, 1):
        return [-1]
    me = os.getpid()
    out = set()
    for x in r.stdout.split():
        if x.isdigit() and int(x) != me:
            out.add(int(x))
    return sorted(out)


def process_name(pid):
    if pid is None or pid < 0:
        return "unknown process"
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

class DPS150Direct:
    def __init__(self, panel_free: bool = True, on_event=None):
        self.panel_free = bool(panel_free)
        self.on_event = on_event
        self._ser = None
        self._port = None
        self._usb_id = None
        self._emulator = False
        self._ident = {"model": None, "hw": None, "fw": None}
        self._reader = None
        self._stop = threading.Event()
        self._wlock = threading.Lock()
        self._last_write = 0.0
        self._loop = None
        self._queue = None        # asyncio.Lock: commands one at a time (off bypasses it)
        self._off_epoch = 0       # a later OFF cancels even an ON still waiting for the queue
        self._off_pending = 0
        self._off_idle = None
        self._get_lock = None
        self._conn_lock = None
        self._sess_lock = None
        self._sess_users = 0
        self._sess_open = False
        self._persist = False     # panel_free False: one session user held for the whole connection
        self._pending_get = None  # (register, send time, future), one outstanding request
        self._last_output = None
        self._last_prot = None
        self._expect_out = None   # (bool, deadline) after our own on/off
        self.live = {}            # latest pushed telemetry (not used for status, which is always a fresh dump)

    # ---- public
    def info(self) -> dict:
        return {"mode": "direct", "connected": self._connected(), "port": self._port,
                "panel_free": self.panel_free, "usb_id": self._usb_id, "emulator": self._emulator}

    async def connect(self, port: str | None = None) -> dict:
        self._bind_loop()
        async with self._conn_lock, self._queue:
            if self._connected():
                if port is not None and port != self._port:
                    return self._err("connect", "busy", f"already connected to {self._port}; release it first")
                try:
                    async with self._session():
                        st = await self._status()
                except Refusal as e:
                    return self._err("connect", e.code, str(e), e.extra)
                return {"ok": True, "cmd": "connect", "status": st}

            await self._off_idle.wait()
            if port is None:
                kind, val = pick_dps150_port(await asyncio.to_thread(list_serial_ports))
                if kind == "none":
                    return self._err("connect", "no_device",
                                     f"no DPS-150 (USB {USB_ID}) serial port found; is its micro-USB data port "
                                     "plugged in?")
                if kind == "ambiguous":
                    return self._err("connect", "ambiguous",
                                     f"{len(val)} DPS-150 serial ports found ({', '.join(val)}); pass the port "
                                     "explicitly", {"candidates": val})
                p, usb_id, emulator = val, USB_ID, False
            elif _PTY_RE.match(str(port)):
                p, usb_id, emulator = str(port), None, True
            else:
                p = str(port)
                if not p.startswith("/dev/cu."):
                    return self._err("connect", "not_dps150", f"{p} is not a /dev/cu.* port")
                listed = {d: _usb_id(v, i) for d, v, i in await asyncio.to_thread(list_serial_ports)}
                if listed.get(p) != USB_ID:
                    what = f"USB {listed[p]}" if listed.get(p) else "not a listed USB serial port"
                    return self._err("connect", "not_dps150", f"{p} is {what}, not the DPS-150 ({USB_ID})")
                usb_id, emulator = USB_ID, False

            holders = await asyncio.to_thread(port_holders, p)
            if holders:
                pid = holders[0]
                name = await asyncio.to_thread(process_name, pid)
                return self._err("connect", "held",
                                 f"held by {name} (pid {pid if pid >= 0 else '?'}); close it or press Retry",
                                 {"port": p, "held_by": {"pid": pid if pid >= 0 else None, "name": name}})
            try:
                ser = await asyncio.to_thread(self._open, p)
            except Exception as e:  # noqa: BLE001
                return self._err("connect", "open_failed", f"cannot open {p}: {e}", {"port": p})

            self._ser, self._port, self._usb_id, self._emulator = ser, p, usb_id, emulator
            self.live.clear()
            self._stop.clear()
            self._sess_users, self._sess_open, self._persist = 0, False, False
            self._last_output = self._last_prot = self._expect_out = None
            self._ident = {"model": None, "hw": None, "fw": None}
            self._reader = threading.Thread(target=self._read_loop, args=(ser,), name="dps150-reader", daemon=True)
            self._reader.start()
            try:
                async with self._session():
                    await self._write(BAUD_115200)
                    for reg, key in ((R_MODEL, "model"), (R_HW, "hw"), (R_FW, "fw")):
                        data = await self._get(reg, INFO_WAIT_S)
                        if data is None:
                            if key == "model":
                                raise Refusal("timeout", f"no reply from the DPS-150 on {p} "
                                                         "(is it switched on, and is this its data port?)")
                            continue
                        self._ident[key] = data.split(b"\x00")[0].decode("ascii", "replace").strip()
                    st = await self._status()
                if not self.panel_free:
                    self._persist = True
                    await self._sess_enter()
            except asyncio.CancelledError:
                await asyncio.to_thread(self._close)
                raise
            except Refusal as e:
                await asyncio.to_thread(self._close)
                return self._err("connect", e.code, str(e), e.extra)
            except Exception as e:  # noqa: BLE001
                await asyncio.to_thread(self._close)
                return self._err("connect", "failed", f"{type(e).__name__}: {e}")
            self._emit({"type": "connected", "port": p})
            return {"ok": True, "cmd": "connect", "status": st}

    async def release(self) -> dict:
        self._bind_loop()
        async with self._conn_lock, self._queue:
            await self._off_idle.wait()
            self._off_epoch += 1
            port = self._port
            if self._connected() and self._sess_open:
                try:
                    await self._write(SESSION_CLOSE)
                except Exception:  # noqa: BLE001
                    pass
            await asyncio.to_thread(self._close)
            return {"ok": True, "cmd": "release", "released": port}

    async def set_panel_free(self, on: bool) -> dict:
        self._bind_loop()
        on = bool(on)
        self.panel_free = on
        if self._connected():
            try:
                if not on and not self._persist:
                    self._persist = True
                    await self._sess_enter()
                elif on and self._persist:
                    self._persist = False
                    await self._sess_exit()
            except Refusal:
                pass
        return {"ok": True, "panel_free": on}

    async def call(self, req: dict) -> dict:
        self._bind_loop()
        if not isinstance(req, dict):
            return self._err(None, "bad_request", "expected one JSON object")
        req = req.copy()  # never use mutable caller data after the precheck
        cmd = str(req.get("cmd") or "")
        if cmd not in CMDS:
            return self._err(cmd, "bad_request", f"unknown command {cmd!r}")
        try:
            if cmd == "ping":
                r = {"app": "bench-journal", "driver": "dps150-direct", **self.info()}
            elif cmd == "off":
                self._require_connected()
                self._off_epoch += 1
                self._off_pending += 1
                self._off_idle.clear()
                try:
                    r = await self._off()        # never queued behind another command
                finally:
                    self._off_pending -= 1
                    if not self._off_pending:
                        self._off_idle.set()
            else:
                self._precheck(cmd, req)         # refuse bad arguments before touching the device
                self._require_connected()
                ser, epoch = self._ser, self._off_epoch
                if cmd == "on" and self._off_pending:
                    raise Refusal("superseded", "OFF is in progress")
                async with self._queue:
                    self._require_connected()
                    if self._ser is not ser:
                        raise Refusal("not_connected", "the DPS-150 connection changed")
                    r = await self._run(cmd, req, epoch)
            return {"ok": True, "cmd": cmd, **r}
        except Refusal as e:
            return self._err(cmd, e.code, str(e), e.extra)
        except Exception as e:  # noqa: BLE001
            return self._err(cmd, "failed", f"{type(e).__name__}: {e}")

    # ---- commands
    def _precheck(self, cmd, req):
        g = None
        if cmd == "set":
            v, i = req.get("v"), req.get("i")
            if v is None and i is None:
                raise Refusal("bad_request", "set needs v and/or i")
            g = check_setpoints(v, i)
        elif cmd in ("ovp", "ocp"):
            g = check_protect(cmd, req.get("value"))
        elif cmd == "protect":
            g = check_protect(req.get("which"), req.get("value"))
        elif cmd == "preset_save":
            g = check_preset(req.get("n"), req.get("v"), req.get("i"))
        elif cmd == "metering":
            if not isinstance(req.get("on"), bool):
                raise Refusal("bad_request", "metering needs on = true|false")
        elif cmd in ("brightness", "volume"):
            g = check_device(cmd, req.get("value"))
        if g:
            raise Refusal(*g)

    async def _run(self, cmd, req, epoch):
        if cmd == "status":
            async with self._session():
                return {"status": await self._status()}

        if cmd == "set":
            v, i = req.get("v"), req.get("i")
            async with self._session():
                if v is not None:
                    await self._write(set_f32_frame(R_VSET, float(v)))
                if i is not None:
                    await self._write(set_f32_frame(R_ISET, float(i)))
                checks = []
                if v is not None:
                    checks.append(("V setpoint", float(v), "vset", "V"))
                if i is not None:
                    checks.append(("I setpoint", float(i), "iset", "A"))
                d = await self._confirm(checks)
            return {"vset": d["vset"], "iset": d["iset"], "output": "RUN" if d["output_on"] else "STOP"}

        if cmd == "on":
            return await self._on(req, epoch)

        if cmd in ("ovp", "ocp", "protect"):
            which = cmd if cmd in ("ovp", "ocp") else str(req.get("which")).lower()
            value = float(req.get("value"))
            async with self._session():
                await self._write(set_f32_frame(R_PROT[which], value))
                d = await self._confirm([(which.upper(), value, which, None)])
            if cmd == "protect":
                return {"protections": {k: d[k] for k in ("ovp", "ocp", "opp", "otp", "lvp")}}
            return {"ovp": d["ovp"], "ocp": d["ocp"]}

        if cmd == "preset_save":
            n, v, i = int(float(req["n"])), float(req["v"]), float(req["i"])
            reg = R_PRESET0 + 2 * (n - 1)
            async with self._session():
                await self._write(set_f32_frame(reg, v))
                await self._write(set_f32_frame(reg + 1, i))
                d = await self._confirm([(f"M{n} V", v, lambda d: d["presets"][n - 1]["v"], "V"),
                                         (f"M{n} I", i, lambda d: d["presets"][n - 1]["i"], "A")])
            return {"presets": d["presets"]}

        if cmd == "metering":
            on = bool(req["on"])
            async with self._session():
                await self._write(set_u8_frame(R_METER, 1 if on else 0))
                d = await self._confirm([("metering", on, "metering", None)])
            return {"metering": d["metering"], "ah": d["ah"], "wh": d["wh"]}

        if cmd in ("brightness", "volume"):
            val = int(float(req["value"]))
            async with self._session():
                await self._write(set_u8_frame(R_BRIGHT if cmd == "brightness" else R_VOLUME, val))
                d = await self._confirm([(cmd, val, cmd, None)])
            return {"brightness": d["brightness"], "volume": d["volume"]}

        raise Refusal("bad_request", f"unknown command {cmd!r}")

    def _check_on_pending(self, epoch, deadline=None):
        if epoch != self._off_epoch:
            raise Refusal("superseded", "ON cancelled by OFF or release")
        if deadline is not None and (not math.isfinite(deadline) or time.monotonic() >= deadline):
            raise Refusal("no_confirmation", "ON confirmation expired")

    @staticmethod
    def _check_on_dump(d):
        g = check_on_readback({"vset": d["_vset"], "iset": d["_iset"],
                               "protection": protection_name(d["protection_code"])})
        if g:
            raise Refusal(*g)

    async def _on(self, req, epoch):
        deadline = req.get("expected_until")
        self._check_on_pending(epoch, deadline)
        async with self._session():
            before = await self._fresh_dump()
            self._check_on_dump(before)
            # The panel is locked by this session until the final read-back.
            # A prior server status check alone leaves a gap for knob changes.
            if any(req[k] != value for k, value in (("expected_vset", before["vset"]),
                                                     ("expected_iset", before["iset"]),
                                                     ("expected_port", self._port)) if k in req):
                raise Refusal("changed", "setpoints or port changed since ON was confirmed")
            self._check_on_pending(epoch, deadline)
            self._expect_out = (True, time.monotonic() + EXPECT_OUTPUT_S)
            try:
                # Repeat the check under the writer lock after the inter-frame delay.
                await self._write(set_u8_frame(R_OUTPUT, 1), lambda: self._check_on_pending(epoch, deadline))
                d = await self._confirm([("output", True, "output_on", None)], on_epoch=epoch)
                if (d["_vset"], d["_iset"]) != (before["_vset"], before["_iset"]):
                    raise Refusal("readback_differs", "setpoints changed during ON")
            except (Refusal, asyncio.CancelledError) as err:
                # A lost reply does not mean the output stayed off. Try to de-energize
                # it even if the caller timed out, and report an unconfirmed OFF.
                if epoch == self._off_epoch and not (isinstance(err, Refusal) and err.code == "no_confirmation"):
                    try:
                        await self._off()
                    except Refusal as off:
                        if isinstance(err, Refusal):
                            raise Refusal(err.code, f"{err}; OFF could not be confirmed: {off}",
                                          {"off": False, "output": "unknown"}) from err
                    else:
                        if isinstance(err, Refusal):
                            err.extra.update(off=True, output="STOP")
                raise
        self._check_on_pending(epoch)
        return {"vset": d["vset"], "iset": d["iset"], "output": "RUN",
                "readback": "fresh device dump, same request"}

    async def _off(self):
        async with self._session():
            self._expect_out = (False, time.monotonic() + EXPECT_OUTPUT_S)
            await self._write(set_u8_frame(R_OUTPUT, 0))
            d = await self._confirm([("output", False, "output_on", None)])
        return {"vset": d["vset"], "iset": d["iset"], "output": "STOP"}

    # ---- reading the device
    async def _get(self, reg, timeout):
        # Replies carry no request ID. Allow only one outstanding GET, including
        # OFF confirmation, so a previous status reply cannot confirm a new write.
        async with self._get_lock:
            fut = self._loop.create_future()

            def arm():
                # Run under the writer lock after the mandatory frame gap.
                self._pending_get = (reg, time.monotonic(), fut)

            try:
                await self._write(get_frame(reg), arm)
                return await asyncio.wait_for(fut, timeout)
            except asyncio.TimeoutError:
                return None
            finally:
                self._pending_get = None
                if not fut.done():
                    fut.cancel()

    async def _fresh_dump(self, tries=2, wait=STATUS_WAIT_S):
        """GET FF and use the first dump received after the request."""
        for _ in range(tries):
            data = await self._get(R_DUMP, wait)
            if data is not None:
                return parse_dump(data)
        raise Refusal("timeout", f"no state dump from the DPS-150 within {tries * wait:.1f} s")

    async def _status(self):
        d = await self._fresh_dump()
        return self._status_from(d)

    def _status_from(self, d):
        return {
            "vin": d["vin"], "vset": d["vset"], "iset": d["iset"], "vout": d["vout"], "iout": d["iout"],
            "pout": d["pout"], "mode": "CV" if d["mode_code"] == 1 else "CC",
            "output": "RUN" if d["output_on"] else "STOP", "protection": protection_name(d["protection_code"]),
            "temp": d["temp"], "vmax": d["vmax"], "imax": d["imax"],
            "ovp": d["ovp"], "ocp": d["ocp"], "opp": d["opp"], "otp": d["otp"], "lvp": d["lvp"],
            "presets": d["presets"], "metering": d["metering"], "ah": d["ah"], "wh": d["wh"],
            "brightness": d["brightness"], "volume": d["volume"],
            "model": self._ident["model"], "fw": self._ident["fw"], "port": self._port,
            "emulator": self._emulator, "connected": True, "usb_id": self._usb_id,
            "is_dps150_usb_id": (self._usb_id == USB_ID) if self._usb_id else None, "charging": False,
        }

    async def _confirm(self, checks, on_epoch=None):
        """Re-request the dump every 0.5 s until every check holds (4 s timeout).
        checks: [(label, expected, key-or-getter, unit)]"""
        start = time.monotonic()
        last = None
        while True:
            t0 = time.monotonic()
            remaining = CONFIRM_TIMEOUT_S - (t0 - start)
            if remaining <= 0:
                break
            data = await self._get(R_DUMP, min(CONFIRM_EVERY_S, remaining))
            if on_epoch is not None:
                self._check_on_pending(on_epoch)
            if data is not None:
                last = parse_dump(data)
                if on_epoch is not None:
                    self._check_on_dump(last)
                if all(_matches(_val(last, key), exp) for _, exp, key, _ in checks):
                    return last
            pause = CONFIRM_EVERY_S - (time.monotonic() - t0)
            if pause > 0 and time.monotonic() - start + pause < CONFIRM_TIMEOUT_S:
                await asyncio.sleep(pause)
            elif pause > 0:
                break
        if last is None:
            raise Refusal("timeout", f"no state dump from the DPS-150 within {CONFIRM_TIMEOUT_S:g} s")
        bad = [f"{label}: wrote {_fmt(exp, unit)}, device reports {_fmt(_val(last, key), unit)}"
               for label, exp, key, unit in checks if not _matches(_val(last, key), exp)]
        raise Refusal("readback_mismatch", "not confirmed after %g s: %s" % (CONFIRM_TIMEOUT_S, "; ".join(bad)),
                      {"read": {"vset": last["vset"], "iset": last["iset"],
                                "output": "RUN" if last["output_on"] else "STOP"}})

    # ---- sessions
    @asynccontextmanager
    async def _session(self):
        await self._sess_enter()
        try:
            yield
        finally:
            await self._sess_exit()

    async def _sess_enter(self):
        async with self._sess_lock:
            if not self._sess_open:
                try:
                    await self._write(SESSION_OPEN)
                except asyncio.CancelledError:
                    if self._connected():
                        await self._write(SESSION_CLOSE)
                    raise
                self._sess_open = True
            self._sess_users += 1

    async def _sess_exit(self):
        async with self._sess_lock:
            self._sess_users = max(0, self._sess_users - 1)
            if self._sess_users == 0 and self._sess_open and self._connected():
                self._sess_open = False
                await self._write(SESSION_CLOSE)
            elif not self._connected():
                self._sess_open = False

    # ---- serial (blocking parts run in threads)
    def _open(self, port):
        import fcntl
        import termios
        import serial
        ser = serial.Serial()
        ser.port = port
        ser.baudrate = BAUD
        ser.bytesize = serial.EIGHTBITS
        ser.parity = serial.PARITY_NONE
        ser.stopbits = serial.STOPBITS_ONE
        ser.xonxoff = False
        ser.rtscts = False
        ser.timeout = 0.1
        ser.write_timeout = 2
        ser.exclusive = True       # flock(LOCK_EX | LOCK_NB)
        ser.open()
        try:
            fcntl.ioctl(ser.fd, termios.TIOCEXCL)   # real ttys: further opens fail with EBUSY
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
        self._sess_open = False
        self._sess_users = 0
        self._persist = False

    def _connected(self):
        s = self._ser
        return bool(s is not None and s.is_open and not self._stop.is_set())

    def _require_connected(self):
        if not self._connected():
            raise Refusal("not_connected", "DPS-150 not connected (direct driver); connect it first")

    def _write_blocking(self, frame, before_write=None):
        with self._wlock:
            ser = self._ser
            if ser is None or not ser.is_open or self._stop.is_set():
                raise Refusal("not_connected", "DPS-150 port is closed")
            gap = FRAME_GAP_S - (time.monotonic() - self._last_write)
            if gap > 0:
                time.sleep(gap)
            if before_write:
                before_write()
            try:
                ser.write(frame)
                ser.flush()
            except Exception as e:  # noqa: BLE001
                self._lost(ser, e)
                raise Refusal("not_connected", f"write failed: {type(e).__name__}: {e}")
            finally:
                self._last_write = time.monotonic()

    async def _write(self, frame, before_write=None):
        # Cancelling a to_thread await does not stop a running worker. Finish its
        # write before unlocking the session or sending a compensating OFF.
        task = asyncio.create_task(asyncio.to_thread(self._write_blocking, frame, before_write))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    def _read_loop(self, ser):
        parser = FrameParser(HDR_DEV)
        while not self._stop.is_set():
            try:
                data = ser.read(ser.in_waiting or 1)
            except Exception as e:  # noqa: BLE001  (unplugged, closed)
                self._lost(ser, e)
                return
            if not data:
                continue
            received_at = time.monotonic()
            for cmd, reg, payload in parser.feed(data):
                if cmd == CMD_GET:
                    self._call_loop(self._on_frame, reg, payload, received_at)

    def _lost(self, ser, err):
        if self._stop.is_set() or self._ser is not ser:
            return
        self._stop.set()
        try:
            ser.close()
        except Exception:  # noqa: BLE001
            pass
        port = self._port
        self._call_loop(self._emit, {"type": "lost", "port": port,
                                     "message": f"DPS-150 I/O error on {port}: {type(err).__name__}: {err}"})

    # ---- frames on the loop
    def _on_frame(self, reg, data, received_at):
        try:
            if reg == R_DUMP:
                d = parse_dump(data)
                self._observe(protection=d["protection_code"], output=d["output_on"], d=d)
            elif reg == R_OUTPUT and len(data) >= 1:
                self._observe(output=data[0] == 1)
            elif reg == R_PROTSTATE and len(data) >= 1:
                self._observe(protection=data[0])
            elif reg == R_MODE and len(data) >= 1:
                self.live["mode"] = "CV" if data[0] == 1 else "CC"
            elif reg == R_OUT and len(data) >= 12:
                self.live.update(vout=r4(_f32(data, 0)), iout=r4(_f32(data, 4)), pout=r4(_f32(data, 8)),
                                 at=time.time())
            elif reg in (R_VIN, R_TEMP, R_VMAX, R_IMAX, R_AH, R_WH) and len(data) >= 4:
                key = {R_VIN: "vin", R_TEMP: "temp", R_VMAX: "vmax", R_IMAX: "imax", R_AH: "ah", R_WH: "wh"}[reg]
                self.live[key] = r4(_f32(data, 0))
        except (ValueError, struct.error):
            return  # a malformed dump must never be used as an OFF confirmation
        pending = self._pending_get
        if pending is not None:
            expected_reg, sent_at, fut = pending
            if reg == expected_reg and received_at >= sent_at and not fut.done():
                fut.set_result(bytes(data))

    def _observe(self, protection=None, output=None, d=None):
        if protection is not None:
            prev = self._last_prot
            self._last_prot = protection
            if prev is not None and protection != prev and protection != 0:
                name = protection_name(protection)
                ev = {"type": "protection", "value": name,
                      "message": f"DPS-150 reports protection {name}"}
                if d:
                    ev.update(vout=d["vout"], iout=d["iout"], vset=d["vset"], iset=d["iset"],
                              output="RUN" if d["output_on"] else "STOP")
                self._emit(ev)
        if output is not None:
            prev = self._last_output
            self._last_output = output
            if prev is not None and output != prev:
                exp = self._expect_out
                ours = exp is not None and exp[0] == output and time.monotonic() < exp[1]
                if ours:
                    self._expect_out = None
                else:
                    self._emit({"type": "output", "value": "RUN" if output else "STOP",
                                "message": "output switched " + ("on" if output else "off") +
                                           " without Bench Journal asking"})

    def _call_loop(self, fn, *args):
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(fn, *args)
        except RuntimeError:
            pass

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

    def _bind_loop(self):
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop
            self._queue = asyncio.Lock()
            self._off_idle = asyncio.Event()
            self._off_idle.set()
            self._get_lock = asyncio.Lock()
            self._conn_lock = asyncio.Lock()
            self._sess_lock = asyncio.Lock()
            self._pending_get = None

    @staticmethod
    def _err(cmd, code, message, extra=None):
        r = {"ok": False, "cmd": cmd, "error": code, "message": message}
        if extra:
            r.update(extra)
        return r


def _val(d, key):
    return key(d) if callable(key) else d.get(key)


def _matches(got, exp):
    if isinstance(exp, bool):
        return got is exp or got == exp
    if got is None:
        return False
    return abs(float(got) - float(exp)) <= 5e-4 + 1e-6 * abs(float(exp))


def _fmt(x, unit):
    if isinstance(x, bool) or x is None:
        return {True: "on", False: "off", None: "nothing"}[x]
    if unit:
        return f"{float(x):.3f} {unit}"
    return f"{x:g}" if isinstance(x, float) else str(x)
