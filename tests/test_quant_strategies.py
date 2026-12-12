"""The Edge lab's hypothetical strategies (PR 6): each rule by hand, the statistics by hand, the pair test, the rows the
Quant tab shows, and the trial registry. Every trade here is hypothetical."""
import json
import math
import random
import unittest
from pathlib import Path

from gexsys.quant import edge, stats, strategies as S

ROOT = Path(__file__).resolve().parent.parent
DEFS = {n: json.loads((ROOT / "studies" / "rules" / f"{n}_v1.json").read_text(encoding="utf-8"))
        for n in ("gamma_reversion", "opening_range", "variance_premium", "opex_pin", "ndx_spx_pair")}


def flat_session(price=100.0, n=390, day="2026-12-09", market="ES", **kw):
    bars = [[m, price, price, price, price] for m in range(n)]
    return dict({"session": day, "market": market, "regime": "POSITIVE", "ratio": 1.0, "em": 20.0,
                 "plan": {"ref": price, "em": 20.0}, "levels": {}, "ohlc": bars, "roll_week": False}, **kw)


class Rules(unittest.TestCase):
    def test_walk_stop_first_and_slippage(self):
        s = flat_session()
        s["ohlc"][41] = [41, 100.0, 103.0, 97.0, 100.0]          # stop and target in one bar: the stop
        t = S._walk(s, 40, 1, 98.0, 102.0, None)
        self.assertEqual((t["why"], t["exit_min"]), ("stop", 41))
        self.assertEqual(t["entry"], 100.25)                      # 1 tick against us
        self.assertEqual(t["exit"], 98.0 - 0.25)
        self.assertAlmostEqual(t["usd"], (97.75 - 100.25) * 50 - 4.0)
        s["ohlc"][41] = [41, 97.0, 97.5, 96.0, 97.0]              # a gap through the stop: the worse open
        self.assertEqual(S._walk(s, 40, 1, 98.0, 102.0, None)["exit"], 97.0 - 0.25)
        t = S._walk(flat_session(), 40, -1, None, None, 60)       # the time exit at the first bar 60 minutes on
        self.assertEqual((t["why"], t["exit_min"]), ("time", 100))
        t = S._walk(flat_session(), 40, 1, None, None, None)
        self.assertEqual((t["why"], t["exit_min"]), ("close", 389))

    def test_gamma_reversion_by_hand(self):
        s = flat_session()
        sig = 20.0 * math.sqrt(31 / 390)                          # the first eligible bar, minute 30, closes at 31 min
        s["ohlc"][30] = [30, 100.0, 100.0 + sig + 1, 100.0, 100.0 + sig + 1]
        t = S.gamma_reversion(s)
        acc = sum((100 + 100 + 100) / 3 for _ in range(30)) + (100.0 + sig + 1 + 100.0 + 100.0 + sig + 1) / 3
        anchor = acc / 31
        self.assertEqual((t["trigger_min"], t["side"]), (30, "short"))
        self.assertAlmostEqual(t["anchor"], anchor, places=12)
        self.assertAlmostEqual(t["sigma"], sig, places=12)
        self.assertEqual(t["why"], "target")                      # the next bar's low (100) reaches the anchor
        self.assertEqual(t["exit"], anchor + 0.25)
        self.assertIsNone(S.gamma_reversion(flat_session()))     # never stretched: no trade
        late = flat_session()
        late["ohlc"][340] = [340, 100.0, 200.0, 100.0, 200.0]     # after 60 minutes before the close: no trade
        self.assertIsNone(S.gamma_reversion(late))

    def test_opening_range_by_hand(self):
        s = flat_session()
        s["ohlc"][5] = [5, 100.0, 110.0, 99.0, 100.0]             # range 11 >= 0.5 x 20; the stop (99) is never hit
        s["ohlc"][29] = [29, 100.0, 100.0, 100.0, 101.0]          # up from the first open: long
        t = S.opening_range(s)
        self.assertEqual((t["side"], t["entry_min"], t["why"]), ("long", 30, "close"))
        self.assertAlmostEqual(t["range"], 11.0)
        self.assertAlmostEqual(t["pts"], (100.0 - 0.25) - (100.0 + 0.25))
        s["ohlc"][5] = [5, 100.0, 108.0, 99.0, 100.0]             # range 9 < 10: no trade
        self.assertIsNone(S.opening_range(s))

    def test_opex_pin_by_hand(self):
        s = flat_session(levels={"Ab1": 105.0}, day="2026-12-18")  # a third Friday
        s["ohlc"][-1] = [389, 100.0, 104.0, 100.0, 104.0]
        t = S.opex_pin(s)
        self.assertEqual((t["side"], t["entry_min"], t["monthly"]), ("long", 330, True))
        self.assertAlmostEqual(t["usd"], ((104.0 - 0.25) - 100.25) * 50 - 4.0)
        self.assertIsNone(S.opex_pin(flat_session(levels={"Ab1": 100.75})))   # within 4 ticks
        early = flat_session(levels={"Ab1": 90.0}, day="2026-11-27", n=210)   # the day after Thanksgiving: 13:00 close
        self.assertEqual(S.opex_pin(early)["entry_min"], 150)
        gap = flat_session(levels={"Ab1": 105.0}, day="2026-12-18")
        gap["ohlc"] = [b for b in gap["ohlc"] if not 324 <= b[0] <= 332]    # 30 Oct's backfill: 14:53-15:03 missing
        self.assertIsNone(S.opex_pin(gap))                                  # never the next bar after the gap

    def test_sessions_with_bar_gaps_are_left_out(self):
        self.assertIsNone(S.bar_gap(flat_session()))
        s = flat_session(day="2026-12-18")
        s["ohlc"] = [b for b in s["ohlc"] if not 324 <= b[0] <= 332]
        self.assertEqual(S.bar_gap(s), "no bars for minutes 324-332")
        s5 = flat_session()
        s5["ohlc"] = [b for b in s5["ohlc"] if not 100 <= b[0] <= 104]      # 5 missing minutes: kept
        self.assertIsNone(S.bar_gap(s5))
        self.assertEqual(S.bar_gap(flat_session(n=380)), "bars from minute 0 to 379 of 390")
        s["levels"] = {"Ab1": 105.0}
        ok = flat_session(levels={"Ab1": 105.0}, day="2026-12-11")
        out = S.run([s, ok], DEFS, 14)["ES"]
        self.assertEqual((out["sessions"], out["skipped"]), (1, [{"session": "2026-12-18", "why": "no bars for minutes 324-332"}]))
        self.assertEqual(out["rows"]["opex_pin"]["n"], 1)

    def test_variance_premium_by_hand(self):
        prev = flat_session(day="2026-12-08")
        for m in range(4, 390, 5):
            prev["ohlc"][m] = [m, 100.0, 100.0, 100.0, 100.0 * (1.001 if (m // 5) % 2 else 1.0)]
        rv = S.realized_points(prev)
        cl = [b[4] for b in prev["ohlc"] if b[0] % 5 == 4]
        r = [math.log(b / a) for a, b in zip(cl, cl[1:])]
        self.assertAlmostEqual(rv, 100.0 * math.sqrt(sum(x * x for x in r)), places=12)
        s = flat_session(em=2 * rv)
        s["ohlc"][-1] = [389, 100.0, 100.0, 100.0, 100.0 + 0.5 * 20.0]   # |move| 10 < 0.6745 x 20: a range day
        c = S.variance_premium(s, prev)
        self.assertTrue(c["hit"])
        self.assertAlmostEqual(c["ratio"], 2.0)
        self.assertIsNone(S.variance_premium(flat_session(em=rv), prev))   # ratio 1 < 1.25: no call
        self.assertIsNone(S.variance_premium(s, None))

    def test_signals_never_look_ahead(self):
        rnd = random.Random(4)
        s = flat_session()
        p = 100.0
        for m in range(390):
            p += rnd.gauss(0, 0.6)
            s["ohlc"][m] = [m, p, p + 0.3, p - 0.3, p]
        for f in (S.gamma_reversion, S.opening_range):
            t = f(s)
            if not t:
                continue
            noisy = dict(s, ohlc=[b if b[0] <= t["entry_min"] else [b[0], b[1] + 50, b[2] + 50, b[3] + 50, b[4] + 50]
                                  for b in s["ohlc"]])
            u = f(noisy)
            self.assertEqual((u["entry_min"], u["side"], u["entry"]), (t["entry_min"], t["side"], t["entry"]))


class Statistics(unittest.TestCase):
    def test_newey_west_by_hand(self):
        x = [1.0, -2.0, 3.0, 0.5, -1.0, 2.0, 0.0, 1.5]
        n, m = len(x), sum(x) / len(x)
        d = [v - m for v in x]
        lag = int(math.floor(4 * (n / 100) ** (2 / 9)))
        s = sum(v * v for v in d) / n + sum(2 * (1 - L / (lag + 1)) * sum(d[t] * d[t - L] for t in range(L, n)) / n
                                            for L in range(1, lag + 1))
        self.assertEqual(lag, 2)
        self.assertAlmostEqual(S.nw_var_mean(x), s / n, places=15)
        self.assertIsNone(S.nw_var_mean([1.0]))

    def test_score_and_verdict(self):
        trades = [{"session": f"2026-11-{i % 28 + 1:02d}", "usd": u, "pts": u / 50, "roll_week": False}
                  for i, u in enumerate([100, -50, 80, -40, 120, -60, 90, 30, -20, 70] * 4)]
        r = S.score(trades, DEFS["opening_range"], 14)
        usd = [t["usd"] for t in trades]
        m = sum(usd) / 40
        sd = math.sqrt(sum((v - m) ** 2 for v in usd) / 39)
        self.assertEqual((r["n"], r["k"]), (40, 24))
        self.assertAlmostEqual(r["sharpe"], m / sd, places=12)
        self.assertAlmostEqual(r["t_stat"], m / math.sqrt(S.nw_var_mean(usd)), places=12)
        self.assertEqual(r["needed"], edge.power_n(0.5, 0.6, edge.sidak_alpha(14)))
        lo = stats.wilson(24, 40)[0]
        b = (sum(v for v in usd if v > 0) / 24) / (sum(-v for v in usd if v <= 0) / 16)
        self.assertAlmostEqual(r["half_kelly"], max(0, (lo - (1 - lo) / b) / 2), places=12)
        self.assertEqual(r["max_drawdown_usd"], S.max_drawdown(usd))
        S.verdict(r, False)
        z = edge.ninv(1 - edge.sidak_alpha(14) / 2)
        self.assertEqual(r["verdict"], "edge" if stats.wilson(24, 40, z)[0] > 0.5 else "no edge found")
        self.assertEqual(r["verdict"], "no edge found")          # 60% of 40 does not clear 50% at the Sidak level
        few = S.score(trades[:10], DEFS["opening_range"], 14)
        S.verdict(few, True)
        self.assertEqual(few["verdict"], "too few (10)")

    def test_deflated_sharpe_by_hand(self):
        rows = [{"n": 50, "sharpe": 0.3, "skew": -0.2, "kurt_raw": 4.0}, {"n": 40, "sharpe": 0.1, "skew": 0.1, "kurt_raw": 3.0},
                {"n": 5, "sharpe": None}]
        S.deflate(rows, 14)
        sd = math.sqrt(((0.3 - 0.2) ** 2 + (0.1 - 0.2) ** 2) / 1)
        z = lambda p: edge.ninv(p)
        sr0 = sd * ((1 - S.EULER) * z(1 - 1 / 14) + S.EULER * z(1 - 1 / (14 * math.e)))
        self.assertAlmostEqual(rows[0]["sr0"], sr0, places=9)
        dsr = stats.ncdf((0.3 - sr0) * math.sqrt(49) / math.sqrt(1 + 0.2 * 0.3 + 3 / 4 * 0.09))
        self.assertAlmostEqual(rows[0]["dsr"], dsr, places=9)
        one = [{"n": 50, "sharpe": 0.3, "skew": 0.0, "kurt_raw": 3.0}]
        S.deflate(one, 14)
        self.assertIn("at least 2", one[0]["dsr_why"])


class Pair(unittest.TestCase):
    def series(self, coint, seed):
        rnd = random.Random(seed)
        x, e, out_a, out_b = 8.0, 0.0, [], []
        for i in range(504):
            x += rnd.gauss(0, 0.01)
            e = (0.8 * e if coint else e) + rnd.gauss(0, 0.01)
            d = f"d{i:04d}"
            out_b.append((d, math.exp(x)))
            out_a.append((d, math.exp(1.3 * x + e - 1.0)))
        return out_a, out_b

    def test_engle_granger(self):
        r = S.engle_granger(*self.series(True, 1))
        self.assertTrue(r["cointegrated"])
        self.assertAlmostEqual(r["beta"], 1.3, delta=0.05)
        self.assertAlmostEqual(r["cv"], -3.33613 - 6.1101 / r["T"] - 6.823 / r["T"] ** 2, places=12)
        self.assertAlmostEqual(r["half_life"], -math.log(2) / math.log(1 + r["lambda"]), places=12)
        self.assertAlmostEqual(r["half_life"], -math.log(2) / math.log(0.8), delta=1.5)
        self.assertFalse(S.engle_granger(*self.series(False, 3))["cointegrated"])
        # its size: random walks, which are not cointegrated, are called cointegrated about 5% of the time
        rate = sum(S.engle_granger(*self.series(False, s))["cointegrated"] for s in range(200)) / 200
        self.assertTrue(0.01 <= rate <= 0.08, rate)
        self.assertEqual(S.engle_granger([("a", 1.0)], [("a", 1.0)])["status"], "unavailable")

    def test_ols_by_hand(self):
        y, x = [1.0, 3.0, 2.0, 5.0], [0.0, 1.0, 2.0, 3.0]
        b, res, se = S.ols(y, [[1.0] * 4, x])
        mx, my = 1.5, 2.75
        slope = sum((a - mx) * (c - my) for a, c in zip(x, y)) / sum((a - mx) ** 2 for a in x)
        self.assertAlmostEqual(b[1], slope, places=12)
        self.assertAlmostEqual(b[0], my - slope * mx, places=12)


class Rows(unittest.TestCase):
    def test_strategy_rows(self):
        studies = {"computed_at": "2026-12-12T00:00:00+00:00", "markets": {"NQ": {
            "verdict": {"edge": []}, "rules": {"status": "not enough data", "oos_trades": 2, "data_through": "2026-11-20"},
            "strategies": {"sessions": 23, "data_through": "2026-11-20", "rows": {
                "opening_range": {"n": 11, "k": 4, "verdict": "too few (11)", "status": "few", "kind": "trade", "min_n": 30}}}}}}
        rows = {r["key"]: r for r in edge.strategy_rows(studies, "NQ", {"status": "ok", "t": -2.9, "cv": -3.35,
                "half_life": 20.0, "lambda": -0.03, "beta": 1.3, "n": 504, "first": "a", "last": "b",
                "verdict": "no edge found: no cointegration"})}
        self.assertEqual(rows["opening_range"]["verdict"], "too few (11)")
        self.assertEqual(rows["gamma_reversion"]["status"], "unavailable")
        self.assertEqual(rows["fade_first_touch"]["verdict"], "too few (2)")
        self.assertEqual(rows["ndx_spx_pair"]["verdict"], "no edge found: no cointegration")
        none = {r["key"]: r for r in edge.strategy_rows(None, "ES", None)}
        self.assertEqual(none["ndx_spx_pair"]["why"], "no daily history yet")
        self.assertEqual(len(none), 6)

    def test_registry(self):
        log = json.loads((ROOT / "studies" / "rules" / "tries.json").read_text(encoding="utf-8"))["tries"]
        got = {(x["rule"], x["version"]): x["grid_points"] for x in log}
        for n, d in DEFS.items():
            self.assertEqual(got.get((n, 1)), 1, n)               # one try each: no grid
            self.assertEqual((d["rule"], d["version"]), (n, 1))
        self.assertEqual(sum(got.values()), 14)
        from gexpro import studies                                # the runner's cache key reads these files
        for f in [*studies.STRAT_DEFS.values(), *studies.STRAT_CODE]:
            self.assertTrue(f.exists(), f)
        self.assertEqual(set(studies.STRATEGIES), set(edge.STRATEGY_NAMES))


if __name__ == "__main__":
    unittest.main()
