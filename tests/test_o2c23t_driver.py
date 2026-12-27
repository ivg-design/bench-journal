"""Tests for server/drivers/o2c23t.py (direct 2C23T driver) against the pty emulator ONLY.

Safety: no test ever opens a real serial port. Every driver open is checked by an autouse guard that
aborts the run unless the path is a /dev/ttys* pty, port listing is stubbed out, and every port given
to connect() comes from the emulator.

Run:  .venv/bin/python -m pytest tests/test_o2c23t_driver.py -q
"""
import asyncio
import importlib.util
import os
import re
import subprocess
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the serial drivers are macOS-only (/dev/cu.* ports, /dev/ttys* emulator ptys)")
import pytest_asyncio

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "server"))
from drivers import o2c23t  # noqa: E402
from drivers.o2c23t import O2C23TDirect  # noqa: E402

_spec = importlib.util.spec_from_file_location("o2c23t_emu", os.path.join(HERE, "emulators", "o2c23t_emu.py"))
emu_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(emu_mod)

PTY = re.compile(r"^/dev/ttys\d+$")


# ---------------------------------------------------------------- safety guards and fixtures

@pytest.fixture(autouse=True)
def _never_a_real_port(monkeypatch):
    import serial
    real_open = O2C23TDirect._open
    real_serial_open = serial.Serial.open

    def guarded_open(self, port):
        if not PTY.match(str(port)):
            pytest.exit(f"SAFETY: test tried to open {port}, which is not a pty", returncode=99)
        return real_open(self, port)

    def no_listing():
        raise AssertionError("SAFETY: tests must not enumerate real serial ports")

    def guarded_serial_open(self):
        if not PTY.fullmatch(str(self.port)):
            pytest.exit(f"SAFETY: pyserial asked to open {self.port}, which is not a pty", returncode=99)
        return real_serial_open(self)

    monkeypatch.setattr(O2C23TDirect, "_open", guarded_open)
    monkeypatch.setattr(serial.Serial, "open", guarded_serial_open)
    monkeypatch.setattr(o2c23t, "list_serial_ports", no_listing)


@pytest.fixture
def emu(tmp_path):
    log = tmp_path / "emu_rx.log"
    proc, port = emu_mod.start(log)
    if not PTY.match(port):
        emu_mod.stop(proc)
        pytest.exit(f"SAFETY: emulator port {port} is not a /dev/ttys* pty", returncode=99)
    yield {"port": port, "log": log, "proc": proc}
    emu_mod.stop(proc)


def rx(emu):
    """Lines the emulator received, in order."""
    try:
        return [l.split(" RX ", 1)[1] for l in emu["log"].read_text().splitlines() if " RX " in l]
    except FileNotFoundError:
        return []


@pytest_asyncio.fixture
async def dev(emu):
    events = []
    d = O2C23TDirect(on_event=events.append)
    assert PTY.match(emu["port"])
    r = await d.connect(emu["port"])
    assert r["ok"], r
    d.events = events
    yield d
    await d.release()


async def until(pred, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = pred()
        if v:
            return v
        await asyncio.sleep(0.05)
    return pred()


async def to_scope(d, ch2=False):
    r = await d.call({"cmd": "mode", "mode": "scope"})
    assert r["ok"] and r["mode"] == "SCOPE", r
    if ch2:
        assert (await d.call({"cmd": "scopeset", "what": "ch", "ch": 2, "value": 1}))["ok"]
    assert await until(lambda: d.t["wave"][1] and d.t["scope"] and (not ch2 or d.t["wave"][2]))


def raw_to_mv(raw, vdiv_mv):  # scope_math.js rawToMv, written out again on purpose
    return (raw - 128) * vdiv_mv * 754 / 20000


# ---------------------------------------------------------------- connect / status

@pytest.mark.asyncio
async def test_not_connected_and_ping():
    d = O2C23TDirect()
    r = await d.call({"cmd": "status"})
    assert r["ok"] is False and r["error"] == "not_connected" and r["cmd"] == "status"
    assert r["app"]["name"] == "Bench Journal direct"
    p = await d.call({"cmd": "ping"})
    assert p["ok"] and p["app"]["port_held"] is None
    assert d.info() == {"mode": "direct", "connected": False, "port": None, "usb_id": None, "emulator": False}
    assert (await d.call({"cmd": "nope"}))["error"] == "bad_request"


@pytest.mark.asyncio
async def test_connect_status_shape(dev, emu):
    info = dev.info()
    assert info == {"mode": "direct", "connected": True, "port": emu["port"], "usb_id": None, "emulator": True}
    sent = rx(emu)
    assert sent[:2] == ["VER?", "GEN:?"]
    await until(lambda: dev.t["dmm"])
    s = await dev.call({"cmd": "status"})
    assert s["ok"] and s["cmd"] == "status" and s["connected"] is True and s["port"] == emu["port"]
    assert s["app"] == {"name": "Bench Journal direct", "mode": "direct", "simulated": True,
                        "test_port": emu["port"], "port_held": None}
    assert s["firmware"] == {"version": "2026.12.10-emu", "hw": "HW4.0"}
    for k in ("update_state", "mode", "mode_announced", "dmm", "dmm_state", "scope", "scope_state",
              "gen", "gen_mod", "logging"):
        assert k in s
    assert s["mode"] == "DMM" and s["mode_announced"] is False
    assert s["gen"]["freq_hz"] == 1000 and s["gen"]["wave_name"] == "sine" and s["gen"]["amp_v"] == 3.3
    assert s["gen_mod"]["sweepMs"] == 1000
    again = await dev.connect(emu["port"])
    assert again["ok"] and again["already"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,query,key,reply,flag", [
    ("DMM", "DMM:?", "dmm_state", "$DMMSTATE,1,0", "hold"),
    ("SCOPE", "SCOPE:STATE?", "scope_state", "$SCOPESTATE,1,1,1,1,0,1,0,0,1,0,128,1", "running"),
])
async def test_status_missing_state_and_late_reply(monkeypatch, mode, query, key, reply, flag):
    d = O2C23TDirect()
    sent = []

    async def silent(cmd):
        sent.append(cmd)

    monkeypatch.setattr(d, "_connected", lambda: True)
    monkeypatch.setattr(d, "_send", silent)
    d._on_line(f"$MODE,{mode}")
    for _ in range(4):
        s = await asyncio.wait_for(d.call({"cmd": "status"}), 0.5)
        assert s["ok"] and s[key] is None
    assert sent == [query] and not d._waiters

    # Advance just the retry deadline, without sleeping through the backoff.
    d.t["stateRetryAt"][query] = 0
    assert (await d.call({"cmd": "status"}))[key] is None
    assert sent == [query, query]
    d._on_line(reply)
    assert (await d.call({"cmd": "status"}))[key][flag] is True
    assert sent == [query, query]

    # A cached late reply cannot substitute for an explicit control read-back.
    wait = d._wait_for
    timeouts = []

    def short_wait(match, timeout):
        timeouts.append(timeout)
        return wait(match, 0.01)

    monkeypatch.setattr(d, "_wait_for", short_wait)
    if mode == "DMM":
        r = await d.call({"cmd": "dmmset", "what": "hold", "value": "toggle"})
        assert r["error"] == "timeout"
    else:
        r = await d.call({"cmd": "scopeset", "what": "single"})
        assert r["error"] == "no_state"
    assert sent == [query, query, query] and timeouts == [2.0]


@pytest.mark.asyncio
async def test_status_backoff_resets_on_reconnect(dev, emu, monkeypatch):
    assert await until(lambda: dev.t["dmm"])

    async def silent(cmd):
        assert cmd == "DMM:?"

    with monkeypatch.context() as m:
        m.setattr(dev, "_send", silent)
        assert (await dev.call({"cmd": "status"}))["dmm_state"] is None
    await dev.release()
    assert (await dev.connect(emu["port"]))["ok"]
    assert await until(lambda: dev.t["dmm"])
    await dev.call({"cmd": "status"})
    assert await until(lambda: dev.t["dmmState"])
    assert rx(emu).count("DMM:?") == 1


@pytest.mark.asyncio
async def test_unanswered_handshake_releases_port(emu, monkeypatch):
    d = O2C23TDirect()

    async def silent(q, prefix):
        return None

    with monkeypatch.context() as m:
        m.setattr(d, "_query_state", silent)
        r = await d.connect(emu["port"])
    assert r["error"] == "timeout" and not d.info()["connected"]
    assert (await d.connect(emu["port"]))["ok"]
    await d.release()


@pytest.mark.asyncio
async def test_dmm_reading(dev):
    await until(lambda: dev.t["dmm"])
    r = await dev.call({"cmd": "dmm"})
    assert r["ok"]
    rd = r["reading"]
    assert rd["function"] == "DCV" and rd["unit"] == "V" and rd["unit_raw"] == "V" and rd["status"] == "OK"
    assert abs(rd["value"] - 3.3) < 0.05 and rd["range"] == "DCV V" and rd["overload"] is False
    assert 0 <= rd["age_ms"] < 2000 and "_at" not in rd
    w = await dev.call({"cmd": "dmm", "watch": 3})
    assert w["ok"] and w["readings"] == 3 and len(w["items"]) == 3


@pytest.mark.asyncio
async def test_mode_switch_confirmed(dev, emu):
    r = await dev.call({"cmd": "mode", "mode": "scope"})
    assert r == {"ok": True, "cmd": "mode", "mode": "SCOPE", "confirmed": True, "attempts": 1}
    assert {"type": "mode", "value": "SCOPE"} in dev.events
    s = await dev.call({"cmd": "status"})
    assert s["mode"] == "SCOPE" and s["mode_announced"]
    assert s["scope_state"]["running"] and s["scope_state"]["trigLevel"] == 128
    # Already there: the firmware stays silent; the driver accepts its own announced state.
    r2 = await dev.call({"cmd": "mode", "mode": "SCOPE"})
    assert r2["ok"] and r2["confirmed"] and r2["already"]
    assert (await dev.call({"cmd": "mode", "mode": "settings"}))["error"] == "bad_request"
    r3 = await dev.call({"cmd": "mode", "mode": "dmm"})
    assert r3["ok"] and r3["mode"] == "DMM"
    assert [e["value"] for e in dev.events if e["type"] == "mode"] == ["SCOPE", "DMM"]
    assert "MODE:SETTINGS" not in rx(emu)


# ---------------------------------------------------------------- dmmset

@pytest.mark.asyncio
async def test_dmmset_cont_exact(dev, emu):
    r = await dev.call({"cmd": "dmmset", "what": "func", "value": "cont"})
    assert r["ok"] and r["func"] == r["reading"]["function"] == "CONT"
    assert r["reading"]["unit"] == "Ω" and "requested_func" not in r
    assert "MODE:CONT" in rx(emu)


@pytest.mark.asyncio
@pytest.mark.parametrize("requested,reported,settled", [
    ("CONT", "DIODE", True), ("CONT", "DIODE", False), ("CONT", "RES", True),
    ("DIODE", "CONT", True), ("RES", "DIODE", True),
])
async def test_dmmset_cont_alias(monkeypatch, requested, reported, settled):
    d = O2C23TDirect()
    sent = []

    async def send(cmd):
        sent.append(cmd)
        if cmd == f"MODE:{requested}":
            d._on_line(f"$DMM,{reported},, ,HOLD")
            if settled:
                d._on_line(f"$DMM,{reported},OPEN,V,OK")
        elif cmd == "DMM:?":
            d._on_line("$DMMSTATE,0,0")

    wait = d._wait_for
    monkeypatch.setattr(d, "_wait_for", lambda match, timeout: wait(match, 0.1))
    monkeypatch.setattr(d, "_connected", lambda: True)
    monkeypatch.setattr(d, "_send", send)
    r = await d.call({"cmd": "dmmset", "what": "func", "value": requested})
    if not settled or (requested, reported) != ("CONT", "DIODE"):
        assert not r["ok"] and r["error"] == "no_confirm"
        assert sent == [f"MODE:{requested}"]
        return
    assert sent == ["MODE:CONT", "DMM:?"]
    assert r["ok"] and r["requested_func"] == "CONT" and r["func"] == "DIODE"
    rd = r["reading"]
    assert rd["function"] == d.t["dmm"]["function"] == "DIODE"
    assert rd["raw"] == "OPEN" and rd["value"] is None and rd["overload"]
    assert rd["unit"] == "V" and rd["status"] == "OK"


@pytest.mark.asyncio
async def test_dmmset_func_hold_rel(dev, emu):
    r = await dev.call({"cmd": "dmmset", "what": "func", "value": "res"})
    assert r["ok"] and r["func"] == "RES" and r["reading"]["function"] == "RES" and r["reading"]["unit"] == "Ω"
    bad = await dev.call({"cmd": "dmmset", "what": "func", "value": "VOLTS"})
    assert bad["ok"] is False and bad["error"] == "range"
    assert "MODE:VOLTS" not in rx(emu)
    h = await dev.call({"cmd": "dmmset", "what": "hold", "value": 1})
    assert h["ok"] and h["dmm_state"]["hold"] is True
    h = await dev.call({"cmd": "dmmset", "what": "hold", "value": "toggle"})
    assert h["ok"] and h["dmm_state"]["hold"] is False
    rl = await dev.call({"cmd": "dmmset", "what": "rel", "value": "on"})
    assert rl["ok"] and rl["dmm_state"]["rel"] is True and abs(rl["dmm_state"]["ref"] - 0.42) < 0.01
    rl = await dev.call({"cmd": "dmmset", "what": "rel", "value": 0})
    assert rl["ok"] and rl["dmm_state"] == {"hold": False, "rel": False, "ref": 0}
    assert (await dev.call({"cmd": "dmmset", "what": "hold", "value": "maybe"}))["error"] == "range"
    assert (await dev.call({"cmd": "dmmset", "what": "range"}))["error"] == "bad_request"
    assert rx(emu).count("DMM:HOLD:1") == 1 and "DMM:REL:1" in rx(emu)
    # a toggle is resolved from the device's own state and sent as an explicit 1 or 0 (the form the client uses)
    assert "DMM:HOLD:0" in rx(emu) and not any("TOGGLE" in l for l in rx(emu))


# ---------------------------------------------------------------- scopeset

@pytest.mark.asyncio
async def test_scopeset_run_stop_single_auto(dev, emu):
    await to_scope(dev)
    r = await dev.call({"cmd": "scopeset", "what": "stop"})
    assert r["ok"] and r["sent"] == "SCOPE:STOP" and r["scope_state"]["running"] is False
    assert "tables" not in r and r["settings"]["timebase"] == "1M" and r["settings"]["ch1_vdiv"] == "1V"
    tb0 = r["scope_state"]["tb"]
    r = await dev.call({"cmd": "scopeset", "what": "run"})
    assert r["ok"] and r["scope_state"]["running"] is True
    r = await dev.call({"cmd": "scopeset", "what": "single"})
    assert r["ok"] and r["scope_state"]["trigMode"] == 2
    sent = rx(emu)
    assert "SCOPE:TRIG:2,1,0,128" in sent and sent[sent.index("SCOPE:TRIG:2,1,0,128") + 1] == "SCOPE:RUN"
    r = await dev.call({"cmd": "scopeset", "what": "tb", "value": "200us"})
    assert r["ok"] and r["value"] == "200U" and r["scope_state"]["tb"] != tb0
    r = await dev.call({"cmd": "scopeset", "what": "auto"})
    assert r["ok"] and r["scope_state"]["tb"] == tb0


@pytest.mark.asyncio
async def test_scopeset_tb_vdiv(dev, emu):
    """Timebase and V/div change with the step commands only (the ones the Open2C23T client sends). A value is reached by
    stepping until the label in $SCOPE matches; nothing is set by index."""
    await to_scope(dev)
    r = await dev.call({"cmd": "scopeset", "what": "tb", "value": "+"})
    assert r["ok"] and r["sent"] == "SCOPE:TB:+" and r["settings"]["timebase"] == "2M"
    r = await dev.call({"cmd": "scopeset", "what": "tb", "value": "-"})
    assert r["ok"] and r["settings"]["timebase"] == "1M"
    r = await dev.call({"cmd": "scopeset", "what": "tb", "value": "10ms"})
    assert r["ok"] and r["value"] == "10M" and r["steps"] == 3 and r["sent"] == ["SCOPE:TB:+"] * 3, r
    r = await dev.call({"cmd": "scopeset", "what": "tb", "value": "200U"})          # the device's own label works too
    assert r["ok"] and r["value"] == "200U" and set(r["sent"]) == {"SCOPE:TB:-"} and r["settings"]["timebase"] == "200U", r
    r = await dev.call({"cmd": "scopeset", "what": "tb", "value": "200 us"})        # already there: nothing is sent
    assert r["ok"] and r["steps"] == 0 and r["sent"] == []
    # a value the device does not offer is refused where the stepping jumps over it, or where it stops
    b = await dev.call({"cmd": "scopeset", "what": "tb", "value": "3ms"})
    assert b["ok"] is False and b["error"] == "range" and "steps from 2M to 5M" in b["message"], b
    b = await dev.call({"cmd": "scopeset", "what": "tb", "value": "100s"})
    assert b["ok"] is False and b["error"] == "range" and "stops at 10S" in b["message"], b
    # no setting by index, no bare numbers
    for bad in (13, "13", 26, -1, "x", 2.5, None, "1 parsec"):
        b = await dev.call({"cmd": "scopeset", "what": "tb", "value": bad})
        assert b["ok"] is False and b["error"] == "range" and "no setting by index" in b["message"], (bad, b)
    r = await dev.call({"cmd": "scopeset", "what": "vdiv", "ch": 1, "value": "+"})
    assert r["ok"] and r["sent"] == "SCOPE:CH1:+" and r["settings"]["ch1_vdiv"] == "2V"
    r = await dev.call({"cmd": "scopeset", "what": "vdiv", "ch": 2, "value": "-"})
    assert r["ok"] and r["sent"] == "SCOPE:CH2:-" and r["settings"]["ch2_vdiv"] == "200M"
    r = await dev.call({"cmd": "scopeset", "what": "vdiv", "ch": 1, "value": "20mV"})
    assert r["ok"] and r["value"] == "20M" and set(r["sent"]) == {"SCOPE:CH1:-"}, r
    r = await dev.call({"cmd": "scopeset", "what": "vdiv", "ch": 2, "value": "0.5 V"})
    assert r["ok"] and r["value"] == "500M", r
    assert (await dev.call({"cmd": "scopeset", "what": "vdiv", "ch": 1, "value": 9}))["error"] == "range"
    assert (await dev.call({"cmd": "scopeset", "what": "vdiv", "ch": 1, "value": "30mV"}))["error"] == "range"
    assert (await dev.call({"cmd": "scopeset", "what": "vdiv", "ch": 3, "value": "+"}))["error"] == "range"
    sent = rx(emu)
    assert not any(l.startswith("SCOPE:VDIV") for l in sent)
    assert all(l[9:] in ("+", "-") for l in sent if l.startswith("SCOPE:TB:"))
    assert all(l[10:] in ("+", "-") for l in sent if l.startswith(("SCOPE:CH1:", "SCOPE:CH2:")))


@pytest_asyncio.fixture
async def scope_without_state(dev, monkeypatch):
    """Keep the PTY's real $SCOPE stream, but simulate firmware without SCOPE:STATE?."""
    query = dev._query_state

    async def missing_state(q, prefix, timeout=2.0):
        if q == "SCOPE:STATE?":
            return None
        return await query(q, prefix, timeout=timeout)

    monkeypatch.setattr(dev, "_query_state", missing_state)
    await to_scope(dev)
    assert dev.t["scopeState"] is None
    return dev


@pytest.mark.asyncio
async def test_scopeset_confirms_streamed_settings_without_state(scope_without_state, emu):
    dev = scope_without_state
    for request, key, expected in [
        ({"what": "tb", "value": "200us"}, "timebase", "200U"),
        ({"what": "tb", "value": "200us"}, "timebase", "200U"),
        ({"what": "vdiv", "ch": 1, "value": "500mV"}, "ch1_vdiv", "500M"),
        ({"what": "tb", "value": "+"}, "timebase", "500U"),
        ({"what": "vdiv", "ch": 1, "value": "-"}, "ch1_vdiv", "200M"),
        ({"what": "ch", "ch": 2, "value": 1}, "ch2_enabled", True),
        ({"what": "stop"}, "running", False),
        ({"what": "run"}, "running", True),
    ]:
        before = dev.t["scope"]
        r = await dev.call({"cmd": "scopeset", **request})
        assert r["ok"] and r["scope_state"] is None, r
        assert dev.t["scope"] is not before
        assert r["settings"][key] == dev.t["scope"][key] == expected, r
    assert dev.t["scope"]["ch2_enabled"] is True
    assert [cmd for cmd in rx(emu) if cmd.startswith("SCOPE:")] == [
        "SCOPE:TB:-", "SCOPE:TB:-", "SCOPE:CH1:-", "SCOPE:TB:+", "SCOPE:CH1:-",
        "SCOPE:CH:2,1", "SCOPE:STOP", "SCOPE:RUN",
    ]


@pytest.mark.asyncio
async def test_scopeset_cannot_confirm_unreported_fields_without_state(scope_without_state, emu):
    for request in [
        {"what": "auto"},
        {"what": "single"},
        {"what": "coup", "ch": 1, "value": 0},
        {"what": "trig", "level": 100},
        {"what": "trig", "mode": 1, "src": 1, "edge": 1, "level": 100},
    ]:
        r = await scope_without_state.call({"cmd": "scopeset", **request})
        assert not r["ok"] and r["error"] in ("no_state", "timeout", "no_confirm"), r
    assert not any(cmd.startswith("SCOPE:") for cmd in rx(emu))


@pytest.mark.asyncio
async def test_scopeset_ignored_writes_not_confirmed_by_stream(scope_without_state, monkeypatch):
    dev = scope_without_state

    async def ignored(cmd):
        pass

    monkeypatch.setattr(dev, "_send", ignored)
    for request in [
        {"what": "tb", "value": "+"},
        {"what": "vdiv", "ch": 2, "value": "-"},
        {"what": "ch", "ch": 2, "value": 1},
        {"what": "stop"},
    ]:
        r = await dev.call({"cmd": "scopeset", **request})
        assert not r["ok"] and r["error"] == "no_confirm", r


@pytest.mark.asyncio
async def test_scopeset_wrong_mode_rejects_even_valid_stream(scope_without_state, emu):
    dev = scope_without_state
    dev._on_line("$MODE,DMM")  # PTY continues to stream valid $SCOPE headers
    for request in ({"what": "run"}, {"what": "tb", "value": "1ms"}):
        r = await dev.call({"cmd": "scopeset", **request})
        assert not r["ok"] and r["error"] == "no_state", r
    assert not any(cmd.startswith("SCOPE:") for cmd in rx(emu))


@pytest.mark.asyncio
async def test_scopeset_rejects_cached_scope_without_new_frame(scope_without_state, monkeypatch):
    dev = scope_without_state
    on_line = dev._on_line

    def drop_frames(line, ser=None):
        if not line.startswith(("$SCOPE,", "$WAVE,")):
            on_line(line, ser)

    monkeypatch.setattr(dev, "_on_line", drop_frames)
    # Even a matching CH2 flag from before the command is not a read-back.
    assert dev.t["scope"]["ch2_enabled"] is False
    r = await dev.call({"cmd": "scopeset", "what": "ch", "ch": 2, "value": 0})
    assert not r["ok"] and r["error"] in ("no_state", "timeout", "no_confirm"), r


@pytest.mark.asyncio
async def test_scopeset_missed_state_does_not_reuse_previous_reply(scope_without_state):
    dev = scope_without_state
    dev._on_line("$SCOPESTATE,1,1,1,1,0,1,0,0,1,0,128,1")
    assert dev.t["scopeState"]["running"]
    r = await dev.call({"cmd": "scopeset", "what": "stop"})
    assert r["ok"] and r["scope_state"] is None and r["settings"]["running"] is False
    assert (await dev.call({"cmd": "status"}))["scope_state"] is None


@pytest.mark.asyncio
async def test_scopeset_stream_cannot_override_extended_reply(dev, monkeypatch):
    await to_scope(dev)

    async def contradictory_state(*args, **kwargs):
        return "$SCOPESTATE,1,1,1,1,0,1,0,0,1,0,128,1"

    monkeypatch.setattr(dev, "_query_state", contradictory_state)
    r = await dev.call({"cmd": "scopeset", "what": "stop"})
    assert not r["ok"] and r["error"] == "no_confirm", r
    assert await until(lambda: dev.t["scope"]["running"] is False)


@pytest.mark.asyncio
async def test_target_parsers():
    from drivers.o2c23t import target_mv, target_ns
    assert target_ns("1ms") == 1e6 and target_ns("500 us") == 5e5 and target_ns("50N") == 50 and target_ns("2S") == 2e9 and target_ns("1M") == 1e6
    assert target_ns("5µs") == 5e3 and target_ns("1 ms/div") == 1e6
    assert target_mv("500mV") == 500 and target_mv("1V") == 1000 and target_mv("0.5 v") == 500 and target_mv("500M") == 500
    for bad in (13, "13", "", None, "ms", "1 kV", "+", "1e3ms"):
        assert target_ns(bad) is None and target_mv(bad) is None, bad


@pytest.mark.asyncio
async def test_scopeset_coup_ch_trig(dev, emu):
    await to_scope(dev)
    r = await dev.call({"cmd": "scopeset", "what": "coup", "ch": 1, "value": 0})
    assert r["ok"] and r["scope_state"]["coup1"] is False
    assert (await dev.call({"cmd": "scopeset", "what": "coup", "ch": 1, "value": 2}))["error"] == "range"
    r = await dev.call({"cmd": "scopeset", "what": "ch", "ch": 2, "value": 1})
    assert r["ok"] and r["scope_state"]["en2"] is True
    assert await until(lambda: dev.t["wave"][2])
    r = await dev.call({"cmd": "scopeset", "what": "trig", "level": 100, "edge": 1})
    assert r["ok"] and r["sent"] == "SCOPE:TRIG:0,1,1,100"
    st = r["scope_state"]
    assert (st["trigMode"], st["trigSrc"], st["trigEdge"], st["trigLevel"]) == (0, 1, 1, 100)
    r = await dev.call({"cmd": "scopeset", "what": "trig", "mode": 1, "src": 2})
    assert r["ok"] and r["sent"] == "SCOPE:TRIG:1,2,1,100"
    for kw in ({"level": 256}, {"level": -1}, {"mode": 4}, {"src": 0}, {"edge": 2}):
        b = await dev.call({"cmd": "scopeset", "what": "trig", **kw})
        assert b["ok"] is False and b["error"] == "range", (kw, b)
    assert not any(l.startswith("SCOPE:TRIG:") and l.endswith(",256") for l in rx(emu))
    assert (await dev.call({"cmd": "scopeset", "what": "zoom"}))["error"] == "bad_request"


# ---------------------------------------------------------------- scope data

@pytest.mark.asyncio
async def test_scope_channels_volts_scaling(dev):
    await to_scope(dev, ch2=True)
    r = await dev.call({"cmd": "scope"})
    assert r["ok"] and set(r) >= {"scope", "scope_state", "wave_age_ms", "channels"}
    assert r["scope"]["timebase"] == "1M" and r["scope"]["ch1_vdiv"] == "1V"
    c1, c2 = r["channels"]["ch1"], r["channels"]["ch2"]
    assert c1["enabled"] and c1["vdiv"] == "1V" and c1["samples"] == 300 == len(c1["raw"]) == len(c1["volts"])
    for raw, v in zip(c1["raw"], c1["volts"]):
        assert abs(v - raw_to_mv(raw, 1000) / 1000) <= 0.00005 + 1e-12
    assert abs(c1["dt_s"] - 12 * 1e-3 / 299) < 1e-15
    assert abs(max(c1["volts"]) - 1.0) < 0.05 and abs(min(c1["volts"]) + 1.0) < 0.05  # emulator: 1 V sine
    assert c2["vdiv"] == "500M"
    for raw, v in zip(c2["raw"], c2["volts"]):
        assert abs(v - raw_to_mv(raw, 500) / 1000) <= 0.00005 + 1e-12
    assert abs(max(c2["volts"]) - 0.5) < 0.03  # emulator: 0.5 V square


@pytest.mark.asyncio
async def test_scope_needs_data(dev):
    r = await dev.call({"cmd": "scope"})  # DMM mode: no $SCOPE/$WAVE yet
    assert r["ok"] is False and r["error"] == "no_data"


def test_frame_publication_waits_for_matching_enabled_traces():
    d = O2C23TDirect()
    d._on_line("$SCOPE,1M,1V,500M,1000,2000,1000,1000,1,1,1")
    d._on_line("$WAVE,1," + "81" * 300)
    d._on_line("$WAVE,2," + "82" * 299)
    assert d._snapshot() is None
    d._on_line("$WAVE,2," + "82" * 300)
    old = d._snapshot()
    assert old["v1"] == "1V" and old["wave2"][0] == 130
    d._on_line("$SCOPE,2M,5V,1V,500,2000,500,1000,1,1,1")
    d._on_line("$WAVE,1," + "83" * 300)
    assert d._snapshot() is old and old["wave1"][0] == 129
    d._on_line("$WAVE,2," + "84" * 300)
    snap = d._snapshot()
    assert snap["tb"] == "2M" and snap["scope"]["ch1_freq_hz"] == 500
    assert snap["wave1"][0] == 131 and snap["wave2"][0] == 132
    d._on_line("$SCOPE,2M,5V,1V,0,0,0,0,1,0,0")
    assert d._snapshot() is None


def test_capture_rejects_existing_and_dangling_links(tmp_path):
    path = tmp_path / "trace.png"
    target = tmp_path / "F2C23T.bin"
    path.symlink_to(target)
    for _ in range(2):
        with pytest.raises(o2c23t.Refusal, match="refusing to write"):
            o2c23t.safe_out_path(str(path), ".png")
        target.write_bytes(b"original")
    assert target.read_bytes() == b"original"


@pytest.mark.asyncio
async def test_scope_csv_png_and_path_guards(dev, tmp_path):
    from PIL import Image
    await to_scope(dev, ch2=True)
    assert (await dev.call({"cmd": "scopeset", "what": "stop"}))["ok"]  # frozen trace: frames repeat
    await asyncio.sleep(0.5)
    csv_p, png_p = tmp_path / "w.csv", tmp_path / "w.png"
    r = await dev.call({"cmd": "scope", "csv": str(csv_p), "png": str(png_p)})
    assert r["ok"] and r["csv"] == str(csv_p) and r["png"] == str(png_p) and "channels" not in r
    assert r["capture_channels"]["ch1"]["raw"] == dev.t["wave"][1]
    text = csv_p.read_bytes().decode()
    lines = text.split("\r\n")
    assert lines[0] == "Zeit_ns;CH1_mV;CH2_mV" and lines[-1] == "" and len(lines) == 302
    assert lines[1].startswith("0;") and lines[300].startswith("12000000;")
    assert any("," in l for l in lines[1:]) and "." not in text
    # Decimal keeps an exact half-step (e.g. -508.95 to -508.9) at the
    # inclusive 0.05 mV limit for every sample, regardless of emulator phase.
    from decimal import Decimal
    for index, line in enumerate(lines[1:-1]):
        _, ch1, ch2 = line.split(";")
        for ch, cell, scale in ((1, ch1, 1000), (2, ch2, 500)):
            raw = r["capture_channels"][f"ch{ch}"]["raw"][index]
            assert abs(Decimal(cell.replace(",", ".")) - Decimal(str(raw_to_mv(raw, scale)))) <= Decimal("0.05")
    img = Image.open(png_p)
    assert img.format == "PNG" and img.size == (1200, 800)
    px = img.convert("RGB").getpixel((5, 5))
    assert px == (10, 13, 20)  # the app's background
    yellow = sum(1 for p in img.convert("RGB").get_flattened_data() if p == (250, 204, 21))
    assert yellow > 300  # a CH1 trace was drawn

    for bad, code in ((str(tmp_path / "w.txt"), "bad_path"), ("/Volumes/x.png", "bad_path"),
                      ("/Volumes/2C23T/w.csv", "bad_path"), (str(tmp_path / "F2C23T_dump.png"), "bad_path"),
                      (str(tmp_path / "no_such_dir" / "w.png"), "bad_path"), ("", None)):
        key = "csv" if bad.endswith(".csv") else "png"
        b = await dev.call({"cmd": "scope", key: bad})
        if code:
            assert b["ok"] is False and b["error"] == code, (bad, b)
    assert not (tmp_path / "F2C23T_dump.png").exists() and not (tmp_path / "w.txt").exists()


# ---------------------------------------------------------------- generator

@pytest.mark.asyncio
async def test_generator_panel_reads_front_panel_changes_without_writes(dev, emu):
    # Simulate a mode announcement without asking the driver to switch.
    before = len(rx(emu))
    dev._on_line("$MODE,GEN")
    status = await dev.call({"cmd": "status"})
    # The automatic probe deliberately returns after 100 ms. A busy PTY
    # can deliver the duty line later, between the first and second polls.
    assert status["mode"] == "GEN"
    assert await until(lambda: dev.t["duty"] == 50)
    assert rx(emu)[before:] == ["GEN:?", "GEN:DUTY:?"]
    # Keep the synthetic readings below inside the same refresh interval
    # even if CI suspends the test task.
    for query in ("GEN:?", "GEN:DUTY:?"):
        assert dev.t["stateRetryAt"][query] > 0
        dev.t["stateRetryAt"][query] = float("inf")
    status = await dev.call({"cmd": "status"})
    assert status["mode"] == "GEN" and status["gen"]["duty_pct"] == 50
    assert status["gen"]["running"] is False
    dev._on_line("$GEN,1,731,1,17")
    dev._on_line("$DUTY,37")
    changed = (await dev.call({"cmd": "status"}))["gen"]
    assert changed["running"] and changed["freq_hz"] == 731 and changed["duty_pct"] == 37
    dev.t["dutyAt"] -= 4
    assert (await dev.call({"cmd": "status"}))["gen"]["duty_pct"] is None
    dev.t["genAt"] -= 4
    assert (await dev.call({"cmd": "status"}))["gen"] is None
    assert rx(emu)[before:] == ["GEN:?", "GEN:DUTY:?"]


@pytest.mark.asyncio
async def test_late_generator_duty_readback(monkeypatch):
    d = O2C23TDirect()
    sent = []

    async def answer_gen_only(cmd):
        sent.append(cmd)
        if cmd == "GEN:?":
            d._on_line("$GEN,0,1000,1,10")

    monkeypatch.setattr(d, "_connected", lambda: True)
    monkeypatch.setattr(d, "_send", answer_gen_only)
    d._on_line("$MODE,GEN")
    assert (await d.call({"cmd": "status"}))["gen"]["duty_pct"] is None
    d._on_line("$DUTY,50")
    assert (await d.call({"cmd": "status"}))["gen"]["duty_pct"] == 50
    assert sent == ["GEN:?", "GEN:DUTY:?"]


@pytest.mark.asyncio
async def test_gen_set_run_stop(dev, emu):
    r = await dev.call({"cmd": "gen"})
    assert r["ok"] and r["sent"] is None and r["readback"] and r["gen"]["freq_hz"] == 1000
    await dev.call({"cmd": "mode", "mode": "gen"})
    r = await dev.call({"cmd": "gen", "action": "freq", "value": 2500})
    assert r["ok"] and r["sent"] == "GEN:FREQ:2500" and r["gen"]["freq_hz"] == 2500
    r = await dev.call({"cmd": "gen", "action": "wave", "value": "square"})
    assert r["ok"] and r["sent"] == "GEN:WAVE:1" and r["gen"]["wave_name"] == "square"
    r = await dev.call({"cmd": "gen", "action": "wave", "value": 0})
    assert r["ok"] and r["sent"] == "GEN:WAVE:0" and r["gen"]["wave_name"] == "sine"
    r = await dev.call({"cmd": "gen", "action": "amp", "value": 1.55})
    assert r["ok"] and r["sent"] == "GEN:AMP:16" and r["gen"]["amp_v"] == 1.6
    r = await dev.call({"cmd": "gen", "action": "duty", "value": 30})
    assert r["ok"] and r["sent"] == "GEN:DUTY:30" and r["gen"]["duty_pct"] == 30
    r = await dev.call({"cmd": "gen", "action": "sweep", "values": [1, 500, 100, 20000]})
    assert r["ok"] and r["sent"] == "GEN:SWEEP:1,500,100,20000"
    assert dev.t["genMod"]["sweepMode"] == 1 and dev.t["genMod"]["stopHz"] == 20000
    r = await dev.call({"cmd": "gen", "action": "fm", "values": [1, 2, 5]})
    assert r["ok"] and r["sent"] == "GEN:FM:1,2,5" and dev.t["genMod"]["fmHz"] == 5
    r = await dev.call({"cmd": "gen", "action": "run"})
    assert r["ok"] and r["gen"]["running"] is True
    r = await dev.call({"cmd": "gen", "action": "off"})
    assert r["ok"] and r["sent"] == "GEN:STOP" and r["gen"]["running"] is False


@pytest.mark.asyncio
async def test_gen_refusals_and_offset(dev, emu):
    n0 = len(rx(emu))
    for req in ({"action": "freq", "value": 0}, {"action": "freq", "value": 2000001}, {"action": "freq", "value": "x"},
                {"action": "amp", "value": 3.4}, {"action": "amp", "value": 0.05}, {"action": "duty", "value": 100},
                {"action": "duty", "value": 0}, {"action": "wave", "value": 16}, {"action": "wave", "value": "saw"},
                {"action": "sweep", "values": [3, 500, 100, 200]}, {"action": "sweep", "values": [0, 10000, 1, 2]},
                {"action": "sweep", "values": [0, 1]}, {"action": "fm", "values": [2, 0, 1]},
                {"action": "fm", "values": [0, 0, 11]}, {"action": "freq", "value": True},
                {"action": "fm", "values": "101"}, {"action": "sweep", "values": [0.7, 2, 3, 4]},
                {"action": "freq", "value": 10**400}):
        r = await dev.call({"cmd": "gen", **req})
        assert r["ok"] is False and r["error"] == "range", (req, r)
    off = await dev.call({"cmd": "gen", "action": "offset", "value": 0.5})
    assert off == {"ok": False, "cmd": "gen", "error": "unsupported",
                   "message": "the OpenScope firmware has no generator offset command"}
    assert (await dev.call({"cmd": "gen", "action": "phase"}))["error"] == "bad_request"
    assert len(rx(emu)) == n0  # nothing was sent for any refusal


@pytest.mark.asyncio
async def test_gen_run_in_dmm_mode_reads_back_stopped(dev):
    # Firmware: gen_running = enabled && mode != DMM. The read-back tells the truth.
    r = await dev.call({"cmd": "gen", "action": "run"})
    assert r["ok"] and r["sent"] == "GEN:RUN" and r["gen"]["running"] is False
    assert (await dev.call({"cmd": "mode", "mode": "gen"}))["ok"]
    assert (await dev.call({"cmd": "status"}))["gen"]["running"] is True


def test_generator_and_meter_discard_invalid_readings():
    d = O2C23TDirect()
    d._on_line("$GEN,not-valid,1,0,10")
    assert d.t["gen"] is None
    assert o2c23t.parse_dmm_state("$DMMSTATE,1,1,nan") is None
    assert o2c23t.parse_dmm_state("$DMMSTATE,0,1,inf") is None


def test_emulator_keeps_source_frequency_across_timebase_changes():
    import scopemeas
    emu = emu_mod.Emulator(None, None)
    d = O2C23TDirect()
    emu.send = d._on_line
    emu.s["mode"] = "SCOPE"
    for tb in ("500U", "1M", "2M"):
        emu.s["tb"] = emu_mod.TBS.index(tb)
        emu.stream()
        ch = o2c23t.channel_data(d._snapshot())["ch1"]
        m = scopemeas.measure([k * ch["dt_s"] for k in range(ch["samples"])], ch["volts"])
        assert m["freq"] == pytest.approx(1000, rel=0.01)


# ---------------------------------------------------------------- keys, query, no raw

@pytest.mark.asyncio
async def test_keys(dev, emu):
    assert (await dev.call({"cmd": "key", "key": "menu"})) == {"ok": True, "cmd": "key", "key": "MENU"}
    assert (await dev.call({"cmd": "key", "key": "F2", "long": True}))["key"] == "F2_LONG"
    # only the names the Open2C23T client sends are accepted: not the device's alias labels (F1 = MOVE, CURSOR = F2,
    # TRIGGER = F3, PRM/MEAS = F4, PLAY = OK), and no long press the client does not offer
    for bad in ("POWER", "UP_LONG", "", "MENU\nUPD:ERASE", "F1", "CURSOR", "TRIGGER", "PRM", "MEAS", "PLAY", "MEAS_LONG"):
        r = await dev.call({"cmd": "key", "key": bad})
        assert r["ok"] is False and r["error"] == "bad_key", (bad, r)
    sent = [l for l in rx(emu) if l.startswith("KEY:")]
    assert sent == ["KEY:MENU", "KEY:F2_LONG"]


@pytest.mark.asyncio
async def test_query_and_no_raw(dev, emu):
    r = await dev.call({"cmd": "query", "what": "ver"})
    assert r == {"ok": True, "cmd": "query", "sent": "VER?", "reply": "$VER,2026.12.10-emu,HW4.0"}
    r = await dev.call({"cmd": "query", "what": "freq"})
    assert r["ok"] and r["reply"].startswith("$FREQ,")
    r = await dev.call({"cmd": "query", "what": "dmm_state"})
    assert r["ok"] and r["reply"].startswith("$DMMSTATE,0,0")
    assert (await dev.call({"cmd": "query", "what": "upd"}))["reply"] == "$UPD,0,0,0,0"
    assert (await dev.call({"cmd": "query", "what": "flash"}))["error"] == "bad_request"
    n0 = len(rx(emu))
    for cmd in ("raw", "devshot", "flash", "update", "screenshot", "log"):
        r = await dev.call({"cmd": cmd, "raw": "UPD:BEGIN", "force": True})
        assert r["ok"] is False and r["error"] == "unsupported", (cmd, r)
    for cmd in ("shot", "SHOT", "save_device_screen"):
        assert (await dev.call({"cmd": cmd}))["error"] == "bad_request"
        assert (await dev.call({"cmd": "query", "what": cmd}))["error"] == "bad_request"
    assert len(rx(emu)) == n0


@pytest.mark.asyncio
async def test_save_device_screen_storage_error_keeps_acquiring(dev, emu):
    assert (await O2C23TDirect().save_device_screen())["error"] == "not_connected"
    await to_scope(dev)
    start = len(rx(emu))
    result = await dev.save_device_screen()
    assert not result["ok"] and result["error"] == "no_fs"
    frame = dev._snapshot()
    assert await until(lambda: dev._snapshot() is not frame)
    assert dev._current_mode() == "SCOPE" and rx(emu)[start:] == ["SHOT"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,error", [
    ("$SHOT,ERR,BUSY", "busy"), ("$SHOT,ERR", "no_confirm"), ("$SHOT,OKAY", "no_confirm"), (None, "timeout"),
])
async def test_save_device_screen_requires_fresh_confirmation(monkeypatch, reply, error):
    d = O2C23TDirect()
    sent = []

    async def send(cmd):
        sent.append(cmd)
        if reply:
            d._on_line(reply)

    monkeypatch.setattr(d, "_connected", lambda: True)
    monkeypatch.setattr(d, "_send", send)
    wait = d._wait_for
    monkeypatch.setattr(d, "_wait_for", lambda match, timeout: wait(match, 0.05))
    d._bind_loop()
    d._on_line("$SHOT,OK")  # already received, still queued on the loop
    result = await d.save_device_screen()
    assert not result["ok"] and result["error"] == error and result["message"]
    assert sent == ["SHOT"] and not d._waiters


@pytest.mark.asyncio
async def test_save_device_screen_serializes_with_writes(monkeypatch):
    d = O2C23TDirect()
    sent = []

    async def send(cmd):
        sent.append(cmd)
        if cmd == "VER?":
            d._on_line("$VER,2026.12.10-emu,HW4.0")

    monkeypatch.setattr(d, "_connected", lambda: True)
    monkeypatch.setattr(d, "_send", send)
    shot = asyncio.create_task(d.save_device_screen())
    await asyncio.sleep(0)
    query = asyncio.create_task(d.call({"cmd": "query", "what": "ver"}))
    await asyncio.sleep(0)
    assert sent == ["SHOT"] and not shot.done()
    d._on_line("$SHOT,OK")
    assert await shot == {"ok": True, "confirmed": True}
    assert (await query)["ok"] and sent == ["SHOT", "VER?"]


@pytest.mark.asyncio
async def test_writes_are_serialized(dev, emu):
    await dev.call({"cmd": "mode", "mode": "gen"})
    rs = await asyncio.gather(*[dev.call({"cmd": "gen", "action": "freq", "value": f}) for f in (100, 200, 300, 400)])
    assert [r["gen"]["freq_hz"] for r in rs] == [100, 200, 300, 400]
    sent = [l for l in rx(emu) if l.startswith("GEN:FREQ:") or l == "GEN:?"]
    assert sent[-8:] == ["GEN:FREQ:100", "GEN:?", "GEN:FREQ:200", "GEN:?", "GEN:FREQ:300", "GEN:?",
                         "GEN:FREQ:400", "GEN:?"]


# ---------------------------------------------------------------- port handling

@pytest.mark.asyncio
async def test_held_port_refused_then_retry(emu):
    port = emu["port"]
    assert PTY.match(port)
    holder = subprocess.Popen([sys.executable, "-I", "-c",
                               "import os,sys,time; fd=os.open(sys.argv[1], os.O_RDWR|os.O_NOCTTY); "
                               "print('held', flush=True); time.sleep(30)", port],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        assert holder.stdout.readline().strip() == b"held"
        d = O2C23TDirect()
        r = await d.connect(port)
        assert r["ok"] is False and r["error"] == "held" and r["cmd"] == "connect"
        assert f"(pid {holder.pid})" in r["held_by"] and str(holder.pid) in r["pids"]
        assert r["message"].endswith("; close it or press Retry") and "held by" in r["message"]
        assert d.info()["connected"] is False
        st = await d.call({"cmd": "status"})
        assert st["error"] == "not_connected" and st["app"]["port_held"]["pids"] == [str(holder.pid)]
        # never opened, nothing written (the holder did not set raw mode, so the pty echoes the
        # emulator's own $ lines back to it; those are not commands)
        assert [l for l in rx(emu) if not l.startswith("$")] == []
    finally:
        holder.kill()
        holder.wait()
    r = await d.connect(port)  # Retry
    assert r["ok"], r
    assert (await d.call({"cmd": "ping"}))["app"]["port_held"] is None
    await d.release()


@pytest.mark.asyncio
async def test_driver_holds_port_exclusively(dev, emu):
    # The driver holds an exclusive flock (and TIOCEXCL, which macOS ignores on ptys): a second
    # locking opener (pyserial exclusive, node-serialport's lock) is refused.
    import serial
    with pytest.raises(serial.SerialException):
        serial.Serial(emu["port"], 115200, exclusive=True).close()


@pytest.mark.asyncio
async def test_release_and_disconnect_event(dev, emu):
    r = await dev.release()
    assert r == {"ok": True, "cmd": "release", "released": emu["port"]}
    assert dev.info()["connected"] is False
    assert (await dev.call({"cmd": "status"}))["error"] == "not_connected"
    r = await dev.connect(emu["port"])
    assert r["ok"]
    emu["proc"].kill()  # unplug
    emu["proc"].wait()
    assert await until(lambda: any(e["type"] == "disconnected" for e in dev.events), 3.0)
    assert dev.info()["connected"] is False


@pytest.mark.asyncio
async def test_explicit_port_must_be_2c23t(monkeypatch):
    opened = []
    monkeypatch.setattr(O2C23TDirect, "_open", lambda self, p: opened.append(p))
    monkeypatch.setattr(o2c23t, "list_serial_ports", lambda: [
        {"device": "/dev/cu.usbmodem00012", "vid": 0x2E3C, "pid": 0x5720},
        {"device": "/dev/cu.usbserial-1", "vid": 0x1A86, "pid": 0x7523}])
    monkeypatch.setattr(o2c23t, "port_holders", lambda p: [])
    d = O2C23TDirect()
    for p in ("/dev/cu.usbserial-1", "/dev/tty.usbmodem00012", "/dev/cu.Bluetooth-Incoming-Port", "COM3"):
        r = await d.connect(p)
        assert r["ok"] is False and r["error"] == "not_2c23t", (p, r)
    assert opened == []


def test_select_port_pure():
    S = o2c23t.select_port
    two = {"device": "/dev/cu.usbmodem00012", "vid": 0x2E3C, "pid": 0x5720}
    assert S([two]) == {"ok": True, "port": "/dev/cu.usbmodem00012", "usb_id": "2E3C:5720"}
    assert S([]) ["error"] == "no_device"
    assert S([{"device": "/dev/cu.usbserial-1", "vid": 0x1A86, "pid": 0x7523}])["error"] == "no_device"
    # tty twin and string VID/PID forms
    assert S([two, {"device": "/dev/tty.usbmodem00012", "vid": "2e3c", "pid": "0x5720"}])["port"] == two["device"]
    assert S([{"device": "/dev/cu.usbmodem1", "vid": "2E3C", "pid": "5720"}])["ok"]
    amb = S([two, {"device": "/dev/cu.usbmodem2101", "vid": 0x2E3C, "pid": 0x5720}])
    assert amb["ok"] is False and amb["error"] == "ambiguous" and len(amb["candidates"]) == 2
    assert S([{"device": "/dev/cu.usbmodem9", "vid": 0x2E3C, "pid": 0x5721}])["error"] == "no_device"
    assert S([{"device": "/dev/cu.usbmodem9", "vid": None, "pid": None}])["error"] == "no_device"

    C = o2c23t.check_explicit_port
    assert C("/dev/ttys012", [])["emulator"] is True
    assert C("/dev/cu.usbmodem00012", [two]) == {"ok": True, "port": "/dev/cu.usbmodem00012",
                                                 "usb_id": "2E3C:5720", "emulator": False}
    assert C("/dev/cu.usbmodem00012", [])["error"] == "not_2c23t"
    assert C("/dev/ttyS0", [two])["error"] == "not_2c23t"
    assert C("/dev/ttys01x", [two])["error"] == "not_2c23t"


def test_parse_ioreg():
    txt = """+-o Root  <class IORegistryEntry>
  +-o USB Hub  <class IOUSBHostDevice>
  | {
  |   "idProduct" = 1
  |   "idVendor" = 1234
  | }
  | +-o 2C23T@00100000  <class IOUSBHostDevice>
  |   {
  |     "idProduct" = 22304
  |     "idVendor" = 11836
  |   }
  |   +-o IOUSBHostInterface@1  <class IOUSBHostInterface>
  |     +-o AppleUSBACMData  <class AppleUSBACMData>
  |       +-o IOSerialBSDClient  <class IOSerialBSDClient>
  |           "IOCalloutDevice" = "/dev/cu.usbmodem00012"
  |           "IODialinDevice" = "/dev/tty.usbmodem00012"
  +-o CH340  <class IOUSBHostDevice>
    {
      "idProduct" = 29987
      "idVendor" = 6790
    }
    +-o IOSerialBSDClient  <class IOSerialBSDClient>
        "IOCalloutDevice" = "/dev/cu.usbserial-1"
"""
    ports = o2c23t.parse_ioreg(txt)
    assert ports == [{"device": "/dev/cu.usbmodem00012", "vid": 0x2E3C, "pid": 0x5720},
                     {"device": "/dev/cu.usbserial-1", "vid": 0x1A86, "pid": 0x7523}]
    assert o2c23t.select_port(ports)["port"] == "/dev/cu.usbmodem00012"


# ---------------------------------------------------------------- pure maths (scope_math.js / scope_captures.js)

def test_scope_math_helpers():
    assert o2c23t.parse_vdiv_mv("20M") == 20 and o2c23t.parse_vdiv_mv("1V") == 1000
    assert o2c23t.parse_vdiv_mv("10V") == 10000 and o2c23t.parse_vdiv_mv("x") is None
    assert o2c23t.parse_timebase_ns("50N") == 50 and o2c23t.parse_timebase_ns("1M") == 1e6
    assert o2c23t.parse_timebase_ns("500U") == 5e5 and o2c23t.parse_timebase_ns("10S") == 1e10
    assert o2c23t.raw_to_mv(255, 1000) == raw_to_mv(255, 1000) == 127 * 1000 * 754 / 20000
    assert o2c23t.js_round(2.5) == 3 and o2c23t.js_round(-2.5) == -2
    snap = {"tb": "1U", "v1": "1V", "v2": "500M", "ch1En": True, "ch2En": False,
            "wave1": [128, 129, 100], "wave2": [1, 2, 3], "takenAt": 0}
    assert o2c23t.capture_to_csv(snap) == "Zeit_ns;CH1_mV\r\n0;0\r\n6000;37,7\r\n12000;-1055,6\r\n"
    ch = o2c23t.channel_data(snap)
    assert ch["ch1"]["volts"] == [0.0, 0.0377, -1.0556] and ch["ch2"]["enabled"] is False
    assert abs(ch["ch1"]["dt_s"] - 6e-6) < 1e-18
