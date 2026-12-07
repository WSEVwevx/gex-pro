"""notes/prompts/tradier.md step 1: with Tradier on, a silent OCC (+ LSE) worker runs beside it, so the live stream,
the smile record and the local OCC estimate stay alive. It saves its own snapshots but never alerts, publishes,
notifies, or shows on the pages, the paste or the briefs."""
import tempfile
import unittest
from unittest import mock

from gexsys import config as cfgmod
from gexsys.component import GexComponent
from gexsys.providers import tradier
from gexsys.service import MarketWorker, primary
from tests.test_integration import synth_cfg


class FakeTradier:
    """A WithFallback stand-in: label TRADIER, a real (never called) TradierProvider as `primary`, synthetic data."""
    label = "TRADIER"
    name = "tradier"

    def __init__(self, cfg):
        self.primary = tradier.TradierProvider(token="test-token-not-real")
        self._p = cfgmod.make_provider(cfg, tradier_on=False)

    def fetch_snapshot(self, *a, **k):
        return self._p.fetch_snapshot(*a, **k)


class BesideTradier(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = synth_cfg(self.tmp.name)
        self.main = MarketWorker(self.cfg, provider=FakeTradier(self.cfg))
        self.shadow = GexComponent._beside_tradier(self.main)
        self.gex = GexComponent.from_workers({self.main.key: self.main, self.shadow.key: self.shadow})

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_silent_worker_is_added_only_beside_tradier(self):
        self.assertEqual(self.main.key, "NQ-TRADIER")
        self.assertTrue(self.shadow.silent)
        self.assertNotEqual(self.shadow.key, self.main.key)
        self.assertIsNone(GexComponent._beside_tradier(MarketWorker(self.cfg)))          # no Tradier: no second worker
        self.assertEqual(primary([self.main, self.shadow]), [self.main])

    def test_it_saves_snapshots_every_cycle_without_alerts_or_a_paste(self):
        with mock.patch("gexsys.service.run_once", wraps=__import__("gexsys.pipeline", fromlist=["run_once"]).run_once) as ro:
            self.shadow.notify_desktop = mock.Mock()
            self.shadow.send_webhook = mock.Mock()
            self.shadow.step()
            self.shadow.step()
        self.assertTrue(all(c.args[3] is None for c in ro.call_args_list))           # no alert engine
        self.assertIsNotNone(self.shadow.result)
        self.assertIsNone(self.shadow.published)
        self.shadow.notify_desktop.assert_not_called()
        self.shadow.send_webhook.assert_not_called()
        saved = list((self.shadow.store.root / self.shadow.key).rglob("*.json"))
        self.assertTrue([f for f in saved if not f.name.endswith(".chain.json")])        # its own folder ({M}-OCCLSE)

    def test_pages_paste_and_markets_read_the_tradier_worker_only(self):
        self.main.step()
        self.shadow.step()
        self.assertIs(self.gex._worker({"market": ["NQ"]}), self.main)
        self.assertIs(self.gex._worker({"key": [self.shadow.key]}), self.shadow)          # still reachable by key
        _, markets = self.gex._markets({})
        self.assertEqual([m["key"] for m in markets], ["NQ-TRADIER"])
        _, allj = self.gex.routes()["/api/all"]({})
        self.assertEqual([w["key"] for w in allj["workers"]], ["NQ-TRADIER"])
        _, both = self.gex._pine_all({"market": ["NQ"]})
        _, one = GexComponent.from_workers({self.main.key: self.main})._pine_all({"market": ["NQ"]})
        self.assertEqual(both, one)                                                     # one paste per market

    def test_data_health_names_the_comparison_worker_and_lists_one_paste_per_market(self):
        self.main.step()
        self.shadow.step()
        names = [r["name"] for r in self.gex.sources()]
        self.assertEqual(names.count("NQ TradingView paste"), 1)
        self.assertEqual(names.count("NQ options chain"), 1)
        self.assertIn("NQ options chain (OCC estimate, comparison only)", names)
        self.assertEqual(len(names), len(set(names)))                                   # no two rows share a name


if __name__ == "__main__":
    unittest.main()
