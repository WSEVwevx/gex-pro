"""v1 finish §4 (2 Dec): every long-lived thread outlives an exception at its top level. Before, a raise outside the
worker's own guard (the stale check, the next publish slot), in the stream's window or quota check, or in the
keep-awake check ended that thread for good: the levels would freeze, the stream stop, or the PC sleep in session."""
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from gexpro import awake
from gexsys.providers import lse_stream as LS
from gexsys.service import MarketWorker
from tests.test_integration import synth_cfg
from tests.test_lse_stream import IN, KEY, Clock


class Guards(unittest.TestCase):
    def test_the_market_worker_keeps_running_after_a_raise(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("gexsys.storage.SnapshotStore.prune"):
            w = MarketWorker(synth_cfg(tmp))
            calls = []

            def step():
                calls.append(1)
                if len(calls) == 1:
                    raise RuntimeError("boom")
                w._stop.set()
            w.step = step
            w._stop.wait = lambda t: None
            with self.assertLogs("gexsys.service", "ERROR"):
                w.run()
            self.assertEqual(len(calls), 2)

    def test_the_stream_keeps_running_after_a_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            waits = []
            s = LS.LiveStream(key=lambda: KEY, cache=Path(tmp), connect=lambda: self.fail("connected"), clock=Clock(IN),
                              sleep=waits.append)
            n = [0]

            def window(now):
                n[0] += 1
                if n[0] == 1:
                    raise RuntimeError("boom")
                s.stop()
                return None
            s.window = window
            with self.assertLogs("gexsys.providers.lse_stream", "ERROR"):
                s.run()
            self.assertEqual(n[0], 2)
            self.assertEqual(waits[0], 60)

    def test_keep_awake_keeps_checking_after_a_raise(self):
        k = awake.KeepAwake(setter=lambda on: True, clock=lambda: datetime(2026, 12, 2, 15, tzinfo=timezone.utc),
                            every=0.01)
        again, n = threading.Event(), [0]

        def check():
            n[0] += 1
            if n[0] == 1:
                raise RuntimeError("boom")
            again.set()
        k.check = check
        with self.assertLogs("gexpro.awake", "ERROR"):
            k.start()
            self.assertTrue(again.wait(5))
        k.stop()


if __name__ == "__main__":
    unittest.main()
