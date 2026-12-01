"""Today's live smiles (gexsys/livevol.py): synthetic trades drawn from a known smile, never LSE data (local only).

Each synthetic trade is priced with the engine's BSM at the true IV, so LSE's iv and our own from the price agree,
as they did on the live check of 2026-12-01 (median gap 0.005-0.14 vol points over 89-553 trades per underlying)."""
import math
import unittest
from datetime import date, datetime, timedelta, timezone

from gexsys import livevol as LV, marketcal, pricing, smile as S

UTC = timezone.utc
R, Q = 0.04, 0.0
DAY = date(2026, 12, 1)                                     # a Tuesday
NOW = datetime(2026, 12, 1, 19, 30, tzinfo=UTC)             # 14:30 ET


def truth(x):
    return 0.20 - 0.30 * x + 1.2 * x * x


def ticks_for(root, ed, s0, step, now=NOW, span=0.04, level=1.0, minutes=25, iv=None, price_shift=0.0, start=None):
    """{symbol: tick} OTM every `step` across +-span, traded within the last `minutes` before now at the true IV."""
    exp = marketcal.option_expiry_time(ed, root)
    out, k, i = {}, s0 * (1 - span), 0
    while k <= s0 * (1 + span):
        when = (start or now) - timedelta(minutes=1 + (i * 7) % minutes)
        t = (exp - when).total_seconds() / S.YEAR_S
        f = s0 * math.exp((R - Q) * t)
        call = k >= f
        v = level * truth(math.log(k / f) / math.sqrt(t))
        kk = round(k, 2)
        sym = f"{root}{ed:%y%m%d}{'C' if call else 'P'}{int(round(kk * 1000)):08d}"
        out[sym] = {"ts": when.isoformat(), "price": round(pricing.bsm_price(s0, kk, t, R, Q, v, call), 2) + price_shift,
                    "volume": 1, "iv": v if iv is None else iv, "underlying_price": s0, "_rx": when}
        k += step
        i += 1
    return out


def build(ticks, roots=("SPXW", "SPX"), now=NOW):
    return LV.build(ticks, roots, now, R, Q, lambda e: 0.18)


class Symbols(unittest.TestCase):
    def test_every_root_parses(self):
        for sym, want in (("SPXW261201C07410000", ("SPXW", date(2026, 12, 1), "C", 7410.0)),
                          ("NDXP261218P27000000", ("NDXP", date(2026, 12, 18), "P", 27000.0)),
                          ("SPX261218C07400000", ("SPX", date(2026, 12, 18), "C", 7400.0)),
                          ("NDX261218P26500000", ("NDX", date(2026, 12, 18), "P", 26500.0)),
                          ("QQQ261202C00668500", ("QQQ", date(2026, 12, 2), "C", 668.5)),
                          ("SPY261202P00739000", ("SPY", date(2026, 12, 2), "P", 739.0))):
            self.assertEqual(LV.parse_symbol(sym), want)

    def test_bad_symbols_are_none(self):
        for sym in ("", None, "SPXW 261201C07410000", "SPXW261301C07410000", "SPXW261201X07410000", "QQQ", "spy261202P00739000"):
            self.assertIsNone(LV.parse_symbol(sym), sym)

    def test_the_symbol_is_occs_own(self):
        # gexsys/providers/occ.py _contracts writes the same string: the join with open interest needs no mapping
        ed, k = date(2026, 12, 1), 7410.0
        self.assertEqual(f"SPXW{ed:%y%m%d}C{int(round(k * 1000)):08d}", "SPXW261201C07410000")


class Recovery(unittest.TestCase):
    def test_a_known_smile_comes_back_for_today_and_later(self):
        ticks = {**ticks_for("SPXW", DAY, 7400, 5), **ticks_for("SPXW", date(2026, 12, 3), 7400, 5)}
        ls = build(ticks)
        self.assertEqual(len(ls.fits), 2)
        for exp, f in ls.fits.items():
            self.assertEqual(f.window, "last hour")             # the recent window (30 minutes here) was enough
            for x in (-0.15, -0.05, 0.0, 0.05, 0.1):
                if f.xs[0] <= x <= f.xs[-1]:
                    self.assertAlmostEqual(f.iv(x), truth(x), delta=0.004, msg=(exp, x))
        self.assertLess(ls.gap_median_pts, 0.5)
        self.assertEqual(ls.dropped_gap, 0)
        zero = marketcal.option_expiry_time(DAY, "SPXW")
        self.assertIn(zero, ls.fits)                            # 0DTE kept, unlike smile.points

    def test_the_contract_iv_is_the_fit_at_its_moneyness_now(self):
        ls = build(ticks_for("SPXW", date(2026, 12, 3), 7400, 5))
        exp = marketcal.option_expiry_time(date(2026, 12, 3), "SPXW")
        t0 = (exp - NOW).total_seconds() / S.YEAR_S
        for k in (7300, 7400, 7500):
            x0 = S.moneyness(k, 7400, t0, R, Q)
            self.assertAlmostEqual(ls.iv(exp, k, 7400, NOW), ls.fits[exp].iv(x0), places=12)


class Filters(unittest.TestCase):
    def test_trades_before_the_open_or_after_now_are_not_used(self):
        before = ticks_for("SPXW", date(2026, 12, 3), 7400, 5, start=marketcal.rth_open_dt(DAY))
        ls = build(before)
        self.assertEqual((ls.contracts, ls.rows, ls.fits), (0, 0, {}))
        later = ticks_for("SPXW", date(2026, 12, 3), 7400, 5, start=NOW + timedelta(minutes=30))
        self.assertEqual(build(later).contracts, 0)

    def test_null_or_out_of_bounds_ivs_are_dropped(self):
        for bad in ("null", "x", 0.02, 3.5, float("nan")):
            ticks = ticks_for("SPXW", date(2026, 12, 3), 7400, 5, iv=bad)
            if bad == "null":
                ticks = {k: dict(t, iv=None) for k, t in ticks.items()}
            ls = build(ticks)
            self.assertEqual((ls.rows, ls.fits), (0, {}), bad)

    def test_the_last_15_minutes_before_expiry_are_not_used(self):
        close = marketcal.rth_close_dt(DAY)
        late = close - timedelta(minutes=10)
        ls = build(ticks_for("SPXW", DAY, 7400, 5, now=late, minutes=4), now=late)     # traded 11-14 min before
        self.assertEqual((ls.rows, ls.fits), (0, {}))
        self.assertGreater(ls.contracts, 0)                     # counted as traded, not fitted

    def test_a_price_that_disagrees_with_the_iv_is_dropped_and_counted(self):
        good = ticks_for("SPXW", date(2026, 12, 3), 7400, 5)
        bad_sym = sorted(good)[len(good) // 2]
        good[bad_sym] = dict(good[bad_sym], iv=good[bad_sym]["iv"] + 0.08)
        ls = build(good)
        self.assertEqual(ls.dropped_gap, 1)
        self.assertEqual(ls.rows, len(good) - 1)

    def test_other_roots_are_left_alone(self):
        ls = build(ticks_for("QQQ", date(2026, 12, 3), 668, 1))
        self.assertEqual(ls.contracts, 0)


class Base:
    """yesterday's surface: one fit per expiry, flat at `level` (a stand-in for smile.Surface)."""

    def __init__(self, fits):
        self.fits = fits
        self.asked = []

    def iv(self, expiry, k, s0, now):
        self.asked.append(expiry)
        f = self.fits.get(expiry)
        return f.iv(0.0) if f else None


def flat(exp, v):
    return S.Fit(exp, "session", [-1.0, 1.0], [v, v], 10, 0.0, 0.0, lambda x: v + 0.1 * x)


class Rules(unittest.TestCase):
    E3 = marketcal.option_expiry_time(date(2026, 12, 3), "SPXW")
    E10 = marketcal.option_expiry_time(date(2026, 12, 10), "SPXW")
    E0 = marketcal.option_expiry_time(DAY, "SPXW")

    def test_a_stale_fit_gives_way_to_yesterdays(self):
        old = NOW - timedelta(minutes=45)
        ls = build(ticks_for("SPXW", date(2026, 12, 3), 7400, 5, start=old, minutes=10))
        self.assertIn(self.E3, ls.fits)
        base = Base({self.E3: flat(self.E3, 0.33)})
        self.assertAlmostEqual(ls.iv(self.E3, 7400, 7400, NOW, base), 0.33)
        self.assertEqual(base.asked, [self.E3])

    def test_at_the_money_trades_move_yesterdays_shape_to_todays_level(self):
        ls = LV.LiveSmile({}, {}, {self.E10: (0.24, 5, NOW - timedelta(minutes=3))}, R, Q)
        base = Base({self.E10: flat(self.E10, 0.20)})
        t0 = (self.E10 - NOW).total_seconds() / S.YEAR_S
        x0 = S.moneyness(7500, 7400, t0, R, Q)
        self.assertAlmostEqual(ls.iv(self.E10, 7500, 7400, NOW, base), (0.20 + 0.1 * x0) * 0.24 / 0.20, places=12)
        stale = LV.LiveSmile({}, {}, {self.E10: (0.24, 5, NOW - timedelta(minutes=40))}, R, Q)
        self.assertAlmostEqual(stale.iv(self.E10, 7400, 7400, NOW, base), 0.20)

    def test_todays_expiry_without_its_own_fit_uses_todays_neighbours_or_nothing(self):
        ls = build(ticks_for("SPXW", date(2026, 12, 3), 7400, 5))
        base = Base({self.E0: flat(self.E0, 0.5)})
        v = ls.iv(self.E0, 7400, 7400, NOW, base)
        self.assertAlmostEqual(v, ls.fits[self.E3].iv(S.moneyness(7400, 7400, (self.E0 - NOW).total_seconds() / S.YEAR_S, R, Q)))
        self.assertEqual(base.asked, [])                         # yesterday's 1DTE is never today's 0DTE
        self.assertIsNone(LV.LiveSmile({}, {}, {}, R, Q).iv(self.E0, 7400, 7400, NOW, base))

    def test_without_yesterdays_smile_later_expiries_take_todays_fits(self):
        ls = build(ticks_for("SPXW", date(2026, 12, 3), 7400, 5))
        self.assertIsNotNone(ls.iv(self.E10, 7400, 7400, NOW, None))
        self.assertIsNone(ls.iv(self.E3, 7400, 7400, self.E3 + timedelta(seconds=1)))


class Calendar(unittest.TestCase):
    def test_an_early_close_ends_today_at_13_00_and_the_last_minute_is_finite(self):
        fri = date(2026, 11, 27)                                # the day after Thanksgiving: closes 13:00 ET
        close = marketcal.rth_close_dt(fri)
        self.assertEqual(close.astimezone(marketcal.NY).hour, 13)
        at = close - timedelta(minutes=20)
        ls = build(ticks_for("SPXW", fri, 7400, 5, now=at, minutes=4), now=at)
        exp = marketcal.option_expiry_time(fri, "SPXW")
        self.assertEqual(exp, close)
        self.assertIn(exp, ls.fits)
        last = close - timedelta(minutes=1)
        v = ls.iv(exp, 7400, 7400, last)
        self.assertTrue(v and math.isfinite(v))
        g = pricing.model_gamma(7400, 7400, (exp - last).total_seconds() / S.YEAR_S, R, Q, v, False)
        self.assertTrue(math.isfinite(g))

    def test_an_am_settled_monthly_is_gone_at_the_open(self):
        third = marketcal.third_friday(2026, 12)
        exp = marketcal.option_expiry_time(third, "SPX")
        self.assertLessEqual(exp, marketcal.rth_open_dt(third))   # SPX monthlies settle at the open: no 0DTE
        self.assertGreater(marketcal.option_expiry_time(third, "SPXW"), exp)

    def test_a_dst_day_uses_the_new_utc_offset(self):
        d = date(2026, 11, 2)                                   # the Monday after the switch to EST
        self.assertEqual(marketcal.rth_open_dt(d).astimezone(UTC).hour, 14)
        now = datetime(2026, 11, 2, 19, 0, tzinfo=UTC)
        ls = build(ticks_for("SPXW", date(2026, 11, 4), 7400, 5, now=now), now=now)
        self.assertEqual(len(ls.fits), 1)


if __name__ == "__main__":
    unittest.main()
