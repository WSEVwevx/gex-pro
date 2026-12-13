"""tools/replay_recount.py and the replay it stands on (owner, 13 Dec 2026: "make sure that tradier recount passes").

The replay used to answer every saved call with no headers, so the provider could not see when Tradier answered: a
chain answered after its own expiry (QQQ's 0DTE at 4:00:19 PM on 7 Dec) was priced in a replay while the live app had
left it out, and the recount of that pass differed by about 1.0B.
"""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from gexsys import marketcal
from gexsys.providers import tradier, tradier_raw
from gexsys.providers.tradier_replay import Opener, key, load
from tests.test_tradier import CLEAN, NOW, Fake
from tools import replay_recount

UTC = timezone.utc


def record(root: Path) -> None:
    """One fake Tradier pass at 11:00 AM ET on 7 Dec 2026, saved as the app saves it."""
    store = tradier_raw.RawStore(root / "tradier_raw")
    real_save = store.save
    store.save = lambda *a, **k: real_save(*a, **{**k, "now": NOW})
    p = tradier.TradierProvider(token="test-token-not-real", opener=Fake(), clock=NOW.timestamp,
                                limiter=SimpleNamespace(wait=lambda: None), raw=store)
    p.fetch_snapshot("NDX", 45, True)


class ReplayHeaders(unittest.TestCase):
    def test_each_saved_response_comes_back_with_its_own_date(self):
        t = datetime(2026, 12, 7, 20, 59, 57, tzinfo=UTC)
        path, params = "/markets/options/chains", {"symbol": "QQQ", "expiration": "2026-12-07", "greeks": "true"}
        calls = {key(path, params): [(t + timedelta(seconds=22), b"{}", "Mon, 07 Dec 2026 21:00:19 GMT")]}
        req = SimpleNamespace(full_url="https://api.tradier.com/v1" + path + "?" + "&".join(f"{k}={v}" for k, v in params.items()))
        resp = Opener(calls, t, t + timedelta(minutes=1))(req)
        self.assertEqual(resp.headers.get("Date"), "Mon, 07 Dec 2026 21:00:19 GMT")
        self.assertEqual(resp.read(), b"{}")

    def test_a_record_without_a_date_still_answers(self):
        t = datetime(2026, 12, 7, 16, 0, tzinfo=UTC)
        calls = {key("/markets/quotes", {"symbols": "NDX"}): [(t, b"{}", None)]}
        req = SimpleNamespace(full_url="https://api.tradier.com/v1/markets/quotes?symbols=NDX")
        self.assertEqual(Opener(calls, t, t + timedelta(minutes=1))(req).headers, {})

    def test_load_keeps_the_date_the_server_sent(self):
        with mock.patch.dict(os.environ, CLEAN, clear=True), tempfile.TemporaryDirectory() as tmp:
            record(Path(tmp))
            calls, starts = load(Path(tmp) / "tradier_raw" / "NDX" / "20261207")
            self.assertTrue(starts)
            self.assertTrue(all(len(x) == 3 for v in calls.values() for x in v))


class Choosing(unittest.TestCase):
    def test_every_nth_session_pass_and_the_last(self):
        day = datetime(2026, 12, 7, 14, 0, tzinfo=UTC)                     # 9:00 AM ET, before the open
        starts = [day + timedelta(minutes=10 * i) for i in range(50)]      # to 5:10 PM ET
        rth = [t for t in starts if marketcal.session_state(t) == "RTH"]
        got = replay_recount.passes(starts, 10)
        self.assertEqual(got[0], rth[0])
        self.assertEqual(got[-1], rth[-1])
        self.assertTrue(all(marketcal.session_state(t) == "RTH" for t in got))
        self.assertEqual(len(got), len(rth[::10]) + (rth[-1] not in rth[::10]))

    def test_the_newest_day_with_a_session_pass(self):
        with mock.patch.dict(os.environ, CLEAN, clear=True), tempfile.TemporaryDirectory() as tmp:
            record(Path(tmp))
            later = Path(tmp) / "tradier_raw" / "NDX" / "20261212"            # a weekend day: nothing in the session
            later.mkdir(parents=True)
            (later / "010000_000000_1.gz").write_bytes(b"")
            day, calls, starts = replay_recount.session_day(Path(tmp) / "tradier_raw", "NDX")
            self.assertEqual(day, "20261207")
            self.assertIsNone(replay_recount.session_day(Path(tmp) / "nothing", "NDX"))


class EndToEnd(unittest.TestCase):
    def test_a_saved_pass_rebuilt_by_the_app_matches_the_recount(self):
        with mock.patch.dict(os.environ, CLEAN, clear=True), tempfile.TemporaryDirectory() as tmp:
            record(Path(tmp))
            raw = Path(tmp) / "tradier_raw"
            day, calls, starts = replay_recount.session_day(raw, "NDX")
            t0 = [t for t, s in starts if s.split(",")[0] == "NDX"][0]
            with mock.patch("urllib.request.urlopen", side_effect=AssertionError("no network in a replay")):
                ok, text = replay_recount.one("NQ", raw, calls, t0, t0 + timedelta(minutes=5))
            self.assertTrue(ok, text)
            self.assertIn("ALL MATCH", text)


if __name__ == "__main__":
    unittest.main()
