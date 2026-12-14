"""Defects found by the ui-auditor re-sweep of 14 Dec 2026 (after #271), each held by a test."""
import json
import shutil
import subprocess
import unittest
from datetime import datetime, timezone
from pathlib import Path

from feeds import drivers as D
from gexsys import pipeline

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "dashboard" / "assets" / "terminal.css").read_text(encoding="utf-8")
NUM = ('const num = (x, d=2) => x == null || !isFinite(x) ? "-" : Number(x).toLocaleString("en-US",'
       '{minimumFractionDigits:d,maximumFractionDigits:d}); const esc = x => String(x);')


def node(src: str):
    return json.loads(subprocess.run(["node"], input=src, capture_output=True, encoding="utf-8", check=True).stdout)


def block(start: str, end: str) -> str:
    return start + JS.split(start, 1)[1].split(end, 1)[0]


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ReferenceFormula(unittest.TestCase):
    """Levels' headline read 7,108.38 over "SPX 7,066.17 × basis 1.00057" (= 7,070.20): the line named the index's
    Friday close while the headline was the overnight SPXW parity forward. The line now names the number converted."""

    def sub(self, s, mp, market="ES", source="SPX"):
        src = (NUM + f"const market = {json.dumps(market)};" + block("function refName(", "\nfunction renderHero(")
               + f"\nconsole.log(JSON.stringify(refSub({json.dumps(s)}, {{source: {json.dumps(source)}}}, {json.dumps(mp)})))")
        return node(src)

    def test_the_forward_line_adds_up_to_the_headline(self):
        # 14 Dec 2026, 1:31 AM ET, ES: forward 7,104.29994792364 x factor 1.000574921 -> 7,108.38 (the headline)
        s = {"ref_price": 7104.29994792364, "forward": {"reference_source": "SPXW 2026-12-14 parity forward"}}
        got = self.sub(s, {"method": "ratio", "factor": 1.000574921, "source_ref": 7066.17})
        self.assertEqual(got, "SPXW options' forward 7,104.30 × basis 1.00057, not the live futures price")
        self.assertAlmostEqual(7104.29994792364 * 1.000574921, 7108.38, delta=0.005)

    def test_a_carried_back_forward_says_so(self):
        s = {"ref_price": 7100.0, "forward": {"reference_source": "SPXW 2026-12-18 parity forward carried back 4.3 days (r 4.50%, q 0.00%)"}}
        self.assertTrue(self.sub(s, {"method": "ratio", "factor": 1.0})
                        .startswith("SPXW options' forward, carried back 7,100.00 × basis 1.00000"))

    def test_the_quoted_price_keeps_the_index_name(self):
        s = {"ref_price": 7066.17, "forward": {"reference_source": "quoted price (no parity forward fitted)"}}
        self.assertEqual(self.sub(s, {"method": "ratio", "factor": 1.000574921}),
                         "SPX 7,066.17 × basis 1.00057, not the live futures price")

    def test_a_reference_moved_with_the_future_is_the_live_future(self):
        # NQ, 14 Dec 2026 1:21 AM ET: NDXP options do not trade overnight; the reference follows NQ 26,410.25
        s = {"ref_price": 26393.93, "forward": {"moved_at": "2026-12-14T06:21:00+00:00", "reference_source": "NQ futures 26,410.25"}}
        got = self.sub(s, {"method": "ratio", "factor": 1.000618}, market="NQ", source="NDX")
        self.assertTrue(got.startswith("The live NQ future: NDX options are not trading"), got)
        self.assertNotIn("26,312", got)

    def test_an_offset_mapping_adds_its_basis(self):
        s = {"ref_price": 7000.0, "forward": {}}
        self.assertEqual(self.sub(s, {"method": "offset", "offset": -12.5, "factor": 1}),
                         "SPX 7,000.00 − basis 12.50, not the live futures price")


class ReferenceTime(unittest.TestCase):
    """The same headline read "Dec 11, 4:00 PM ET" (the index's close) over a price the overnight option quotes made."""

    FWD = {"options_live": True, "reference_source": "SPXW 2026-12-14 parity forward"}

    def test_an_overnight_forward_takes_the_quotes_time(self):
        self.assertTrue(pipeline._forward_overnight(self.FWD, datetime(2026, 12, 14, 6, 31, tzinfo=timezone.utc)))

    def test_the_cash_session_keeps_the_index_time(self):
        # 10:00 AM ET: the index quote is live; its own time stays the reference's time
        self.assertFalse(pipeline._forward_overnight(self.FWD, datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)))

    def test_a_quoted_or_closed_reference_is_left_alone(self):
        at = datetime(2026, 12, 14, 6, 31, tzinfo=timezone.utc)
        self.assertFalse(pipeline._forward_overnight(dict(self.FWD, options_live=False), at))
        self.assertFalse(pipeline._forward_overnight({"options_live": True, "reference_source": "quoted price (no parity forward fitted)"}, at))
        self.assertFalse(pipeline._forward_overnight(None, at))

    def test_the_pipeline_uses_it(self):
        src = (ROOT / "gexsys" / "pipeline.py").read_text(encoding="utf-8")
        self.assertIn('elif _forward_overnight(res.forward, snap.fetched_at):', src)
        self.assertIn('summary["ref_time"] = snap.fetched_at.isoformat()', src)


def ext_chart(last_t, pre_start=None):
    period = {"regular": {"start": 1000, "end": 2000}}
    if pre_start is not None:
        period["pre"] = {"start": pre_start, "end": 1000}
    return json.dumps({"chart": {"result": [{"meta": {"regularMarketPrice": 100, "chartPreviousClose": 99, "currentTradingPeriod": period},
                                             "timestamp": [1500, last_t], "indicators": {"quote": [{"close": [100, 101]}]}}]}}).encode()


class ExtendedSession(unittest.TestCase):
    """Friday 7:28-7:59 PM ET prints read "PRE" on Monday at 1 AM: Yahoo's periods are Monday's, so any print before
    Monday's open looked pre-market. A print before today's pre-market opened is the last session's after-hours."""

    def test_before_todays_pre_market_is_after_hours(self):
        self.assertEqual(D.parse_intraday(ext_chart(400, pre_start=500))["ext"]["session"], "after")

    def test_inside_pre_market_is_pre(self):
        self.assertEqual(D.parse_intraday(ext_chart(700, pre_start=500))["ext"]["session"], "pre")

    def test_after_the_close_is_after_hours(self):
        self.assertEqual(D.parse_intraday(ext_chart(2100, pre_start=500))["ext"]["session"], "after")

    def test_without_a_pre_period_the_old_rule_holds(self):
        self.assertEqual(D.parse_intraday(ext_chart(400))["ext"]["session"], "pre")

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_summary_names_the_session_and_its_time(self):
        src = ("const ET = {timeZone: 'America/New_York'}; const etDay = d => d.toLocaleDateString('en-US', ET);"
               + block("const tmET = ms =>", "\nconst ckSg") + block("function extLabel(", "\nconst SCR_COLS")
               + "\nconsole.log(JSON.stringify([extLabel([{ext: {session: 'after', time: '2026-12-12T00:59:00Z'}}, {ext: null}]),"
                 " extLabel([{ext: {session: 'pre', time: '2026-12-14T12:00:00Z'}}, {ext: {session: 'after', time: '2026-12-12T00:59:00Z'}}])]))")
        got = node(src)
        self.assertTrue(got[0].startswith("After-hours moves (to ") and got[0].endswith("7:59 PM ET) imply"), got[0])
        self.assertTrue(got[1].startswith("Pre / after-hours moves (to "), got[1])

    def test_each_tag_has_its_time(self):
        self.assertIn('title="${esc(extAt(r.ext))}"', JS)


class Layout(unittest.TestCase):
    def test_scorecard_rows_without_sessions_say_so(self):
        self.assertIn('no sessions yet</td><td class="m">0</td>', JS)
        self.assertIn('<span class="dim">none yet</span>', JS)
        self.assertNotIn('rp.mean == null ? "-"', JS)

    def test_charm_clock_fits_900(self):
        self.assertIn(".ck-clkw .ck-clkt th,.ck-clkw .ck-clkt td{padding:var(--sp-1)}", CSS)

    def test_no_text_cursor_outside_fields(self):
        # Edge's caret browsing drew a blinking cursor on every page where text was clicked; inputs keep theirs
        self.assertIn("html{caret-color:transparent}input,textarea,select,[contenteditable]{caret-color:auto}", CSS)

    def test_preview_value_fits_1366(self):
        self.assertIn("@media(max-width:1600px){.ui-sw .pv-n{font-size:var(--fs-md)}}", CSS)


if __name__ == "__main__":
    unittest.main()
