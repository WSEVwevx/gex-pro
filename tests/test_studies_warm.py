"""The studies answer from a saved result kept fresh in the background (12 Dec 2026).

Every request ran `git fetch` (about 0.6 s), and the first visitor after a new track-record commit waited 2-7 s for
the recompute, so the Backtesting page showed loading bars for up to 7 s. Now: one fetch per FETCH_EVERY_S, a
background run per WARM_EVERY_S, and one run per series at a time (a request waits for it, never starts a second).
"""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from gexpro import studies


class Fetch(unittest.TestCase):
    def test_fetched_at_most_once_per_interval(self):
        calls = []
        def run(args, **kw):
            calls.append(args[1])
            return SimpleNamespace(stdout="abc\n")
        with mock.patch.object(studies.subprocess, "run", run), mock.patch.dict(studies._fetched, {"at": None}):
            k1, k2 = studies.key(), studies.key()
            self.assertEqual(calls.count("fetch"), 1)
            self.assertEqual(k1, k2)
            studies._fetched["at"] -= studies.FETCH_EVERY_S
            studies.key()
            self.assertEqual(calls.count("fetch"), 2)


class OneRunAtATime(unittest.TestCase):
    def test_two_requests_compute_once(self):
        n = []
        def compute(series):
            n.append(series)
            time.sleep(0.2)
            return {"markets": {}}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(studies, "key", lambda s="main": "k1"), \
                mock.patch.object(studies, "compute", compute):
            out = []
            ts = [threading.Thread(target=lambda: out.append(studies.current(Path(tmp), "main"))) for _ in range(2)]
            [t.start() for t in ts]
            [t.join() for t in ts]
            self.assertEqual(n, ["main"])
            self.assertEqual([o["key"] for o in out], ["k1", "k1"])


class Warm(unittest.TestCase):
    def test_warms_each_series_this_pc_serves(self):
        seen = []
        with mock.patch.object(studies, "current", lambda state, s="main": seen.append(s) or {}):
            self.assertEqual(studies.StudiesComponent(Path("."), tradier=True).warm(), ["main", "tradier"])
            self.assertEqual(studies.StudiesComponent(Path("."), tradier=False).warm(), ["main"])
        self.assertEqual(seen, ["main", "tradier", "main"])

    def test_a_failure_is_logged_and_the_next_series_still_runs(self):
        def current(state, s="main"):
            if s == "main":
                raise RuntimeError("boom")
            return {}
        with mock.patch.object(studies, "current", current), self.assertLogs("gexpro.studies", "ERROR"):
            self.assertEqual(studies.StudiesComponent(Path("."), tradier=True).warm(), ["tradier"])

    def test_the_loop_runs_every_warm_interval(self):
        self.assertEqual(studies.WARM_EVERY_S, 300)
        self.assertEqual(studies.FETCH_EVERY_S, 300)


if __name__ == "__main__":
    unittest.main()
