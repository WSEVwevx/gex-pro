"""The local heatmap (notes/prompts/done/heatmap-local.md, private): every snapshot folder of the market on this PC, plus the hosted
build's columns for the times this PC was off; the hosted build itself is unchanged. Synthetic data, no network."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from gexsys import heatmap as H

UTC = timezone.utc
T0 = datetime(2026, 11, 27, 15, 0, tzinfo=UTC)


def snap(root, folder, t, base=26000.0):
    d = root / folder / t.strftime("%Y%m%d")
    d.mkdir(parents=True, exist_ok=True)
    s = {"asof": t.isoformat(), "status": "OK", "heat": {"base": base, "w": 25.0, "v": [1.0, -2.0]},
         "zero_gamma": {"price": 26100.0}, "call_wall": {"price": 26500.0}, "put_wall": {"price": 25500.0}}
    (d / f"{t:%H%M%S}_000000.json").write_text(json.dumps(s), encoding="utf-8")


def worker(root, key="NQ-OCCLSE"):
    return SimpleNamespace(cfg=SimpleNamespace(market="NQ"), result={}, store=SimpleNamespace(root=root), key=key)


def hosted_file(cols, market="NQ"):
    return json.dumps({"market": market, "tf": "5m", "columns": cols}).encode()


def hcol(t, base=25000.0):
    return {"t": int(t.timestamp()), "base": base, "w": 25.0, "v": [3.0], "zg": 1.0, "cw": 2.0, "pw": 0.5}


CANDLES = [[int((T0 - timedelta(days=2)).timestamp()), 1, 1, 1, 1], [int((T0 + timedelta(hours=5)).timestamp()), 1, 1, 1, 1]]


class Merge(unittest.TestCase):
    def test_every_source_folder_and_the_one_in_use_wins_a_tie(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snap(root, "NQ-CBOE", T0 - timedelta(days=1))
            snap(root, "NQ-OCC", T0, base=1.0)                         # same minute as the smile one: dropped
            snap(root, "NQ-OCCLSE", T0 + timedelta(seconds=30), base=2.0)
            snap(root, "ES-OCC", T0)                                   # another market: never
            cols = H.market_columns(root, "NQ", "NQ-OCCLSE", T0 - timedelta(days=3))
        self.assertEqual([(c["src"], c["base"]) for c in cols],
                         [("this PC: full delayed chain", 26000.0), ("this PC: OCC + previous session's smile", 2.0)])

    def test_hosted_columns_only_where_this_pc_saved_nothing(self):
        # T0 is 10:00 AM ET, in the cash session: this PC saves every 5 minutes, so 10 minutes without one means it was off
        local = [{"t": int(T0.timestamp()), "base": 1.0, "w": 1.0, "v": [1.0], "src": "this PC: OCC estimate"}]
        hosted = [hcol(T0 + timedelta(minutes=5)),                     # within 10 min of a local one: not added
                  hcol(T0 + timedelta(minutes=20)),                    # the PC saved nothing: added
                  hcol(T0 - timedelta(days=9))]                        # before the chart starts: not added
        cols = H.fill_from_hosted(local, hosted, T0 - timedelta(days=1))
        self.assertEqual([(c["t"] - int(T0.timestamp()), c["src"]) for c in cols],
                         [(0, "this PC: OCC estimate"), (1200, "hosted build")])

    def test_no_hosted_column_between_two_overnight_passes(self):
        # 14 Dec 2026: Tradier passes at 2:00 and 2:30 AM ET, the hosted OCC estimate at 2:11 (zero gamma 290 NQ
        # points lower) drew between them and the chart jumped and back
        t0 = datetime(2026, 12, 14, 7, 0, tzinfo=UTC)
        local = [{"t": int((t0 + timedelta(minutes=m)).timestamp()), "base": 1.0, "w": 1.0, "v": [1.0], "src": "this PC: Tradier full chain"}
                 for m in (0, 30)]
        cols = H.fill_from_hosted(local, [hcol(t0 + timedelta(minutes=11))], t0 - timedelta(days=1))
        self.assertEqual([c["src"] for c in cols], ["this PC: Tradier full chain"] * 2)
        # overnight the PC saves every 30 minutes: an hour after its last pass it is still running, 95 minutes is a gap
        more = [hcol(t0 + timedelta(minutes=m)) for m in (90, 125)]
        cols = H.fill_from_hosted(local, more, t0 - timedelta(days=1))
        self.assertEqual([(c["t"] - int(t0.timestamp())) // 60 for c in cols if c["src"] == "hosted build"], [125])

    def test_the_hosted_file_must_be_the_same_market(self):
        with self.assertRaisesRegex(ValueError, "not NQ"):
            H.hosted_columns("NQ", "5m", get=lambda url: hosted_file([], market="ES"))
        urls = []
        H.hosted_columns("ES", "15m", get=lambda url: urls.append(url) or hosted_file([], market="ES"))
        self.assertEqual(urls, ["https://wsevwevx.github.io/gex-pro/data/heatmap-ES-15m.json"])


class Build(unittest.TestCase):
    def test_the_local_payload_counts_and_names_its_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snap(root, "NQ-OCCLSE", T0)
            out = H.build(worker(root), "5m", candles=CANDLES, hosted=[hcol(T0 + timedelta(hours=2))])
        self.assertEqual(out["counts"], {"local": 1, "hosted": 1, "hosted_error": None})
        self.assertIn("and the hosted build's for the times this PC was off", out["source"])

    def test_a_hosted_failure_is_named_and_the_local_columns_stay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snap(root, "NQ-OCCLSE", T0)
            cache = H.HeatmapCache(get_hosted=lambda url: (_ for _ in ()).throw(OSError("offline")))
            cols, err = cache.hosted("NQ", "5m")
            out = H.build(worker(root), "5m", candles=CANDLES, hosted=cols, hosted_error=err)
        self.assertEqual((cols, out["counts"]["local"], out["counts"]["hosted"]), ([], 1, 0))
        self.assertIn("hosted copy unavailable: OSError: offline", out["source"])

    def test_a_failed_refresh_keeps_the_last_good_hosted_copy(self):
        calls = []

        def get(url):
            calls.append(url)
            if len(calls) > 1:
                raise OSError("offline")
            return hosted_file([hcol(T0)])
        cache = H.HeatmapCache(get_hosted=get)
        self.assertEqual(len(cache.hosted("NQ", "5m")[0]), 1)
        cache._hosted[("NQ", "5m")] = (0.0,) + cache._hosted[("NQ", "5m")][1:]      # expired
        ok_at = cache.hosted_status["NQ"]["ok"]
        cols, err = cache.hosted("NQ", "5m")
        self.assertEqual((len(cols), err), (1, "OSError: offline"))
        self.assertEqual(cache.hosted_status["NQ"], {"ok": ok_at, "error": "OSError: offline"})     # Data health: red
        src = (Path(__file__).resolve().parents[1] / "gexsys/component.py").read_text(encoding="utf-8")
        self.assertIn('"name": f"{m} heatmap history (hosted copy)"', src)
        self.assertIn('if not os.environ.get("GITHUB_ACTIONS"):', src)

    def test_the_hosted_build_is_unchanged(self):
        """build_static calls build() without `hosted`: its own folder only, no src, no counts (as before)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snap(root, "NQ-OCC", T0)
            snap(root, "NQ-CBOE", T0 - timedelta(hours=3))
            out = H.build(worker(root, key="NQ-OCC"), "5m", candles=CANDLES)
        self.assertEqual(len(out["columns"]), 1)
        self.assertNotIn("src", out["columns"][0])
        self.assertNotIn("counts", out)


class Page(unittest.TestCase):
    def test_the_tooltip_and_the_count_show_the_sources(self):
        js = (Path(__file__).resolve().parents[1] / "dashboard/assets/app.js").read_text(encoding="utf-8")
        self.assertIn("const from = col.src ? ` · ${esc(col.src)}` : \"\";", js)
        self.assertIn("from this PC, ${k.hosted} from the hosted build", js)


if __name__ == "__main__":
    unittest.main()
