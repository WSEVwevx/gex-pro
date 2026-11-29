"""GEX PRO 1.0 R1 to R3 (gexpro/about.py): one version, the About payload, the logs, and backup and restore on a scratch
folder. No network: git is stubbed."""
import json
import logging
import re
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import gexpro
from gexpro import about as A

ROOT = Path(__file__).resolve().parents[1]


class Version(unittest.TestCase):
    def test_one_version(self):
        py = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertEqual(re.search(r'^version = "([^"]+)"', py, re.M).group(1), gexpro.__version__)
        self.assertRegex(gexpro.__version__, r"^\d+\.\d+\.\d+(rc\d+)?$")

    def test_the_title_label(self):
        self.assertEqual(A.label("1.0.0rc1"), "1.0 rc1")
        self.assertEqual(A.label("1.0.0"), "1.0")
        self.assertEqual(A.label("1.2.3"), "1.2.3")

    def test_the_window_title_carries_version_and_market(self):
        js = (ROOT / "dashboard/assets/app.js").read_text(encoding="utf-8")
        self.assertIn('document.title = `GEX PRO${about && about.label ? " " + about.label : ""} · ${market}`;', js)


class Payload(unittest.TestCase):
    def comp(self, behind="3"):
        calls = []

        def git(*a):
            calls.append(a)
            return {"rev-parse": "abc1234", "rev-list": behind}.get(a[0], "")
        c = A.AboutComponent(git_fn=git, opener=lambda p: calls.append(("open", p)))
        return c, calls

    def test_local(self):
        c, calls = self.comp()
        p = c.payload(local=True)
        self.assertEqual((p["version"], p["commit"], p["behind"]), (gexpro.__version__, "abc1234", 3))
        self.assertEqual(p["disclaimer"], "Not investment advice. Levels are estimates.")
        self.assertTrue(p["data_dir"].endswith("gexsys"))

    def test_behind_unknown(self):
        c, _ = self.comp(behind="")
        self.assertIsNone(c.payload(local=True)["behind"])

    def test_the_hosted_copy_has_no_local_paths(self):
        c, _ = self.comp()
        with tempfile.TemporaryDirectory() as d:
            c.build_static(Path(d), Path(d))
            p = json.loads((Path(d) / "about.json").read_text(encoding="utf-8"))
        self.assertEqual(set(p), {"version", "label", "commit", "disclaimer"})

    def test_open_folder_is_an_action(self):
        c, calls = self.comp()
        self.assertNotIn("/api/about/open-folder", c.routes())
        with tempfile.TemporaryDirectory() as d, mock.patch.dict("os.environ", {"LOCALAPPDATA": d}):
            self.assertEqual(c.actions()["/api/about/open-folder"]({})[0], 200)
        self.assertEqual(calls[-1], ("open", str(Path(d) / "gexsys")))


class Backup(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        self.src = self.tmp / "src"
        (self.src / "snapshots/NQ-OCC/20261127").mkdir(parents=True)
        (self.src / "snapshots/NQ-OCC/20261127/a.json").write_text('{"x": 1}', encoding="utf-8")
        (self.src / "trackrecord").mkdir()
        (self.src / "trackrecord/history.csv").write_text("session\n2026-11-27\n", encoding="utf-8")
        (self.src / "studies.json").write_text("{}", encoding="utf-8")
        (self.src / "lse").mkdir()
        (self.src / "lse/key-cache.json").write_text("secret-ish", encoding="utf-8")   # never in a backup

    def test_backup_takes_only_the_kept_parts(self):
        z = A.backup(self.tmp / "out", self.src, now=datetime(2026, 11, 29, 2, 0, tzinfo=timezone.utc))
        self.assertEqual(z.name, "gexpro-backup-20261129-020000Z.zip")
        names = sorted(zipfile.ZipFile(z).namelist())
        self.assertEqual(names, ["snapshots/NQ-OCC/20261127/a.json", "studies.json", "trackrecord/history.csv"])

    def test_restore_fills_gaps_and_never_overwrites(self):
        z = A.backup(self.tmp / "out", self.src)
        dest = self.tmp / "dest"
        (dest / "trackrecord").mkdir(parents=True)
        (dest / "trackrecord/history.csv").write_text("graded, keep me\n", encoding="utf-8")
        self.assertEqual(A.restore(z, dest), {"restored": 2, "kept": 1})
        self.assertEqual((dest / "trackrecord/history.csv").read_text(encoding="utf-8"), "graded, keep me\n")
        self.assertEqual((dest / "snapshots/NQ-OCC/20261127/a.json").read_text(encoding="utf-8"), '{"x": 1}')
        self.assertEqual(A.restore(z, dest), {"restored": 0, "kept": 3})

    def test_restore_refuses_a_foreign_or_escaping_zip(self):
        for name in ("../evil.txt", "lse/key.json", "snapshots/../../evil.txt"):
            bad = self.tmp / "bad.zip"
            with zipfile.ZipFile(bad, "w") as z:
                z.writestr(name, "x")
            with self.assertRaises(ValueError, msg=name):
                A.restore(bad, self.tmp / "dest2")
        self.assertFalse((self.tmp / "evil.txt").exists())


class Logs(unittest.TestCase):
    def test_rotating_10mb_x5(self):
        with tempfile.TemporaryDirectory() as d:
            root = logging.getLogger()
            before = list(root.handlers)
            path = A.setup_logs(Path(d))
            h = [x for x in root.handlers if x not in before][0]
            try:
                self.assertEqual((h.maxBytes, h.backupCount), (10 * 1024 * 1024, 5))
                logging.getLogger("gexpro.test").warning("hello")
                h.flush()
                self.assertIn('"msg":"hello"', path.read_text(encoding="utf-8"))
            finally:
                root.removeHandler(h)
                h.close()


if __name__ == "__main__":
    unittest.main()
