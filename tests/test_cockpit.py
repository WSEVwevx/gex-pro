"""The Cockpit tab (dashboard/assets/app.js, "// ---------- Cockpit:"): its numbers, run in node on fixed inputs.

The regime line is the one new number: (close of the last candle that had closed by a snapshot - that snapshot's
zero gamma in futures) / today's sigma. The first-touch rule is the track record's (trackrecord/reactions.py react),
checked against the Python function on random 1-minute days (fixed seed)."""
import json
import random
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from trackrecord import reactions

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
CK = JS.split("// ---------- Cockpit:", 1)[1].split("// ---------- glossary:", 1)[0]


def piece(start, end="\n}"):
    return start + JS.split(start, 1)[1].split(end, 1)[0] + end


SRC = "\n".join([next(l for l in CK.splitlines() if l.startswith("const CK_")) for _ in [0]]
                + [l for l in CK.splitlines() if l.startswith("const CK_")][1:]
                + [piece("function colFut("), piece("function ckRegimeLine("), piece("function ckTouches("), piece("function ckLadder(")])


def run(expr):
    js = SRC + "\nconsole.log(JSON.stringify(" + expr + "));"
    return json.loads(subprocess.run(["node"], input=js, capture_output=True, encoding="utf-8", check=True).stdout)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class RegimeLine(unittest.TestCase):
    CANDLES = [[1000, 0, 0, 0, 100.0], [1060, 0, 0, 0, 110.0], [1120, 0, 0, 0, 90.0], [5000, 0, 0, 0, 95.0]]

    def line(self, cols, frm=0, to=10 ** 9, sigma=10.0, factor=1.0, offset=0.0):
        return run(f"ckRegimeLine({json.dumps(self.CANDLES)}, {json.dumps(cols)}, {factor}, {offset}, {sigma}, 60, {frm}, {to})")

    def test_the_formula(self):
        # a snapshot at 1125 sees the candle that closed at 1120 (opened 1060, close 110), not the one still open
        self.assertEqual(self.line([{"t": 1125, "zg": 100.0}]), [[1125, 1.0]])
        # in futures: zg x factor + offset
        self.assertEqual(self.line([{"t": 1125, "zg": 50.0}], factor=2.0, offset=-5.0), [[1125, (110 - 95) / 10]])

    def test_no_look_ahead_and_no_stale_candle(self):
        self.assertEqual(self.line([{"t": 1059, "zg": 100.0}]), [])           # no candle has closed yet
        self.assertEqual(self.line([{"t": 3000, "zg": 100.0}]), [])           # the last close is 1,820 s old
        self.assertEqual(self.line([{"t": 1125, "zg": None}]), [])
        self.assertEqual(self.line([{"t": 1125, "zg": 100.0}], frm=2000), [])
        self.assertEqual(self.line([{"t": 1125, "zg": 100.0}], sigma=0), [])

    def test_columns_in_any_order(self):
        got = self.line([{"t": 1185, "zg": 100.0}, {"t": 1125, "zg": 100.0}])
        self.assertEqual(got, [[1125, 1.0], [1185, -1.0]])


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Ladder(unittest.TestCase):
    def test_states(self):
        lv = [["CW", 1300], ["C1", 1110], ["ZG", 1010], ["P1", 960], ["PW", 960], ["P2", 700]]
        rows = run(f'ckLadder({json.dumps(lv)}, 1000, 100, {{"C1": {{"broke": 45}}}})')
        by = {r["name"]: r for r in rows}
        self.assertEqual([r["name"] for r in rows], ["CW", "C1", "ZG", "P1 · PW", "P2"])     # merged, high to low
        self.assertEqual(by["ZG"]["state"], "near")                                         # 0.1 sigma
        self.assertEqual(by["P1 · PW"]["state"], "")                                         # 0.4 sigma
        self.assertEqual(by["P2"]["state"], "dim")                                           # 3 sigma
        self.assertEqual(by["CW"]["state"], "dim")
        self.assertEqual((by["C1"]["state"], by["C1"]["broke"]), ("broken", 45))
        self.assertAlmostEqual(by["P1 · PW"]["sig"], -0.4)
        self.assertEqual(by["P1 · PW"]["pts"], -40)

    def test_edges(self):
        by = {r["name"]: r for r in run('ckLadder([["A", 1025], ["B", 1200]], 1000, 100, {})')}
        self.assertEqual(by["A"]["state"], "near")                                           # exactly 0.25 sigma
        self.assertEqual(by["B"]["state"], "")                                               # exactly 2 sigma: not dim
        self.assertEqual(run('ckLadder([["A", 1000]], null, 100, {})')[0]["state"], "")      # no price: no state


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Touches(unittest.TestCase):
    def test_same_as_the_track_record(self):
        rnd = random.Random(20261209)
        checked = 0
        for day in range(60):
            em, o, n = 100.0, 1000.0, 390
            bars, p = [], o
            for m in range(n):
                hi, lo = p + rnd.uniform(0, 6), p - rnd.uniform(0, 6)
                p = rnd.uniform(lo, hi)
                bars.append([m, round(hi, 2), round(lo, 2), round(p, 2)])
            bars[0][1] = max(bars[0][1], o); bars[0][2] = min(bars[0][2], o)
            levels = [[f"L{i}", round(o + rnd.uniform(-60, 60), 2)] for i in range(6)]
            js = run(f"ckTouches({json.dumps(bars)}, {o}, {json.dumps(levels)}, {em}, {n})")
            rec = {"ratio": 1.0, "em": em, "index_open": o, "bars": bars, "close_min": n}
            for name, L in levels:
                py = reactions.react(rec, L)
                got = js.get(name)
                if py is None or not py["touched"]:
                    self.assertIsNone(got, (day, name))
                    continue
                self.assertEqual(got["minute"], py["minute"], (day, name))
                want = py["out"].get(15)
                self.assertEqual(got["out"], want, (day, name))
                self.assertEqual(got["broke"], py["minute"] + 15 if want == "break" else None)
                checked += 1
        self.assertGreater(checked, 100)

    def test_pending_until_the_horizon_has_a_bar(self):
        bars = [[0, 1001, 999, 1000], [1, 1012, 1000, 1011]]
        got = run(f"ckTouches({json.dumps(bars)}, 1000, [[\"C1\", 1010]], 100, 390)")
        self.assertEqual(got["C1"], {"minute": 1, "side": 1, "out": "pending", "broke": None})


def run2(expr):
    # the PR 2 helpers need num / money; plain stand-ins (their formatting is tested elsewhere)
    head = "const num=(x,d)=>Number(x).toFixed(d);const money=x=>String(x);"
    js = chr(10).join([head, piece("function ckAt("), piece("function colFut("), piece("function ckSavedLevels("), piece("function ckGauges("),
                     "console.log(JSON.stringify(" + expr + "));"])
    return json.loads(subprocess.run(["node"], input=js, capture_output=True, encoding="utf-8", check=True).stdout)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Replay(unittest.TestCase):
    def test_only_what_was_known_at_t(self):
        hm = {"candles": [[0, 1, 1, 1, 1], [60, 1, 1, 1, 1], [120, 1, 1, 1, 1]], "columns": [{"t": 50}, {"t": 120}, {"t": 121}]}
        r = run2("(h=>{const v=ckAt(h,120);return [v.candles.map(c=>c[0]),v.columns.map(c=>c.t),h.candles.length]})(" + json.dumps(hm) + ")")
        self.assertEqual(r, [[0, 60], [50, 120], 3])                  # the 120 candle closes at 180; the source is untouched

    def test_saved_levels_in_futures(self):
        r = run2('ckSavedLevels({zg:100,cw:110,pw:null},1.5,10)')
        self.assertEqual(r, {"ZG": 160, "CW": 175, "PW": None})
        self.assertEqual(run2("ckSavedLevels(null,1,0)"), {})


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Gauges(unittest.TestCase):
    S = {"call_total": 200.0, "put_total": -300.0, "gross": 1000.0, "net": -100.0,
         "by_dte_bucket": {"1DTE": {"abs": 250.0}, "2-7D": {"abs": 400.0}}}

    def test_values(self):
        g = run2("ckGauges(" + json.dumps(self.S) + ", -1.5)")
        self.assertEqual([x["key"] for x in g], ["sz", "pc", "near", "hedge"])
        self.assertAlmostEqual(g[0]["frac"], 0.5); self.assertEqual(g[0]["tone"], "neg")
        self.assertEqual(g[1]["text"], "1.50"); self.assertAlmostEqual(g[1]["frac"], 0.75)        # |put| / call
        self.assertEqual(g[2]["text"], "25.0%"); self.assertEqual(g[2]["label"], "1DTE share")    # 250 / 1000
        self.assertAlmostEqual(g[3]["frac"], 0.1); self.assertEqual(g[3]["tone"], "neg")          # |net| / gross

    def test_missing_says_unavailable(self):
        g = run2("ckGauges({}, null)")
        self.assertTrue(all(x["text"] == "-" and "unavailable" in x["note"] for x in g))


class Page(unittest.TestCase):
    def test_wired_in(self):
        self.assertIn('data-p="cockpit"', HTML)
        self.assertIn('id="cockpitView"', HTML)
        self.assertIn('["cockpit", "Cockpit", "CKPT"], ["settings", "Settings", "SET"], ["sandbox", "Sandbox", "SBX"]];', JS)   # last: the number keys keep their pages
        self.assertIn('{code: "COCKPIT",', JS)
        self.assertIn("cockpitView:[", JS.split("narrow:", 1)[0])
        self.assertIn("cockpitView:[", JS.split("narrow:", 1)[1])

    def test_no_advice_words(self):
        help_ = JS.split("  cockpit: {title:", 1)[1].split("\n  paste:", 1)[0]
        for text in (CK, help_):
            words = " ".join(re.findall(r'"([^"]*)"|`([^`]*)`', text) and [a + b for a, b in re.findall(r'"([^"]*)"|`([^`]*)`', text)])
            self.assertNotRegex(words.lower(), r"\b(buy|sell|should|target|will)\b")

    def test_clean_chart(self):
        # the Cockpit's chart (owner, 9 Dec 2026): no heat image, no heatmap level marks; the Heatmap tab keeps both
        self.assertIn('showLv: () => false, showVw: () => true, heat: () => false,', CK)
        self.assertIn("heat = !this.cfg.heat || this.cfg.heat();", JS)
        self.assertIn("const A = heat ? hm._atlas : null;", JS)
        self.assertNotIn("heat:", JS.split("const HMC = heatChart(", 1)[1].split(");", 1)[0])
        self.assertIn("for(const q of [-2, -1, 1, 2])", CK)

    def test_replay_resets_on_another_market(self):
        self.assertIn("if(ckHm && ckHm._key !== want) ckReplay = null;", CK)

    def test_vix_gauge_is_hosted_only(self):
        # the VIX card is the hosted site's only (owner, 8 Dec): one guarded function, called nowhere else
        fn = piece("function ckVixGauge(")
        self.assertIn('  if(!STATIC) return "";', fn)
        rest = CK.replace(fn, "")
        self.assertEqual(rest.count("ckVixGauge()"), 1)
        self.assertNotIn("vixspx", rest)

    def test_times_come_from_the_calendar(self):
        self.assertNotRegex(CK, r"9:30|09:30|16:00|4:00 PM")          # labels from data.calendar via ckPhase
        self.assertIn("sessionPhase(new Date(nowMs), cal)", CK)

    def test_unavailable_says_why(self):
        self.assertIn("Unavailable: ${esc(k.why)}.", CK)
        self.assertIn("Chart unavailable: ", CK)

class ClockCard(unittest.TestCase):
    """The charm clock card: in the page, rendered from the mapped clock, its height reserved, its help written."""
    def test_card_render_height_help(self):
        root = Path(__file__).resolve().parents[1] / "dashboard"
        html = (root / "index.html").read_text(encoding="utf-8")
        js = (root / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="ckClk"', html)
        self.assertIn("function ckClock(c, replay)", js)
        self.assertIn("k.M && k.M.clock", js)
        self.assertIn("ns.join(\" · \")", js)            # levels on one strike share a row

        self.assertIn("  clock: {title: \"Charm clock\"", js)
        view = html[html.index('<div id="cockpitView"'):html.index("<!-- SCREENER")]
        cards = view.count('class="card ')
        import re
        for w in ("wide", "narrow"):
            seg = js[js.index(w + ": {"):]
            hs = re.search(r"cockpitView:\[([0-9,]+)\]", seg).group(1).split(",")
            self.assertEqual(len(hs), cards, w)

class RibbonDrag(unittest.TestCase):
    """The replay slider survives its own drag (owner, 11 Dec 2026: it only jumped on click)."""
    def test_slider_not_rebuilt_while_in_use(self):
        js = (Path(__file__).resolve().parents[1] / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertIn('if(document.activeElement !== $("ckRp")) $("ckRib").innerHTML = ckRibbon(', js)
        self.assertIn("ckDrag = true; renderCockpit(); ckDrag = false;", js)   # one light render per frame while dragging
        self.assertIn("if(!ckDrag){ $(\"ckMsg\").hidden = true; hmPrep(ckHm); CKC.draw(); CKC.update(); }", js)   # no chart rebuild
        self.assertIn("ckCurtainAt(ckReplay);", js)                 # the chart follows the replay with a curtain
        self.assertIn("rp.onchange = full;", js)                    # the full redraw on release
        self.assertIn('lv.classList.toggle("ck-off", ckReplay == null);', js)   # no resize at the live end
        self.assertIn("rp.onblur = () => renderCockpit();", js)    # the ribbon catches up once the slider is left

    def test_slider_stays_under_the_pointer(self):
        """Owner, 18 Dec 2026: the slider moved while dragging (cards above and below changed height)."""
        rc = piece("function renderCockpit(")
        self.assertIn("ckFreeze(ckReplay != null);", rc)                      # page and gauges keep their live heights
        self.assertIn("sc.scrollTop += d", rc)                                # the scroll follows the slider's move
        self.assertIn("ckReplay != null || document.activeElement === rp", rc)
        fz = piece("function ckFreeze(")
        self.assertIn('sc.classList.add("ck-noanchor")', fz)                  # no browser anchoring on top of it
        self.assertIn('held.forEach(e => e.style.minHeight = "")', fz)        # released back at live
        self.assertIn('v.querySelector(".ck-main")', fz)                      # the block above the slider is held too
        self.assertIn('const m = ckFrozen && $("cockpitView").querySelector(".ck-main"); if(m) m.style.minHeight = m.offsetHeight + "px";', rc)


def run_held(expr):
    js = piece("function ckRpHeld(") + "\nconst CK_RP_KEEP_MS = 600000;\nconsole.log(JSON.stringify(" + expr + "));"
    return json.loads(subprocess.run(["node"], input=js, capture_output=True, encoding="utf-8", check=True).stdout)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class HeldLevels(unittest.TestCase):
    """While a minute's levels load, an answer already had is shown: never a snapshot saved after that minute."""
    T = 1797609600                                               # 18 Dec 2026 16:00 UTC

    def seen(self, *rows):
        return "new Map(" + json.dumps([[f"{m}|{t}", {"t": t, "market": m, "levels": {"ZG": 1}, "space": sp, "asof": a, "got": g}]
                                       for m, t, sp, a, g in rows]) + ")"

    def test_newest_saved_by_the_minute(self):
        s = self.seen(("NQ", self.T - 600, "futures", "2026-12-18T15:50:00Z", 0), ("NQ", self.T - 60, "futures", "2026-12-18T15:58:00Z", 0))
        self.assertEqual(run_held(f"ckRpHeld({s}, {self.T}, 'NQ', 1000).asof"), "2026-12-18T15:58:00Z")

    def test_never_a_later_snapshot(self):
        s = self.seen(("NQ", self.T + 600, "futures", "2026-12-18T16:05:00Z", 0))
        self.assertIsNone(run_held(f"ckRpHeld({s}, {self.T}, 'NQ', 1000)"))
        s = self.seen(("NQ", self.T + 600, "futures", "2026-12-18T15:59:00Z", 0))    # a later minute, its snapshot earlier: fine
        self.assertEqual(run_held(f"ckRpHeld({s}, {self.T}, 'NQ', 1000).asof"), "2026-12-18T15:59:00Z")

    def test_other_market_index_space_and_old_answers_are_not_used(self):
        s = self.seen(("ES", self.T, "futures", "2026-12-18T15:58:00Z", 0), ("NQ", self.T - 60, "index", "2026-12-18T15:58:00Z", 0),
                      ("NQ", self.T - 120, "futures", "2026-12-18T15:57:00Z", 0))
        self.assertIsNone(run_held(f"ckRpHeld({s}, {self.T}, 'NQ', 600001)"))     # the one NQ futures answer is too old
        self.assertEqual(run_held(f"ckRpHeld({s}, {self.T}, 'NQ', 1000).asof"), "2026-12-18T15:57:00Z")


def run_closed(expr, now_utc):
    """ckRibEnd and ckRpOld in node, with the real calendar (gexsys.component._calendar at now_utc) and age limits."""
    from datetime import datetime
    from gexsys import freshness
    from gexsys.component import _calendar
    data = {"calendar": _calendar(datetime.fromisoformat(now_utc)), "freshness": freshness.page()}
    js = "\n".join([next(l for l in JS.splitlines() if l.startswith("const dur =")), "const STATIC = false;",
                    next(l for l in JS.splitlines() if l.startswith("const STATE_WORD =")),
                    piece("function stateAt("), piece("function stateSpan("), piece("function ageLimit("),
                    piece("function overAge("), piece("function ckRibEnd("), piece("function ckRpOld("),
                    f"const data = {json.dumps(data)};", f"console.log(JSON.stringify({expr}));"])
    return json.loads(subprocess.run(["node"], input=js, capture_output=True, encoding="utf-8", check=True).stdout)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ClosedMarket(unittest.TestCase):
    """Owner, 19 Dec 2026: the slider kept sliding with the market closed; are the replay's levels those of its time?"""
    SAT = "2026-12-19T06:00:00+00:00"                                   # Sat 1:00 AM ET: the futures shut since Fri 5 PM
    BAR = 1797631140                                                    # Fri 18 Dec 2026 4:59 PM ET, the last 1-minute bar

    def test_the_end_stops_at_the_last_bar_while_shut(self):
        now = 1797660000                                                # Sat 19 Dec 1:00 AM ET
        self.assertEqual(run_closed(f"ckRibEnd({now}, 'CLOSED', {self.BAR})", self.SAT), self.BAR + 60)      # Fri 5:00 PM
        self.assertEqual(run_closed(f"ckRibEnd({now + 86400}, 'CLOSED', {self.BAR})", self.SAT), self.BAR + 60)  # a day on: the same
        self.assertEqual(run_closed(f"ckRibEnd({now}, 'HOLIDAY', {self.BAR})", self.SAT), self.BAR + 60)
        self.assertEqual(run_closed(f"ckRibEnd({now}, 'ETH', {self.BAR})", self.SAT), now)                   # trading: now
        self.assertEqual(run_closed(f"ckRibEnd({now}, 'RTH', {self.BAR})", self.SAT), now)
        self.assertEqual(run_closed(f"ckRibEnd({now}, 'CLOSED', null)", self.SAT), now)                      # no bars: now
        self.assertEqual(run_closed(f"ckRibEnd({self.BAR + 30}, 'CLOSED', {self.BAR})", self.SAT), self.BAR + 30)  # never past now

    def test_a_replay_keeps_its_range(self):
        rc = piece("function ckRender(")
        self.assertIn("ckReplay != null && ckRpEnd != null ? ckRpEnd", rc)
        self.assertIn("stateAt(Date.now())", rc)
        self.assertNotIn("ckRibbon(fullFrom, Math.max(Date.now() / 1000", rc)

    def ms(self, iso):
        from datetime import datetime
        return int(datetime.fromisoformat(iso).timestamp() * 1000)

    def old(self, asof, t, now=SAT):
        return run_closed(f"ckRpOld({self.ms(asof)}, {self.ms(t)})", now)

    def test_a_hole_in_the_saved_levels_is_marked(self):
        # the PC asleep: nothing saved from Fri 12:31 AM to the cloud's 9:20 AM capture (ledger 18 Dec 2026)
        got = self.old("2026-12-18T00:31:00-05:00", "2026-12-18T06:00:00-05:00")
        self.assertEqual(got, "5h 29m old: over its 35-minute limit overnight")
        self.assertIn("over its 35-minute limit overnight", self.old("2026-12-17T18:00:00-05:00", "2026-12-17T22:00:00-05:00"))
        # still judged by Friday's states on Sunday afternoon (the calendar reaches 4 days back)
        self.assertIn("over its 35-minute limit overnight", self.old("2026-12-18T00:31:00-05:00", "2026-12-18T06:00:00-05:00",
                                                                     "2026-12-20T20:00:00+00:00"))

    def test_the_cloud_cadence_is_not_a_hole(self):
        self.assertEqual(self.old("2026-12-18T10:15:00-05:00", "2026-12-18T10:30:00-05:00"), "")   # 15 min: the cloud's step
        self.assertEqual(self.old("2026-12-18T09:20:00-05:00", "2026-12-18T09:35:00-05:00"), "")   # the 9:20 seal after the open
        self.assertEqual(self.old("2026-12-18T14:43:00-05:00", "2026-12-18T14:45:00-05:00"), "")
        self.assertIn("16-minute limit in the cash session", self.old("2026-12-18T10:15:00-05:00", "2026-12-18T10:40:00-05:00"))

    def test_the_ladder_says_so(self):
        rc = piece("function ckRender(")
        self.assertIn('k.rpOld + "; nothing was saved in between"', rc)
        self.assertIn('$("ckLadSub").classList.toggle("c-warn", ckReplay != null && !!k.rpOld);', rc)


if __name__ == "__main__":
    unittest.main()
