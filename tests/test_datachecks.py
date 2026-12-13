"""Data checks V1-V4 (gexsys/datachecks.py; notes/prompts/tradier.md checks register): each passes on good data,
fails on purpose on bad data, and says "not comparable" instead of passing when the data can't be compared."""
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from gexsys import datachecks as D
from gexsys.providers import tradier

MON_1100 = datetime(2026, 12, 7, 16, 0, tzinfo=timezone.utc)      # Monday 11:00 ET, in the session
SUN = datetime(2026, 12, 6, 16, 0, tzinfo=timezone.utc)
K = lambda i: ("NDXP", date(2026, 12, 11), 26000.0 + i, "C")


class V1(unittest.TestCase):
    def test_equal_open_interest_passes(self):
        oi = {K(i): 100.0 + i for i in range(200)}
        r = D.v1_open_interest(oi, dict(oi), MON_1100, MON_1100 - timedelta(hours=3))
        self.assertEqual((r["status"], r["n"]), ("pass", 200))

    def test_a_few_different_contracts_fail_and_are_named(self):
        t = {K(i): 100.0 for i in range(100)}
        o = dict(t)
        o[K(1)], o[K(2)] = 150.0, 50.0                                      # 98% equal, totals equal
        r = D.v1_open_interest(t, o, MON_1100, MON_1100)
        self.assertEqual(r["status"], "fail")
        self.assertIn("26001C", r["detail"])

    def test_totals_off_by_more_than_a_tenth_of_a_percent_fail(self):
        t = {K(i): 1000.0 for i in range(1000)}
        o = dict(t)
        o[K(0)] = 3000.0                                                    # 99.9% equal, totals +0.2%
        self.assertEqual(D.v1_open_interest(t, o, MON_1100, MON_1100)["status"], "fail")

    def test_different_days_are_not_comparable(self):
        oi = {K(0): 1.0}
        r = D.v1_open_interest(oi, oi, MON_1100, MON_1100 - timedelta(days=3))
        self.assertEqual(r["status"], D.NC)
        self.assertEqual(D.v1_open_interest(oi, oi, MON_1100, None)["status"], D.NC)
        before_6 = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)        # 05:00 ET: OI not updated yet
        self.assertEqual(D.v1_open_interest(oi, oi, MON_1100, before_6)["status"], D.NC)


class V2(unittest.TestCase):
    def test_todays_expiry_must_be_there_on_a_trading_day(self):
        r = D.v2_complete(1000, [date(2026, 12, 8)], {"contracts": 1000, "expiries": 1}, date(2026, 12, 7), MON_1100)
        self.assertEqual(r["status"], "fail")

    def test_within_ten_percent_passes_outside_fails(self):
        exps = [date(2026, 12, 7), date(2026, 12, 8)]
        prev = {"contracts": 1000, "expiries": 2}
        self.assertEqual(D.v2_complete(1050, exps, prev, date(2026, 12, 7), MON_1100)["status"], "pass")
        self.assertEqual(D.v2_complete(800, exps, prev, date(2026, 12, 7), MON_1100)["status"], "fail")
        self.assertEqual(D.v2_complete(800, exps, None, date(2026, 12, 7), MON_1100)["status"], D.NC)


class V3(unittest.TestCase):
    def test_fresh_quotes_and_a_good_clock_pass(self):
        self.assertEqual(D.v3_quote_age(30, 0.4, MON_1100)["status"], "pass")
        self.assertEqual(D.v3_quote_age(300, 0.4, MON_1100)["status"], "fail")
        self.assertEqual(D.v3_quote_age(30, 5.0, MON_1100)["status"], "fail")          # PC clock 5 s off
        self.assertEqual(D.v3_quote_age(30, 0.0, SUN)["status"], D.NC)


class V4(unittest.TestCase):
    def test_a_timed_big_gap_fails_an_untimed_one_is_only_reported(self):
        t = MON_1100
        self.assertEqual(D.v4_spot(26000, t, 25900, t, [], t)["status"], "fail")      # 0.39%, same second
        self.assertEqual(D.v4_spot(26000, None, 25900, t, [], t)["status"], D.NC)     # NDX has no time
        self.assertEqual(D.v4_spot(26000, t, 25999, t, [], t)["status"], "pass")

    def test_the_session_median_fails_after_ten_fetches(self):
        t = MON_1100
        r = D.v4_spot(26000, None, 25980, t, [0.0008] * 9, t)
        self.assertEqual((r["status"], r["n"]), ("fail", 10))
        self.assertEqual(D.v4_spot(26000, None, 25999, t, [0.0001] * 9, t)["status"], "pass")
        self.assertEqual(D.v4_spot(26000, t, 25000, t, [], SUN)["status"], D.NC)

    def test_failures_become_snapshot_warnings(self):
        w = D.warnings([{"id": "V1", "status": "fail", "detail": "x"}, {"id": "V2", "status": "pass", "detail": "y"},
                        {"id": "V3", "status": D.NC, "detail": "z"}])
        self.assertEqual(w, ["check V1 failed: x"])


class InTheProvider(unittest.TestCase):
    """V1-V4 run on each Tradier fetch, log to the raw folder, and show in the snapshot and Data health."""
    def test_checks_run_log_and_flag(self):
        import json
        import os
        from unittest import mock
        from gexsys.providers import tradier, tradier_raw
        from tests.test_tradier import CLEAN, NOW, Fake, Resp
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, CLEAN, clear=True):
            occ = Path(tmp) / "occ_cache"
            occ.mkdir()
            # OCC says the 26000 call has 999 open, Tradier says 100: V1 must fail and name it
            (occ / "occ_NDX.txt").write_text("Series Search Results for NDX\nNDXP\tx\t2026\t12\t07\t26000\t000\tC P\t999\t100\t0\n")
            t9 = (NOW - timedelta(hours=2)).timestamp()                           # fetched 09:00 ET the same day
            os.utime(occ / "occ_NDX.txt", (t9, t9))
            f = Fake()
            opener = lambda req, timeout=None: Resp(f(req).read(), "Mon, 07 Dec 2026 16:00:00 GMT")
            p = tradier.TradierProvider(token="test-token-not-real", opener=opener, clock=NOW.timestamp,
                                        limiter=SimpleNamespace(wait=lambda: None),
                                        raw=tradier_raw.RawStore(Path(tmp) / "raw"), occ_cache=occ,
                                        yahoo=lambda s: (26000.0, NOW))
            s = p.fetch_snapshot("NDX", 45, True)
            got = {r["id"]: r["status"] for r in p.checks["NDX"]}
            self.assertEqual(got["V1"], "fail")
            self.assertEqual(got["V3"], "pass")
            self.assertIn("V4", got)
            self.assertTrue(any(x.startswith("check V1 failed") for x in s.warnings))
            log = (Path(tmp) / "raw" / "NDX" / "20261207" / "checks.jsonl").read_text().splitlines()
            self.assertEqual(len(log), 1)
            self.assertEqual(len(json.loads(log[0])["checks"]), 4)
            note = p.health_row()["note"]
            self.assertIn("NDX: ", note)
            self.assertIn("failed: open interest vs OCC", note)
            self.assertNotIn("V1", note)

    def test_check_summary_in_words(self):
        res = [{"id": "V1", "status": "not comparable"}, {"id": "V2", "status": "pass"},
               {"id": "V3", "status": "fail"}, {"id": "V4", "status": "not comparable"}]
        self.assertEqual(tradier.check_summary("NDX", res), "NDX: 1 of 4 checks passed; failed: quote age; "
                                                              "not comparable now: open interest vs OCC, index price vs Yahoo")
        self.assertEqual(tradier.check_summary("QQQ", [{"id": "V2", "status": "pass"}]), "QQQ: 1 of 1 check passed")


if __name__ == "__main__":
    unittest.main()


class ReviewFixes(unittest.TestCase):
    """/code-review 6 Dec: V4's session median uses time-matched gaps only; no Yahoo request outside the session."""
    def _p(self, yahoo):
        from gexsys.providers import tradier
        return tradier.TradierProvider(token="x", limiter=SimpleNamespace(wait=lambda: None), yahoo=yahoo)

    def test_untimed_gaps_never_build_a_failing_median(self):
        p = self._p(lambda s: (25900.0, MON_1100 - timedelta(minutes=15)))      # a delayed Yahoo
        for _ in range(12):
            v4 = p._checks("SPX", 26000.0, MON_1100, [], MON_1100)[3]
        self.assertEqual(v4["status"], D.NC)
        self.assertNotIn("SPX", p._v4)

    def test_no_yahoo_request_outside_the_session(self):
        calls = []
        p = self._p(lambda s: calls.append(s))
        p._checks("SPX", 26000.0, SUN, [], SUN)
        self.assertEqual(calls, [])
