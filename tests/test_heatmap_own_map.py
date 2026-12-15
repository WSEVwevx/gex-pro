"""Heatmap columns keep the futures mapping saved with their snapshot (14 Dec 2026, Phase 3.2 check of the columns
against the snapshots: every value matched in index points, but the page mapped every past column with the newest
factor, which put a 9:41 AM zero gamma 11.25 NQ points from where it was). CLAUDE.md: never a later ratio."""
import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from gexsys import heatmap

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")


def snap(asof, fm):
    s = {"asof": asof, "status": "OK", "provider": "TRADIER", "heat": {"base": 26000.0, "w": 25.0, "v": [1.0, -2.0]},
         "zero_gamma": {"price": 26900.0}, "call_wall": {"price": 26700.0}, "put_wall": {"price": 25880.0}}
    if fm is not None:
        s["futures_map"] = fm
    return s


class InTheData(unittest.TestCase):
    def test_each_column_carries_its_own_map(self):
        with tempfile.TemporaryDirectory() as d:
            day = Path(d) / "20261214"; day.mkdir()
            (day / "144100_0.json").write_text(json.dumps(snap("2026-12-14T14:41:00+00:00", {"factor": 1.000755, "offset": 0.0})))
            (day / "200000_0.json").write_text(json.dumps(snap("2026-12-14T20:00:00+00:00", {"factor": 1.000337, "offset": 0.0})))
            (day / "200500_0.json").write_text(json.dumps(snap("2026-12-14T20:05:00+00:00", None)))      # none saved
            (day / "201000_0.json").write_text(json.dumps(snap("2026-12-14T20:10:00+00:00", {"factor": None})))
            cols = heatmap.columns_from(Path(d), datetime(2026, 12, 14, tzinfo=timezone.utc))
        self.assertEqual([(c.get("f"), c.get("o")) for c in cols], [(1.000755, 0.0), (1.000337, 0.0), (None, None), (None, None)])


def piece(start, end="\n}"):
    return start + JS.split(start, 1)[1].split(end, 1)[0] + end


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class OnThePage(unittest.TestCase):
    def run_js(self, expr):
        js = (piece("function colFut(") + "\nconst CK_FRESH_S = 900;\n" + piece("function ckRegimeLine(") + "\n"
              + piece("function ckSavedLevels(") + f"\nconsole.log(JSON.stringify({expr}));")
        return json.loads(subprocess.run(["node"], input=js, capture_output=True, encoding="utf-8", check=True).stdout)

    def test_a_column_with_its_map_uses_it(self):
        # independent: 26900 x 1.000755 = 26920.3095 -> 26920.25 (tick); with the file's 1.000337: 26909.0653 -> 26909
        self.assertEqual(self.run_js('colFut({zg: 26900, f: 1.000755, o: 0}, "zg", 1.000337, 0)'), 26920.25)
        self.assertEqual(self.run_js('colFut({zg: 26900}, "zg", 1.000337, 0)'), 26909.0)                 # older column
        self.assertEqual(self.run_js('colFut({zg: 100, f: 2, o: -5}, "zg", 1, 0)'), 195.0)
        self.assertIsNone(self.run_js('colFut({zg: null, f: 2}, "zg", 1, 0)'))
        self.assertEqual(self.run_js('ckSavedLevels({zg: 26900, cw: 26700, pw: 25880, f: 1.000755, o: 0}, 1.000337, 0)'),
                         {"ZG": 26920.25, "CW": 26720.25, "PW": 25899.5})

    def test_the_regime_line_uses_each_columns_map(self):
        # close 110 at the column's time, zg 50 mapped x2 - 5 = 95 by its own map, sigma 10: 1.5 (the file's map would give 6.0)
        got = self.run_js('ckRegimeLine([[1000, 0, 0, 0, 100], [1060, 0, 0, 0, 110]], [{t: 1125, zg: 50, f: 2, o: -5}], 1, 0, 10, 60, 0, 1e9)')
        self.assertEqual(got, [[1125, 1.5]])

    def test_every_place_that_draws_a_column_level(self):
        for s in ('hmSteady(C.map(c => colFut(c, k, hm.factor, hm.offset)))', 'price: colFut(lastCol, k, hm.factor, hm.offset)',
                  'colFut(col, "zg", hm.factor, hm.offset)'):
            self.assertTrue(s in JS, s)
        self.assertFalse("c[k] * hm.factor" in JS or "lastCol[k] * hm.factor" in JS or "col.zg * hm.factor" in JS)


if __name__ == "__main__":
    unittest.main()
