"""Exercise real pipes, including timeout and EOF, without an SSH client or instrument."""
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from drivers import bench_serial as link


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    config = tmp_path / "ssh config"
    config.touch(mode=0o600)
    path = tmp_path / ".config" / "bench-journal" / "scope-ssh.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"host": "lab-pc.local", "config": str(config)}))
    path.chmod(0o600)
    return path, config


def test_command(settings):
    _, config = settings
    for action, filename in (("serial", None), ("list", None), ("read", "IMG_01.BMP"), ("read", "img_99.bmp")):
        cmd = link.ssh_command(action, filename)
        assert cmd[:3] == ["/usr/bin/ssh", "-F", str(config)]
        assert {"-T", "-a", "-x", "BatchMode=yes", "StrictHostKeyChecking=yes",
                "ClearAllForwardings=yes", "ConnectTimeout=5", "ServerAliveInterval=5"} <= set(cmd)
        assert cmd[cmd.index("lab-pc.local"):] == [
            "lab-pc.local", *(["env", "BJ_SCOPE_LEASE=1"] if action == "serial" else []),
            "python3", "-I", ".local/lib/bench-journal/scope_link.py", action,
        ] + ([filename] if filename else [])


def test_only_fixed_actions_and_port(settings, monkeypatch):
    monkeypatch.setattr(link.subprocess, "Popen", lambda *a, **kw: pytest.fail("Unexpected subprocess"))
    with pytest.raises(ValueError):
        link.BenchSerial("ssh:some-other-host")
    for action, name in (("read", None), ("serial", "IMG_01.BMP"), ("list", ""), ("shell", None),
                         ("read", "../IMG_01.BMP"), ("read", "IMG_01.BMP\n"), ("read", "IMG_00.BMP"),
                         ("read", "IMG_01.BMP;id"), ("read", "IMG_100.BMP")):
        with pytest.raises(ValueError):
            link.ssh_command(action, name)


def test_invalid_or_untrusted_settings(settings):
    path, config = settings
    for host in ("-option", "user@host", "host name", "host\n", "host;id", "", None):
        path.write_text(json.dumps({"host": host, "config": str(config)}))
        with pytest.raises(ValueError):
            link.ssh_command("serial")
    path.write_text(json.dumps({"host": "lab", "config": "relative"}))
    with pytest.raises(ValueError):
        link.ssh_command("serial")
    path.write_text(json.dumps({"host": "lab", "config": str(config)}))
    for file in (config, path):
        file.chmod(0o666)
        with pytest.raises(PermissionError):
            link.ssh_command("serial")
        file.chmod(0o600)


@pytest.fixture
def child(settings, monkeypatch):
    popen = subprocess.Popen
    children = []

    def simulate(script):
        def launch(argv, **options):
            assert argv == link.ssh_command("serial")
            proc = popen([sys.executable, "-I", "-c", "import os, time\n" + script], **options)
            children.append(proc)
            return proc

        monkeypatch.setattr(link.subprocess, "Popen", launch)
        return link.BenchSerial(link.PORT)

    yield simulate
    for proc in children:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
            pytest.fail("Leaked scope subprocess")
        assert proc.stdout.closed and proc.stdin.closed


def test_duplex_and_close(child):
    serial = child(r"""
os.write(1, b'BJ-SCOPE 1 2-3.1.4:73\n\x00\xff\n')
while data := os.read(0, 4096):
    os.write(1, data)
""")
    assert serial.is_open and serial.identity == "2-3.1.4:73"
    assert serial.in_waiting == 3
    assert serial.read(1) == b"\x00"
    assert serial.read(8) == b"\xff\n"
    assert serial.read(1) == b"" and serial.is_open
    with ThreadPoolExecutor(max_workers=2) as pool:
        received = pool.submit(serial.read, 128)
        assert serial.write(b"VER?\n") == 5
        serial.flush()
        assert received.result(timeout=1) == b"VER?\n"
        list(pool.map(lambda _: serial.close(), range(2)))
    assert not serial.is_open
    with pytest.raises(OSError):
        serial.write(b"VER?\n")
    with pytest.raises(OSError):
        serial.read(1)


@pytest.mark.parametrize("version", [1, 2])
def test_only_v2_renews_the_remote_lease(child, version):
    serial = child(f"os.write(1, b'BJ-SCOPE {version} 2-3:73\\n')\n" + r"""
while data := os.read(0, 4096):
    os.write(1, data)
""")
    try:
        assert serial.leased == (version == 2) and serial.identity == "2-3:73"
        serial._renew_at = 0
        assert serial.read(1) == (b"\n" if version == 2 else b"")
        assert serial.read(1) == b""
    finally:
        serial.close()


@pytest.mark.parametrize("banner", [b"", b"BJ-SCOPE 1 2-3:73", b"BJ-SCOPE 3 2-3:73\n",
                                    b"BJ-SCOPE 1 2-3:/dev/path\n", b"x" * 128])
def test_reject_bad_handshake(child, banner):
    with pytest.raises(OSError, match="identify"):
        child(f"os.write(1, {banner!r})")


def test_handshake_timeout(child, monkeypatch):
    monkeypatch.setattr(link, "_HELLO_TIMEOUT", 0.1)
    with pytest.raises(TimeoutError, match="handshake"):
        child("os.write(1, b'BJ-SCOPE 1 2-3:73')\ntime.sleep(10)")


def test_eof_is_a_disconnect(child):
    serial = child(r"os.write(1, b'BJ-SCOPE 1 2-3:73\n')")
    with pytest.raises(OSError, match="lost"):
        serial.read(1)
    assert not serial.is_open


def test_stalled_write_kills_child(child, monkeypatch):
    monkeypatch.setattr(link, "_WRITE_TIMEOUT", 0.1)
    serial = child("os.write(1, b'BJ-SCOPE 1 2-3:73\\n')\ntime.sleep(10)")
    with pytest.raises(TimeoutError, match="write"):
        serial.write(bytes(4 * 1024 * 1024))
    assert not serial.is_open


def test_close_reaps_unresponsive_child(child):
    serial = child(r"""
import signal
signal.signal(signal.SIGTERM, signal.SIG_IGN)
os.write(1, b'BJ-SCOPE 1 2-3:73\n')
time.sleep(10)
""")
    serial.close()
    assert not serial.is_open
