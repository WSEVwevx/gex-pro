"""Heatmap: a column whose options were not trading (NDX after the close, 7-8 Dec 2026: the owner read the flat overnight
bands as "the levels aren't even updating") is marked "held from the close", in the data, the chart and the tooltip."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from gexsys import heatmap

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")


def snap(asof, fwd):
    return {"asof": asof, "status": "OK", "provider": "TRADIER", "heat": {"base": 100.0, "w": 5.0, "v": [1.0, -2.0]},
            "zero_gamma": 101.0, "call_wall": 110.0, "put_wall": 90.0, "forward": fwd}


class HeldInTheData(unittest.TestCase):
    def test_the_engine_flag_decides(self):
        self.assertTrue(heatmap.held({"forward": {"options_live": False, "reference_source": "anything"}}))
        self.assertFalse(heatmap.held({"forward": {"options_live": True}}))

    def test_older_snapshots_by_their_reference_text(self):
        # 7 Dec 2026 snapshots, saved before the flag existed
        self.assertTrue(heatmap.held({"forward": {"reference_source":
                                                  "quoted price (the market is closed and NDXP options do not trade now)"}}))
        self.assertFalse(heatmap.held({"forward": {"reference_source": "SPXW 2026-12-08 parity forward"}}))
        self.assertFalse(heatmap.held({}))                                   # no forward path: nothing claimed

    def test_columns_carry_it(self):
        with tempfile.TemporaryDirectory() as d:
            day = Path(d) / "20261208"; day.mkdir()
            (day / "053045_0.json").write_text(json.dumps(snap("2026-12-08T05:30:45+00:00", {"options_live": False})))
            (day / "143000_0.json").write_text(json.dumps(snap("2026-12-08T14:30:00+00:00", {"options_live": True})))
            from datetime import datetime, timezone
            cols = heatmap.columns_from(Path(d), datetime(2026, 12, 8, tzinfo=timezone.utc))
        self.assertEqual([c.get("held", False) for c in cols], [True, False])

    def test_the_engine_records_it(self):
        src = (ROOT / "gexsys" / "engine.py").read_text(encoding="utf-8")
        self.assertIn('"options_live": live,', src)


def held_runs(times, cols):
    fn = "function hmHeld(times, cols){" + JS.split("function hmHeld(times, cols){", 1)[1].split("\n}\n", 1)[0] + "\n}"
    src = "const HM_GAP_S = 5400;\n" + fn + f"\nconsole.log(JSON.stringify(hmHeld({json.dumps(times)}, {json.dumps(cols)})))"
    return json.loads(subprocess.run(["node"], input=src, capture_output=True, encoding="utf-8", check=True).stdout)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class HeldOnTheChart(unittest.TestCase):
    T = [k * 300 for k in range(40)]

    def test_a_held_stretch_is_one_run_until_a_live_snapshot(self):
        cols = [{"_bar": 0, "t": 0, "held": True}, {"_bar": 1800, "t": 1800, "held": True}, {"_bar": 6000, "t": 6000}]
        self.assertEqual(held_runs(self.T, cols), [[0, 19, False]])

    def test_a_held_snapshot_too_old_is_the_gap_not_held(self):
        self.assertEqual(held_runs(self.T, [{"_bar": 0, "t": 0, "held": True}]), [[0, 18, False]])

    def test_moved_and_held_are_separate_runs(self):
        cols = [{"_bar": 0, "t": 0, "held": True}, {"_bar": 1800, "t": 1800, "held": True, "moved": True}]
        self.assertEqual(held_runs(self.T, cols), [[0, 5, False], [6, 24, True]])

    def test_the_label_and_the_tooltip(self):
        self.assertIn("hm._held = hmHeld(hm._times, hm._cols);", JS)
        self.assertIn('"held from the close: these options are not trading now"', JS)
        self.assertIn("options closed: the close's chain at the futures' price", JS)
        self.assertIn("held from the last close: these options are not trading now", JS)


if __name__ == "__main__":
    unittest.main()
