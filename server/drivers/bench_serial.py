"""The direct 2C23T driver's serial interface over a single operator-configured SSH link."""
import fcntl
import json
import os
from pathlib import Path
import re
import select
import stat
import struct
import subprocess
import termios
import threading
import time


PORT = "ssh:2c23t"
_SCREENSHOT = re.compile(r"IMG_(?:0[1-9]|[1-9][0-9])\.BMP", re.I | re.ASCII)
_HELLO_TIMEOUT = 8.0
_WRITE_TIMEOUT = 2.0
_RENEW_S = 10.0


def _trusted_file(path: Path):
    meta = path.stat()
    if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o022:
        raise PermissionError("Scope SSH settings must be regular files writable only by their owner")


def ssh_command(action: str, filename: str | None = None) -> list[str]:
    """Only fixed words and an optional OpenScope filename can reach the remote shell."""
    if action == "read":
        if not isinstance(filename, str) or not _SCREENSHOT.fullmatch(filename):
            raise ValueError("Invalid scope screenshot name")
    elif action not in ("serial", "list") or filename is not None:
        raise ValueError("Invalid scope action")

    path = Path.home() / ".config" / "bench-journal" / "scope-ssh.json"
    _trusted_file(path)
    settings = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(settings, dict):
        raise ValueError("Invalid scope SSH settings")
    host, config = settings.get("host"), settings.get("config")
    if not isinstance(host, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,252}", host):
        raise ValueError("Invalid scope SSH alias")
    if not isinstance(config, str) or not Path(config).is_absolute():
        raise ValueError("Scope SSH config requires an absolute path")
    _trusted_file(Path(config))
    return [
        "/usr/bin/ssh", "-F", config, "-T", "-a", "-x",
        "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
        "-o", "ClearAllForwardings=yes", "-o", "ControlPath=none",
        "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
        host, *(["env", "BJ_SCOPE_LEASE=1"] if action == "serial" else []),
        "python3", "-I", ".local/lib/bench-journal/scope_link.py", action,
    ] + ([filename] if filename else [])


class BenchSerial:
    def __init__(self, port: str):
        if port != PORT:
            raise ValueError("Invalid remote scope port")
        self._reading = threading.Lock()
        self._writing = threading.Lock()
        self._closed = False
        self._proc = subprocess.Popen(ssh_command("serial"), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, bufsize=0)
        try:
            os.set_blocking(self._proc.stdin.fileno(), False)
            self.identity = self._handshake()
            self._renew_at = time.monotonic() + _RENEW_S
        except BaseException:
            self.close()
            raise

    def _handshake(self) -> str:
        # Read only through the first newline. Telemetry may arrive in the same packet.
        deadline = time.monotonic() + _HELLO_TIMEOUT
        line = bytearray()
        while len(line) < 64:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self._proc.stdout], [], [], remaining)[0]:
                raise TimeoutError("Scope SSH handshake timed out")
            byte = self._proc.stdout.read(1)
            line += byte
            if not byte or byte == b"\n":
                break
        match = re.fullmatch(rb"BJ-SCOPE ([12]) ([0-9]+-[0-9]+(?:\.[0-9]+)*:[0-9]+)\n", line)
        if not match:
            raise OSError("Scope SSH link failed to identify the 2C23T")
        self.leased = match[1] == b"2"
        return match[2].decode("ascii")

    @property
    def is_open(self) -> bool:
        return not self._closed and self._proc.poll() is None

    @property
    def in_waiting(self) -> int:
        with self._reading:
            if self._closed:
                raise OSError("Scope SSH link closed")
            return struct.unpack("i", fcntl.ioctl(self._proc.stdout, termios.FIONREAD, bytes(4)))[0]

    def read(self, n: int) -> bytes:
        if n < 0:
            raise ValueError("Negative read size")
        # The reader runs even with no telemetry. Only the v2 helper consumes
        # a blank line locally, keeping idle sessions alive without USB traffic.
        if self.leased and time.monotonic() >= self._renew_at:
            self.write(b"\n")
            self._renew_at = time.monotonic() + _RENEW_S
        try:
            with self._reading:
                if self._closed:
                    raise OSError("Scope SSH link closed")
                if not n or not select.select([self._proc.stdout], [], [], 0.1)[0]:
                    return b""
                data = self._proc.stdout.read(n)
                if not data:
                    raise OSError("Scope SSH link lost")
                return data
        except OSError:
            self.close()
            raise

    def write(self, data: bytes) -> int:
        try:
            with self._writing:
                if not self.is_open:
                    raise OSError("Scope SSH link closed")
                deadline = time.monotonic() + _WRITE_TIMEOUT
                pending = memoryview(data)
                while pending:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([], [self._proc.stdin], [], remaining)[1]:
                        raise TimeoutError("Scope SSH write timed out")
                    sent = self._proc.stdin.write(pending)
                    if sent:
                        pending = pending[sent:]
                return len(data)
        except OSError:
            self.close()
            raise

    def flush(self):
        # Unbuffered pipes. A device reply is still required to confirm receipt.
        if not self.is_open:
            raise OSError("Scope SSH link closed")

    def close(self):
        # Prevent new work before waiting for either bounded I/O operation.
        self._closed = True
        with self._reading, self._writing:
            proc = self._proc
            proc.stdin.close()
            proc.stdout.close()
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
