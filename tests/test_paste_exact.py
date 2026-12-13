"""The TradingView indicator's "Snapshot factor" mode draws every level on the same tick as the site (verify-all F5,
13 Dec 2026). The paste carried the factor to 6 decimals and prices to 2, the site mapped unrounded prices with the full
factor and rounded ties to the even tick, so 2.75% of NQ and 1.21% of ES levels landed one tick apart.

Pine's side is written here from the indicator's own source (pine/nq_es_gex_levels.pine, mapP): v = p * fac + off,
then math.round_to_mintick(v), the nearest tick with a tie rounding up. Tolerance: none (the same tick, every draw)."""
import math
import random
import unittest
from datetime import datetime, timezone

from gexsys.export import parse_payload, pine_payload
from gexsys.mapping import FUTURES, MappingContext, round_to_tick

T = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)
CASES = {"NQ": ("NDX", 26000.0, 2500.0), "ES": ("SPX", 7000.0, 600.0)}


def pine(p_str: str, fac_str: str, off_str: str, tick: float) -> float:
    v = float(p_str) * float(fac_str) + float(off_str)
    return math.floor(v / tick + 0.5) * tick                  # math.round_to_mintick: a tie rounds up


def paste_of(market, source, ctx, zg):
    s = {"asof": T.isoformat(), "ref_price": 100.0, "net": 1.0, "regime": "POSITIVE", "status": "OK", "zero_gamma": zg}
    return parse_payload(pine_payload(s, market, source, "ratio", factor=ctx.factor, offset=ctx.offset, provider="TRADIER"))


class SameTick(unittest.TestCase):
    def test_every_level_lands_on_the_site_s_tick(self):
        rng = random.Random(20261213)
        for market, (source, mid, spread) in CASES.items():
            tick, bad = FUTURES[market].tick_size, []
            for _ in range(4000):
                src = round(mid + rng.uniform(-spread, spread), 2)
                ctx = MappingContext(market, source, "ratio", round(src * rng.uniform(1.0, 1.02), 2), T, src, T)
                p = rng.choice([round(src + rng.uniform(-spread, spread)), src + rng.uniform(-spread, spread)])
                d = paste_of(market, source, ctx, p)
                # an offset of 0 is left out of the paste; Pine reads it as nz(off), 0
                if pine(d["zg"], d["fac"], d.get("off", "0"), tick) != round_to_tick(ctx.map_price(p), tick):
                    bad.append((ctx.futures_price, src, p))
            self.assertEqual(bad, [], f"{market}: {len(bad)} of 4000 levels a tick apart from the site")

    def test_the_offset_method_lands_on_the_same_tick(self):
        # the verifier's case (13 Dec 2026): a draft of this change commented the `off` token out of the paste
        ctx = MappingContext("NQ", "NDX", "offset", 26400.00, T, 26312.85, T)
        s = {"asof": T.isoformat(), "ref_price": 100.0, "net": 1.0, "regime": "POSITIVE", "status": "OK", "zero_gamma": 26500.0}
        d = parse_payload(pine_payload(s, "NQ", "NDX", "offset", factor=ctx.factor, offset=ctx.offset, provider="TRADIER"))
        self.assertEqual(d["off"], "87.1500")
        self.assertEqual(pine(d["zg"], "1", d["off"], 0.25), round_to_tick(ctx.map_price(26500.0), 0.25))      # 26587.25

    def test_a_tie_rounds_up_as_in_pine(self):
        self.assertEqual(round_to_tick(26000.125, 0.25), 26000.25)       # Python's round() gave 26000.0
        self.assertEqual(round_to_tick(26000.375, 0.25), 26000.5)
        self.assertEqual(round_to_tick(26000.1, 0.25), 26000.0)

    def test_the_paste_carries_the_site_s_factor(self):
        ctx = MappingContext("NQ", "NDX", "ratio", 26493.25, T, 26312.85, T)
        self.assertEqual(float(paste_of("NQ", "NDX", ctx, 26000.0)["fac"]), ctx.factor)
        self.assertEqual(ctx.factor, round(26493.25 / 26312.85, 9))

    def test_the_old_rule_put_levels_a_tick_apart(self):
        # the defect this fixes, measured the same way: 6-decimal factor, unrounded prices, ties to even
        rng, bad = random.Random(20261213), 0
        for _ in range(4000):
            src = round(26000 + rng.uniform(-2500, 2500), 2)
            f = round(src * rng.uniform(1.0, 1.02), 2) / src
            p = src + rng.uniform(-2500, 2500)
            bad += pine(f"{p:.2f}", f"{f:.6f}", "0", 0.25) != round(round(p * f / 0.25) * 0.25, 10)
        self.assertGreater(bad, 40)


if __name__ == "__main__":
    unittest.main()
