"""gexsys/clock.py: the charm clock (notes/bands-charm/math.md). Tolerances fixed before the first run."""
import math
import sys
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gexsys import clock as K, engine, marketcal, pricing  # noqa: E402
from gexsys.models import OptionType  # noqa: E402
from gexsys.providers.synthetic import make_chain  # noqa: E402

NY = marketcal.NY


def et(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=NY)


def hm(xs):
    return [x.astimezone(NY).strftime("%H:%M") for x in xs]


class Horizons(unittest.TestCase):
    def test_a_normal_day(self):
        self.assertEqual(hm(K.horizons(et(2026, 12, 9, 10, 5))),
                         ["10:35", "11:00", "12:00", "13:00", "14:00", "15:00", "15:45", "15:59"])

    def test_before_the_open_starts_at_the_open(self):
        self.assertEqual(hm(K.horizons(et(2026, 12, 9, 6, 0))),
                         ["10:00", "11:00", "12:00", "13:00", "14:00", "15:00", "15:45", "15:59"])

    def test_an_early_close(self):                    # the day after Thanksgiving 2026 closes at 1:00 PM ET
        self.assertEqual(hm(K.horizons(et(2026, 11, 27, 10, 5))), ["10:35", "11:00", "12:00", "12:45", "12:59"])

    def test_late_in_the_day_and_after_the_close(self):
        self.assertEqual(hm(K.horizons(et(2026, 12, 9, 15, 50))), ["15:59"])
        self.assertEqual(K.horizons(et(2026, 12, 9, 15, 59)), [])
        self.assertEqual(K.horizons(et(2026, 12, 9, 17, 0)), [])
        self.assertEqual(K.horizons(et(2026, 12, 12, 11, 0)), [])     # a Saturday


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snap = make_chain("SPX", dtes=(0, 1, 3, 7, 14), n_strikes=30)
        cls.cfg = engine.EngineConfig(recompute_greeks="always")
        cls.res = engine.compute(cls.snap, cls.cfg)


class AtNow(Base):
    def test_rows_at_now_are_the_engines(self):
        rows = K.rows_at(self.res, self.snap, self.cfg, self.res.asof)
        self.assertEqual(len(rows), len([r for r in self.res.rows if r.iv]))
        for a, b in zip(rows, [r for r in self.res.rows if r.iv]):
            self.assertEqual(a.gamma, b.gamma)                   # bit for bit: the same function, the same inputs
            self.assertEqual(a.exposure, b.exposure)

    def test_clock_at_now_is_the_snapshot(self):
        c = K.clock(self.res, self.snap, self.cfg, at=[self.res.asof])
        h = c["horizons"][0]
        self.assertEqual(h["zero_gamma"], self.res.zero_gamma)
        self.assertEqual(h["net"], self.res.totals["net"])


class Decay(Base):
    def test_an_expired_contract_drops_out(self):
        first = min(r.contract.expiration for r in self.res.rows)
        rows = K.rows_at(self.res, self.snap, self.cfg, first)
        self.assertTrue(rows)
        self.assertTrue(all(r.contract.expiration > first for r in rows))

    def test_gamma_gathers_at_the_money_into_expiry(self):
        s = self.res.spot
        zero = [r for r in self.res.rows if r.dte < 1 and r.iv]
        atm = min(zero, key=lambda r: abs(r.contract.strike - s))
        far = max((r for r in zero if abs(r.contract.strike - s) > 0.01 * s), key=lambda r: -abs(r.contract.strike - s))
        late = atm.t_years / 4
        self.assertGreater(K.gamma_at(atm, s, late, self.snap), atm.gamma)
        self.assertLess(K.gamma_at(far, s, late, self.snap), far.gamma)

    def test_clock_levels_and_pin(self):
        asof = self.res.asof
        hs = K.horizons(asof)
        cw = self.res.by_strike and max(self.res.by_strike, key=lambda k: abs(self.res.by_strike[k]["call"]))
        c = K.clock(self.res, self.snap, self.cfg, levels={"CW": cw}, sigma=0.01 * self.res.spot)
        self.assertEqual(c["status"], "ok")
        self.assertEqual([h["t"] for h in c["horizons"]], [h.isoformat() for h in hs])
        self.assertTrue(all("CW" in h["levels"] for h in c["horizons"]))
        self.assertIsNotNone(c["pin_candidate"])
        self.assertLessEqual(abs(c["pin_candidate"] - self.res.spot), 0.005 * self.res.spot)

    def test_levels_of_names_the_summary_levels(self):
        from gexsys import levels
        sm = levels.summarize(self.res)
        lv = K.levels_of(sm)
        self.assertEqual(lv["CW"], sm["call_wall"]["price"])
        sm["extras"] = {"nearest": {"ranked": {"call": [{"price": 5850.0}, {"price": 5900.0}], "put": [{"price": 5700.0}],
                                               "abs": [{"price": 5800.0}]}, "zero_gamma": {"price": 5790.0}}}
        lv = K.levels_of(sm)                          # the ladder's names: the nearest expiry's ranking (session.key_levels)
        self.assertEqual((lv["C1"], lv["C2"], lv["P1"], lv["Ab1"]), (5850.0, 5900.0, 5700.0, 5800.0))
        self.assertNotIn("flip", lv)
        self.assertNotIn("C3", lv)
        c = K.clock(self.res, self.snap, self.cfg, levels=lv, at=[self.res.asof])
        got = c["horizons"][0]["levels"]                # at now: no change; a strike with no gamma reads None, never a %
        self.assertTrue(all(v == 0.0 for k, v in got.items() if K._strength(self.res.rows, lv[k], K.band_width(self.res.spot))), got)
        self.assertTrue(all(v is None for k, v in got.items() if not K._strength(self.res.rows, lv[k], K.band_width(self.res.spot))), got)

    def test_after_the_close_it_says_so(self):
        c = K.clock(self.res, self.snap, self.cfg, at=[])
        self.assertEqual((c["status"], c["reason"]), ("unavailable", "the session is over"))


def delta_bsm(s, k, t, r, q, v, call):
    return pricing.bsm_delta(s, k, t, r, q, v, call)


class Charm(unittest.TestCase):
    """charm = d(delta)/d(calendar time) per year = -(delta(T) - delta(T - dt)) / dt as T shrinks; rel 1e-4."""
    DT = 1e-7

    def fd(self, delta_of_t, t):
        return (delta_of_t(t - self.DT) - delta_of_t(t)) / self.DT

    def close(self, a, b):
        self.assertLessEqual(abs(a - b), 1e-4 * max(abs(b), 1e-9), (a, b))

    def test_bsm(self):
        for call in (True, False):
            args = (7200.0, 7250.0, 0.02, 0.04, 0.013, 0.18)
            fd = self.fd(lambda t: delta_bsm(args[0], args[1], t, args[3], args[4], args[5], call), args[2])
            self.close(pricing.bsm_charm(args[0], args[1], args[2], args[3], args[4], args[5], call), fd)

    def test_black76_is_bsm_with_q_equal_r(self):
        for call in (True, False):
            f, k, t, r, v = 7250.0, 7300.0, 0.03, 0.04, 0.2
            d = lambda tt: math.exp(-r * tt) * (pricing.norm_cdf(self.d1(f, k, tt, v)) - (0 if call else 1))
            self.close(pricing.bsm_charm(f, k, t, r, r, v, call), self.fd(d, t))

    @staticmethod
    def d1(f, k, t, v):
        return (math.log(f / k) + 0.5 * v * v * t) / (v * math.sqrt(t))

    def test_the_forward_path_with_its_carry(self):
        snap = make_chain("SPX", dtes=(3,), n_strikes=4)
        res = engine.compute(snap, engine.EngineConfig(recompute_greeks="always"))
        r0 = next(r for r in res.rows if r.iv)
        ct, df, t = math.exp(0.03 * r0.t_years), math.exp(-0.04 * r0.t_years), r0.t_years
        row = replace(r0, carry=(ct, df))
        s, k, v, call = res.spot, r0.contract.strike, r0.iv, r0.contract.option_type == OptionType.CALL

        def delta(tt):                               # delta wrt S of an option on F = c_T S, discounted by DF
            c, d = ct ** (tt / t), df ** (tt / t)
            n = pricing.norm_cdf(self.d1(c * s, k, tt, v))
            return d * c * (n if call else n - 1)
        self.close(K.charm_at(row, s, t, snap), self.fd(delta, t))

    def test_flow_units(self):
        snap = make_chain("SPX", dtes=(1,), n_strikes=2)
        res = engine.compute(snap, engine.EngineConfig(recompute_greeks="always"))
        c = K.clock(res, snap, engine.EngineConfig(recompute_greeks="always"), at=[res.asof])
        want = sum(r.sign * r.contract.open_interest * r.contract.multiplier * res.spot
                   * K.charm_at(r, res.spot, r.t_years, snap) for r in res.rows if r.iv) * 3600 / engine.YEAR_SECONDS
        self.assertAlmostEqual(c["horizons"][0]["flow_per_hour"], want, delta=1e-9 * abs(want))


if __name__ == "__main__":
    unittest.main()
