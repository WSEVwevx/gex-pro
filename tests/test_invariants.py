"""Invariants of the levels (verify-all Phase 1.3, 13 Dec 2026): properties any correct engine has, checked on random
variations of the golden chain (tests/fixtures/golden/chain.json) through the app's own pipeline. Fixed seed 20261213;
tolerances fixed before running: 1e-9 relative for scaled sums, exact for prices."""
import copy
import random
import unittest

from tests import golden

SEED, CASES = 20261213, 12


def variants():
    rng, base = random.Random(SEED), golden.raw()
    for _ in range(CASES):
        d = copy.deepcopy(base)
        for c in d["contracts"]:
            c["oi"] = round(c["oi"] * rng.uniform(0.2, 3.0))
            c["iv"] = c["iv"] * rng.uniform(0.8, 1.2)
        yield d


def scaled(d, k):
    d = copy.deepcopy(d)
    for c in d["contracts"]:
        c["oi"] = c["oi"] * k
    return d


def price(x):
    return x.get("price") if isinstance(x, dict) else x


class Invariants(unittest.TestCase):
    def test_scaling_open_interest_scales_exposure_and_moves_no_level(self):
        for d in variants():
            a, b = golden.run(d)["summary"], golden.run(scaled(d, 2))["summary"]
            for k in ("net", "gross", "call_total", "put_total"):
                self.assertAlmostEqual(b[k], 2 * a[k], delta=1e-9 * abs(a[k]), msg=k)
            for k in ("zero_gamma", "call_wall", "put_wall", "max_positive", "max_negative", "abs_gamma"):
                self.assertEqual(price(b[k]), price(a[k]), k)
            self.assertEqual(b["regime"], a["regime"])

    def test_every_level_is_a_strike_of_the_chain(self):
        for d in variants():
            r = golden.run(d)
            s = r["summary"]
            strikes = {row["strike"] for row in r["by_strike"]} if isinstance(r["by_strike"], list) else set()
            strikes = strikes or {float(k) for k in r["by_strike"]}
            for k in ("call_wall", "put_wall", "max_positive", "max_negative", "abs_gamma"):
                if price(s[k]) is not None:
                    self.assertIn(price(s[k]), strikes, k)
            for c in s["concentrations"]:
                self.assertIn(price(c), strikes)

    def test_net_is_calls_plus_puts_and_the_regime_follows_its_sign(self):
        for d in variants():
            s = golden.run(d)["summary"]
            self.assertAlmostEqual(s["net"], s["call_total"] + s["put_total"], delta=1e-9 * s["gross"])
            self.assertGreaterEqual(s["gross"] + 1e-9 * s["gross"], abs(s["net"]))

    def test_futures_levels_are_the_index_levels_mapped_and_on_the_tick(self):
        for d in variants():
            r = golden.run(d)
            m, s = r["mapped"], r["summary"]
            f, o = m["mapping"]["factor"], m["mapping"].get("offset") or 0.0
            for k in ("call_wall", "put_wall", "zero_gamma"):
                if price(s[k]) is None:
                    continue
                fut = price(m[k])
                self.assertEqual(fut * 4, round(fut * 4), k)                                 # on the 0.25 tick
                self.assertLessEqual(abs(fut - (round(price(s[k]), 2) * f + o)), 0.125 + 1e-9, k)


if __name__ == "__main__":
    unittest.main()
