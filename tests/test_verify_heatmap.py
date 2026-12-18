"""tools/verify_heatmap.py: the Heatmap's columns against the snapshots they come from (upgrade plan 3.2)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import verify_heatmap as V  # noqa: E402

T = 1797225680                                   # 2026-12-14 05:21:20 UTC


def snap(chain="tradier", zg=27065.45, base=25320, live=False, cloud=False):
    return {"asof": "2026-12-14T05:21:20.372996+00:00", "chain": chain, "status": "OK",
            "heat": {"base": base, "w": 40, "v": [1.0, -2.0, 3.0]}, "zero_gamma": {"price": zg},
            "call_wall": {"price": 26700.0}, "put_wall": 26290.0, "futures_map": {"factor": 1.0006, "offset": 0.0},
            "forward": {"options_live": live}, **({"capture": "cloud"} if cloud else {})}


def col(**kw):
    c = {"t": T, "base": 25320, "w": 40, "v": [1.0, -2.0, 3.0], "zg": 27065.45, "cw": 26700.0, "pw": 26290.0,
         "f": 1.0006, "o": 0.0, "held": True, "src": "this PC: Tradier full chain"}
    c.update(kw)
    return c


class Columns(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        for folder, s in (("NQ-TRADIER", snap()), ("NQ-OCCLSE", snap(chain="occ+lse", zg=27055.39, base=25250))):
            d = root / "snapshots" / folder / "20261214"
            d.mkdir(parents=True)
            (d / "052120_372996.json").write_text(json.dumps(s), encoding="utf-8")
        self.snaps = V.snapshots(root, "NQ")

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_column_matches_its_own_snapshot_when_two_sources_saved_in_one_second(self):
        self.assertEqual(len(self.snaps[T]), 2)
        problems, n = V.check({"columns": [col()]}, self.snaps)
        self.assertEqual((problems, n["checked"]), ([], 1))

    def test_a_changed_level_a_later_mapping_or_a_wrong_flag_is_a_mismatch(self):
        for bad, word in ((col(zg=27070.0), "zg"), (col(f=1.0007), "mapping"), (col(held=False), "held"),
                          (col(src=V.CLOUD), "cloud capture"), (col(v=[1.0, -2.0, 3.5]), "values differ")):
            problems, _ = V.check({"columns": [bad]}, self.snaps)
            self.assertEqual(len(problems), 1, bad)
            self.assertIn(word, problems[0])

    def test_hosted_columns_are_counted_apart_and_an_app_without_mappings_is_said(self):
        old = {k: v for k, v in col().items() if k not in ("f", "o")}
        problems, n = V.check({"columns": [old, col(t=T + 60, src=V.HOSTED, f=1.1)]}, self.snaps)
        self.assertEqual((problems, n["hosted"], n["mapping"]), ([], 1, False))

    def test_held_follows_the_options_live_key_whenever_it_is_present(self):
        s = dict(snap(), forward={"options_live": None, "reference_source": "quoted price (the market is closed)"})
        self.assertFalse(V.expected(s)["held"])                  # gexsys/heatmap.held: the key wins, even when null
        self.assertTrue(V.expected(dict(snap(), forward={"reference_source": "quoted price (the market is closed)"}))["held"])

    def test_an_error_answer_is_a_failure_not_a_skip(self):
        import urllib.error
        from unittest import mock
        err = urllib.error.HTTPError("http://x/api/heatmap", 500, "boom", {}, None)
        with mock.patch.object(V, "fetch", side_effect=err):
            self.assertEqual(V.main(["--market", "NQ", "--root", self.tmp.name]), 1)
        with mock.patch.object(V, "fetch", side_effect=ConnectionRefusedError("refused")):
            self.assertEqual(V.main(["--market", "NQ", "--root", self.tmp.name]), 0)

    def test_a_column_with_no_snapshot_or_out_of_order_is_reported(self):
        problems, _ = V.check({"columns": [col(t=T + 5), col()]}, self.snaps)
        self.assertEqual(len(problems), 2)
        self.assertIn("time order", problems[0])
        self.assertIn("no snapshot", problems[1])


if __name__ == "__main__":
    unittest.main()
