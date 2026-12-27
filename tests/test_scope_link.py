"""Linux scope endpoint with a temporary sysfs tree and fake descriptors, UART and mtools."""
import importlib.util
import os
from pathlib import Path
import stat
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest


def _attrs(node, **attrs):
    node.mkdir(parents=True, exist_ok=True)
    for key, value in attrs.items():
        (node / key).write_text(f"{value}\n", encoding="ascii")
    return node


def _scope(root, port, index):
    usb = _attrs(root / "devices" / port, idVendor="2e3c", idProduct="5720", product="Runtime Storage", devnum=73)
    tty = _attrs(root / "tty" / f"ttyACM{index}", dev=f"4:{index}")
    (tty / "device").symlink_to(_attrs(usb / f"{port}:1.0"))
    return tty, usb


def _disk(root, usb, name):
    drive = _attrs(usb / "storage" / name, dev="8:0", removable=1, size=16384)
    _attrs(drive / "device", model="W25Q RAW FLASH ")
    disk = root / "block" / name
    disk.symlink_to(drive)
    return disk


@pytest.fixture
def link(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "scripts" / "bench" / "scope_link.py"
    spec = importlib.util.spec_from_file_location("scope_link", script)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    helper.SYS = tmp_path / "sys"
    helper.DEV = tmp_path / "dev"
    (helper.SYS / "block").mkdir(parents=True)
    _, usb = _scope(helper.SYS, "2-3.1", 0)
    _disk(helper.SYS, usb, "sda")

    # Replace module references here so pytest itself can still access normal files.
    helper.os = SimpleNamespace(
        O_RDONLY=os.O_RDONLY, O_EXCL=os.O_EXCL, O_NOFOLLOW=os.O_NOFOLLOW, O_NONBLOCK=os.O_NONBLOCK,
        major=os.major, minor=os.minor, open=Mock(return_value=42), close=Mock(),
        fstat=Mock(return_value=SimpleNamespace(st_mode=stat.S_IFBLK, st_rdev=os.makedev(8, 0))),
        read=Mock(), write=Mock(side_effect=lambda fd, data: len(data)),
    )
    helper.subprocess = SimpleNamespace(check_output=Mock(return_value=b""))
    helper.fcntl = SimpleNamespace(ioctl=Mock())
    helper.select = SimpleNamespace(select=Mock())
    monkeypatch.setitem(sys.modules, "serial", SimpleNamespace(Serial=MagicMock()))
    return helper


@pytest.mark.parametrize("key,value", [("idVendor", "ffff"), ("idProduct", "0001"), ("product", "Bootloader")])
def test_wrong_instrument(link, key, value):
    _, usb, _ = link.device()
    _attrs(usb, **{key: value})
    with pytest.raises(OSError, match="Expected one"):
        link.main(["list"])
    link.os.open.assert_not_called()


def test_ambiguous_instrument(link):
    _scope(link.SYS, "2-4", 1)
    with pytest.raises(OSError, match="Expected one"):
        link.main(["serial"])
    sys.modules["serial"].Serial.assert_not_called()


@pytest.mark.parametrize("key,value", [("size", "1"), ("removable", "0"), ("model", "Other drive")])
def test_unexpected_drive(link, key, value):
    disk = link.SYS / "block" / "sda"
    _attrs(disk / "device" if key == "model" else disk, **{key: value})
    with pytest.raises(OSError, match="Unexpected scope drive"):
        link.main(["list"])
    link.os.open.assert_not_called()


def test_only_one_whole_disk_under_same_usb(link):
    _, usb, _ = link.device()
    _disk(link.SYS, usb.parent / "2-4", "sdb")
    second = _disk(link.SYS, usb, "sdc")
    with pytest.raises(OSError, match="media unavailable"):
        link.storage(usb)
    _attrs(second, partition=1)
    assert link.storage(usb) == link.SYS / "block" / "sda"
    (link.SYS / "block" / "sda").unlink()
    with pytest.raises(OSError, match="media unavailable"):
        link.storage(usb)


@pytest.mark.parametrize("read", [False, True])
def test_read_only_media_and_exact_response(link, read):
    if read:
        args = ["read", "IMG_01.BMP"]
        response = expected = b"BM" + bytes(link.BMP_SIZE - 2)
        command = ["/usr/bin/mtype", "-i", "/proc/self/fd/42", "::/IMG_01.BMP"]
    else:
        args = ["list"]
        response = (b"::/IMG_99.BMP\n::/CONFIG.INI\n::/IMG_00.BMP\n::/img_01.bmp\n::/IMG_100.BMP\n"
                    b"::/sub/IMG_02.BMP\n::/IMG_03.BMP.bak\nIMG_04.BMP\n")
        expected = b"IMG_01.BMP\nIMG_99.BMP\n"
        command = ["/usr/bin/mdir", "-b", "-i", "/proc/self/fd/42", "::/"]
    link.subprocess.check_output.return_value = response
    link.main(args)
    link.os.open.assert_called_once_with(link.DEV / "sda", os.O_RDONLY | os.O_EXCL | os.O_NOFOLLOW | os.O_NONBLOCK)
    link.subprocess.check_output.assert_called_once_with(command, pass_fds=(42,), timeout=3, env={"LC_ALL": "C"})
    link.os.close.assert_called_once_with(42)
    link.os.write.assert_called_once_with(1, b"BJ-SCOPE 1 2-3.1:73\n" + expected)


@pytest.mark.parametrize("args", [["write", "IMG_01.BMP"], ["list", "sda"], ["read", "CONFIG.INI"],
                                  ["read", "../IMG_01.BMP"], ["read", "IMG_01.BMP;id"], ["read", "IMG_00.BMP"]])
def test_invalid_actions_never_open_media(link, args):
    with pytest.raises(SystemExit):
        link.main(args)
    link.os.open.assert_not_called()
    link.subprocess.check_output.assert_not_called()


@pytest.mark.parametrize("args,payload", [(["list"], b"::/img_01.bmp\n::/IMG_01.BMP\n"),
                                          (["read", "IMG_01.BMP"], b"BM"), (["read", "IMG_01.BMP"], bytes(153666))])
def test_invalid_data_closes_without_sending(link, args, payload):
    link.subprocess.check_output.return_value = payload
    with pytest.raises(OSError):
        link.main(args)
    link.os.close.assert_called_once_with(42)
    link.os.write.assert_not_called()


@pytest.mark.parametrize("mode,minor", [(stat.S_IFCHR, 0), (stat.S_IFBLK, 1)])
def test_disk_fd_must_match_sysfs(link, mode, minor):
    link.os.fstat.return_value = SimpleNamespace(st_mode=mode, st_rdev=os.makedev(8, minor))
    with pytest.raises(OSError, match="USB node changed"):
        link.main(["list"])
    link.subprocess.check_output.assert_not_called()
    link.os.close.assert_called_once_with(42)
    link.os.write.assert_not_called()


def test_replug_during_read_discards_result(link):
    _, usb, _ = link.device()

    def replace_device(*args, **kwargs):
        _attrs(usb, devnum=74)
        return b"::/IMG_01.BMP\n"

    link.subprocess.check_output.side_effect = replace_device
    with pytest.raises(OSError, match="USB device changed"):
        link.main(["list"])
    link.os.close.assert_called_once_with(42)
    link.os.write.assert_not_called()


def test_uart_identity_and_ssh_eof(link):
    port = sys.modules["serial"].Serial
    line = port.return_value.__enter__.return_value
    line.fileno.return_value = 43
    link.os.fstat.return_value = SimpleNamespace(st_mode=stat.S_IFCHR, st_rdev=os.makedev(4, 0))
    link.select.select.side_effect = [([0, 43], [], []), ([0], [], [])]
    link.os.read.side_effect = [b"VER?\n", b"$VER,1,2\n", b""]
    link.main(["serial"])
    port.assert_called_once_with(str(link.DEV / "ttyACM0"), 115200, timeout=0, write_timeout=2, exclusive=True)
    link.fcntl.ioctl.assert_called_once_with(43, link.termios.TIOCEXCL)
    line.write.assert_called_once_with(b"VER?\n")
    assert link.os.write.call_args_list == [call(1, b"BJ-SCOPE 1 2-3.1:73\n"), call(1, b"$VER,1,2\n")]
    port.return_value.__exit__.assert_called_once()
