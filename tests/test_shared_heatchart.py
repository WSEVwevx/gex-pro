"""The heatmap chart is one function that both the Heatmap tab and the Cockpit call (notes: cockpit PR 1).

The Heatmap tab must keep its own settings: its span, its levels and VWAP toggles, and a full redraw after a resize.
"""
import pathlib
import re
import unittest

JS = (pathlib.Path(__file__).resolve().parents[1] / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")


class SharedHeatChart(unittest.TestCase):
    def test_one_chart_function(self):
        self.assertEqual(len(re.findall(r"\bfunction heatChart\(", JS)), 1)
        self.assertEqual(len(re.findall(r"addCandlestickSeries\(\{upColor: lcVar\(\"--good\"\)", JS)), 1)

    def test_the_heatmap_tab_keeps_its_settings(self):
        self.assertIn('const HMC = heatChart($("hmChart"), $("hmTip"), $("hmMsg"), {data: () => hm, span: () => hmSpan, showLv: () => hmShowLv, '
                      'showVw: () => hmShowVw, redraw: () => renderHeatmap()});', JS)

    def test_no_chart_state_outside_the_function(self):
        body = JS.split("function heatChart(", 1)[1].split("\n}\n", 1)[0]
        rest = JS.replace(body, "")
        for name in ("hmChart", "hmCandles", "hmPrim", "hmVw", "hmMarket", "hmReset"):
            self.assertNotRegex(rest, r"\b%s\b(?!\")" % name, name)

    def test_the_heat_reads_its_owner_settings(self):
        prim = JS.split("class HeatPrimitive {", 1)[1].split("\n}\n", 1)[0]
        self.assertNotIn("hmShowLv", prim)
        self.assertIn("this.cfg.showLv()", prim)


if __name__ == "__main__":
    unittest.main()
