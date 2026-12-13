"""The Quant tab (PR 1): statistics, GARCH, the daily-history cache, the Vol desk and Distribution panels, the component.
Every number has a hand-checkable case; the GARCH fit recovers seeded parameters; the gamma P&L identity is checked
against the engine's own exposure unit and a Black-76 repricing."""
import json
import math
import random
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from gexsys import engine, marketcal, pricing
from gexsys.quant import desk, edge, garch, odds, stats
from gexsys.quant.history import DailyHistory, last_complete_day
from gexpro.quant import QuantComponent, def_hash, merge_bars, read_sessions

ROOT = Path(__file__).resolve().parent.parent
UTC = timezone.utc


def bars_from(start_ts, closes, hl=None):
    """5-minute bars opening at start_ts, start_ts + 300, ... with the given closes."""
    out = []
    for i, c in enumerate(closes):
        h, l = (hl[i] if hl else (c, c))
        out.append([start_ts + 300 * i, c, h, l, c, 0])
    return out


class Stats(unittest.TestCase):
    def test_normal_cdf_and_coverage_constants(self):
        self.assertAlmostEqual(stats.ncdf(0), 0.5, places=15)
        self.assertAlmostEqual(stats.ncdf(1.6448536269514722), 0.95, places=12)
        self.assertAlmostEqual(2 * stats.ncdf(1) - 1, 0.6826894921370859, places=12)
        self.assertAlmostEqual(2 * stats.ncdf(2) - 1, 0.9544997361036416, places=12)
        self.assertAlmostEqual(2 * stats.ncdf(3) - 1, 0.9973002039367398, places=12)
        self.assertAlmostEqual(stats.ncdf(-8), 6.22096057427e-16, delta=1e-25)      # erfc keeps the far tail

    def test_wilson_matches_the_track_record_formula(self):
        from trackrecord.score import wilson
        for k, n in ((0, 10), (7, 10), (50, 100), (999, 1000)):
            lo, hi = stats.wilson(k, n)
            ref = wilson(k, n)
            self.assertAlmostEqual(lo, ref[0], places=3)
            self.assertAlmostEqual(hi, ref[1], places=3)
        self.assertIsNone(stats.wilson(0, 0))

    def test_returns_skip_gaps_and_realized_is_the_sum_of_squares(self):
        t0 = 1_800_000_000
        b = bars_from(t0, [100, 101, 100, 102])
        b.append([t0 + 300 * 3 + 3600, 103, 103, 103, 103, 0])          # an hour later: not a 5-minute return
        r = stats.log_returns(stats.closes_in(b, 0, math.inf))
        self.assertEqual(len(r), 3)
        rv = stats.realized(b, 0, math.inf)
        want = math.log(101 / 100) ** 2 + math.log(100 / 101) ** 2 + math.log(102 / 100) ** 2
        self.assertAlmostEqual(rv["var"], want, places=15)
        self.assertEqual(rv["n"], 3)

    def test_parkinson_on_known_ranges(self):
        t0 = 1_800_000_000
        b = bars_from(t0, [100, 100, 100], hl=[(101, 99), (102, 98), (100.5, 99.5)])
        rv = stats.realized(b, 0, math.inf)
        want = (math.log(102 / 98) ** 2 + math.log(100.5 / 99.5) ** 2) / (4 * math.log(2))   # the first close starts it
        self.assertAlmostEqual(rv["parkinson_var"], want, places=15)

    def test_the_distribution_leaves_out_a_return_over_a_missing_bar(self):
        b = bars_from(1_800_000_000, [100, 101, 102, 103, 104])
        del b[2]                                                            # one bar missing: a 10-minute step
        cl = stats.closes_in(b, 0, math.inf)
        self.assertEqual(len(stats.log_returns(cl)), 3)                     # realized variance keeps it
        self.assertEqual(len(stats.log_returns(cl, stats.BAR_S)), 2)        # the Distribution does not

    def test_window_bounds_use_the_bar_close(self):
        t0 = 1_800_000_000
        b = bars_from(t0, [1, 2, 3, 4])
        self.assertEqual([x[0] for x in stats.closes_in(b, t0 + 300, t0 + 900)], [t0 + 300, t0 + 600, t0 + 900])

    def test_moments(self):
        m = stats.moments([1, 2, 3, 4, 5])
        self.assertAlmostEqual(m["mean"], 3)
        self.assertAlmostEqual(m["sd"], math.sqrt(2))
        self.assertAlmostEqual(m["skew"], 0, places=15)
        self.assertAlmostEqual(m["kurt"], (34 / 5) / 4 - 3)                 # m4 = 6.8, m2 = 2
        self.assertIsNone(stats.moments([1, 1, 1, 1]))
        self.assertIsNone(stats.moments([1, 2, 3]))

    def test_coverage_and_histogram(self):
        z = [-3.5, -1.5, -0.5, 0, 0.5, 2.5, 9]
        c = stats.coverage(z)
        self.assertEqual([x["hit"] for x in c], [3, 4, 5])
        self.assertEqual(c[0]["n"], 7)
        h = stats.histogram(z)
        self.assertEqual(sum(h["counts"]), 7)
        self.assertEqual(h["counts"][-1], 1)                                # 9 sigma lands in the last bin
        self.assertAlmostEqual(sum(h["normal"]), 7, places=12)
        self.assertEqual(len(h["edges"]), 16)


def simulate_garch(n, omega, alpha, beta, nu, seed):
    rng = random.Random(seed)
    h = omega / (1 - alpha - beta)
    out, e = [], 0.0
    for i in range(n):
        if i:
            h = omega + alpha * e * e + beta * h
        t = rng.gauss(0, 1) / math.sqrt(rng.gammavariate(nu / 2, 2) / nu)   # Student-t
        e = math.sqrt(h) * t * math.sqrt((nu - 2) / nu)                     # variance h
        out.append(e)
    return out


class Garch(unittest.TestCase):
    def test_recovers_seeded_parameters(self):
        r = simulate_garch(4000, 2e-6, 0.08, 0.90, 6.0, seed=20261212)
        f = garch.fit(r)
        self.assertEqual(f["status"], "ok")
        self.assertAlmostEqual(f["alpha"], 0.08, delta=0.025)
        self.assertAlmostEqual(f["beta"], 0.90, delta=0.035)
        self.assertAlmostEqual(f["nu"], 6.0, delta=2.0)
        self.assertLess(f["grad_norm"], garch.GRAD_TOL)
        self.assertLess(f["persistence"], 1)

    def test_the_reported_loglik_is_the_likelihood_at_the_reported_parameters(self):
        r = simulate_garch(600, 3e-6, 0.1, 0.85, 7.0, seed=7)
        f = garch.fit(r)
        self.assertAlmostEqual(garch.loglik(r, f["omega"], f["alpha"], f["beta"], f["nu"]), f["ll"], delta=1e-6 * abs(f["ll"]))
        # and it is a maximum: small moves of each parameter lower it
        for k, d in (("alpha", 0.01), ("beta", 0.01), ("nu", 0.5)):
            p = {x: f[x] for x in ("omega", "alpha", "beta", "nu")}
            for s in (-1, 1):
                q = dict(p, **{k: p[k] + s * d})
                self.assertLess(garch.loglik(r, **q), f["ll"])

    def test_next_variance_is_the_recursion_one_step_on(self):
        r = simulate_garch(600, 3e-6, 0.1, 0.85, 7.0, seed=8)
        f = garch.fit(r)
        mu = sum(r) / len(r)
        eps = [x - mu for x in r]
        h = sum(e * e for e in eps) / len(eps)
        for e in eps[:-1]:
            h = f["omega"] + f["alpha"] * e * e + f["beta"] * h
        nxt = f["omega"] + f["alpha"] * eps[-1] ** 2 + f["beta"] * h
        self.assertAlmostEqual(f["next_var"], nxt, delta=1e-9 * nxt)
        self.assertAlmostEqual(f["longrun_var"], f["omega"] / (1 - f["alpha"] - f["beta"]), delta=1e-12)

    def test_too_few_or_flat_returns_are_unavailable(self):
        self.assertEqual(garch.fit([0.01] * 499)["status"], "unavailable")
        self.assertEqual(garch.fit([0.0] * 600)["status"], "unavailable")


class Golden(unittest.TestCase):
    """The formula sheet's worked examples that this tab uses (notes/quant/formulas.md, corrected)."""
    def test_5_1_daily_vol_annualized(self):
        self.assertAlmostEqual(0.01 * math.sqrt(252) * 100, 15.87, places=2)

    def test_6_1_square_root_of_time(self):
        self.assertAlmostEqual(math.sqrt(100), 10.0)

    def test_7_5_gamma_pnl_identity_against_the_engine_unit_and_a_repricing(self):
        # dealer short 1,000 calls and long 1,500 puts on an index at 20,000; net exposure in the engine's unit
        S, T, vol = 20000.0, 2 / 365, 0.20
        book = [(+1, 1000, 19900.0), (-1, 1500, 20100.0), (+1, 400, 20000.0)]      # (sign, OI, strike)
        M = 100.0
        G = sum(s * oi * pricing.black76_gamma(S, k, T, 0.0, vol) * M for s, oi, k in book) * engine.unit_scale("usd_per_1pct", S)
        dS = 0.002 * S
        pnl = 0.0
        for s, oi, k in book:
            v = lambda x: pricing.black76_price(x, k, T, 0.0, vol, True)
            delta = (v(S + 1e-3) - v(S - 1e-3)) / 2e-3
            # a delta-hedged book's P&L for a move of size dS, up and down averaged: the odd (speed) terms cancel,
            # leaving 1/2 Gamma dS^2 + O(dS^4), the part that depends on realized variance
            up = v(S + dS) - v(S) - delta * dS
            dn = v(S - dS) - v(S) + delta * dS
            pnl += s * oi * M * (up + dn) / 2
        model = 50.0 * G * (dS / S) ** 2
        self.assertAlmostEqual(pnl, model, delta=0.02 * abs(model))


class Desk(unittest.TestCase):
    def plan(self, session, asof, ref=100.0, em=2.0, net=1e9):
        return {"session": session, "asof": asof, "ref": ref, "em": em, "net": net, "em_iv": 0.3}

    def test_window_realized_and_gamma_pnl(self):
        d = date(2026, 12, 11)
        close = marketcal.rth_close_dt(d)
        start = close - timedelta(minutes=60)
        closes = [100 * (1.001 if i % 2 else 1.0) for i in range(13)]       # alternating +-0.1%: 12 returns
        b = bars_from(int(start.timestamp()) - 300, closes)
        w = desk.window(self.plan("2026-12-11", start.isoformat()), b, close.timestamp())
        self.assertEqual(w["status"], "ok")
        self.assertEqual(w["n"], 12)
        rv = 100 * math.sqrt(12 * math.log(1.001) ** 2)
        self.assertAlmostEqual(w["realized"], rv, places=12)
        self.assertAlmostEqual(w["diff"], 2.0 - rv, places=12)
        self.assertAlmostEqual(w["gamma_pnl"], 50 * 1e9 * ((rv / 100) ** 2 - (2 / 100) ** 2), delta=1e-3)

    def test_a_window_with_missing_bars_is_unavailable(self):
        d = date(2026, 12, 11)
        close = marketcal.rth_close_dt(d)
        start = close - timedelta(minutes=60)
        b = bars_from(int(start.timestamp()) - 300, [100, 101, 100, 101, 100])   # 4 returns of 12 steps
        w = desk.window(self.plan("2026-12-11", start.isoformat()), b, close.timestamp())
        self.assertEqual(w["status"], "unavailable")
        self.assertIn("4 of 12", w["why"])

    def test_vrp_uses_only_completed_windows(self):
        days = [f"2026-01-{i:02d}" for i in range(1, 31)]
        spx = [(d, 100 * 1.01 ** (i % 2)) for i, d in enumerate(days)]        # +-1% every day
        vix = [(d, 20.0) for d in days]
        out = desk.vrp(vix, spx, days=5)
        self.assertEqual(out["n"], 30 - 5)                                   # the last 5 closes have no full window
        rv = 100 * math.sqrt(252 * math.log(1.01) ** 2)
        self.assertAlmostEqual(out["mean"], 20 - rv, places=9)

    def test_session_move_final_and_live(self):
        s = [{"plan": self.plan("2026-12-11", "2026-12-11T06:00:00+00:00", ref=100, em=4),
              "outcome": {"close": 102}}]
        m = desk.session_move(s, datetime(2026, 12, 12, tzinfo=UTC), None)
        self.assertEqual((m["final"], m["sigma"]), (True, 0.5))
        s[0]["outcome"] = None
        m = desk.session_move(s, datetime(2026, 12, 11, 15, tzinfo=UTC), {"price": 98, "asof": "x"})
        self.assertEqual((m["final"], m["sigma"]), (False, -0.5))

    def test_no_look_ahead_in_a_complete_window(self):
        """Bars after the close change nothing (the window ends at the close)."""
        d = date(2026, 12, 11)
        close = marketcal.rth_close_dt(d)
        start = close - timedelta(minutes=60)
        b = bars_from(int(start.timestamp()) - 300, [100 * (1.001 if i % 2 else 1.0) for i in range(13)])
        p = self.plan("2026-12-11", start.isoformat())
        a = desk.window(p, b, close.timestamp())
        rng = random.Random(1)
        noisy = b + [[int(close.timestamp()) + 300 * i, 0, 0, 0, rng.uniform(50, 150), 0] for i in range(1, 30)]
        self.assertEqual(desk.window(p, noisy, close.timestamp())["realized"], a["realized"])


class History(unittest.TestCase):
    def test_last_complete_day(self):
        sat = datetime(2026, 12, 12, 15, tzinfo=UTC)
        self.assertEqual(last_complete_day(sat), date(2026, 12, 11))
        fri_mid = marketcal.rth_close_dt(date(2026, 12, 11)) - timedelta(hours=1)
        self.assertEqual(last_complete_day(fri_mid), date(2026, 12, 10))

    def test_fetches_only_new_days_and_never_rewrites(self):
        calls = []

        class P:
            def history(self, sym, start, end):
                calls.append((sym, start, end))
                return [{"date": "2026-12-10", "open": 1, "high": 2, "low": 0.5, "close": 1.5},
                        {"date": "2026-12-11", "open": 1, "high": 2, "low": 0.5, "close": 1.6}]
        with tempfile.TemporaryDirectory() as tmp:
            h = DailyHistory(Path(tmp), lambda: P(), lambda n: False)
            now = datetime(2026, 12, 12, 15, tzinfo=UTC)
            h.refresh(now)
            self.assertEqual(calls[0], ("NDX", "2019-01-02", "2026-12-11"))
            self.assertEqual(h.closes("NDX"), [("2026-12-10", 1.5), ("2026-12-11", 1.6)])
            calls.clear()
            h.refresh(now)
            self.assertEqual(calls, [])                                     # nothing new to fetch
            h.refresh(datetime(2026, 12, 14, 23, tzinfo=UTC))
            self.assertEqual(calls[0], ("NDX", "2026-12-12", "2026-12-14"))
            self.assertEqual(len(h.closes("NDX")), 2)                       # the same days back: nothing added twice

    def test_quiet_hours_fetch_nothing(self):
        class P:
            def history(self, *a):
                raise AssertionError("fetched in quiet hours")
        with tempfile.TemporaryDirectory() as tmp:
            DailyHistory(Path(tmp), lambda: P(), lambda n: True).refresh(datetime(2026, 12, 12, tzinfo=UTC))

    def test_a_failure_is_recorded_not_raised(self):
        class P:
            def history(self, *a):
                raise RuntimeError("no Tradier key")
        with tempfile.TemporaryDirectory() as tmp:
            h = DailyHistory(Path(tmp), lambda: P(), lambda n: False)
            h.refresh(datetime(2026, 12, 12, 15, tzinfo=UTC))
            self.assertIn("no Tradier key", h.error)


class TradierHistory(unittest.TestCase):
    def setUp(self):
        from unittest import mock
        from gexsys.providers import tradier
        from gexsys.providers.base import RateLimiter
        for target, value in ((tradier, ("why_not_here", lambda: None)),):          # other tests may set GitHub's env
            p = mock.patch.object(target, value[0], value[1])
            p.start()
            self.addCleanup(p.stop)
        self.limiter = RateLimiter(10_000)

    def test_parses_a_list_a_single_day_and_null(self):
        from gexsys.providers import tradier

        def opener(body):
            class R:
                status = 200
                headers = {}
                def __enter__(s): return s
                def __exit__(s, *a): return False
                def read(s): return json.dumps(body).encode()
            return lambda req, timeout=30: R()
        p = tradier.TradierProvider(token="x", limiter=self.limiter, opener=opener({"history": {"day": [
            {"date": "2026-12-11", "open": 2, "high": 3, "low": 1, "close": 2.5, "volume": 0},
            {"date": "2026-12-10", "open": 2, "high": 3, "low": 1, "close": None}]}}))
        self.assertEqual(p.history("NDX", "2026-12-10", "2026-12-11"),
                         [{"date": "2026-12-11", "open": 2.0, "high": 3.0, "low": 1.0, "close": 2.5}])
        p = tradier.TradierProvider(token="x", limiter=self.limiter, opener=opener({"history": {"day": {"date": "2026-12-11", "open": 1, "high": 1, "low": 1, "close": 1}}}))
        self.assertEqual(len(p.history("NDX", "a", "b")), 1)
        p = tradier.TradierProvider(token="x", limiter=self.limiter, opener=opener({"history": None}))
        self.assertEqual(p.history("NDX", "a", "b"), [])


class Component(unittest.TestCase):
    def test_merge_keeps_old_bars_and_drops_the_forming_one(self):
        old = [[0, 1, 1, 1, 1, 0]]
        new = [[0, 9, 9, 9, 9, 0], [300, 2, 2, 2, 2, 0], [600, 3, 3, 3, 3, 0]]
        self.assertEqual(merge_bars(old, new, 850), [[0, 1, 1, 1, 1, 0], [300, 2, 2, 2, 2, 0]])
        # Yahoo runs behind the clock: its newest bar may still be forming though its 5 minutes are over
        self.assertEqual(merge_bars([], new, 10_000), [[0, 9, 9, 9, 9, 0], [300, 2, 2, 2, 2, 0]])

    def test_read_sessions_falls_back_to_the_next_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a", Path(tmp) / "b"
            (b / "sessions").mkdir(parents=True)
            (b / "sessions" / "2026-12-11_NQ.json").write_text(json.dumps({"session": "2026-12-11", "plan": {"em": 1}}))
            got, name = read_sessions([a, b], "NQ")
            self.assertEqual((len(got), name), (1, "b"))
            self.assertEqual(read_sessions([a, b], "ES"), ([], None))

    def test_hosted_build_serves_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = QuantComponent(workers=dict, root=Path(tmp), record_dirs=[], tradier=lambda: None, quiet=lambda n: True,
                               local=False)
            self.assertEqual(c._get({"market": ["NQ"]})[1]["why"], "computed on this PC only")
            self.assertEqual(c.build_static(Path(tmp), Path(tmp)), {})
            self.assertEqual(c.sources(), [])

    def test_a_pass_on_fixtures_fills_every_panel_and_health_row(self):
        d = date(2026, 12, 11)
        close = marketcal.rth_close_dt(d)
        start = close - timedelta(hours=3)
        rng = random.Random(3)
        closes, c = [], 20000.0
        for _ in range(40):
            c *= math.exp(rng.gauss(0, 0.001))
            closes.append(c)
        bars = bars_from(int(start.timestamp()) - 300, closes)
        with tempfile.TemporaryDirectory() as tmp:
            rec = Path(tmp) / "rec" / "sessions"
            rec.mkdir(parents=True)
            rec.joinpath("2026-12-11_NQ.json").write_text(json.dumps({"session": "2026-12-11", "plan": {
                "session": "2026-12-11", "asof": start.isoformat(), "ref": 20000.0, "em": 300.0, "net": -1e9}}))

            class W:
                cfg = type("c", (), {"market": "NQ"})()
                result = {"summary": {"ref_price": 20100.0, "asof": close.isoformat()}}
            c = QuantComponent(workers=lambda: {"NQ": W()}, root=Path(tmp), record_dirs=[rec.parent],
                               tradier=lambda: None, quiet=lambda n: True, local=True, fetch=lambda m, tf: bars)
            c.tick(datetime(2026, 12, 12, 15, tzinfo=UTC))
            got = c._get({"market": ["NQ"]})[1]
            self.assertEqual(got["status"], "ok")
            self.assertEqual(got["vol"]["n"], 1)
            self.assertEqual(got["dist"]["status"], "ok")
            self.assertEqual(got["odds"]["status"], "ok")
            self.assertEqual(got["risk"]["status"], "unavailable")                # no daily history in a fixture
            self.assertEqual(got["regime"]["status"], "unavailable")              # too few bars before the session
            self.assertEqual(got["vol"]["garch"]["status"], "unavailable")         # no daily history in a fixture
            self.assertEqual(got["def_sha256"], def_hash())
            self.assertEqual(got["options"]["status"], "unavailable")            # no saved Tradier chain in a fixture
            self.assertEqual(got["options"]["why"], "no saved Tradier NDX option chain on this PC yet")
            self.assertEqual(len(c.sources()), 4)
            json.dumps(got, allow_nan=False)                                        # NaN never reaches the page


D = date(2026, 12, 10)                                   # a Thursday, a full session
OPEN, CLOSE = marketcal.rth_open_dt(D), marketcal.rth_close_dt(D)


def plan_sess(day, ref=20000.0, em=300.0, outcome=None, **lv):
    p = {"session": day, "asof": (datetime.fromisoformat(day + "T06:00:00+00:00")).isoformat(), "ref": ref, "em": em,
         "zg": 20500.0, "cw": 20400.0, "pw": 19700.0, "ag": 20150.0, "regime": "NEGATIVE"}
    p.update(lv)
    return {"session": day, "plan": p, "outcome": outcome}


class Odds(unittest.TestCase):
    def test_touch_formula_against_a_seeded_monte_carlo(self):
        rnd, n, steps, s = random.Random(20261212), 4000, 100, 0.02
        dt = s / math.sqrt(steps)
        for H in (1.012, 0.985):
            b, hit = math.log(H), 0
            for _ in range(n):
                x = 0.0
                for _ in range(steps):
                    x += -dt * dt / 2 + dt * rnd.gauss(0, 1)
                    if (b > 0 and x >= b) or (b < 0 and x <= b):
                        hit += 1
                        break
            # discrete monitoring: compare with the barrier shifted outward by 0.5826 sd per step (Broadie-Glasserman)
            want = odds.touch(1.0, math.exp(b + math.copysign(0.5826 * dt, b)), s)
            se = math.sqrt(want * (1 - want) / n)
            self.assertLess(abs(hit / n - want), 3 * se, H)
            self.assertGreater(odds.touch(1.0, H, s), want)          # continuous monitoring reaches more often

    def test_touch_edges(self):
        self.assertEqual(odds.touch(100, 100, 0.02), 1.0)
        self.assertLess(odds.touch(100, 130, 0.02), 1e-12)
        self.assertIsNone(odds.touch(100, 101, 0.0))
        self.assertIsNone(odds.touch(100, float("nan"), 0.02))
        # the closed form at one point, by hand: b = ln 1.01, m = -0.0002
        b, m, s = math.log(1.01), -0.0002, 0.02
        want = stats.ncdf((m - b) / s) + stats.ncdf((-b - m) / s) / 1.01
        self.assertAlmostEqual(odds.touch(100, 101, s), want, places=15)

    def test_first_hit_is_the_martingale_ratio(self):
        self.assertAlmostEqual(odds.first_hit(100, 90, 140), 0.2)
        self.assertIsNone(odds.first_hit(100, 101, 140))

    def test_record_rates_holds_and_no_look_ahead(self):
        out = {"high": 20450.0, "low": 19900.0, "close": 20420.0}        # reached ZG? no (20500); CW yes, closed beyond
        ss = [plan_sess("2026-12-08", outcome=out), plan_sess("2026-12-09", outcome={"high": 20100.0, "low": 19650.0, "close": 19800.0}),
              plan_sess("2026-12-10", outcome={"high": 21000.0, "low": 19000.0, "close": 20000.0})]
        r = odds.record(ss, "2026-12-10")
        self.assertEqual(r["sessions"], 2)
        cw, pw, ag = r["types"]["CW"], r["types"]["PW"], r["types"]["Ab1"]
        self.assertEqual((cw["n"], cw["touched"], cw["held"], cw["hold_n"]), (2, 1, 0, 1))
        self.assertEqual((pw["n"], pw["touched"], pw["held"], pw["hold_n"]), (2, 1, 1, 1))    # 19650 reached 19700; closed back above: held
        self.assertEqual((ag["touched"], ag["n"]), (1, 2))
        self.assertEqual(cw["ci"], stats.wilson(1, 2))
        mean = (odds.touch(20000, 20400, 0.015) * 2) / 2
        self.assertAlmostEqual(cw["model"], mean, places=12)
        self.assertEqual(r["all"]["n"], 8)                                     # 4 distinct prices x 2 sessions
        dup = [plan_sess("2026-12-08", outcome=out, ag=19700.0)]              # Ab1 on the put wall: pooled once
        self.assertEqual(odds.record(dup, "2026-12-10")["all"]["n"], 3)
        # a later session's grade never changes the record shown for an earlier plan
        ss[2]["outcome"] = {"high": 1.0, "low": 1.0, "close": 1.0}
        self.assertEqual(odds.record(ss, "2026-12-10"), r)

    def test_modes_pre_open_live_stale_and_final(self):
        ss = [plan_sess("2026-12-10")]
        pre = odds.level_odds(ss, OPEN - timedelta(hours=1), None, None)
        self.assertEqual(pre["mode"], "plan")
        self.assertEqual(pre["nearest"], "Ab1")
        self.assertAlmostEqual(next(x for x in pre["levels"] if x["key"] == "CW")["p"], odds.touch(20000, 20400, 0.015), places=15)
        self.assertAlmostEqual(pre["first_hit"]["p_upper"], (20000 - 19700) / (20150 - 19700))
        mid = OPEN + (CLOSE - OPEN) * 0.75
        now = {"price": 20100.0, "asof": (mid - timedelta(minutes=1)).isoformat()}
        live = odds.level_odds(ss, mid, now, {"session": "2026-12-10", "low": 19990.0, "high": 20160.0, "since": OPEN.isoformat()})
        self.assertEqual(live["mode"], "live")
        self.assertAlmostEqual(live["left"], 0.25)
        self.assertAlmostEqual(live["s"], 0.015 * 0.5)
        ab = next(x for x in live["levels"] if x["key"] == "Ab1")
        self.assertTrue(ab["touched"])
        self.assertIsNone(ab["p"])
        self.assertEqual(live["nearest"], "CW")
        stale = odds.level_odds(ss, mid, {"price": 20100.0, "asof": (mid - timedelta(hours=1)).isoformat()}, None)
        self.assertEqual((stale["mode"], stale["price"]), ("plan", 20000.0))
        self.assertIn("15 minutes", stale["note"])
        ss[0]["outcome"] = {"high": 20420.0, "low": 19950.0, "close": 20300.0}
        fin = odds.level_odds(ss, CLOSE + timedelta(hours=2), None, None)
        self.assertEqual(fin["mode"], "final")
        self.assertEqual({x["key"]: x["touched"] for x in fin["levels"]}, {"ZG": False, "CW": True, "PW": False, "Ab1": True})
        json.dumps(fin, allow_nan=False)

    def test_a_price_time_that_is_not_a_time_is_stale_not_an_error(self):
        mid = OPEN + timedelta(hours=2)
        got = odds.level_odds([plan_sess("2026-12-10")], mid, {"price": 20100.0, "asof": "soon"}, None)
        self.assertEqual(got["mode"], "plan")

    def test_no_plan_is_unavailable(self):
        self.assertEqual(odds.level_odds([], OPEN, None, None)["status"], "unavailable")

    def test_the_component_samples_the_index_range_in_cash_hours_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = QuantComponent(workers=dict, root=Path(tmp), record_dirs=[], tradier=lambda: None, quiet=lambda n: True,
                               local=True, fetch=lambda m, tf: [])
            mid = OPEN + timedelta(hours=1)
            self.assertIsNone(c.seen("NQ", {"price": 1.0, "asof": (OPEN - timedelta(hours=2)).isoformat()}, OPEN - timedelta(hours=1)))
            for px, k in ((100.0, 0), (104.0, 1), (98.0, 2)):
                at = mid + timedelta(minutes=k)
                got = c.seen("NQ", {"price": px, "asof": at.isoformat()}, at)
            self.assertEqual((got["low"], got["high"], got["n"], got["since"]), (98.0, 104.0, 3, mid.isoformat()))
            again = QuantComponent(workers=dict, root=Path(tmp), record_dirs=[], tradier=lambda: None, quiet=lambda n: True,
                                   local=True, fetch=lambda m, tf: [])
            self.assertEqual(again.seen("NQ", None, mid)["high"], 104.0)                   # kept across a restart
            nxt = marketcal.rth_open_dt(date(2026, 12, 11)) + timedelta(minutes=5)
            self.assertEqual(again.seen("NQ", {"price": 200.0, "asof": nxt.isoformat()}, nxt)["low"], 200.0)   # a new day


EDGE = json.loads((ROOT / "studies" / "quant" / "v3.json").read_text(encoding="utf-8"))["edge"]


class Edge(unittest.TestCase):
    def test_inverse_normal_sidak_and_power(self):
        for p in (0.5, 0.8, 0.975, 0.999, 1e-6):
            self.assertAlmostEqual(stats.ncdf(edge.ninv(p)), p, delta=1e-12)
        self.assertAlmostEqual(edge.ninv(0.975), 1.959963984540054, places=10)
        self.assertAlmostEqual(edge.sidak_alpha(1), 0.05, places=15)
        self.assertAlmostEqual(1 - (1 - edge.sidak_alpha(9)) ** 9, 0.05, places=15)
        # by hand: [(1.95996 * 0.5 + 0.84162 * sqrt(0.24)) / 0.1]^2 = 193.8 -> 194
        self.assertEqual(edge.power_n(0.5, 0.6), 194)
        # at the verdict's own level with 9 tries (Sidak z = 2.7655): 323
        self.assertAlmostEqual(edge.ninv(1 - edge.sidak_alpha(9) / 2), 2.7655295843397534, places=9)
        self.assertEqual(edge.power_n(0.5, 0.6, edge.sidak_alpha(9)), 323)
        self.assertIsNone(edge.power_n(0.5, 0.5))

    def test_verdicts(self):
        self.assertEqual(edge.verdict(5, 10, 0.5, 30, 9)["verdict"], "too few (10)")
        hit = edge.verdict(80, 100, 0.5, 30, 9)
        self.assertEqual((hit["verdict"], hit["direction"]), ("edge", "above"))
        self.assertGreater(hit["z_sidak"], 1.96)                                    # wider than 95% with 9 tries
        self.assertEqual(hit["ci_sidak"], stats.wilson(80, 100, hit["z_sidak"]))
        self.assertEqual(edge.verdict(20, 100, 0.5, 30, 9)["direction"], "below")
        self.assertEqual(edge.verdict(58, 100, 0.5, 30, 9)["verdict"], "no edge found")
        self.assertAlmostEqual(edge.verdict(58, 100, 0.5, 30, 9)["luck"], 1 - 0.95 ** 9)

    def test_bias_row_counts_only_graded_calls(self):
        ss = [{"plan": {"session": f"2026-12-0{i}"}, "outcome": {"bias_hit": h}} for i, h in
              ((1, True), (2, None), (3, False), (4, True))]
        r = edge.bias_row(ss, EDGE["bias"], 9)
        self.assertEqual((r["k"], r["n"], r["first"], r["last"], r["needed"]), (2, 3, "2026-12-01", "2026-12-04", 323))

    def test_wall_rows_from_the_saved_studies(self):
        self.assertEqual(edge.wall_rows(None, "NQ")[0]["status"], "unavailable")
        st = {"markets": {"NQ": {"verdict": {"edge": ["level CW: more rejections than random levels"]}, "data_through": "2026-12-11",
                                 "needs": [{"study": "level_reaction", "have": 15, "need": 100, "paused_since": "2026-11-20"}],
                                 "level_reaction": [{"type": "CW", "touches": 40, "reject": 0.7, "baseline": 0.5, "difference": 0.2,
                                                     "interval": [0.05, 0.35], "p_value": 0.01, "sessions_needed_80pct": 30},
                                                    {"type": "PW", "touches": 3, "small": True}]}}}
        cw, pw = edge.wall_rows(st, "NQ")
        self.assertEqual((cw["verdict"], cw["n"], cw["have_sessions"], cw["need_sessions"], cw["paused_since"]),
                         ("edge", 40, 15, 100, "2026-11-20"))
        self.assertEqual(pw["verdict"], "too few (3)")

    def test_signals_and_the_definition(self):
        out = edge.system_signals("NQ", [], None, {("NQ", "tradier"): ["2026-12-10"] * 40}, {}, EDGE, 9)
        rows = {r["key"]: r for r in out["rows"]}
        self.assertEqual(rows["band_width"]["verdict"], "ready to grade: not graded yet")
        self.assertEqual(rows["pin"]["verdict"], "too few (0)")
        for k, f in (("band_width", "band_width"), ("pin", "pin_forecast")):           # the minimum is the study's own
            own = json.loads((ROOT / "studies" / f / "v1.json").read_text(encoding="utf-8"))["statistics"]["min_n"]
            self.assertEqual(EDGE[k]["min_n"], own)
        tries = json.loads((ROOT / "studies" / "rules" / "tries.json").read_text(encoding="utf-8"))["tries"]
        self.assertIn(("bias_direction", 1), [(x["rule"], x["version"]) for x in tries])

    def test_the_component_reads_the_saved_studies_and_counts_in_a_thread(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "studies.json").write_text(json.dumps({"unavailable": "test"}))
            c = QuantComponent(workers=dict, root=Path(tmp), record_dirs=[], tradier=lambda: None, quiet=lambda n: True,
                               local=True, fetch=lambda m, tf: [], state=Path(tmp))
            first = c.edge_lab("NQ", [])
            self.assertEqual(first["status"], "ok")
            c.recount()                                                     # what the thread runs
            rows = {r["key"]: r for r in c.edge_lab("NQ", [])["rows"]}
            self.assertEqual(rows["pin"]["verdict"], "too few (0)")
            self.assertIsNotNone(rows["pin"]["counted_at"])
            self.assertEqual(rows["cw"]["why"], "test")
            st = {r["key"]: r for r in c.edge_lab("NQ", [])["strategies"]}
            self.assertEqual(st["opening_range"]["why"], "test")       # the saved studies' own reason
            self.assertEqual(st["ndx_spx_pair"]["status"], "unavailable")


class Page(unittest.TestCase):
    HTML = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")

    def test_the_tab_its_view_and_its_sizes(self):
        self.assertIn('data-p="quant"', self.HTML)
        self.assertIn('<div id="quantView" hidden>', self.HTML)
        self.assertIn('"quant", "Quant", "QNT"', self.JS)
        self.assertRegex(self.JS, r"quantView:\[\d+,\d+,\d+,\d+,\d+,\d+,\d+,\d+,\d+\]")   # nine cards: the flow card (12 Dec)

    def test_the_hosted_site_says_local_only(self):
        self.assertIn('if(STATIC || !API.quant){ quant = {status: "unavailable", why: "computed on this PC only"}', self.JS)

    def test_the_definition_is_versioned(self):
        d = json.loads((ROOT / "studies" / "quant" / "v1.json").read_text(encoding="utf-8"))
        self.assertEqual(d["version"], 1)
        self.assertEqual(d["vol"]["garch"]["sessions"], desk.GARCH_N)
        self.assertEqual(d["vol"]["min_cover"], desk.MIN_COVER)
        v2 = json.loads((ROOT / "studies" / "quant" / "v2.json").read_text(encoding="utf-8"))
        self.assertEqual(v2["version"], 2)
        self.assertEqual({k: v2[k] for k in ("vol", "dist")}, {k: d[k] for k in ("vol", "dist")})     # v2 only adds
        self.assertIn("odds", v2)
        from gexpro import quant
        self.assertEqual((quant.DEF_PATH.name, quant.VERSION), ("v7.json", "quant-v7"))


if __name__ == "__main__":
    unittest.main()
