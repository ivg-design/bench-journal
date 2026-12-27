"""Server-side DPS guards (server/guards.py) — codes and messages are part of the API."""
import math, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import guards as g


def test_setpoints_ok():
    assert g.check_setpoints(5.1, 0.3) is None
    assert g.check_setpoints(20.0, 5.1) is None
    assert g.check_setpoints(None, None) is None


def test_guard_v_matches_app_message():
    assert g.check_setpoints(20.001, None) == ("guard_v", "V 20.001 > 20.0 V: always refused")
    assert g.check_setpoints(25, None)[0] == "guard_v"


def test_guard_i_always_refused():
    assert g.check_setpoints(None, 5.11) == ("guard_i", "I 5.110 > 5.1 A refused")


def test_range_negative_nan_inf():
    for bad in (-0.01, float("nan"), float("inf"), "x", True, False, 10**400):
        assert g.check_setpoints(bad, None)[0] == "range"
        assert g.check_setpoints(None, bad)[0] == "range"
    assert g.check_setpoints(math.nextafter(20, math.inf), None)[0] == "guard_v"
    assert g.check_setpoints(None, math.nextafter(5.1, math.inf))[0] == "guard_i"


def test_invalid_numeric_settings_and_missing_confirmation():
    for bad in (math.nan, math.inf, 10**400, True, 1.25):
        assert g.check_preset(bad, 5, 1)[0] == "bad_request"
        assert g.check_device("brightness", bad)[0] == "bad_request"
    assert g.check_protect("ovp", 1e-100)[0] == "range"
    for bad in (None, "", math.nan, False, "5", 10**400):
        assert g.check_on_readback({"vset": bad, "iset": 1, "protection": "OK"})[0] == "no_readback"
    assert g.check_on_readback({"vset": 5, "iset": 1})[0] == "no_readback"
    assert g.check_protect_sanity("ocp", 1, {"output": "RUN", "iset": None})[0] == "no_readback"


def test_protect_ranges():
    for which, hi in (("ovp", 32), ("ocp", 5.5), ("opp", 160), ("otp", 100), ("lvp", 30)):
        assert g.check_protect(which, hi) is None
        assert g.check_protect(which, hi + 0.01) == ("range", f"{which} must be in (0, {float(hi)}]")
        assert g.check_protect(which, 0)[0] == "range"
    assert g.check_protect("foo", 1)[0] == "bad_request"
    assert g.check_protect("ovp", "abc")[0] == "bad_request"


def test_protect_sanity_only_with_output_on():
    st = {"output": "RUN", "vset": 12.0, "iset": 1.0}
    assert g.check_protect_sanity("ovp", 5, st)[0] == "sanity"
    assert g.check_protect_sanity("ocp", 0.5, st)[0] == "sanity"
    assert g.check_protect_sanity("ovp", 13, st) is None
    assert g.check_protect_sanity("ovp", 5, {**st, "output": "STOP"}) is None


def test_preset_guards():
    assert g.check_preset(3, 5.1, 0.3) is None
    assert g.check_preset(7, 1, 1)[0] == "bad_request"
    assert g.check_preset(2, 24, 1)[0] == "guard_v"
    assert g.check_preset(4, 5, 6)[0] == "guard_i"
    assert g.check_preset(1, None, 1)[0] == "bad_request"


def test_device_ranges():
    assert g.check_device("brightness", 1) is None and g.check_device("brightness", 10) is None
    assert g.check_device("brightness", 0)[0] == "range" and g.check_device("brightness", 11)[0] == "range"
    assert g.check_device("volume", 0) is None and g.check_device("volume", 11)[0] == "range"
    assert g.check_device("volume", 2.5)[0] == "bad_request"
    assert g.check_device("contrast", 1)[0] == "bad_request"


def test_on_readback():
    assert g.check_on_readback({"vset": 5, "iset": 0.3, "protection": "OK"}) is None
    assert g.check_on_readback({"vset": 24, "iset": 0.3, "protection": "OK"})[0] == "guard_v"   # knob set above 20 V
    assert g.check_on_readback({"vset": 5, "iset": 0.3, "protection": "OVP"}) == ("protection", "device reports protection OVP")
    assert g.check_on_readback({"vset": None, "iset": 0.3})[0] == "no_readback"
    assert g.check_on_readback(None)[0] == "no_readback"
