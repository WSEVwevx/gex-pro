"""One calendar (CLAUDE.md, Time; verify-all Phase 3.4): the cash open and close come from gexsys/marketcal.py. The app
code may not spell 09:30 or 16:00 anywhere else. trackrecord and briefings may not import gexsys
(tests/test_architecture.py), so each keeps the times as one named constant, proven here equal to marketcal's.
The independent recounts in tools/ keep their own calendars on purpose (they share nothing with gexsys)."""
import re
import unittest
from datetime import date
from pathlib import Path

from briefings import schedule
from gexsys import marketcal
from trackrecord import component, reactions

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ("gexsys", "gexpro", "trackrecord", "feeds", "briefings")
SESSION_TIME = re.compile(r"time\(\s*0?9\s*,\s*30\s*\)|time\(\s*16\s*(?:,\s*0+\s*)?\)|hour\s*=\s*0?9\s*,\s*minute\s*=\s*30"
                          r"|hour\s*=\s*16\b|\b9\s*\*\s*60\s*\+\s*30\b|\b16\s*\*\s*60\b")
# the named constants the boundary needs, and marketcal itself
ALLOWED = {("gexsys/marketcal.py", None),
           ("trackrecord/reactions.py", "OPEN = time(9, 30)"),
           ("briefings/schedule.py", "CASH_OPEN, CASH_CLOSE = time(9, 30), time(16, 0)")}


class OneCalendar(unittest.TestCase):
    def test_no_session_time_outside_the_calendar(self):
        found = []
        for pkg in PACKAGES:
            for f in sorted((ROOT / pkg).rglob("*.py")):
                rel = f.relative_to(ROOT).as_posix()
                if (rel, None) in ALLOWED:
                    continue
                for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                    code = line.split("#")[0]
                    if SESSION_TIME.search(code) and (rel, code.strip()) not in ALLOWED:
                        found.append(f"{rel}:{n}: {line.strip()[:110]}")
        self.assertEqual(found, [], "use gexsys.marketcal (RTH_OPEN, rth_open_dt, rth_close, rth_close_dt)")

    def test_the_named_constants_are_the_calendar_s(self):
        regular = date(2026, 12, 14)                                    # a Monday, a full session
        self.assertTrue(marketcal.is_trading_day(regular))
        self.assertEqual(reactions.OPEN, marketcal.RTH_OPEN)
        self.assertEqual(component.OPEN, marketcal.RTH_OPEN)
        self.assertEqual(schedule.CASH_OPEN, marketcal.RTH_OPEN)
        self.assertEqual(schedule.CASH_CLOSE, marketcal.rth_close(regular))

    def test_the_scan_sees_each_spelling(self):
        for s in ("time(9, 30)", "time(09,30)", "time(16, 0)", "time(16)", "x.replace(hour=9, minute=30)",
                  "dt.replace(hour=16)", "m - (9 * 60 + 30)", "16 * 60"):
            self.assertTrue(SESSION_TIME.search(s), s)
        for s in ("time(9, 0)", "time(19, 30)", "time(13, 0)", "hour=19", "6 * 60 + 30"):
            self.assertFalse(SESSION_TIME.search(s), s)


if __name__ == "__main__":
    unittest.main()
