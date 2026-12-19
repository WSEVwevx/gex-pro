"""Accessibility (1.0, L4): every overlay is a labelled modal dialog that takes the focus when it opens and gives it
back when it closes; the heatmap names itself and points to the text view (the Live table)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
CSS = (ROOT / "dashboard" / "assets" / "terminal.css").read_text(encoding="utf-8")


class Dialogs(unittest.TestCase):
    def test_every_overlay_is_a_labelled_modal(self):
        overlays = re.findall(r'<div class="overlay" id="(\w+)" hidden>\s*<div class="keys-card[^"]*"([^>]*)>', HTML)
        self.assertEqual({o for o, _ in overlays}, {"keys", "scChart", "copyBox", "sbxPick", "sbxAsk"})
        for oid, attrs in overlays:
            self.assertIn('role="dialog" aria-modal="true"', attrs, oid)
            title = re.search(r'aria-labelledby="(\w+)"', attrs).group(1)
            self.assertIn(f'<h3 id="{title}">', HTML, oid)

    def test_overlays_open_and_close_through_the_focus_keeper(self):
        for oid in ("keys", "scChart", "copyBox", "sbxPick", "sbxAsk"):
            self.assertNotRegex(JS, r'\$\("%s"\)\.hidden\s*=' % oid, oid)   # only dlgShow shows or hides them
        self.assertIn("dlgFrom.focus()", JS)
        self.assertIn('el.querySelector(".ex-close")', JS)


class Charts(unittest.TestCase):
    def test_the_heatmap_names_itself(self):
        self.assertRegex(HTML, r'id="hmChart" role="figure" aria-label="[^"]*Live table[^"]*"')
        for cid in ("lhChart", "biasChart"):
            self.assertRegex(HTML, r'id="%s" role="img" aria-label="[^"]+"' % cid)


class Motion(unittest.TestCase):
    def test_reduced_motion_zeroes_every_duration(self):
        self.assertIn("@media(prefers-reduced-motion:reduce){:root{--t-fast:0ms; --t-std:0ms; --t-slow:0ms}}", CSS)
        for m in re.finditer(r"(transition|animation):([^;}]*)", CSS):
            v = m.group(2)
            self.assertTrue("var(--t-" in v or v.strip() == "none" or "--mq-dur" in v, m.group(0))
        self.assertIn(".mq-track{animation:none}", CSS)


if __name__ == "__main__":
    unittest.main()
