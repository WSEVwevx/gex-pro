"""Age limits (gexsys/freshness.py): one table for the site's "behind" notes and the levels ledger, each limit above the
cadence that feeds it (configs/free_*.json, the Tradier tier), and the page's helpers (dashboard/assets/app.js
stateAt / ageLimit / overAge / hmAsOf) run in node on a fixed calendar."""
import json
import re
import shutil
import subprocess
import unittest
from datetime import timedelta
from pathlib import Path

from gexpro import ledger
from gexsys import freshness
from gexsys.providers import tradier

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")


class Table(unittest.TestCase):
    def test_one_table_for_the_ledger_and_the_site(self):
        for w in ("pc", "hosted"):
            self.assertEqual(ledger.AGE[w], {s: timedelta(minutes=m) for s, m in freshness.LEVELS[w].items()})
            self.assertEqual(set(freshness.LEVELS[w]), set(freshness.STATES))
        self.assertEqual(freshness.page()["levels"], freshness.LEVELS)

    def test_each_limit_is_above_the_cadence_that_feeds_it(self):
        for f in ("free_nq.json", "free_es.json"):
            r = json.loads((ROOT / "configs" / f).read_text(encoding="utf-8"))["refresh"]
            pc = freshness.LEVELS["pc"]
            self.assertGreater(pc["RTH"] * 60, r["rth_seconds"])            # OCC + LSE: every 5 min
            self.assertGreater(pc["ETH"] * 60, r["eth_seconds"])
            self.assertGreater(pc["CLOSED"] * 60, r["closed_seconds"])
            self.assertGreater(pc["HOLIDAY"] * 60, r["closed_seconds"])
        self.assertGreaterEqual(freshness.PAGE_RTH_TRADIER * 60, 2 * tradier.TIER_RTH_S)   # two missed passes
        self.assertLess(freshness.PAGE_RTH_TRADIER, freshness.LEVELS["pc"]["RTH"])


def piece(start, end="\n}"):
    return start + JS.split(start, 1)[1].split(end, 1)[0] + end


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Page(unittest.TestCase):
    # Mon 14 Dec 2026, ET: cash 9:30 AM-4:00 PM (14:30-21:00 UTC), halt 5-6 PM, then overnight
    CAL = {"states": [["2026-12-14T00:00:00Z", "ETH"], ["2026-12-14T14:30:00Z", "RTH"], ["2026-12-14T21:00:00Z", "ETH"],
                      ["2026-12-14T22:00:00Z", "CLOSED"], ["2026-12-14T23:00:00Z", "ETH"]]}

    def run_js(self, expr, static=False):
        data = {"calendar": self.CAL, "freshness": freshness.page()}
        js = (f"const STATIC = {json.dumps(static)}; let data = {json.dumps(data)};\n"
              + piece("const dur = ms =>", ";\n") + "\n" + piece("function stateAt(") + "\n" + piece("function stateSpan(") + "\n"
              + "const STATE_WORD = " + JS.split("const STATE_WORD = ", 1)[1].split(";\n", 1)[0] + ";\n"
              + piece("function ageLimit(") + "\n" + piece("function overAge(") + "\n"
              + f"console.log(JSON.stringify({expr}));")
        return json.loads(subprocess.run(["node"], input=js, capture_output=True, encoding="utf-8", check=True).stdout)

    def ms(self, iso):
        return f'Date.parse("{iso}")'

    def test_the_state_and_its_limit(self):
        self.assertEqual(self.run_js(f'stateAt({self.ms("2026-12-14T15:00:00Z")})'), "RTH")
        self.assertEqual(self.run_js(f'stateAt({self.ms("2026-12-14T21:00:00Z")})'), "ETH")      # at the change: the new state
        self.assertEqual(self.run_js(f'stateAt({self.ms("2026-12-14T22:30:00Z")})'), "CLOSED")
        self.assertIsNone(self.run_js(f'stateAt({self.ms("2026-12-13T23:00:00Z")})'))            # before the calendar: unknown
        self.assertEqual(self.run_js(f'ageLimit("levels", {self.ms("2026-12-15T03:00:00Z")})'), 35)
        self.assertEqual(self.run_js(f'ageLimit("levels", {self.ms("2026-12-14T15:00:00Z")})', static=True), 15)
        self.assertEqual(self.run_js(f'ageLimit("candles", {self.ms("2026-12-14T15:00:00Z")})'), 20)
        self.assertIsNone(self.run_js(f'ageLimit("candles", {self.ms("2026-12-14T22:30:00Z")})'))   # futures shut: none
        self.assertIsNone(self.run_js(f'ageLimit("stocks", {self.ms("2026-12-15T03:00:00Z")})'))    # outside the cash session

    def test_over_its_limit_says_so(self):
        now = self.ms("2026-12-15T03:00:00Z")                                                       # 10:00 PM ET, overnight
        self.assertEqual(self.run_js(f'overAge({now} - 35 * 60000, "levels", {now})'), "")          # at the limit: fine
        self.assertEqual(self.run_js(f'overAge({now} - 42 * 60000, "levels", {now})'),
                         "42 min old: over its 35-minute limit overnight")
        self.assertEqual(self.run_js(f'overAge({now} - 200 * 60000, "levels", {now})'),
                         "3h 20m old: over its 35-minute limit overnight")
        self.assertEqual(self.run_js(f'overAge({now} - 600 * 60000, "stocks", {now})'), "")          # no limit overnight
        rth = self.ms("2026-12-14T16:00:00Z")
        self.assertEqual(self.run_js(f'overAge({rth} - 21 * 60000, "candles", {rth})'),
                         "21 min old: over its 20-minute limit in the cash session")

    def test_just_after_a_change_of_state(self):
        # 6 PM reopen (23:00 UTC): the last bar ended at the 5 PM halt. At 6:10 PM it is 70 min old, but the futures were
        # shut (no candle limit) and ETH began 10 min ago: not behind. At 6:31 PM, 30 min into ETH with no new bar: behind
        bar = self.ms("2026-12-14T22:00:00Z")
        self.assertEqual(self.run_js(f'overAge({bar}, "candles", {self.ms("2026-12-14T23:10:00Z")})'), "")
        self.assertEqual(self.run_js(f'overAge({bar}, "candles", {self.ms("2026-12-14T23:31:00Z")})'),
                         "91 min old: over its 30-minute limit overnight")
        # the cash open (14:30 UTC): levels from 9:10 AM ET are 23 min old at 9:33, within ETH's 35 + 3 min since the open
        lv = self.ms("2026-12-14T14:10:00Z")
        self.assertEqual(self.run_js(f'overAge({lv}, "levels", {self.ms("2026-12-14T14:33:00Z")})'), "")
        self.assertEqual(self.run_js(f'overAge({lv}, "levels", {self.ms("2026-12-14T14:37:00Z")})'),
                         "27 min old: over its 6-minute limit in the cash session")
        # a level that was already over the old state's limit stays behind across the change
        old = self.ms("2026-12-14T13:40:00Z")                                    # 50 min before the open
        self.assertNotEqual(self.run_js(f'overAge({old}, "levels", {self.ms("2026-12-14T14:31:00Z")})'), "")

    def slow(self, now, asof, chain="tradier", table=True):
        """The page's own lines that decide the "behind" banner (render), on a fixed clock."""
        m = re.search(r"\n(  const ageS = .*?\n    : !!overAge\(Date\.parse\(s\.asof\), \"levels\"\)\);\n)", JS, re.S)
        self.assertIsNotNone(m, "the page's slow rule moved: update this test")
        block = m.group(1).replace("Date.now()", "NOW").replace("new Date()", "new Date(NOW)")
        block = block.replace('overAge(Date.parse(s.asof), "levels")', 'overAge(Date.parse(s.asof), "levels", NOW)')
        block = block.replace('ageLimit("levels")', 'ageLimit("levels", NOW)')
        cal = dict(self.CAL, sessions=[{"date": "2026-12-14", "open": "2026-12-14T14:30:00Z", "close": "2026-12-14T21:00:00Z"}])
        data = {"calendar": cal, **({"freshness": freshness.page()} if table else {})}
        js = (f"const STATIC = false; let data = {json.dumps(data)}; const NOW = Date.parse({json.dumps(now)});\n"
              f"const s = {{asof: {json.dumps(asof)}, chain: {json.dumps(chain)}}};\n"
              + piece("const dur = ms =>", ";\n") + "\n" + piece("function stateAt(") + "\n" + piece("function stateSpan(") + "\n"
              + "const STATE_WORD = " + JS.split("const STATE_WORD = ", 1)[1].split(";\n", 1)[0] + ";\n"
              + piece("function ageLimit(") + "\n" + piece("function overAge(") + "\n"
              + "const etDay = d => new Date(d).toISOString().slice(0, 10);\n" + piece("function sessionPhase(") + "\n"
              + block + "console.log(JSON.stringify(slow));")
        return json.loads(subprocess.run(["node"], input=js, capture_output=True, encoding="utf-8", check=True).stdout)

    def test_the_behind_rule(self):
        self.assertFalse(self.slow("2026-12-14T16:00:00Z", "2026-12-14T15:57:30Z"))              # cash, Tradier 2.5 min
        self.assertTrue(self.slow("2026-12-14T16:00:00Z", "2026-12-14T15:56:30Z"))               # 3.5 min > 3
        self.assertFalse(self.slow("2026-12-14T16:00:00Z", "2026-12-14T15:55:00Z", chain="occ+lse"))  # 5 < 6
        self.assertTrue(self.slow("2026-12-14T16:00:00Z", "2026-12-14T15:56:30Z", table=False))  # no table: 3 min still
        self.assertFalse(self.slow("2026-12-15T03:00:00Z", "2026-12-15T02:30:00Z"))              # overnight 30 < 35
        self.assertTrue(self.slow("2026-12-15T03:00:00Z", "2026-12-15T02:20:00Z"))               # overnight 40 > 35
        self.assertFalse(self.slow("2026-12-15T03:00:00Z", "2026-12-15T00:00:00Z", table=False))  # no table: as before

    def test_where_the_page_uses_it(self):
        self.assertTrue('h.last_error && h.holds_latest ? "the options source has given nothing newer since" : "the refresh is behind"' in JS, 'h.last_error && h.holds_latest ? "the options source has given nothing newer since" : "the refresh is behind"')
        self.assertTrue('const old = r.time ? overAge(Date.parse(r.time), "stocks") : ""' in JS, 'const old = r.time ? overAge(Date.parse(r.time), "stocks") : ""')
        self.assertTrue('s.chain === "tradier" ? (FR ? FR.levels_rth_tradier : 3) : (FR && ageLimit("levels")) || 6;' in JS, 's.chain === "tradier" ? (FR ? FR.levels_rth_tradier : 3) : (FR && ageLimit("levels")) || 6;')
        self.assertTrue("(cashNow ? ageS > 60 * rthMin" in JS, "(cashNow ? ageS > 60 * rthMin")
        self.assertTrue(': !!overAge(Date.parse(s.asof), "levels"));' in JS, ': !!overAge(Date.parse(s.asof), "levels"));')
        self.assertTrue('"the refresh is behind"} ${esc(STATE_WORD[stateAt(Date.now())] || "")}' in JS, '"the refresh is behind"} ${esc(STATE_WORD[stateAt(Date.now())] || "")}')
        self.assertTrue('hmAsOf(ckView, "1m", ckReplay == null)' in JS, 'hmAsOf(ckView, "1m", ckReplay == null)')                                # not in a replay
        self.assertTrue('overAge((c[0] + tfS) * 1000, "candles")' in JS, 'overAge((c[0] + tfS) * 1000, "candles")')                                 # a bar from its end
        self.assertTrue('overAge(Date.parse(scr.prices_asof), "stocks")' in JS, 'overAge(Date.parse(scr.prices_asof), "stocks")')
        self.assertTrue("newest price ${when} ET" in JS, "newest price ${when} ET")


if __name__ == "__main__":
    unittest.main()
