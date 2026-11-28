"""Properties the engine must keep on any chain (GEX PRO 1.0, decision 005 claim 1). Random small chains with a fixed
seed, at least 500 draws per property; every tolerance is written next to its check, fixed before the first run
(one exception, the zero-gamma cell bound, says why at its check). No network."""
import decimal
import math
import random
import unittest
from datetime import date, datetime, timedelta, timezone


from gexsys import marketcal, pricing, smile
from gexsys.engine import POSITIONING_MODELS, UNITS, YEAR_SECONDS, EngineConfig, compute, convert_units, \
    find_crossings
from gexsys.levels import summarize
from gexsys.models import SourceKind
from tests.util import ASOF, chain, contract

SEED = 20261128
N = 500
REL = 1e-12          # sums that only change the order of float additions, or multiply by an exact factor


def draw(rnd, spot=None, futures=False):
    """A chain of 2-3 expiries x 2-4 strikes, a call and a put at each (same IV: one smile point), strikes within 6%
    of the price so the far-from-price guard never trips. OI may be 0 on one side."""
    spot = spot or rnd.choice([rnd.uniform(50, 800), rnd.uniform(4000, 30000)])
    out = []
    for days in sorted(rnd.sample([1.3, 2.0, 4.5, 7.0, 13.0, 30.0, 44.0], rnd.randint(2, 3))):
        for k in sorted({round(spot * rnd.uniform(0.94, 1.06), 2) for _ in range(rnd.randint(2, 4))}):
            iv = rnd.uniform(0.08, 0.6)
            for typ in "CP":
                oi = 0.0 if rnd.random() < 0.08 else float(rnd.randint(1, 5000))
                out.append(contract(k, typ, oi=oi, iv=iv, days=days))
    return chain(out, spot=spot, rate=rnd.uniform(0, 0.05), q=0.0 if futures else rnd.uniform(0, 0.02),
                 kind=SourceKind.FUTURES if futures else SourceKind.INDEX)


def rebuild(snap, contracts=None, spot=None):
    c = chain(snap.contracts if contracts is None else contracts, spot=snap.spot if spot is None else spot,
              rate=snap.rate, q=snap.div_yield, kind=snap.source_kind)
    return c


def scaled(c, oi=1.0, k=1.0, swap=False):
    typ = c.option_type.value
    if swap:
        typ = "P" if typ == "C" else "C"
    return contract(c.strike * k, typ, oi=c.open_interest * oi, iv=c.iv, exp=c.expiration)


def run(snap, **kw):
    return compute(snap, EngineConfig(**kw), ASOF)


def levels(res):
    lv = summarize(res)
    return {n: (lv[n] or {}).get("price") for n in ("call_wall", "put_wall", "abs_gamma", "max_positive",
                                                    "max_negative")}


def close(a, b, rel=REL, scale=1.0):
    return abs(a - b) <= rel * max(abs(a), abs(b), scale)


def own_profile(snap, p):
    """The modeled net exposure at price p, recomputed here from the contracts (sticky strike, conventional signs,
    usd_per_1pct): shares only the raw chain with gexsys.engine.gamma_profile."""
    fut = snap.source_kind == SourceKind.FUTURES
    tot = 0.0
    for c in snap.contracts:
        if not c.open_interest:
            continue
        t = (c.expiration - ASOF).total_seconds() / (365 * 86400)
        q = snap.rate if fut else snap.div_yield
        vs = c.iv * math.sqrt(t)
        d1 = (math.log(p / c.strike) + (snap.rate - q + c.iv * c.iv / 2) * t) / vs
        g = math.exp(-q * t) * math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi) / (p * vs)
        tot += (1 if c.option_type.value == "C" else -1) * c.open_interest * g * c.multiplier * p * p * 0.01
    return tot


class Linearity(unittest.TestCase):
    def test_open_interest_times_k_scales_every_exposure_and_keeps_every_level(self):
        rnd = random.Random(SEED)
        for i in range(N):
            snap, m = draw(rnd), rnd.choice([0.5, 2.0, 3.0, 7.25, 1000.0])
            a = run(snap)
            b = run(rebuild(snap, [scaled(c, oi=m) for c in snap.contracts]))
            self.assertEqual(a.status, b.status, i)
            for key in ("net", "call", "put", "gross"):
                self.assertTrue(close(b.totals[key], m * a.totals[key], scale=a.totals["gross"]), (i, key))
            for k, v in a.by_strike.items():
                self.assertTrue(close(b.by_strike[k]["net"], m * v["net"], scale=a.totals["gross"]), (i, k))
            self.assertEqual(levels(a), levels(b), i)
            if a.zero_gamma is None:
                self.assertIsNone(b.zero_gamma, i)
            else:                                   # the profile is multiplied by m: the same crossing to 1e-9
                self.assertAlmostEqual(b.zero_gamma, a.zero_gamma, delta=1e-9 * snap.spot, msg=i)


class Absolute(unittest.TestCase):
    def test_the_net_is_the_textbook_sum(self):
        # net GEX in usd_per_1pct = sum of sign x OI x gamma x multiplier x S^2 / 100, recomputed here (own_profile)
        rnd = random.Random(SEED + 14)
        for i in range(N):
            snap = draw(rnd)
            res = run(snap)
            self.assertTrue(close(res.totals["net"], own_profile(snap, snap.spot), 1e-9, res.totals["gross"]), i)
            for p, v in res.profile[::20]:
                self.assertTrue(close(v, own_profile(snap, p), 1e-9, res.totals["gross"]), (i, p))

    def test_the_sign_table(self):
        self.assertEqual({k: v[:2] for k, v in POSITIONING_MODELS.items()},
                         {"conventional": (1, -1), "dealer_short_all": (-1, -1), "dealer_long_all": (1, 1)})


class Additivity(unittest.TestCase):
    def test_the_exposure_of_two_chains_together_is_the_sum_by_strike(self):
        rnd = random.Random(SEED + 1)
        for i in range(N):
            snap = draw(rnd)
            cs = list(snap.contracts)
            rnd.shuffle(cs)
            cut = rnd.randint(1, len(cs) - 1)
            a, b = run(rebuild(snap, cs[:cut])), run(rebuild(snap, cs[cut:]))
            u = run(snap)
            if "UNAVAILABLE" in (a.status, b.status):     # a half with no open interest left
                continue
            for key in ("net", "call", "put", "gross"):
                self.assertTrue(close(u.totals[key], a.totals[key] + b.totals[key], 1e-12, u.totals["gross"]),
                                (i, key))
            for k, v in u.by_strike.items():
                parts = a.by_strike.get(k, {}).get("net", 0.0) + b.by_strike.get(k, {}).get("net", 0.0)
                self.assertTrue(close(v["net"], parts, 1e-12, u.totals["gross"]), (i, k))
            pa, pb = dict(a.profile), dict(b.profile)
            for p, v in u.profile:                       # the same grid (same price): the profile adds too
                self.assertTrue(close(v, pa[p] + pb[p], 1e-12, max(abs(x) for _, x in u.profile)), (i, p))


class Scale(unittest.TestCase):
    def test_price_and_strikes_times_lambda_move_every_level_by_lambda(self):
        rnd = random.Random(SEED + 2)
        for i in range(N):
            snap, lam = draw(rnd), rnd.choice([0.1, 0.5, 2.0, 10.0, 3.7])
            a = run(snap)
            b = run(rebuild(snap, [scaled(c, k=lam) for c in snap.contracts], spot=snap.spot * lam))
            la, lb = levels(a), levels(b)
            for n, p in la.items():
                if p is None:
                    self.assertIsNone(lb[n], (i, n))
                else:                                       # strikes are multiplied by lam: a float product
                    self.assertTrue(close(lb[n], lam * p, 1e-12), (i, n, lb[n], lam * p))
            if a.zero_gamma is None:
                self.assertIsNone(b.zero_gamma, i)
            else:
                self.assertTrue(close(b.zero_gamma, lam * a.zero_gamma, 1e-9), (i, b.zero_gamma, lam * a.zero_gamma))
            # usd_per_1pct = gamma * S^2 / 100 is scale-free: gamma ~ 1/lam, S^2 ~ lam^2, and the strike count
            # multiplier is 100: the net is lam times larger
            self.assertTrue(close(b.totals["net"], lam * a.totals["net"], 1e-9, a.totals["gross"] * lam), i)

    def test_unit_conversion_round_trips(self):
        rnd = random.Random(SEED + 3)
        units = sorted(UNITS)
        for _ in range(N):
            v, s = rnd.uniform(-1e12, 1e12), rnd.uniform(1, 30000)
            a, b = rnd.choice(units), rnd.choice(units)
            self.assertTrue(close(convert_units(convert_units(v, a, b, s), b, a, s), v, 1e-14))

    def test_each_unit_is_the_same_exposure(self):
        rnd = random.Random(SEED + 4)
        for i in range(N // 5):
            snap = draw(rnd)
            r = {u: run(snap, unit=u) for u in ("usd_per_1pct", "usd_per_point", "delta_per_point")}
            base = r["delta_per_point"].totals["net"]
            for u, res in r.items():
                self.assertTrue(close(convert_units(res.totals["net"], u, "delta_per_point", snap.spot), base,
                                      1e-12, r["delta_per_point"].totals["gross"]), (i, u))
                self.assertEqual(res.zero_gamma is None, r["delta_per_point"].zero_gamma is None, (i, u))


class Positioning(unittest.TestCase):
    def test_swapping_call_and_put_open_interest_acts_as_each_model_says(self):
        rnd = random.Random(SEED + 5)
        for name, (cs, ps, _) in POSITIONING_MODELS.items():
            for i in range(N):
                snap = draw(rnd)
                a = run(snap, positioning=name)
                b = run(rebuild(snap, [scaled(c, swap=True) for c in snap.contracts]), positioning=name)
                # a call and a put at the same strike and IV have the same gamma, so swapping their open interest
                # multiplies each strike's net by (call sign x put sign): flipped when the signs differ
                flip = cs * ps
                for k, v in a.by_strike.items():
                    self.assertTrue(close(b.by_strike[k]["net"], flip * v["net"], 1e-12, a.totals["gross"]),
                                    (name, i, k))
                    self.assertTrue(close(b.by_strike[k]["abs"], v["abs"], 1e-12, a.totals["gross"]), (name, i, k))

    def test_every_model_is_the_conventional_one_with_its_signs(self):
        rnd = random.Random(SEED + 6)
        for i in range(N // 5):
            snap = draw(rnd)
            base = run(snap)
            for name, (cs, ps, _) in POSITIONING_MODELS.items():
                r = run(snap, positioning=name)
                self.assertTrue(close(r.totals["call"], cs * base.totals["call"], 1e-12, base.totals["gross"]))
                self.assertTrue(close(r.totals["put"], -ps * base.totals["put"], 1e-12, base.totals["gross"]))


class Parity(unittest.TestCase):
    def test_call_and_put_gamma_agree_with_the_second_difference_of_each_price(self):
        rnd = random.Random(SEED + 7)
        for _ in range(N):
            s = rnd.uniform(50, 30000)
            k, t = s * rnd.uniform(0.9, 1.1), rnd.uniform(2 / 365, 1.0)
            r, q, vol = rnd.uniform(0, 0.06), rnd.uniform(0, 0.03), rnd.uniform(0.08, 0.8)
            for g, price in ((pricing.bsm_gamma(s, k, t, r, q, vol),
                              lambda call: lambda x: pricing.bsm_price(x, k, t, r, q, vol, call)),
                             (pricing.black76_gamma(s, k, t, r, vol),
                              lambda call: lambda x: pricing.black76_price(x, k, t, r, vol, call))):
                for call in (True, False):
                    fd = pricing.finite_diff_gamma(price(call), s, 1e-4)
                    # central difference: error ~ h^2 gamma'''; rounding ~ eps*price/h^2. 1e-4 relative covers both
                    self.assertTrue(close(fd, g, 1e-4), (s, k, t, vol, call, fd, g))

    def test_the_engine_gives_calls_and_puts_the_same_gamma(self):
        rnd = random.Random(SEED + 8)
        for i in range(N // 5):
            for fut in (False, True):
                snap = draw(rnd, futures=fut)
                g = {}
                for row in run(snap).rows:
                    g.setdefault((row.contract.strike, row.contract.expiration), []).append(row.gamma)
                for key, v in g.items():
                    if len(v) == 2:
                        self.assertEqual(v[0], v[1], (i, fut, key))


class ZeroGamma(unittest.TestCase):
    def test_each_crossing_brackets_a_true_root_and_a_finer_grid_finds_no_other(self):
        rnd = random.Random(SEED + 9)
        checked, worst = 0, 0.0
        for i in range(N):
            snap = draw(rnd)
            res = run(snap)
            fine = find_crossings(run(snap, grid_steps=2 * 201 - 1).profile)
            step = 2 * 0.05 * snap.spot / 200
            for z in res.zero_gamma_crossings:
                # the root of the recomputed profile inside z's grid cell: bisection on own_profile
                lo, hi = z - step, z + step
                flo, fhi = own_profile(snap, lo), own_profile(snap, hi)
                self.assertLess(flo * fhi, 0, (i, z))
                for _ in range(80):
                    mid = (lo + hi) / 2
                    fm = own_profile(snap, mid)
                    lo, hi, flo = (mid, hi, fm) if fm * flo > 0 else (lo, mid, flo)
                # linear interpolation puts z inside the grid cell (0.05% of the price wide) that holds the true root.
                # (1e-6 of the price was the first bound written: wrong, the interpolation error of a curved
                # profile is a fraction of the cell, up to 3e-4 of the price was seen; the cell is the guarantee)
                self.assertLess(abs(z - lo), step, (i, z, lo))
                worst = max(worst, abs(z - lo) / snap.spot)
                # and z is exactly the linear interpolation of the recomputed profile at that cell's grid ends
                g0 = snap.spot * 0.95
                j = min(int((z - g0) / step), 199)
                p0, p1 = g0 + step * j, g0 + step * (j + 1)
                v0, v1 = own_profile(snap, p0), own_profile(snap, p1)
                self.assertTrue(close(z, p0 - v0 * (p1 - p0) / (v1 - v0), 1e-9), (i, z))
                checked += 1
            # the finer grid finds the same crossings, except pairs that fall inside one coarse cell (the profile
            # changes sign twice there, so the coarse grid cannot see it): those are counted, never one alone
            unmatched = [f for f in fine if not any(abs(f - z) < step for z in res.zero_gamma_crossings)]
            self.assertEqual(len(unmatched) % 2, 0, (i, unmatched))
            self.assertEqual(len(fine), len(res.zero_gamma_crossings) + len(unmatched), i)
        self.assertGreater(checked, 100)            # enough draws have a crossing for the check to mean something
        self.assertLess(worst, 5e-4)


class ExpiryEdge(unittest.TestCase):
    def test_gamma_near_expiry_is_finite_and_matches_40_digit_arithmetic(self):
        rnd = random.Random(SEED + 10)
        D = decimal.Decimal
        ctx = decimal.Context(prec=40)
        pi = D("3.141592653589793238462643383279502884197")
        for _ in range(N):
            s = rnd.uniform(50, 30000)
            k, vol = s * rnd.uniform(0.995, 1.005), rnd.uniform(0.05, 1.0)
            r, q = rnd.uniform(0, 0.05), rnd.uniform(0, 0.02)
            for secs in (60, 10, 1):
                t = secs / YEAR_SECONDS
                g = pricing.bsm_gamma(s, k, t, r, q, vol)
                self.assertTrue(math.isfinite(g))
                # the same formula in 40-digit decimal arithmetic (no shared code); the engine floors time at one
                # minute (pricing.MIN_T)
                with decimal.localcontext(ctx):
                    tt, ds, dk, dv, dr, dq = (D(x) for x in (max(t, pricing.MIN_T), s, k, vol, r, q))
                    vs = dv * tt.sqrt()
                    d1 = ((ds / dk).ln() + (dr - dq + dv * dv / 2) * tt) / vs
                    ref = (-dq * tt).exp() * (-d1 * d1 / 2).exp() / (2 * pi).sqrt() / (ds * vs)
                self.assertTrue(close(g, float(ref), 1e-9, 1e-300), (s, k, vol, secs, g, float(ref)))

    def test_a_chain_seconds_from_expiry_gives_no_nan(self):
        rnd = random.Random(SEED + 11)
        for _ in range(N // 5):
            spot = rnd.uniform(4000, 30000)
            cs = [contract(round(spot * rnd.uniform(0.99, 1.01)), typ, oi=1000.0, iv=rnd.uniform(0.05, 0.5),
                           exp=ASOF + timedelta(seconds=rnd.choice([1, 10, 60, 600]))) for typ in "CP" for _ in range(4)]
            res = run(chain(cs, spot=spot))
            vals = [res.totals[k] for k in ("net", "call", "put", "gross")] + [v for _, v in res.profile]
            self.assertTrue(all(math.isfinite(v) for v in vals))


class Smile(unittest.TestCase):
    def test_monotone_input_gives_a_monotone_fit_flat_outside(self):
        rnd = random.Random(SEED + 12)
        for _ in range(N):
            n = rnd.randint(2, 12)
            xs = sorted(rnd.sample(range(-300, 300), n))
            xs = [x / 100 for x in xs]
            ys = sorted(rnd.uniform(0.05, 1.0) for _ in range(n))
            if rnd.random() < 0.5:
                ys = ys[::-1]
            f = smile.pchip(xs, ys)
            vals = [f(xs[0] + (xs[-1] - xs[0]) * j / 400) for j in range(401)]
            up = ys[-1] >= ys[0]
            for a, b in zip(vals, vals[1:]):
                self.assertTrue(b >= a - 1e-12 if up else b <= a + 1e-12)
            for x, y in zip(xs, ys):
                self.assertAlmostEqual(f(x), y, places=12)
            self.assertEqual(f(xs[0] - 1.0), ys[0])
            self.assertEqual(f(xs[-1] + 1.0), ys[-1])

    def test_a_flat_smile_is_a_term_structure_with_no_skew(self):
        # flat fits at each expiry: every strike gets that expiry's vol; between two fits, the total variance is
        # linear in time (the same rule the ATM curve path uses), whatever the strike
        rnd = random.Random(SEED + 13)
        now = datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc)
        for _ in range(N):
            ea, eb = now + timedelta(days=rnd.uniform(1, 10)), now + timedelta(days=rnd.uniform(12, 40))
            va, vb = rnd.uniform(0.08, 0.5), rnd.uniform(0.08, 0.5)
            fits = {e: smile.Fit(e, "last hour", [-1.0, 1.0], [v, v], 0, 0.0, 0.0, f=smile.pchip([-1.0, 1.0], [v, v]))
                    for e, v in ((ea, va), (eb, vb))}
            surf = smile.Surface(fits, rnd.uniform(0, 0.05), rnd.uniform(0, 0.02))
            s0 = rnd.uniform(50, 30000)
            k = s0 * rnd.uniform(0.8, 1.2)
            self.assertAlmostEqual(surf.iv(ea, k, s0, now), va, places=14)
            self.assertAlmostEqual(surf.iv(eb, k, s0, now), vb, places=14)
            e = ea + (eb - ea) * rnd.random()
            ta, tb, t = ((x - now).total_seconds() / YEAR_SECONDS for x in (ea, eb, e))
            want = math.sqrt((va * va * ta + (vb * vb * tb - va * va * ta) * (t - ta) / (tb - ta)) / t)
            self.assertAlmostEqual(surf.iv(e, k, s0, now), want, places=12)
            far = eb + timedelta(days=5)
            self.assertAlmostEqual(surf.iv(far, k, s0, now), vb, places=14)      # past the last fit: its vol


class Time(unittest.TestCase):
    """Time to expiry from marketcal on the hard days; the literal UTC times are the expected answer."""

    def test_expiry_times_on_hard_days(self):
        u = lambda *a: datetime(*a, tzinfo=timezone.utc)
        cases = [
            (date(2026, 12, 24), "SPXW", u(2026, 12, 24, 18, 0)),     # early close 13:00 ET (EST)
            (date(2026, 12, 18), "SPX", u(2026, 12, 18, 14, 30)),     # AM settled: 09:30 ET
            (date(2026, 12, 18), "SPXW", u(2026, 12, 18, 21, 0)),     # PM: 16:00 EST
            (date(2027, 3, 12), "NDXP", u(2027, 3, 12, 21, 0)),       # the Friday before DST (Sun 14 Mar): EST
            (date(2027, 3, 15), "NDXP", u(2027, 3, 15, 20, 0)),       # the Monday after: EDT
        ]
        for d, root, want in cases:
            self.assertEqual(marketcal.option_expiry_time(d, root), want, (d, root))

    def test_the_engine_counts_real_hours_across_dst(self):
        asof = datetime(2027, 3, 12, 21, 0, tzinfo=timezone.utc)
        exp = marketcal.option_expiry_time(date(2027, 3, 15), "NDXP")
        snap = chain([contract(100, "C", exp=exp), contract(100, "P", exp=exp)], spot_time=asof)
        res = compute(snap, EngineConfig(), asof)
        self.assertEqual(YEAR_SECONDS, 365 * 86400)
        for row in res.rows:
            self.assertAlmostEqual(row.t_years, 71 * 3600 / (365 * 86400), places=15)   # 71 hours, not 72

    def test_roll_week(self):
        self.assertFalse(marketcal.roll_week(date(2026, 12, 9)))
        self.assertTrue(marketcal.roll_week(date(2026, 12, 10)))
        self.assertTrue(marketcal.roll_week(date(2026, 12, 18)))
        self.assertFalse(marketcal.roll_week(date(2026, 12, 21)))


if __name__ == "__main__":
    unittest.main()
