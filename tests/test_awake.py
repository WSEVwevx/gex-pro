"""gexpro/awake.py: the keep-awake window and the state machine, offline (no Windows call: a fake setter)."""
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from gexpro import awake

NY = ZoneInfo("America/New_York")


def et(s):
    return datetime.fromisoformat(s).replace(tzinfo=NY)


class Window(unittest.TestCase):
    def test_from_the_morning_save_to_close_plus_30(self):
        self.assertFalse(awake.in_session(et("2026-12-02T04:59")))
        self.assertTrue(awake.in_session(et("2026-12-02T05:00")))
        self.assertTrue(awake.in_session(et("2026-12-02T12:00")))
        self.assertTrue(awake.in_session(et("2026-12-02T16:30")))
        self.assertFalse(awake.in_session(et("2026-12-02T16:31")))

    def test_and_the_night_before_a_session_but_not_the_weekend(self):
        self.assertTrue(awake.wanted(et("2026-12-02T04:59")))                # Wednesday's open in 4.5 h
        self.assertTrue(awake.wanted(et("2026-12-02T16:31")))                # Thursday's open in 17 h
        self.assertTrue(awake.wanted(et("2026-12-06T18:00")))                # Sunday evening
        self.assertFalse(awake.wanted(et("2026-12-04T16:31")))               # Friday night
        self.assertFalse(awake.wanted(et("2026-12-06T13:00")))               # Sunday afternoon: more than 20 h

    def test_not_on_holidays_or_weekends(self):
        self.assertIsNone(awake.window(et("2026-11-26T12:00").date()))       # Thanksgiving
        self.assertFalse(awake.wanted(et("2026-12-05T12:00")))               # Saturday

    def test_an_early_close_ends_it_early(self):
        self.assertTrue(awake.wanted(et("2026-11-27T13:30")))                # the day after Thanksgiving, 13:00 close
        self.assertFalse(awake.wanted(et("2026-11-27T13:31")))

    def test_summer_time_too(self):
        self.assertTrue(awake.in_session(et("2026-07-06T05:00")))
        self.assertFalse(awake.in_session(et("2026-07-06T04:59")))


class Machine(unittest.TestCase):
    def make(self, when, ok=True):
        calls, t = [], [et(when)]

        def setter(on):
            calls.append(on)
            return ok
        return awake.KeepAwake(setter=setter, clock=lambda: t[0]), calls, t

    def test_asks_once_in_the_window_and_releases_after(self):
        k, calls, t = self.make("2026-12-04T09:00")
        with self.assertLogs("gexpro.awake", "WARNING"):
            k.check()
        k.check()
        self.assertEqual(calls, [True])
        self.assertTrue(k.status()["on"])
        t[0] = et("2026-12-04T17:00")                     # Friday: no session tomorrow
        with self.assertLogs("gexpro.awake", "WARNING"):
            k.check()
        self.assertEqual(calls, [True, False])
        self.assertFalse(k.status()["on"])

    def test_a_refusal_is_reported_and_retried(self):
        k, calls, _ = self.make("2026-12-02T09:00", ok=False)
        with self.assertLogs("gexpro.awake", "WARNING"):
            k.check()
        self.assertFalse(k.status()["on"])
        self.assertTrue(k.status()["error"])
        with self.assertLogs("gexpro.awake", "WARNING"):
            k.check()                                      # tries again next minute
        self.assertEqual(calls, [True, True])

    def test_an_exception_never_escapes(self):
        def boom(on):
            raise OSError("no kernel32")
        k = awake.KeepAwake(setter=boom, clock=lambda: et("2026-12-02T09:00"))
        with self.assertLogs("gexpro.awake", "WARNING"):
            k.check()
        self.assertIn("OSError", k.status()["error"])

    def test_outside_the_window_it_sets_nothing_on(self):
        k, calls, _ = self.make("2026-12-05T12:00")       # Saturday
        with self.assertLogs("gexpro.awake", "WARNING"):
            k.check()
        self.assertEqual(calls, [False])
        self.assertFalse(k.status()["on"])


if __name__ == "__main__":
    unittest.main()
