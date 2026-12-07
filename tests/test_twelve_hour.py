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

    def test_the_indicator(self):
        pine = (ROOT / "pine" / "nq_es_gex_levels.pine").read_text(encoding="utf-8")
        self.assertNotIn("HH:mm", pine)
        self.assertIn('"EEE h:mm a"', pine)


if __name__ == "__main__":
    unittest.main()
