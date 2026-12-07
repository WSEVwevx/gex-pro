"""tools/verify_tradier.py: its own pricing, its tolerances, and a whole recount on a tiny saved pass."""
import gzip
import hashlib
import json
import math
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import verify_tradier as V  # noqa: E402

UTC = timezone.utc


def save(folder: Path, name: str, t: datetime, path: str, params: dict, body: dict):
    b = json.dumps(body).encode()
    h = {"fetched_at": t.isoformat(), "path": path, "params": params, "status": 200, "sha256": hashlib.sha256(b).hexdigest()}
    (folder / name).write_bytes(gzip.compress(json.dumps(h).encode() + b"\n" + b))


class Pricing(unittest.TestCase):
    def test_the_solver_returns_the_vol_it_was_priced_at(self):
        for call, k in ((True, 7300.0), (False, 7100.0), (True, 7200.0)):
            p = V.bsm(call, 7200.0, k, 0.02, 0.04, 0.013, 0.22)
            self.assertAlmostEqual(V.solve(call, p, 7200.0, k, 0.02, 0.04, 0.013), 0.22, places=6)

    def test_a_mid_below_intrinsic_is_refused(self):
        self.assertIsNone(V.solve(True, 150.0, 7200.0, 7000.0, 0.01, 0.04, 0.013))

    def test_gamma_matches_a_finite_difference_of_the_price(self):
        h, s, k, t, v = 0.5, 7200.0, 7250.0, 0.05, 0.2
        fd = (V.bsm(True, s + h, k, t, 0.04, 0.013, v) - 2 * V.bsm(True, s, k, t, 0.04, 0.013, v)
              + V.bsm(True, s - h, k, t, 0.04, 0.013, v)) / (h * h)
        self.assertAlmostEqual(V.gamma(s, k, t, 0.04, 0.013, v), fd, delta=1e-7)


class Tolerances(unittest.TestCase):
    def mine(self, **kw):
        m = {"ref": 7200.0, "net": -1e9, "call_wall": 7300.0, "put_wall": 7000.0, "zero_gamma": 7250.0}
        m.update(kw)
        return m

    def app(self, **kw):
        a = {"ref_price": 7200.0, "net": -1e9, "call_wall": {"price": 7300.0}, "put_wall": {"price": 7000.0},
             "zero_gamma": {"price": 7250.0}}
        a.update(kw)
        return a

    def test_net_within_2_percent_and_zero_gamma_within_0_3_percent(self):
        self.assertTrue(all(ok for _, ok, _ in V.compare(self.app(net=-1.019e9), self.mine())))
        self.assertFalse(dict((n, ok) for n, ok, _ in V.compare(self.app(net=-1.021e9), self.mine()))["net"])
        self.assertTrue(dict((n, ok) for n, ok, _ in V.compare(self.app(zero_gamma={"price": 7271.0}), self.mine()))["zero_gamma"])
        self.assertFalse(dict((n, ok) for n, ok, _ in V.compare(self.app(zero_gamma={"price": 7272.0}), self.mine()))["zero_gamma"])

    def test_walls_and_the_reference_are_exact(self):
        r = dict((n, ok) for n, ok, _ in V.compare(self.app(call_wall={"price": 7305.0}, ref_price=7200.02), self.mine()))
        self.assertFalse(r["call_wall"])
        self.assertFalse(r["reference"])


class WholePass(unittest.TestCase):
    def test_a_tiny_pass_recounts_by_hand(self):
        asof = datetime(2026, 12, 7, 16, 0, 0, tzinfo=UTC)          # Monday 11:00 ET, the session
        exp = "2026-12-11"
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp)
            save(f, "a.gz", asof, "/v1/markets/quotes", {"symbols": "SPX,SPY"},
                 {"quotes": {"quote": [{"symbol": "SPX", "last": 7200.0}, {"symbol": "SPY", "last": 720.0}]}})
            call = {"root_symbol": "SPXW", "option_type": "call", "strike": 7300.0, "expiration_date": exp,
                    "open_interest": 1000, "contract_size": 100, "bid": None, "ask": None, "greeks": {"mid_iv": 0.2}}
            put = dict(call, option_type="put", strike=7100.0, open_interest=2000, greeks={"mid_iv": 0.25})
            itm = dict(call, strike=7100.0, open_interest=500, greeks={})          # no IV: borrows the put's at 7100
            save(f, "b.gz", asof, "/v1/markets/options/chains", {"symbol": "SPX", "expiration": exp},
                 {"options": {"option": [call, put, itm]}})
            out = V.recount(f, "ES", asof)
        from gexsys import marketcal
        t = (marketcal.option_expiry_time(datetime(2026, 12, 11).date(), "SPXW") - asof).total_seconds() / V.YEAR
        g = lambda k, v: V.gamma(7200.0, k, t, 0.04, 0.013, v) * 7200.0 ** 2 * 0.01 * 100
        want = 1000 * g(7300, 0.2) - 2000 * g(7100, 0.25) + 500 * g(7100, 0.25)
        self.assertAlmostEqual(out["net"], want, delta=abs(want) * 1e-9)
        self.assertEqual((out["call_wall"], out["put_wall"], out["borrowed"]), (7300.0, 7100.0, 1))
        self.assertTrue(math.isfinite(out["ref"]))


if __name__ == "__main__":
    unittest.main()
