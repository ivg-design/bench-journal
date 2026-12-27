"""Synthetic USB metadata and a temporary folder only. Never enumerate hardware."""
import os
import plistlib
import struct
import subprocess

import pytest

import device_screen as screen

PORT = "/dev/cu.usbmodemTEST"
BMP = (struct.pack("<2sIHHI", b"BM", 153666, 0, 0, 66)
       + struct.pack("<IiiHHIIiiII", 40, 320, 240, 1, 16, 3, 153600, 2835, 0, 0, 0)
       + struct.pack("<III", 63488, 2016, 31) + bytes(153600))


@pytest.fixture(autouse=True)
def scope(monkeypatch, tmp_path):
    path = tmp_path / "NO NAME"
    path.mkdir()
    root = {"IOObjectClass": "IOUSBHostDevice", "idVendor": 0x2e3c, "idProduct": 0x5720,
            "IORegistryEntryID": 101, "IORegistryEntryChildren": [
                {"IOObjectClass": "IOMedia", "BSD Name": "disk7", "Whole": True},
                {"IORegistryEntryChildren": [{"IOCalloutDevice": PORT}]}]}
    info = {"DeviceIdentifier": "disk7", "BusProtocol": "USB", "Internal": False,
            "FilesystemType": "msdos", "MountPoint": str(path), "VolumeUUID": "test"}

    def metadata(args, **kwargs):
        assert kwargs["timeout"] <= 2 and kwargs["check"]
        if args == ("/usr/sbin/ioreg", "-a", "-l", "-r", "-n", "Runtime Storage"):
            result = [root]
        else:
            assert args == ("/usr/sbin/diskutil", "info", "-plist", "disk7")
            result = info
        return subprocess.CompletedProcess(args, 0, stdout=plistlib.dumps(result))

    monkeypatch.setattr(screen.subprocess, "run", metadata)
    monkeypatch.setattr(screen, "_VOLUMES", str(tmp_path))
    monkeypatch.setattr(os.path, "ismount", lambda p: p == str(path))
    return path, root, info


def test_fresh_image_only(scope):
    path, _, _ = scope
    (path / "IMG_99.BMP").write_bytes(BMP)
    token = screen.snapshot(PORT)
    assert token and screen.read_new(token) is None
    (path / "._IMG_01.BMP").write_bytes(b"ignored")
    (path / "img_01.bmp").write_bytes(BMP)
    assert screen.read_new(token) == BMP
    (path / "IMG_02.BMP").write_bytes(BMP)
    assert screen.read_new(token) is None


@pytest.mark.parametrize("payload", [BMP[:-1], BMP + b"x", b"XX" + BMP[2:],
                                     BMP[:18] + bytes(4) + BMP[22:], BMP[:54] + bytes(12) + BMP[66:]])
def test_reject_invalid_bmp(scope, payload):
    token = screen.snapshot(PORT)
    assert token
    (scope[0] / "IMG_01.BMP").write_bytes(payload)
    assert screen.read_new(token) is None


def test_reject_link(scope):
    path, _, _ = scope
    token = screen.snapshot(PORT)
    outside = path.parent / "elsewhere"
    outside.write_bytes(BMP)
    (path / "IMG_01.BMP").symlink_to(outside)
    assert screen.read_new(token) is None and screen.snapshot(PORT) is None


def test_must_share_usb_device(scope):
    _, root, _ = scope
    assert screen.snapshot("/dev/cu.another") is None
    children = root["IORegistryEntryChildren"]
    children[0] = {"IOObjectClass": "IOUSBHostDevice", "IORegistryEntryChildren": [children[0]]}
    assert screen.snapshot(PORT) is None


def test_ambiguous_or_wrong_hardware(scope):
    _, root, _ = scope
    root["IORegistryEntryChildren"].append({"IOObjectClass": "IOMedia", "BSD Name": "disk8"})
    assert screen.snapshot(PORT) is None
    root["IORegistryEntryChildren"].pop()
    root["idProduct"] += 1
    assert screen.snapshot(PORT) is None


@pytest.mark.parametrize("key,value", [("FilesystemType", "apfs"), ("MountPoint", ""),
                                       ("Internal", True), ("DeviceIdentifier", "disk8"),
                                       ("BusProtocol", "SATA"), ("VolumeUUID", "replaced")])
def test_revalidate_mount(scope, key, value):
    path, _, info = scope
    token = screen.snapshot(PORT)
    (path / "IMG_01.BMP").write_bytes(BMP)
    info[key] = value
    assert token and screen.read_new(token) is None


def test_reject_replug(scope):
    path, root, _ = scope
    token = screen.snapshot(PORT)
    (path / "IMG_01.BMP").write_bytes(BMP)
    root["IORegistryEntryID"] += 1
    assert token and screen.read_new(token) is None


def test_unavailable_metadata(monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("ioreg", 1.5)

    monkeypatch.setattr(screen.subprocess, "run", timeout)
    assert screen.snapshot(PORT) is None and screen.read_new(None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["off", "busy", "link_change", "refused", "saved", "stale",
                                      "remote", "no_storage", "usb_swap"])
async def test_camera_free_screen_api(scenario, scope, tmp_path, monkeypatch):
    """Exercise the HTTP handler and session import using a fake driver and mounted directory."""
    import asyncio
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from PIL import Image
    import app
    from api_body import BENCH
    from drivers.o2c23t import O2C23TDirect
    import session

    path, _, _ = scope
    (path / "IMG_01.BMP").write_bytes(BMP)
    driver = Mock(spec=O2C23TDirect)
    driver.info.return_value = {"port": PORT, "connected": True}
    if scenario in ("remote", "no_storage", "usb_swap"):
        driver.info.return_value = {"port": "ssh:2c23t", "connected": True, "mode": "bench", "usb_instance": "3-2:7"}
        def read_remote(identity, name=None):
            assert identity == "3-2:7"
            if scenario == "no_storage":
                raise OSError("No disk")
            if name is None:
                return b"IMG_01.BMP\nIMG_02.BMP\n" if driver.save_device_screen.await_count else b"IMG_01.BMP\n"
            assert name == "IMG_02.BMP"
            if scenario == "usb_swap":
                driver.info.return_value = {**driver.info.return_value, "usb_instance": "3-2:8"}
            return BMP
        monkeypatch.setattr(screen, "_bench_read", read_remote)
        monkeypatch.setattr(screen, "snapshot", lambda _: pytest.fail("Mac mount probe on bench PC path"))

    async def save():
        if scenario == "refused":
            return {"ok": False, "error": "busy", "message": "busy"}
        if scenario == "saved":
            (path / "IMG_02.BMP").write_bytes(BMP)
        return {"ok": True, "confirmed": True}

    driver.save_device_screen = AsyncMock(side_effect=save)
    s = session.Session.create("LCD", root=tmp_path / "sessions")
    bench = SimpleNamespace(o2=SimpleNamespace(backend=driver), o2_lock=asyncio.Lock(), control_epoch={"o2": 0},
                            o2_control=scenario != "off", capturing=int(scenario == "busy"), event=Mock(return_value=None),
                            ensure_session=Mock(return_value=s))
    req = SimpleNamespace(app={BENCH: bench}, can_read_body=False, headers={})
    if scenario == "link_change":
        def release(port):
            bench.control_epoch["o2"] += 1
        monkeypatch.setattr(screen, "snapshot", release)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    try:
        result = await app.api_o2_screen(req)
        res = json.loads(result.text)
        assert bench.capturing == int(scenario == "busy")
        assert driver.save_device_screen.await_count == int(scenario in {"saved", "stale", "refused", "remote", "usb_swap"})
        driver.release.assert_not_called()
        driver.connect.assert_not_called()
        if scenario in {"saved", "stale", "remote", "usb_swap"}:
            assert result.status == 200 and res["saved_on_device"]
            assert bench.event.call_args.args[0] == "o2_screen"
            if scenario in {"saved", "remote"}:
                with Image.open(res["png"]) as frame:
                    assert frame.format == "PNG" and frame.size == (320, 240)
            else:
                assert res["png"] is None
                bench.ensure_session.assert_not_called()
        else:
            assert not res["ok"] and result.status == (403 if scenario == "off" else 409)
    finally:
        s.close()


@pytest.mark.parametrize("after", [b"", b"IMG_02.BMP\n", b"IMG_01.BMP\nIMG_02.BMP\nIMG_03.BMP\n",
                                  b"IMG_01.BMP\n", b"IMG_01.BMP\n../IMG_02.BMP\n", b"IMG_01.BMP\nIMG_01.BMP\n"])
def test_remote_refuses_ambiguous_directories(monkeypatch, after):
    listing = iter([b"IMG_01.BMP\n", after])
    monkeypatch.setattr(screen, "_bench_read", lambda identity, name=None: next(listing))
    token = screen.bench_snapshot("1-2:3")
    assert token and screen.read_new(token) is None


def test_remote_ties_listing_to_uart(monkeypatch):
    from types import SimpleNamespace
    from drivers import bench_serial
    monkeypatch.setattr(bench_serial, "ssh_command", lambda *args: ["fake"])
    reply = b"BJ-SCOPE 1 1-2:4\nIMG_01.BMP\n"
    monkeypatch.setattr(screen.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=reply))
    assert screen.bench_snapshot("1-2:3") is None
    assert screen.bench_snapshot("1-2:4").names == {"IMG_01.BMP"}
