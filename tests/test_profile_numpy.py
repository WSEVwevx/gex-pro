"""engine._profile_numpy against the reference loop (notes/prompts/tradier.md step 4b: a recount that matches the old
loop to 1e-12, relative to the gross, never the net, which can be near zero). Random terms, fixed seed."""
import math
import random
import unittest
from unittest import mock

from gexsys import engine


def prep(n, seed=11):
    rnd = random.Random(seed)
    out = []
    for _ in range(n):
        k, t, vol = 21000 * math.exp(rnd.gauss(0, 0.04)), rnd.uniform(0.0005, 0.15), rnd.uniform(0.08, 0.9)
        sq = math.sqrt(t)
        out.append((k, rnd.uniform(-0.002, 0.004) + 0.5 * vol * vol * t, vol * sq, math.exp(-rnd.uniform(0, 0.01)),
                    vol, sq, rnd.choice((-1, 1)) * rnd.randint(1, 5000), 100.0))
    return out


def gross(rows, grid, unit):
    out = []
    for p in grid:
        sc = abs(engine.unit_scale(unit, p))
        tot = 0.0
        for k, dr, vs, dq, vol, sq, w, m in rows:
            d1 = (math.log(p / k) + dr) / vs
            tot += abs(w * dq * math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi) / (p * vol * sq) * m * sc)
        out.append(tot)
    return out


@unittest.skipIf(engine._np is None, "numpy not installed: the loop is used, nothing to compare")
class NumpyProfile(unittest.TestCase):
    def test_numpy_equals_the_loop_to_1e12_of_the_gross(self):
        rows = prep(3000)
        grid = [21000 * (0.95 + 0.1 * i / 200) for i in range(201)]
        for unit in engine.UNITS:
            a = engine._profile_loop(rows, grid, unit)
            with mock.patch.object(engine, "NUMPY_CHUNK", 700):          # blocks that don't divide evenly
                b = engine._profile_numpy(rows, grid, unit)
            for (p1, v1), (p2, v2), gi in zip(a, b, gross(rows, grid, unit)):
                self.assertEqual(p1, p2)
                self.assertLessEqual(abs(v1 - v2), 1e-12 * gi, unit)

    def test_the_engine_gives_the_same_levels_with_and_without_numpy(self):
        from tests.test_forward_engine import ASOF, CFG, chain
        for cfg in (CFG, engine.EngineConfig(max_dte=60)):
            with_np = engine.compute(chain(), cfg, ASOF)
            with mock.patch.object(engine, "_np", None):
                without = engine.compute(chain(), cfg, ASOF)
            if with_np.zero_gamma is None or without.zero_gamma is None:
                self.assertEqual(with_np.zero_gamma, without.zero_gamma)
            else:
                self.assertLess(abs(with_np.zero_gamma - without.zero_gamma), 1e-6)
            self.assertEqual(with_np.zero_gamma_status, without.zero_gamma_status)
            g = with_np.totals["gross"]
            for (p1, v1), (p2, v2) in zip(with_np.profile, without.profile):
                self.assertLessEqual(abs(v1 - v2), 1e-12 * g * 10)


if __name__ == "__main__":
    unittest.main()
