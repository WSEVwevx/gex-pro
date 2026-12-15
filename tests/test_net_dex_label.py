"""Net DEX is a model, and the page says so (2026-11-21): the verifier matched ES +$2,902B to the dollar, but about
$2,150B of it is matched SPX call/put pairs (box spreads) that the "dealers long calls, short puts" convention counts
as a full long delta. The number stays (the engine is unchanged); its label and help say what it is."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
LIB = (ROOT / "dashboard" / "assets" / "library.js").read_text(encoding="utf-8")


class NetDexLabel(unittest.TestCase):
    def test_the_card_says_modelled(self):
        self.assertIn("<span>modeled dealer delta, $</span>", JS)
        self.assertNotIn("<span>dealer delta, $</span>", JS)

    def test_both_help_entries_carry_the_caveat(self):
        # once, as the Net exposure entry's first line (Phase 3.3, 14 Dec 2026: no sentence in two entries); the Live
        # table's entry says it is a model and points there
        self.assertIn('ladder_side: {title: "Net exposure", tldr: "Totals for the expirations selected.", isnt: "Net DEX is a model, '
                      'not a measurement: it assumes dealers are long every call and short every put that is open."', JS)
        self.assertIn('<p>Net DEX is a model: the Net exposure "?" says why its totals can run far above dealers\' real delta.</p>', JS)
        self.assertIn("box spreads", JS)

    def test_the_glossary_says_modelled(self):
        self.assertIn("On this site it is modeled (dealers long every call, short every put)", LIB)


if __name__ == "__main__":
    unittest.main()
