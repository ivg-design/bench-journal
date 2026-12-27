"""One camera-free HTTP session using both direct drivers and only this test's PTYs."""
import asyncio
import csv
import re
import sys
from contextlib import ExitStack
from pathlib import Path

import pytest
import serial
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

import app
import extras
import session
from drivers import dps150, o2c23t
from emulators import dps150_emu, o2c23t_emu

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="direct drivers use macOS PTYs")


@pytest.fixture
def ports(monkeypatch, tmp_path):
    monkeypatch.setattr(app, "SESSIONS_DIR", str(tmp_path))
    monkeypatch.setattr(session, "SESSIONS_DIR", str(tmp_path))
    monkeypatch.setattr(extras, "SETTINGS_PATH", str(tmp_path / "settings.json"))

    def forbidden(*args):
        pytest.fail("the workflow must never enumerate hardware or fall back to an app bridge")

    monkeypatch.setattr(dps150, "list_serial_ports", forbidden)
    monkeypatch.setattr(o2c23t, "list_serial_ports", forbidden)
    monkeypatch.setattr(extras.Bridge, "__init__", forbidden)
    with ExitStack() as cleanup:
        dps_port, supply = dps150_emu.start_emulator(tmp_path / "supply.log")
        cleanup.callback(supply.stop)
        meter, o2_port = o2c23t_emu.start(tmp_path / "meter.log")
        cleanup.callback(o2c23t_emu.stop, meter)
        allowed = {"dps": dps_port, "o2": o2_port}
        assert dps_port != o2_port and all(re.fullmatch(r"/dev/ttys\d+", p) for p in allowed.values())
        serial_open = serial.Serial.open

        def open_pty(device):
            if device.port not in allowed.values():
                pytest.fail(f"refusing to open {device.port} outside the emulator pair")
            return serial_open(device)

        monkeypatch.setattr(serial.Serial, "open", open_pty)
        yield allowed


@pytest.mark.asyncio
async def test_direct_bench_session(ports, tmp_path):
    headers = {"Host": f"127.0.0.1:{app.PORT}", "X-Author": "workflow"}
    async with TestClient(TestServer(app.make_app())) as client:
        async def api(path, *, status=200, **payload):
            method = "GET" if path in ("state", "o2/measure") or path.startswith("events?") else "POST"
            async with client.request(method, "/api/" + path, headers=headers,
                                      json=payload if method == "POST" else None) as response:
                data = await response.json()
                assert response.status == status and data["ok"] is (status == 200), (path, data)
                return data

        async def wait_state(ready):
            # Exercise the real background pollers, without assuming their phase.
            async with asyncio.timeout(8):
                while not ready(state := await api("state")):
                    await asyncio.sleep(.1)
                return state

        for kind, port in ports.items():
            await api(f"{kind}/link/connect", port=port)
        state = await wait_state(lambda s: all(s[k]["connected"] for k in ports))
        for kind, port in ports.items():
            link = state["link"][kind]
            assert link["mode"] == "direct" and link["emulator"] and link["port"] == port
        assert state["camera_tabs"] == 0 and not state["o2_control"]
        work = (await api("session/start", name="Dual instrument workflow"))["session"]
        folder = tmp_path / work["id"]

        assert (await api("dps/set", status=409, v=25))["error"] == "guard_v"
        assert (await api("dps/set", v=5, i=.2))["output"] == "STOP"
        assert (await api("dps/on", status=409))["error"] == "no_confirmation"
        token = (await api("dps/prepare_on"))["token"]
        assert (await api("dps/on", token=token))["output"] == "RUN"
        assert (await api("o2/mode", status=403, mode="gen"))["error"] == "read_only"
        await api("o2/control", enabled=True)
        reading = (await api("o2/dmm", what="func", value="ACV"))["reading"]
        assert reading["unit"] == "V" and reading["value"] == pytest.approx(.707, abs=.01)
        state = await wait_state(lambda s: s["dps"]["status"]["output"] == "RUN"
                                 and s["o2"]["status"]["dmm"]["function"] == "ACV")
        # Independent simulated sources. The supply's 10-ohm load is current limited.
        dps = state["dps"]["status"]
        assert dps["mode"] == "CC" and (dps["vout"], dps["iout"]) == (2, .2)
        assert (await api("dps/off"))["output"] == "STOP"

        await api("o2/mode", mode="gen")
        await api("o2/gen", action="freq", value=2500)
        gen = (await api("o2/gen", action="run"))["gen"]
        assert gen["running"] and gen["freq_hz"] == 2500
        assert not (await api("o2/gen", action="stop"))["gen"]["running"]
        await api("o2/mode", mode="scope")
        await api("o2/scope", what="ch", ch=2, value=1)
        await wait_state(lambda s: (s["scope"] or {}).get("settings", {}).get("ch2_enabled"))
        live = (await api("o2/measure"))["measure"]
        assert live["ch1"]["calc"]["freq"] == pytest.approx(1000, rel=.01)
        assert live["ch2"]["enabled"]
        capture = await api("o2/capture", label="Two channels")
        png, trace = Path(capture["png"]), Path(capture["csv"])
        assert png.parent == trace.parent == (folder / "scope").resolve()
        with Image.open(png) as image:
            assert image.format == "PNG"
            image.verify()
        with trace.open() as f:
            samples = list(csv.DictReader(f, delimiter=";"))
        for ch in ("ch1", "ch2"):
            calc = capture["event"]["data"]["measure"][ch]["calc"]
            volts = [float(row[f"{ch.upper()}_mV"].replace(",", ".")) / 1000 for row in samples]
            assert len(volts) == calc["n"] == 300
            assert calc["vpp"] == pytest.approx(max(volts) - min(volts))

        await api("o2/scope", what="stop")
        await api("o2/mode", mode="dmm")
        await api("o2/dmm", what="func", value="DCV")
        await api("o2/control", enabled=False)
        idle = await wait_state(lambda s: s["scope"] is None and s["o2"]["status"]["mode"] == "DMM"
                                and s["dps"]["status"]["output"] == "STOP")
        assert not idle["o2_control"] and not idle["o2"]["status"]["gen"]["running"]
        counts = (await api("session/stop"))["session"]["counts"]
        assert counts["scope"] == 1 and counts["dps_rows"] and counts["dmm_rows"]
        events = (await api(f"events?id={work['id']}"))["events"]
        assert [e for e in events if e["type"] == "o2_capture"] == [capture["event"]]
        for kind, port in ports.items():
            assert (await api(f"{kind}/link/release"))["released"] == port
