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
        read=Mock(), write=Mock(side_effect=lambda fd, data: len(data)), set_blocking=Mock(), environ={},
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


@pytest.fixture
def uart(link):
    port = sys.modules["serial"].Serial
    line = port.return_value.__enter__.return_value
    line.fileno.return_value = 43
    line.write.side_effect = len
    link.os.fstat.return_value = SimpleNamespace(st_mode=stat.S_IFCHR, st_rdev=os.makedev(4, 0))
    yield line
    port.return_value.__exit__.assert_called_once()


def test_uart_identity_and_ssh_eof(link, uart):
    link.select.select.side_effect = [([0, 43], [], []), ([0], [], [])]
    link.os.read.side_effect = [b"VER?\n", b"$VER,1,2\n", b""]
    link.main(["serial"])
    sys.modules["serial"].Serial.assert_called_once_with(str(link.DEV / "ttyACM0"), 115200, timeout=0,
                                                         write_timeout=2, exclusive=True)
    link.fcntl.ioctl.assert_called_once_with(43, link.termios.TIOCEXCL)
    link.os.set_blocking.assert_called_once_with(1, False)
    uart.write.assert_called_once_with(b"VER?\n")
    assert link.os.write.call_args_list == [call(1, b"BJ-SCOPE 1 2-3.1:73\n"), call(1, b"$VER,1,2\n")]


def test_ssh_framing_and_usb_write_gap(link, uart):
    clock = Mock(return_value=0.0)

    def sleep(delay):
        clock.return_value += delay

    link.time = SimpleNamespace(monotonic=clock, sleep=sleep)
    writes = []

    def write(data):
        writes.append((clock(), data))
        return len(data)

    uart.write.side_effect = write
    link.select.select.return_value = ([0], [], [])
    link.os.read.side_effect = [b"\nVE", b"R?\nGEN:?\n\nSCOPE:TB:", b"+\nKEY:CH1_LONG\nSHO", b""]
    link.main(["serial"])
    assert writes == [(0, b"VER?\n"), (0.03, b"GEN:?\n"), (0.06, b"SCOPE:TB:+\n"), (0.09, b"KEY:CH1_LONG\n")]
    assert all(c.args[-1] is None for c in link.select.select.call_args_list)  # legacy client, no lease


def test_driver_command_syntax(link):
    commands = (
        b"VER? UPD? SHOT MODE:DMM MODE:DCV KEY:F2_LONG DMM:? DMM:HOLD:1 DMM:REL:0 "
        b"SCOPE:STATE? SCOPE:FREQ? SCOPE:RUN SCOPE:STOP SCOPE:AUTO SCOPE:TB:+ SCOPE:CH2:- "
        b"SCOPE:COUP:2,1 SCOPE:CH:1,0 SCOPE:TRIG:2,1,1,255 GEN:? GEN:DUTY:? GEN:RUN GEN:STOP "
        b"GEN:FREQ:2000000 GEN:AMP:33 GEN:WAVE:15 GEN:DUTY:99 GEN:SWEEP:2,9999,1000000,2000000 GEN:FM:0,0,10"
    )
    for cmd in commands.split():
        assert link.COMMAND.fullmatch(cmd) and len(cmd) < link.PACKET_BYTES


@pytest.mark.parametrize("chunks", [
    [b"VER?\r\n"], [b"GEN:\xff\n"], [b"SHOT\x00\n"], [b"BAD\n"], [b"MODE:NOT VALID\n"],
    [b"GEN:RUNGEN:STOP\n"], [b"SCOPE:TRIG:1,2\n"], [b"DMM:REL:\n"],
    [b"KEY:" + b"X" * 60], [b"KEY:" + b"X" * 59, b"Y\n"],
])
def test_reject_invalid_or_oversized_commands(link, uart, chunks):
    link.select.select.return_value = ([0], [], [])
    link.os.read.side_effect = chunks
    with pytest.raises(OSError, match="scope command"):
        link.main(["serial"])
    uart.write.assert_not_called()


def test_short_uart_write_is_not_retried(link, uart):
    link.select.select.return_value = ([0], [], [])
    link.os.read.return_value = b"SHOT\n"
    uart.write.side_effect = [2]
    with pytest.raises(OSError, match="Short scope write"):
        link.main(["serial"])
    uart.write.assert_called_once_with(b"SHOT\n")


def test_lease_only_client_input_renews_even_with_continuous_telemetry(link, uart):
    link.os.environ["BJ_SCOPE_LEASE"] = "1"
    clock = Mock(return_value=0.0)
    link.time = SimpleNamespace(monotonic=clock)
    events = iter([(20, [43]), (40, [0]), (70, [43]), (84, [43]), (85, [])])
    timeouts = []

    def select(read, write, errors, timeout):
        timeouts.append(timeout)
        clock.return_value, ready = next(events)
        return ready, [], []

    link.select.select.side_effect = select
    link.os.read.side_effect = [b"data", b"\n", b"data", b"data"]
    link.main(["serial"])
    assert timeouts == [45, 25, 45, 15, 1]
    assert link.os.write.call_args_list == [call(1, b"BJ-SCOPE 2 2-3.1:73\n")] + [call(1, b"data")] * 3
    uart.write.assert_not_called()


def test_expired_lease_discards_late_command(link, uart):
    link.os.environ["BJ_SCOPE_LEASE"] = "1"
    clock = Mock(return_value=0.0)
    link.time = SimpleNamespace(monotonic=clock)

    def wake_after_deadline(*args):
        clock.return_value = 46.0
        return [0, 43], [], []

    link.select.select.side_effect = wake_after_deadline
    link.os.read.return_value = b"SHOT\n"
    link.main(["serial"])
    link.os.read.assert_not_called()
    uart.write.assert_not_called()


def test_stalled_ssh_output_has_one_deadline_and_releases_tty(link, uart):
    clock = Mock(return_value=0.0)
    link.time = SimpleNamespace(monotonic=clock)
    link.os.write.side_effect = [len(b"BJ-SCOPE 1 2-3.1:73\n"), 1, BlockingIOError(), 1, BlockingIOError()]
    link.os.read.return_value = b"data"
    timeouts = []

    def select(read, write, errors, timeout):
        if read:
            return [43], [], []
        assert write == [1]
        timeouts.append(timeout)
        clock.return_value += 1.0
        return [], [1] if len(timeouts) == 1 else [], []

    link.select.select.side_effect = select
    with pytest.raises(OSError, match="SSH output stalled"):
        link.main(["serial"])
    assert timeouts == [2, 1]
    assert [c.args[1] for c in link.os.write.call_args_list[1:]] == [b"data", b"ata", b"ata", b"ta"]
    uart.write.assert_not_called()
