"""Scope measurements on synthetic frames with known values (sine, square, DC, off channel)."""
import math, os, sys
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import scopemeas as sm

N, DT = 300, 12e-3 / 299          # the emulator's frame: 300 samples across 12 div at 1 ms/div
T = [k * DT for k in range(N)]
PER = 25 * DT                      # 25 samples per period → f = 1/(25·dt)


def test_sine():
    v = [1.0 * math.sin(2 * math.pi * t / PER + 0.3) + 0.25 for t in T]
    m = sm.measure(T, v)
    assert m["vpp"] == pytest.approx(2.0, rel=0.02)
    assert m["vrms"] == pytest.approx(math.sqrt(0.5 + 0.25 ** 2), rel=0.02)
    assert m["vavg"] == pytest.approx(0.25, abs=0.02)
    assert m["freq"] == pytest.approx(1 / PER, rel=0.01)
    assert m["period"] == pytest.approx(PER, rel=0.01)
    assert m["duty_pos"] == pytest.approx(50, abs=2) and m["duty_neg"] == pytest.approx(50, abs=2)
    assert m["cycles"] >= 10 and m["n"] == N
    assert m["rise"] is not None   # a 25-sample sine edge is resolvable (10–90 % ≈ 7 samples)


def test_square_30pct_duty():
    v = [(1.5 if (t % PER) < 0.3 * PER else -0.5) for t in T]
    m = sm.measure(T, v)
    assert m["vpp"] == pytest.approx(2.0, abs=1e-9)
    assert m["vmax"] == 1.5 and m["vmin"] == -0.5
    exp_avg = 0.3 * 1.5 + 0.7 * -0.5
    assert m["vavg"] == pytest.approx(exp_avg, abs=0.06)
    assert m["vrms"] == pytest.approx(math.sqrt(0.3 * 1.5 ** 2 + 0.7 * 0.25), rel=0.03)
    assert m["freq"] == pytest.approx(1 / PER, rel=0.01)
    assert m["duty_pos"] == pytest.approx(30, abs=4)
    # an ideal square's edges are faster than one sample interval: not resolvable → None, never a made-up number
    assert m["rise"] is None and m["fall"] is None and m["rise_unresolved"] > 0


def test_dc():
    v = [0.85] * N
    m = sm.measure(T, v)
    assert m["vavg"] == pytest.approx(0.85) and m["vpp"] == 0 and m["vrms"] == pytest.approx(0.85)
    assert m["freq"] is None and m["period"] is None and m["duty_pos"] is None and m["rise"] is None


def test_off_channel_and_firmware_tags():
    scope = {"ok": True, "settings": {"ch1_enabled": True, "ch2_enabled": False, "ch1_vdiv": "1V", "ch2_vdiv": "500M", "ch1_freq_hz": 1000, "ch1_vpp_v": 2, "ch2_freq_hz": 0, "ch2_vpp_v": 0},
             "scope_state": {"coup1": True, "coup2": False},
             "full": {"ch1": {"t": T, "v": [math.sin(2 * math.pi * t / PER) for t in T]}, "ch2": {"t": T, "v": [0.0] * N}}}
    m = sm.measure_frame(scope)
    assert m["ch1"]["enabled"] and m["ch1"]["fw"] == {"freq": 1000, "vpp": 2} and m["ch1"]["coupling"] == "DC" and m["ch1"]["vdiv"] == "1V"
    assert m["ch2"]["enabled"] is False and m["ch2"]["calc"] is None and m["ch2"]["fw"] == {}
    rows = sm.csv_rows(m, "t", 1.0, "capture")
    assert len(rows) == 2 and len(rows[0]) == len(sm.CSV_HEADER)


def test_too_few_cycles_no_freq():
    v = [math.sin(2 * math.pi * t / (N * DT * 1.5)) for t in T]   # less than one cycle
    m = sm.measure(T, v)
    assert m["freq"] is None and m["duty_pos"] is None and m["vpp"] > 0


def test_two_crossings_enclose_only_one_cycle():
    m = sm.measure(range(6), [0, 1, 1, 0, 1, 1])
    assert m["cycles"] == 1
    assert all(m[k] is None for k in ("period", "freq", "duty_pos", "duty_neg"))


def test_irregular_cycles_use_actual_high_time_and_both_polarities():
    # Rising edges at .5, 2.5, 10.5. High times of 1 and 7 samples.
    v = [0, 1, 0] + [1] * 7 + [0, 1]
    for vals, duty in ((v, 80), ([1 - y for y in v], 20)):
        m = sm.measure(range(len(v)), vals)
        assert m["cycles"] == 2 and m["period"] == 5
        assert m["duty_pos"] == duty and m["duty_neg"] == 100 - duty


def test_invalid_timebase_and_unresolved_edges():
    m = sm.measure([0] * 6, [0, 1, 0, 1, 0, 1])
    assert m["vpp"] == 1 and m["dt"] is None and m["period"] is None
    # Crossing brackets are two indices apart, but 10–90% spans only 1.18 dt.
    m = sm.measure(range(4), [0, 0.11, 0.89, 1])
    assert m["rise"] is None and m["rise_unresolved"] == 1
    out = sm.text({"ch1": {"enabled": True, "calc": sm.measure([0], [1])}})
    assert "Vpp —" in out and "0 V" not in out
