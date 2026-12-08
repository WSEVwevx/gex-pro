"""Launch audit, 8 Dec 2026, item 1b: quote shapes a live chain sends. Each case names what the app must do."""
import unittest

from gexsys.normalize import normalize
from tests.util import ASOF, chain, contract


class QuoteShapes(unittest.TestCase):
    def norm(self, *cs):
        return normalize(chain(cs), now=ASOF)

    def test_a_crossed_quote_is_dropped_never_priced(self):
        s = self.norm(contract(100, bid=2.0, ask=1.5, iv=None), contract(105, bid=1.0, ask=1.2, iv=None))
        crossed = next(c for c in s.contracts if c.strike == 100)
        self.assertEqual((crossed.bid, crossed.ask), (None, None))     # no mid to solve an IV from
        self.assertEqual(next(c for c in s.contracts if c.strike == 105).bid, 1.0)
        self.assertIn("normalize: 1 crossed quote", s.warnings)

    def test_a_locked_or_one_sided_quote_is_kept_as_it_came(self):
        s = self.norm(contract(100, bid=1.5, ask=1.5), contract(105, bid=0.0, ask=0.5))
        self.assertEqual([(c.bid, c.ask) for c in sorted(s.contracts, key=lambda c: c.strike)], [(1.5, 1.5), (0.0, 0.5)])
        self.assertFalse(any("crossed" in w for w in s.warnings))

    def test_a_refused_or_placeholder_iv_is_cleared_and_counted(self):
        s = self.norm(contract(100, iv=10.0), contract(105, iv=0.0), contract(110, iv=0.25))
        self.assertEqual([c.iv for c in sorted(s.contracts, key=lambda c: c.strike)], [None, None, 0.25])
        self.assertIn("normalize: 2 bad iv", s.warnings)

    def test_negative_open_interest_is_cleared(self):
        s = self.norm(contract(100, oi=-5.0), contract(105, oi=0.0))
        self.assertEqual([c.open_interest for c in sorted(s.contracts, key=lambda c: c.strike)], [None, 0.0])


if __name__ == "__main__":
    unittest.main()
