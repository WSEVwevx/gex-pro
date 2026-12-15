"""The Live table's put/call (dashboard/assets/app.js, renderLiveTable): every strike of the selected expirations, from
the ladder's per-expiration totals, so over all expirations it is the Levels page's ratio (14 Dec 2026: it summed only
the rows near price and said nothing about it). A reading without the totals falls back to the rows and says so."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

JS = (Path(__file__).resolve().parents[1] / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class LiveTablePutCall(unittest.TestCase):
    def block(self):
        m = re.search(r"\n(  const F = E\.every.*?\n  const pcWhere = .*?;\n)", JS, re.S)
        self.assertIsNotNone(m, "the Live table's put/call block moved: update this test")
        return m.group(1)

    def run_js(self, E, sel, T):
        js = (f"const E = {json.dumps(E)}, ldSel = new Set({json.dumps(sel)}), all = ldSel.size === 0, on = i => all || ldSel.has(i);\n"
              f"const T = {json.dumps(T)}; const num = (x, d) => x.toFixed(d);\n" + self.block()
              + "\nconsole.log(JSON.stringify({pcOI, pcV, pcWhere}));")
        return json.loads(subprocess.run(["node"], input=js, capture_output=True, encoding="utf-8", check=True).stdout)

    E = [{"oi": [100, 370], "vol": [450, 85]}, {"oi": [20, 10], "vol": [1, 2]}]
    ROWS = [0, 0, 120, 310, 451, 87]                       # the rows near price: what the table used to divide

    def test_every_strike_of_the_selected_expirations(self):
        got = self.run_js(self.E, [], self.ROWS)
        self.assertAlmostEqual(got["pcOI"], 380 / 120)      # all: the whole chain, hand-counted
        self.assertAlmostEqual(got["pcV"], 87 / 451)
        self.assertIn("all expirations (the Levels page's ratios)", got["pcWhere"])
        got = self.run_js(self.E, [1], self.ROWS)
        self.assertAlmostEqual(got["pcOI"], 10 / 20)
        self.assertAlmostEqual(got["pcV"], 2 / 1)
        self.assertIn("the selected expirations", got["pcWhere"])

    def test_an_older_reading_says_it_is_the_rows_only(self):
        got = self.run_js([{"net": 1}, {"net": 2}], [], self.ROWS)
        self.assertAlmostEqual(got["pcOI"], 310 / 120)
        self.assertAlmostEqual(got["pcV"], 87 / 451)
        self.assertIn("only the strikes near price", got["pcWhere"])

    def test_no_calls_is_no_ratio(self):
        got = self.run_js([{"oi": [0, 5], "vol": [0, 3]}], [], self.ROWS)
        self.assertEqual((got["pcOI"], got["pcV"]), (None, None))

    def test_the_help_says_so(self):
        self.assertIn("Put/call ratios over every strike of the selected expirations", JS)
        self.assertNotIn("Put/call ratios over the selected expirations and the rows shown", JS)


if __name__ == "__main__":
    unittest.main()
