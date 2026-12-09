"""The ticker names the balanced regime "~GAMMA" (8 Dec 2026): it said "FLIP", the Live table's name for the 0DTE
flip level, so one word meant two things; the Levels card calls the same state "Balanced" with a "~" mark."""
import unittest
from pathlib import Path

JS = (Path(__file__).resolve().parents[1] / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")


class TickerRegime(unittest.TestCase):
    def test_the_three_states(self):
        self.assertIn('const rg = {POSITIVE: "+GAMMA", NEGATIVE: "-GAMMA", INDETERMINATE: "~GAMMA"}[s.regime] || "-";', JS)
        self.assertIn('INDETERMINATE:["Balanced","~",', JS)                  # the card's name and mark for it

    def test_flip_means_only_the_0dte_flip(self):
        self.assertNotIn('INDETERMINATE: "FLIP"', JS)
        self.assertIn('["FLIP", "0DTE flip", (s, lv) => lv.flip]', JS)
