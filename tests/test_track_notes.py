"""The Track record's notes say the live facts; how each record works is behind its "?" (12 Dec 2026).

About 2,900 characters of always-visible method text sat under the cards (the owner: "bullshit random text ...
just stupid bloat"); each help entry already said it. The notes keep counts with their samples, pending plans,
early closes, copy errors and the proof link.
"""
import re
import unittest
from pathlib import Path

JS = (Path(__file__).resolve().parents[1] / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")


class Lean(unittest.TestCase):
    def test_method_text_is_gone_from_the_notes(self):
        for gone in ("Plans frozen at about 10:00 AM ET from the last", "graded the same way as the record above",
                     "Each plan uses the last GEX PRO calculation timestamped", "Rebuilt sessions come from the archive",
                     "A bounce or break means price moved at least a quarter"):
            self.assertNotIn(gone, JS)

    def test_the_facts_stay_with_their_samples(self):
        self.assertIn("Rebuilt, graded apart: ${r} morning${r === 1 ? \"\" : \"s\"}, close inside the expected move", JS)
        self.assertIn("Missed: ${c.missed} session-market", JS)
        self.assertIn("paired session${P.n === 1 ? \"\" : \"s\"} of the ${P.min_pairs} needed.`", JS)     # the hash with the result
        self.assertIn("paired sessions (${P.definition} ${P.hash}): ", JS)
        self.assertIn('$("trkOccNote").textContent = "Levels graded: C1 and P1 only."', JS)
        self.assertIn("A verdict needs ${need}+ touches.</div>", JS)
        self.assertIn("Every plan and grade is committed to a public git branch as it happens", JS)

    def test_the_help_carries_the_method(self):
        rx = re.search(r"track_reactions: \{.*?watch:", JS, re.S).group(0)
        for s in ("a quarter of the move normally expected", "13-point edge typically takes about 120 sessions",
                  "errors are clustered by day"):
            self.assertIn(s, rx)
        for k in ("track_tradier", "track_smile", "track_occ", "track"):
            self.assertRegex(JS, r"\n  %s: \{title: " % k)


if __name__ == "__main__":
    unittest.main()
