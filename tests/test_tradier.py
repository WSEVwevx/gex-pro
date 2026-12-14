"""The owner's Tradier chain (owner, 5 Dec 2026: "Yes, local only"): read-only market data, this PC only, OCC when it
fails, never in the main record or the archive. Synthetic responses only: no Tradier data or key in the repo."""
import io
import json
import os
import tempfile
import unittest
import urllib.error
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from gexpro import archive
from gexpro.context import pre_open
from gexsys.models import ChainSnapshot, OptionType, Quality, SourceKind
from gexsys.providers import tradier
from gexsys.providers.base import AuthError, ProviderError, ProviderUnavailable, RateLimitError

NOW = datetime(2026, 12, 7, 16, 0, tzinfo=timezone.utc)          # Monday 11:00 ET, in the session
MS = lambda t: int(t.timestamp() * 1000)
EXP = "2026-12-07"


def opt(sym, root, kind, k, bid, ask, oi=100, iv=0.2, age_s=5):
    return {"symbol": f"{root}261207{kind[0].upper()}{int(k * 1000):08d}", "root_symbol": root, "option_type": kind,
            "strike": k, "expiration_date": EXP, "contract_size": 100, "bid": bid, "ask": ask, "last": bid,
            "volume": 1, "open_interest": oi, "bid_date": MS(NOW - timedelta(seconds=age_s)),
            "trade_date": MS(NOW - timedelta(seconds=age_s)),
            "greeks": {"delta": 0.5, "gamma": 0.001, "mid_iv": iv, "smv_vol": iv, "updated_at": "2026-12-07 15:15:00"}}


class Fake:
    """A urlopen stand-in: answers by path, records every URL and header it was asked for."""
    def __init__(self, age_s=5, qqq=True, fail=None):
        self.urls, self.headers, self.age_s, self.qqq, self.fail = [], [], age_s, qqq, fail

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.urls.append(url)
        self.headers.append(dict(req.header_items()))
        if self.fail:
            code, body = self.fail
            raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(body.encode()))
        if "/markets/quotes" in url:
            q = [{"symbol": "NDX", "last": 26000.0, "prevclose": 25900.0, "trade_date": 0},
                 {"symbol": "QQQ", "last": 640.0, "prevclose": 637.0, "trade_date": MS(NOW)}]
            body = {"quotes": {"quote": q if self.qqq else q[:1]}}
        elif "/expirations" in url:
            body = {"expirations": {"date": [EXP, "2027-06-18"]}}          # the second is past max_dte
        else:
            sym = "QQQ" if "symbol=QQQ" in url else "NDX"
            if sym == "QQQ":
                rows = [opt("QQQ", "QQQ", "call", 640.0, 5.0, 5.2, age_s=self.age_s)]
            else:
                rows = [opt("NDX", "NDXP", "call", 26000.0, 150.0, 152.0, age_s=self.age_s),
                        opt("NDX", "NDXP", "put", 26000.0, 0.0, 3.0, iv=0.31, age_s=self.age_s),   # one-sided
                        opt("NDX", "NDXX", "call", 26000.0, 1.0, 2.0)]                            # not a standard root
            body = {"options": {"option": rows}}
        return io.BytesIO(json.dumps(body).encode())


def provider(fake):
    lim = SimpleNamespace(wait=lambda: None)
    return tradier.TradierProvider(token="test-token-not-real", opener=fake, clock=NOW.timestamp, limiter=lim)


CLEAN = {k: v for k, v in os.environ.items() if k not in ("GITHUB_ACTIONS", "GEX_NO_LSE", "GEX_TRADIER", "TRADIER_KEY")}


class Snapshot(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, CLEAN, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_a_full_chain_with_iv_left_to_the_engine_where_there_is_a_quote(self):
        f = Fake()
        s = provider(f).fetch_snapshot("NDX", 45, True)
        self.assertEqual((s.source, s.spot, s.prev_close), ("tradier", 26000.0, 25900.0))
        own = [c for c in s.contracts if c.root == "NDXP"]
        self.assertEqual(len(own), 2)                                         # NDXX dropped: not a standard series
        call = next(c for c in own if c.option_type == OptionType.CALL)
        put = next(c for c in own if c.option_type == OptionType.PUT)
        self.assertIsNone(call.iv)                                            # two-sided: solved from the live mid
        self.assertAlmostEqual(put.iv, 0.31)                                  # one-sided: ORATS' hourly IV
        self.assertTrue(all(c.gamma is None for c in s.contracts))            # vendor gamma never used
        self.assertEqual(call.oi_quality, Quality.EOD)
        self.assertEqual(s.spot_quality, Quality.REALTIME)                    # quotes 5 s old in the session
        self.assertTrue(any("QQQ options in NDX terms" in w for w in s.warnings))
        self.assertTrue(any(c.symbol.endswith("@NDX") for c in s.contracts))  # QQQ merged as the OCC chain does
        self.assertFalse(any("2027-06-18" in u for u in f.urls))             # past max_dte: not fetched

    def test_old_quotes_are_not_called_real_time(self):
        s = provider(Fake(age_s=900)).fetch_snapshot("NDX", 45, True)
        self.assertEqual(s.spot_quality, Quality.DELAYED)
        self.assertTrue(any("not shown to be real-time" in w for w in s.warnings))

    def test_quote_age_is_the_near_the_money_median(self):
        c = lambda k: SimpleNamespace(strike=k)
        rows = [(c(100.0), NOW - timedelta(seconds=10)), (c(101.0), NOW - timedelta(seconds=30)),
                (c(150.0), NOW - timedelta(seconds=999))]                     # far from the money: ignored
        self.assertEqual(tradier.TradierProvider.quote_age(rows, 100.0, NOW), 20.0)

    def test_outside_cash_hours_a_derived_index_uses_the_last_close(self):
        lim = SimpleNamespace(wait=lambda: None)
        def at(t, close=None):
            f = Fake()
            orig = f.__call__
            def call(req, timeout=None):
                r = orig(req, timeout)
                if "/markets/quotes" in req.full_url and close is not None:
                    body = json.loads(r.read())
                    body["quotes"]["quote"][0]["close"] = close
                    r = io.BytesIO(json.dumps(body).encode())
                return r
            p = tradier.TradierProvider(token="test-token-not-real", opener=call, clock=t.timestamp, limiter=lim)
            return p.fetch_snapshot("NDX")
        sun = datetime(2026, 12, 7, 3, 30, tzinfo=timezone.utc)               # Sunday 22:30 ET
        s = at(sun)
        self.assertEqual(s.spot, 25900.0)                                     # Friday's close, not the derived 26000
        self.assertTrue(any("derived value 26,000.00 not used" in w for w in s.warnings))
        self.assertEqual(at(NOW).spot, 26000.0)                               # in the session: the live value
        mon_eve = datetime(2026, 12, 7, 22, 0, tzinfo=timezone.utc)           # Monday 17:00 ET, after the close
        self.assertEqual(at(mon_eve, close=26050.0).spot, 26050.0)            # today's close
        self.assertEqual(at(mon_eve).spot, 26000.0)                           # no close yet: never Friday's

    def test_outside_cash_hours_each_two_sided_quote_is_solved_at_its_own_time(self):
        lim = SimpleNamespace(wait=lambda: None)
        eve = datetime(2026, 12, 7, 22, 0, tzinfo=timezone.utc)               # Monday 17:00 ET, after the close
        s = tradier.TradierProvider(token="test-token-not-real", opener=Fake(), clock=eve.timestamp, limiter=lim).fetch_snapshot("NDX")
        two = [c for c in s.contracts if c.root == "NDXP" and c.option_type == OptionType.CALL][0]
        self.assertEqual(two.greeks_time, datetime(2026, 12, 7, 21, 0, tzinfo=timezone.utc))   # the bid (10:59:55) stood at the close
        one = [c for c in s.contracts if c.root == "NDXP" and c.option_type == OptionType.PUT][0]
        self.assertEqual(one.greeks_time, datetime(2026, 12, 7, 15, 15, tzinfo=timezone.utc))  # one-sided: the vendor IV's own time
        live = provider(Fake()).fetch_snapshot("NDX")                          # in the session: solved now, as before
        self.assertIsNone([c for c in live.contracts if c.root == "NDXP" and c.option_type == OptionType.CALL][0].greeks_time)

    def test_a_quote_restamped_overnight_counts_only_where_the_root_trades_then(self):
        # Mon 7 Dec 2026 08:00 UTC: Tradier restamped Friday's NDXP quotes (unchanged) to 03:00 ET; solved there, the
        # NQ daily IV read 51.3% instead of 21.8%. NDX/NDXP/QQQ/SPY trade until the close + 15 min; SPX/SPXW also in GTH.
        fri_close = datetime(2026, 12, 4, 21, 0, tzinfo=timezone.utc)
        mon_3am = datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc)
        now = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
        q = tradier.quote_clock
        for root in ("NDX", "NDXP", "QQQ", "SPY"):
            self.assertEqual(q(root, mon_3am, fri_close, now), fri_close + timedelta(minutes=15), root)
            self.assertEqual(q(root, fri_close + timedelta(minutes=10), fri_close, now), fri_close + timedelta(minutes=10))
            self.assertEqual(q(root, None, fri_close, now), fri_close)
        for root in ("SPX", "SPXW"):
            self.assertEqual(q(root, mon_3am, fri_close, now), mon_3am, root)
            self.assertEqual(q(root, now + timedelta(hours=1), fri_close, now), now)          # never after now
        self.assertEqual(q("NDXP", fri_close - timedelta(hours=3), fri_close, now), fri_close)  # at least the close

    def test_an_index_price_stamped_after_its_close_counts_from_the_close(self):
        lim = SimpleNamespace(wait=lambda: None)
        class Late(Fake):          # QQQ's quote stamped late Sunday, as SPX's was on 6 Dec; NDX is a fixed SPX stand-in here
            def __call__(self, req, timeout=None):
                r = Fake.__call__(self, req, timeout)
                if "/markets/quotes" in req.full_url:
                    body = json.loads(r.read())
                    body["quotes"]["quote"][0].update(trade_date=MS(datetime(2026, 12, 7, 4, 44, tzinfo=timezone.utc)))
                    r = io.BytesIO(json.dumps(body).encode())
                return r
        sun = datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc)               # Monday 01:00 ET
        s = tradier.TradierProvider(token="test-token-not-real", opener=Late(), clock=sun.timestamp, limiter=lim).fetch_snapshot("NDX")
        self.assertEqual(s.spot_time, datetime(2026, 12, 4, 21, 0, tzinfo=timezone.utc))       # Friday's 16:00 ET close
        self.assertEqual(s.spot, 26000.0)                                     # a timed quote is used as it is

    def test_no_etf_price_means_index_options_only(self):
        s = provider(Fake(qqq=False)).fetch_snapshot("NDX", 45, True)
        self.assertFalse(any(c.symbol.endswith("@NDX") for c in s.contracts))
        self.assertTrue(any("QQQ options not used" in w for w in s.warnings))


class Safety(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, CLEAN, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_only_market_data_endpoints_are_ever_called(self):
        f = Fake()
        p = provider(f)
        p.fetch_snapshot("NDX", 45, True)
        self.assertTrue(f.urls and all(u.startswith("https://api.tradier.com/v1/markets/") for u in f.urls))
        for path in ("/accounts/1/orders", "/user/profile", "/watchlists"):
            with self.assertRaises(ProviderError):
                p._get(path)

    def test_the_key_goes_in_a_header_never_the_url_or_an_error(self):
        f = Fake(fail=(401, "Invalid Access Token"))
        with self.assertRaises(AuthError) as e:
            provider(f).fetch_snapshot("NDX", 45, True)
        self.assertNotIn("test-token-not-real", str(e.exception))
        self.assertFalse(any("test-token-not-real" in u for u in f.urls))
        self.assertEqual(f.headers[0].get("Authorization"), "Bearer test-token-not-real")

    def test_a_refusal_names_tradiers_reason(self):
        # 8 Dec 2026: a valid key whose market-data approval was withdrawn; the bare "401" hid that
        body = '{"fault":{"faultstring":"Access Token not approved","detail":{"errorcode":"keymanagement.service.access_token_not_approved"}}}'
        with self.assertRaises(AuthError) as e:
            provider(Fake(fail=(401, body))).fetch_snapshot("NDX", 45, True)
        self.assertEqual(str(e.exception), "HTTP 401: Tradier refused the key (Access Token not approved)")
        with self.assertRaises(AuthError) as e:
            provider(Fake(fail=(401, "Invalid Access Token"))).fetch_snapshot("NDX", 45, True)   # not JSON
        self.assertEqual(str(e.exception), "HTTP 401: Tradier refused the key")

    def test_quota_violation_is_a_rate_limit(self):
        with self.assertRaises(RateLimitError):
            provider(Fake(fail=(400, "Quota Violation"))).fetch_snapshot("NDX", 45, True)
        with self.assertRaises(ProviderUnavailable):
            provider(Fake(fail=(500, "oops"))).fetch_snapshot("NDX", 45, True)

    def test_never_on_github_or_in_the_hosted_build(self):
        for var in ("GITHUB_ACTIONS", "GEX_NO_LSE"):
            with mock.patch.dict(os.environ, {var: "1", "GEX_TRADIER": "1", "TRADIER_KEY": "x"}):
                self.assertIsNotNone(tradier.why_not_here())
                self.assertFalse(tradier.enabled())
                f = Fake()
                with self.assertRaises(AuthError):
                    provider(f).fetch_snapshot("NDX", 45, True)
                self.assertEqual(f.urls, [])                                  # refused before any request

    def test_off_unless_switched_on_with_a_key(self):
        with mock.patch.object(tradier, "read_key", return_value="x"):
            self.assertFalse(tradier.enabled())
            with mock.patch.dict(os.environ, {"GEX_TRADIER": "1"}):
                self.assertTrue(tradier.enabled())
        with mock.patch.dict(os.environ, {"GEX_TRADIER": "1"}), mock.patch.object(tradier, "read_key", return_value=None):
            self.assertFalse(tradier.enabled())


class Fallback(unittest.TestCase):
    def test_the_occ_estimate_when_tradier_fails(self):
        occ_snap = ChainSnapshot(underlying="NDX", source_kind=SourceKind.INDEX, spot=1.0, spot_time=None,
                                 spot_quality=Quality.DELAYED, contracts=[], source="occ+vix")
        bad = SimpleNamespace(fetch_snapshot=mock.Mock(side_effect=AuthError("no key")))
        occ = SimpleNamespace(fetch_snapshot=mock.Mock(return_value=occ_snap), label="OCC", vol_date="d")
        w = tradier.WithFallback(bad, occ)
        s = w.fetch_snapshot("NDX", 45, True)
        self.assertEqual((s.source, w.last_label, w.label), ("occ+vix", "OCC", "TRADIER"))
        self.assertIn("Tradier unavailable", s.warnings[0])
        self.assertEqual(w.vol_date, "d")                                     # other attributes from the OCC provider

    def test_tradier_when_it_works(self):
        good_snap = SimpleNamespace(source="tradier", warnings=[])
        good = SimpleNamespace(fetch_snapshot=mock.Mock(return_value=good_snap))
        occ = SimpleNamespace(fetch_snapshot=mock.Mock(), label="OCC")
        w = tradier.WithFallback(good, occ)
        self.assertIs(w.fetch_snapshot("NDX", 45, True), good_snap)
        self.assertEqual(w.last_label, "TRADIER")
        occ.fetch_snapshot.assert_not_called()


def summary(asof, chain=None, backup=None):
    return {"asof": asof, "status": "OK", "backup": backup, "chain": chain, "ref_price": 26000.0, "underlying": "NDX",
            "regime": "POSITIVE", "net": 1e9, "zero_gamma": {"price": 25800.0}, "call_wall": {"price": 26500.0},
            "put_wall": {"price": 25500.0}, "abs_gamma": {"price": 26000.0},
            "extras": {"expected_move": {"daily_points": 300.0, "daily_iv": 0.2}}}


class StaysLocal(unittest.TestCase):
    def test_the_main_record_never_takes_a_tradier_plan(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch("gexpro.context.bias.compute", return_value={"bias": "Bullish", "confidence": "low"}):
            day = Path(tmp) / "NQ-TRADIER" / "20261207"
            day.mkdir(parents=True)
            (day / "130000_000000.json").write_text(json.dumps(summary("2026-12-07T13:00:00+00:00", "tradier")))
            w = SimpleNamespace(cfg=SimpleNamespace(market="NQ"), store=SimpleNamespace(root=Path(tmp)), key="NQ-TRADIER")
            self.assertEqual(pre_open(SimpleNamespace(workers={"NQ-TRADIER": w}), date(2026, 12, 7)), {"NQ": None})

    def test_the_archive_never_lists_a_tradier_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            day = Path(tmp) / "NQ-TRADIER" / "20261207"
            day.mkdir(parents=True)
            (day / "200000_000000.json").write_text(json.dumps(summary("2026-12-07T20:00:00+00:00", "tradier")))
            got = archive.candidates(Path(tmp) / "NQ-TRADIER", date(2026, 12, 7))
            self.assertEqual(len(got), 1)
            self.assertFalse(any(c["usable"] or c["estimate"] for c in got))


class Resp(io.BytesIO):
    """A response with headers, as urllib gives (the Fake above has none)."""
    def __init__(self, body: bytes, date: str, status: int = 200):
        super().__init__(body)
        self.headers, self.status = {"Date": date, "X-Ratelimit-Used": "3"}, status


class KeepEveryByte(unittest.TestCase):
    """notes/prompts/tradier.md "Keep every byte" (owner, 6 Dec 2026): every response saved, byte for byte."""
    def setUp(self):
        self.env = mock.patch.dict(os.environ, CLEAN, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_every_response_is_saved_byte_for_byte_without_the_key(self):
        from gexsys.providers import tradier_raw
        f = Fake()
        date_hdr = "Mon, 07 Dec 2026 16:00:00 GMT"
        opener = lambda req, timeout=None: Resp(f(req).read(), date_hdr)
        with tempfile.TemporaryDirectory() as tmp:
            store = tradier_raw.RawStore(Path(tmp))
            p = tradier.TradierProvider(token="test-token-not-real", opener=opener, clock=NOW.timestamp,
                                        limiter=SimpleNamespace(wait=lambda: None), raw=store)
            p.fetch_snapshot("NDX", 45, True)
            files = sorted(Path(tmp).rglob("*.gz"))
            self.assertEqual(len(files), len(f.urls))                       # one file per response
            self.assertTrue(all(fl.parent.parent.name == "NDX" for fl in files))
            for fl in files:
                head, body = tradier_raw.read(fl)
                self.assertNotIn("test-token-not-real", json.dumps(head))
                self.assertEqual((head["status"], head["date"]), (200, date_hdr))
                self.assertEqual(head["ratelimit"], {"X-Ratelimit-Used": "3"})
                if body is not None:
                    json.loads(body)                                       # the body exactly as sent
            self.assertNotIn(b"test-token-not-real", b"".join(fl.read_bytes() for fl in files))
            self.assertEqual(store.failed, 0)

    def test_an_identical_response_is_a_reference_not_a_copy(self):
        from gexsys.providers import tradier_raw
        with tempfile.TemporaryDirectory() as tmp:
            st = tradier_raw.RawStore(Path(tmp))
            a = st.save("SPX", "/markets/quotes", {"symbols": "SPX"}, 200, {}, b'{"x":1}', now=NOW)
            b = st.save("SPX", "/markets/quotes", {"symbols": "SPX"}, 200, {}, b'{"x":1}', now=NOW + timedelta(seconds=60))
            c = st.save("SPX", "/markets/quotes", {"symbols": "SPX"}, 200, {}, b'{"x":2}', now=NOW + timedelta(seconds=120))
            self.assertEqual(tradier_raw.read(a)[1], b'{"x":1}')
            hb, bb = tradier_raw.read(b)
            self.assertEqual((hb["same_as"], bb), (a.name, None))
            self.assertEqual(tradier_raw.read(c)[1], b'{"x":2}')

    def test_a_refused_response_is_saved_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            from gexsys.providers import tradier_raw
            p = tradier.TradierProvider(token="test-token-not-real", opener=Fake(fail=(400, "Quota Violation")),
                                        clock=NOW.timestamp, limiter=SimpleNamespace(wait=lambda: None),
                                        raw=tradier_raw.RawStore(Path(tmp)))
            with self.assertRaises(RateLimitError):
                p.fetch_snapshot("NDX", 45, True)
            (fl,) = Path(tmp).rglob("*.gz")
            head, body = tradier_raw.read(fl)
            self.assertEqual((head["status"], body), (400, b"Quota Violation"))

    def test_a_corrupt_file_is_caught_on_read(self):
        import gzip
        from gexsys.providers import tradier_raw
        with tempfile.TemporaryDirectory() as tmp:
            fl = tradier_raw.RawStore(Path(tmp)).save("SPX", "/markets/quotes", {}, 200, {}, b'{"x":1}', now=NOW)
            head, _, body = gzip.decompress(fl.read_bytes()).partition(b"\n")
            fl.write_bytes(gzip.compress(head + b"\n" + b'{"x":9}'))
            with self.assertRaises(ValueError):
                tradier_raw.read(fl)

    def test_a_save_that_fails_never_breaks_the_fetch(self):
        from gexsys.providers import tradier_raw
        st = tradier_raw.RawStore(Path("Z:/no/such/drive/really"))
        with mock.patch("gexsys.atomic.write_bytes", side_effect=OSError("disk full")):
            self.assertIsNone(st.save("SPX", "/markets/quotes", {}, 200, {}, b"{}", now=NOW))
        self.assertEqual((st.failed, st.saved), (1, 0))

    def test_quote_age_uses_the_servers_clock(self):
        """V3: a PC clock 10 minutes fast must not make live quotes look stale."""
        f = Fake(age_s=5)
        srv = "Mon, 07 Dec 2026 16:00:00 GMT"                               # NOW, the time the quotes were served
        opener = lambda req, timeout=None: Resp(f(req).read(), srv)
        pc_fast = (NOW + timedelta(minutes=10)).timestamp
        p = tradier.TradierProvider(token="test-token-not-real", opener=opener, clock=pc_fast,
                                    limiter=SimpleNamespace(wait=lambda: None))
        s = p.fetch_snapshot("NDX", 45, True)
        self.assertEqual(s.spot_quality, Quality.REALTIME)
        self.assertAlmostEqual(p.clock_offset_s, -600.0)


FAR = "2026-12-21"                                                    # 14 days out: the far tier


class TierFake(Fake):
    """Fake with a near (0 DTE) and a far expiry; each chain row carries the expiration it was asked for."""
    def __call__(self, req, timeout=None):
        url = req.full_url
        if "/expirations" in url:
            self.urls.append(url)
            return Resp(json.dumps({"expirations": {"date": [EXP, FAR]}}).encode(), "Mon, 07 Dec 2026 16:00:00 GMT")
        body = json.loads(super().__call__(req, timeout).read())
        if "/chains" in url and f"expiration={FAR}" in url:
            for o in body["options"]["option"]:
                o["expiration_date"] = FAR
        r = Resp(json.dumps(body).encode(), "Mon, 07 Dec 2026 16:00:00 GMT")
        r.headers.update({"X-Ratelimit-Allowed": "120", "X-Ratelimit-Available": "101"})
        return r


class Tiers(unittest.TestCase):
    """notes/prompts/tradier.md step 3: 0-7 DTE every refresh, later expiries every 5 min, expirations once a day."""
    def setUp(self):
        self.env = mock.patch.dict(os.environ, CLEAN, clear=True)
        self.env.start()
        self.t = [NOW.timestamp()]
        self.f = TierFake()
        self.p = tradier.TradierProvider(token="test-token-not-real", opener=self.f, clock=lambda: self.t[0],
                                         limiter=SimpleNamespace(wait=lambda: None))

    def tearDown(self):
        self.env.stop()

    def count(self, part):
        return sum(part in u for u in self.f.urls)

    def test_far_expiries_are_reused_for_five_minutes_and_near_ones_never(self):
        self.p.fetch_snapshot("NDX", 45, True)
        self.assertEqual((self.count(f"symbol=NDX&expiration={EXP}"), self.count(f"symbol=NDX&expiration={FAR}")), (1, 1))
        self.t[0] += 60
        s = self.p.fetch_snapshot("NDX", 45, True)
        self.assertEqual((self.count(f"symbol=NDX&expiration={EXP}"), self.count(f"symbol=NDX&expiration={FAR}")), (2, 1))
        self.assertEqual(self.count("/expirations?symbol=NDX"), 1)          # once a day
        self.assertTrue(any(c.expiration.date().isoformat() == FAR for c in s.contracts if c.root == "NDXP"))
        self.assertTrue(any("later expiries as of 11:00:00 AM ET" in w for w in s.warnings))
        self.t[0] += tradier.FAR_S - 60                                     # 5 min after the far batch: refetched
        s = self.p.fetch_snapshot("NDX", 45, True)
        self.assertEqual(self.count(f"symbol=NDX&expiration={FAR}"), 2)
        self.assertFalse(any("later expiries as of" in w for w in s.warnings))

    def test_the_expirations_list_is_asked_again_the_next_day(self):
        self.p.fetch_snapshot("NDX", 45, True)
        self.t[0] += 86400
        self.p.fetch_snapshot("NDX", 45, True)
        self.assertEqual(self.count("/expirations?symbol=NDX"), 2)

    def test_health_shows_each_tiers_time_and_the_rate_limit_headroom(self):
        self.p.fetch_snapshot("NDX", 45, True)
        self.t[0] += 60
        self.p.fetch_snapshot("NDX", 45, True)
        row = self.p.health_row()
        t = row["tiers"]["NDX"]
        self.assertEqual((t["near_at"], t["far_at"], t["near_n"], t["far_n"]), ("11:01:00 AM", "11:00:00 AM", 1, 1))
        self.assertEqual(t["age_s"]["near"], 5.0)                           # quotes 5 s old at the server's clock
        self.assertEqual(row["ratelimit"], {"allowed": "120", "available": "101", "used": "3"})
        self.assertIn("101 of 120 a minute left", row["note"])

    def test_the_worker_refreshes_every_minute_in_the_session_only_while_tradier_answers(self):
        self.assertEqual(self.p.refresh_s(NOW), tradier.TIER_RTH_S)
        self.assertIsNone(self.p.refresh_s(datetime(2026, 12, 6, 16, 0, tzinfo=timezone.utc)))   # Sunday
        both = tradier.WithFallback(self.p, SimpleNamespace())
        self.assertEqual(both.refresh_s(NOW), 60)
        self.p.last_error = "HTTP 502 from Tradier"
        self.assertIsNone(both.refresh_s(NOW))                              # failing: the config's cadence

    def test_the_worker_takes_the_providers_cadence(self):
        from tests.test_integration import synth_cfg
        from gexsys.service import MarketWorker
        import time
        with tempfile.TemporaryDirectory() as tmp:
            w = MarketWorker(synth_cfg(tmp, refresh={"rth_seconds": 300, "eth_seconds": 900, "closed_seconds": 3600}))
            sat = datetime(2026, 11, 21, 17, 0, tzinfo=timezone.utc)        # Saturday: no paste slot nearby
            w.provider.refresh_s = lambda now: 45
            t0 = time.time()
            w.step(sat)
            self.assertAlmostEqual(w.next_run - t0, 45, delta=5)
            w.provider.refresh_s = lambda now: None
            t0 = time.time()
            w.step(sat)
            self.assertAlmostEqual(w.next_run - t0, 3600, delta=5)


class LateFake(Fake):
    """The 3:59:57 PM ET pass of 7 Dec 2026: QQQ's 0DTE chain answered at 4:00:19 PM ET, after its 4:00 PM expiry."""
    def __call__(self, req, timeout=None):
        body = super().__call__(req, timeout).read()
        late = "/chains" in req.full_url and "symbol=QQQ" in req.full_url
        return Resp(body, "Mon, 07 Dec 2026 21:00:19 GMT" if late else "Mon, 07 Dec 2026 20:59:58 GMT")


class ExpiredChain(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, CLEAN, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_a_chain_that_arrives_after_its_expiry_is_never_priced(self):
        at = datetime(2026, 12, 7, 20, 59, 57, tzinfo=timezone.utc)
        p = tradier.TradierProvider(token="test-token-not-real", opener=LateFake(), clock=at.timestamp,
                                    limiter=SimpleNamespace(wait=lambda: None))
        s = p.fetch_snapshot("NDX", 45, True)
        self.assertEqual(sorted(c.root for c in s.contracts), ["NDXP", "NDXP"])   # NDX's chain came at 3:59:58 PM
        self.assertIn("1 QQQ contract left out: the chain arrived after the expiry", s.warnings)
        self.assertFalse(any("NDX contracts left out" in w for w in s.warnings))


class OneRateBudget(unittest.TestCase):
    def test_every_provider_shares_one_limiter_under_the_keys_limit(self):
        a, b = tradier.TradierProvider(token="x"), tradier.TradierProvider(token="y")
        self.assertIs(a.limiter, b.limiter)
        from gexsys.providers.base import RateLimiter
        t, sent = [0.0], []
        lim = RateLimiter(tradier.RATE_PER_MIN, clock=lambda: t[0], sleep=lambda d: t.__setitem__(0, t[0] + d), burst=5)
        for _ in range(400):
            lim.wait()
            sent.append(t[0])
        worst = max(sum(1 for x in sent if s <= x < s + 60) for s in sent)
        self.assertLessEqual(worst, 95)                                     # 90 a minute + the burst, under 120


class Dropped(unittest.TestCase):
    """13 Dec 2026: one connection reset right after the PC woke left QQQ and SPY out of a pass; a call with no answer
    is now tried again after 1 s and 3 s (tradier.RETRY_WAIT_S). An HTTP error is an answer and is not, except a gateway
    error (502/503/504: on 7 Dec 2026 two 504s cost QQQ in one pass and ES its levels in another)."""
    def flaky(self, fails, match="symbol=QQQ"):
        fake, left = Fake(), {"n": fails}
        def opener(req, timeout=None):
            if match in req.full_url and left["n"] > 0:
                left["n"] -= 1
                fake.urls.append(req.full_url)
                raise urllib.error.URLError(ConnectionResetError(10054, "An existing connection was forcibly closed"))
            return fake(req, timeout)
        p = provider(opener)
        waits = []
        p.sleep = waits.append
        return p, fake, waits

    def test_one_dropped_connection_is_tried_again_and_the_etf_stays(self):
        with mock.patch.dict(os.environ, CLEAN, clear=True):
            p, fake, waits = self.flaky(1)
            s = p.fetch_snapshot("NDX", 45, True)
        self.assertFalse(any("options not used" in w for w in s.warnings), s.warnings)
        self.assertTrue(any(c.root == "QQQ" for c in s.contracts))
        self.assertEqual(waits, [1.0])

    def test_three_dropped_tries_give_up_with_the_cause(self):
        with mock.patch.dict(os.environ, CLEAN, clear=True):
            p, fake, waits = self.flaky(3)
            s = p.fetch_snapshot("NDX", 45, True)
        w = next(w for w in s.warnings if "QQQ options not used" in w)
        self.assertIn("forcibly closed", w)
        self.assertIn("tried 3 times", w)
        self.assertEqual(waits, [1.0, 3.0])

    def test_a_gateway_error_is_tried_again(self):
        fake, left = Fake(), {"n": 1}
        def opener(req, timeout=None):
            if "symbol=NDX" in req.full_url and "/chains" in req.full_url and left["n"] > 0:
                left["n"] -= 1
                raise urllib.error.HTTPError(req.full_url, 504, "Gateway Time-out", {}, io.BytesIO(b"<!DOCTYPE html>"))
            return fake(req, timeout)
        with mock.patch.dict(os.environ, CLEAN, clear=True):
            p = provider(opener)
            waits = []
            p.sleep = waits.append
            s = p.fetch_snapshot("NDX", 45, True)
        self.assertTrue(any(c.root.startswith("NDX") for c in s.contracts))
        self.assertEqual(waits, [1.0])

    def test_a_gateway_error_every_time_gives_up_and_says_so(self):
        def opener(req, timeout=None):
            if "/chains" in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 504, "Gateway Time-out", {}, io.BytesIO(b"<!DOCTYPE html>"))
            return Fake()(req, timeout)
        with mock.patch.dict(os.environ, CLEAN, clear=True):
            p = provider(opener)
            p.sleep = lambda s: None
            with self.assertRaises(tradier.ProviderUnavailable) as e:
                p.fetch_snapshot("NDX", 45, True)
        self.assertIn("HTTP 504 from Tradier (tried 3 times)", str(e.exception))

    def test_a_caller_that_counts_its_own_tries_gets_one_call(self):
        # the trade tape (gexpro/tradier_tape.py) tries a contract 3 times itself: 3 x 3 calls was 9 (CI, 13 Dec 2026)
        calls = []
        def opener(req, timeout=None):
            calls.append(req.full_url)
            raise urllib.error.HTTPError(req.full_url, 502, "Bad Gateway", {}, io.BytesIO(b"bad gateway"))
        with mock.patch.dict(os.environ, CLEAN, clear=True):
            p = provider(opener)
            p.retry_wait_s = ()
            p.sleep = lambda s: self.fail("no wait without a retry")
            with self.assertRaises(tradier.ProviderUnavailable) as e:
                p._get("/markets/quotes", symbols="NDX")
        self.assertEqual(len(calls), 1)
        self.assertEqual(str(e.exception), "HTTP 502 from Tradier")

    def test_an_http_error_is_not_tried_again(self):
        with mock.patch.dict(os.environ, CLEAN, clear=True):
            p = provider(Fake(fail=(401, '{"fault": {"faultstring": "Invalid Access Token"}}')))
            p.sleep = lambda s: self.fail("an HTTP error must not be tried again")
            with self.assertRaises(tradier.AuthError):
                p.fetch_snapshot("NDX", 45, True)
        self.assertEqual(p.calls, 1)
