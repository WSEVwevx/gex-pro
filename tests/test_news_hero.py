"""The News page's top card (3 Dec 2026): the next high/medium US release, the move priced in, and the week strip with
one dot per release. The dots are <i> elements, so they need display:inline-block or their size is ignored (the first
build showed an empty strip)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "dashboard" / "assets" / "terminal.css").read_text(encoding="utf-8")
HTML = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")


class NewsHero(unittest.TestCase):
    def test_the_card_has_its_place(self):
        self.assertIn('<div id="newsHero" class="news-hero"></div>', HTML)
        self.assertIn("function newsHero(nh, now){", JS)

    def test_week_dots_are_visible(self):
        self.assertIn('<i class="dot ${e.impact === "High" ? "bad" : "warn"}', JS)
        rule = re.search(r"\.nh-week \.dot\{([^}]*)\}", CSS)
        self.assertIsNotNone(rule)
        self.assertIn("display:inline-block", rule.group(1))


if __name__ == "__main__":
    unittest.main()
