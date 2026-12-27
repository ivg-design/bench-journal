#!/usr/bin/env python3
"""Linux endpoint for the Bench Journal 2C23T driver. Runs as the SSH user on demand."""
import fcntl
import os
from pathlib import Path
import re
import select
import stat
import subprocess
import sys
import termios
import time

SYS = Path("/sys/class")
DEV = Path("/dev")
NAME = re.compile(r"IMG_(?:0[1-9]|[1-9][0-9])\.BMP", re.I | re.ASCII)
BMP_SIZE = 66 + 320 * 240 * 2
LEASE_S = 45.0
OUTPUT_TIMEOUT_S = 2.0
WRITE_GAP_S = 0.030
PACKET_BYTES = 64  # includes the terminating LF
# Validate command syntax before forwarding. The driver checks key names, modes and value ranges.
COMMAND = re.compile(
    rb"VER\?|UPD\?|SHOT|(?:MODE|KEY):[A-Z][A-Z0-9_]*"
    rb"|DMM:(?:\?|(?:HOLD|REL):[01])"
    rb"|SCOPE:(?:STATE\?|FREQ\?|RUN|STOP|AUTO|(?:TB|CH[12]):[+-]|(?:COUP|CH):[12],[01]|TRIG:[0-3],[12],[01],\d+)"
    rb"|GEN:(?:\?|DUTY:\?|RUN|STOP|(?:FREQ|AMP|DUTY|WAVE):\d+|SWEEP:\d+,\d+,\d+,\d+|FM:\d+,\d+,\d+)"
)


def require(ok, message):
    if not ok:
        raise OSError(message)


def attr(node, key):
    return (node / key).read_text(encoding="ascii").strip()


def device():
    """Choose a unique runtime CDC interface, never a bootloader, other instrument or PTY."""
    matches = []
    for tty in (SYS / "tty").glob("ttyACM[0-9]*"):
        usb = (tty / "device").resolve(strict=True).parent
        if ((usb / "idVendor").exists() and attr(usb, "idVendor") == "2e3c"
                and attr(usb, "idProduct") == "5720" and attr(usb, "product") == "Runtime Storage"):
            matches.append((tty, usb))
    require(len(matches) == 1, "Expected one OpenScope USB device on the bench PC")
    tty, usb = matches[0]
    return tty, usb, f"{usb.name}:{int(attr(usb, 'devnum'))}"


def check_fd(fd, node, kind):
    info = os.fstat(fd)
    require(kind(info.st_mode) and f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}" == attr(node, "dev"),
            "USB node changed")


def forward(target, data, *, deadline=None):
    while data:
        if deadline is not None:
            require(time.monotonic() < deadline, "Scope SSH output stalled")
        try:
            sent = os.write(target, data)
        except BlockingIOError:
            if deadline is None:
                raise
            remaining = deadline - time.monotonic()
            require(remaining > 0 and select.select([], [target], [], remaining)[1], "Scope SSH output stalled")
            continue
        require(sent > 0, "Short write")
        data = data[sent:]


def serial_link(tty, usb, identity):
    import serial

    leased = os.environ.get("BJ_SCOPE_LEASE") == "1"
    with serial.Serial(str(DEV / tty.name), 115200, timeout=0, write_timeout=2, exclusive=True) as line:
        fd = line.fileno()
        check_fd(fd, tty, stat.S_ISCHR)
        require(device() == (tty, usb, identity), "Scope changed during open")
        fcntl.ioctl(fd, termios.TIOCEXCL)
        line.reset_input_buffer()
        # A stalled SSH consumer must not hold the exclusive tty indefinitely.
        os.set_blocking(1, False)
        hello = f"BJ-SCOPE {2 if leased else 1} {identity}\n".encode("ascii")
        forward(1, hello, deadline=time.monotonic() + OUTPUT_TIMEOUT_S)
        expires = time.monotonic() + LEASE_S if leased else None
        fragment = b""
        next_write = 0.0
        while True:
            remaining = expires - time.monotonic() if leased else None
            if leased and remaining <= 0:
                return
            ready, _, _ = select.select([0, fd], [], [], remaining)
            if not ready or (leased and time.monotonic() >= expires):
                return
            if 0 in ready:
                data = os.read(0, PACKET_BYTES)
                if not data:
                    return  # Discard any partial command on EOF.
                if leased:
                    expires = time.monotonic() + LEASE_S
                # SSH can split or combine writes. The scope consumes one command per USB packet.
                *commands, fragment = (fragment + data).split(b"\n")
                require(len(fragment) < PACKET_BYTES, "Oversized scope command")
                for cmd in commands:
                    if not cmd:  # Client keepalive, never sent to USB.
                        continue
                    require(len(cmd) < PACKET_BYTES and COMMAND.fullmatch(cmd), "Invalid scope command")
                    delay = next_write - time.monotonic()
                    if delay > 0:
                        time.sleep(delay)
                    require(line.write(cmd + b"\n") == len(cmd) + 1, "Short scope write")
                    next_write = time.monotonic() + WRITE_GAP_S
            if fd in ready:
                data = os.read(fd, 8192)
                require(data, "Scope disconnected")
                deadline = time.monotonic() + OUTPUT_TIMEOUT_S
                forward(1, data, deadline=min(deadline, expires) if leased else deadline)


def storage(usb):
    disks = [d for d in (SYS / "block").glob("sd*")
             if not (d / "partition").exists() and usb in d.resolve().parents]
    require(len(disks) == 1, "Scope media unavailable")
    disk = disks[0]
    require(attr(disk, "removable") == "1" and attr(disk / "device", "model") == "W25Q RAW FLASH"
            and int(attr(disk, "size")) == 16384, "Unexpected scope drive")
    return disk


def image_data(source, name):
    # Only read the root listing or one firmware-named BMP. No shell or user-provided path.
    if name is not None:
        require(NAME.fullmatch(name), "Invalid screenshot name")
    cmd = ["/usr/bin/mdir", "-b"] if name is None else ["/usr/bin/mtype"]
    data = subprocess.check_output([*cmd, "-i", f"/proc/self/fd/{source}", "::/" + (name or "")],
                                   pass_fds=(source,), timeout=3, env={"LC_ALL": "C"})
    if name is None:
        names = [p[3:].upper() for p in data.decode("ascii", "replace").splitlines()
                 if p.startswith("::/") and NAME.fullmatch(p[3:])]
        require(len(names) == len(set(names)), "Duplicate screenshots")
        return "".join(f"{n}\n" for n in sorted(names)).encode("ascii")
    require(len(data) == BMP_SIZE and data.startswith(b"BM"), "Incomplete screenshot")
    return data


def read_storage(tty, usb, identity, name):
    disk = storage(usb)
    # Linux block-device O_EXCL rules out mounted media, even read-only mounts.
    source = os.open(DEV / disk.name, os.O_RDONLY | os.O_EXCL | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        check_fd(source, disk, stat.S_ISBLK)
        require(device() == (tty, usb, identity) and storage(usb) == disk, "USB device changed")
        data = image_data(source, name)
        require(device() == (tty, usb, identity) and storage(usb) == disk, "USB device changed")
    finally:
        os.close(source)
    forward(1, f"BJ-SCOPE 1 {identity}\n".encode("ascii") + data)


def main(args):
    if args == ["serial"]:
        serial_link(*device())
    elif args == ["list"]:
        read_storage(*device(), None)
    elif len(args) == 2 and args[0] == "read" and NAME.fullmatch(args[1]):
        read_storage(*device(), args[1])
    else:
        raise SystemExit("Expected serial, list or read IMG_NN.BMP")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        sys.exit(str(error))
