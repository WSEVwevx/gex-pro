"""Defects from the ui-auditor sweep of 2026-11-21 (after PRs 51-58), each held by a test."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "dashboard" / "assets" / "terminal.css").read_text(encoding="utf-8")
HTML = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Ages(unittest.TestCase):
    def test_never_sixty_minutes(self):
        fn = next(l for l in JS.splitlines() if l.startswith("function ago(iso){"))
        cases = [0.5, 1.2, 59.4, 59.7, 60, 119.6, 1679.8, 17 * 1440]      # days: whole New York days (13 Dec 2026)
        src = fn + f"\nconsole.log(JSON.stringify({json.dumps(cases)}.map(m => ago(new Date(Date.now() - m * 60000).toISOString()))))"
        got = json.loads(subprocess.run(["node"], input=src, capture_output=True, encoding="utf-8", check=True).stdout)
        self.assertEqual(got, ["just now", "1 min ago", "59 min ago", "1 h 0 min ago", "1 h 0 min ago", "2 h 0 min ago", "28 h 0 min ago", "17 days ago"])


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ScreenerFirstLoad(unittest.TestCase):
    def test_an_empty_first_answer_is_asked_again_in_5_s(self):
        # 7 Dec 2026: opened in the first ~30 s after an app start, the page sat on "Loading" until the 2-minute timer
        src = JS.split("let scrRetry = null;", 1)[1].split(chr(10) + "function spark(", 1)[0]
        js = """
let scr = null, page = "screener", STATIC = false, rendered = 0, waits = [], answers = [{}, {stocks: [{symbol: "NVDA"}]}];
const $ = () => ({}), esc = x => x, offline = () => "off", renderScreener = () => { rendered++; };
const fetchFresh = async () => ({json: async () => answers.shift()});
const setTimeout = (f, ms) => { waits.push([f, ms]); return 1; };
let scrRetry = null;
""" + src + """
(async () => {
  await loadScreener();
  const first = [rendered, waits.length, waits[0][1]];
  waits[0][0]();
  for(let i = 0; i < 20; i++) await null;          // let the retry's fetch settle
  console.log(JSON.stringify({first, rendered, waits: waits.length, n: scr.stocks.length}));
})();"""
        got = json.loads(subprocess.run(["node"], input=js, capture_output=True, encoding="utf-8", check=True).stdout)
        self.assertEqual(got, {"first": [0, 1, 5000], "rendered": 1, "waits": 1, "n": 1})


class Heatmap(unittest.TestCase):
    def test_the_profile_leaves_room_for_candles_on_a_phone(self):
        # final audit 2026-11-21: from the plot's real width (no 300 px floor), a smaller share under 400 px
        self.assertIn('const hmGexW = () => { const p = hmPlotW(); return Math.min(190, Math.round(p * (p < 400 ? 0.28 : 0.38))); };', JS)
        self.assertIn('const hmPlotW = () => (hmChart && hmChart.timeScale().width()) || Math.max(100, el.clientWidth - 80);', JS)
        self.assertNotIn("Math.max(300, $(\"hmChart\").clientWidth - 80)", JS)
        fn = JS.split("function heatChart(", 1)[1].split(chr(10) + "}" + chr(10), 1)[0] + JS.split("function renderHeatmap(){", 1)[1].split("\n}\n", 1)[0]
        self.assertNotRegex(fn, r"\b190\s*[*/]|[*/-]\s*190\b")              # every use goes through hmGexW()

    def test_the_first_view_waits_for_a_size(self):
        self.assertIn('else if(el.clientWidth < 100){', JS)
        # one observer waits and redraws once (13 Dec 2026: each redraw used to add one; tests/test_cockpit_lines.py)
        self.assertIn("hmWait.disconnect(); hmWait = null; cfg.redraw();", JS)

    def test_the_axis_labels_are_not_called_now(self):
        self.assertNotIn("= now", HTML)
        self.assertIn("labels on the price axis: the newest saved snapshot", HTML)


class Access(unittest.TestCase):
    def test_the_closed_drawer_is_out_of_the_tab_order(self):
        self.assertRegex(HTML, r'<aside class="explain" id="explain" aria-hidden="true" inert ')
        self.assertIn('$("explain").inert = false;', JS)
        self.assertIn('$("explain").inert = true;', JS)

    def test_live_table_values_use_text_strength_colours(self):
        self.assertIn('<span class="ld-v ${pos ? "pos" : "neg"}">', JS)
        for k in ("pos", "neg"):
            self.assertIn(f".ld-v.{k}{{color:color-mix(in oklch,var(--{k}) 82%,var(--ink))}}", CSS)

    def test_a_missing_level_is_not_in_its_level_colour(self):
        self.assertIn('away(v), v == null ? "" : color);', JS)

    def test_the_bottom_bar_date_fits(self):
        self.assertIn('.published.slot_et).replace(/^[A-Z][a-z]{2}, /, "")', JS)


class Sweep20261122(unittest.TestCase):
    """The sweep of 2026-11-22 (after PR 76)."""
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_levels_in_a_sentence_are_rounded_not_cut(self):
        fns = [next(l for l in JS.splitlines() if l.startswith(p)) for p in ("const num = ", "const whole = ")]
        text = "strike 7,016.75 is 89.8 pts; 25,923.25; 999,999.50; $1,518M; 0.75"
        src = "\n".join(fns) + f"\nconsole.log(whole({json.dumps(text)}))"
        got = subprocess.run(["node"], input=src, capture_output=True, encoding="utf-8", check=True).stdout.strip()
        self.assertEqual(got, "strike 7,017 is 89.8 pts; 25,923; 1,000,000; $1,518M; 0.75")

    def test_the_backup_is_not_called_delayed_quotes_and_says_why_a_level_is_gone(self):
        self.assertIn('s.backup ? "VIX-family volatility, no option quotes" : s.chain === "tradier" ?', JS)
        self.assertIn('IV solved from each quote` : s.ref_quality === "RT" ? "real-time quotes" : "15-minute-delayed quotes"', JS)
        self.assertIn('backup === "curve" && missing.includes("Largest -GEX strike")', JS)   # the smile has its own reasons
        self.assertIn('renderLadder(L, X, ref, s.backup ? (s.chain === "occ+lse" ? "smile" : "curve") : "");', JS)

    def test_nothing_is_cut_or_covered(self):
        self.assertIn("#planCard .head{padding-right:var(--sp-6)}", CSS)
        self.assertIn(".ld-list span{overflow-wrap:anywhere}", CSS)



class PlanPreview(unittest.TestCase):
    def test_a_reading_after_the_close_previews_the_next_session_but_not_today_s(self):
        # 13 Dec 2026 (Sunday): Sunday's readings were titled "Plan for Fri, Dec 11, in review"; on a trading
        # morning the next session is today's, and the card keeps "Today's plan"
        self.assertIn("Date.parse(s.asof) > Date.parse(rs.close)", JS)
        self.assertIn("const nx = nx0 && nx0.date !== etDay(now) ? nx0 : null;", JS)
        self.assertIn("nx ? `Plan for ${day}, preview`", JS)

if __name__ == "__main__":
    unittest.main()
