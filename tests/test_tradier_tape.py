"""The nightly Tradier trade tape (gexpro/tradier_tape.py; notes/prompts/tradier.md step 6). Tradier is faked."""
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from gexpro import tradier_tape as tt
from gexsys.providers import tradier, tradier_raw
from gexsys.providers.base import ProviderError
from tests.test_tradier import CLEAN

FRI = datetime(2026, 12, 4, 20, 0, tzinfo=timezone.utc)           # Fri 4 Dec 15:00 ET: a chain fetch that day
SUN = datetime(2026, 12, 6, 17, 0, tzinfo=timezone.utc)           # Sunday noon ET


def opt(sym, root, vol):
    return {"symbol": sym, "root_symbol": root, "option_type": "call", "strike": 21000.0,
            "expiration_date": "2026-12-07", "volume": vol}


class FakeTape:
    def __init__(self, fail=()):
        self.calls, self.fail, self.gone = [], set(fail), set()

    def __call__(self, req, timeout=None):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(req.full_url).query))
        self.calls.append(q)
        if q["symbol"] in self.fail:
            raise urllib.error.HTTPError(req.full_url, 502, "x", {}, io.BytesIO(b"bad gateway"))
        if q["symbol"] in self.gone:                  # Tradier's answer, 14 Dec 2026, for an 11 Dec expiry
            raise urllib.error.HTTPError(req.full_url, 400, "x", {}, io.BytesIO(
                f"Invalid parameter, {q['symbol']}: symbol not found.".encode()))
        n = int(q["symbol"][-1])                    # the test symbols end in their volume's tick count
        data = [{"time": "2026-12-04T15:00:00", "timestamp": 1796396400000 + i, "price": 1.0, "volume": 2}
                for i in range(n)]
        body = {"series": {"data": data if n != 1 else data[0]}}  # one tick comes as an object, not a list
        return io.BytesIO(json.dumps(body).encode())


class Base(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, CLEAN, clear=True)
        self.env.start()
        self.tmp = Path(tempfile.mkdtemp())
        st = tradier_raw.RawStore(self.tmp / "tradier_raw")
        chain = {"options": {"option": [opt("NDXP261207C2", "NDXP", 4), opt("NDXP261207C3", "NDXP", 7),
                                        opt("NDXP261207C0", "NDXP", 0), opt("NDXX261207C1", "NDXX", 9)]}}
        st.save("NDX", "/markets/options/chains", {"symbol": "NDX", "expiration": "2026-12-07"}, 200, {},
                json.dumps(chain).encode(), now=FRI)
        chain2 = {"options": {"option": [opt("QQQ261207C1", "QQQ", 2)]}}
        st.save("NDX", "/markets/options/chains", {"symbol": "QQQ", "expiration": "2026-12-07"}, 200, {},
                json.dumps(chain2).encode(), now=FRI)
        self.fake = FakeTape()
        self.tape = self.make()

    def make(self, clock=SUN.timestamp):
        p = tradier.TradierProvider(token="test-token-not-real", opener=self.fake, clock=clock,
                                    limiter=SimpleNamespace(wait=lambda: None),
                                    raw=tradier_raw.RawStore(self.tmp / "tradier_raw"))
        return tt.TradierTape(self.tmp, provider=p, clock=clock)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)


class When(Base):
    def test_window_is_the_last_five_trading_days_whose_session_is_over(self):
        self.assertEqual(tt.TradierTape.window(SUN),
                         [date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3), date(2026, 12, 4)])
        mon_1620 = datetime(2026, 12, 7, 21, 20, tzinfo=timezone.utc)
        mon_1640 = datetime(2026, 12, 7, 21, 40, tzinfo=timezone.utc)
        self.assertNotIn(date(2026, 12, 7), tt.TradierTape.window(mon_1620))
        self.assertEqual(tt.TradierTape.window(mon_1640)[-1], date(2026, 12, 7))
        self.assertEqual(tt.TradierTape.window(mon_1640)[0], date(2026, 12, 1))     # 1-4 Dec and 7 Dec

    def test_a_days_trades_start_at_cboes_overnight_open_the_evening_before(self):
        from gexsys import marketcal
        for d, start in ((date(2026, 12, 4), "2026-12-03 20:15"), (date(2026, 12, 7), "2026-12-06 20:15"),  # Mon: Sun
                         (date(2026, 11, 27), "2026-11-26 20:15"), (date(2026, 3, 9), "2026-03-08 20:15")):  # DST day
            s, e = marketcal.option_trade_window(d)
            self.assertEqual((s.strftime("%Y-%m-%d %H:%M"), e.strftime("%Y-%m-%d %H:%M")), (start, f"{d} 23:59"))
            self.assertEqual(s.utcoffset(), marketcal.rth_open_dt(d - timedelta(days=1)).utcoffset())

    def test_quiet_from_0830_to_close_plus_15_on_trading_days(self):
        q = tt.TradierTape.quiet
        self.assertFalse(q(datetime(2026, 12, 7, 13, 0, tzinfo=timezone.utc)))    # 08:00 ET
        self.assertTrue(q(datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc)))     # 09:00 ET
        self.assertTrue(q(datetime(2026, 12, 7, 21, 10, tzinfo=timezone.utc)))    # 16:10 ET
        self.assertFalse(q(datetime(2026, 12, 7, 21, 20, tzinfo=timezone.utc)))   # 16:20 ET
        self.assertFalse(q(SUN))


class Fetch(Base):
    def test_every_traded_contract_is_fetched_once_kept_and_checked(self):
        st = self.tape.run_once(SUN)
        self.assertIsNone(st["error"])
        day = st["days"]["2026-12-04"]
        self.assertEqual(day["status"], "done")
        self.assertEqual(sorted(c["symbol"] for c in self.fake.calls), ["NDXP261207C2", "NDXP261207C3", "QQQ261207C1"])
        self.assertTrue(all(c["interval"] == "tick" and c["start"] == "2026-12-03 20:15"
                            and c["end"] == "2026-12-04 23:59" for c in self.fake.calls))   # Cboe's overnight open
        self.assertEqual(day["done"]["NDXP261207C2"], [2, 4, 4])
        self.assertEqual(day["done"]["QQQ261207C1"], [1, 2, 2])         # a single tick, given as an object
        self.assertEqual(day["done"]["NDXP261207C3"], [3, 6, 7])        # a mismatch the check must count
        self.assertEqual(day["check"], {"n": 3, "failed": 0, "gone": 0, "equal": 2, "share": 0.6667, "ticks": 6})
        self.assertEqual(st["days"]["2026-12-03"]["status"], "no chain")    # the PC saved nothing that day
        saved = [tradier_raw.read(f)[0] for f in (self.tmp / "tradier_raw").rglob("*.gz")]
        self.assertEqual(sum(h["path"] == "/markets/timesales" for h in saved), 3)
        n = len(self.fake.calls)
        self.tape.run_once(SUN)
        self.assertEqual(len(self.fake.calls), n)                        # nothing fetched twice

    def test_a_day_fetched_from_midnight_gets_its_mismatches_again(self):
        st = self.tape.run_once(SUN)
        day = st["days"]["2026-12-04"]
        day.pop("window")                                   # as fetched before the overnight window
        day["done"]["NDXP261207C3"] = [2, 4, 7]             # short: the overnight trades were missed
        self.fake.calls.clear()
        st = self.tape.run_once(SUN)
        day = st["days"]["2026-12-04"]
        self.assertEqual([c["symbol"] for c in self.fake.calls], ["NDXP261207C3"])   # only the mismatch again
        self.assertEqual((day["status"], day["window"], day["redone"]), ("done", tt.WINDOW, 1))
        self.assertEqual(day["done"]["NDXP261207C3"], [3, 6, 7])
        self.fake.calls.clear()
        self.tape.run_once(SUN)
        self.assertEqual(self.fake.calls, [])                # once only

    def test_a_days_contracts_come_from_its_open_to_the_next_open(self):
        st = tradier_raw.RawStore(self.tmp / "tradier_raw")
        sun = {"options": {"option": [opt("SPXW261207C1", "SPXW", 2)]}}
        st.save("SPX", "/markets/options/chains", {"symbol": "SPX", "expiration": "2026-12-07"}, 200, {},
                json.dumps(sun).encode(), now=SUN)                       # Sunday: still Friday's volume
        mon = {"options": {"option": [opt("SPXW261207C3", "SPXW", 5)]}}
        st.save("SPX", "/markets/options/chains", {"symbol": "SPX", "expiration": "2026-12-08"}, 200, {},
                json.dumps(mon).encode(), now=datetime(2026, 12, 7, 14, 40, tzinfo=timezone.utc))  # Mon 09:40
        got = tt.traded(self.tmp / "tradier_raw", date(2026, 12, 4))
        self.assertIn("SPXW261207C1", got)
        self.assertNotIn("SPXW261207C3", got)                             # Monday's session: not Friday's
        self.assertIn("SPXW261207C3", tt.traded(self.tmp / "tradier_raw", date(2026, 12, 7)))

    def test_a_contract_seen_only_in_a_cloud_capture_is_fetched(self):
        cloud = tradier_raw.RawStore(self.tmp / "tradier_raw_cloud")   # the PC was off: the cloud saved this chain
        got = {"options": {"option": [opt("NDXP261207C5", "NDXP", 3), opt("NDXP261207C3", "NDXP", 9)]}}
        cloud.save("NDX", "/markets/options/chains", {"symbol": "NDX", "expiration": "2026-12-07"}, 200, {},
                   json.dumps(got).encode(), now=FRI + timedelta(minutes=2))
        want = self.tape._traded(date(2026, 12, 4))
        self.assertEqual(want["NDXP261207C5"], ("NDX", 3))
        self.assertEqual(want["NDXP261207C3"], ("NDX", 9))              # the larger volume of the two counts
        self.assertEqual(want["NDXP261207C2"], ("NDX", 4))              # this PC's own chain still counts

    def test_after_the_next_open_the_day_is_read_again(self):
        # 7 Dec 2026: read only at the close, 455 traded contracts were never fetched and 416 volumes were short
        st = tradier_raw.RawStore(self.tmp / "tradier_raw")
        st.save("NDX", "/markets/options/chains", {"symbol": "NDX", "expiration": "2026-12-08"}, 200, {},
                json.dumps({"options": {"option": [opt("NDXP261208C4", "NDXP", 5)]}}).encode(),
                now=FRI + timedelta(minutes=1))                                  # a new store: a new file name
        day = self.tape.run_once(SUN)["days"]["2026-12-04"]
        self.assertEqual((day["status"], day["settled"], day["done"]["NDXP261208C4"]), ("done", False, [4, 8, 5]))
        mon = datetime(2026, 12, 7, 5, 30, tzinfo=timezone.utc)                  # Mon 00:30 ET: still Friday's volume
        later = [opt("NDXP261208C4", "NDXP", 8), opt("NDXP261208C5", "NDXP", 10), opt("NDXP261207C2", "NDXP", 3)]
        st.save("NDX", "/markets/options/chains", {"symbol": "NDX", "expiration": "2026-12-08"}, 200, {},
                json.dumps({"options": {"option": later}}).encode(), now=mon)
        self.fake.calls.clear()
        self.assertEqual(self.tape.run_once(SUN)["days"]["2026-12-04"]["settled"], False)   # before Monday's open
        self.assertEqual(self.fake.calls, [])
        tue = datetime(2026, 12, 8, 22, 0, tzinfo=timezone.utc)                  # Tue 17:00 ET: past Monday's open
        day = self.make(clock=tue.timestamp).run_once(tue)["days"]["2026-12-04"]
        self.assertEqual([c["symbol"] for c in self.fake.calls], ["NDXP261208C5"])          # only the new contract
        self.assertEqual((day["status"], day["settled"], day["added"]), ("done", True, 1))
        self.assertEqual(day["done"]["NDXP261208C4"], [4, 8, 8])                 # the final volume: now it matches
        self.assertEqual(day["done"]["NDXP261207C2"], [2, 4, 4])                 # a smaller later volume never lowers it
        self.assertEqual(day["check"]["equal"], 4)
        self.fake.calls.clear()
        self.make(clock=tue.timestamp).run_once(tue)
        self.assertEqual(self.fake.calls, [])                                    # read again once only

    def test_a_no_chain_day_reopens_when_its_chains_arrive_late(self):
        # 11 Dec 2026: the app restarted at 5:14 pm ET; the tape ran seconds before the first chain was saved
        st = tradier_raw.RawStore(self.tmp / "tradier_raw")
        st.save("SPX", "/markets/quotes", {"symbols": "SPX"}, 401, {}, b"Invalid Access Token",
                now=datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc))
        mon = datetime(2026, 12, 7, 21, 40, tzinfo=timezone.utc)                 # Mon 16:40 ET
        day = self.make(clock=mon.timestamp).run_once(mon)["days"]["2026-12-07"]
        self.assertEqual(day["status"], "no chain")
        self.assertIn("refused the key", day["why"])
        st.save("SPX", "/markets/options/chains", {"symbol": "SPX", "expiration": "2026-12-08"}, 200, {},
                json.dumps({"options": {"option": [opt("SPXW261208C3", "SPXW", 6)]}}).encode(),
                now=datetime(2026, 12, 7, 22, 14, tzinfo=timezone.utc))
        tue = datetime(2026, 12, 8, 21, 40, tzinfo=timezone.utc)
        self.fake.calls.clear()
        day = self.make(clock=tue.timestamp).run_once(tue)["days"]["2026-12-07"]
        self.assertEqual([c["symbol"] for c in self.fake.calls], ["SPXW261208C3"])
        self.assertEqual((day["status"], day["done"]["SPXW261208C3"]), ("done", [3, 6, 6]))
        self.assertNotIn("why", day)
        st.save("SPX", "/markets/quotes", {"symbols": "SPX"}, 401, {}, b"Invalid Access Token",
                now=datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc))
        old = self.make(clock=tue.timestamp)
        old.state["days"]["2026-12-08"] = {"status": "no chain", "done": {}, "want": {}, "window": tt.WINDOW,
                                           "why": "no Tradier chain was saved on this PC that day"}   # an older reason
        wed = datetime(2026, 12, 9, 21, 40, tzinfo=timezone.utc)
        old.clock = wed.timestamp
        self.assertIn("refused the key", old.run_once(wed)["days"]["2026-12-08"]["why"])     # said at the recount

    def test_it_stops_at_max_calls_and_resumes_after_a_restart(self):
        self.tape.run_once(SUN, max_calls=1)
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(self.tape.state["days"]["2026-12-04"]["status"], "partial")
        again = self.make()                                              # a restart reads the state file
        again.run_once(SUN)
        self.assertEqual(len({c["symbol"] for c in self.fake.calls}), 3)
        self.assertEqual(len(self.fake.calls), 3)

    def test_it_never_runs_in_the_quiet_hours(self):
        nine = datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc).timestamp
        t = self.make(clock=nine)
        t.run_once(datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc))
        self.assertEqual(self.fake.calls, [])

    def test_a_failing_contract_gets_three_tries_then_is_recorded_failed(self):
        self.fake.fail = {"NDXP261207C3"}
        for _ in range(3):
            self.tape.run_once(SUN)
        day = self.tape.state["days"]["2026-12-04"]
        self.assertEqual(day["done"]["NDXP261207C3"], [None, None, 7])
        self.assertEqual(day["status"], "done")
        self.assertEqual(day["check"]["failed"], 1)
        self.assertEqual(sum(c["symbol"] == "NDXP261207C3" for c in self.fake.calls), 3)

    def test_failures_in_a_row_end_the_run_with_an_error(self):
        st = tradier_raw.RawStore(self.tmp / "tradier_raw")
        many = {"options": {"option": [opt(f"NDXP261207C{i}1", "NDXP", 1) for i in range(8)]}}
        st.save("NDX", "/markets/options/chains", {"symbol": "NDX", "expiration": "2026-12-08"}, 200, {},
                json.dumps(many).encode(), now=FRI)
        self.fake.fail = {f"NDXP261207C{i}1" for i in range(8)}
        st = self.tape.run_once(SUN)
        self.assertIn("in a row", st["error"])
        self.assertLessEqual(len(self.fake.calls), tt.IN_A_ROW + 3)

    def test_an_unfinished_day_that_leaves_the_window_is_missed(self):
        self.tape.state["days"]["2026-11-20"] = {"status": "partial", "done": {}, "want": {"X": ["NDX", 1]}}
        st = self.tape.run_once(SUN)
        self.assertEqual(st["days"]["2026-11-20"]["status"], "missed")


class Budget(unittest.TestCase):
    def test_the_tape_waits_on_its_own_cap_and_then_the_shared_one(self):
        order = []
        with mock.patch.object(tt._Both, "own", SimpleNamespace(wait=lambda: order.append("own"))),                 mock.patch.object(tradier, "_SHARED", SimpleNamespace(wait=lambda: order.append("shared"))):
            tt._Both().wait()
        self.assertEqual(order, ["own", "shared"])
        self.assertLess(tt.TAPE_RATE, tradier.RATE_PER_MIN)


class KeepsTheAppUp(Base):
    def test_busy_until_every_day_in_the_window_is_final(self):
        self.assertFalse(self.tape.busy())                                  # not started
        self.tape.started = True
        with mock.patch.object(tt, "datetime", wraps=datetime) as dt:
            dt.now.return_value = SUN
            self.assertTrue(self.tape.busy())
            self.tape.run_once(SUN)
            self.assertFalse(self.tape.busy())
            self.tape.state["days"]["2026-12-04"]["status"] = "partial"
            self.tape.state["error"] = "HTTP 502"
            self.assertFalse(self.tape.busy())                              # a failing job never keeps it up
            self.tape.state["error"] = None
            dt.now.return_value = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)
            self.assertFalse(self.tape.busy())                              # Mon 10:00 ET: quiet


class Health(Base):
    def test_row(self):
        self.assertEqual(self.tape.sources(), [])
        self.tape.started = True
        self.tape.run_once(SUN)
        row = self.tape.sources()[0]
        self.assertIsNone(row["error"])
        self.assertIn("1 days complete", row["detail"])
        self.assertIn("no chain saved: 2026-11-30", row["detail"])
        self.assertIn("only 66.7%", row["note"])


if __name__ == "__main__":
    unittest.main()


TUE = datetime(2026, 12, 8, 8, 0, tzinfo=timezone.utc)            # Tue 8 Dec 3:00 AM ET: the 7 Dec expiries are past


class Expired(Base):
    """14 Dec 2026: Tradier answered "symbol not found" for every 11 Dec expiry on the Monday night after; each took
    three tries and five in a row ended the run, so the 11 Dec tape moved 5 contracts every 6 minutes and 14 Dec's
    never started (the error row said only "5 tick calls failed in a row; last: HTTP 400 from Tradier")."""

    def setUp(self):
        super().setUp()
        self.tape = self.make(clock=TUE.timestamp)
        self.fake.gone = {"NDXP261207C2", "NDXP261207C3", "QQQ261207C1"}

    def test_expiry_from_the_symbol(self):
        self.assertEqual(tt.expiry("NDXP261211C26575000"), date(2026, 12, 11))
        self.assertEqual(tt.expiry("SPY261218P00600000"), date(2026, 12, 18))
        self.assertIsNone(tt.expiry("NDX"))
        self.assertIsNone(tt.expiry("XX261399C1"))                       # no such date

    def test_the_answer_has_its_own_error(self):
        with self.assertRaises(tt.SymbolNotFound) as e:
            self.tape._fetch("NDXP261207C2", "NDX", date(2026, 12, 4), 4)
        self.assertIn("symbol not found", str(e.exception))
        self.fake.fail = {"NDXP261207C3"}                                  # any other failure stays what it was
        with self.assertRaises(ProviderError) as e:
            self.tape._fetch("NDXP261207C3", "NDX", date(2026, 12, 4), 7)
        self.assertNotIsInstance(e.exception, tt.SymbolNotFound)
        self.assertEqual(len(list((self.tmp / "tradier_raw").rglob("*.gz"))), 4)    # both answers still kept

    def test_an_expired_contract_no_longer_served_is_gone_at_once_and_the_run_goes_on(self):
        st = self.tape.run_once(TUE)
        self.assertIsNone(st["error"])
        day = st["days"]["2026-12-04"]
        self.assertEqual(day["status"], "done")
        self.assertEqual(day["gone"], 3)
        self.assertEqual(day["check"], {"n": 0, "failed": 0, "gone": 3, "equal": 0, "share": None, "ticks": 0})
        self.assertEqual(len(self.fake.calls), 3)                         # one call each, no retries
        self.assertNotIn("fail", day)

    def test_after_gone_after_answers_the_rest_of_that_expiry_is_not_asked(self):
        with mock.patch.object(tt, "GONE_AFTER", 1):
            st = self.tape.run_once(TUE)
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(st["days"]["2026-12-04"]["gone"], 3)
        self.assertEqual(st["days"]["2026-12-04"]["status"], "done")

    def test_an_expired_contract_still_served_is_fetched(self):
        # C2 is served, C3 is not: an expiry with a contract served is never skipped, so QQQ is still asked
        self.fake.gone = {"NDXP261207C3"}
        with mock.patch.object(tt, "GONE_AFTER", 1):
            day = self.tape.run_once(TUE)["days"]["2026-12-04"]
        self.assertEqual(day["done"]["NDXP261207C2"], [2, 4, 4])
        self.assertEqual(day["done"]["NDXP261207C3"], [None, None, 7])
        self.assertEqual(day["done"]["QQQ261207C1"], [1, 2, 2])
        self.assertEqual((day["gone"], len(self.fake.calls)), (1, 3))

    def test_a_live_contract_not_found_is_an_ordinary_failure(self):
        tape = self.make(clock=SUN.timestamp)                               # 6 Dec: the 7 Dec expiries are live
        for _ in range(3):
            tape.run_once(SUN)
        day = tape.state["days"]["2026-12-04"]
        self.assertEqual(day["done"]["NDXP261207C2"], [None, None, 4])
        self.assertNotIn("gone", day)
        self.assertEqual(sum(c["symbol"] == "NDXP261207C2" for c in self.fake.calls), 3)

    def test_the_soonest_expiries_go_first(self):
        st = tradier_raw.RawStore(self.tmp / "tradier_raw")
        later = {"options": {"option": [opt("AAA261218C1", "NDXP", 1)]}}       # sorts first by name, expires later
        st.save("NDX", "/markets/options/chains", {"symbol": "NDX", "expiration": "2026-12-18"}, 200, {},
                json.dumps(later).encode(), now=FRI)
        tape = self.make(clock=SUN.timestamp)
        self.fake.gone = set()
        tape.run_once(SUN)
        self.assertEqual([c["symbol"] for c in self.fake.calls][-1], "AAA261218C1")

    def test_the_row_says_why(self):
        self.tape.started = True
        self.tape.run_once(TUE)
        row = self.tape.sources()[0]
        self.assertIsNone(row["error"])
        self.assertIn("2026-12-04: 3 contracts had expired and Tradier no longer serves their trades", row["detail"])
        self.assertEqual(row["note"], "trades lost: 2026-12-04 3 contracts (expired before the tape reached them)")

    def test_expiring_contracts_of_every_day_go_before_the_rest(self):
        # the review's case: an older day's live-expiry contracts must not hold a newer day's expiries
        st = tradier_raw.RawStore(self.tmp / "tradier_raw")
        mon = datetime(2026, 12, 7, 20, 0, tzinfo=timezone.utc)                 # Mon 7 Dec 3:00 PM ET
        st.save("NDX", "/markets/options/chains", {"symbol": "NDX", "expiration": "2026-12-18"}, 200, {},
                json.dumps({"options": {"option": [opt("NDXP261218C1", "NDXP", 1)]}}).encode(), now=FRI)
        st.save("NDX", "/markets/options/chains", {"symbol": "NDX", "expiration": "2026-12-07"}, 200, {},
                json.dumps({"options": {"option": [opt("NDXP261207C5", "NDXP", 5)]}}).encode(), now=mon)
        mon_night = datetime(2026, 12, 8, 2, 0, tzinfo=timezone.utc)            # Mon 7 Dec 9:00 PM ET
        tape = self.make(clock=mon_night.timestamp)
        self.fake.gone = set()
        tape.run_once(mon_night)
        order = [c["symbol"] for c in self.fake.calls]
        self.assertLess(order.index("NDXP261207C5"), order.index("NDXP261218C1"))      # 7 Dec's own expiry first
        self.assertEqual(order[-1], "NDXP261218C1")


class Step(unittest.TestCase):
    def test_waits_for_the_first_cloud_pull_and_quiet_hours(self):
        """After a start, a day the PC was off is read only once the cloud pull has brought in its chains."""
        with tempfile.TemporaryDirectory() as tmp:
            wait = {"on": True}
            t = tt.TradierTape(Path(tmp), wait=lambda: wait["on"])
            ran = []
            t.run_once = lambda: ran.append(1)
            evening = datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc)          # Mon 14 Dec 7 PM ET
            self.assertFalse(t.step(evening))
            wait["on"] = False
            self.assertTrue(t.step(evening))
            self.assertFalse(t.step(datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)))   # Tue 10 AM ET: quiet
            self.assertEqual(ran, [1])
