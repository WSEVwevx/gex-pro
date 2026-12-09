"""Every place that names a data source names the one in use (7 Dec 2026): on this PC the levels and the heatmap run
on the Tradier chain, so nothing may call them the OCC estimate; the heatmap shows OCC columns only where Tradier saved nothing, labelled (this PC's, else the hosted build's)."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from gexsys import heatmap as H

UTC = timezone.utc
T0 = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[1]
CANDLES = [[int((T0 - timedelta(days=2)).timestamp()), 1, 1, 1, 1], [int((T0 + timedelta(hours=5)).timestamp()), 1, 1, 1, 1]]


def snap(root, folder, t, base, provider):
    d = root / folder / t.strftime("%Y%m%d")
    d.mkdir(parents=True, exist_ok=True)
    s = {"asof": t.isoformat(), "status": "OK", "provider": provider, "heat": {"base": base, "w": 25.0, "v": [1.0]},
         "zero_gamma": {"price": 1.0}, "call_wall": {"price": 2.0}, "put_wall": {"price": 0.5}}
    (d / f"{t:%H%M%S}_000000.json").write_text(json.dumps(s), encoding="utf-8")


def worker(root, key):
    return SimpleNamespace(cfg=SimpleNamespace(market="NQ"), result={}, store=SimpleNamespace(root=root), key=key)


class HeatmapTradierOnly(unittest.TestCase):
    def build(self, key, hosted):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snap(root, "NQ-TRADIER", T0, 1.0, "TRADIER")
            snap(root, "NQ-TRADIER", T0 + timedelta(minutes=1), 9.0, "OCC")      # the fallback's, when Tradier failed
            snap(root, "NQ-TRADIER", T0 + timedelta(minutes=2), 2.0, "TRADIER")
            snap(root, "NQ-OCCLSE", T0 + timedelta(minutes=5), 3.0, "OCC")       # the comparison worker beside it
            snap(root, "NQ-OCCLSE", T0 - timedelta(days=1), 4.0, "OCC")          # before Tradier began
            return H.build(worker(root, key), "5m", candles=CANDLES, hosted=hosted)

    def test_only_tradier_columns_beside_tradier(self):
        hosted = [{"t": int((T0 + timedelta(hours=1)).timestamp()), "base": 5.0, "w": 1.0, "v": [1.0]}]
        out = self.build("NQ-TRADIER", hosted)
        # Tradier's columns win; an OCC column within 10 minutes of one never mixes in (3.0, and the fallback's 9.0 in
        # Tradier's own folder); where Tradier had nothing (the day before it began, or a refused session: 8 Dec 2026)
        # this PC's estimate fills in, labelled (4.0); where this PC saved nothing at all (asleep), the hosted build's (5.0)
        self.assertEqual([(c["base"], c["src"]) for c in out["columns"]],
                         [(4.0, "this PC: OCC + previous session's smile (Tradier had nothing then)"),
                          (1.0, "this PC: Tradier full chain"), (2.0, "this PC: Tradier full chain"), (5.0, "hosted build")])
        self.assertEqual(out["counts"]["hosted"], 1)
        self.assertIn("hosted build's OCC estimate where this PC saved nothing", out["source"])
        self.assertTrue(out["source"].startswith("candles: Yahoo Finance (delayed); GEX: Tradier full-chain snapshots"))
        self.assertIn("OCC estimate where Tradier had nothing", out["source"])

    def test_without_tradier_the_old_merge_stays(self):
        out = self.build("NQ-OCCLSE", [])
        self.assertIn(3.0, [c["base"] for c in out["columns"]])

    def test_the_cache_fetches_the_hosted_copy_beside_tradier(self):
        calls = []
        cache = H.HeatmapCache(get_hosted=lambda url: calls.append(url) or b"{}")
        with tempfile.TemporaryDirectory() as tmp:
            w = worker(Path(tmp), "NQ-TRADIER")
            orig = H.fetch_candles
            H.fetch_candles = lambda m, tf: CANDLES
            try:
                cache.get(w, "5m")
            finally:
                H.fetch_candles = orig
        self.assertEqual(len(calls), 1)          # the fill for when this PC was off (8 Dec 2026: asleep all morning)


class DataHealthNamesTradier(unittest.TestCase):
    def row(self, key, result):
        import time
        from gexsys.component import GexComponent
        w = SimpleNamespace(cfg=SimpleNamespace(market="NQ", source="NDX"), key=key, label=key.split("-")[1],
                            last_success=time.time(), failures=0, last_error=None, result=result,
                            health=lambda: {"status": "ok", "calc_status": "OK"}, published=None)
        g = GexComponent([])
        g.workers = {key: w}
        self.g = g
        return g.sources()[0]

    def test_the_chain_row_names_tradier_when_the_chain_is_tradier(self):
        row = self.row("NQ-TRADIER", {"summary": {"chain": "tradier"}})
        self.assertTrue(row["provider"].startswith("Tradier full quoted chain"), row["provider"])
        self.assertNotIn("OCC", row["provider"])

    def test_before_the_first_result_the_tradier_worker_still_names_tradier(self):
        self.assertTrue(self.row("NQ-TRADIER", None)["provider"].startswith("Tradier"))

    def test_a_fallback_snapshot_names_the_occ_estimate(self):
        row = self.row("NQ-TRADIER", {"summary": {"chain": "occ+vix", "backup": True}})
        self.assertIn("OCC open interest", row["provider"])

    def test_heatmap_hosted_copy_row_beside_tradier_too(self):      # it fills the heatmap there too (8 Dec 2026)
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GITHUB_ACTIONS", None)
            self.row("NQ-TRADIER", {"summary": {"chain": "tradier"}})
            tradier = [r["name"] for r in self.g.sources()]
            self.row("NQ-OCCLSE", {"summary": {"chain": "occ+lse"}})
            occ = [r["name"] for r in self.g.sources()]
        self.assertIn("NQ heatmap history (hosted copy)", tradier)
        self.assertIn("NQ heatmap history (hosted copy)", occ)


class HelpTextsByPlace(unittest.TestCase):
    """The page help is shared by the hosted site (OCC estimate) and this PC (Tradier): each sentence that names the
    chain depends on STATIC."""
    def setUp(self):
        self.js = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")

    def test_no_unconditional_claim_that_the_levels_are_the_occ_estimate(self):
        for stale in ("GEX PRO uses only free sources: OCC open interest",
                      "the estimate the levels use since 19 Nov",
                      "Gamma: OCC open interest with VIX-family vols, mapped"):
            self.assertNotIn(stale, self.js)

    def test_each_rewritten_sentence_names_tradier_off_the_static_site(self):
        for lead in ("This site uses only free sources", "the public site's levels are an estimate", "Gamma: ${STATIC"):
            i = self.js.index(lead if lead.startswith("Gamma") else lead)
            window = self.js[max(0, i - 200):i + 400]
            self.assertIn("STATIC", window)
            self.assertIn("Tradier", window)


class BriefingNamesTradier(unittest.TestCase):
    def test_the_data_line_names_the_tradier_chain(self):
        from tests.test_morning_brief import SESSION, SLOT, ctx, market
        from briefings.compose import compose
        m = compose("nyam", ctx(market(chain="tradier")), SLOT, SESSION)["markets"][0]
        self.assertIn("NDX+QQQ options, the Tradier full quoted chain on this PC", m["data"])
        self.assertNotIn("15-min delayed", m["data"])


if __name__ == "__main__":
    unittest.main()
