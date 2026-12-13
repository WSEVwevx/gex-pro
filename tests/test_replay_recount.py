"""tools/replay_recount.py and the replay it stands on (owner, 13 Dec 2026: "make sure that tradier recount passes").

The replay used to answer every saved call with no headers, so the provider could not see when Tradier answered: a
chain answered after its own expiry (QQQ's 0DTE at 4:00:19 PM on 7 Dec) was priced in a replay while the live app had
left it out, and the recount of that pass differed by about 1.0B. It also passed over failed answers: on 7 Dec Tradier's
gateway answered 504 for QQQ's chain at 11:59:59 AM ET (the live app left QQQ out) and for SPX's 0DTE chain at 2:30:09 PM
(the live app made no ES levels), so the replay priced chains the live app never had and the recount crashed on the
error page. The recount's replay now serves them as the errors they were.
"""
import io
import os
import urllib.error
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
            self.assertTrue(all(len(x) == 4 and x[3] == 200 for v in calls.values() for x in v))


class FailedAnswers(unittest.TestCase):
    PATH, PARAMS = "/markets/options/chains", {"symbol": "QQQ", "expiration": "2026-12-14", "greeks": "true"}
    T = datetime(2026, 12, 7, 16, 59, 59, tzinfo=UTC)

    def opener(self, faithful):
        page = b"<!DOCTYPE html><html><title>Error</title></html>"
        calls = {key(self.PATH, self.PARAMS): [(self.T + timedelta(seconds=13), page, None, 504),
                                               (self.T + timedelta(seconds=15), b'{"options": null}', None, 200)]}
        return Opener(calls, self.T, self.T + timedelta(minutes=1), faithful=faithful)

    def req(self):
        return SimpleNamespace(full_url="https://api.tradier.com/v1" + self.PATH + "?"
                               + "&".join(f"{k}={v}" for k, v in self.PARAMS.items()))

    def test_the_recount_s_replay_serves_a_failed_answer_as_the_error_it_was_then_the_retry(self):
        op = self.opener(True)
        with self.assertRaises(urllib.error.HTTPError) as e:
            op(self.req())
        self.assertEqual(e.exception.code, 504)
        self.assertEqual(op(self.req()).read(), b'{"options": null}')          # the next call: the retry's answer

    def test_by_default_a_failed_answer_is_passed_over(self):
        self.assertEqual(self.opener(False)(self.req()).read(), b'{"options": null}')   # flow study, forward replay


def record_with_a_504(root: Path, symbol: str) -> None:
    """The pass of record(), but Tradier's gateway answers 504 for `symbol`'s chain calls."""
    store = tradier_raw.RawStore(root / "tradier_raw")
    real_save = store.save
    store.save = lambda *a, **k: real_save(*a, **{**k, "now": NOW})
    fake = Fake()

    def opener(req, timeout=None):
        if "/options/chains" in req.full_url and f"symbol={symbol}" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 504, "Gateway Time-out", {}, io.BytesIO(b"<!DOCTYPE html>"))
        return fake(req, timeout)
    p = tradier.TradierProvider(token="test-token-not-real", opener=opener, clock=NOW.timestamp,
                                limiter=SimpleNamespace(wait=lambda: None), raw=store)
    p.sleep = lambda s: None
    try:
        p.fetch_snapshot("NDX", 45, True)
    except tradier.ProviderError:
        pass                                                   # the index chain failed: no levels, as live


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

    def replay(self, symbol):
        with mock.patch.dict(os.environ, CLEAN, clear=True), tempfile.TemporaryDirectory() as tmp:
            record_with_a_504(Path(tmp), symbol)
            raw = Path(tmp) / "tradier_raw"
            calls, starts = load(raw / "NDX" / "20261207")
            t0 = [t for t, s in starts if s.split(",")[0] == "NDX"][0]
            with mock.patch("urllib.request.urlopen", side_effect=AssertionError("no network in a replay")):
                return replay_recount.one("NQ", raw, calls, t0, t0 + timedelta(minutes=5))

    def test_a_failed_etf_call_leaves_the_etf_out_on_both_sides(self):
        ok, text = self.replay("QQQ")
        self.assertTrue(ok, text)
        self.assertIn("ALL MATCH", text)

    def test_a_failed_index_call_is_no_levels_as_live_not_a_mismatch(self):
        ok, text = self.replay("NDX")
        self.assertIsNone(ok, text)
        self.assertIn("no levels", text)


if __name__ == "__main__":
    unittest.main()
