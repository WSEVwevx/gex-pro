"""Every script the site loads parses (node --check). A syntax error stops the whole page, and no other test notices:
on 2026-11-29 a newline inside a string in app.js (from a shell heredoc) blanked every page of the local site."""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = [ROOT / "dashboard/assets/app.js", ROOT / "dashboard/assets/library.js", ROOT / "dashboard/sw.js"]


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Syntax(unittest.TestCase):
    def test_every_script_parses(self):
        for f in SCRIPTS:
            with self.subTest(f.name):
                r = subprocess.run(["node", "--check", str(f)], capture_output=True, encoding="utf-8")
                self.assertEqual(r.returncode, 0, r.stderr[:600])

    def test_the_check_catches_a_broken_string(self):
        r = subprocess.run(["node", "--check", "-"], input='const a = "x\ny";', capture_output=True, encoding="utf-8")
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
