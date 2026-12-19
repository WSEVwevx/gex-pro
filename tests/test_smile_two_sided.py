"""The smile's own IV is solved only from a two-sided quote (bid above zero), as the Tradier provider and
tools/verify_tradier.py define it (docs/METHODOLOGY.md, "IV order"). NQ 14 Dec 2026 9:30:40 AM ET: far NDX calls quoted
0.00 / 4.00 with ORATS placeholders above 500% were solved from their 2.00 mid, and net GEX came out 1.09% off the
independent recount; with this rule the replay of that pass matches it to 0.00%."""
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from gexsys import engine, pricing
from gexsys.models import OptionContract, OptionType

NOW = datetime(2026, 12, 14, 14, 30, 40, tzinfo=timezone.utc)
EXP = datetime(2026, 12, 18, 21, 0, tzinfo=timezone.utc)
SNAP = SimpleNamespace(rate=0.04, div_yield=0.007, source="NDX", underlying="NDX", source_kind="index")


def call(k, bid, ask):
    return OptionContract(symbol=f"NDX261218C{int(k)}", root="NDX", underlying="NDX", option_type=OptionType.CALL,
                          strike=k, expiration=EXP, multiplier=100, bid=bid, ask=ask)


class TwoSided(unittest.TestCase):
    T = (EXP - NOW).total_seconds() / engine.YEAR_SECONDS

    def test_a_zero_bid_is_not_solved(self):
        self.assertIsNone(engine._solve_iv(call(32500, 0.0, 4.0), 26331.0, self.T, SNAP))
        self.assertIsNone(engine._solve_iv(call(32500, None, 4.0), 26331.0, self.T, SNAP))

    def test_a_bid_above_zero_is_solved_as_before(self):
        s, k, t = 26331.0, 26400.0, self.T
        price = pricing.bsm_price(s, k, t, 0.04, 0.007, 0.25, True)
        iv = engine._solve_iv(call(k, round(price - 0.5, 2), round(price + 0.5, 2)), s, t, SNAP)
        self.assertAlmostEqual(iv, 0.25, delta=0.005)

    def test_the_zero_bid_contract_borrows_from_its_neighbours(self):
        # the smile is built from own IVs; a 0.00 bid call with a vendor placeholder (mid_iv 10.0, not usable) has
        # none, so a contract at its strike borrows linearly from the strikes around it
        pairs = [(SimpleNamespace(root="NDX", strike=30000.0, expiration=EXP), 0.25),
                 (SimpleNamespace(root="NDX", strike=31000.0, expiration=EXP), 0.27)]
        s = engine.iv_smiles(pairs)
        self.assertAlmostEqual(engine.borrow_iv(s, "NDX", EXP, 30500.0), 0.26)


if __name__ == "__main__":
    unittest.main()
