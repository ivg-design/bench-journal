"""Per-channel scope measurements computed from one captured frame (volts vs time).

Everything here is computed from the waveform samples; the firmware itself reports only frequency and Vpp per
channel ($SCOPE), which the server passes alongside, tagged "fw". A value that cannot be derived honestly is None
(shown as "—"): no frequency/period/duty without at least two full cycles, no rise/fall unless the 10–90 % edge
spans at least 2 sample intervals (otherwise it is faster than the sampling can resolve).
"""
import math


def _cross(t0, v0, t1, v1, level):
    return t0 + (level - v0) * (t1 - t0) / (v1 - v0) if v1 != v0 else t0


def measure(t, v, min_span=None):
    pts = [(a, b) for a, b in zip(t or [], v or [])
           if a is not None and b is not None and math.isfinite(a) and math.isfinite(b)]
    n = len(pts)
    out = {"n": n, "vpp": None, "vrms": None, "vavg": None, "vmax": None, "vmin": None, "freq": None, "period": None,
           "duty_pos": None, "duty_neg": None, "rise": None, "fall": None, "cycles": 0, "dt": None}
    if n < 4:
        return out
    ys = [p[1] for p in pts]
    vmax, vmin = max(ys), min(ys)
    out.update(vmax=vmax, vmin=vmin, vpp=vmax - vmin, vavg=sum(ys) / n, vrms=math.sqrt(sum(y * y for y in ys) / n))
    if any(a[0] >= b[0] for a, b in zip(pts, pts[1:])):
        return out  # keep amplitude measurements when the timebase is unknown
    dt = (pts[-1][0] - pts[0][0]) / (n - 1)
    out["dt"] = dt
    span = vmax - vmin
    # below this the signal is treated as DC/noise: no edges, no frequency (scope_math MIN_SPAN_COUNTS-like)
    if span <= (min_span if min_span is not None else max(1e-6, 0.02 * max(abs(vmax), abs(vmin), 1e-3))):
        return out
    mid = (vmax + vmin) / 2
    hyst = span * 0.1
    lo10, hi90 = vmin + 0.1 * span, vmin + 0.9 * span
    rises, falls = [], []
    state = None   # "low" / "high": changes only when the signal passes mid ± hysteresis
    for k in range(n):
        y = pts[k][1]
        new = "high" if y >= mid + hyst else "low" if y <= mid - hyst else None
        if new is None or new == state:
            continue
        if state is not None:
            # the mid-level crossing lies between the last sample on the old side and this one
            j = k
            while j > 0 and ((pts[j - 1][1] >= mid) if new == "high" else (pts[j - 1][1] < mid)):
                j -= 1
            j = max(j, 1)
            (ta, va), (tb, vb) = pts[j - 1], pts[j]
            (rises if new == "high" else falls).append(_cross(ta, va, tb, vb, mid))
        state = new
    # Three crossings of the same polarity enclose two complete cycles.
    # Count high time inside each real cycle, including irregular pulse trains.
    starts, opposite = (rises, falls) if len(rises) >= len(falls) else (falls, rises)
    cycles = out["cycles"] = max(0, len(starts) - 1)
    if cycles >= 2:
        elapsed = starts[-1] - starts[0]
        out.update(period=elapsed / cycles, freq=cycles / elapsed)
        mids = (x for x in opposite if starts[0] < x < starts[-1])
        high = sum(mid - start if starts is rises else end - mid
                   for start, mid, end in zip(starts, mids, starts[1:]))
        duty = 100.0 * high / elapsed
        out.update(duty_pos=duty, duty_neg=100.0 - duty)
    # rise / fall time (10–90 %) averaged over resolved edges
    def edge_times(rising):
        res = []
        for k in range(1, n):
            (ta, va), (tb, vb) = pts[k - 1], pts[k]
            start_lvl, end_lvl = (lo10, hi90) if rising else (hi90, lo10)
            crosses_start = (va < start_lvl <= vb) if rising else (va > start_lvl >= vb)
            if not crosses_start:
                continue
            t_start = _cross(ta, va, tb, vb, start_lvl)
            for j in range(k, n):
                (tc, vc), (td, vd) = pts[j - 1], pts[j]
                crosses_end = (vc < end_lvl <= vd) if rising else (vc > end_lvl >= vd)
                if crosses_end:
                    t_end = _cross(tc, vc, td, vd, end_lvl)
                    if t_end - t_start >= 2 * dt:  # use the interpolated 10–90 % span
                        res.append(t_end - t_start)
                    else:
                        res.append(None)   # faster than the sampling resolves
                    break
                if (vd < lo10 and rising) or (vd > hi90 and not rising):
                    break
        return res
    for key, rising in (("rise", True), ("fall", False)):
        e = edge_times(rising)
        good = [x for x in e if x is not None]
        out[key] = sum(good) / len(good) if good and 2 * len(good) >= len(e) else None
        out[key + "_edges"] = len(good)
        out[key + "_unresolved"] = len(e) - len(good)
    return out


def channel_block(name, ch_data, settings, scope_state, frame_n):
    """Everything the UI/CLI/CSV need for one channel: computed values, firmware values, header info, provenance."""
    k = name[-1]
    enabled = bool(settings.get(f"ch{k}_enabled", k == "1")) if settings else bool(ch_data)
    block = {"channel": name.upper(), "enabled": enabled and bool(ch_data),
             "vdiv": (settings or {}).get(f"ch{k}_vdiv"), "coupling": None, "calc": None, "fw": {}}
    if scope_state:
        c = scope_state.get(f"coup{k}")
        block["coupling"] = None if c is None else ("DC" if c else "AC")
    if not block["enabled"]:
        return block
    # At idle even a one-count change can repeatedly cross the midpoint.
    # Keep all amplitude results and independent firmware readouts.
    span_counts = ch_data.get("span_counts")
    unresolved = span_counts is not None and span_counts < 3
    block["calc"] = measure(ch_data.get("t"), ch_data.get("v"), min_span=math.inf if unresolved else None)
    if unresolved:
        block["calc"]["timing_unresolved"] = True
    f, vpp = (settings or {}).get(f"ch{k}_freq_hz"), (settings or {}).get(f"ch{k}_vpp_v")
    block["fw"] = {"freq": f if f else None, "vpp": vpp if vpp else None}
    return block


def measure_frame(scope):
    """scope = server state['scope'] with full-resolution channels."""
    if not scope or not scope.get("ok"):
        return None
    settings = scope.get("settings") or {}
    st = scope.get("scope_state")
    chans = scope.get("full") or scope.get("channels") or {}
    return {name: channel_block(name, chans.get(name), settings, st, 0) for name in ("ch1", "ch2")}


CSV_COLS = ["vpp", "vrms", "vavg", "vmax", "vmin", "freq", "period", "duty_pos", "duty_neg", "rise", "fall", "n", "cycles"]


def csv_rows(meas, when_iso, t_rel, event, label=""):
    rows = []
    for name in ("ch1", "ch2"):
        b = (meas or {}).get(name) or {}
        c = b.get("calc") or {}
        rows.append([when_iso, t_rel, event, label, name.upper(), b.get("enabled"), b.get("vdiv"), b.get("coupling"),
                     (b.get("fw") or {}).get("vpp"), (b.get("fw") or {}).get("freq")] + [c.get(x) for x in CSV_COLS])
    return rows


CSV_HEADER = ["t_iso", "t_s", "event", "label", "channel", "enabled", "vdiv", "coupling", "fw_vpp_v", "fw_freq_hz"] + \
             [f"calc_{c}" for c in CSV_COLS]


def text(meas):
    def volts(value):
        return f"{value:.3g} V" if value is not None else "—"

    parts = []
    for name in ("ch1", "ch2"):
        b = (meas or {}).get(name) or {}
        if not b.get("enabled"):
            parts.append(f"{name.upper()} off")
            continue
        c = b["calc"] or {}
        f = (b.get("fw") or {}).get("freq") or c.get("freq")
        parts.append(f"{name.upper()} Vpp {volts(c.get('vpp'))}, Vrms {volts(c.get('vrms'))}, Vavg {volts(c.get('vavg'))}"
                     + (f", f {f:.4g} Hz" if f else "") + (f", duty {c['duty_pos']:.1f} %" if c.get("duty_pos") is not None else ""))
    return "; ".join(parts)
