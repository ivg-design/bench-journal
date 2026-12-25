"""First power-up checklist, bound to the running session.

Definition: checklist/first-power-up.json (hand-maintained, source file + line range per step).
State:      <session>/checklist.json  (done, verdict, note, readings per step)
Every change also goes to the session timeline as a "checklist" event.

This module only READS instrument state (the pollers' last values). It has no access to any
instrument write: "suggest" entries in the definition are shown in the UI with copy buttons only.
"""
import json
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
import config  # noqa: E402
DEF_PATH = config.checklist_path(os.path.join(HERE, "..", "checklist", "example-first-power-up.json"))

PREFIX = {"": 1.0, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6}
OHM = {"Ω", "Ω", "ohm", "Ohm", "OHM", "ohms", "R"}
BASES = {"V", "A", "Ω", "s", "Hz", "F"}
READ_SOURCES = {"dmm", "dps.vout", "dps.iout", "dps.vset", "dps.iset", "dps.vin"}
VERDICTS = {None, "pass", "fail", "skip"}
FRESH_S = 3.0


def parse_unit(u: str):
    """'mV' -> (1e-3, 'V'), 'kΩ' -> (1e3, 'Ω'), '%' -> (1, '%'), 'count' -> (1, 'count')."""
    u = (u or "").strip()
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
            ids = set()
            for c in st.get("checks", []):
                if c["id"] in ids:
                    raise ValueError(f"{sid}: duplicate check {c['id']}")
                ids.add(c["id"])
                parse_unit(c["unit"])
                if c.get("reading") and c["reading"] not in READ_SOURCES:
                    raise ValueError(f"{sid}.{c['id']}: unknown reading source {c['reading']}")
                if c.get("relative_to") and c["relative_to"] not in ids:
                    raise ValueError(f"{sid}.{c['id']}: relative_to must name an earlier check")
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
    v = value - ref_value if check.get("relative_to") and ref_value is not None else value
    lo, hi = check.get("min"), check.get("max")
    if lo is None and hi is None:
        return None, v
    ok = (lo is None or v >= lo - 1e-12) and (hi is None or v <= hi + 1e-12)
    return ("pass" if ok else "fail"), v


def live_reading(source: str, state: dict, now: float):
    """Value from the pollers' last state, in the instrument's own unit. Raises ValueError with a plain reason."""
    if source == "dmm":
        o2 = state.get("o2") or {}
        if not o2.get("connected"):
            raise ValueError("2C23T not connected: " + (o2.get("message") or o2.get("error") or "no data"))
        st = o2.get("status") or {}
        r = st.get("dmm") or {}
        if str(st.get("mode", "")).upper() != "DMM":
            raise ValueError(f"2C23T is in {st.get('mode')} mode, not DMM")
        age = (r.get("age_ms") or 0) / 1000 + (now - (o2.get("at") or 0))
        if not r or r.get("value") is None or age > FRESH_S:
            raise ValueError("no fresh DMM reading")
        if r.get("overload"):
            raise ValueError("DMM shows overload (OL)")
        return {"value": float(r["value"]), "unit": r.get("unit") or "", "function": r.get("function"),
                "range": r.get("range"), "rel": bool((st.get("dmm_state") or {}).get("rel")), "age_s": round(age, 2)}
    if source.startswith("dps."):
        d = state.get("dps") or {}
        if not d.get("connected"):
            raise ValueError("DPS-150 not connected: " + (d.get("message") or d.get("error") or "no data"))
        age = now - (d.get("at") or 0)
        if age > FRESH_S:
            raise ValueError("no fresh DPS read-back")
        key = source.split(".", 1)[1]
        st = d.get("status") or {}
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
        return self.data["steps"].setdefault(sid, {"done": False, "verdict": None, "note": "", "checks": {}})

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.path)

    def record(self, step_id, check_id, value_disp, unit_disp, origin: dict):
        st, c = find(self.defn, step_id, check_id)
        s = self.step(step_id)
        ref = None
        if c.get("relative_to"):
            r = s["checks"].get(c["relative_to"])
            if not r:
                raise ValueError(f"take '{c['relative_to']}' first: this check is relative to it")
            ref = r["value"]
        verdict, compared = evaluate(c, value_disp, ref)
        s["checks"][check_id] = {"value": value_disp, "unit": unit_disp, "verdict": verdict, "compared": compared,
                                 "relative_to_value": ref, "origin": origin, "at": time.time()}
        self.save()
        return s["checks"][check_id], c
