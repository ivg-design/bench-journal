"""Unit tests: checklist definition integrity, units, verdicts, and the no-DPS-write property."""
import ast
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "server"))
import checklist as ckl  # noqa: E402

ROOT = os.path.abspath(os.path.join(HERE, ".."))
EXAMPLE = os.path.join(ROOT, "checklist", "example-first-power-up.json")


def _read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def _src_path(p):
    return p if os.path.isabs(p) else os.path.join(ROOT, p)


class Definition(unittest.TestCase):
    """Tests are independent of any personal checklist installed on the host."""
    def setUp(self):
        self.d = ckl.load_definition(EXAMPLE)

    def test_loads_and_every_step_has_a_source(self):
        self.assertGreaterEqual(sum(len(s["steps"]) for s in self.d["sections"]), 5)

    def test_source_files_exist_and_line_ranges_fit(self):
        for sec in self.d["sections"]:
            for st in sec["steps"]:
                p = _src_path(self.d["sources"][st["source"]["doc"]]["path"])
                self.assertTrue(os.path.isfile(p), p)
                nlines = len(_read(p).splitlines())
                for n in re.findall(r"\d+", st["source"]["lines"]):
                    self.assertLessEqual(int(n), nlines, f"{st['id']}: line {n} beyond {p}")

    def test_example_procedure_lines(self):
        lines = _read(os.path.join(ROOT, "checklist", "example-bring-up.md")).splitlines()
        self.assertTrue(lines[6].startswith("2. With the board unpowered"), lines[6])

    def test_numbers_quoted_from_docs(self):
        """Every min/max/nominal must literally appear in its source lines (guards against invented limits)."""
        for sec in self.d["sections"]:
            for st in sec["steps"]:
                src = _src_path(self.d["sources"][st["source"]["doc"]]["path"])
                lines = _read(src).splitlines()
                text = ""
                for part in st["source"]["lines"].split(","):
                    a, _, b = part.strip().partition("-")
                    text += "\n".join(lines[int(a) - 1:int(b or a)])
                items = [(c["id"], k, c.get(k)) for c in st.get("checks", []) for k in ("min", "max", "nominal")]
                items += [("suggest:" + g["label"], k, g.get(k)) for g in st.get("suggest", []) for k in ("v", "i")]
                for cid, k, v in items:
                    if v is None:
                        continue
                    values = [float(x) for x in re.findall(r"(?<![\w.])\d+(?:\.\d+)?(?![\d.])", text)]
                    self.assertIn(abs(v), values, f"{st['id']}.{cid} {k}={v} not in {src}:{st['source']['lines']}")

    def test_exclusive_limits_match_procedure(self):
        for step, check, edge, passing in [
            ("A2", "vin_gnd", 1000, 1001), ("A3", "r33_gnd", 500, 501),
            ("B2", "iin", 50, 49), ("B4", "ripple", 50, 49),
            ("B1", "iset", 0.09, 0.10),
        ]:
            _, c = ckl.find(self.d, step, check)
            self.assertEqual(ckl.evaluate(c, edge)[0], "fail")
            self.assertEqual(ckl.evaluate(c, passing)[0], "pass")

    def test_relative_checks_require_a_compatible_earlier_reading(self):
        d = self.d
        step, _ = ckl.find(d, "B3", "v33")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "definition.json"
            step["checks"].append({"id": "delta", "relative_to": "v33", "unit": "mV", "max": 20})
            path.write_text(json.dumps(d))
            s = ckl.ChecklistState(folder, ckl.load_definition(path))
            with self.assertRaises(ValueError):
                s.record("B3", "delta", 3310, "mV", {})
            self.assertFalse(s.data["steps"])
            s.record("B3", "v33", 3.3, "V", {})
            delta, _ = s.record("B3", "delta", 3310, "mV", {})
            self.assertAlmostEqual(delta["compared"], 10)
            self.assertEqual(delta["verdict"], "pass")
            for ref, unit in [("delta", "mV"), ("v33", "mA")]:
                step["checks"][-1].update(relative_to=ref, unit=unit)
                path.write_text(json.dumps(d))
                with self.assertRaises(ValueError):
                    ckl.load_definition(path)

    def test_nonfinite_readings_refused(self):
        for v in (float("inf"), float("-inf"), float("nan"), True):
            with self.assertRaises(ValueError):
                ckl.evaluate({"min": 0}, v)

    def test_suggestions_are_data_only(self):
        for sec in self.d["sections"]:
            for st in sec["steps"]:
                for s in st.get("suggest", []):
                    self.assertLessEqual(set(s), {"label", "v", "i"})


class Units(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(ckl.parse_unit("mV"), (1e-3, "V"))
        self.assertEqual(ckl.parse_unit("kΩ"), (1e3, "Ω"))
        self.assertEqual(ckl.parse_unit("kohm"), (1e3, "Ω"))
        self.assertEqual(ckl.parse_unit("µs"), (1e-6, "s"))
        self.assertEqual(ckl.parse_unit("%"), (1.0, "%"))

    def test_convert(self):
        self.assertAlmostEqual(ckl.convert(0.0018, "A", "mA"), 1.8)
        self.assertAlmostEqual(ckl.convert(0.512, "kΩ", "Ω"), 512)
        with self.assertRaises(ValueError):
            ckl.convert(3.3, "V", "Ω")

    def test_evaluate(self):
        self.assertEqual(ckl.evaluate({"max": 1.0}, 0.99)[0], "pass")
        self.assertEqual(ckl.evaluate({"max": 1.0}, 1.0)[0], "pass")
        self.assertEqual(ckl.evaluate({"max": 1.0}, 1.01)[0], "fail")
        self.assertEqual(ckl.evaluate({"min": 4.30, "max": 4.48}, 4.29)[0], "fail")
        self.assertEqual(ckl.evaluate({"nominal": 5.1}, 4.0)[0], None)
        self.assertEqual(ckl.evaluate({"max": 150, "relative_to": "dark"}, 175, 40), ("pass", 135))


class NoDpsWrites(unittest.TestCase):
    def test_checklist_module_has_no_instrument_access(self):
        src = _read(os.path.join(HERE, "..", "server", "checklist.py"))
        tree = ast.parse(src)
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        imports = {a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
        forbidden = {"DPS", "O2C23T", "instruments", "socket", "open_unix_connection", "call", "on", "off"}
        self.assertEqual((names | imports) & forbidden, set())

    def test_checklist_handlers_do_not_touch_dps(self):
        src = _read(os.path.join(HERE, "..", "server", "app.py"))
        for fn in ("api_checklist", "api_checklist_step", "api_checklist_reading"):
            body = src.split(f"async def {fn}(")[1].split("\nasync def ")[0]
            self.assertNotRegex(body, r"bench\.dps\.|dps_lock|\.set\(|\.on\(|\.off\(", fn)


def test_instrument_checklist_matches_guide():
    d = ckl.load_definition(ckl.INSTRUMENT_PATH)
    assert d["id"] == "instruments"
    lines = Path(_src_path(d["sources"]["guide"]["path"])).read_text().splitlines()
    steps = [s for sec in d["sections"] for s in sec["steps"]]
    assert len(steps) == 14
    for step in steps:
        start, end = map(int, step["source"]["lines"].split("-"))
        paragraph = " ".join(lines[start - 1:end])
        assert paragraph == f"**{step['id']} · {step['title']}.** {step['text']}"
        bounds = [float(v) for v in re.findall(r"\d+(?:\.\d+)?", paragraph)]
        for check in step.get("checks", []):
            for key in ("min", "max"):
                if key in check and check[key] != 0:
                    assert check[key] in bounds, (step["id"], check)


if __name__ == "__main__":
    unittest.main(verbosity=2)
