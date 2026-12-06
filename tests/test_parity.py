"""gexsys/parity.py on synthetic chains with a known answer (notes/prompts/tradier.md step 2: the code must recover
the F and DF it was fed). Tolerances fixed here before the first run. Seeded noise."""
import math
import random
import unittest
from datetime import date, datetime, time, timezone

from gexsys import marketcal, parity, pricing

F0, R, EXP = 21000.0, 0.04, datetime(2027, 2, 19, 21, 0, tzinfo=timezone.utc)


def vol(k, f):                                   # a skewed smile
    return 0.18 - 0.6 * math.log(k / f) + 2.0 * math.log(k / f) ** 2


def legs(f, t, df, strikes, noise=0.0, seed=7, root="NDX"):
    rnd = random.Random(seed)
    out = []
    for k in strikes:
        c = parity.black_price(f, k, t, df, vol(k, f), True)
        p = parity.black_price(f, k, t, df, vol(k, f), False)
        sc, sp = 2 * parity.tick(root, c), 2 * parity.tick(root, p)
        out.append(parity.Leg(k, c + rnd.uniform(-noise, noise) * sc, p + rnd.uniform(-noise, noise) * sp, sc, sp))
    return out


STRIKES = [F0 + 50 * i for i in range(-12, 13)]


class Forward(unittest.TestCase):
    def test_long_expiry_recovers_f_and_df_exactly_from_exact_prices(self):
        t = 75 / 365
        df = math.exp(-R * t)
        fit = parity.fit_expiry("NDX", EXP, t, legs(F0 * 1.003, t, df, STRIKES), F0, ref_rate=R)
        self.assertTrue(fit.ok, fit.why)
        self.assertEqual(fit.method, "regression")
        self.assertLess(abs(fit.forward / (F0 * 1.003) - 1), 1e-9)
        self.assertLess(abs(fit.df - df), 1e-10)
        self.assertLess(abs(fit.rate - R), 1e-8)

    def test_long_expiry_with_quote_noise_stays_close_and_passes_v6(self):
        t = 75 / 365
        df = math.exp(-R * t)
        fit = parity.fit_expiry("NDX", EXP, t, legs(F0, t, df, STRIKES, noise=0.25), F0, ref_rate=R)
        self.assertTrue(fit.ok, fit.why)
        self.assertLess(abs(fit.forward - F0), 2.0)                       # NDX points
        self.assertLess(abs(fit.rate - R), parity.RATE_BAND)

    def test_short_expiry_takes_the_rate_and_recovers_f(self):
        t = 2 / 365
        df = math.exp(-R * t)
        fit = parity.fit_expiry("NDXP", EXP, t, legs(F0 + 7.3, t, df, STRIKES), F0, short_rate=R)
        self.assertTrue(fit.ok, fit.why)
        self.assertEqual(fit.method, "median")
        self.assertLess(abs(fit.forward - (F0 + 7.3)), 1e-6)
        self.assertEqual(fit.df, df)

    def test_a_wrong_short_rate_moves_f_by_at_most_the_stated_bound(self):
        t = 29 / 365
        df = math.exp(-R * t)
        fit = parity.fit_expiry("NDXP", EXP, t, legs(F0, t, df, STRIKES), F0, short_rate=R + 0.0075)
        self.assertLess(abs(fit.forward - F0), F0 * parity.NEAR * t * 0.0075 * 1.01)   # (F - K) T dr
        self.assertLess(abs(fit.forward - F0), 0.3)                       # the prompt's 0.3 NDX pt

    def test_too_few_strikes_or_no_rate_is_no_fit_with_a_reason(self):
        t = 75 / 365
        few = legs(F0, t, math.exp(-R * t), STRIKES[10:14])
        fit = parity.fit_expiry("NDX", EXP, t, few, F0, ref_rate=R)
        self.assertFalse(fit.ok)
        self.assertIn("need 5", fit.why)
        self.assertIn("no rate", parity.fit_expiry("NDXP", EXP, 2 / 365, few, F0).why)

    def test_v7_fails_on_a_rate_far_from_the_reference_and_a_silly_df_fails(self):
        t = 75 / 365
        fit = parity.fit_expiry("NDX", EXP, t, legs(F0, t, math.exp(-0.08 * t), STRIKES), F0, ref_rate=R)
        self.assertFalse(fit.ok)
        self.assertIn("V7", [c["id"] for c in fit.checks if c["status"] == "fail"])
        bad = [parity.Leg(g.strike, g.call_mid, g.put_mid + 0.5 * (g.strike - F0), 1, 1) for g in legs(F0, t, 1.0, STRIKES)]
        self.assertIn("not a discount factor", parity.fit_expiry("NDX", EXP, t, bad, F0, ref_rate=R).why)

    def test_v6_fails_when_residuals_exceed_the_quote_noise(self):
        t = 75 / 365
        g = legs(F0, t, math.exp(-R * t), STRIKES)
        for i in range(0, len(g), 2):
            g[i].call_mid += 3 * g[i].call_spread                         # far outside the spreads
        fit = parity.fit_expiry("NDX", EXP, t, g, F0, ref_rate=R)
        self.assertIn("V6", [c["id"] for c in fit.checks if c["status"] == "fail"])

    def test_chain_fits_each_root_alone_and_short_ones_use_the_long_rate(self):
        am = marketcal.option_expiry_time(date(2027, 1, 15), "NDX")
        pm = marketcal.option_expiry_time(date(2027, 1, 15), "NDXP")
        now = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)
        far = marketcal.option_expiry_time(date(2027, 3, 19), "NDX")
        t = lambda e: (e - now).total_seconds() / parity.YEAR_S
        r_far = 0.035
        g = {("NDX", am): (t(am), legs(F0 + 1, t(am), math.exp(-r_far * t(am)), STRIKES)),
             ("NDXP", pm): (t(pm), legs(F0 + 2, t(pm), math.exp(-r_far * t(pm)), STRIKES)),
             ("NDX", far): (t(far), legs(F0 + 30, t(far), math.exp(-r_far * t(far)), STRIKES))}
        fits = parity.fit_chain(g, F0, fallback_rate=R)
        self.assertEqual(fits[("NDX", far)].method, "regression")
        self.assertLess(abs(fits[("NDX", far)].rate - r_far), 1e-8)
        self.assertNotEqual(fits[("NDX", am)].t, fits[("NDXP", pm)].t)    # never pooled
        self.assertLess(abs(fits[("NDX", am)].forward - (F0 + 1)), 1e-6)
        self.assertLess(abs(fits[("NDXP", pm)].forward - (F0 + 2)), 1e-6)

    def test_a_long_expiry_failing_v7_is_refit_with_its_rate_fixed(self):
        now = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)
        far = marketcal.option_expiry_time(date(2027, 3, 19), "NDX")
        t = (far - now).total_seconds() / parity.YEAR_S
        g = {("NDX", far): (t, legs(F0, t, math.exp(-0.10 * t), STRIKES))}      # a 10% "rate": fails V7
        fit = parity.fit_chain(g, F0, fallback_rate=R)[("NDX", far)]
        self.assertEqual(fit.method, "median")
        self.assertIn("V7", " ".join(c["id"] for c in parity.fit_expiry("NDX", far, t, g[("NDX", far)][1], F0, ref_rate=R).checks if c["status"] == "fail"))
        self.assertIn("implied rate", fit.fallback)
        self.assertAlmostEqual(fit.rate, R, places=12)
        # F with the wrong (fixed) rate: off by at most (F - K) T dr over the strikes used
        self.assertLess(abs(fit.forward - F0), F0 * parity.NEAR * t * 0.06 * 1.01)

    def test_rate_curve_is_the_median_of_the_passing_long_rates_flat(self):
        mk = lambda t, r, ok=True: parity.Fit("NDX", EXP, t, rate=r, method="regression", ok=ok)
        c = parity.rate_curve([mk(0.1, 0.04), mk(0.11, 0.0511), mk(0.12, 0.0306), mk(0.2, 0.09, ok=False)])
        self.assertEqual(c(0.01), 0.04)
        self.assertEqual(c(1.0), 0.04)
        self.assertAlmostEqual(parity.rate_curve([mk(0.1, 0.04), mk(0.2, 0.05)])(0.3), 0.045, places=12)
        self.assertIsNone(parity.rate_curve([]))
        self.assertIsNone(parity.rate_curve([mk(0.1, 0.04, ok=False)]))

    def test_weighted_median(self):
        self.assertEqual(parity.weighted_median([3, 1, 2], [1, 1, 1]), 2)
        self.assertEqual(parity.weighted_median([1, 2, 3, 4], [1, 1, 1, 1]), 2.5)
        self.assertEqual(parity.weighted_median([1, 2, 3], [1, 1, 5]), 3)


class Gamma(unittest.TestCase):
    def test_spot_gamma_equals_bsm_gamma_when_c_is_the_carry(self):
        for s, k, t, r, q, v in [(21000, 21300, 0.1, 0.04, 0.007, 0.2), (6000, 5800, 0.002, 0.05, 0.013, 0.35),
                                 (500, 520, 1.0, 0.03, 0.0, 0.15)]:
            c = math.exp((r - q) * t)
            got = parity.spot_gamma(s * c, k, t, math.exp(-r * t), v, c)
            want = pricing.bsm_gamma(s, k, t, r, q, v)
            self.assertLess(abs(got / want - 1), 1e-10)

    def test_spot_gamma_is_the_second_derivative_of_the_price_in_spot(self):
        s, k, t, df, v, c = 21000.0, 21100.0, 20 / 365, 0.998, 0.19, 1.0012
        fd = pricing.finite_diff_gamma(lambda x: parity.black_price(c * x, k, t, df, v, True), s, rel_h=1e-4)
        self.assertLess(abs(fd / parity.spot_gamma(c * s, k, t, df, v, c) - 1), 1e-5)

    def test_black_price_matches_bsm_with_q_equal_r_and_iv_round_trips(self):
        f, k, t, df, v = 21050.0, 20800.0, 40 / 365, math.exp(-R * 40 / 365), 0.23
        r = -math.log(df) / t
        for call in (True, False):
            p = parity.black_price(f, k, t, df, v, call)
            self.assertLess(abs(p - pricing.bsm_price(f, k, t, r, r, v, call)), 1e-9)
            iv, why = parity.implied_vol(p, f, k, t, df, call, price_tol=None, max_vol_err=1e-6)
            self.assertEqual(why, "ok")
            self.assertLess(abs(iv - v), 1e-8)


class QuoteFilter(unittest.TestCase):
    def test_v5_rules(self):
        q = parity.quote_check
        self.assertIsNone(q("NDXP", 10.0, 10.1))                          # one tick
        self.assertIsNone(q("NDXP", 2.95, 3.0))
        self.assertIsNone(q("SPXW", 100.0, 125.0))                        # 22% of mid
        self.assertEqual(q("SPXW", 100.0, 130.0), "spread too wide")
        self.assertEqual(q("SPXW", 0.05, 0.25), "spread too wide")        # 4 ticks on a 15c mid
        self.assertEqual(q("SPXW", 0.0, 0.05), "not two-sided")
        self.assertEqual(q("SPXW", 1.0, None), "not two-sided")
        self.assertEqual(q("SPXW", 1.1, 1.0), "crossed")
        self.assertEqual(q("SPXW", 1.0, 1.0), "locked")
        self.assertEqual(q("SPXW", 10.0, 10.1, age_s=200, max_age_s=120), "too old")
        self.assertEqual(q("SPXW", 10.0, 10.1, age_s=None, max_age_s=120), "no quote time")
        self.assertIsNone(q("SPXW", 10.0, 10.1, age_s=30, max_age_s=120))

    def test_ticks_as_measured(self):
        self.assertEqual(parity.tick("SPXW", 2.99), 0.05)
        self.assertEqual(parity.tick("NDXP", 3.0), 0.10)
        self.assertEqual(parity.tick("QQQ", 50.0), 0.01)


class ExpiryTime(unittest.TestCase):
    def test_am_and_pm_on_one_date_differ_and_an_early_close_is_13(self):
        d = date(2027, 1, 15)
        self.assertEqual(marketcal.option_expiry_time(d, "SPX").timetz().replace(tzinfo=None), time(9, 30))
        self.assertEqual(marketcal.option_expiry_time(d, "SPXW").timetz().replace(tzinfo=None), time(16, 0))
        self.assertEqual(marketcal.option_expiry_time(date(2026, 12, 24), "SPXW").timetz().replace(tzinfo=None),
                         time(13, 0))


if __name__ == "__main__":
    unittest.main()
