"""Defects left open by the ui-auditor sweep of 13 Dec 2026 (verify-all), each held by a test."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "dashboard" / "assets" / "terminal.css").read_text(encoding="utf-8")
HTML = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")


def node(src: str):
    return json.loads(subprocess.run(["node"], input=src, capture_output=True, encoding="utf-8", check=True).stdout)


def block(start: str, end: str) -> str:
    return start + JS.split(start, 1)[1].split(end, 1)[0]


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class EarningsReach(unittest.TestCase):
    """H7a: this PC's earnings calendar stopped at Dec 1 and the Screener still said "No driver reports in the next 30
    days"; a stock with no date read "-". Inside the calendar: "none by <its last day>"; outside: "unavailable" and why."""

    def run_cells(self, scr, rows, today="2026-12-14"):
        src = ("const esc = x => String(x);\n" + block("const earnTxt = e =>", "\nfunction renderScreener(")
               + f"\nconst scr = {json.dumps(scr)};\nconsole.log(JSON.stringify({json.dumps(rows)}.map(r => earnCell(r, {json.dumps(today)}))))")
        return node(src)

    def test_inside_the_calendar_none_by_its_last_day(self):
        got = self.run_cells({"earnings_through": "2027-01-12"}, [{"earnings": None, "earn_known": True},
                                                                  {"earnings": {"date": "2027-01-28", "when": "after close"}}])
        self.assertIn(">none by Jan 12</span>", got[0])
        self.assertEqual(got[1], "Thu, Jan 28 · AMC")

    def test_a_stock_the_hosted_copy_does_not_list_is_unavailable(self):
        got = self.run_cells({"earnings_through": "2027-01-12"}, [{"earnings": None, "earn_known": False}])
        self.assertIn(">unavailable</span>", got[0])
        self.assertIn("Not in the hosted site's calendar", got[0])

    def test_a_calendar_that_ends_before_today_is_unavailable_with_why(self):
        got = self.run_cells({"earnings_through": "2026-12-01", "earnings_error": "the hosted site's copy could not be read (timed out)"},
                             [{"earnings": None, "earn_known": True}, {"earnings": {"date": "2026-11-17", "when": "after close"}}])
        self.assertIn(">unavailable</span>", got[0])
        self.assertIn("the earnings calendar ends Dec 1: the hosted site's copy could not be read (timed out)", got[0])
        self.assertEqual(got[1], "reported Tue, Nov 17 · AMC")    # not "last:": a later report may lie past the calendar's end

    def test_no_claim_of_no_reports_beyond_the_calendar(self):
        self.assertNotIn('<span class="expl">No driver reports in the next 30 days', JS)
        self.assertIn("earnReach(todayET).ok ? `<span class=\"expl\">No driver reports through ${esc(ymdShort(scr.earnings_through))}.</span>`", JS)
        self.assertIn("`<span class=\"expl\">Earnings dates unavailable: ${esc(earnReach(todayET).why)}.</span>`", JS)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ServedAtOnce(unittest.TestCase):
    def test_an_old_page_is_asked_again_in_4_s(self):
        # the app serves its last page at once while it builds a new one (speed budget: a cold open waited 2.15 s)
        src = JS.split("let scrRetry = null;", 1)[1].split(chr(10) + "function spark(", 1)[0]
        js = """
let scr = null, page = "screener", STATIC = false, rendered = 0, waits = [];
const $ = () => ({}), esc = x => x, offline = () => "off", renderScreener = () => { rendered++; };
const fetchFresh = async () => ({json: async () => ({refreshing: true, stocks: [{symbol: "NVDA"}]})});
const setTimeout = (f, ms) => { waits.push(ms); return 1; };
let scrRetry = null;
""" + src + """
(async () => { await loadScreener(); console.log(JSON.stringify([rendered, waits])); })();
"""
        self.assertEqual(node(js), [1, [4000]])                     # drawn at once, asked again in 4 s

    def test_the_sub_line_says_updating(self):
        self.assertIn('newest price ${when} ET', JS)
        self.assertIn('older than ${ageLimit("stocks")} minutes, marked)` : ""}${scr.refreshing ? " (updating)" : ""}', JS)


class QuantCells(unittest.TestCase):
    """H7b/c: Cornish-Fisher's ES and the Tradier column read "-" with no reason; Tradier's mid IVs were dropped."""

    def test_cornish_fisher_says_var_only(self):
        self.assertIn('k === "cornish_fisher" && v && v.var != null ? `<span class="qt-dim" title="The Cornish-Fisher expansion corrects the quantile (VaR) for skew and kurtosis; it gives no expected shortfall">VaR only</span>`', JS)
        self.assertIn("${es(a[k], k)}", JS)
        self.assertNotIn('`<span class="qt-dim">-</span>`;', JS)

    def test_tradier_column_shows_its_ivs_and_time(self):
        self.assertIn("const miv = TR.mid_iv || [], trIv = miv[0] != null && miv[1] != null ? `${num(50 * (miv[0] + miv[1]), 1)}%", JS)
        self.assertIn('const trAt = TR.updated_at ? Date.parse(String(TR.updated_at).replace(" ", "T") + "Z") : NaN;', JS)
        self.assertIn('title="Tradier gives Greeks and implied vols, not a model price">n/a</span>', JS)
        self.assertNotIn('${g("Price", usd(A.price), null)}', JS)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_tradier_straddle_iv_is_the_mean_of_its_two_sides(self):
        # 7 Dec Tradier answer at the 26,340 strike: call mid_iv 0.2226, put 0.2223 -> (22.26 + 22.23) / 2 = 22.245 -> "22.2%"
        line = next(l for l in JS.splitlines() if l.lstrip().startswith("const miv = TR.mid_iv || []"))
        src = ("const num = (x, d=2) => x == null || !isFinite(x) ? \"-\" : Number(x).toLocaleString(\"en-US\",{minimumFractionDigits:d,maximumFractionDigits:d});"
               "const esc = x => String(x), noTr = \"\", TR = {mid_iv: [0.2226, 0.2223]};" + line + "console.log(JSON.stringify(trIv));")
        self.assertEqual(node(src), '22.2% <span class="qt-dim">22.3 / 22.2</span>')
        src2 = src.replace("TR = {mid_iv: [0.2226, 0.2223]}", "TR = {mid_iv: [0.2226, null]}")
        self.assertIn(">unavailable</span>", node(src2))                                   # one side missing: no mean

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_tradier_time_is_utc(self):
        # gexsys/providers/tradier.py reads greeks.updated_at as UTC: 21:00:01 on Fri 11 Dec is the 4:00 PM ET close
        got = node('console.log(JSON.stringify(new Date(Date.parse(String("2026-12-11 21:00:01").replace(" ", "T") + "Z"))'
                   '.toLocaleTimeString("en-US", {timeZone: "America/New_York", hour: "numeric", minute: "2-digit"})))')
        self.assertEqual(got, "4:00 PM")


class Times(unittest.TestCase):
    def test_the_header_gives_the_time_itself(self):
        # H6: cards computed from one calculation had only "Updated 3 min ago"
        self.assertIn('Updated <b>${esc(tmET(Date.parse(s.asof)))} ET</b> · ${ago(s.asof)}</span>', JS)

    def test_track_record_cards_name_their_sessions(self):
        self.assertIn('trkSpan = trk.started && lastGraded ? ` · ${sday(trk.started)} – ${sday(lastGraded)}` : "";', JS)
        for sub in ("trkScoreSub", "trkMoveSub", "trkSplitSub"):
            line = next(l for l in JS.splitlines() if f'$("{sub}").textContent = ' in l and "trkSpan" in l)
            self.assertIn("${trkSpan}", line)
        self.assertLess(JS.index("trkSpan = trk.started"), JS.index("renderTrackMoves(ss); renderTrackSplit(ss);"))

    def test_points_contribution_names_the_day(self):
        self.assertIn('scrLive ? "Points contribution today" : `Points contribution, ${lastDay}`', JS)

    def test_neutral_bias_says_not_graded(self):
        self.assertIn('o.bias_hit == null && p.bias === "Neutral" ? `<span class="dim" title="A Neutral plan calls no direction, so it is not graded">not graded</span>`', JS)

    def test_chart_open_labels_are_month_first(self):
        # S7: "Fri 11 open" on the Cockpit and Heatmap canvases
        self.assertIn('wd: new Intl.DateTimeFormat("en-US", {...ET, weekday: "short", month: "short", day: "numeric"}),', JS)
        self.assertIn("opens.push([t, `${q.weekday} ${q.month} ${q.day}`]); }", JS)


class Layout(unittest.TestCase):
    def test_the_strip_fits_a_narrow_window(self):
        # L4: at 900 px ES's PW / EM / NET ran past the edge
        self.assertIn('<span class="tk-net"><em>NET</em>', JS)
        self.assertIn("@media(max-width:1180px){.tk{gap:var(--sp-2);padding:0 var(--sp-3)}.tk .tk-net{display:none}}", CSS)

    def test_the_wide_tables_fit_a_900_px_window(self):
        # L5/L6: the drivers table 668 px in 634 and the session log 689 in 636; measured to fit at 900 px (634/634, 636/636)
        self.assertIn("@media(min-width:821px) and (max-width:1180px){.trk-log td,.trk-log th,.scr-wrap td,.scr-wrap th{font-size:var(--fs-sm)}"
                      ".trk-log .trk-tag{white-space:normal;margin-left:0;padding:0 var(--sp-1)}.trk-log .trk-wd{display:none}.scr-wrap td:last-child{white-space:normal}}", CSS)
        self.assertIn('<span class="trk-wd">${esc(day.split(", ")[0])}, </span>', JS)
        self.assertEqual(JS.count("<tr>${dayTd}<td>${esc(s.market)}</td>"), 2)

    def test_side_by_side_cards_end_on_one_line(self):
        self.assertIn(".grid2.eq,.qt-grid.eq{align-items:stretch}", CSS)
        for row in ('<section class="grid2 plan-row eq" id="planRow">', '<div class="grid2 drv-top eq">', '<div class="qt-grid eq">'):
            self.assertIn(row, HTML)
        self.assertRegex(HTML, r'<div class="grid2 mt-3 eq">\s*<section class="card" data-help="study_levels"[ >]')

    def test_settings_preview_labels_fit(self):
        # L2: Holo's capitals made "σ to zero gamma" 111 px in an 89 px box at 1366
        self.assertIn('<i class="pv-h">σ to flip</i><i class="pv-n">−0.82σ</i><i class="pv-h">example</i>', JS)


class IndicatorChanges(unittest.TestCase):
    def test_merge_commits_are_left_out(self):
        src = (ROOT / "gexsys" / "indicator.py").read_text(encoding="utf-8")
        self.assertIn('[g, "log", "--no-merges", f"-n{limit}"', src)
        from gexsys import indicator
        self.assertFalse([c for c in indicator.recent_changes() if c["message"].startswith("Merge ")])


if __name__ == "__main__":
    unittest.main()
