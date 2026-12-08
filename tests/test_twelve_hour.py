"""Every time a trader reads is 12-hour, in New York time (owner, 7 Dec 2026): the helper, the site and the indicator."""
import re
import unittest
from datetime import datetime, timezone
from pathlib import Path

from gexsys import marketcal

ROOT = Path(__file__).resolve().parent.parent


class Clock(unittest.TestCase):
    def test_hours_minutes_and_seconds(self):
        utc = lambda h, m=0, s=0: datetime(2026, 12, 7, h, m, s, tzinfo=timezone.utc)     # EST: UTC - 5
        self.assertEqual(marketcal.clock(utc(14, 30)), "9:30 AM")
        self.assertEqual(marketcal.clock(utc(21, 0)), "4:00 PM")
        self.assertEqual(marketcal.clock(utc(17, 0)), "12:00 PM")                           # noon
        self.assertEqual(marketcal.clock(utc(5, 0)), "12:00 AM")                            # midnight
        self.assertEqual(marketcal.clock(utc(19, 29, 5), seconds=True), "2:29:05 PM")

    def test_a_paste_slot(self):
        self.assertEqual(marketcal.slot_text("2026-12-07 13:00"), "Dec 7, 1:00 PM")
        self.assertEqual(marketcal.slot_text("2026-12-07 09:45"), "Dec 7, 9:45 AM")
        self.assertEqual(marketcal.slot_text("2026-12-07 00:30"), "Dec 7, 12:30 AM")
        self.assertEqual(marketcal.day_text(datetime(2026, 12, 8, 3, 0, tzinfo=timezone.utc)), "Dec 7")   # 10 PM ET

    def test_daylight_time(self):
        self.assertEqual(marketcal.clock(datetime(2026, 7, 1, 13, 30, tzinfo=timezone.utc)), "9:30 AM")   # EDT: UTC - 4


class NoTwentyFourHourText(unittest.TestCase):
    def test_python_messages_use_the_helper(self):
        # an hour as %H next to "ET" is a 24-hour time shown to a trader
        for p in ["gexsys", "gexpro", "trackrecord", "briefings", "feeds"]:
            for f in (ROOT / p).rglob("*.py"):
                for i, l in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                    self.assertNotRegex(l, r"%H:%M[^\"']*\} ET", f"{f.name}:{i}")

    def test_the_site(self):
        js = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertFalse("{...ET, hour12:false}" in js, "the top-bar clock is 24-hour")    # (an hour read as a number for logic may be)
        self.assertIn("${hm12(slot.slice(11))} ET", js)                    # the Copy for TradingView button
        self.assertIn("hm12(h.next_publish_et.slice(11))", js)             # the Next paste chip
        self.assertIsNone(re.search(r"\(1[3-9]:[0-5]\d ET\)", js))
        # fixed times in the help and notes: 9:30 AM, never 09:30 (code that matches "09:30" keeps it, without " ET")
        for f in ("assets/app.js", "assets/library.js", "index.html"):
            text = "\n".join(l for l in (ROOT / "dashboard" / f).read_text(encoding="utf-8").splitlines()
                             if not l.lstrip().startswith("//"))                  # comments are for us, not traders
            self.assertIsNone(re.search(r"\b\d{1,2}:[0-5]\d ET", text), f)      # 9:30 AM ET, never 09:30 ET or 9:30 ET

    def test_python_notes_have_no_fixed_24_hour_times(self):
        # string literals a trader can read (docstrings and comments are for us)
        import ast
        pat = re.compile(r"\b\d{1,2}:[0-5]\d ET")
        for p in ["gexsys", "gexpro", "trackrecord", "briefings", "feeds"]:
            for f in (ROOT / p).rglob("*.py"):
                tree = ast.parse(f.read_text(encoding="utf-8"))
                docs = {id(n.body[0].value) for n in ast.walk(tree)
                        if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                        and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
                for n in ast.walk(tree):
                    if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
                        self.assertIsNone(pat.search(n.value), f"{f.name}:{n.lineno}: {n.value[:80]}")

    def test_the_indicator(self):
        pine = (ROOT / "pine" / "nq_es_gex_levels.pine").read_text(encoding="utf-8")
        self.assertNotIn("HH:mm", pine)
        self.assertIn('"EEE h:mm a"', pine)


if __name__ == "__main__":
    unittest.main()
