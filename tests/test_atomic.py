"""gexsys/atomic.py: whole-or-nothing writes that two writers can share (defect 20, 1 Dec 2026). Offline."""
import gzip
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from gexsys import atomic


class Atomic(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.dir, True)

    def test_threads_writing_one_file_never_fail_and_leave_a_whole_file(self):
        f, errors = self.dir / "vix.txt", []

        def work(i):
            try:
                for j in range(40):
                    atomic.write_text(f, json.dumps({"writer": i, "n": j, "pad": "x" * 2000}))
            except Exception as e:  # noqa: BLE001 - any error fails the test
                errors.append(e)

        ts = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(json.loads(f.read_text(encoding="utf-8"))["n"], 39)   # whole JSON from one writer's last write
        self.assertEqual([p.name for p in self.dir.iterdir()], ["vix.txt"])    # no temporary file left

    def test_two_files_differing_only_by_suffix_do_not_share_a_temporary_file(self):
        self.assertNotEqual(atomic._tmp(self.dir / "2026-12-01_ES.json"), atomic._tmp(self.dir / "2026-12-01_ES.txt"))

    def test_a_held_target_is_retried_then_raised_as_oserror_without_litter(self):
        f = self.dir / "a.json"
        calls = []
        real = atomic.os.replace

        def flaky(a, b):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError("held")
            return real(a, b)

        with mock.patch.object(atomic.os, "replace", flaky), mock.patch.object(atomic.time, "sleep"):
            atomic.write_text(f, "ok")
        self.assertEqual((f.read_text(), len(calls)), ("ok", 3))
        with mock.patch.object(atomic.os, "replace", side_effect=PermissionError("held")), \
                mock.patch.object(atomic.time, "sleep"), self.assertRaises(OSError):
            atomic.write_text(self.dir / "b.json", "never")
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["a.json"])

    def test_gzip_is_whole(self):
        f = self.dir / "154445.json.gz"
        atomic.write_gzip_text(f, '{"ticks": {}}')
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"ticks": {}})

    def test_every_old_shared_tmp_writer_is_gone(self):
        root = Path(__file__).resolve().parents[1]
        for pkg in ("gexsys", "gexpro", "feeds", "trackrecord", "briefings"):
            for p in (root / pkg).rglob("*.py"):
                text = p.read_text(encoding="utf-8")
                self.assertNotIn('with_suffix(".tmp")', text, p)
                self.assertNotIn('path.suffix + ".tmp"', text, p)

    def test_state_files_a_request_can_write_are_atomic(self):
        """2 Dec: /api/studies recomputes inside the request and wrote studies.json in place, as did the archive step's
        cache and index; two requests at once could leave half a file. Each now goes through gexsys/atomic.py."""
        import inspect
        from gexpro import archive, studies
        for fn in (studies.current, archive.run):
            src = inspect.getsource(fn)
            self.assertNotIn(".write_text(", src.replace("atomic.write_text(", ""), fn.__qualname__)



class WriteNew(unittest.TestCase):
    def test_writes_once_never_over_an_existing_file_and_leaves_no_temporary(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a" / "x.json"
            self.assertTrue(atomic.write_new(p, "first"))
            self.assertFalse(atomic.write_new(p, "second"))
            self.assertEqual(p.read_text(encoding="utf-8"), "first")
            self.assertEqual([f.name for f in p.parent.iterdir()], ["x.json"])

if __name__ == "__main__":
    unittest.main()
