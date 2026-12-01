"""The LSE day count under threads (found 1 Dec: the NQ and ES builds shared one ".tmp" name; the second write raised
PermissionError and failed the whole ES chain). Offline: no network, a temporary folder."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from gexsys import atomic
from gexsys.providers import lse


class Counter(unittest.TestCase):
    def test_threads_count_every_call_exactly_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            lim = lse.Limiter(per_minute=10_000, per_day=10_000, folder=Path(tmp), clock=lambda: 1_764_600_000.0)
            errors = []

            def work():
                try:
                    for _ in range(25):
                        lim.take()
                except Exception as e:  # noqa: BLE001 - any error fails the test below
                    errors.append(e)

            ts = [threading.Thread(target=work) for _ in range(8)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            self.assertEqual(errors, [])
            self.assertEqual(lim.today(), 200)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["calls-2025-12-01.json"])   # no .tmp left

    def test_a_locked_count_file_never_fails_the_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            lim = lse.Limiter(per_minute=100, per_day=3, folder=Path(tmp), clock=lambda: 1_764_600_000.0)
            with mock.patch.object(atomic.os, "replace", side_effect=PermissionError("held by another process")), \
                    mock.patch.object(atomic.time, "sleep"), self.assertLogs("gexsys.providers.lse", "WARNING"):
                lim.take()
                lim.take()
                lim.take()                                    # counted in memory although the file could not be saved
                with self.assertRaises(lse.RateLimitError):  # so the daily limit still holds
                    lim.take()
            self.assertEqual([p for p in Path(tmp).iterdir() if p.suffix == ".tmp"], [])

    def test_the_memory_count_resets_on_a_new_day(self):
        t = [1_764_600_000.0]
        lim = lse.Limiter(per_minute=100, per_day=2, clock=lambda: t[0])
        lim.take()
        lim.take()
        t[0] += 86_400
        lim.take()
        self.assertEqual(lim.today(), 1)


if __name__ == "__main__":
    unittest.main()
