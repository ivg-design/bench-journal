"""First power-up checklist, bound to the running session.

Definition: user-selected checklist or checklist/example-first-power-up.json.
State:      <session>/checklist.json  (done, verdict, note, readings per step)
Every change also goes to the session timeline as a "checklist" event.

This module only READS instrument state (the pollers' last values). It has no access to any
instrument write: "suggest" entries in the definition are shown in the UI with copy buttons only.
"""
import json
import math
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
import config  # noqa: E402
DEF_PATH = config.checklist_path(os.path.join(HERE, "..", "checklist", "example-first-power-up.json"))
INSTRUMENT_PATH = os.path.join(HERE, "..", "checklist", "instrument-checks.json")

PREFIX = {"": 1.0, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6}
OHM = {"Ω", "Ω", "ohm", "Ohm", "OHM", "ohms", "R"}
BASES = {"V", "A", "Ω", "s", "Hz", "F"}
READ_SOURCES = {"dmm", "dps.vout", "dps.iout", "dps.vset", "dps.iset", "dps.vin"}
VERDICTS = {None, "pass", "fail", "skip"}
FRESH_S = 3.0


def parse_unit(u: str):
    """'mV' -> (1e-3, 'V'), 'kΩ' -> (1e3, 'Ω'), '%' -> (1, '%'), 'count' -> (1, 'count')."""
    if not isinstance(u, str):
        raise ValueError("unit must be a string")
    u = u.strip()
    for o in OHM:
        if u.endswith(o):
            u = u[: -len(o)] + "Ω"
            break
    if u in BASES or u in ("%", "°C", "count", ""):
        return 1.0, u
    if len(u) >= 2 and u[0] in PREFIX and u[1:] in BASES:
        return PREFIX[u[0]], u[1:]
    raise ValueError(f"unknown unit '{u}'")


def convert(value: float, from_unit: str, to_unit: str) -> float:
    f1, b1 = parse_unit(from_unit)
    f2, b2 = parse_unit(to_unit)
    if b1 != b2:
        raise ValueError(f"reading is in {from_unit or '?'} ({b1 or 'no unit'}), the step expects {to_unit} ({b2})")
    return value * f1 / f2


def load_definition(path=DEF_PATH):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    seen = set()
    for sec in d["sections"]:
        for st in sec["steps"]:
            sid = st["id"]
            if sid in seen:
                raise ValueError(f"duplicate step id {sid}")
            seen.add(sid)
            src = st.get("source") or {}
            if src.get("doc") not in d["sources"] or not src.get("lines"):
                raise ValueError(f"step {sid}: needs source.doc (one of {list(d['sources'])}) and source.lines")
            units = {}
            for c in st.get("checks", []):
                if c["id"] in units:
                    raise ValueError(f"{sid}: duplicate check {c['id']}")
                _, base = parse_unit(c["unit"])
                if c.get("reading") and c["reading"] not in READ_SOURCES:
                    raise ValueError(f"{sid}.{c['id']}: unknown reading source {c['reading']}")
                if c.get("relative_to") and units.get(c["relative_to"]) != base:
                    raise ValueError(f"{sid}.{c['id']}: relative_to must name an earlier check with compatible units")
                units[c["id"]] = base
                for key in ("min", "max", "nominal"):
                    v = c.get(key)
                    if v is not None and (type(v) not in (int, float) or not math.isfinite(v)):
                        raise ValueError(f"{sid}.{c['id']}: {key} must be a finite number")
                if c.get("min") is not None and c.get("max") is not None and c["min"] > c["max"]:
                    raise ValueError(f"{sid}.{c['id']}: min exceeds max")
            for s in st.get("suggest", []):
                if not (set(s) <= {"label", "v", "i"}):
                    raise ValueError(f"{sid}: suggest entries may only carry label, v, i")
    return d


def find(defn, step_id, check_id=None):
    for sec in defn["sections"]:
        for st in sec["steps"]:
            if st["id"] == step_id:
                if check_id is None:
                    return st, None
                for c in st.get("checks", []):
                    if c["id"] == check_id:
                        return st, c
                raise KeyError(f"no check {check_id} in step {step_id}")
    raise KeyError(f"no step {step_id}")


def evaluate(check, value, ref_value=None):
    """pass / fail against min/max from the docs, None when the docs give no limit."""
    if check.get("relative_to") and ref_value is None:
        raise ValueError("a reference reading is required")
    v = value - ref_value if check.get("relative_to") else value
    if isinstance(value, bool) or not math.isfinite(v):
        raise ValueError("reading must be a finite number")
    lo, hi = check.get("min"), check.get("max")
    if lo is None and hi is None:
        return None, v
    ok = (lo is None or (v > lo if check.get("exclusive_min") else v >= lo - 1e-12))
    ok = ok and (hi is None or (v < hi if check.get("exclusive_max") else v <= hi + 1e-12))
    return ("pass" if ok else "fail"), v


def live_reading(source: str, state: dict, now: float, check=None):
    """Value from the pollers' last state, in the instrument's own unit. Raises ValueError with a plain reason."""
    check = check or {}
    if source == "dmm":
        o2 = state.get("o2") or {}
        if not o2.get("connected"):
            raise ValueError("2C23T not connected: " + (o2.get("message") or o2.get("error") or "no data"))
        st = o2.get("status") or {}
        r = st.get("dmm") or {}
        if str(st.get("mode", "")).upper() != "DMM":
            raise ValueError(f"2C23T is in {st.get('mode')} mode, not DMM")
        age = (r.get("age_ms") or 0) / 1000 + (now - (o2.get("at") or 0))
        if not r or r.get("value") is None or not 0 <= age <= FRESH_S:
            raise ValueError("no fresh DMM reading")
        if r.get("overload"):
            raise ValueError("DMM shows overload (OL)")
        if check.get("function"):
            if r.get("function") != check["function"]:
                raise ValueError(f"select {check['function']} first")
            switches = st.get("dmm_state") or {}
            if switches.get("hold") is not False or switches.get("rel") is not False or r.get("status") == "HOLD":
                raise ValueError("confirm HOLD and REL are both off before recording a reference")
        return {"value": float(r["value"]), "unit": r.get("unit") or "", "function": r.get("function"),
                "range": r.get("range"), "rel": bool((st.get("dmm_state") or {}).get("rel")), "age_s": round(age, 2)}
    if source in READ_SOURCES and source.startswith("dps."):
        d = state.get("dps") or {}
        if not d.get("connected"):
            raise ValueError("DPS-150 not connected: " + (d.get("message") or d.get("error") or "no data"))
        age = now - (d.get("at") or 0)
        if not 0 <= age <= FRESH_S:
            raise ValueError("no fresh DPS read-back")
        key = source.split(".", 1)[1]
        st = d.get("status") or {}
        if check.get("output"):
            if st.get("output") != check["output"] or st.get("protection") != "OK":
                raise ValueError(f"expected {check['output']} and clear protections, verify the physical panel")
            if check.get("mode") and st.get("mode") != check["mode"]:
                raise ValueError(f"expected {check['mode']}, verify the physical panel")
        if st.get(key) is None:
            raise ValueError(f"DPS status has no {key}")
        unit = "V" if key.startswith("v") else "A"
        return {"value": float(st[key]), "unit": unit, "emulator": st.get("emulator"), "age_s": round(age, 2)}
    raise ValueError(f"unknown source {source}")


class ChecklistState:
    def __init__(self, folder, defn):
        self.path = os.path.join(folder, "checklist.json")
        self.defn = defn
        self.data = {"checklist": defn["id"], "version": defn["version"], "steps": {}}
        if os.path.isfile(self.path):
            with open(self.path, encoding="utf-8") as f:
                self.data = json.load(f)

    def step(self, sid):
        if sid not in self.data["steps"]:
            st, _ = find(self.defn, sid)
            self.data["steps"][sid] = {"title": st.get("title", sid), "done": False, "verdict": None,
                                       "note": "", "checks": {}}
        return self.data["steps"][sid]

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.path)

    def record(self, step_id, check_id, value_disp, unit_disp, origin: dict):
        st, c = find(self.defn, step_id, check_id)
        if c is None:
            raise ValueError("a check id is required")
        if unit_disp != c["unit"]:
            value_disp = convert(value_disp, unit_disp, c["unit"])
            unit_disp = c["unit"]
        ref = None
        if c.get("relative_to"):
            r = self.data["steps"].get(step_id, {}).get("checks", {}).get(c["relative_to"])
            if not r:
                raise ValueError(f"take '{c['relative_to']}' first: this check is relative to it")
            ref = convert(r["value"], r["unit"], c["unit"])
        verdict, compared = evaluate(c, value_disp, ref)
        s = self.step(step_id)
        s["checks"][check_id] = {"value": value_disp, "unit": unit_disp, "verdict": verdict, "compared": compared,
                                 "label": c.get("label", check_id), "expect_text": c.get("expect_text", ""),
                                 "relative_to": c.get("relative_to"),
                                 "relative_to_value": ref, "origin": origin, "at": time.time()}
        self.save()
        return s["checks"][check_id], c
