"""The Sandbox (owner, 19 Dec 2026): every card has a fixed name, the layout rules (run in node on the page's own code),
the tiles' shared requests, and the guards that keep a tile from changing the main window."""
import json
import re
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "dashboard" / "assets" / "terminal.css").read_text(encoding="utf-8")
HTML = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
RULES = JS.split("// ---------- Sandbox: the layout rules", 1)[1].split("\n", 1)[1].split("// ---------- Sandbox: the page", 1)[0]


class Cards(HTMLParser):
    """Every element with class card inside a view: its data-card name, its view, and whether it has a title."""

    def __init__(self):
        super().__init__()
        self.stack, self.cards = [], []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        view = a.get("id") if re.fullmatch(r"\w+View", a.get("id") or "") else None
        cls = (a.get("class") or "").split()
        card = None
        if "card" in cls and any(v for _, v, _ in self.stack):
            card = {"name": a.get("data-card"), "view": next(v for _, v, _ in reversed(self.stack) if v),
                    "title": a.get("data-card-title"), "inner": False}
            self.cards.append(card)
        inner = (tag == "h2" or "eyebrow" in cls)
        for _, _, c in self.stack:
            if c is not None and inner:
                c["inner"] = True
        if tag not in ("br", "img", "input", "hr", "meta", "link", "source", "path", "circle", "rect", "line", "polyline"):
            self.stack.append((tag, view, card))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break


def cards():
    p = Cards()
    p.feed(HTML)
    return p.cards


def node(src: str):
    return json.loads(subprocess.run(["node"], input=src, capture_output=True, encoding="utf-8", check=True).stdout)


def known():
    return [c["name"] for c in cards()]


class CardNames(unittest.TestCase):
    def test_every_card_has_one_fixed_name_of_its_page(self):
        cs = cards()
        self.assertEqual(len(cs), 88)                                   # 87 cards on 16 pages, and the Sandbox's own bar
        names = [c["name"] for c in cs]
        self.assertNotIn(None, names, [c for c in cs if not c["name"]])
        self.assertEqual(len(names), len(set(names)), "two cards share a name")
        for c in cs:
            self.assertRegex(c["name"], r"^[a-z]+\.[a-z0-9-]+$")
            self.assertEqual(c["name"].split(".")[0] + "View", c["view"], c["name"])

    def test_every_card_has_a_title_for_the_picker(self):
        for c in cards():
            self.assertTrue(c["title"] or c["inner"], f"{c['name']}: no h2, eyebrow or data-card-title")

    def test_a_title_with_a_live_time_is_fixed(self):
        self.assertIn('data-card="levels.reference" data-card-title="Reference price"', HTML)

    def test_a_card_of_one_site_is_offered_only_there(self):
        site = dict(re.findall(r'data-card="([a-z0-9.-]+)"[^>]*?data-card-site="(\w+)"', HTML))
        self.assertEqual(site, {"track.tradier": "local", "backtest.vix-spx": "hosted", "quant.flow": "local",
                                "health.math-check": "local"})
        # each matches what the page does with it
        self.assertIn('$("vxCard").hidden = !STATIC;', JS)
        self.assertIn('$("mcCard").hidden = STATIC;', JS)
        self.assertIn('if(STATIC){ $("qtFlowCard").hidden = true; return; }', JS)
        self.assertIn('async function loadTrackTradier(){\n  if(STATIC) return;', JS)
        self.assertIn('(c.dataset.cardSite || site) === site', JS)

    def test_a_card_with_nothing_to_show_says_so_in_its_tile(self):
        self.assertIn("Nothing to show yet", JS)
        self.assertIn("html.embed .em-card[hidden]+.em-quiet,html.embed .em-path[hidden] .em-quiet{display:block", CSS)
        self.assertIn("html.embed .em-path[hidden] .em-card{display:none!important}", CSS)   # a hidden part around it
        self.assertIn('const off = emCard.hidden || !!emCard.closest(".em-path[hidden]");', JS)
        self.assertIn("(off ? emQuiet : emCard).getBoundingClientRect().height", JS)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class LayoutRules(unittest.TestCase):
    def run_js(self, expr):
        return node(RULES + f"\nconst KNOWN = new Set({json.dumps(known())});\nconsole.log(JSON.stringify({expr}));")

    def test_a_layout_keeps_only_what_the_site_can_show(self):
        got = self.run_js("""sbxClean([
          {card: "levels.plan", m: "NQ", w: 6, h: 10}, {card: "levels.plan", m: "ES", w: 99, h: 1},
          {card: "levels.plan", m: "NQ", w: 6, h: 10},           // the same card and market twice
          {card: "levels.plan", m: "YM", w: 6, h: 10},           // a market the site does not have
          {card: "levels.plan", w: 6, h: 10},                    // a market page without its market
          {card: "news.calendar", m: "NQ", w: 12, h: 9},          // a page with no market: m is dropped
          {card: "settings.look", w: 6, h: 6}, {card: "cockpit.both", m: "NQ"}, {card: "sandbox.bar"},
          {card: "levels.nope", m: "NQ"}, null, "x", {card: "bias.verdict", m: "ES", w: "a", fit: true, fixed: 1}, {card: "ladder.table", m: "NQ", w: 4, h: 12, fixed: true},
          {card: "quant.odds", m: "NQ", fit: "yes"}], KNOWN)""")
        self.assertEqual(got["tiles"], [
            {"card": "levels.plan", "m": "NQ", "w": 6, "h": 10}, {"card": "levels.plan", "m": "ES", "w": 12, "h": 3},
            {"card": "news.calendar", "m": None, "w": 12, "h": 9}, {"card": "bias.verdict", "m": "ES", "w": 6, "h": 8, "fit": True},
            {"card": "ladder.table", "m": "NQ", "w": 4, "h": 12, "fixed": True},
            {"card": "quant.odds", "m": "NQ", "w": 6, "h": 8}])
        self.assertEqual(got["bad"], ["levels.plan", "levels.plan", "levels.plan", "settings.look", "cockpit.both",
                                      "sandbox.bar", "levels.nope", "?", "?"])

    def test_at_most_16_tiles(self):
        got = self.run_js("sbxClean([...KNOWN].filter(c => !SBX_NOT.test(c) && !SBX_NO_M.includes(c.split('.')[0])).map(card => ({card, m: 'NQ'})), KNOWN)")
        self.assertEqual(len(got["tiles"]), 16)
        self.assertGreater(len(got["bad"]), 0)

    def test_the_templates(self):
        got = self.run_js("Object.fromEntries(Object.entries(SBX_TPL).map(([n, L]) => [n, sbxClean(L, KNOWN)]))")
        self.assertEqual(list(got), ["NQ", "ES", "NQ + ES"])
        for n, r in got.items():
            self.assertEqual(r["bad"], [], n)                              # every template card is on the site
            self.assertLessEqual(len(r["tiles"]), 16)
        strip = lambda L, m: [(t["card"], t["w"], t["h"], t["m"] == m or t["m"] is None) for t in L]
        self.assertEqual(strip(got["NQ"]["tiles"], "NQ"), strip(got["ES"]["tiles"], "ES"))   # ES is NQ's mirror
        for r in got.values():                                             # each tile fits its card once, but a list keeps its height
            self.assertEqual([t["card"] for t in r["tiles"] if t.get("fixed")], ["news.calendar"])
            self.assertTrue(all(t.get("fit") for t in r["tiles"] if not t.get("fixed")))
        both = [t for t in got["NQ + ES"]["tiles"] if t["m"]]
        for a, b in zip(both[::2], both[1::2]):                            # each market card as an NQ, ES pair, same size
            self.assertEqual((a["card"], a["m"], a["w"], a["h"]), (b["card"], "NQ", b["w"], b["h"]))
            self.assertEqual(b["m"], "ES")

    def test_a_saved_state_is_read_back_and_a_broken_one_falls_back(self):
        got = self.run_js("""[sbxRead("{broken", KNOWN), sbxRead(null, KNOWN),
          sbxRead(JSON.stringify({v: 1, current: "Mine", layouts: {"NQ": [{card: "levels.plan", m: "NQ", w: 4, h: 5}],
             " Mine<b> ": [{card: "quant.odds", m: "ES"}], "Mine": [{card: "bias.verdict", m: "NQ"}]}}), KNOWN),
          sbxRead(JSON.stringify({v: 1, current: "gone", layouts: Object.fromEntries([...Array(30)].map((_, i) => ["L" + i, []]))}), KNOWN),
          sbxRead(JSON.stringify({v: 2, current: "NQ", layouts: {}}), KNOWN)]""")
        for r in (got[0], got[1], got[4]):
            self.assertEqual(r["current"], "NQ + ES")
            self.assertEqual(list(r["layouts"]), ["NQ", "ES", "NQ + ES"])
        self.assertEqual(got[2]["current"], "Mine")
        self.assertEqual(list(got[2]["layouts"]), ["NQ", "ES", "NQ + ES", "Mineb", "Mine"])   # < > stripped from a name
        self.assertEqual(got[2]["layouts"]["NQ"], [{"card": "levels.plan", "m": "NQ", "w": 4, "h": 5}])  # an edited template
        self.assertEqual(len(got[3]["layouts"]), 20)                       # at most 20 layouts
        self.assertEqual(got[3]["current"], "NQ + ES")

    def test_a_name_is_a_layout_of_its_own_never_an_object_key(self):
        # "__proto__" would replace the layouts object's prototype; "toString" and "constructor" are inherited keys
        got = self.run_js("""(() => {
          const r = sbxRead('{"v": 1, "current": "__proto__", "layouts": {"__proto__": [{"card": "levels.plan", "m": "NQ"}], "toString": []}}', KNOWN);
          const r2 = sbxRead('{"v": 1, "current": "constructor", "layouts": {}}', KNOWN);
          const imp = sbxImport(JSON.stringify({intraq: "sandbox", v: 1, name: "__proto__", tiles: [{card: "levels.plan", m: "NQ", w: 6, h: 8}]}), KNOWN, []);
          return [r.current, Object.keys(r.layouts), Object.getPrototypeOf(r.layouts) === Object.prototype, r2.current, imp.name,
            sbxName("__proto__"), sbxHas(r.layouts, "toString"), sbxHas(r2.layouts, "toString")]; })()""")
        self.assertEqual(got, ["NQ + ES", ["NQ", "ES", "NQ + ES", "toString"], True, "NQ + ES", "Imported", "", True, False])
        self.assertNotRegex(RULES + JS.split("// ---------- Sandbox: the page", 1)[1].split("// ---------- Sandbox: inside a tile", 1)[0],
                            r" in (SBX_TPL|sbx\.layouts|layouts)\b")      # every lookup by name goes through sbxHas

    def test_copy_as_text_and_import(self):
        got = self.run_js("""(() => { const L = [{card: "levels.plan", m: "NQ", w: 6, h: 10, fit: true}, {card: "news.calendar", m: null, w: 12, h: 9}];
          const t = sbxExport("Morning", L);
          return [JSON.parse(t), sbxImport(t, KNOWN, ["NQ"]), sbxImport(t, KNOWN, ["Morning", "Morning 2"]), sbxImport(JSON.stringify(L), KNOWN, []),
            sbxImport("nonsense", KNOWN, []), sbxImport('{"a": 1}', KNOWN, []), sbxImport('[{"card": "levels.nope", "m": "NQ"}]', KNOWN, []),
            sbxImport(JSON.stringify({intraq: "sandbox", v: 1, name: "<x>", tiles: L}), KNOWN, [])]; })()""")
        self.assertEqual(got[0], {"intraq": "sandbox", "v": 1, "name": "Morning", "tiles": [
            {"card": "levels.plan", "m": "NQ", "w": 6, "h": 10}, {"card": "news.calendar", "m": None, "w": 12, "h": 9}]})
        self.assertEqual(got[1]["name"], "Morning")
        self.assertEqual(got[1]["tiles"], got[0]["tiles"])
        self.assertEqual(got[2]["name"], "Morning 3")
        self.assertEqual(got[3]["name"], "Imported")
        for r in got[4:7]:
            self.assertIn("error", r)
        self.assertEqual(got[7]["name"], "x")

    def test_moves_spans_and_rows(self):
        got = self.run_js("""[sbxMove(["a", "b", "c", "d"], 0, 2), sbxMove(["a", "b", "c", "d"], 3, 0), sbxMove(["a", "b"], 0, 9),
          [2, 4, 6, 12].map(w => sbxSpan(w, 1100)), [2, 4, 6, 12].map(w => sbxSpan(w, 700)),
          [...Array(38)].map((_, i) => sbxRows((i + 3) * SBX_ROW + (i + 2) * SBX_GAP)), [sbxRows(0), sbxRows(1e6), sbxRows(NaN)]]""")
        self.assertEqual(got[0], ["b", "c", "a", "d"])
        self.assertEqual(got[1], ["d", "a", "b", "c"])
        self.assertEqual(got[2], ["b", "a"])
        self.assertEqual(got[3], [2, 4, 6, 12])
        self.assertEqual(got[4], [6, 6, 6, 12])                            # a narrow window: no tile under half the width
        self.assertEqual(got[5], list(range(3, 41)))                       # a tile's own height in px is its rows again
        self.assertEqual(got[6], [3, 40, 8])


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class SharedRequests(unittest.TestCase):
    def test_one_request_answers_every_tile_for_10_seconds(self):
        fn = "function sbxFetch" + JS.split("function sbxFetch", 1)[1].split("\nif(!EMBED) window.__intraq", 1)[0]
        got = node("""let now = 0, calls = 0, fail = false; Date.now = () => now;
          const fetchOwn = url => { calls++; return fail ? Promise.reject(new Error("down"))
            : Promise.resolve({status: 200, text: async () => "body " + calls, headers: {get: () => "application/json"}}); };
          const fetch = fetchOwn, sbxShare = new Map();
          """ + fn + """
          (async () => {
            const a = await sbxFetch("/api/all", true), b = await sbxFetch("/api/all", true); const c1 = calls;
            now = 9999; await sbxFetch("/api/all", true); const c2 = calls;
            now = 10000; const d = await sbxFetch("/api/all", true); const c3 = calls;
            await sbxFetch("/api/news", true); const c4 = calls;
            fail = true; now = 30000; let err = null; try { await sbxFetch("/api/all", true); } catch(e){ err = e.message; }
            await new Promise(r => setTimeout(r, 0));
            fail = false; await sbxFetch("/api/all", true); const c5 = calls;
            console.log(JSON.stringify({a, b, d, c1, c2, c3, c4, err, c5, kept: [...sbxShare.keys()]}));
          })();""")
        self.assertEqual(got["a"], {"status": 200, "text": "body 1", "type": "application/json"})
        self.assertEqual(got["b"], got["a"])
        self.assertEqual((got["c1"], got["c2"], got["c3"], got["c4"]), (1, 1, 2, 3))
        self.assertEqual(got["d"]["text"], "body 2")
        self.assertEqual(got["err"], "down")                               # a failure reaches the tile, and is not kept:
        self.assertEqual(got["c5"], 5)                                     # the next ask fetches again
        self.assertEqual(got["kept"], ["/api/all"])                        # old answers are dropped (news was 30 s old)


class TileGuards(unittest.TestCase):
    """A tile is the same page in embed mode: it must never change the main window or run the main window's jobs."""

    def test_a_tile_writes_no_setting(self):
        self.assertIn("set(k, v){ if(EMBED) return; try { localStorage.setItem(k, v); }", JS)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_tile_address_is_checked(self):
        iife = JS.split("const EMBED = ", 1)[1].split("})();", 1)[0] + "})()"
        got = node("const out = [];\n"
                   'for(const s of ["?embed=levels.plan&m=ES", "?embed=levels.plan&m=YM", "?embed=news.calendar", "?embed=<x>.y&m=NQ", '
                   '"?embed=levels&m=NQ", "?m=NQ", ""]){ const location = {search: s}; out.push(' + iife + "); }\n"
                   "console.log(JSON.stringify(out));")
        self.assertEqual(got, [{"card": "levels.plan", "page": "levels", "m": "ES"}, {"card": "levels.plan", "page": "levels", "m": None},
                               {"card": "news.calendar", "page": "news", "m": None}, None, None, None, None])

    def test_no_heartbeat_service_worker_or_shortcuts_of_its_own(self):
        self.assertIn("if(!STATIC && !EMBED){ const beat = () =>", JS)
        self.assertIn('if(!EMBED && "serviceWorker" in navigator', JS)
        self.assertIn("if(!EMBED) return onKeys(e);", JS)
        self.assertIn("if(TILE) TILE.key({key: e.key, ctrlKey: e.ctrlKey, metaKey: e.metaKey, altKey: e.altKey});", JS)
        self.assertIn("if(!EMBED) window.__intraq = {v: 1,", JS)

    def test_links_help_and_pages_from_a_tile_open_in_the_main_window(self):
        self.assertIn("if(EMBED && p !== EMBED.page){ if(TILE) TILE.open(p, EMBED.m); return; }", JS)
        self.assertIn("if(EMBED){ if(TILE) TILE.explain(key, EMBED.m, EMBED.page); return; }", JS)
        self.assertIn("function openLesson(id){ if(EMBED){ if(TILE) TILE.lesson(id); return; }", JS)
        self.assertIn("function openGlossary(term){ if(EMBED){ if(TILE) TILE.glossary(term); return; }", JS)

    def test_the_card_shows_alone_before_the_first_paint(self):
        head = HTML.split("</head>", 1)[0]
        self.assertIn('if(/[?&]embed=/.test(location.search)) document.documentElement.classList.add("embed");', head)
        self.assertIn("html.embed .em-hide{display:none!important}", CSS)
        self.assertIn("html.embed .term{display:block!important;", CSS)

    def test_a_tile_rests_while_the_sandbox_is_not_on_screen(self):
        line = next(x for x in JS.splitlines() if x.startswith("if(TILE){ const every = window.setInterval;"))
        self.assertLess(JS.index(line), JS.index("setInterval(tickClock, 1000)"))      # in place before the first timer
        self.assertIn('shown: () => page === "sandbox"', JS)
        self.assertIn("if(TILE) window.tileWake = () => { tickClock(); if(Date.now() - lastPull > 30000) refreshAll(); };", JS)
        self.assertIn("if(w && w.tileWake) w.tileWake();", JS)                          # the Sandbox opened again: they catch up

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_a_tile_timer_skips_its_turn_while_hidden(self):
        line = next(x for x in JS.splitlines() if x.startswith("if(TILE){ const every = window.setInterval;"))
        got = node("const window = {}; let shown = true, runs = 0; const ticks = []; window.setInterval = f => { ticks.push(f); return 1; };\n"
                   "let TILE = {shown: () => shown};\n" + line + "\n"
                   "window.setInterval(() => runs++, 1000); ticks[0](); shown = false; ticks[0](); ticks[0](); shown = true; ticks[0]();\n"
                   "TILE = {}; ticks[0]();\n"                                        # a page from an older build: the timers still run
                   "console.log(JSON.stringify(runs));")
        self.assertEqual(got, 3)

    def test_a_tile_shows_one_market(self):
        self.assertIn("html.embed :is(#trkMarket,#btMarket,#stMarket){display:none!important}", CSS)
        for i in ("trkMarket", "btMarket", "stMarket"):
            self.assertIn(f'id="{i}"', HTML)
        self.assertIn('trkM = (EMBED && EMBED.m) || store.get("gex.trkm", "ALL"), btM = (EMBED && EMBED.m)', JS)
        self.assertIn('stM = (EMBED && EMBED.m) || store.get("gex.stm")', JS)

    def test_the_drawer_answers_each_tile(self):
        self.assertIn('explain: (k, m, p) => exKey === k && exTile === (m || "") + "|" + (p || "") ? closeExplain() : openExplain(k, m, p),', JS)
        self.assertIn('exKey = key; exTile = mk || from ? (mk || "") + "|" + (from || "") : "";', JS)

    def test_a_kept_frame_fits_a_new_layouts_tile(self):
        self.assertIn("delete t.fit; el._refit = true; sbxSetH(t, sbxRows(el._h + SBX_STRIP)); });", JS)

    def test_the_sandbox_page_keeps_the_number_keys(self):
        pages = re.findall(r'\["(\w+)", "[^"]+", "[A-Z]+"\]', JS.split("const PAGES = [", 1)[1].split("];", 1)[0])
        self.assertEqual(pages[:10], ["levels", "ladder", "heatmap", "screener", "bias", "track", "briefings", "news", "indicator", "library"])
        self.assertEqual(pages[-1], "sandbox")
        self.assertIn('"health", "sandbox"];', JS)                       # no market of its own: each tile has one


if __name__ == "__main__":
    unittest.main()
