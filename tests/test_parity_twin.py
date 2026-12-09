"""Launch audit P1 (8 Dec 2026): on the forward path a contract whose own quote is refused takes its parity twin's IV
(same root, expiry and strike, the other type, solved from that one's quote) before the vendor's. On 7 Dec the SPX
18 Dec 8000 put (OI 371,642, mid = intrinsic) took ORATS' 44.7% while its call solved at 23%.
Tolerances fixed before running: 1e-6 on IVs (the solver's own precision is finer)."""
import dataclasses
import unittest

from gexsys import engine
from gexsys.models import OptionType
import tests.test_forward_engine as tfe

CFG = engine.EngineConfig(forward_math=True, max_dte=60)


class ParityTwin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        snap = tfe.chain()
        put = next(c for c in snap.contracts if c.option_type == OptionType.PUT and c.strike == tfe.S + 150
                   and c.root == "NDX")
        cls.k, cls.root, cls.exp = put.strike, put.root, put.expiration
        # a quote too wide to solve (V5 refuses it, so it is also left out of the parity fit)
        bad = dataclasses.replace(put, bid=0.05, ask=2 * put.ask)
        cls.snap = dataclasses.replace(snap, contracts=[bad if c is put else c for c in snap.contracts])
        cls.res = engine.compute(cls.snap, CFG, tfe.ASOF)

    def row(self, ot):
        return next(r for r in self.res.rows if r.contract.root == self.root and r.contract.expiration == self.exp
                    and r.contract.strike == self.k and r.contract.option_type == ot)

    def test_the_refused_put_takes_the_calls_iv(self):
        put, call = self.row(OptionType.PUT), self.row(OptionType.CALL)
        self.assertEqual((put.iv_source, call.iv_source), ("parity twin", "quote"))
        self.assertEqual(put.iv, call.iv)
        self.assertAlmostEqual(put.iv, tfe.vol(self.k), delta=1e-6)       # the vol the synthetic chain was priced at
        self.assertNotAlmostEqual(put.iv, 0.33, delta=0.01)                # not the vendor's
        self.assertEqual(self.res.forward["iv_source"]["parity twin"], 1)

    def test_no_twin_quote_falls_to_the_vendor(self):
        call = next(c for c in self.snap.contracts if c.option_type == OptionType.CALL and c.strike == self.k
                    and c.root == self.root and c.expiration == self.exp)
        snap = dataclasses.replace(self.snap, contracts=[dataclasses.replace(c, bid=0.05, ask=2 * c.ask) if c is call else c
                                                         for c in self.snap.contracts])
        res = engine.compute(snap, CFG, tfe.ASOF)
        put = next(r for r in res.rows if r.contract.strike == self.k and r.contract.root == self.root
                   and r.contract.expiration == self.exp and r.contract.option_type == OptionType.PUT)
        self.assertEqual((put.iv_source, put.iv), ("vendor", 0.33))
