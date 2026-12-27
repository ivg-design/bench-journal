"""DPS-150 guards enforced in the Bench Journal server, for every backend (direct driver or app bridge).
The same request is refused the same way whichever path it takes (UI, benchctl, agent API, direct driver or
bridge). There is no override: more than 20 V or 5.1 A is always refused.

Each check returns None when allowed, else (error_code, message).
"""
import math
import struct

MAX_V = 20.0       # always refused above
MAX_I = 5.1        # always refused above
HW_V = 30.0        # nothing beyond what a DPS-150 can do
PROT_HI = {"ovp": 32.0, "ocp": 5.5, "opp": 160.0, "otp": 100.0, "lvp": 30.0}   # upper limits of the supply's protection settings
DEVICE_RANGE = {"brightness": (1, 10), "volume": (0, 10)}


def _num(x):
    if isinstance(x, bool):
        return None
    try:
        x = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if math.isfinite(x) else None


def check_setpoints(v=None, i=None):
    if v is not None:
        v = _num(v)
        if v is None or v < 0:
            return ("range", "V must be ≥ 0")
        if v > MAX_V:
            return ("guard_v", f"V {v:.3f} > {MAX_V:.1f} V: always refused")
        if v > HW_V:
            return ("limit", "above the DPS-150's range")
    if i is not None:
        i = _num(i)
        if i is None or i < 0:
            return ("range", "I must be ≥ 0")
        if i > MAX_I:
            return ("guard_i", f"I {i:.3f} > {MAX_I:.1f} A refused")
    return None


def check_protect(which, value):
    which = str(which or "").lower()
    if which not in PROT_HI:
        return ("bad_request", "protect needs which = ovp|ocp|opp|otp|lvp")
    x = _num(value)
    if x is None:
        return ("bad_request", f"{which} is not a number")
    hi = PROT_HI[which]
    # A positive float64 can become zero in the supply's float32 register.
    if not (0 < x <= hi) or struct.unpack("<f", struct.pack("<f", x))[0] == 0:
        return ("range", f"{which} must be in (0, {hi}]")
    return None


def check_protect_sanity(which, value, status):
    """Extra OVP/OCP sanity (server only, a soft refusal): a threshold below the present setpoint would trip
    as soon as the output is on. Applies only when the output is ON; the app itself allows it when off."""
    if not status or status.get("output") != "RUN":
        return None
    which = str(which or "").lower()
    if which not in ("ovp", "ocp"):
        return None
    x = _num(value)
    if x is None:
        return ("bad_request", f"{which} is not a number")
    key, unit = ("vset", "V") if which == "ovp" else ("iset", "A")
    present = _num(status.get(key))
    if present is None:
        return ("no_readback", "setpoints could not be read back")
    if x < present:
        return ("sanity", f"{which.upper()} {x:g} {unit} is below the present {key.capitalize()} {status[key]} {unit} with the output on")
    return None


def check_preset(n, v, i):
    n = _num(n)
    if n is None or not n.is_integer() or not 1 <= n <= 6:
        return ("bad_request", "preset_save needs n = 1..6")
    if v is None or i is None:
        return ("bad_request", "preset_save needs v and i")
    return check_setpoints(v, i)


def check_device(what, value):
    if not isinstance(what, str) or what not in DEVICE_RANGE:
        return ("bad_request", "what must be brightness or volume")
    x = _num(value)
    if x is None or not x.is_integer():
        return ("bad_request", f"{what} needs an integer value")
    lo, hi = DEVICE_RANGE[what]
    if not lo <= x <= hi:
        return ("range", f"{what} must be in {lo}...{hi}")
    return None


def check_on_readback(status):
    """Before switching ON: the device's own setpoints (fresh read-back) must pass the setpoint guards
    and no protection may be active."""
    if not isinstance(status, dict) or any(
            not isinstance(status.get(key), (int, float)) or _num(status[key]) is None
            for key in ("vset", "iset")):
        return ("no_readback", "setpoints could not be read back")
    g = check_setpoints(status.get("vset"), status.get("iset"))
    if g:
        return g
    p = status.get("protection")
    if p is None or p == "":
        return ("no_readback", "protection state could not be read back")
    if p != "OK":
        return ("protection", f"device reports protection {p}")
    return None
