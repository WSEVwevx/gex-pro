"""The borrowed IV (docs/METHODOLOGY.md, "IV order"; 7 Dec 2026): same root and expiry first, else the expiry over
every root; same strike, else linear between the neighbours, flat beyond the ends; never dependent on feed order."""
import random
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from gexsys.engine import borrow_iv, iv_smiles

E1 = datetime(2026, 12, 7, 21, 0, tzinfo=timezone.utc)
E2 = datetime(2026, 12, 8, 21, 0, tzinfo=timezone.utc)


def c(root, strike, exp=E1):
    return SimpleNamespace(root=root, strike=strike, expiration=exp)


class Smile(unittest.TestCase):
    def setUp(self):
        self.pairs = [(c("SPXW", 7000), 0.30), (c("SPXW", 7100), 0.20), (c("SPXW", 7100), 0.22),   # call + put at 7100
                      (c("SPXW", 7300), 0.18), (c("SPY", 7050), 0.50), (c("SPXW", 7200, E2), 0.25)]
        self.s = iv_smiles(self.pairs)

    def test_same_strike_averages_the_call_and_the_put(self):
        self.assertAlmostEqual(borrow_iv(self.s, "SPXW", E1, 7100), 0.21)

    def test_linear_between_neighbours_of_the_same_root(self):
        # 7200 between 7100 (0.21) and 7300 (0.18): halfway; the SPY point at 7050 is another root and not used
        self.assertAlmostEqual(borrow_iv(self.s, "SPXW", E1, 7200), 0.195)
        self.assertAlmostEqual(borrow_iv(self.s, "SPXW", E1, 7050), 0.255)

    def test_flat_beyond_the_ends(self):
        self.assertAlmostEqual(borrow_iv(self.s, "SPXW", E1, 6000), 0.30)
        self.assertAlmostEqual(borrow_iv(self.s, "SPXW", E1, 9000), 0.18)

    def test_a_root_without_ivs_uses_the_expiry_over_every_root(self):
        # SPX (AM) has no IV at E1: every root at E1 -> 7050 is SPY's own point, 7075 between 7050 (0.50) and 7100 (0.21)
        self.assertAlmostEqual(borrow_iv(self.s, "SPX", E1, 7050), 0.50)
        self.assertAlmostEqual(borrow_iv(self.s, "SPX", E1, 7075), 0.355)

    def test_never_another_expiry(self):
        self.assertIsNone(borrow_iv(self.s, "SPXW", datetime(2026, 12, 9, 21, 0, tzinfo=timezone.utc), 7100))
        self.assertAlmostEqual(borrow_iv(self.s, "SPXW", E2, 7000), 0.25)

    def test_the_feed_order_does_not_matter(self):
        rng = random.Random(20261207)
        for _ in range(20):
            p = self.pairs[:]
            rng.shuffle(p)
            s = iv_smiles(p)
            for k in (6900, 7000, 7050, 7100, 7150, 7250, 7400):
                self.assertAlmostEqual(borrow_iv(s, "SPXW", E1, k), borrow_iv(self.s, "SPXW", E1, k), places=12)


if __name__ == "__main__":
    unittest.main()
