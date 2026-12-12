"""The Quant tab's Regime panel (PR 5): the 2-state HMM by hand, its fit on simulated data, filtering only (no look-ahead),
the Bayes switch chance, and which session a bar belongs to."""
import math
import random
import unittest
from datetime import datetime

from gexsys import marketcal
from gexsys.quant import regime

P = {"pi0": [0.7, 0.3], "A": [[0.95, 0.05], [0.10, 0.90]], "mu": [0.0, 0.0], "sd": [0.001, 0.003]}


def simulate(n, seed, p=P):
    rnd = random.Random(seed)
    s, out = 0, []
    for _ in range(n):
        s = 0 if rnd.random() < p["A"][s][0] else 1
        out.append(rnd.gauss(p["mu"][s], p["sd"][s]))
    return out


def et(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=marketcal.NY).timestamp()


def bars_from(returns, start_ts, price=20000.0):
    """5-minute bars [open time, o, h, l, c] whose closes follow the returns, one bar apart."""
    out, c = [], price
    out.append([start_ts - 300, c, c, c, c])
    for i, r in enumerate(returns):
        c *= math.exp(r)
        out.append([start_ts + i * 300, c, c, c, c])
    return out


class Regime(unittest.TestCase):
    def test_lse_and_a_pow(self):
        self.assertAlmostEqual(regime.lse(math.log(2), math.log(3)), math.log(5), places=15)
        self.assertEqual(regime.lse(-math.inf, -math.inf), -math.inf)
        A = P["A"]
        M = [[1.0, 0.0], [0.0, 1.0]]
        for _ in range(7):
            M = [[sum(M[i][k] * A[k][j] for k in range(2)) for j in range(2)] for i in range(2)]
        K = regime.a_pow(A, 7)
        for i in range(2):
            for j in range(2):
                self.assertAlmostEqual(K[i][j], M[i][j], places=14)
        self.assertEqual(regime.stationary(A), (2 / 3, 1 / 3))

    def test_filter_by_hand(self):
        obs = [(1, 0.002, 1, 100.0), (2, -0.0005, 1, 100.0)]
        f = regime.filtered(obs, P)
        n = lambda x, s: math.exp(-0.5 * (x / s) ** 2) / (s * math.sqrt(2 * math.pi))
        a0 = [0.7 * n(0.002, 0.001), 0.3 * n(0.002, 0.003)]
        p1 = a0[1] / sum(a0)
        self.assertAlmostEqual(f[0][1], p1, places=12)
        q = [1 - p1, p1]
        pred = [q[0] * 0.95 + q[1] * 0.10, q[0] * 0.05 + q[1] * 0.90]
        j = [pred[0] * n(-0.0005, 0.001), pred[1] * n(-0.0005, 0.003)]
        self.assertAlmostEqual(f[1][1], j[1] / sum(j), places=12)
        # the Bayes switch: prior P(calm_{t-1}) a01; posterior P(calm_{t-1}, stormy_t | up to t)
        self.assertAlmostEqual(f[1][3], q[0] * 0.05, places=15)
        self.assertAlmostEqual(f[1][2], q[0] * 0.05 * n(-0.0005, 0.003) / sum(j), places=12)
        self.assertIsNone(f[0][2])                    # the first step has no step before it

    def test_gap_uses_a_power(self):
        obs = [(1, 0.002, 1, 1.0), (2, 0.0, 300, 1.0)]
        f = regime.filtered(obs, P)
        q = [1 - f[0][1], f[0][1]]
        M = regime.a_pow(P["A"], 300)                # capped at 288 steps
        self.assertEqual(M, regime.a_pow(P["A"], 288))
        pred = [q[0] * M[0][0] + q[1] * M[1][0], q[0] * M[0][1] + q[1] * M[1][1]]
        n = lambda x, s: math.exp(-0.5 * (x / s) ** 2) / s
        j = [pred[0] * n(0.0, 0.001), pred[1] * n(0.0, 0.003)]
        self.assertAlmostEqual(f[1][1], j[1] / sum(j), places=12)
        self.assertIsNone(f[1][2])                    # no switch chance across a gap

    def test_loglik_matches_forward_backward(self):
        x = simulate(300, 2)
        lp0 = [math.log(a) for a in P["pi0"]]
        lA = [[math.log(a) for a in r] for r in P["A"]]
        ll, gam, _ = regime._fb(x, lp0, lA, P["mu"], P["sd"])
        self.assertAlmostEqual(regime.loglik([x], P), ll, places=8)
        for g in gam:
            self.assertAlmostEqual(sum(g), 1.0, places=9)

    def test_fit_recovers_simulated_parameters(self):
        segs = [simulate(1500, s) for s in (11, 12)]
        f = regime.fit(segs)
        self.assertEqual(f["status"], "ok")
        self.assertTrue(f["converged"])
        self.assertLess(f["sd"][0], f["sd"][1])       # ordered by variance
        self.assertAlmostEqual(f["sd"][0], 0.001, delta=0.0001)
        self.assertAlmostEqual(f["sd"][1], 0.003, delta=0.0003)
        self.assertAlmostEqual(f["A"][0][1], 0.05, delta=0.02)
        self.assertAlmostEqual(f["A"][1][0], 0.10, delta=0.04)
        self.assertGreaterEqual(f["ll"], regime.loglik(segs, {**P, "pi0": f["pi0"]}) - 5)   # near the truth's or above
        self.assertEqual(regime.fit([simulate(100, 1)])["status"], "unavailable")
        self.assertEqual(regime.fit([[0.0] * 600])["why"], "no movement")

    def test_filtering_never_looks_ahead(self):
        x = simulate(400, 5)
        obs = [(i, r, 1, 100.0) for i, r in enumerate(x)]
        a = regime.filtered(obs, P)
        rnd = random.Random(9)
        noisy = obs[:200] + [(i, rnd.gauss(0, 0.01), 1, 100.0) for i in range(200, 400)]
        b = regime.filtered(noisy, P)
        for i in range(200):
            self.assertEqual(a[i], b[i])

    def test_session_of(self):
        self.assertEqual(regime.session_of(et(2026, 12, 9, 10, 0)), datetime(2026, 12, 9).date())
        self.assertEqual(regime.session_of(et(2026, 12, 8, 19, 0)), datetime(2026, 12, 9).date())   # the evening
        self.assertEqual(regime.session_of(et(2026, 12, 6, 19, 0)), datetime(2026, 12, 7).date())   # Sunday night
        self.assertIsNone(regime.session_of(et(2026, 12, 11, 17, 30)))                               # the halt

    def test_panel_fits_only_earlier_sessions(self):
        rets = simulate(5 * 276 - 6, 21)
        start = et(2026, 12, 6, 18, 5)                 # Sunday's reopen: Mon 7 Dec .. Fri 11 Dec, 23 hours a day
        bars, c, i, t = [], 20000.0, 0, start
        bars.append([t - 600, c, c, c, c])
        while i < len(rets):
            if regime.session_of(t + 300):
                c *= math.exp(rets[i])
                i += 1
                bars.append([t, c, c, c, c])
            t += 300
        out = regime.regime(bars)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["session"], "2026-12-11")
        self.assertEqual(out["train"]["sessions"], 4)
        self.assertEqual(out["train"]["partial"], [])                 # four full sessions
        self.assertTrue(out["roll_week"])
        shown_start = marketcal.globex_day(datetime(2026, 12, 11).date())[0].timestamp()
        self.assertTrue(all(r[0] > shown_start for r in out["ribbon"]))
        # change the shown session's bars: the fit (made from earlier sessions) is unchanged
        cut = next(k for k, b in enumerate(bars) if b[0] + 300 > shown_start)
        tweaked = bars[:cut] + [[b[0], b[1] * 1.01, b[2], b[3], b[4] * (1.002 if k % 2 else 0.998)]
                                for k, b in enumerate(bars[cut:])]
        out2 = regime.regime(tweaked)
        self.assertEqual(out2["params"], out["params"])
        self.assertEqual(out2["train"], out["train"])
        self.assertEqual(regime.regime([])["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
