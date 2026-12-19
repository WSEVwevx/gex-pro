"""The product is INTRAQ (owner, 18 Dec 2026; it was GEX PRO). Nothing a user sees may still say GEX PRO, also when
the words are split across tags, as the logo's were ("GEX <b class="pro">PRO</b>" survived the first rename, #291)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEEN = ["dashboard/index.html", "dashboard/assets/app.js", "dashboard/assets/library.js", "dashboard/manifest.webmanifest",
        "pine/nq_es_gex_levels.pine", "START.bat", "gexpro/window.py", "gexpro/server.py", "README.md"]
OLD = re.compile(r"GEX(\s|<[^>]*>|&nbsp;)+PRO\b")          # the words apart, in capitals: never the package gexpro


class ProductName(unittest.TestCase):
    def test_the_logo_says_intraq(self):
        html = (ROOT / "dashboard/index.html").read_text(encoding="utf-8")
        brand = re.search(r'<div class="brand">.*?</svg>(.*?)</div>', html).group(1)
        self.assertEqual(re.sub(r"<[^>]+>", "", brand), "INTRAQ")
        self.assertIn("<title>INTRAQ</title>", html)

    def test_nothing_a_user_sees_says_the_old_name(self):
        for name in SEEN:
            text = (ROOT / name).read_text(encoding="utf-8")
            # the notes that say what it used to be called are the only places left
            hits = [m.group(0) for m in OLD.finditer(text)
                    if not re.search(r"called GEX PRO|was GEX PRO|it was GEX PRO", text[max(0, m.start() - 12):m.end() + 4])]
            self.assertEqual(hits, [], name)


if __name__ == "__main__":
    unittest.main()
