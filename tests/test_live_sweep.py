"""The live sweep of 2026-11-30 (Monday, futures trading; 13 pages x NQ, ES x dark, light x 1920, 1366, 900 px).
Three defects, each held here:
- the big button offered the 16 Nov paste as if current while pastes are on hold (levels are an estimate);
- the Live table's volume figures said "unavailable" with no reason;
- at 900 px the page tabs ran off the bar (Data health could not be seen)."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "dashboard" / "assets" / "terminal.css").read_text(encoding="utf-8")


class LiveSweep(unittest.TestCase):
    def test_an_old_paste_says_so(self):
        self.assertIn('`Copy for TradingView · ${slotTxt(ws.find(w=>w.published).published.slot_et)}`', JS)   # the time says how old

    def test_missing_volume_says_why(self):
        self.assertIn('const NO_VOLUME = "unavailable: OCC open interest has no volume";', JS)
        self.assertNotIn('s.backup ? "unavailable" :', JS)

    def test_the_tabs_fit_a_narrow_window(self):
        self.assertIn("@media(min-width:821px) and (max-width:1180px){.side{padding:0 var(--sp-2);gap:0}"
                      ".side button{padding:0 var(--sp-1);font-size:var(--fs-base)}", CSS)


if __name__ == "__main__":
    unittest.main()
