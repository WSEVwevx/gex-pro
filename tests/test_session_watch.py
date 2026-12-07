"""tools/session_watch.py: the session recorder and its report, offline (a fake app, a fake clock, a temp folder)."""
import importlib.util
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("session_watch", ROOT / "tools" / "session_watch.py")
SW = importlib.util.module_from_spec(spec)
spec.loader.exec_module(SW)
NY = ZoneInfo("America/New_York")


def app(stream="ok", zg=21000.0, live=True):
    def fetch(path):
        if path == "/api/about":
            return {"commit": "abc1234", "behind": 0, "awake": {"on": True}}
        if path == "/api/sources":
            return [{"name": "Live option vol (LSE stream)", "status": stream, "detail": "connected since 09:25 ET"},
                    {"name": "NQ chain", "status": "ok", "detail": ""}]
        return {"summary": {"status": "OK", "asof": "t", "zero_gamma": {"price": zg}, "call_wall": {"price": 21500},
                            "put_wall": {"price": 20500}, "regime": "POSITIVE",
                            "smile": {"fits": {"big": [1, 2]}, "live": {"zero_dte": True, "fitted": 9} if live else None}},
                "computed_at": "t", "health": {"status": "ok", "age_s": 30}}
    return fetch


class Record(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"LOCALAPPDATA": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def run_session(self, fetches, start="2026-12-02T09:00", every=300.0, jump_at=None):
        t = [datetime.fromisoformat(start).replace(tzinfo=NY)]
        it = iter(fetches)
        cur = [next(it)]

        def sleep(s):
            t[0] += timedelta(seconds=s if t[0].strftime("%H:%M") != jump_at else 3600)
            cur[0] = next(it, cur[0])
        extra = (3600 - every) if jump_at else 0
        return SW.record(every, until=t[0] + timedelta(seconds=every * (len(fetches) - 1) + extra), fetch=lambda p: cur[0](p),
                         clock=lambda: t[0], sleep=sleep)

    def test_one_line_per_sample_without_the_big_fit_tables(self):
        path = self.run_session([app(), app(), app()])
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(path.name, "2026-12-02.jsonl")
        self.assertNotIn("big", lines[0])                       # the fit tables are not copied
        self.assertIn('"zero_dte":true', lines[0])

    def test_report_shows_changes_gaps_and_downtime(self):
        def down(p):
            raise OSError("refused")
        self.run_session([app(), app(stream="down", zg=21100.0), down, app()], jump_at="09:05")
        rep = SW.report(date(2026, 12, 2))
        self.assertIn("4 samples", rep)
        self.assertIn("09:05-10:05 ET (60 min)", rep)                      # the PC slept or the recorder stopped
        self.assertIn("app not answering: 1 samples", rep)
        self.assertIn("Live option vol (LSE stream): ok -> down", rep)
        self.assertIn("zero gamma 21000.0 to 21100.0", rep)
        self.assertIn("0DTE in 3", rep)

    def test_a_crashing_app_never_stops_the_recorder(self):
        s = SW.sample(lambda p: (_ for _ in ()).throw(ValueError("bad json")))
        self.assertIn("down", s)

    def test_tradier_tier_quote_ages_are_logged_and_summarised_in_the_session_only(self):
        def with_tiers(near, far):
            base = app()

            def fetch(path):
                if path == "/api/sources":
                    return base(path) + [{"name": "Tradier options chain (this PC only)", "status": "ok",
                                          "tiers": {"NDX": {"near_at": "x", "age_s": {"near": near, "far": far}}}}]
                return base(path)
            return fetch
        self.run_session([with_tiers(4.0, 200.0), with_tiers(6.0, 20.0), with_tiers(8.0, None), with_tiers(900.0, 1.0)],
                         start="2026-12-02T15:45")                            # the last sample is 16:00: after the close
        rep = SW.report(date(2026, 12, 2))
        self.assertIn("NDX near tier quote age: median 6 s, max 8 s over 3 samples", rep)
        self.assertIn("NDX far tier quote age: median 110 s, max 200 s over 2 samples", rep)

    def test_a_failing_row_records_its_error(self):
        # 7 Dec 2026: the Tradier row went "failing" three times and the log kept no reason (it read "detail" only)
        def failing(path):
            base = app()
            if path == "/api/sources":
                return base(path) + [{"name": "Tradier options chain (this PC only)", "status": "failing",
                                      "error": "HTTP 504 Gateway Timeout", "detail": "calls since start 9"}]
            return base(path)
        self.run_session([app(), failing])
        rep = SW.report(date(2026, 12, 2))
        self.assertIn("Tradier options chain (this PC only): - -> failing  HTTP 504 Gateway Timeout", rep)

    def test_far_tier_target_is_its_refresh_and_early_closes_end_the_session(self):
        def with_tiers(near, far):
            base = app()

            def fetch(path):
                if path == "/api/sources":
                    return base(path) + [{"name": "Tradier options chain (this PC only)", "status": "ok",
                                          "tiers": {"NDX": {"age_s": {"near": near, "far": far}}}}]
                return base(path)
            return fetch
        # 27 Nov 2026 closes at 13:00 ET: the 13:00 sample is after the close
        self.run_session([with_tiers(4.0, 200.0), with_tiers(6.0, 250.0), with_tiers(900.0, 900.0)], start="2026-11-27T12:50")
        rep = SW.report(date(2026, 11, 27))
        self.assertIn("NDX near tier quote age: median 5 s, max 6 s over 2 samples in the session (target: under 120 s)", rep)
        self.assertIn(f"NDX far tier quote age: median 225 s, max 250 s over 2 samples in the session (target: under {SW.FAR_S + 120} s)", rep)

    def test_no_log_says_so(self):
        self.assertIn("no session log", SW.report(date(2026, 12, 3)))

    def test_it_stops_30_minutes_after_the_close(self):
        self.assertEqual(SW.end_of(date(2026, 12, 2)).astimezone(NY).strftime("%H:%M"), "16:30")
        self.assertEqual(SW.end_of(date(2026, 11, 27)).astimezone(NY).strftime("%H:%M"), "13:30")   # early close


if __name__ == "__main__":
    unittest.main()
