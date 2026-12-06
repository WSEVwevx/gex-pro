"""The engine on each expiry's parity forward (EngineConfig.forward_math; notes/prompts/tradier.md step 2). A synthetic
chain priced with known forwards, discounts and vols: the engine must recover them. Tolerances fixed before running."""
import math
import unittest
from datetime import date, datetime, timezone

from gexsys import engine, marketcal, parity, pricing
from gexsys.models import ChainSnapshot, OptionContract, OptionType, Quality, SourceKind

ASOF = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)            # Mon 10:00 ET
S, R, Q = 21000.0, 0.04, 0.007
EXPS = [("NDXP", date(2026, 12, 7)), ("NDXP", date(2026, 12, 9)), ("NDX", date(2026, 12, 18)), ("NDXP", date(2027, 1, 22))]


def vol(k):
    return 0.17 - 0.5 * math.log(k / S) + 1.5 * math.log(k / S) ** 2


def chain(strike_step=25, n=40, etf=False, wide=()):
    out = []
    for root, d in EXPS:
        e = marketcal.option_expiry_time(d, root)
        t = (e - ASOF).total_seconds() / engine.YEAR_SECONDS
        f, df = S * math.exp((R - Q) * t), math.exp(-R * t)
        for i in range(-n, n + 1):
            k = S + strike_step * i
            for ot in (OptionType.CALL, OptionType.PUT):
                p = parity.black_price(f, k, t, df, vol(k), ot == OptionType.CALL)
                h = 0.5 * parity.tick(root, p) if (root, d, k) not in wide else 0.3 * p + 1
                if p - h <= 0.05:
                    continue
                out.append(OptionContract(f"{root}{d}{ot.value}{k}", root, "NDX", ot, k, e, 100.0, open_interest=100 + i,
                                          bid=p - h, ask=p + h, vendor_iv=0.33, exercise_style="european"))
    if etf:
        e = marketcal.option_expiry_time(date(2026, 12, 9), "QQQ")
        out.append(OptionContract("QQQx", "QQQ", "NDX", OptionType.CALL, S, e, 100.0, open_interest=50, iv=0.2,
                                  exercise_style="american", div_yield=0.006, group_strike=S))
    return ChainSnapshot("NDX", SourceKind.INDEX, S + 40.0, ASOF, Quality.REALTIME, out, "synthetic", ASOF, rate=R, div_yield=Q)


CFG = engine.EngineConfig(forward_math=True, max_dte=60)


class ForwardEngine(unittest.TestCase):
    def setUp(self):
        self.res = engine.compute(chain(), CFG, ASOF)

    def test_the_reference_is_the_same_day_forward_not_the_quoted_price(self):
        e = marketcal.option_expiry_time(date(2026, 12, 7), "NDXP")
        want = S * math.exp((R - Q) * (e - ASOF).total_seconds() / engine.YEAR_SECONDS)
        self.assertLess(abs(self.res.spot - want), 0.01)                   # the quoted S + 40 is ignored
        self.assertIn("parity forward", self.res.forward["reference_source"])
        self.assertTrue(all(f["ok"] for f in self.res.forward["fits"]), self.res.forward["fits"])

    def test_ivs_and_gammas_are_recovered(self):
        for r in self.res.rows:
            c = r.contract
            if r.iv_source != "quote":
                # refused only where the price can't pin the vol: half a cent / vega > 2 vol points
                vega = r.carry[1] * r.carry[0] * self.res.spot * math.sqrt(r.t_years) * pricing.norm_pdf(
                    (math.log(r.carry[0] * self.res.spot / c.strike) + 0.5 * vol(c.strike) ** 2 * r.t_years)
                    / (vol(c.strike) * math.sqrt(r.t_years)))
                self.assertGreater(pricing.QUOTE_TOL / vega, pricing.QUOTE_MAX_VOL_ERR * 0.5, c.symbol)
                self.assertEqual((r.iv_source, r.iv), ("vendor", 0.33))
                continue
            self.assertLess(abs(r.iv - vol(c.strike)), 1e-4, c.symbol)   # mids are exact
            f, df = S * math.exp((R - Q) * r.t_years), math.exp(-R * r.t_years)
            want = pricing.bsm_gamma(S, c.strike, r.t_years, R, Q, r.iv) * (S / self.res.spot) ** 2  # per reference point
            self.assertLess(abs(r.gamma / want - 1), 1e-6, c.symbol)
            self.assertLess(abs(r.carry[1] / df - 1), 1e-6 if r.t_years * 365 >= 30 else 1e-12)
            self.assertLess(abs(r.carry[0] * self.res.spot / f - 1), 1e-6)
        self.assertEqual(self.res.forward["old_path"], 0)
        src = self.res.forward["iv_source"]
        self.assertGreater(src["quote"] / sum(src.values()), 0.9)
        self.assertEqual(set(src), {"quote", "vendor"})

    def test_the_profile_at_the_reference_equals_the_net(self):
        mid = self.res.profile[len(self.res.profile) // 2]
        self.assertLess(abs(mid[0] / self.res.spot - 1), 1e-12)
        self.assertLess(abs(mid[1] - self.res.totals["net"]), 1e-9 * self.res.totals["gross"])

    def test_the_profile_is_the_bsm_profile_when_the_carry_is_true(self):
        # the same rows priced by BSM with the true r, q around the true spot: identical profile shape
        res = self.res
        for p, v in res.profile[::20]:
            sp = p * S / res.spot
            want = sum(r.sign * r.contract.open_interest * r.contract.multiplier
                       * pricing.bsm_gamma(sp, r.contract.strike, r.t_years, R, Q, r.iv) for r in res.rows)
            want *= engine.unit_scale(CFG.unit, p) * (S / res.spot) ** 2
            self.assertLess(abs(v - want), 2e-3 * max(abs(want), 1e-9) + 1e-9 * res.totals["gross"])

    def test_etf_contracts_and_failed_expiries_keep_the_old_path_and_say_so(self):
        res = engine.compute(chain(etf=True, n=1), CFG, ASOF)              # 3 strikes per expiry: no fit
        self.assertGreater(res.forward["old_path"], 0)
        self.assertTrue(any("old rate/dividend path" in w for w in res.warnings))
        self.assertIn("quoted price", res.forward["reference_source"])
        self.assertEqual(res.spot, S + 40.0)

    def test_a_quote_failing_v5_takes_the_vendor_iv(self):
        e = (EXPS[1][0], EXPS[1][1], S + 25 * 3)
        res = engine.compute(chain(wide={e}), CFG, ASOF)
        rows = [r for r in res.rows if r.contract.strike == e[2] and r.contract.root == e[0]
                and r.contract.expiration.date() == e[1]]
        self.assertTrue(rows)
        self.assertTrue(all(r.iv == 0.33 for r in rows))
        self.assertEqual(res.forward["iv_source"]["vendor"], self.res.forward["iv_source"]["vendor"] + len(rows))

    def test_without_a_same_day_expiry_the_nearest_forward_is_carried_back(self):
        no_today = chain()
        no_today.contracts = [c for c in no_today.contracts if c.expiration.date() != date(2026, 12, 7)]
        res = engine.compute(no_today, CFG, ASOF)
        self.assertIn("carried back", res.forward["reference_source"])
        self.assertLess(abs(res.spot - S), 0.01)                           # the true spot, not the quoted S + 40

    def test_switched_off_nothing_changes(self):
        off = engine.compute(chain(), engine.EngineConfig(max_dte=60), ASOF)
        self.assertIsNone(off.forward)
        self.assertEqual(off.spot, S + 40.0)
        self.assertTrue(all(r.carry is None for r in off.rows))


if __name__ == "__main__":
    unittest.main()
