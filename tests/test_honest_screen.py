"""The review fixes of 12 Dec 2026: the Bias shows its own record, stale levels warn in the session."""
import json
import subprocess
import unittest
from pathlib import Path

JS = (Path(__file__).resolve().parents[1] / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")


class BiasRecord(unittest.TestCase):
    def run_record(self, trk):
        i = JS.index("function biasRecord(){"); j = JS.index("\nfunction renderBias", i)
        code = ("const pct = x => Math.round(x * 100) + '%'; let market = 'NQ'; let trk = " + json.dumps(trk) + ";\n"
                + JS[i:j] + "\nconsole.log(JSON.stringify(biasRecord()));")
        return json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, encoding="utf-8", check=True).stdout)

    def test_below_the_baseline_says_no_edge(self):
        r = self.run_record({"stats": {"NQ": {"bias": {"n": 9, "k": 2, "rate": 0.2222, "baseline": 0.6667}}}})
        self.assertTrue(r["below"])
        self.assertEqual(r["text"], "No edge so far: right 22% (2 of 9 calls) · always picking the more common direction: 67%")

    def test_above_the_baseline_and_no_data(self):
        r = self.run_record({"stats": {"NQ": {"bias": {"n": 40, "k": 30, "rate": 0.75, "baseline": 0.6}}}})
        self.assertFalse(r["below"])
        self.assertTrue(r["text"].startswith("Track record: right 75% (30 of 40 calls)"))
        self.assertIsNone(self.run_record({"stats": {"NQ": {"bias": {"n": 0}}}}))
        self.assertIsNone(self.run_record(None))

    def test_shown_on_the_bias_card_and_briefing(self):
        self.assertEqual(JS.count("(biasRecord())"), 2)


class StaleInSession(unittest.TestCase):
    def test_the_rule(self):
        self.assertIn('const cashNow = sessionPhase(new Date(), data && data.calendar).phase === "cash session";', JS)
        # the limits by session state (Phase 3.2, 14 Dec 2026): run in node in tests/test_freshness.py test_the_behind_rule
        self.assertIn('const slow = !STATIC && !!s && (cashNow ? ageS > 60 * rthMin', JS)
        self.assertIn('const rthMin = s && s.chain === "tradier" ? (FR ? FR.levels_rth_tradier : 3) : (FR && ageLimit("levels")) || 6;', JS)
        self.assertIn('document.body.classList.toggle("stale-data", !!lag || slow);', JS)
        self.assertIn('"the refresh is behind"} ${esc(STATE_WORD[stateAt(Date.now())] || "")}. Data health says why.', JS)


if __name__ == "__main__":
    unittest.main()
