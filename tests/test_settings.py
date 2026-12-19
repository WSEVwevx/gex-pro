"""Settings (owner, 9 Dec 2026): the look of the whole site on <html data-ui>, saved in this browser."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
CSS = (ROOT / "dashboard" / "assets" / "terminal.css").read_text(encoding="utf-8")
LOOKS = ["holo", "classic", "field", "space"]


class Settings(unittest.TestCase):
    def test_page_wired_in(self):
        self.assertIn('"health", "settings", "sandbox"];', JS)
        self.assertIn('["settings", "Settings", "SET"], ["sandbox", "Sandbox", "SBX"]];', JS)
        self.assertIn('<button role="tab" data-p="settings"', HTML)
        self.assertIn('<div id="settingsView" hidden>', HTML)
        self.assertIn("settings: {title:", JS)

    def test_one_option_per_look_and_holo_is_the_default(self):
        self.assertEqual(re.findall(r'class="ui-opt" role="radio" data-ui="(\w+)"', HTML), LOOKS)
        self.assertIn('const UI_LOOKS = ["holo", "classic", "field", "space"];', JS)
        self.assertIn('if(!UI_LOOKS.includes(u)) u = "holo";', JS)
        # set before the first paint, from a fixed list only, so a stored value cannot inject anything
        self.assertIn('/^(holo|classic|field|space)$/.test(u || "") ? u : "holo"', HTML)

    def test_each_drawn_look_has_rules(self):
        for u in ("holo", "field", "space"):
            self.assertIn(f':root[data-ui="{u}"] main :is(.card,.sbx-tile){{', CSS)   # a Sandbox tile wears the look's frame
        self.assertNotIn('data-ui="classic"]', CSS)                  # Classic is the look before Holo: no rules

    def test_radio_state_follows_the_choice(self):
        self.assertIn('b.setAttribute("aria-checked", String(b.dataset.ui === u))', JS)
        self.assertIn('store.set("gex.ui", u)', JS)


if __name__ == "__main__":
    unittest.main()
