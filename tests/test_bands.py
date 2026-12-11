"""gexsys/bands.py: the level bands. Tolerances fixed before the first run."""
import dataclasses
import gzip
import hashlib
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    import numpy as np  # noqa: E402
except ImportError:                    # GitHub's test runner has no numpy: the bands are local only
    np = None
NEEDS_NP = unittest.skipIf(np is None, "numpy is not installed")

from gexsys import bands as B, engine, levels, parity  # noqa: E402
from gexsys.extras import compute_extras  # noqa: E402
from gexsys.models import OptionType  # noqa: E402
from gexsys.providers.synthetic import make_chain  # noqa: E402
from gexsys.session import key_levels  # noqa: E402


def calc(n_strikes=40, dtes=(0, 1, 3, 7, 14, 30), forward=False):
    snap = make_chain("SPX", dtes=dtes, n_strikes=n_strikes)
    if forward:                                   # IVs from the quotes, on the parity forward: the Tradier path
        snap = dataclasses.replace(snap, contracts=[dataclasses.replace(c, iv=None) for c in snap.contracts])
    cfg = engine.EngineConfig(recompute_greeks="always", forward_math=forward)
    res = engine.compute(snap, cfg)
    sm = levels.summarize(res)
    sm["extras"] = compute_extras(snap, cfg, res)
    return snap, cfg, res, sm


@NEEDS_NP
class Seed(unittest.TestCase):
    def test_seed_is_sha256_not_hash(self):
        want = int.from_bytes(hashlib.sha256(b"ES|2026-12-09T15:05:00+00:00").digest()[:8], "big")
        self.assertEqual(B.seed_of("ES", "2026-12-09T15:05:00+00:00"), want)


@NEEDS_NP
class ZeroPerturbation(unittest.TestCase):
    """Every factor 1, no IV change: the draw equals the point estimate bit for bit (every level, the net)."""
    def check(self, **kw):
        snap, cfg, res, sm = calc(**kw)
        P = B.Prep(res, snap, cfg, sm)
        lv = B.run_draw(P, None, None, None)
        self.assertEqual(lv["ZG"], res.zero_gamma)
        self.assertEqual(lv["net"], res.totals["net"])
        for k, v in key_levels(sm).items():
            if k != "regime":
                self.assertEqual(lv[k], v, k)
        return P

    def test_plain_loop_path(self):
        self.assertFalse(self.check(n_strikes=30).numpy)

    def test_numpy_path(self):
        self.assertTrue(self.check(n_strikes=120).numpy)

    def test_forward_path(self):
        P = self.check(n_strikes=120, forward=True)
        self.assertTrue(P.fwd.all())

    def test_oi_factor_one_is_exact(self):
        snap, cfg, res, sm = calc(n_strikes=120)
        P = B.Prep(res, snap, cfg, sm)
        lv = B.run_draw(P, np.ones(len(P.rows)), None, None)
        self.assertEqual((lv["ZG"], lv["net"]), (res.zero_gamma, res.totals["net"]))


@NEEDS_NP
class Solver(unittest.TestCase):
    def test_matches_the_engines_solver(self):
        snap, cfg, res, sm = calc(n_strikes=60, forward=True)
        P = B.Prep(res, snap, cfg, sm)
        D = B.Draws(P, None, None, None, sm["extras"]["expected_move"]["daily_points"])
        u = np.random.Generator(np.random.PCG64(3)).uniform(D.qB, D.qA)
        v, ok = B.solve_iv(u, D.qF, D.qK, D.qT, D.qD, D.qC, D.qV)
        n = 0
        for i in range(len(u)):
            ref, _why = parity.implied_vol(float(u[i]), float(D.qF[i]), float(D.qK[i]), float(D.qT[i]), float(D.qD[i]),
                                           bool(D.qC[i]))
            if ok[i]:
                self.assertIsNotNone(ref, i)              # never answers where the engine refuses
                self.assertLess(abs(v[i] - ref), 1e-8)
                n += 1
        self.assertGreater(n, len(u) * 0.8)


@NEEDS_NP
class OiHistory(unittest.TestCase):
    def test_pair_factors_follow_the_same_contracts(self):
        d = date(2026, 12, 10)
        a = {("SPXW", d, 5800.0, True): 100.0, ("SPXW", d, 5805.0, True): 50.0}
        b = {("SPXW", d, 5800.0, True): 300.0, ("SPXW", d, 5805.0, True): 0.0 or 60.0, ("SPXW", d, 5810.0, True): 999.0}
        f, empty = B.pair_factors(a, b, d, 5800.0, 58.0)
        k0 = B.oi_key(True, 5800.0, 5800.0, 58.0, 0)
        k1 = B.oi_key(True, 5810.0, 5800.0, 58.0, 0)
        # 5800 and 5805 share a bucket (0 to +0.5 sigma); the new 5810 listing is left out of the factor
        self.assertEqual(B.oi_key(True, 5805.0, 5800.0, 58.0, 0), k0)
        self.assertAlmostEqual(f[k0], (300.0 + 60.0) / (100.0 + 50.0), places=12)
        self.assertEqual(k1 in f, k1 == k0)

    def test_buckets(self):
        self.assertEqual(B.m_bucket(5800.0, 5800.0, 58.0), 0)
        self.assertEqual(B.m_bucket(5785.0, 5800.0, 58.0), -1)       # -0.26 sigma: [-0.5, 0)
        self.assertEqual(B.m_bucket(5770.0, 5800.0, 58.0), -2)       # -0.52 sigma: [-1.0, -0.5)
        self.assertEqual(B.m_bucket(9000.0, 5800.0, 58.0), B.M_CAP - 1)
        self.assertEqual(B.m_bucket(1000.0, 5800.0, 58.0), -B.M_CAP)

    def test_history_from_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            hdr = "ProductSymbol\tyear\tMonth\tDay\tInteger\tDec\tC/P\tCall\tPut\tPosition Limit\n"
            for day, oi in (("20261209", 100), ("20261210", 150)):
                d = root / "occ_cache" / "raw" / day
                d.mkdir(parents=True)
                (d / "occ_SPX-aa.txt.gz").write_bytes(gzip.compress(
                    (hdr + f"SPXW  \t\t2026\t12\t18\t5800\t000\tC P \t{oi}\t{oi}\t0\n").encode()))   # OCC's own layout
                s = root / "snapshots" / "ES-TRADIER" / day
                s.mkdir(parents=True)
                (s / "a.json").write_text(json.dumps({"ref_price": 5800.0, "extras": {"expected_move": {"daily_points": 58.0}}}))
            h = B.oi_history(root / "occ_cache" / "raw", root / "snapshots", "ES", "SPX", date(2026, 12, 10))
            self.assertEqual(h["days"], ["2026-12-09", "2026-12-10"])
            self.assertEqual(len(h["pairs"]), 1)
            self.assertEqual(sorted(h["pairs"][0]["factors"].values()), [1.5, 1.5])
            h2 = B.oi_history(root / "occ_cache" / "raw", root / "snapshots", "ES", "SPX", date(2026, 12, 9))
            self.assertEqual(h2["pairs"], [])                    # nothing after `before` is used: no look-ahead

    def test_one_day_moves_a_bucket_together(self):
        snap, cfg, res, sm = calc(n_strikes=60)
        sig = sm["extras"]["expected_move"]["daily_points"]
        P = B.Prep(res, snap, cfg, sm)
        keys = [B.oi_key(r.contract.option_type == OptionType.CALL, r.contract.strike, P.s, sig, r.dte) for r in P.rows]
        hist = {"pairs": [{"from": "a", "to": "b", "factors": {k: 1.0 + 0.01 * i for i, k in enumerate(sorted(set(keys)))},
                           "empty": 0}]}
        D = B.Draws(P, hist, None, None, sig)
        f = D.oi_f[0]
        by: dict = {}
        for k, x in zip(keys, f):
            by.setdefault(k, set()).add(x)
        self.assertTrue(all(len(v) == 1 for v in by.values()))


@NEEDS_NP
class Compute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snap, cls.cfg, cls.res, cls.sm = calc(n_strikes=60, forward=True)

    def test_same_seed_same_band(self):
        a = B.compute(self.res, self.snap, self.cfg, self.sm, "ES", n_draws=30, n_group=10)
        b = B.compute(self.res, self.snap, self.cfg, self.sm, "ES", n_draws=30, n_group=10)
        a.pop("seconds"), b.pop("seconds")
        self.assertEqual(a, b)
        self.assertEqual(a["status"], "ok")

    def test_groups_that_cannot_draw_say_why(self):
        out = B.compute(self.res, self.snap, self.cfg, self.sm, "ES", n_draws=10, n_group=5)
        g = out["groups"]
        self.assertEqual(g["oi"]["why"], "no OCC open-interest history on this PC")
        self.assertEqual(g["ratio"]["why"], "no ETF options in this chain")
        self.assertTrue(g["iv"]["on"])

    def test_bands_hold_the_point_and_name_a_group(self):
        out = B.compute(self.res, self.snap, self.cfg, self.sm, "ES", n_draws=60, n_group=20)
        zg = out["levels"]["ZG"]
        self.assertLessEqual(zg["p10"], zg["p90"])
        self.assertIn(zg["most"], (None, "iv"))
        self.assertEqual(zg["point"], self.res.zero_gamma)

    def test_no_crossing_is_counted(self):
        real = B.run_draw
        calls = {"n": 0}

        def flaky(P, f, kf, vol):
            lv = real(P, f, kf, vol)
            calls["n"] += 1
            return dict(lv, ZG=None) if calls["n"] % 2 else lv
        with mock.patch.object(B, "run_draw", flaky):
            out = B.compute(self.res, self.snap, self.cfg, self.sm, "ES", n_draws=20, n_group=4)
        self.assertEqual(out["levels"]["ZG"]["no_crossing"], 0.5)
        self.assertEqual(out["levels"]["ZG"]["n"], 10)

    def test_nothing_to_draw_is_unavailable(self):
        snap, cfg, res, sm = calc(n_strikes=30)             # not the forward path, no residuals, no history
        out = B.compute(res, snap, cfg, sm, "ES", n_draws=5, n_group=2)
        self.assertEqual(out["status"], "unavailable")
        self.assertIn("no input could be drawn", out["reason"])


@NEEDS_NP
class Ratio(unittest.TestCase):
    def test_factor_one_keeps_the_levels(self):
        snap, cfg, res, sm = calc(n_strikes=120)
        # a third of the contracts marked as converted ETF options (div_yield set), with the yield they were priced at
        res = dataclasses.replace(res, rows=[dataclasses.replace(r, contract=dataclasses.replace(r.contract, div_yield=snap.div_yield))
                                             if i % 3 == 0 else r for i, r in enumerate(res.rows)])
        P = B.Prep(res, snap, cfg, sm)
        a, b = B.run_draw(P, None, None, None), B.run_draw(P, None, 1.0, None)
        self.assertAlmostEqual(a["ZG"], b["ZG"], delta=1e-6)
        self.assertAlmostEqual(a["net"], b["net"], delta=1e-9 * abs(a["net"]))
        c = B.run_draw(P, None, 1.002, None)                    # a real ratio move shifts the ETF strikes
        self.assertNotEqual(c["net"], a["net"])


@NEEDS_NP
class Runner(unittest.TestCase):
    def test_offer_tick_and_residuals(self):
        snap, cfg, res, sm = calc(n_strikes=40, forward=True)
        snap = dataclasses.replace(snap, source="tradier", etf_ratio=10.0)
        occ_snap, occ_cfg, occ_res, occ_sm = calc(n_strikes=40)
        occ_snap = dataclasses.replace(occ_snap, source="occ+lse")
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(B._INPUTS, clear=True), \
                mock.patch.dict(B._OUT, clear=True), mock.patch.dict(B._RATIOS, clear=True), \
                mock.patch.object(B, "N_DRAWS", 8), mock.patch.object(B, "N_GROUP", 2), \
                mock.patch.object(B, "compute", lambda *a, **k: {"status": "ok", "seconds": 0, "asof": a[0].asof.isoformat()}):
            B.offer("ES", occ_res, occ_snap, occ_cfg, occ_sm)
            B.offer("ES", res, snap, cfg, sm)
            B.offer("ES", res, dataclasses.replace(snap, etf_ratio=10.01), cfg, sm)
            self.assertEqual(B.ratio_range(("ES", "tradier")), (10.0, 10.01))
            r = B.Runner(Path(td))
            with mock.patch.object(B, "_now", lambda: res.asof):    # Tradier is fresh: the OCC path is not computed
                r.tick()
            self.assertIsNotNone(B.latest("ES", "tradier"))
            self.assertIsNone(B.latest("ES", "occ+lse"))
            saved = json.loads(r.resid_path("ES").read_text(encoding="utf-8"))
            self.assertEqual(list(saved["days"]), [res.asof.astimezone(B.marketcal.NY).date().isoformat()])
            self.assertTrue(all(isinstance(x, float) for xs in next(iter(saved["days"].values())).values() for x in xs))
            self.assertEqual(len(list((Path(td) / "bands" / "ES-tradier").glob("*.jsonl"))), 1)   # the pass is logged


@NEEDS_NP
class Api(unittest.TestCase):
    def test_bands_in_futures_with_the_results_mapping(self):
        from gexsys import component
        w = mock.Mock()
        w.cfg.market = "ES"
        w.result = {"summary": {"chain": "tradier"}, "mapped": {"mapping": {"factor": 1.01, "offset": 2.0}}}
        b = {"status": "ok", "levels": {"ZG": {"point": 5800.0, "p10": 5790.0, "p25": 5795.0, "p50": 5800.0, "p75": 5805.0,
                                               "p90": 5810.0, "n": 10, "width_by_group": {"iv": 20.0}, "most": "iv"}}}
        with mock.patch.object(B, "latest", lambda m, c: b if (m, c) == ("ES", "tradier") else None):
            out = component._with_bands(w)
        zg = out["bands"]["levels"]["ZG"]
        self.assertEqual(zg["p10"], round((5790.0 * 1.01 + 2.0) * 4) / 4)
        self.assertAlmostEqual(zg["width_by_group"]["iv"], 20.2)
        self.assertNotIn("bands", w.result)                       # the saved result is never touched

@NEEDS_NP
class LogAndStudies(unittest.TestCase):
    def test_each_pass_is_appended_and_counted_before_the_open(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
        import band_studies
        with tempfile.TemporaryDirectory() as td:
            r = B.Runner(Path(td))
            pre = {"status": "ok", "asof": "2026-12-14T14:20:00+00:00"}        # 9:20 AM ET, a Monday
            late = {"status": "ok", "asof": "2026-12-14T15:00:00+00:00"}       # 10:00 AM ET: after the open
            r.append_log("ES", "tradier", pre)
            r.append_log("ES", "tradier", late)
            r.append_log("ES", "tradier", {"status": "unavailable", "asof": pre["asof"]})   # never logged
            lines = r.log_path("ES", "tradier", date(2026, 12, 14)).read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(band_studies.band_sessions(Path(td)), {("ES", "tradier"): ["2026-12-14"]})
            r.append_log("NQ", "tradier", late)                                 # only after the open: not a session
            self.assertNotIn(("NQ", "tradier"), band_studies.band_sessions(Path(td)))

    def test_definitions_fix_their_rules_before_any_result(self):
        root = Path(__file__).resolve().parents[1] / "studies"
        bw = json.loads((root / "band_width" / "v1.json").read_text(encoding="utf-8"))
        pf = json.loads((root / "pin_forecast" / "v1.json").read_text(encoding="utf-8"))
        self.assertEqual((bw["statistics"]["min_n"], pf["statistics"]["min_n"]), (40, 40))
        self.assertIn("never from the sample", bw["groups"]["cut_points"])
        self.assertEqual(set(pf["baselines"]), {"price_at_10", "most_oi", "round_strike"})


class Page(unittest.TestCase):
    def test_band_line_stripe_and_help(self):
        js = (Path(__file__).resolve().parents[1] / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertIn("${ckBandLine(bands, r, k.sigma)}", js)
        self.assertIn("const bands = ckReplay == null ? ckBandsOf(k) : null;", js)     # never on a replayed time
        self.assertIn("class BandStripe", js)
        self.assertIn("    ckBandStripe(bands, rows);", js)                             # after the chart redraws
        self.assertIn("<p><b>Band</b> (under a level", js)


if __name__ == "__main__":
    unittest.main()
