"""Common JSON request validation for all HTTP APIs."""
import json
import math

from aiohttp import web

BENCH = web.AppKey("bench")


def _finite(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite number")
    return value


def json_object(data):
    obj = json.loads(data, parse_float=_finite, parse_constant=_finite)
    if not isinstance(obj, dict):
        raise ValueError("expected an object")
    return obj


async def body(request):
    if not request.can_read_body:
        return {}
    try:
        obj = json_object(await request.read())
        for key in ("author", "label"):
            if obj.get(key) is not None and not isinstance(obj[key], str):
                raise ValueError(f"{key} must be text")
        return obj
    except (ValueError, RecursionError) as exc:
        raise web.HTTPBadRequest(
            text=json.dumps({"ok": False, "error": "bad_json", "message": f"invalid JSON request: {exc}"}),
            content_type="application/json",
        ) from exc
