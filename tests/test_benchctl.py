"""Run the actual benchctl entry point with an in-memory HTTP transport."""
import io
import json
import runpy
import shlex
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest


CLI = Path(__file__).resolve().parents[1] / "bin" / "benchctl"
PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic frame"


@pytest.fixture
def cli(monkeypatch, capsys):
    monkeypatch.setenv("BENCH_AUTHOR", "test")
    monkeypatch.setenv("BENCH_URL", "http://bench.invalid/")

    def run(command, *replies, code=0, as_json=True):
        requests = []

        def urlopen(req, timeout):
            index = len(requests)
            requests.append((req.method, req.selector, json.loads(req.data) if req.data else None))
            assert index < len(replies), f"unexpected request {req.selector}"
            reply = replies[index]
            if isinstance(reply, Exception):
                raise reply
            status, body, headers = reply if isinstance(reply, tuple) else (200, reply, {})
            data = io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())
            if status >= 400:
                raise urllib.error.HTTPError(req.full_url, status, "test", headers, data)
            data.status, data.headers = status, headers
            return data

        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        monkeypatch.setattr(sys, "argv", [str(CLI), *(["--json"] if as_json else []), *shlex.split(command)])
        actual = 0
        try:
            runpy.run_path(str(CLI), run_name="__main__")
        except SystemExit as exc:
            actual = exc.code
        out, err = capsys.readouterr()
        assert actual == code, (out, err)
        assert len(requests) == len(replies)
        if as_json:
            assert out.count("\n") == 1 and not err
            return json.loads(out), requests
        return (out, err), requests

    return run


@pytest.mark.parametrize("command", [
    "dps on --y", "dps on --yes", "dps on --yes-output", "dps on --yes-output-on --v 1",
    "dps on --yes-output-on off", "dps set --v invalid", "dps set", "dps metering maybe",
    "meter control", "meter scope trig --level free", "meter scope trig --mode rise",
    "meter dmm rel", "meter dmm hold", "meter scope run stop", "meter gen run stop",
    "dps set unexpected --v 12", "dps device volume 1 0", "meter mode gen dmm",
    "scope overlay add arrow", "scope overlay clear --only ''", "scope calibration recompute --ids ''",
    "scope cal use ''", "scope cal delete foo bar", "session stop wrong-id", "checklist note A2",
    "checklist reading B1 iset --live --value 1", "checklist reading B1 iset",
    "scope follow off on", "chart hold dps unknown", "project use", "project use ''",
])
def test_usage_errors_never_send_a_command(cli, command):
    assert cli(command, code=2)[0]["error"] == "usage"


def test_dps_on_requires_full_flag_fresh_readback_and_token(cli):
    assert cli("dps on", code=1)[0]["error"] == "needs_flag"
    prepared = {"ok": True, "token": "fresh", "status": {"emulator": True, "vset": 5, "iset": 0.3}}
    command = "dps on --yes-output-on"
    for field in ("token", "status"):
        assert cli(command, {**prepared, field: None}, code=1)[0]["error"] == "bad_response"
    bad = {**prepared, "status": {"vset": float("nan"), "iset": 0.3}}
    assert cli(command, bad, code=1)[0]["error"] == "bad_response"
    refusal = {"ok": False, "error": "changed", "message": "setpoints changed"}
    assert cli(command, (409, refusal, {}), code=1)[0] == refusal
    result, requests = cli(command, prepared, (409, refusal, {}), code=1)
    assert result == refusal
    assert requests == [
        ("POST", "/api/dps/prepare_on", {"author": "test"}),
        ("POST", "/api/dps/on", {"token": "fresh", "author": "test"}),
    ]
    (out, err), _ = cli(command, prepared, {"ok": True, "status": prepared["status"]}, as_json=False)
    assert out == "output ON at 5 V / 0.3 A (emulator)\n" and not err
    real = {**prepared, "status": {"vset": 5, "iset": 0.3, "port": "mock-port", "emulator": False}}
    (_, err), _ = cli(command, real, (409, refusal, {}), code=1, as_json=False)
    assert "WARNING: REAL SUPPLY mock-port: Vset 5 V, Iset 0.3 A" in err


def test_nonfinite_setpoints_do_not_reach_the_server(cli):
    assert cli("dps set --v nan", code=1)[0]["error"] == "range"


@pytest.mark.parametrize("command", ["scope calibration show missing", "marker list", "dps status", "checklist show"])
def test_refusals_skip_success_formatting(cli, command):
    refusal = {"ok": False, "error": "not_found", "message": "not available"}
    assert cli(command, (404, refusal, {}), code=1)[0] == refusal
    assert cli(command, refusal, code=1, as_json=False)[0] == ("", "refused: not_found: not available\n")


def test_transport_failures(cli):
    assert cli("status", b"not JSON", code=1)[0]["error"] == "bad_response"
    assert cli("status", (500, {"ok": True}, {}), code=1)[0]["error"] == "http_500"
    assert cli("status", urllib.error.URLError("offline"), code=3)[0]["error"] == "server_not_running"


def test_disconnected_and_unavailable_readings(cli):
    disconnected = {"connected": False, "error": "starting"}
    state = {"ok": True, "o2": disconnected, "dps": disconnected}
    for command in ("dps protections", "dps presets", "dps preset load 1", "meter dmm read"):
        assert cli(command, state, code=1)[0]["error"] == "starting"
    for status in ({"dmm": None}, {"mode": "SCOPE", "dmm": {"value": 42}},
                   {"mode": "DMM", "dmm": {"value": 42, "age_ms": 5000}}):
        state["o2"] = {"connected": True, "status": status}
        assert cli("meter dmm read", state, code=1)[0]["error"] == "no_data"
    assert cli("meter gen", {"ok": True, "readback": False, "gen": None}, code=1)[0]["error"] == "no_readback"


def test_valid_instrument_commands(cli):
    status = {"mode": "DMM", "dmm": {"value": 0, "function": "DCV", "unit": "V"}}
    state = {"ok": True, "o2": {"connected": True, "status": status}}
    assert cli("meter status", state)[0]["ok"] is True
    assert cli("meter dmm read", state)[0]["dmm"]["value"] == 0
    _, requests = cli("meter scope trig --mode normal --src 1 --edge rise --level 140", {"ok": True})
    assert requests[0][2] == {"author": "test", "what": "trig", "mode": 1, "src": 1, "edge": 0, "level": 140}


def test_checklist_reading_source_is_explicit(cli):
    for flags, fields in (("--live", {"source": "live"}), ("--value 0 --unit V", {"source": "manual", "value": 0, "unit": "V"})):
        _, requests = cli(f"checklist reading B1 vset {flags}", {"ok": True})
        assert requests[0][2] == {"author": "test", "step": "B1", "check": "vset", **fields}


def test_scope_point_preserves_server_ttl_default_and_overlay_filter(cli):
    command = "scope point --x 0 --y 1"
    assert "ttl" not in cli(command, {"ok": True})[1][0][2]
    assert cli(command + " --ttl 8", {"ok": True})[1][0][2]["ttl"] == 8
    _, requests = cli("scope overlay list --only 'a & b'", {"ok": True, "items": []})
    assert requests[0][1] == "/api/scope/overlays?author=a+%26+b"


def test_frame_only_writes_successful_png_with_valid_metadata(cli, tmp_path):
    out = tmp_path / "frame.png"
    out.write_bytes(b"original")
    command = f"scope frame -o {shlex.quote(str(out))}"
    for reply in ((500, PNG, {}), b"<html>", {"ok": True}, (200, PNG, {"X-Frame-Meta": "bad"})):
        cli(command, reply, code=1)
        assert out.read_bytes() == b"original"
    result, _ = cli(command, (200, PNG, {"X-Frame-Meta": '{"w": 1280}'}))
    assert result["w"] == 1280 and out.read_bytes() == PNG


def test_instrument_session_only_starts_a_checklist(cli):
    for args, expected in [("", "Instrument checks"), (" bench 2", "bench 2")]:
        _, requests = cli("session instruments" + args, {"ok": True, "session": {"folder": "test"}})
        assert requests == [("POST", "/api/session/start",
                             {"author": "test", "name": expected, "checklist": "instruments"})]
