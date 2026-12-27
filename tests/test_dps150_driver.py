"""Tests for server/drivers/dps150.py (direct DPS-150 driver) against the pty emulator ONLY.

Safety: no test ever opens a real serial port. An autouse guard aborts the run if anything other than a
/dev/ttys* pty is about to be opened (by the driver or by pyserial directly), port listing is stubbed, and
every port given to connect() comes from the emulator.

Run:  .venv/bin/python -m pytest tests/test_dps150_driver.py -q -p no:cacheprovider
"""
import asyncio
import importlib.util
import math
import os
import re
import struct
import subprocess
import sys
import threading
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the serial drivers are macOS-only (/dev/cu.* ports, /dev/ttys* emulator ptys)")
import pytest_asyncio

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "server"))
from drivers import dps150  # noqa: E402
from drivers.dps150 import DPS150Direct  # noqa: E402

_spec = importlib.util.spec_from_file_location("dps150_emu", os.path.join(HERE, "emulators", "dps150_emu.py"))
emu_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(emu_mod)

PTY = re.compile(r"^/dev/ttys\d+$")
STATUS_KEYS = {"vin", "vset", "iset", "vout", "iout", "pout", "mode", "output", "protection", "temp", "vmax",
               "imax", "ovp", "ocp", "opp", "otp", "lvp", "presets", "metering", "ah", "wh", "brightness",
               "volume", "model", "fw", "port", "emulator", "connected", "usb_id", "is_dps150_usb_id", "charging"}


# ---------------------------------------------------------------- safety guards and fixtures

@pytest.fixture(autouse=True)
def _never_a_real_port(monkeypatch):
    import serial
    real_open = DPS150Direct._open
    real_serial_open = serial.Serial.open

    def guarded_open(self, port):
        if not PTY.match(str(port)):
            pytest.exit(f"SAFETY: test tried to open {port}, which is not a pty", returncode=99)
        return real_open(self, port)

    def guarded_serial_open(self):
        if not PTY.match(str(self.port)):
            pytest.exit(f"SAFETY: pyserial asked to open {self.port}, which is not a pty", returncode=99)
        return real_serial_open(self)

    def no_listing():
        raise AssertionError("SAFETY: tests must not enumerate real serial ports")

    monkeypatch.setattr(DPS150Direct, "_open", guarded_open)
    monkeypatch.setattr(serial.Serial, "open", guarded_serial_open)
    monkeypatch.setattr(dps150, "list_serial_ports", no_listing)


_EMU = []                      # the emulator of the running test
_STEP = threading.Lock()


@pytest.fixture(autouse=True)
def _emulator_in_step(monkeypatch):
    """The emulator runs in its own thread, so it takes a frame in a moment after the driver has written it. In these
    tests a driver write returns only once the emulator has acted on those bytes. A test can then read the emulator's
    state right after a driver call, without racing its thread. The driver itself is unchanged."""
    real_write = DPS150Direct._write_blocking

    def write_in_step(self, frame, before_write=None):
        e = _EMU[-1] if _EMU else None
        if e is None or not e.running or getattr(self._ser, "port", None) != e.port:
            return real_write(self, frame, before_write)
        with _STEP:
            before = e.rx_bytes
            real_write(self, frame, before_write)
            end = time.monotonic() + 2.0
            while e.running and e.rx_bytes < before + len(frame) and time.monotonic() < end:
                time.sleep(0.001)

    monkeypatch.setattr(DPS150Direct, "_write_blocking", write_in_step)


@pytest.fixture
def emu(tmp_path):
    log = tmp_path / "dps150_emu.log"
    port, e = emu_mod.start_emulator(log)
    if not PTY.match(port):
        e.stop()
        pytest.exit(f"SAFETY: emulator port {port} is not a /dev/ttys* pty", returncode=99)
    e.port = port
    e.log_path = log
    _EMU.append(e)
    yield e
    _EMU.remove(e)
    e.stop()


async def _connect(emu, panel_free=True):
    events = []
    d = DPS150Direct(panel_free=panel_free, on_event=events.append)
    assert PTY.match(emu.port)
    r = await d.connect(emu.port)
    assert r["ok"], r
    d.events = events
    d.connect_reply = r
    return d


@pytest_asyncio.fixture
async def dev(emu):
    d = await _connect(emu)
    yield d
    await d.release()


@pytest_asyncio.fixture
async def dev_locked(emu):
    d = await _connect(emu, panel_free=False)
    yield d
    await d.release()


async def until(pred, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = pred()
        if v:
            return v
        await asyncio.sleep(0.03)
    return pred()


def sets(emu):
    """(reg, data) of every SET the emulator received."""
    return [(reg, data) for cmd, reg, data in list(emu.rx_frames) if cmd == 0xB1]


# ---------------------------------------------------------------- frames and dump (pure)

def test_frames_match_the_documented_bytes():
    assert dps150.SESSION_OPEN == bytes.fromhex("F1 C1 00 01 01 02")
    assert dps150.SESSION_CLOSE == bytes.fromhex("F1 C1 00 01 00 01")
    assert dps150.BAUD_115200 == bytes.fromhex("F1 B0 00 01 05 06")
    assert dps150.get_frame(0xFF) == bytes([0xF1, 0xA1, 0xFF, 0x01, 0x00, (0xFF + 1) & 0xFF])
    assert dps150.set_u8_frame(0xDB, 0) == bytes.fromhex("F1 B1 DB 01 00 DC")
    f = dps150.set_f32_frame(0xC1, 5.0)
    assert f[:4] == bytes([0xF1, 0xB1, 0xC1, 4]) and f[4:8] == struct.pack("<f", 5.0)
    assert f[8] == (0xC1 + 4 + sum(f[4:8])) & 0xFF


def test_parser_resyncs_and_drops_bad_checksums():
    p = dps150.FrameParser(0xF0)
    good = bytes([0xF0, 0xA1, 0xDB, 1, 1, (0xDB + 1 + 1) & 0xFF])
    bad = bytes([0xF0, 0xA1, 0xDC, 1, 2, 0x00])
    out = p.feed(b"\x00\x13" + bad + good[:3])
    assert out == [] and p.bad == 1
    assert p.feed(good[3:]) == [(0xA1, 0xDB, b"\x01")]


def test_parse_dump_documented_offsets():
    b = bytearray(139)
    pk = lambda off, x: struct.pack_into("<f", b, off, x)  # noqa: E731
    for off, x in ((0, 24.1), (4, 12.0), (8, 1.5), (12, 11.9), (16, 0.25), (20, 2.975), (24, 31.5),
                   (76, 30.0), (80, 5.1), (84, 150.0), (88, 85.0), (92, 6.0), (99, 0.125), (103, 1.5),
                   (111, 23.9), (115, 5.1)):
        pk(off, x)
    for n in range(6):
        pk(28 + 8 * n, n + 1.0)
        pk(32 + 8 * n, (n + 1) / 10)
    for j in range(5):
        pk(119 + 4 * j, 100.0 + j)
    b[96], b[97], b[98], b[107], b[108], b[109], b[110] = 7, 3, 1, 1, 2, 0, 1
    d = dps150.parse_dump(bytes(b))
    assert (d["vin"], d["vset"], d["iset"], d["vout"], d["iout"], d["pout"], d["temp"]) == \
        (24.1, 12.0, 1.5, 11.9, 0.25, 2.975, 31.5)
    assert d["presets"][0] == {"n": 1, "v": 1.0, "i": 0.1} and d["presets"][5] == {"n": 6, "v": 6.0, "i": 0.6}
    assert (d["ovp"], d["ocp"], d["opp"], d["otp"], d["lvp"]) == (30.0, 5.1, 150.0, 85.0, 6.0)
    assert (d["brightness"], d["volume"], d["metering"], d["ah"], d["wh"]) == (7, 3, True, 0.125, 1.5)
    assert d["output_on"] is True and d["protection_code"] == 2 and d["mode_code"] == 0
    assert (d["vmax"], d["imax"]) == (23.9, 5.1)
    assert d["limits"] == {"ovp": 100.0, "ocp": 101.0, "opp": 102.0, "otp": 103.0, "lvp": 104.0}
    with pytest.raises(ValueError):
        dps150.parse_dump(bytes(100))


# ---------------------------------------------------------------- connect / status

@pytest.mark.asyncio
async def test_not_connected_ping_info():
    d = DPS150Direct()
    assert d.info() == {"mode": "direct", "connected": False, "port": None, "panel_free": True,
                        "usb_id": None, "emulator": False}
    for cmd in ("status", "off", "on"):
        r = await d.call({"cmd": cmd})
        assert r["ok"] is False and r["cmd"] == cmd and r["error"] == "not_connected", r
    p = await d.call({"cmd": "ping"})
    assert p == {"ok": True, "cmd": "ping", "app": "bench-journal", "driver": "dps150-direct", **d.info()}
    r = await d.call({"cmd": "raw"})
    assert r["ok"] is False and r["error"] == "bad_request"
    assert (await d.set_panel_free(False)) == {"ok": True, "panel_free": False}
    assert d.info()["panel_free"] is False


@pytest.mark.asyncio
async def test_connect_and_status_shape(dev, emu):
    r = dev.connect_reply
    assert r["ok"] is True and r["cmd"] == "connect" and set(r["status"]) == STATUS_KEYS
    assert dev.info() == {"mode": "direct", "connected": True, "port": emu.port, "panel_free": True,
                          "usb_id": None, "emulator": True}
    first = [(c, reg) for c, reg, _ in emu.rx_frames[:7]]
    assert first == [(0xC1, 0), (0xB0, 0), (0xA1, 0xDE), (0xA1, 0xDF), (0xA1, 0xE0), (0xA1, 0xFF), (0xC1, 0)]
    s = await dev.call({"cmd": "status"})
    assert s["ok"] is True and s["cmd"] == "status"
    st = s["status"]
    assert set(st) == STATUS_KEYS
    assert st["model"] == "DPS-150" and st["fw"] == "V1.2 (pty-emu)"
    assert st["port"] == emu.port and st["emulator"] is True and st["connected"] is True
    assert st["usb_id"] is None and st["is_dps150_usb_id"] is None and st["charging"] is False
    assert (st["vin"], st["vset"], st["iset"]) == (24.0, 5.0, 1.0)
    assert (st["vout"], st["iout"], st["pout"]) == (0.0, 0.0, 0.0)
    assert st["mode"] == "CV" and st["output"] == "STOP" and st["protection"] == "OK"
    assert st["vmax"] == 23.8 and st["imax"] == 5.1 and st["temp"] == 25.0
    assert (st["ovp"], st["ocp"], st["opp"], st["otp"], st["lvp"]) == (31.0, 5.2, 155.0, 80.0, 4.5)
    assert st["presets"][0] == {"n": 1, "v": 3.3, "i": 0.5} and len(st["presets"]) == 6
    assert st["metering"] is False and st["brightness"] == 10 and st["volume"] == 0
    assert all(isinstance(x, (int, float)) and round(x, 4) == x for x in
               (st["vin"], st["vset"], st["iset"], st["vout"], st["presets"][0]["v"]))
    again = await dev.connect(emu.port)
    assert again["ok"] and set(again["status"]) == STATUS_KEYS
    other = await dev.connect("/dev/ttys999")
    assert other["ok"] is False and other["error"] == "busy"


@pytest.mark.asyncio
async def test_status_is_a_fresh_dump(dev, emu):
    emu.dial(v=7.25)   # the knob, between exchanges
    st = (await dev.call({"cmd": "status"}))["status"]
    assert st["vset"] == 7.25
    n = sum(1 for c, reg, _ in emu.rx_frames if c == 0xA1 and reg == 0xFF)
    await dev.call({"cmd": "status"})
    assert sum(1 for c, reg, _ in emu.rx_frames if c == 0xA1 and reg == 0xFF) == n + 1


@pytest.mark.asyncio
async def test_reply_before_get_cannot_satisfy_waiter(dev, emu, monkeypatch):
    old = emu.dump()
    emu.dial(v=12)
    write = dev._write

    async def delayed(frame, before_write=None):
        if frame == dps150.get_frame(dps150.R_DUMP):
            dev._on_frame(dps150.R_DUMP, old, time.monotonic())
        await write(frame, before_write)

    monkeypatch.setattr(dev, "_write", delayed)
    assert (await dev.call({"cmd": "status"}))["status"]["vset"] == 12


@pytest.mark.asyncio
async def test_cancelled_open_does_not_leave_panel_locked(dev, emu, monkeypatch):
    written = threading.Event()
    resume = threading.Event()
    write = dev._write_blocking

    def delayed(frame, before_write=None):
        write(frame, before_write)
        if frame == dps150.SESSION_OPEN:
            written.set()
            resume.wait(2)

    monkeypatch.setattr(dev, "_write_blocking", delayed)
    task = asyncio.create_task(dev.call({"cmd": "status"}))
    try:
        assert await until(written.is_set, 1.5)
        task.cancel()
    finally:
        resume.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not emu.session_open and dev._sess_users == 0
    assert (await dev.call({"cmd": "status"}))["ok"]
    assert not emu.session_open


# ---------------------------------------------------------------- set / guards

@pytest.mark.asyncio
async def test_set_reads_back_and_never_touches_output(dev, emu):
    r = await dev.call({"cmd": "set", "v": 12.0, "i": 0.5})
    assert r == {"ok": True, "cmd": "set", "vset": 12.0, "iset": 0.5, "output": "STOP"}
    assert emu.state()["vset"] == 12.0 and emu.state()["iset"] == 0.5
    r = await dev.call({"cmd": "set", "v": 3.3})
    assert r["ok"] and r["vset"] == 3.3 and r["iset"] == 0.5
    assert all(reg != 0xDB for reg, _ in sets(emu))
    assert emu.state()["output"] is False


@pytest.mark.parametrize("req,code,msg", [
    ({"v": 20.5}, "guard_v", "V 20.500 > 20.0 V: always refused"),
    ({"v": 25, "i": 1}, "guard_v", "V 25.000 > 20.0 V: always refused"),
    ({"v": 22.0, "force": True}, "guard_v", "V 22.000 > 20.0 V: always refused"),     # there is no force option
    ({"i": 5.2}, "guard_i", "I 5.200 > 5.1 A refused"),
    ({"i": 5.2, "force": True}, "guard_i", "I 5.200 > 5.1 A refused"),
    ({"v": -0.1}, "range", "V must be ≥ 0"),
    ({"v": float("nan")}, "range", "V must be ≥ 0"),
    ({"v": float("inf")}, "range", "V must be ≥ 0"),
    ({"v": "abc"}, "range", "V must be ≥ 0"),
    ({"i": -1}, "range", "I must be ≥ 0"),
    ({"i": float("nan")}, "range", "I must be ≥ 0"),
    ({"v": 31.0, "force": True}, "guard_v", "V 31.000 > 20.0 V: always refused"),
    ({}, "bad_request", "set needs v and/or i"),
])
@pytest.mark.asyncio
async def test_set_guards(dev, emu, req, code, msg):
    before = len(emu.rx_frames)
    r = await dev.call({"cmd": "set", **req})
    assert r["ok"] is False and r["cmd"] == "set" and r["error"] == code, r
    if msg:
        assert r["message"] == msg
    assert len(emu.rx_frames) == before   # refused before anything was sent


@pytest.mark.asyncio
async def test_there_is_no_force_path(dev, emu):
    """More than 20 V is refused whatever the request carries, and nothing reaches the supply."""
    before = len(emu.rx_frames)
    for extra in ({"force": True}, {"force": 1, "override": True}, {"yes": True}):
        r = await dev.call({"cmd": "set", "v": 22.0, **extra})
        assert r["ok"] is False and r["error"] == "guard_v" and r["message"] == "V 22.000 > 20.0 V: always refused", r
    assert len(emu.rx_frames) == before and emu.state()["vset"] != 22.0
    import inspect
    assert "force" not in inspect.signature(dps150.check_setpoints).parameters


def test_guard_messages_match_server_guards():
    sys.path.insert(0, os.path.join(HERE, "..", "server"))
    import guards
    for v, i in ((20.5, None), (None, 5.2), (-1, None), (None, -1), (5, 1), (float("nan"), None)):
        assert dps150.check_setpoints(v, i) == guards.check_setpoints(v, i)
    for which, x in (("ovp", 0), ("ovp", 33), ("ocp", 5.6), ("lvp", 30), ("opp", "x"), ("zz", 1)):
        assert dps150.check_protect(which, x) == guards.check_protect(which, x)
    for what, x in (("brightness", 0), ("brightness", 10), ("volume", 11), ("volume", 2.5)):
        assert dps150.check_device(what, x) == guards.check_device(what, x)


# ---------------------------------------------------------------- protections / presets / device settings

@pytest.mark.parametrize("which,value,msg", [
    ("ovp", 0, "ovp must be in (0, 32.0]"), ("ovp", 32.01, "ovp must be in (0, 32.0]"),
    ("ocp", 5.6, "ocp must be in (0, 5.5]"), ("ocp", -1, "ocp must be in (0, 5.5]"),
    ("opp", 160.5, "opp must be in (0, 160.0]"), ("otp", 101, "otp must be in (0, 100.0]"),
    ("lvp", 30.5, "lvp must be in (0, 30.0]"),
])
@pytest.mark.asyncio
async def test_protect_ranges(dev, emu, which, value, msg):
    before = len(emu.rx_frames)
    r = await dev.call({"cmd": "protect", "which": which, "value": value})
    assert r["ok"] is False and r["error"] == "range" and r["message"] == msg, r
    if which in ("ovp", "ocp"):
        r = await dev.call({"cmd": which, "value": value})
        assert r["ok"] is False and r["error"] == "range" and r["message"] == msg
    assert len(emu.rx_frames) == before


@pytest.mark.asyncio
async def test_protect_writes_and_confirms(dev, emu):
    r = await dev.call({"cmd": "protect", "which": "opp", "value": 100})
    assert r == {"ok": True, "cmd": "protect",
                 "protections": {"ovp": 31.0, "ocp": 5.2, "opp": 100.0, "otp": 80.0, "lvp": 4.5}}
    for which, value in (("ovp", 32.0), ("otp", 70), ("lvp", 5.5)):
        r = await dev.call({"cmd": "protect", "which": which, "value": value})
        assert r["ok"] and r["protections"][which] == value
    r = await dev.call({"cmd": "ovp", "value": 12.5})
    assert r == {"ok": True, "cmd": "ovp", "ovp": 12.5, "ocp": 5.2}
    r = await dev.call({"cmd": "ocp", "value": 2.25})
    assert r == {"ok": True, "cmd": "ocp", "ovp": 12.5, "ocp": 2.25}
    assert emu.state()["prot"] == {"ovp": 12.5, "ocp": 2.25, "opp": 100.0, "otp": 70.0, "lvp": 5.5}
    r = await dev.call({"cmd": "protect", "which": "xyz", "value": 1})
    assert r["error"] == "bad_request" and r["message"] == "protect needs which = ovp|ocp|opp|otp|lvp"


@pytest.mark.asyncio
async def test_preset_save(dev, emu):
    r = await dev.call({"cmd": "preset_save", "n": 3, "v": 7.5, "i": 0.75})
    assert r["ok"] and r["cmd"] == "preset_save"
    assert r["presets"][2] == {"n": 3, "v": 7.5, "i": 0.75} and len(r["presets"]) == 6
    assert emu.state()["presets"][2] == [7.5, 0.75]
    assert [reg for reg, _ in sets(emu)] == [0xC9, 0xCA]
    for n in (0, 7, "x", None, 2.5):
        r = await dev.call({"cmd": "preset_save", "n": n, "v": 1, "i": 1})
        assert r["ok"] is False and r["error"] == "bad_request" and r["message"] == "preset_save needs n = 1..6"
    r = await dev.call({"cmd": "preset_save", "n": 1, "v": 21, "i": 1})
    assert r["error"] == "guard_v"
    r = await dev.call({"cmd": "preset_save", "n": 1, "v": 5, "i": 6})
    assert r["error"] == "guard_i"


@pytest.mark.asyncio
async def test_brightness_volume(dev, emu):
    r = await dev.call({"cmd": "brightness", "value": 4})
    assert r == {"ok": True, "cmd": "brightness", "brightness": 4, "volume": 0}
    r = await dev.call({"cmd": "volume", "value": 7})
    assert r == {"ok": True, "cmd": "volume", "brightness": 4, "volume": 7}
    for what, v, code, msg in (("brightness", 0, "range", "brightness must be in 1...10"),
                               ("brightness", 11, "range", "brightness must be in 1...10"),
                               ("volume", -1, "range", "volume must be in 0...10"),
                               ("volume", 11, "range", "volume must be in 0...10"),
                               ("volume", 2.5, "bad_request", None)):
        r = await dev.call({"cmd": what, "value": v})
        assert r["ok"] is False and r["error"] == code, r
        if msg:
            assert r["message"] == msg


@pytest.mark.asyncio
async def test_metering(dev, emu):
    r = await dev.call({"cmd": "metering", "on": True})
    assert r == {"ok": True, "cmd": "metering", "metering": True, "ah": 0.0, "wh": 0.0}
    assert (await dev.call({"cmd": "on"}))["ok"]
    await asyncio.sleep(1.0)
    st = (await dev.call({"cmd": "status"}))["status"]
    assert st["metering"] is True and st["ah"] > 0 and st["wh"] > 0
    assert (await dev.call({"cmd": "off"}))["ok"]
    r = await dev.call({"cmd": "metering", "on": False})
    assert r["ok"] and r["metering"] is False
    assert (await dev.call({"cmd": "metering", "on": "yes"}))["error"] == "bad_request"


# ---------------------------------------------------------------- on / off

@pytest.mark.asyncio
async def test_on_off(dev, emu):
    r = await dev.call({"cmd": "on"})
    assert r == {"ok": True, "cmd": "on", "vset": 5.0, "iset": 1.0, "output": "RUN",
                 "readback": "fresh device dump, same request"}
    st = (await dev.call({"cmd": "status"}))["status"]
    assert st["output"] == "RUN" and st["mode"] == "CV" and st["vout"] == 5.0 and st["iout"] == 0.5
    assert st["pout"] == 2.5
    emu.set_load(2.0)   # 5 V / 2 Ω = 2.5 A > 1 A limit → CC
    st = (await dev.call({"cmd": "status"}))["status"]
    assert st["mode"] == "CC" and st["iout"] == 1.0 and st["vout"] == 2.0
    r = await dev.call({"cmd": "off"})
    assert r == {"ok": True, "cmd": "off", "vset": 5.0, "iset": 1.0, "output": "STOP"}
    assert emu.state()["output"] is False
    assert [e for e in dev.events if e["type"] in ("output", "protection")] == []   # our own changes


@pytest.mark.asyncio
async def test_on_refused_with_active_protection(dev, emu):
    emu.set_protection(2)
    r = await dev.call({"cmd": "on"})
    assert r == {"ok": False, "cmd": "on", "error": "protection", "message": "device reports protection OCP"}
    assert all(reg != 0xDB for reg, _ in sets(emu)) and emu.state()["output"] is False


@pytest.mark.asyncio
async def test_on_refused_for_a_dialled_setpoint_above_20v(dev, emu):
    emu.dial(v=22.0)    # dialled on the device's own knob
    r = await dev.call({"cmd": "on"})
    assert r["ok"] is False and r["error"] == "guard_v" and r["message"] == "V 22.000 > 20.0 V: always refused"
    emu.dial(v=5.0, i=5.15)
    r = await dev.call({"cmd": "on"})
    assert r["ok"] is False and r["error"] == "guard_i" and r["message"] == "I 5.150 > 5.1 A refused"
    assert all(reg != 0xDB for reg, _ in sets(emu)) and emu.state()["output"] is False


@pytest.mark.asyncio
async def test_on_rechecks_unrounded_device_values_and_confirmation_in_session(dev, emu):
    for v, i, code in [(math.nan, 1, "no_readback"), (5, math.inf, "no_readback"),
                       (20.00001, 1, "guard_v"), (5, 5.10001, "guard_i")]:
        emu.dial(v=v, i=i)
        assert (await dev.call({"cmd": "on"}))["error"] == code
    emu.dial(v=5, i=1)
    req = {"cmd": "on", "expected_vset": 5, "expected_iset": 1, "expected_port": emu.port,
           "expected_until": time.monotonic() + 30}
    for diff in ({"expected_vset": 5.001}, {"expected_iset": 1.1}, {"expected_port": "elsewhere"}):
        assert (await dev.call({**req, **diff}))["error"] == "changed"
    assert (await dev.call({**req, "expected_until": 0}))["error"] == "no_confirmation"
    assert sets(emu) == []
    assert (await dev.call(req))["ok"]


@pytest.mark.asyncio
async def test_off_cancels_pending_on_even_during_preflight(dev, emu, monkeypatch):
    ready, resume = asyncio.Event(), asyncio.Event()
    fresh = dev._fresh_dump

    async def paused_dump():
        d = await fresh()
        ready.set()
        await resume.wait()
        return d

    monkeypatch.setattr(dev, "_fresh_dump", paused_dump)
    first = asyncio.create_task(dev.call({"cmd": "on"}))
    await asyncio.wait_for(ready.wait(), 2)
    queued = asyncio.create_task(dev.call({"cmd": "on"}))
    await asyncio.sleep(0)
    try:
        assert (await dev.call({"cmd": "off"}))["output"] == "STOP"
    finally:
        resume.set()
    assert [r["error"] for r in await asyncio.gather(first, queued)] == ["superseded"] * 2
    assert sets(emu) == [(0xDB, bytes([0]))]


@pytest.mark.asyncio
async def test_failed_on_readback_attempts_off_and_reports_result(dev, emu, monkeypatch):
    dump = emu.dump

    def faulty_dump():
        b = bytearray(dump())
        if emu.output:
            b[108] = 2  # contradictory RUN + active OCP cannot count as success
        return bytes(b)

    monkeypatch.setattr(emu, "dump", faulty_dump)
    r = await dev.call({"cmd": "on"})
    assert not r["ok"] and r["error"] == "protection" and r["off"] is True
    assert sets(emu) == [(0xDB, bytes([1])), (0xDB, bytes([0]))]
    assert not emu.state()["output"]


def test_bad_output_flag_cannot_be_misread_as_off():
    b = bytearray(dps150.DUMP_LEN)
    b[107] = 255
    with pytest.raises(ValueError):
        dps150.parse_dump(bytes(b))


@pytest.mark.asyncio
async def test_off_is_not_queued_behind_a_stuck_command(dev, emu):
    assert (await dev.call({"cmd": "on"}))["ok"]
    emu.ignore_sets = {0xC1}            # the V setpoint write never lands: `set` waits its 4 s
    stuck = asyncio.ensure_future(dev.call({"cmd": "set", "v": 6.0}))
    await asyncio.sleep(0.3)
    assert not stuck.done()
    t0 = time.monotonic()
    r = await dev.call({"cmd": "off"})
    took = time.monotonic() - t0
    assert r == {"ok": True, "cmd": "off", "vset": 5.0, "iset": 1.0, "output": "STOP"}, r
    assert took < 3.0 and not stuck.done()       # far below the 4 s the stuck command waits (slow CI machines included)
    assert emu.state()["output"] is False
    s = await stuck
    assert s["ok"] is False and s["error"] == "readback_mismatch"
    assert "V setpoint: wrote 6.000 V, device reports 5.000 V" in s["message"]


@pytest.mark.asyncio
async def test_readback_mismatch(dev, emu):
    emu.ignore_sets = True
    t0 = time.monotonic()
    r = await dev.call({"cmd": "brightness", "value": 3})
    assert time.monotonic() - t0 >= 3.5
    assert r["ok"] is False and r["error"] == "readback_mismatch"
    assert "brightness: wrote 3, device reports 10" in r["message"]
    r = await dev.call({"cmd": "on"})
    assert r["error"] == "readback_mismatch" and "output: wrote on, device reports off" in r["message"]


@pytest.mark.asyncio
async def test_timeout_when_the_device_says_nothing(dev, emu):
    emu.mute = True
    r = await dev.call({"cmd": "status"})
    assert r["ok"] is False and r["error"] == "timeout" and "no state dump" in r["message"]
    r = await dev.call({"cmd": "set", "v": 4.0})
    assert r["ok"] is False and r["error"] == "timeout"
    emu.mute = False
    assert (await dev.call({"cmd": "status"}))["ok"]


# ---------------------------------------------------------------- events

@pytest.mark.parametrize("which,value,name", [("ovp", 4.0, "OVP"), ("ocp", 0.3, "OCP"), ("opp", 1.0, "OPP")])
@pytest.mark.asyncio
async def test_protection_trip_events(dev, emu, which, value, name):
    assert (await dev.call({"cmd": "on"}))["ok"]          # 5 V into 10 Ω: 0.5 A, 2.5 W
    r = await dev.call({"cmd": "protect", "which": which, "value": value})
    assert r["ok"], r
    await until(lambda: not emu.state()["output"])
    st = (await dev.call({"cmd": "status"}))["status"]
    assert st["protection"] == name and st["output"] == "STOP" and st["vout"] == 0.0
    assert await until(lambda: any(e["type"] == "protection" for e in dev.events))
    prot = [e for e in dev.events if e["type"] == "protection"]
    assert len(prot) == 1 and prot[0]["value"] == name
    outs = [e for e in dev.events if e["type"] == "output"]
    assert outs and outs[-1]["value"] == "STOP"
    r = await dev.call({"cmd": "on"})
    assert r["ok"] is False and r["error"] == "protection" and r["message"] == f"device reports protection {name}"


@pytest.mark.asyncio
async def test_output_changed_on_the_front_panel_is_an_event(dev, emu):
    assert emu.panel_output(True) is True       # panel-free: no session open, the panel works
    await dev.call({"cmd": "status"})
    assert await until(lambda: [e for e in dev.events if e["type"] == "output"])
    assert [e["value"] for e in dev.events if e["type"] == "output"] == ["RUN"]
    assert emu.panel_output(False) is True
    await dev.call({"cmd": "status"})
    assert [e["value"] for e in dev.events if e["type"] == "output"] == ["RUN", "STOP"]


@pytest.mark.asyncio
async def test_pushed_output_change_while_session_open(dev_locked, emu):
    assert emu.panel_output(True) is False      # the panel is locked while the session is open
    emu.set_protection(0)
    with emu.lock:                              # an external switch the panel lock would not stop (e.g. a trip)
        emu.output = True
        emu.simulate(0.0)
        emu.push_changes()
    assert await until(lambda: [e for e in dev_locked.events if e["type"] == "output"])
    assert dev_locked.events[-1]["value"] == "RUN"


@pytest.mark.asyncio
async def test_lost_event_on_io_error(emu):
    d = await _connect(emu, panel_free=False)
    emu.stop()                                   # the device goes away
    assert await until(lambda: any(e["type"] == "lost" for e in d.events), 4.0)
    assert d.info()["connected"] is False
    assert (await d.call({"cmd": "status"}))["error"] == "not_connected"
    await d.release()


# ---------------------------------------------------------------- panel-free sessions

@pytest.mark.asyncio
async def test_panel_free_closes_the_session_between_calls(dev, emu):
    # the emulator runs in its own thread: give it a moment to see the close that ended the connect exchange
    assert await until(lambda: not emu.session_open, 1.0)
    n = emu.sessions_opened
    for _ in range(3):
        assert (await dev.call({"cmd": "status"}))["ok"]
        assert await until(lambda: not emu.session_open, 1.0)
    assert emu.sessions_opened == n + 3 and emu.sessions_closed == emu.sessions_opened
    t0 = time.monotonic()
    await dev.call({"cmd": "status"})
    assert time.monotonic() - t0 < 1.0           # a short exchange (about 0.3 s here; slow CI machines included)


@pytest.mark.asyncio
async def test_panel_free_off_keeps_one_session(dev_locked, emu):
    assert dev_locked.info()["panel_free"] is False
    assert await until(lambda: emu.session_open, 1.0)      # the emulator thread sees the open a moment after connect returns
    n = emu.sessions_opened
    for _ in range(3):
        assert (await dev_locked.call({"cmd": "status"}))["ok"]
        assert emu.session_open is True
    assert emu.sessions_opened == n
    assert await until(lambda: dev_locked.live.get("vin") == 24.0, 2.0)   # pushed telemetry arrives
    assert (await dev_locked.set_panel_free(True)) == {"ok": True, "panel_free": True}
    assert await until(lambda: not emu.session_open, 1.0)
    assert (await dev_locked.set_panel_free(False))["panel_free"] is False
    assert await until(lambda: emu.session_open, 1.0)


@pytest.mark.asyncio
async def test_release_leaves_the_output_and_closes_the_session(dev_locked, emu):
    assert (await dev_locked.call({"cmd": "on"}))["ok"]
    r = await dev_locked.release()
    assert r["ok"] is True and r["released"] == emu.port
    assert await until(lambda: not emu.session_open, 1.0)
    assert emu.state()["output"] is True
    assert dev_locked.info()["connected"] is False
    assert all(not (reg == 0xDB and data == b"\x00") for reg, data in sets(emu))


# ---------------------------------------------------------------- port selection / held port

def test_pick_dps150_port_pure():
    P = dps150.pick_dps150_port
    dps = ("/dev/cu.usbmodem1101", 0x2E3C, 0x5740)
    assert P([]) == ("none", None) and P(None) == ("none", None)
    assert P([dps]) == ("one", "/dev/cu.usbmodem1101")
    assert P([("/dev/tty.usbmodem1101", 0x2E3C, 0x5740)]) == ("none", None)      # tty.* never
    assert P([("/dev/cu.usbmodem9", 0x2E3C, 0x5720)]) == ("none", None)          # the 2C23T, not a DPS
    assert P([("/dev/cu.usbserial", 0x1A86, 0x7523), ("/dev/cu.x", None, None), dps]) == \
        ("one", "/dev/cu.usbmodem1101")
    two = [dps, ("/dev/cu.usbmodem1201", "0x2e3c", "22336")]
    assert P(two) == ("ambiguous", ["/dev/cu.usbmodem1101", "/dev/cu.usbmodem1201"])


def test_parse_ioreg():
    txt = """+-o Root
  +-o DPS-150@01100000  <class IOUSBHostDevice>
    |   "idVendor" = 11836
    |   "idProduct" = 22336
    +-o IOSerialBSDClient
          "IOCalloutDevice" = "/dev/cu.usbmodem1101"
  +-o Other@02100000  <class IOUSBHostDevice>
    |   "idVendor" = 6790
    |   "idProduct" = 29987
    +-o IOSerialBSDClient
          "IOCalloutDevice" = "/dev/cu.usbserial-2"
"""
    assert dps150.parse_ioreg(txt) == [("/dev/cu.usbmodem1101", 0x2E3C, 0x5740),
                                       ("/dev/cu.usbserial-2", 0x1A86, 0x7523)]


@pytest.mark.asyncio
async def test_port_choice_without_opening(monkeypatch):
    opened = []
    monkeypatch.setattr(DPS150Direct, "_open", lambda self, p: opened.append(p))
    monkeypatch.setattr(dps150, "port_holders", lambda p: [])
    listing = []
    monkeypatch.setattr(dps150, "list_serial_ports", lambda: list(listing))
    d = DPS150Direct()
    r = await d.connect()
    assert r["ok"] is False and r["cmd"] == "connect" and r["error"] == "no_device"
    listing[:] = [("/dev/cu.usbmodem1101", 0x2E3C, 0x5740), ("/dev/cu.usbmodem1201", 0x2E3C, 0x5740)]
    r = await d.connect()
    assert r["error"] == "ambiguous" and r["candidates"] == ["/dev/cu.usbmodem1101", "/dev/cu.usbmodem1201"]
    listing[:] = [("/dev/cu.usbmodem1101", 0x2E3C, 0x5740), ("/dev/cu.usbserial-1", 0x1A86, 0x7523)]
    for p in ("/dev/cu.usbserial-1", "/dev/tty.usbmodem1101", "/dev/cu.Bluetooth-Incoming-Port", "COM3",
              "/dev/ttys", "/dev/ttysX"):
        r = await d.connect(p)
        assert r["ok"] is False and r["error"] == "not_dps150", (p, r)
    assert opened == []


@pytest.mark.asyncio
async def test_held_port_refused_then_retry(emu):
    holder = subprocess.Popen([sys.executable, "-I", "-c",
                               "import os,sys,time; fd=os.open(sys.argv[1], os.O_RDWR|os.O_NOCTTY); "
                               "print('held', flush=True); time.sleep(30)", emu.port],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        assert holder.stdout.readline().strip() == b"held"
        d = DPS150Direct()
        r = await d.connect(emu.port)
        assert r["ok"] is False and r["cmd"] == "connect" and r["error"] == "held", r
        assert r["held_by"]["pid"] == holder.pid and "python" in r["held_by"]["name"].lower()
        assert r["message"] == f"held by {r['held_by']['name']} (pid {holder.pid}); close it or press Retry"
        assert d.info()["connected"] is False
        assert emu.rx_frames == []               # never opened, nothing written
    finally:
        holder.kill()
        holder.wait()
    r = await d.connect(emu.port)                # Retry
    assert r["ok"], r
    await d.release()


@pytest.mark.asyncio
async def test_driver_holds_the_port_exclusively(dev, emu):
    import serial
    with pytest.raises(serial.SerialException):
        serial.Serial(emu.port, 115200, exclusive=True).close()


# ---------------------------------------------------------------- the emulator as a script

def test_emulator_standalone_prints_its_pty(tmp_path):
    log = tmp_path / "t.log"
    p = subprocess.Popen([sys.executable, "-I", os.path.join(HERE, "emulators", "dps150_emu.py"), str(log),
                          "--load", "4.7"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        line = p.stdout.readline().decode().strip()
        assert PTY.match(line), line
    finally:
        p.terminate()
        p.wait(3)
