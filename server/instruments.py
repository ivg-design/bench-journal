"""Thin async clients for the two instrument apps' control sockets.

In bridge mode both apps own their serial ports. These clients exchange JSON over
the apps' Unix sockets, exactly as the dps150ctl / o2c23ctl clients do.

  DPS-150 Control (CLI):   one JSON request line in, one JSON reply line out.
  Open2C23T (CLI):         one JSON request line in, JSON lines out; the last one carries "ok".
"""
import asyncio
import json
import os

from api_body import json_object
from guards import check_setpoints

HOME = os.path.expanduser("~")
DPS_SOCK = os.environ.get("BJ_DPS_SOCK", f"{HOME}/Library/Application Support/DPS150Control/ctl.sock")
O2_SOCK = os.environ.get("BJ_O2_SOCK", f"{HOME}/Library/Application Support/Open2C23T-CLI/ctl.sock")


async def _request(sock_path: str, req: dict, timeout: float) -> dict:
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(sock_path, limit=64 * 1024 * 1024), 3.0)
    except (FileNotFoundError, ConnectionRefusedError, asyncio.TimeoutError, OSError) as e:
        return {"ok": False, "error": "app_not_running",
                "message": f"cannot reach {sock_path} ({type(e).__name__})"}
    try:
        # Progress lines cannot extend the request deadline indefinitely.
        async with asyncio.timeout(timeout):
            writer.write((json.dumps(req, allow_nan=False) + "\n").encode())
            await writer.drain()
            while line := await reader.readline():
                try:
                    obj = json_object(line)
                except ValueError:
                    continue
                if isinstance(obj.get("ok"), bool):
                    return obj
            return {"ok": False, "error": "no_reply", "message": "the app closed the socket without a valid reply"}
    except asyncio.TimeoutError:
        return {"ok": False, "error": "timeout", "message": f"no reply within {timeout:.0f} s"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": "socket_error", "message": f"{type(e).__name__}: {e}"}
    finally:
        try:
            writer.close()
            await asyncio.wait_for(writer.wait_closed(), 1.0)
        except Exception:  # noqa: BLE001
            pass


class DPS:
    """DPS-150 via the app. Guards (20 V, 5.1 A, read-back on `on`, protection) live in the app."""

    def __init__(self, sock=DPS_SOCK):
        self.sock = sock

    async def call(self, req: dict, timeout: float = 12.0) -> dict:
        return await _request(self.sock, req, timeout)

    async def status(self):
        return await self.call({"cmd": "status"}, 5.0)

    async def set(self, v=None, i=None):
        g = check_setpoints(v, i)
        if g:
            return {"ok": False, "cmd": "set", "error": g[0], "message": g[1]}
        req = {"cmd": "set"}
        if v is not None:
            req["v"] = float(v)
        if i is not None:
            req["i"] = float(i)
        return await self.call(req)  # no override is ever sent

    async def on(self):
        return await self.call({"cmd": "on"})

    async def off(self):
        return await self.call({"cmd": "off"}, 8.0)


class O2C23T:
    """FNIRSI 2C23T (OpenScope) via the Open2C23T (CLI) app."""

    def __init__(self, sock=O2_SOCK):
        self.sock = sock

    async def call(self, req: dict, timeout: float = 20.0) -> dict:
        return await _request(self.sock, req, timeout)

    async def status(self):
        return await self.call({"cmd": "status"}, 5.0)

    async def scope(self, csv=None, png=None):
        req = {"cmd": "scope"}
        if csv:
            req["csv"] = csv
        if png:
            req["png"] = png
        return await self.call(req, 15.0)

    async def mode(self, mode: str):
        return await self.call({"cmd": "mode", "mode": mode}, 20.0)
