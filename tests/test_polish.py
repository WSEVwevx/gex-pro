"""Server-written text reads like a finished product (12 Dec 2026 sweep of every tab).

Data health showed "14 session(s)", "1 day(s) lost", raw dates (2026-11-20), "DEGRADED", and the Tradier row's checks
as codes ("NDX checks: V1 not comparable, V2 pass"); Quant showed rule file paths; the options chip said "not shown
real time" every evening and weekend, when quote freshness cannot be measured at all.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")


def run(fn, cases, extra=()):
    lines = [re.search(r"^const %s = .*$" % n, JS, re.M).group(0) for n in (*extra, fn)]
    src = "\n".join(lines + [f"console.log(JSON.stringify({json.dumps(cases)}.map(c => {fn}(...c))))"])
    return json.loads(subprocess.run(["node"], input=src, capture_output=True, encoding="utf-8", check=True).stdout)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Polish(unittest.TestCase):
    def test_plurals_follow_their_number(self):
        got = run("polish", [["nothing to grade since x: 14 session(s) after it have no plan", 2026],
                             ["1 day(s) lost, can't be rebuilt", 2026], ["0 qualifying session-market(s) of 8 computed", 2026],
                             ["6 missed session(s), newest Dec 11", 2026], ["file(s) waiting", 2026],
                             ["1,000 match(es)", 2026], ["1 match(es)", 2026]], extra=("MON3",))
        self.assertEqual(got, ["nothing to grade since x: 14 sessions after it have no plan", "1 day lost, can't be rebuilt",
                               "0 qualifying session-markets of 8 computed", "6 missed sessions, newest Dec 11",
                               "files waiting", "1,000 matches", "1 match"])

    def test_dates_and_shouting(self):
        got = run("polish", [["nothing to grade since 2026-11-20 (2026-11-23 to 2026-12-11)", 2026],
                             ["history 2024-11-07 to 2026-11-11", 2026], ["the last calculation was DEGRADED", 2026],
                             ["2026-12-10: 1 day(s) lost", 2026], [None, 2026], ["at 2026-12-10T12:00:00Z", 2026]], extra=("MON3",))
        self.assertEqual(got, ["nothing to grade since Nov 20 (Nov 23 to Dec 11)", "history Nov 7, 2024 to Nov 11",
                               "the last calculation was degraded", "Dec 10: 1 day lost", "", "at 2026-12-10T12:00:00Z"])

    def test_definition_version_label(self):
        self.assertEqual(run("defVer", [["studies/rules/opex_pin_v1.json"], ["positioning_v2.json"], ["other"], [None]]),
                         ["v1", "v2", "other", ""])


class Wired(unittest.TestCase):
    def test_data_health_messages_go_through_polish(self):
        self.assertIn('msg = polish(r.error || r.note || r.detail || "")', JS)

    def test_options_chip_says_closed_outside_the_session(self):
        self.assertIn('(cashNow ? "not confirmed real-time" : "cash session closed")', JS)
        self.assertIn('"not confirmed real-time" : "outside cash hours"', JS)
        self.assertNotRegex(JS, "not shown real.time")

    def test_quant_shows_versions_and_dates(self):
        self.assertIn('title="${esc(r.study || "")}">${esc(defVer(r.study))}</span>', JS)
        self.assertNotIn("Definition studies/quant/", JS)
        self.assertIn("vol pts · ${sdayY(R.first)} to ${sdayY(R.last)}", JS)



class TradierRecordRow(unittest.TestCase):
    def test_times_in_et_words(self):
        from trackrecord.tradier_series import when_et
        self.assertEqual(when_et("2026-12-13T06:11:31.316125+00:00"), "Sun 13 Dec 1:11 AM ET")
        self.assertEqual(when_et("2026-07-06T16:05:00Z"), "Mon 6 Jul 12:05 PM ET")      # summer: EDT
        self.assertEqual(when_et("not a time"), "not a time")

if __name__ == "__main__":
    unittest.main()
