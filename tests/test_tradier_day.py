"""tools/tradier_day.py: one session's Tradier proof from the saved files. Synthetic files only."""
import importlib.util
import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from gexsys.providers import tradier_raw

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("tradier_day", ROOT / "tools" / "tradier_day.py")
TD = importlib.util.module_from_spec(spec)
spec.loader.exec_module(TD)

OPEN = datetime(2026, 12, 7, 14, 30, tzinfo=timezone.utc)        # Monday 09:30 ET


class Day(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        st = tradier_raw.RawStore(self.tmp / "tradier_raw")
        hdr = lambda avail: {"X-Ratelimit-Available": str(avail)}
        # 08:00 ET: before the session, not counted per minute
        st.save("NDX", "/markets/quotes", {"symbols": "NDX"}, 200, hdr(1), b"{}", now=OPEN - timedelta(minutes=90))
        # 09:30 ET minute: 3 calls; 09:31: 1 call, one a quota violation
        for i, a in enumerate((100, 90, 80)):
            st.save("NDX", "/markets/options/chains", {"symbol": "NDX", "expiration": f"2026-12-0{7 + i}"}, 200,
                    hdr(a), b'{"options":null}', now=OPEN + timedelta(seconds=10 * i))
        st.save("SPX", "/markets/options/chains", {"symbol": "SPX", "expiration": "2026-12-07"}, 400, hdr(0),
                b"Quota Violation", now=OPEN + timedelta(seconds=70))
        rows = [(OPEN + timedelta(minutes=30), "pass", "median near-the-money quote age 4 s"),   # 10:00 ET
                (OPEN + timedelta(minutes=150), "pass", "median near-the-money quote age 6 s"),  # 12:00 ET
                (OPEN + timedelta(minutes=355), "fail", "median near-the-money quote age 300 s")]  # 15:25 ET
        f = self.tmp / "tradier_raw" / "NDX" / "20261207" / "checks.jsonl"
        with open(f, "a", encoding="utf-8") as fh:
            for t, s, d in rows:
                fh.write(json.dumps({"at": t.isoformat(), "checks": [
                    {"id": "V3", "status": s, "detail": d, "n": 1},
                    {"id": "V4", "status": "not comparable", "detail": "x", "n": 0}]}) + "\n")
            fh.write(json.dumps({"at": (OPEN + timedelta(hours=8)).isoformat(),             # after the close
                                 "checks": [{"id": "V3", "status": "fail", "detail": "late", "n": 1}]}) + "\n")
        self.r = TD.day_report(self.tmp, date(2026, 12, 7))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_calls_a_minute_headroom_and_failures(self):
        r = self.r
        self.assertTrue(r["trading_day"])
        self.assertEqual(r["files"], 5)
        self.assertEqual(r["calls_per_minute"], {"n_minutes": 2, "median": 2.0, "max": 3})
        self.assertEqual(r["min_available"], 0)
        self.assertEqual((r["not_200"], r["quota_violations"]), ({"400": 1}, 1))
        self.assertEqual(r["paths"], {"/markets/quotes": 1, "/markets/options/chains": 4})

    def test_checks_count_the_session_only_and_v3_is_read_at_the_proof_times(self):
        c = self.r["checks"]["NDX"]
        self.assertEqual(c["fetches_in_session"], 3)
        self.assertEqual(c["tally"]["V3"], {"pass": 2, "fail": 1})
        self.assertEqual(c["tally"]["V4"], {"not comparable": 3})
        self.assertEqual([(p["at_et"], p["fetch_et"], p["status"]) for p in c["v3_proof"]],
                         [("10:00", "10:00:00", "pass"), ("12:00", "12:00:00", "pass"), ("15:30", "15:25:00", "fail")])
        self.assertIn("V3 at 15:30 ET (fetch 15:25:00): fail", TD.text(self.r))

    def test_a_day_with_nothing_saved(self):
        r = TD.day_report(self.tmp, date(2026, 12, 8))
        self.assertEqual((r["files"], r["calls_per_minute"]["n_minutes"], r["checks"]), (0, 0, {}))


if __name__ == "__main__":
    unittest.main()
