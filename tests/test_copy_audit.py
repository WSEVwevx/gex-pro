"""Launch audit, 8 Dec 2026: words a paying trader reads. Each line here was wrong or misleading before."""
import math
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
LIB = (ROOT / "dashboard" / "assets" / "library.js").read_text(encoding="utf-8")


class Copy(unittest.TestCase):
    def test_no_bare_buy_or_sell_reads_as_an_instruction(self):
        self.assertNotIn('"Buy " : "Sell "', APP)
        self.assertIn('"Dealers buy " : "Dealers sell "', APP)
        self.assertNotIn("Charm flow per day: Buy", LIB)

    def test_no_trading_advice_in_the_reaction_card(self):
        self.assertNotIn("worth fading", APP)
        self.assertNotIn("trade it like", APP)

    def test_simulated_trades_say_hypothetical(self):
        self.assertIn("Hypothetical trades only: no orders are ever placed.", APP)

    def test_twelve_hour_times_and_no_file_names(self):
        self.assertNotIn("before 09:30", APP)
        self.assertNotIn("(is START.bat still running?)", APP)   # the start-up steps may name it

    def test_one_meaning_for_flip_and_for_max_pain(self):
        self.assertNotIn("from the flip (zero gamma)", APP)     # "flip" is the 0DTE level elsewhere
        self.assertNotIn("makes the most options expire worthless", APP)

    def test_futures_not_future(self):
        for s in ("the future's move", "where the future may open", "the future green"):
            self.assertNotIn(s, APP + LIB)

    def test_worked_examples_add_up(self):
        em = 29950 * 0.25 * math.sqrt(1 / 365)                   # one calendar day, as the engine counts time
        self.assertEqual(round(em), 392)
        self.assertIn("about ±392 points at 1σ (29,558 to 30,342) and ±784 at 2σ", LIB)
        self.assertEqual(round(0.124 * 0.006 * 29100), 22)
        self.assertIn("29,100 ≈ −22 NQ points", LIB)


if __name__ == "__main__":
    unittest.main()
