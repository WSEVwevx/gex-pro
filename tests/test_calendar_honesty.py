"""An empty economic calendar means "nothing scheduled", never "the calendar did not load" (verify-all Phase 3.3,
13 Dec 2026). The morning brief said "no high- or medium-impact events" and the Cockpit "none ahead" whatever the
reason, so a calendar that never loaded read as a quiet day."""
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from briefings import compose
from gexpro import context

JS = (Path(__file__).resolve().parent.parent / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")


def feeds(cal=None, fail=False):
    def get():
        if fail:
            raise RuntimeError("feed object broken")
        return cal
    return SimpleNamespace(calendar=SimpleNamespace(get=get), posts=SimpleNamespace(get=lambda: {"posts": []}))


class Context(unittest.TestCase):
    gex = SimpleNamespace(workers={})

    def test_a_loaded_calendar_with_no_events_is_a_quiet_day(self):
        ctx = context.snapshot(self.gex, feeds({"events": [], "fetched_at": "2026-12-14T12:00:00+00:00"}))
        self.assertEqual(ctx["events"], [])
        self.assertIsNone(ctx["calendar_off"])

    def test_a_calendar_that_never_loaded_is_unavailable(self):
        ctx = context.snapshot(self.gex, feeds({"events": [], "fetched_at": None}))
        self.assertEqual(ctx["calendar_off"], "the economic calendar has not loaded yet")

    def test_a_calendar_that_cannot_be_read_is_unavailable_and_logged(self):
        with self.assertLogs("gexpro.context", "WARNING"):
            ctx = context.snapshot(self.gex, feeds(fail=True))
        self.assertEqual(ctx["calendar_off"], "the economic calendar could not be read")


class Brief(unittest.TestCase):
    def brief(self, off):
        ctx = {"now": datetime(2026, 12, 14, 13, 0, tzinfo=timezone.utc).isoformat(), "markets": [], "events": [],
               "posts": [], "calendar_off": off}
        return compose.compose("nyam", ctx, datetime(2026, 12, 14, 14, 0, tzinfo=timezone.utc), date(2026, 12, 14))

    def calendars(self, b):
        return b.get("calendar") or (b.get("brief") or {}).get("calendar") or []

    def test_the_brief_says_unavailable_and_why(self):
        cals = self.calendars(self.brief("the economic calendar has not loaded yet"))
        self.assertTrue(cals)
        self.assertTrue(all(c["unavailable"] == "the economic calendar has not loaded yet" for c in cals))

    def test_a_quiet_day_is_not_marked_unavailable(self):
        self.assertTrue(all("unavailable" not in c for c in self.calendars(self.brief(None))))

    def test_the_page_shows_it(self):
        self.assertIn("c.unavailable ? `unavailable: ${esc(c.unavailable)}.`", JS)
        self.assertIn('(news && news.fetched_at ? "none ahead" : "unavailable")', JS)
        self.assertIn(': news && news.fetched_at ? "in the loaded calendar" : "calendar unavailable"}', JS)


if __name__ == "__main__":
    unittest.main()
