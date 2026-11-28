"""tools/verify_smile.py: the independent smile check (decision 005, claim 1). Offline: a synthetic OCC chain, synthetic
Yahoo closes and synthetic LSE rows from a known smile, fed to both sides. No LSE data, no network."""
import contextlib
import io
import json
import math
import random
import sys
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import verify_smile as V  # noqa: E402

NY = V.NY
NOW = datetime(2026, 11, 30, 14, 0, tzinfo=timezone.utc)          # Mon 09:00 ET, before the open
P = date(2026, 11, 27)                                             # the early close (13:00 ET): the vol date
HOLIDAYS = {date(2026, 11, 26), date(2026, 12, 25)}


def trading_days(a, b):
    d, out = a, []
    while d <= b:
        if d.weekday() < 5 and d not in HOLIDAYS:
            out.append(d)
        d += timedelta(days=1)
    return out


def chart(closes, tz="America/New_York", price=None, prev=None):
    days = sorted(closes)
    meta = {"exchangeTimezoneName": tz}
    if price is not None:
        meta.update(regularMarketPrice=price, chartPreviousClose=prev,
                    regularMarketTime=int(datetime.combine(P, time(13, 0), NY).timestamp()))
    ts = [int(datetime.combine(d, time(9, 30), NY).timestamp()) for d in days]
    return json.dumps({"chart": {"result": [{"meta": meta, "timestamp": ts,
                                             "indicators": {"quote": [{"close": [closes[d] for d in days]}]}}]}}).encode()


def occ_text(sym, roots, spot, step, rnd):
    lines = [f"Series Search Results for {sym}"]
    exps = trading_days(date(2026, 11, 30), date(2026, 12, 31))
    for d in exps:
        for root in roots:
            if root in ("SPX", "NDX") and d != date(2026, 12, 18):
                continue                                    # the AM monthly lists on the third Friday only
            k = spot * 0.9
            while k <= spot * 1.1:
                ks = round(k / step) * step
                c, p = rnd.randint(0, 4000), rnd.randint(0, 4000)
                lines.append(f"{root}\t\t{d.year}\t{d.month:02d}\t{d.day:02d}\t{int(ks)}\t{round((ks % 1) * 1000):03d}\tC P\t{c}\t{p}\t0")
                k += step
    return ("\n".join(lines) + "\n").encode()


def synthetic_raw(seed=11):
    rnd = random.Random(seed)
    days = trading_days(date(2026, 11, 2), P)
    raw = {n: chart({d: v for d in days}, tz="America/Chicago" if n == "VIX" else "America/New_York")
           for n, v in (("VIX1D", 14.5), ("VIX9D", 15.2), ("VIX", 16.1), ("VIX3M", 17.4), ("VXN", 20.3))}
    raw["^GSPC_1mo"] = chart({d: 7300.0 for d in days})
    for sym, px in (("^GSPC", 7300.0), ("SPY", 730.5), ("^NDX", 26700.0), ("QQQ", 650.2)):
        raw[sym] = chart({P: px}, price=px, prev=px)
    raw["occ_SPX"] = occ_text("SPX", ("SPX", "SPXW"), 7300.0, 25, rnd)
    raw["occ_SPY"] = occ_text("SPY", ("SPY",), 730.5, 2.5, rnd)
    raw["occ_NDX"] = occ_text("NDX", ("NDX", "NDXP"), 26700.0, 100, rnd)
    raw["occ_QQQ"] = occ_text("QQQ", ("QQQ",), 650.2, 2.5, rnd)
    return raw


def run(raw, rows):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        bad = V.compare(raw, rows, P, NOW)
    return bad, buf.getvalue()


class Pieces(unittest.TestCase):
    def test_pchip_goes_through_its_points_is_monotone_and_flat_outside(self):
        xs, ys = [-1.0, -0.4, 0.1, 0.5, 1.2], [0.30, 0.24, 0.20, 0.19, 0.185]
        f = V.Pchip(xs, ys)
        for x, y in zip(xs, ys):
            self.assertAlmostEqual(f(x), y, places=14)
        grid = [-1 + 2.2 * i / 400 for i in range(401)]
        vals = [f(x) for x in grid]
        self.assertTrue(all(b <= a + 1e-15 for a, b in zip(vals, vals[1:])))       # decreasing data: decreasing fit
        self.assertEqual(f(-3), 0.30)
        self.assertEqual(f(3), 0.185)

    def test_pchip_reproduces_a_straight_line(self):
        f = V.Pchip([0, 1, 3, 4], [1, 3, 7, 9])
        for x in (0.5, 2.0, 3.7):
            self.assertAlmostEqual(f(x), 1 + 2 * x, places=12)

    def test_weighted_median_and_stamps(self):
        self.assertEqual(V.wmedian([3, 1, 2], [1, 1, 1]), 2)
        self.assertEqual(V.wmedian([1, 2], [1, 1]), 1)                               # the lowest reaching half
        self.assertEqual(V.wmedian([1, 2, 9], [1, 1, 10]), 9)
        t = V.utc("2026-11-27 17:58:26.597304779")
        self.assertEqual(t, datetime(2026, 11, 27, 17, 58, 26, 597304, tzinfo=timezone.utc))   # cut, not rounded

    def test_the_bin_trim_is_three_mads_with_a_two_point_floor(self):
        # one bin: median 0.20 (the lowest value reaching half the weight), MAD 0.01; 0.228 is 2.8 MADs out: kept
        # by the 3-MAD rule, dropped by 2.5 MADs; 0.25 is 5 MADs out: dropped
        ivs = [0.18, 0.19, 0.20, 0.21, 0.22, 0.228]
        b = V.binned([(0.001 * i, v, 1.0) for i, v in enumerate(ivs)], sigma_ref=1.0)
        self.assertEqual(len(b), 1)
        self.assertAlmostEqual(b[0][1], sum(ivs) / 6, places=15)
        self.assertEqual(b[0][2], 6.0)
        b = V.binned([(0.001 * i, v, 1.0) for i, v in enumerate(ivs[:5] + [0.25])], sigma_ref=1.0)
        self.assertEqual(b[0][2], 5.0)
        with mock.patch.object(V, "TRIM_K", 2.5):
            self.assertEqual(V.binned([(0.001 * i, v, 1.0) for i, v in enumerate(ivs)], sigma_ref=1.0)[0][2], 5.0)
        tight = [0.200, 0.201, 0.199, 0.200, 0.215]                # MAD tiny: the 2-point floor keeps 0.215
        self.assertEqual(V.binned([(0.001 * i, v, 1.0) for i, v in enumerate(tight)], sigma_ref=1.0)[0][2], 5.0)

    def test_wall_ties_take_the_nearer_strike_then_the_lower(self):
        self.assertEqual(V.nearest_tie([7250.0, 7350.0, 7400.0], 7300.0), 7250.0)
        self.assertEqual(V.nearest_tie([7290.0, 7320.0], 7300.0), 7290.0)

    def test_the_fit_recovers_the_planted_smile(self):
        rnd = random.Random(3)
        E = datetime.combine(date(2026, 12, 4), time(16, 0), NY)
        o, c = V.session_bounds(P)
        rows = []
        for k in range(6800, 7801, 10):
            for cp in ("call", "put"):
                t = c - timedelta(seconds=rnd.uniform(0, 3000))
                T = (E - t).total_seconds() / V.YEAR
                x = math.log(k / (7300 * math.exp((V.VM.R - 0.013) * T))) / math.sqrt(T)
                rows.append({"strike": k, "contract_type": cp, "iv": V.true_iv(x, 0.16) + rnd.gauss(0, 0.002),
                             "greeks_underlying_price": 7300, "volume_today": 10, "expiry": "2026-12-04",
                             "last_trade_at": t.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")})
        f = V.fit_expiry(rows, E, P, V.VM.R, 0.013, 0.16)
        self.assertIsNotNone(f)
        for x in (-0.4, -0.2, 0.0, 0.2, 0.4):                                     # inside the data (|x| < 0.48)
            # PCHIP passes through every bin, and these bins hold one row each, so a bin carries its row's planted
            # noise (sigma 0.002): the bound is 4 sigma
            self.assertLess(abs(f(x) - V.true_iv(x, 0.16)), 0.008)


class EndToEnd(unittest.TestCase):
    """The engine and the independent side on the same synthetic bytes: every number within the decision-005
    tolerances, at both noise levels; and a planted rule change is caught (the check can fail)."""

    @classmethod
    def setUpClass(cls):
        cls.raw = synthetic_raw()
        ivf, vd = V.ivfs(cls.raw, NOW)
        assert vd == P, vd
        cls.rows = {nz: V.synthetic_rows(cls.raw, P, NOW, ivf, 20261128, nz) for nz in (0.002, 0.02)}

    def test_every_number_matches(self):
        for nz, rows in self.rows.items():
            bad, out = run(self.raw, rows)
            self.assertEqual(bad, 0, f"noise {nz}:\n{out}")
            self.assertIn("engine source occ+lse", out)
            self.assertEqual(out.count("OK  "), 2 * 10, out)                         # 10 checks per market

    def test_a_planted_rule_change_is_caught(self):
        with mock.patch.object(V, "BIN", 0.11):
            bad, _ = run(self.raw, self.rows[0.02])
        self.assertGreater(bad, 0)
        with mock.patch.object(V, "LAST_H", timedelta(minutes=45)):
            bad, _ = run(self.raw, self.rows[0.002])
        self.assertGreater(bad, 0)


if __name__ == "__main__":
    unittest.main()
