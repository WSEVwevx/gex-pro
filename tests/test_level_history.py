"""Level history takes each session from the first record that froze a plan for it (12 Dec 2026).

It read only the public full-chain record, which has had no plan since 20 Nov: every later session, graded by the
Tradier, smile and OCC records, sat in a long "Missing:" paragraph under the table instead. Now: Tradier (the levels
this PC's site showed), the public record, then the smile and OCC estimates, each borrowed day tagged; the days no
record saved are counted in the header, the dates on hover, the why behind the "?" help.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")


def merge(recs, market="NQ"):
    lines = [re.search(r"^const %s = .*$" % n, JS, re.M).group(0) for n in ("LH_ORDER", "lhMerge")]
    order = f"LH_ORDER.map(k => [k, {json.dumps(recs)}[k] || null])"
    src = "\n".join(lines + [f"const m = lhMerge({order}, {json.dumps(market)});",
                             "console.log(JSON.stringify({rows: m.rows.map(s => [s.session, s.src, s.plan.zg]), "
                             "gaps: m.gaps.map(s => s.session)}))"])
    return json.loads(subprocess.run(["node"], input=src, capture_output=True, encoding="utf-8", check=True).stdout)


def s(day, zg=None, market="NQ", status=None):
    return {"session": day, "market": market, "status": status or ("graded" if zg else "missed"),
            **({"plan": {"zg": zg}} if zg else {})}


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Merge(unittest.TestCase):
    def test_the_first_record_with_a_plan_wins(self):
        out = merge({"main": {"sessions": [s("2026-11-20", 1), s("2026-12-08"), s("2026-12-09"), s("2026-12-10")]},
                     "tradier": {"sessions": [s("2026-12-08", 2), s("2026-12-09")]},
                     "smile": {"sessions": [s("2026-12-08", 3), s("2026-12-09", 3)]},
                     "occ": {"sessions": [s("2026-12-08", 4), s("2026-12-09", 4), s("2026-12-10", 4)]}})
        self.assertEqual(out["rows"], [["2026-12-10", "occ", 4], ["2026-12-09", "smile", 3], ["2026-12-08", "tradier", 2],
                                       ["2026-11-20", "main", 1]])
        self.assertEqual(out["gaps"], [])

    def test_tradier_beats_the_public_record_on_the_same_day(self):
        out = merge({"main": {"sessions": [s("2026-12-14", 1)]}, "tradier": {"sessions": [s("2026-12-14", 2)]}})
        self.assertEqual(out["rows"], [["2026-12-14", "tradier", 2]])

    def test_the_hosted_site_has_the_public_record_and_occ(self):
        out = merge({"main": {"sessions": [s("2026-11-20", 1), s("2026-11-23"), s("2026-11-25")]},
                     "occ": {"sessions": [s("2026-11-25", 4)]}})
        self.assertEqual(out["rows"], [["2026-11-25", "occ", 4], ["2026-11-20", "main", 1]])
        self.assertEqual(out["gaps"], ["2026-11-23"])

    def test_gaps_are_days_no_record_saved_inside_the_range_and_not_pending(self):
        out = merge({"main": {"sessions": [s("2026-10-20"), s("2026-10-21", 1), s("2026-10-22"),
                                           s("2026-10-23", 2), s("2026-10-26", status="pending")]}})
        self.assertEqual(out["gaps"], ["2026-10-22"])          # 20 Oct is before the first plan; 26 Oct is today

    def test_one_market_only(self):
        out = merge({"main": {"sessions": [s("2026-12-08", 1), s("2026-12-08", 9, market="ES")]}}, "ES")
        self.assertEqual(out["rows"], [["2026-12-08", "main", 9]])

    def test_no_record_loaded(self):
        self.assertEqual(merge({}), {"rows": [], "gaps": []})


class Page(unittest.TestCase):
    def test_no_missing_paragraph_or_note_under_the_table(self):
        self.assertNotIn("Missing: ${gaps.map(", JS)
        self.assertNotIn("lhNote", JS + HTML)

    def test_the_days_not_saved_are_counted_in_the_header_with_the_dates_on_hover(self):
        self.assertIn('${gaps.length} not saved</span>', JS)
        self.assertIn("No calculation from before the open was saved for ${gaps.map(s => day(s.session)).join(", JS)

    def test_borrowed_days_are_tagged_and_the_help_says_where_each_day_comes_from(self):
        self.assertIn('LH_TAG = {tradier: "Tradier", smile: "estimate", occ: "estimate"}', JS)
        self.assertIn("<td>${esc(day(s.session))}${tag(s)}</td>", JS)
        self.assertIn("<b>Where each day comes from.</b>", JS)

    def test_chart_dates_are_spaced_from_the_newest_day(self):
        self.assertIn("if((ss.length - 1 - i) % Math.max(1, Math.ceil(ss.length / Math.max(2, Math.floor((W - pl - pr) / 70)))) === 0)", JS)
        self.assertNotIn("=== 0 || i === ss.length - 1)", JS)

    def test_the_hosted_copy_never_asks_for_this_pcs_records(self):
        self.assertIn('STATIC ? null : lhGet("/api/trackrecord-tradier"), STATIC ? null : lhGet("/api/trackrecord-smile")', JS)


if __name__ == "__main__":
    unittest.main()
