"""NQ / ES drivers: weights, extended hours, average volume, earnings, points contribution, fallbacks."""
import io
import json
import tempfile
import unittest
from pathlib import Path

from feeds import drivers as D


# these tests model the hosted build, where no host is switched off; a GEX_OFF_HOSTS set on this PC (START.bat sets
# api.nasdaq.com) must not change them. TestHostSwitch sets it itself where it tests the switch.
_ENV = None


def setUpModule():
    global _ENV
    import os
    from unittest import mock
    _ENV = mock.patch.dict(os.environ, {"GEX_OFF_HOSTS": ""})
    _ENV.start()


def tearDownModule():
    _ENV.stop()


def weights_html(rows):
    return "".join(f'<tr><td>{i}</td><td style="x"><a href="/symbol/{s}">{n}</a></td><td><a href="/symbol/{s}">{s}</a></td>'
                   f'<td>{w}%</td></tr>' for i, (s, n, w) in enumerate(rows, 1))


def intraday(price, prev, last=None, last_t=None, vol=1000, start=100, end=200):
    ts, cl = [150], [price]
    if last is not None:
        ts.append(last_t)
        cl.append(last)
    return json.dumps({"chart": {"result": [{"meta": {"regularMarketPrice": price, "chartPreviousClose": prev, "regularMarketVolume": vol,
                                                       "currentTradingPeriod": {"regular": {"start": start, "end": end}}},
                                              "timestamp": ts, "indicators": {"quote": [{"close": cl}]}}]}}).encode()


def daily(vols, closes):
    return json.dumps({"chart": {"result": [{"indicators": {"quote": [{"volume": vols, "close": closes}]}}]}}).encode()


class Net:
    """Fake internet: URL substring -> bytes (missing -> error)."""
    def __init__(self, table):
        self.table, self.calls = table, []

    def __call__(self, req, timeout=None):
        self.calls.append(req.full_url)
        for k, v in self.table.items():
            if k in req.full_url:
                return io.BytesIO(v)
        raise OSError("down")


def world(**over):
    nq = [("NVDA", "Nvidia", 12.0), ("AAPL", "Apple", 10.0), ("ASML", "ASML", 2.0)] + [(f"Q{i}", "x", 0.1) for i in range(60)]
    es = [("NVDA", "Nvidia", 7.0), ("AAPL", "Apple", 6.0), ("BRK.B", "Berkshire", 1.5)] + [(f"S{i}", "x", 0.1) for i in range(60)]
    t = {"nasdaq100": weights_html(nq).encode(), "sp500": weights_html(es).encode(),
         "chart/NQ%3DF?range=1d": intraday(20000, 19900), "chart/ES%3DF?range=1d": intraday(5000, 5000),
         "chart/NVDA?range=1d": intraday(110, 100, last=111.1, last_t=250), "chart/AAPL?range=1d": intraday(99, 100),
         "chart/ASML?range=1d": intraday(50, 50), "chart/BRK-B?range=1d": intraday(400, 400),
         "chart/NVDA?range=3mo": daily([100, 300, 999], [1, 2, 3]),
         "earnings?date=": json.dumps({"data": {"rows": [{"symbol": "AAPL", "time": "time-after-hours"}]}}).encode()}
    t.update(over)
    return t


class TestParsing(unittest.TestCase):
    def test_weights(self):
        self.assertEqual(D.parse_weights(weights_html([("BRK.B", "Berkshire ", 1.5)])), [["BRK.B", "Berkshire", 1.5]])
        self.assertEqual(D.parse_weights(weights_html([("LLY", "Eli Lilly &amp; Co.", 1.0)]))[0][1], "Eli Lilly & Co.")

    def test_extended_hours(self):
        self.assertEqual(D.parse_intraday(intraday(100, 90, last=101, last_t=250))["ext"]["session"], "after")
        self.assertEqual(D.parse_intraday(intraday(100, 90, last=99, last_t=50))["ext"]["session"], "pre")
        self.assertIsNone(D.parse_intraday(intraday(100, 90))["ext"])                   # last bar in the session
        self.assertAlmostEqual(D.parse_intraday(intraday(100, 80))["pct"], 25.0)
        self.assertIsNone(D.parse_intraday(b"{}"))

    def test_daily_excludes_today(self):
        d = D.parse_daily(daily([100, 300, 999], [1, 2, 3]))
        self.assertEqual(d["avg_volume"], 200)
        self.assertEqual(d["spark"], [1, 2])

    def test_earnings(self):
        raw = json.dumps({"data": {"rows": [{"symbol": "MSFT", "time": "time-pre-market"}, {"symbol": "X", "time": "time-not-supplied"}]}}).encode()
        self.assertEqual(D.parse_earnings(raw, "2026-10-28"), {"MSFT": {"date": "2026-10-28", "when": "before open"},
                                                                 "X": {"date": "2026-10-28", "when": ""}})


class TestDrivers(unittest.TestCase):
    def test_universe_points_and_totals(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = D.Drivers(cache_path=Path(tmp) / "c.json", top=3, opener=Net(world())).get()
        rows = {r["symbol"]: r for r in out["stocks"]}
        self.assertEqual(list(rows), ["NVDA", "AAPL", "ASML", "BRK-B"])                  # top 3 of each, merged, Yahoo symbols
        n = rows["NVDA"]
        self.assertAlmostEqual(n["pts_nq"], 0.12 * 0.10 * 20000)                          # weight x move x futures price
        self.assertAlmostEqual(n["pts_es"], 0.07 * 0.10 * 5000)
        self.assertAlmostEqual(n["ext_pts_nq"], 0.12 * 0.01 * 20000)
        self.assertEqual(n["rel_volume"], 1000 / 200)
        self.assertEqual(n["spark"], [1, 2, 110])
        self.assertEqual(rows["AAPL"]["earnings"]["when"], "after close")
        self.assertIsNone(rows["ASML"]["pts_es"])                                        # not in the S&P 500
        self.assertAlmostEqual(out["totals"]["NQ"]["pts"], 240 - 0.10 * 0.01 * 20000)
        self.assertEqual((out["totals"]["NQ"]["up"], out["totals"]["NQ"]["down"]), (1, 1))

    def test_charts_reuse_the_downloaded_bars(self):
        full = json.dumps({"chart": {"result": [{"meta": {"regularMarketPrice": 110, "chartPreviousClose": 100,
                                                           "currentTradingPeriod": {"regular": {"start": 100, "end": 200}}},
                                                  "timestamp": [120, 180, 240],
                                                  "indicators": {"quote": [{"open": [101, 105, None], "high": [106, 111, None],
                                                                            "low": [100, 104, None], "close": [105, 110, None]}]}}]}}).encode()
        daily_full = json.dumps({"chart": {"result": [{"timestamp": [1, 2], "indicators": {"quote": [
            {"open": [90, 95], "high": [96, 101], "low": [89, 94], "close": [95, 100], "volume": [10, 20]}]}}]}}).encode()
        net = Net(world(**{"chart/NVDA?range=1d": full, "chart/NVDA?range=3mo": daily_full}))
        d = D.Drivers(top=3, opener=net)
        c = d.charts("NVDA")
        self.assertEqual(c["intraday"], [[120, 101, 106, 100, 105], [180, 105, 111, 104, 110]])   # empty bar skipped
        self.assertEqual(c["daily"], [[1, 90, 96, 89, 95], [2, 95, 101, 94, 100]])
        self.assertEqual((c["prev"], c["session"]), (100, [100, 200]))
        n = len(net.calls)
        d.charts()
        self.assertEqual(len(net.calls), n)
        self.assertEqual(d.charts("NOPE"), {})

    def test_weights_fallback_and_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            net = Net(world(nasdaq100=b"blocked", sp500=b"blocked"))
            out = D.Drivers(cache_path=Path(tmp) / "c.json", opener=net).get()
            self.assertIn("fallback", out["weights_source"])                              # the bundled copy
            self.assertTrue(out["weights_asof"])
            good = D.Drivers(cache_path=Path(tmp) / "c2.json", top=3, opener=Net(world()))
            good.get()
            again = D.Drivers(cache_path=Path(tmp) / "c2.json", top=3, opener=Net({}))   # offline: weights from the cache
            self.assertEqual([u[0] for u in again.universe()], ["NVDA", "AAPL", "ASML", "BRK-B"])

    def test_cached_and_stale(self):
        now = [1000.0]
        net = Net(world())
        d = D.Drivers(top=3, opener=net, clock=lambda: now[0], ttl_s=60)
        d.get()
        n = len(net.calls)
        d.get()
        self.assertEqual(len(net.calls), n)                                              # inside the ttl
        del net.table["chart/NVDA?range=1d"]
        now[0] += 61
        rows = {r["symbol"]: r for r in d.get()["stocks"]}
        self.assertTrue(rows["NVDA"]["stale"])                                           # last good price kept
        self.assertFalse(rows["AAPL"]["stale"])
        # each row carries its own price time (the page marks a price older than its limit; prices_asof is the newest)
        out = d.get()
        self.assertTrue(all("time" in r for r in out["stocks"]))
        self.assertEqual(out["prices_asof"], max((r["time"] for r in out["stocks"] if r["time"]), default=None))


if __name__ == "__main__":
    unittest.main()


class TestHostSwitch(unittest.TestCase):
    """GEX_OFF_HOSTS keeps this computer off a host (START.bat: api.nasdaq.com); the hosted build leaves it empty."""

    def test_a_switched_off_host_is_never_asked_and_says_so(self):
        import os
        from unittest import mock
        from feeds import hostswitch, weekinfo
        asked = []
        net = Net(world())

        def op(req, timeout=None):
            asked.append(req.full_url)
            return net(req, timeout)
        with mock.patch.dict(os.environ, {"GEX_OFF_HOSTS": "api.nasdaq.com, other.example"}):
            self.assertEqual(hostswitch.off_hosts(), {"api.nasdaq.com", "other.example"})
            self.assertIn("switched off on this computer", hostswitch.why_off("https://api.nasdaq.com/api/x"))
            self.assertIsNone(hostswitch.why_off("https://query1.finance.yahoo.com/v8"))
            out = D.Drivers(opener=op).get()
            self.assertIn("Earnings: Nasdaq.com (switched off on this computer).", out["source"])
            with mock.patch("urllib.request.urlopen", side_effect=AssertionError("asked")):
                self.assertIsNone(weekinfo._get("https://api.nasdaq.com/api/calendar/earnings?date=2026-11-30"))
        self.assertFalse([u for u in asked if "nasdaq.com" in u.split("/")[2]])
        with mock.patch.dict(os.environ, {"GEX_OFF_HOSTS": ""}):
            self.assertIsNone(hostswitch.why_off("https://api.nasdaq.com/api/x"))

    def test_no_stock_option_chain_is_read(self):
        self.assertFalse(hasattr(D, "CHAIN"))
        self.assertFalse(hasattr(D, "implied_move"))


def priced(price, prev, at, start, end=None):
    """A chart answer with the price's own time (regularMarketTime) and Yahoo's current day (start, end)."""
    return json.dumps({"chart": {"result": [{"meta": {"regularMarketPrice": price, "chartPreviousClose": prev, "regularMarketTime": at,
                                                       "currentTradingPeriod": {"regular": {"start": start, "end": end or start + 86000}}},
                                              "timestamp": [at], "indicators": {"quote": [{"close": [price]}]}}]}}).encode()


class TestPriceTimes(unittest.TestCase):
    """Each price carries its own time. On Sunday 13 Dec 2026 the Screener showed Friday's close as "fetched 4:28 PM ET"
    and the future's change as "0.00 pts": Yahoo's day had no trade yet, so its previous close was that same price."""
    FRI_5PM, SUN_0000, SUN_7PM = 1797026400, 1797138000, 1797206400       # ET: Fri 11 Dec 5:00 PM, Sun 13 Dec 0:00, 7:00 PM

    def test_the_price_carries_its_own_time(self):
        p = D.parse_intraday(priced(100.0, 99.0, self.FRI_5PM, self.SUN_0000))
        self.assertEqual(p["time"], "2026-12-11T22:00:00+00:00")
        self.assertFalse(p["traded"])
        self.assertTrue(D.parse_intraday(priced(100.0, 99.0, self.SUN_7PM, self.SUN_0000))["traded"])
        self.assertIsNone(D.parse_intraday(intraday(100, 90))["time"])                    # no time given: none claimed
        self.assertIsNone(D.parse_intraday(intraday(100, 90))["traded"])

    def test_a_future_with_no_trade_yet_has_no_change(self):
        out = D.Drivers(top=3, opener=Net(world(**{"chart/NQ%3DF?range=1d": priced(26322.5, 26322.5, self.FRI_5PM, self.SUN_0000)}))).get()
        f = out["totals"]["NQ"]["futures"]
        self.assertEqual((f["price"], f["time"]), (26322.5, "2026-12-11T22:00:00+00:00"))
        self.assertIsNone(f["change"])                                                   # not 0.00: no move was measured
        self.assertIsNone(f["pct"])
        self.assertEqual(f["note"], "no trade yet in the session")
        self.assertIsNotNone(out["totals"]["NQ"]["pts"])                                  # the stocks' points still use the price

    def test_a_future_that_traded_keeps_its_change(self):
        out = D.Drivers(top=3, opener=Net(world(**{"chart/NQ%3DF?range=1d": priced(26386.5, 26322.5, self.SUN_7PM, self.SUN_0000)}))).get()
        f = out["totals"]["NQ"]["futures"]
        self.assertAlmostEqual(f["change"], 64.0)
        self.assertAlmostEqual(f["pct"], (26386.5 / 26322.5 - 1) * 100)
        self.assertIsNone(f["note"])
        self.assertAlmostEqual(out["totals"]["ES"]["futures"]["change"], 0.0)             # no time from Yahoo: as before

    def test_prices_asof_is_the_newest_stock_time(self):
        out = D.Drivers(top=3, opener=Net(world(**{"chart/NVDA?range=1d": priced(110, 100, 1797022801, 1797000000),
                                                   "chart/AAPL?range=1d": priced(99, 100, 1797022700, 1797000000)}))).get()
        self.assertEqual(out["prices_asof"], "2026-12-11T21:00:01+00:00")
        self.assertIsNone(D.Drivers(top=3, opener=Net(world())).get()["prices_asof"])      # no times: none claimed


def hosted_page(asof="2026-12-13T21:00:00+00:00", through="2027-01-12", via=None, stocks=None):
    """The hosted build's screener.json, as far as the earnings go."""
    stocks = stocks if stocks is not None else [{"symbol": "NVDA", "earnings": None}, {"symbol": "AAPL", "earnings": {"date": "2027-01-28", "when": "after close"}},
                                                {"symbol": "ASML", "earnings": None}]
    return json.dumps({"earnings_asof": asof, "earnings_through": through, "earnings_via": via, "stocks": stocks}).encode()


class TestEarningsReach(unittest.TestCase):
    """api.nasdaq.com is switched off on this PC (owner): its copy of the calendar was read on Nov 1 and stopped at
    Dec 1, while the page said "No driver reports in the next 30 days" (site sweep, 13 Dec 2026). The dates now come
    from the hosted build's page, and the page knows how far the calendar reaches."""
    NOW = 1797200000.0                                                    # Sun 13 Dec 2026, 5:13 PM ET

    def off(self):
        from unittest import mock
        import os
        return mock.patch.dict(os.environ, {"GEX_OFF_HOSTS": "api.nasdaq.com"})

    def test_switched_off_here_the_dates_come_from_the_hosted_build(self):
        net = Net(world(**{"gex-pro/data/screener.json": hosted_page()}))
        with self.off():
            out = D.Drivers(top=3, opener=net, clock=lambda: self.NOW).get()
        self.assertFalse(any("nasdaq.com" in u for u in net.calls))                       # never asked from here
        rows = {r["symbol"]: r for r in out["stocks"]}
        self.assertEqual(rows["AAPL"]["earnings"], {"date": "2027-01-28", "when": "after close"})
        self.assertIsNone(rows["NVDA"]["earnings"])
        self.assertTrue(rows["NVDA"]["earn_known"])                                        # listed there: "none by"
        self.assertFalse(rows["BRK-B"]["earn_known"])                                      # not listed there: unavailable
        self.assertEqual((out["earnings_asof"], out["earnings_through"], out["earnings_via"]),
                         ("2026-12-13T21:00:00+00:00", "2027-01-12", "hosted"))
        self.assertEqual(out["earnings_source"], "Nasdaq.com, read by the hosted site's build")
        self.assertIn("read by the hosted site's build (this computer never asks Nasdaq.com)", out["source"])
        self.assertIsNone(out["earnings_error"])

    def test_a_copy_of_a_copy_is_refused_and_the_last_good_dates_keep_their_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "c.json"
            cache.write_text(json.dumps({"earnings": {"AAPL": {"date": "2026-11-17", "when": ""}}, "earnings_at": 1793500000.0}))
            net = Net(world(**{"gex-pro/data/screener.json": hosted_page(via="hosted")}))
            with self.off():
                d = D.Drivers(cache_path=cache, top=3, opener=net, clock=lambda: self.NOW)
                out = d.get()
        self.assertEqual(out["earnings_asof"], "2026-11-01T02:26:40+00:00")                # the copy's own read, not now
        self.assertEqual(out["earnings_through"], "2026-11-30")                             # 30 days on from its NY day (Oct 31)
        self.assertIn("could not be read (it holds a copy itself", out["earnings_error"])
        self.assertEqual({r["symbol"]: r["earnings"] for r in out["stocks"]}["AAPL"]["date"], "2026-11-17")
        self.assertEqual(d._slow["earnings_retry_at"], self.NOW + 3600)                     # again in an hour, not every call

    def test_a_page_without_a_calendar_is_refused(self):
        with self.off():
            out = D.Drivers(top=3, opener=Net(world(**{"gex-pro/data/screener.json": hosted_page(asof=None)})), clock=lambda: self.NOW).get()
        self.assertIsNone(out["earnings_through"])
        self.assertIn("it carries no earnings calendar", out["earnings_error"])

    def test_only_well_formed_dates_reach_the_page(self):
        bad = hosted_page(stocks=[{"symbol": "NVDA", "earnings": {"date": 20270128}}, {"symbol": "AAPL", "earnings": {"date": "2027-01-28", "when": "<b>x"}},
                                  {"symbol": "ASML", "earnings": {"date": "Jan 28"}}, "junk", {"symbol": 7}])
        with self.off():
            out = D.Drivers(top=3, opener=Net(world(**{"gex-pro/data/screener.json": bad})), clock=lambda: self.NOW).get()
        rows = {r["symbol"]: r for r in out["stocks"]}
        self.assertEqual(rows["AAPL"]["earnings"], {"date": "2027-01-28", "when": ""})
        self.assertIsNone(rows["NVDA"]["earnings"])
        self.assertIsNone(rows["ASML"]["earnings"])
        with self.off():
            out = D.Drivers(top=3, opener=Net(world(**{"gex-pro/data/screener.json": hosted_page(through="Jan 12")})), clock=lambda: self.NOW).get()
        self.assertIn("it carries no earnings calendar", out["earnings_error"])

    def test_read_here_the_calendar_reaches_30_days(self):
        out = D.Drivers(top=3, opener=Net(world()), clock=lambda: self.NOW).get()
        self.assertEqual((out["earnings_through"], out["earnings_via"], out["earnings_source"]), ("2027-01-12", None, "Nasdaq.com"))
        self.assertEqual(out["earnings_asof"], "2026-12-13T22:13:20+00:00")
        self.assertTrue(all(r["earn_known"] for r in out["stocks"]))                       # Nasdaq's calendar lists everyone


class TestServedAtOnce(unittest.TestCase):
    """A cold Screener open waited 2.15 s on ~32 Yahoo calls (speed budget, 13 Dec 2026). The local app serves the old
    page at once and builds a new one behind it; the hosted build and wait=True build first."""

    def test_the_old_page_is_served_while_a_new_one_is_built(self):
        import threading
        now, gate, net = [1000.0], threading.Event(), Net(world())
        d = D.Drivers(top=3, opener=net, clock=lambda: now[0], ttl_s=60, background=True)
        first = d.get()
        self.assertNotIn("refreshing", first)
        slow = Net(world(**{"chart/NVDA?range=1d": intraday(120, 100)}))
        d.opener = lambda req, timeout=None: (gate.wait(5), slow(req, timeout))[1]
        now[0] += 61
        old = d.get()                                                                     # at once, though the network waits
        self.assertTrue(old["refreshing"])
        self.assertEqual(old["stocks"], first["stocks"])
        self.assertTrue(d.get()["refreshing"])                                             # one build behind, not two
        gate.set()
        for t in threading.enumerate():
            if t.name == "drivers-refresh":
                t.join(5)
        new = d.get()
        self.assertNotIn("refreshing", new)
        self.assertAlmostEqual({r["symbol"]: r for r in new["stocks"]}["NVDA"]["price"], 120)

    def test_wait_and_the_hosted_build_build_first(self):
        now = [1000.0]
        d = D.Drivers(top=3, opener=Net(world()), clock=lambda: now[0], ttl_s=60, background=True)
        d.get()
        d.opener = Net(world(**{"chart/NVDA?range=1d": intraday(130, 100)}))
        now[0] += 61
        self.assertAlmostEqual({r["symbol"]: r for r in d.get(wait=True)["stocks"]}["NVDA"]["price"], 130)
        h = D.Drivers(top=3, opener=Net(world()), clock=lambda: now[0], ttl_s=60)          # background off: as before
        h.get()
        h.opener = Net(world(**{"chart/NVDA?range=1d": intraday(140, 100)}))
        now[0] += 61
        self.assertAlmostEqual({r["symbol"]: r for r in h.get()["stocks"]}["NVDA"]["price"], 140)


class TestEarningsHealth(unittest.TestCase):
    def test_the_row(self):
        from feeds.component import _earnings_row
        ok = _earnings_row({"earnings_asof": "2026-12-13T21:00:00+00:00", "earnings_through": "2027-01-12", "earnings_via": "hosted"}, today="2026-12-14")
        self.assertEqual((ok["name"], ok["provider"], ok["error"], ok["detail"]), ("Earnings calendar", "Nasdaq.com via the hosted site", None, "report dates through Jan 12"))
        short = _earnings_row({"earnings_asof": "2026-11-01T06:45:00+00:00", "earnings_through": "2026-12-01",
                               "earnings_error": "the hosted site's copy could not be read (timed out)"}, today="2026-12-14")
        self.assertEqual(short["error"], "the calendar ends Dec 1: the hosted site's copy could not be read (timed out)")
        self.assertEqual(_earnings_row({}, today="2026-12-14")["error"], "no calendar")
        partial = _earnings_row({"earnings_asof": "x", "earnings_through": "2027-01-12", "earnings_error": "Nasdaq.com did not answer"}, today="2026-12-14")
        self.assertEqual((partial["error"], partial["note"]), (None, "Nasdaq.com did not answer"))

    def test_the_component_lists_it(self):
        from feeds.component import FeedsComponent
        c = FeedsComponent()
        c._screener = D.Drivers(top=3, opener=Net(world()))
        c._screener.get()
        self.assertIn("Earnings calendar", [r["name"] for r in c.sources()])
