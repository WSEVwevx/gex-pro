"""Tests written for the engine mutants that survived tools/stress/mutants.py (2026-11-29, seed 20261129): each
pins one boundary or one formula the other tests left loose. Equivalent mutants (no input can tell them apart) are
listed in the JOURNAL with the reason; they get no test."""
import math
import unittest
from datetime import timedelta

from gexsys.engine import ConfigError, EngineConfig, classify_regime, compute
from tests.util import ASOF, chain, contract


def run(cs, spot=100.0, **kw):
    return compute(chain(cs, spot=spot), EngineConfig(**kw), ASOF)


class ConfigBounds(unittest.TestCase):
    def test_the_smallest_grid_and_a_zero_day_window_are_allowed(self):
        EngineConfig(grid_steps=11).validate()                 # engine.py:88  (< 11, not <= 11)
        with self.assertRaises(ConfigError):
            EngineConfig(grid_steps=10).validate()
        EngineConfig(max_dte=0).validate()                     # engine.py:90  (0 is the 0DTE-only window)
        with self.assertRaises(ConfigError):
            EngineConfig(max_dte=-0.5).validate()

    def test_an_expiry_exactly_max_dte_days_out_is_in_the_basket(self):
        # engine.py:218: dte <= max_dte (+ 1e-9 for float noise); 45.0 days out is inside a 45-day window
        cs = [contract(100, "C", gamma=0.01, days=1), contract(100, "C", gamma=0.01, days=45.0)]
        self.assertEqual(len(run(cs, max_dte=45).basket), 2)
        self.assertEqual(len(run(cs, max_dte=44.9).basket), 1)


class Guards(unittest.TestCase):
    def test_exactly_half_the_exposure_far_away_is_kept(self):
        # engine.py:293: refused only when MORE than max_far_share (0.5) is >10% from the price
        cs = [contract(100, "C", oi=1000, gamma=0.02), contract(120, "C", oi=1000, gamma=0.02)]
        self.assertNotEqual(run(cs).status, "UNAVAILABLE")
        cs = [contract(100, "C", oi=1000, gamma=0.02), contract(120, "C", oi=1001, gamma=0.02)]
        self.assertEqual(run(cs).status, "UNAVAILABLE")

    def test_a_chain_whose_gammas_are_all_zero_does_not_divide_by_zero(self):
        # engine.py:293: the guard runs only when there is exposure (gross0 > 0)
        res = run([contract(100, "C", gamma=0.0), contract(100, "P", gamma=0.0)])
        self.assertEqual(res.totals["gross"], 0.0)
        self.assertEqual(res.regime, "INDETERMINATE")

    def test_no_exclusion_warning_when_nothing_was_excluded(self):
        # engine.py:357
        res = run([contract(100, "C", gamma=0.02), contract(100, "P", gamma=0.02)])
        self.assertFalse(any("excluded for missing Greeks" in w for w in res.warnings), res.warnings)


class Formulas(unittest.TestCase):
    def test_negative_strikes_sum_holds_only_negative_strikes(self):
        # engine.py:327: a strike with a small positive net (0 < net < 1) is not counted as negative
        res = run([contract(100, "C", oi=1, gamma=0.005, mult=100.0), contract(101, "P", oi=10, gamma=0.02)],
                  unit="delta_per_point")
        nets = {k: v["net"] for k, v in res.by_strike.items()}
        self.assertAlmostEqual(nets[100.0], 0.5, places=12)
        self.assertEqual(res.totals["negative_strikes_sum"], nets[101.0])
        self.assertEqual(res.totals["positive_strikes_sum"], nets[100.0])

    def test_gamma_weighted_distance(self):
        # engine.py:352: sum |net_k| * |k - S| / sum |net_k|, by hand
        res = run([contract(98, "C", oi=1000, gamma=0.01), contract(103, "P", oi=3000, gamma=0.01)],
                  unit="delta_per_point")
        a, b = 1000 * 0.01 * 100, 3000 * 0.01 * 100
        self.assertAlmostEqual(res.gamma_weighted_distance, (a * 2 + b * 3) / (a + b), places=12)

    def test_the_regime_band_boundary(self):
        # engine.py:433: |net| / gross below the band is INDETERMINATE; exactly at it is not
        cfg = EngineConfig()
        self.assertEqual(classify_regime(0.05, 1.0, 100.0, None, cfg), "POSITIVE")
        self.assertEqual(classify_regime(0.0499, 1.0, 100.0, None, cfg), "INDETERMINATE")

    def test_the_expected_move_uses_the_strike_nearest_the_price(self):
        # engine.py:449: nearest to S, not the lowest strike
        exp = ASOF + timedelta(days=2)
        cs = [contract(k, t, iv=iv, exp=exp) for k, iv in ((90, 0.40), (100, 0.20), (110, 0.30)) for t in "CP"]
        em = run(cs).expected_move
        self.assertEqual(em["atm_strike"], 100.0)
        self.assertAlmostEqual(em["one_sigma_points"], 100 * 0.20 * math.sqrt(em["t_years"]), places=12)

    def test_the_atm_strike_needs_both_a_call_and_a_put_and_averages_their_ivs(self):
        # docs/METHODOLOGY.md section 8, Expected move: 100 has no put, so 105 is the ATM strike
        exp = ASOF + timedelta(days=2)
        cs = [contract(100, "C", iv=0.50, exp=exp),
              contract(105, "C", iv=0.20, exp=exp), contract(105, "P", iv=0.30, exp=exp)]
        em = run(cs).expected_move
        self.assertEqual(em["atm_strike"], 105.0)
        self.assertAlmostEqual(em["atm_iv"], 0.25, places=12)
        self.assertAlmostEqual(em["one_sigma_points"], 100 * 0.25 * math.sqrt(em["t_years"]), places=12)


if __name__ == "__main__":
    unittest.main()
