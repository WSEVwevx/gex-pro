"""The golden case (notes/prompts/verify-all.md, Phase 1.2): a small SPX chain with two expirations (one expiring
today) and an SPY leg, tests/fixtures/golden/chain.json, run through the app's own pipeline and compared with
expected.json. Those numbers come from tools/verify_golden.py, written by the `verifier` subagent from
docs/METHODOLOGY.md and the raw fixture alone (it imports nothing from the app and never saw its output).

Tolerances, fixed before the comparison: 1e-9 relative for every exposure, total, distance and move; strikes,
labels and futures prices exact."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from gexsys import engine as eng
from gexsys.config import from_dict
from tests import golden

ROOT = Path(__file__).resolve().parent.parent
REL = 1e-9
APP = {"gexsys", "gexpro", "trackrecord", "feeds", "briefings", "tests"}


class Golden(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.exp = json.loads((golden.HERE / "expected.json").read_text(encoding="utf-8"))
        cls.out = golden.run()
        cls.s = cls.out["summary"]
        cls.x = cls.s["extras"]
        snap = golden.snapshot()
        cls.res = eng.compute(snap, from_dict(golden.CONFIG).engine, asof=snap.fetched_at)
        cls.exps = {v[:10]: k for k, v in golden.raw()["expirations"].items()}        # "2026-10-20" -> "A"

    def near(self, a, b, what):
        self.assertIsNotNone(a, what)
        self.assertLessEqual(abs(a - b), REL * max(abs(b), 1.0), f"{what}: app {a!r}, independent {b!r}")

    def level(self, app, mine, what, oi=False):
        self.assertEqual(app["price"], mine["price"], what)
        self.near(app["value"], mine["value"], what + " value")
        if oi:
            self.near(app["oi"], mine["oi"], what + " open interest")

    def test_every_contract_s_gamma_and_exposure(self):
        rows = {}
        for r in self.res.rows:
            c = r.contract
            if c.group_strike is not None:            # an SPY leg: find it by its converted strike
                key = next(k for k, v in self.exp["per_contract"].items()
                           if abs(v.get("converted_strike", -1) - c.strike) < 1e-6 and k.split()[2] == c.option_type.value)
            else:
                key = f"{c.root} {self.exps[c.expiration.isoformat()[:10]]} {c.option_type.value} {c.strike:g}"
            rows[key] = r
        self.assertEqual(sorted(rows), sorted(self.exp["per_contract"]))
        for key, mine in self.exp["per_contract"].items():
            r = rows[key]
            self.near(r.t_years, mine["T_years"], key + " T")
            self.near(r.exposure, mine["exposure"], key + " exposure")
            self.assertEqual(r.sign, mine["sign"], key)
            if "converted_strike" not in mine:          # SPY's gamma is per SPY point; the exposure above is the check
                self.near(r.gamma, mine["gamma"], key + " gamma")

    def test_by_strike_and_totals(self):
        by = {f"{k:g}": v for k, v in self.res.by_strike.items() if any(abs(v[s]) > 0 for s in ("call", "put"))}
        self.assertEqual(sorted(by), sorted(self.exp["by_strike"]))
        for k, mine in self.exp["by_strike"].items():
            for side in ("call", "put", "net"):
                self.near(by[k][side], mine[side], f"{k} {side}")
        for k in ("net", "gross", "call_total", "put_total"):
            self.near(self.s[k], self.exp[k], k)

    def test_zero_gamma_and_regime(self):
        self.near(self.s["zero_gamma"]["price"], self.exp["zero_gamma"], "zero gamma")
        self.assertEqual(self.s["regime"], self.exp["regime"])

    def test_walls_and_strikes(self):
        self.level(self.s["call_wall"], self.exp["call_wall"], "call wall", oi=True)
        self.level(self.s["put_wall"], self.exp["put_wall"], "put wall", oi=True)
        for k in ("max_positive", "max_negative", "abs_gamma"):
            self.level(self.s[k], self.exp[k], k)

    def test_concentrations_and_ranked_levels(self):
        self.assertEqual(len(self.s["concentrations"]), len(self.exp["concentrations"]))
        for a, b in zip(self.s["concentrations"], self.exp["concentrations"]):
            self.assertEqual((a["price"], a["sign"]), (b["price"], "+" if b["sign"] > 0 else "-"))
            self.near(a["net"], b["net"], f"concentration {b['price']}")
            self.near(a["share"], b["share"], f"concentration {b['price']} share")
        for side in ("call", "put", "abs"):
            self.assertEqual([x["price"] for x in self.s["ranked"][side]], [x["price"] for x in self.exp["ranked"][side]], side)
            for a, b in zip(self.s["ranked"][side], self.exp["ranked"][side]):
                self.near(a["value"], b["value"], f"ranked {side} {b['price']}")
                self.near(a["share"], b["share"], f"ranked {side} {b['price']} share")

    def test_expected_moves(self):
        em, mine = self.s["expected_move"], self.exp["expected_move"]
        self.assertEqual(em["atm_strike"], mine["atm_strike"])
        for k in ("t_years", "atm_iv", "one_sigma_points"):
            self.near(em[k], mine[k], k)
        self.assertIsNone(em.get("straddle_mid_points"))                   # no quotes in the fixture: none, not made up
        xm = self.x["expected_move"]
        self.near(xm["daily_points"], self.exp["daily_expected_move"]["points"], "daily expected move")
        self.near(xm["weekly_points"], self.exp["weekly_expected_move"]["points"], "weekly expected move")

    def test_distance_and_near_spot_share(self):
        self.near(self.s["gamma_weighted_distance"], self.exp["gamma_weighted_distance"], "gamma-weighted distance")
        self.near(self.s["near_spot_concentration"], self.exp["near_spot_concentration"], "near-spot concentration")

    def test_the_expiry_closest_in(self):
        n, mine = self.x["nearest"], self.exp["nearest_expiry"]
        self.assertEqual(n["label"], "0DTE")
        self.near(n["zero_gamma"]["price"], mine["zero_gamma"], "0DTE zero gamma")
        self.level(n["call_wall"], mine["call_wall"], "0DTE call wall", oi=True)
        self.level(n["put_wall"], mine["put_wall"], "0DTE put wall", oi=True)
        self.near(n["net"], mine["net"], "0DTE net")

    def test_volume_and_oi_walls_and_max_pain(self):
        for side in ("call", "put"):
            self.level(self.x[f"vol_{side}"], self.exp["volume_walls"][side], f"volume {side} wall")
            self.level(self.x[f"oi_{side}"], self.exp["oi_walls"][side], f"OI {side} wall")
        self.assertEqual({self.exps[m["expiration"]]: m["price"] for m in self.x["max_pain"]},
                         {k: v["price"] for k, v in self.exp["max_pain"].items()})

    def test_the_futures_mapping(self):
        m, mine = self.out["mapped"], self.exp["mapping"]
        self.near(m["mapping"]["factor"], mine["factor"], "factor")
        self.assertEqual(m["zero_gamma"]["price"], mine["zero_gamma"])
        self.assertEqual(m["call_wall"]["price"], mine["call_wall"])
        self.assertEqual(m["put_wall"]["price"], mine["put_wall"])

    def test_the_expected_numbers_are_the_independent_code_s_output(self):
        # expected.json is never edited by hand: the independent script writes it again, byte for byte
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "expected.json"
            subprocess.run([sys.executable, str(ROOT / "tools" / "verify_golden.py"), "--out", str(out)],
                           check=True, capture_output=True, cwd=ROOT)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8")), self.exp)

    def test_the_independent_code_imports_nothing_from_the_app(self):
        import ast
        tree = ast.parse((ROOT / "tools" / "verify_golden.py").read_text(encoding="utf-8"))
        names = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        names |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        self.assertFalse(names & APP, names & APP)


if __name__ == "__main__":
    unittest.main()
