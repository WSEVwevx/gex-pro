"""tools/forward_replay.py: a recorded fake Tradier session replays to the same old-math result as the engine run
on the original snapshot, and nothing is fetched."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from gexsys import config as gconfig, engine, levels
from gexsys.providers import tradier, tradier_raw
from tests.test_tradier import CLEAN, NOW, Fake
from tools import forward_replay


class Replay(unittest.TestCase):
    def test_a_recorded_pass_replays_to_the_same_old_result(self):
        with mock.patch.dict(os.environ, CLEAN, clear=True), tempfile.TemporaryDirectory() as tmp:
            store = tradier_raw.RawStore(Path(tmp) / "tradier_raw")
            real_save = store.save
            store.save = lambda *a, **k: real_save(*a, **{**k, "now": NOW})   # stamped at the session's time
            p = tradier.TradierProvider(token="test-token-not-real", opener=Fake(), clock=NOW.timestamp,
                                        limiter=SimpleNamespace(wait=lambda: None), raw=store)
            cfg = gconfig.load(Path(forward_replay.__file__).resolve().parent.parent / "configs" / "free_nq.json").engine
            snap = p.fetch_snapshot("NDX", cfg.max_dte, cfg.include_0dte)
            direct = levels.summarize(engine.compute(snap, cfg, snap.fetched_at))
            with mock.patch("urllib.request.urlopen", side_effect=AssertionError("no network in a replay")):
                res = forward_replay.replay(Path(tmp), "20261207")
            nq = res["markets"]["NQ"]
            self.assertEqual(nq["errors"], 0)
            self.assertEqual(len(nq["passes"]), 1)
            row = nq["passes"][0]
            self.assertEqual(row["ref_old"], direct.get("ref_price"))
            self.assertEqual(row["zero_gamma"][0], forward_replay._lv(direct, "zero_gamma"))
            self.assertEqual(row["call_wall"][0], forward_replay._lv(direct, "call_wall"))
            self.assertNotIn("ES", res["markets"])                     # no SPX folder: skipped, not invented


if __name__ == "__main__":
    unittest.main()
