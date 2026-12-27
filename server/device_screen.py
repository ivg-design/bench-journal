"""Read OpenScope screenshots from macOS or an unmounted bench PC disk.

Storage operations block. Run them off the event loop, with a baseline before
each save and read_new only after a fresh success. Never issue device commands.
"""
import io
import os
import plistlib
import re
import stat
import struct
import subprocess
from dataclasses import dataclass, replace
from datetime import datetime
from xml.parsers.expat import ExpatError

from PIL import Image, PngImagePlugin


_VOLUMES = "/Volumes"
_NAME = re.compile(r"IMG_(?:0[1-9]|[1-9][0-9])\.BMP", re.I | re.ASCII)
_SIZE = 66 + 320 * 240 * 2
_HEADER = struct.pack("<2sIII IiiHHIIiiII III", b"BM", _SIZE, 0, 66,
                      40, 320, 240, 1, 16, 3, _SIZE - 66, 2835, 0, 0, 0,
                      0xf800, 0x07e0, 0x001f)
_ERRORS = (OSError, subprocess.SubprocessError, plistlib.InvalidFileException,
           ExpatError, ValueError, TypeError, AttributeError)


@dataclass(frozen=True)
class _Volume:
    usb_id: int
    disk: str
    path: str
    uuid: str | None


@dataclass(frozen=True)
class _Snapshot:
    port: str
    volume: _Volume
    names: frozenset[str]


@dataclass(frozen=True)
class _BenchSnapshot:
    identity: str
    names: frozenset[str]


@dataclass(frozen=True)
class Screenshot:
    name: str
    bmp: bytes
    after: _Snapshot | _BenchSnapshot


def save_png(session, shot, timestamp, time_source):
    """Keep the LCD pixels unmodified. Host times are never device EXIF dates."""
    local = datetime.fromisoformat(timestamp)
    filename = f"lcd_{local:%Y-%m-%d_%H-%M-%S}_{local.microsecond // 1000:03d}{local:%z}_{shot.name[:-4]}.png"
    path = session.path("scope", filename)
    meta = PngImagePlugin.PngInfo()
    for key, value in (("Creation Time", timestamp), ("Timestamp source", time_source),
                       ("Source", shot.name), ("Software", "Bench Journal")):
        meta.add_text(key, value)
    buf = io.BytesIO()
    with Image.open(io.BytesIO(shot.bmp), formats=["BMP"]) as image:
        image.save(buf, format="PNG", pnginfo=meta)
    with open(path, "xb") as stream:
        stream.write(buf.getbuffer())
    return path


def _bench_read(identity, name=None):
    from drivers.bench_serial import ssh_command
    command = ssh_command("list") if name is None else ssh_command("read", name)
    result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=5, check=True)
    header, sep, data = result.stdout.partition(b"\n")
    if not sep or not identity or header != f"BJ-SCOPE 1 {identity}".encode("ascii"):
        raise ValueError("Scope connection changed")
    return data


def bench_snapshot(identity):
    try:
        names = _bench_read(identity).decode("ascii").splitlines()
        if len(names) != len(set(names)) or any(not _NAME.fullmatch(n) for n in names):
            return None
        return _BenchSnapshot(identity, frozenset(n.upper() for n in names))
    except _ERRORS:
        return None


def _plist(*args):
    result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            check=True, timeout=1.5)
    return plistlib.loads(result.stdout)


def _nodes(root):
    yield root
    for child in root.get("IORegistryEntryChildren", ()):
        if child.get("IOObjectClass") != "IOUSBHostDevice":
            yield from _nodes(child)


def _volume(port):
    # The USB serial is a constant "0001". Require both interfaces under the
    # very same device, and retain the USB registry ID across the media refresh.
    if not port or not port.startswith("/dev/cu."):
        return None
    roots = _plist("/usr/sbin/ioreg", "-a", "-l", "-r", "-n", "Runtime Storage")
    matches = [r for r in roots if r.get("IOObjectClass") == "IOUSBHostDevice"
               and (r.get("idVendor"), r.get("idProduct")) == (0x2e3c, 0x5720)
               and any(n.get("IOCalloutDevice") == port for n in _nodes(r))]
    if len(matches) != 1 or not matches[0].get("IORegistryEntryID"):
        return None
    media = [n for n in _nodes(matches[0]) if n.get("IOObjectClass") == "IOMedia"]
    leaves = [n for n in media if n.get("Whole") is False] or media
    if len(leaves) != 1:
        return None
    disk = leaves[0].get("BSD Name", "")
    if not re.fullmatch(r"disk[0-9]+(?:s[0-9]+)?", disk):
        return None
    info = _plist("/usr/sbin/diskutil", "info", "-plist", disk)
    path = info.get("MountPoint", "")
    if (info.get("DeviceIdentifier") != disk or info.get("BusProtocol") != "USB"
            or info.get("Internal") is not False or info.get("FilesystemType") != "msdos"
            or os.path.dirname(path) != _VOLUMES or os.path.basename(path) in ("", ".", "..")
            or not os.path.ismount(path)):
        return None
    return _Volume(matches[0]["IORegistryEntryID"], disk, path, info.get("VolumeUUID"))


def _files(directory):
    # FAT timestamps are unset. Firmware may reuse gaps once IMG_99 exists.
    files = {}
    with os.scandir(directory) as entries:
        for i, entry in enumerate(entries):
            if i >= 4096:
                raise ValueError("unexpectedly large directory")
            if _NAME.fullmatch(entry.name):
                name = entry.name.upper()
                if name in files or not entry.is_file(follow_symlinks=False):
                    raise ValueError("ambiguous screenshot")
                files[name] = entry.name
    return files


def snapshot(port: str) -> _Snapshot | None:
    """Take a baseline without keeping the mount open during SHOT."""
    try:
        volume = _volume(port)
        if volume is None:
            return None
        root = os.open(volume.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            return _Snapshot(port, volume, frozenset(_files(root)))
        finally:
            os.close(root)
    except _ERRORS:
        return None


def baseline(info):
    if info.get("mode") == "bench":
        return bench_snapshot(info.get("usb_instance"))
    return snapshot(info["port"])


def read_new(token: _Snapshot | _BenchSnapshot | None) -> Screenshot | None:
    """Try once. A stale host directory cache is never evidence of a new file."""
    if isinstance(token, _BenchSnapshot):
        current = bench_snapshot(token.identity)
        if current is None or not token.names < current.names:
            return None
        new = current.names - token.names
        if len(new) != 1:
            return None
        try:
            name, = new
            data = _bench_read(token.identity, name)
            if len(data) == _SIZE and data.startswith(_HEADER):
                return Screenshot(name, data, current)
        except _ERRORS:
            pass
        return None
    if not isinstance(token, _Snapshot):
        return None
    try:
        if _volume(token.port) != token.volume:
            return None
        root = os.open(token.volume.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            files = _files(root)
            new = files.keys() - token.names
            if len(new) != 1 or not token.names.issubset(files):
                return None
            name, = new
            fd = os.open(files[name], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root)
            with os.fdopen(fd, "rb") as stream:
                meta = os.fstat(fd)
                if not stat.S_ISREG(meta.st_mode) or meta.st_size != _SIZE:
                    return None
                data = stream.read(_SIZE + 1)
                if len(data) == _SIZE and data.startswith(_HEADER):
                    return Screenshot(name, data, replace(token, names=frozenset(files)))
        finally:
            os.close(root)
    except _ERRORS:
        return None
    return None
