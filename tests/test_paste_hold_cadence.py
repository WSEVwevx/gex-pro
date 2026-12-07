"""The Indicator page's paste card states the cadence. The hold on estimates (sweep, 28 Nov 2026) ended on 2 Dec 2026:
Cboe is gone, so the OCC estimate is pasted every slot."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Cadence(unittest.TestCase):
    def test_the_card_text_follows_the_hold(self):
        js = (ROOT / "dashboard/assets/app.js").read_text(encoding="utf-8")
        html = (ROOT / "dashboard/index.html").read_text(encoding="utf-8")
        self.assertIn('id="indCadence"', html)
        self.assertIn('$("indCadence").textContent = "A new paste every 30 minutes (:00 and :30 ET), plus 9:45 AM ET.";', js)
        self.assertNotIn("On hold while the levels are an OCC estimate", js)   # pasted since 2 Dec 2026


if __name__ == "__main__":
    unittest.main()
