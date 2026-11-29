"""Tests that tools/stress/mutants.py asked for in gexsys/pricing.py and gexsys/smile.py (seed 20261129, 40 per file):
each one fails on a mutant that the earlier tests let through. Exact values are by hand in the comments; tolerances
were fixed before the first run. The survivors judged equivalent are listed in JOURNAL.md (2026-11-29)."""
import math
import unittest
from datetime import timedelta

from gexsys import pricing as p, smile as S

from tests.test_smile import CLOSE, EXP, OPEN, Q, R, market


class Pricing(unittest.TestCase):
    def test_at_expiry_the_price_is_intrinsic(self):        # pricing:47 (t <= 0, not t < 0: t = 0 divides by 0)
        self.assertEqual(p.bsm_price(105, 100, 0.0, 0.04, 0.01, 0.2, True), 5.0)
        self.assertEqual(p.bsm_price(95, 100, 0.0, 0.04, 0.01, 0.2, False), 5.0)
        self.assertEqual(p.bsm_price(95, 100, 0.0, 0.04, 0.01, 0.2, True), 0.0)
        self.assertEqual(p.bsm_price(100, 100, 0.0, 0.04, 0.01, 0.2, True), 0.0)   # not a minute's time value

    def test_put_charm_with_a_dividend(self):               # pricing:82 (the -q e^{-qt} N(-d1) term)
        s, k, t, r, q, v = 100, 105, 1.0, 0.03, 0.08, 0.25
        h = 1e-5
        fd = -(p.bsm_delta(s, k, t + h, r, q, v, False) - p.bsm_delta(s, k, t - h, r, q, v, False)) / (2 * h)
        self.assertAlmostEqual(p.bsm_charm(s, k, t, r, q, v, False), fd, delta=1e-6)

    def test_call_charm_with_a_dividend(self):              # pricing:82 (the q e^{-qt} N(d1) term; t != 1)
        s, k, t, r, q, v = 100, 95, 0.5, 0.03, 0.08, 0.25
        h = 1e-5
        fd = -(p.bsm_delta(s, k, t + h, r, q, v, True) - p.bsm_delta(s, k, t - h, r, q, v, True)) / (2 * h)
        self.assertAlmostEqual(p.bsm_charm(s, k, t, r, q, v, True), fd, delta=1e-6)

    def test_one_step_tree_by_hand(self):                    # pricing:114 (the last step's payoff, both sides)
        # u = e^0.2, d = 1/u, p = (e^0.05 - d) / (u - d); out of the money at the root, so no exercise there:
        # call K=105: e^-0.05 p (100u - 105); put K=95: e^-0.05 (1 - p) (95 - 100d)
        u = math.exp(0.2)
        d = 1 / u
        q_ = (math.exp(0.05) - d) / (u - d)
        call = math.exp(-0.05) * q_ * (100 * u - 105)
        put = math.exp(-0.05) * (1 - q_) * (95 - 100 * d)
        self.assertAlmostEqual(call, 9.416, delta=0.001)       # p = 0.5775, 0.9512 x 0.5775 x 17.140
        self.assertAlmostEqual(put, 5.276, delta=0.001)        # 0.9512 x 0.4225 x 13.127
        self.assertAlmostEqual(p.crr_american(100, 105, 1.0, 0.05, 0.0, 0.2, True, steps=1), call, places=12)
        self.assertAlmostEqual(p.crr_american(100, 95, 1.0, 0.05, 0.0, 0.2, False, steps=1), put, places=12)
        # two steps: the middle node sits at the strike when K = S, so its call payoff is 0
        self.assertAlmostEqual(p.crr_american(100, 100, 1.0, 0.0, 0.0, 0.2, True, steps=2),
                               p.crr_american(100, 100, 1.0, 0.0, 0.0, 0.2, False, steps=2), places=12)

    def test_american_put_without_rates_is_european(self):  # pricing:114 (the put payoff k - s u^j d^(n-j))
        # r = 0: early exercise of a put is never worth more, so CRR converges on the BSM put
        e = p.bsm_price(100, 105, 0.5, 0.0, 0.0, 0.3, False)
        a = p.crr_american(100, 105, 0.5, 0.0, 0.0, 0.3, False, steps=600)
        self.assertAlmostEqual(a, e, delta=0.02)
        e8 = p.bsm_price(100, 105, 0.5, 0.08, 0.0, 0.3, False)                    # with rates, early exercise adds
        self.assertGreater(p.crr_american(100, 105, 0.5, 0.08, 0.0, 0.3, False, steps=600), e8 + 0.05)

    def test_zero_or_small_inputs(self):                     # pricing:137 (s <= 0 or k <= 0, the 0 itself)
        self.assertEqual(p.implied_vol_status(1.0, 0.0, 100, 0.1, 0, 0, True), (None, "bad underlying or strike"))
        self.assertEqual(p.implied_vol_status(1.0, 100, 0.0, 0.1, 0, 0, True), (None, "bad underlying or strike"))
        px = p.bsm_price(0.8, 0.9, 0.5, 0.0, 0.0, 0.4, True)                 # a price below 1 is still solved
        v, why = p.implied_vol_status(px, 0.8, 0.9, 0.5, 0.0, 0.0, True)
        self.assertEqual(why, "ok")
        self.assertAlmostEqual(v, 0.4, places=6)

    def test_the_discounted_maximum(self):                   # pricing:140 (e^{-qt}, e^{-rt}: never e^{+qt})
        # a call is worth at most s e^{-qt} = 100 e^{-0.1} = 90.48; a put at most k e^{-rt} = 90.48
        self.assertEqual(p.implied_vol_status(95.0, 100, 100, 1.0, 0.0, 0.10, True)[1],
                         "at or above the no-arbitrage maximum")
        self.assertEqual(p.implied_vol_status(95.0, 100, 100, 1.0, 0.10, 0.0, False)[1],
                         "at or above the no-arbitrage maximum")

    def test_no_time_value(self):                            # pricing:148 (price - intrinsic, not +)
        self.assertEqual(p.implied_vol_status(10.0, 110, 100, 0.25, 0.0, 0.0, True)[1],
                         "no time value: the price does not set a vol")

    def test_needs_a_vol_below_the_floor(self):              # pricing:153 (f(lo) > 0, not > 1)
        # ATM, t = 1, r = q = 0: the price at vol 1e-4 is about 100 x 1e-4 x 0.3989 = 0.004 > 0.001
        self.assertEqual(p.implied_vol_status(0.001, 100, 100, 1.0, 0.0, 0.0, True), (None, "needs a vol below 0.01%"))


class Smile(unittest.TestCase):
    def test_a_flat_first_segment(self):                     # smile:191 (e * d0 <= 0; e / d0 divides by zero)
        f = S.pchip([0, 1, 2, 3], [1.0, 1.0, 2.0, 3.0])
        self.assertEqual(f(0.5), 1.0)                         # slopes 0 at both ends of a flat segment
        self.assertAlmostEqual(f(2.5), 2.5, places=12)

    def test_a_print_ten_points_off_is_an_outlier(self):     # smile:290 (3 x the 3-point floor = 9 points)
        rows = market()
        rows[40] = dict(rows[40], iv=rows[40]["iv"] + 0.105)  # 10.5 points off, sharing its bin with good rows
        f, _ = S.fit(EXP, S.points(rows, EXP, OPEN, CLOSE, R, Q), 0.20)
        self.assertEqual(f.outliers, 1)
        self.assertLess(f.rms, 0.25)

    def flat(self, v):
        return S.Fit(EXP, "last hour", [-1, 1], [v, v], 10, 0, 0, lambda x: v)

    def test_an_expiry_at_now(self):                         # smile:333 (t0 <= 0: t0 = 0 is no answer)
        sf = S.Surface({EXP: self.flat(0.2)}, R, Q)
        self.assertIsNone(sf.iv(EXP, 21000, 21000, EXP))
        self.assertEqual(sf.iv(EXP, 21000, 21000, EXP - timedelta(days=1)), 0.2)
        day = EXP - timedelta(days=1)
        self.assertIsNone(sf.iv(EXP, 0.0, 21000, day))         # smile:333 (k <= 0, s0 <= 0: log and divide by 0)
        self.assertIsNone(sf.iv(EXP, 21000, 0.0, day))
        self.assertEqual(sf.iv(EXP, 0.5, 0.5, day), 0.2)       # a price below 1 is still a price

    def test_an_expired_fit_is_left_out(self):               # smile:336 (e > now: a fit expiring now has no time)
        later = EXP + timedelta(days=21.9)                    # 0.06 years after EXP
        sf = S.Surface({EXP: self.flat(0.2), later: self.flat(0.3)}, R, Q)
        # at now = EXP only the later fit is live, so an expiry between them takes it (beyond the near end)
        self.assertEqual(sf.iv(EXP + timedelta(days=14.6), 21000, 21000, EXP), 0.3)


if __name__ == "__main__":
    unittest.main()
