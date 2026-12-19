"""The "?" help and "Explain this page" (Phase 3.3, 14 Dec 2026): a help text that names a module, page or number that
no longer exists fails here. Two entries (base_case, bias_range) had outlived their modules since the Bias page's
redesign (398ad735), and every number below was typed by hand into the help, apart from the constant it describes."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from gexsys import bands, flow, publish
from gexsys.quant import risk
from gexpro import splits
from trackrecord import reactions, score

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
PINE = (ROOT / "pine" / "nq_es_gex_levels.pine").read_text(encoding="utf-8")
BLOCK = JS[JS.index("const HELP = {"):JS.index("\nconst PAGE_HELP")]
TEXT = re.sub(r"<[^>]+>", "", BLOCK)                    # the words a reader sees (markup stripped)
KEYS = re.findall(r"^ {2}([a-z_0-9]+): \{", BLOCK, re.M)


def entry(key):
    """One entry's source text, markup stripped."""
    i = BLOCK.index(f"\n  {key}: {{")
    nxt = re.search(r"\n {2}[a-z_0-9]+: \{", BLOCK[i + 1:])
    return re.sub(r"<[^>]+>", "", BLOCK[i:i + 1 + nxt.start()] if nxt else BLOCK[i:])


def one(pattern, text=TEXT):
    """The single match of pattern in the help (a phrase quoted twice would hide a stale copy)."""
    found = re.findall(pattern, text)
    assert len(found) == 1, (pattern, found)
    return found[0]


class EveryEntryHasAPlace(unittest.TestCase):
    def test_every_question_mark_has_an_entry(self):
        dynamic = set(re.findall(r"HELP\.([a-z_0-9]+)\s*=", JS))
        used = set(re.findall(r'data-help="([a-z_0-9]+)"', HTML + JS))
        self.assertEqual(sorted(used - set(KEYS) - dynamic), [])

    def test_every_entry_can_be_opened(self):
        used = set(re.findall(r'data-help="([a-z_0-9]+)"', HTML + JS))
        opened = set(re.findall(r'openExplain\("([a-z_0-9]+)"', JS))
        pages = set(re.findall(r': "([a-z_0-9]+)"', JS[JS.index("const PAGE_HELP"):JS.index("\n", JS.index("const PAGE_HELP"))]))
        self.assertEqual(sorted(set(KEYS) - used - opened - pages), [])     # base_case, bias_range until 14 Dec 2026

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_every_library_link_is_an_entry_and_a_lesson(self):
        lib = json.loads(subprocess.run(
            ["node", "-e", "global.window={};require(process.argv[1]);const L=window.GEX_LIBRARY;"
                           "console.log(JSON.stringify({f:L.forHelp,l:L.lessons.map(x=>x.id)}))",
             str(ROOT / "dashboard" / "assets" / "library.js")], capture_output=True, encoding="utf-8", check=True).stdout)
        self.assertEqual(sorted(set(lib["f"]) - set(KEYS)), [])
        self.assertEqual(sorted(set(lib["f"].values()) - set(lib["l"])), [])


def sentences(text):
    """Sentences of 40+ characters; one holding a template value ("${") is skipped, as its words are not fixed."""
    out = []
    for sen in re.split(r"(?<=[.!?])\s+|`|\",\s*\"|\[\"|\"\]", text):
        sen = " ".join(sen.split())
        if len(sen) >= 40 and "${" not in sen:
            out.append(sen)
    return out


class OneLineThenMore(unittest.TestCase):
    def test_the_drawer_shows_the_line_what_it_is_not_then_more(self):
        self.assertIn('${h.isnt ? `<div class="ex-not">${h.isnt}</div>` : ""}${first}${live}`', JS)
        self.assertIn('`<details class="ex-fold"><summary>More</summary>${rest}</details>`', JS)

    def test_no_sentence_is_in_two_entries(self):
        where = {}
        for k in KEYS:
            for sen in set(sentences(entry(k))):
                self.assertNotIn(sen, where, f"{k} repeats {where.get(sen)}: {sen}")
                where[sen] = k

    def test_what_it_is_not_is_said_once(self):
        keys = re.findall(r'^ {2}([a-z_0-9]+): \{title: "[^"]*", tldr: (?:"[^"]*"|`[^`]*`), isnt:', BLOCK, re.M)
        self.assertGreaterEqual(len(keys), 17)
        for k in keys:
            e = entry(k)
            isnt = re.search(r'isnt: (?:"([^"]*)"|`([^`]*)`)', e)
            said = isnt[1] or isnt[2]
            body = e[e.index("body:"):] if "body:" in e else ""
            for part in re.split(r"(?<=[.;:])\s+", said):
                core = part.strip(" .;:")
                if len(core) >= 15:
                    self.assertNotIn(core, body, f"{k}: '{core}' is also in its body")


class NamesThatExist(unittest.TestCase):
    def test_pages_and_tabs_named_in_the_help(self):
        names = set(re.findall(r'\["[a-z]+", "([^"]+)", "[A-Z]*"\]', JS[JS.index("const PAGES = ["):]))
        for name, kind in set(re.findall(r"(?:the |on |in |see )([A-Z][A-Za-z]+(?: [A-Za-z]+)?) (page|tab)\b", TEXT)):
            self.assertIn(name, names, f"the help names the {name} {kind}")

    def test_cards_named_in_the_help(self):
        for name in set(re.findall(r"(?:the |on |in |see )([A-Z][A-Za-z]+(?: [A-Za-z]+)?) card\b", TEXT)):
            self.assertRegex(HTML, rf">\s*{re.escape(name)}\s*<", f"the help names the {name} card")


class NumbersFromTheirSource(unittest.TestCase):
    """Each number the help states is the constant it describes (read from its source, not copied)."""

    def test_the_paste_schedule(self):
        times = publish.DEFAULT_TIMES_ET
        mins = sorted(int(t[:2]) * 60 + int(t[3:]) for t in times if t != "09:45")
        step = {b - a for a, b in zip(mins, mins[1:])}
        self.assertEqual(step, {int(one(r"a new one every (\d+) minutes"))})
        self.assertIn("09:45", times)
        self.assertIn("plus 9:45 AM ET", TEXT)

    def test_the_regime_strips_days(self):
        from gexpro import ledger
        self.assertEqual(int(one(r"the last (\d+) trading days")), ledger.VIEW_DAYS)

    def test_the_indicators_stale_mark(self):
        self.assertEqual(one(r"marks levels stale after (\d+) minutes"), re.search(r"^staleMin = (\d+)", PINE, re.M)[1])

    def test_the_heatmaps_hatched_ground(self):
        self.assertEqual(int(one(r"more than (\d+) minutes older than the candle")) * 60,
                         int(re.search(r"^const HM_GAP_S = (\d+);", JS, re.M)[1]))

    def test_the_cockpit_lift_and_dim(self):
        near, far = one(r"A level within ([\d.]+)σ lifts and its chart line thickens; one beyond ([\d.]+)σ dims")
        m = re.search(r"^const CK_NEAR = ([\d.]+), CK_FAR = ([\d.]+);", JS, re.M)
        self.assertEqual((float(near), float(far)), (float(m[1]), float(m[2])))

    def test_the_track_records_touch_and_horizons(self):
        self.assertEqual(float(one(r"touched when price trades within (\d+)% of an expected move")), score.TOUCH * 100)
        self.assertEqual(tuple(int(x) for x in one(r"price was (\d+), (\d+) and (\d+) minutes later")), reactions.HORIZONS)

    def test_the_band_clock(self):
        self.assertEqual(int(one(r"A model, recomputed every (\d+) minutes")) * 60, bands.INTERVAL_S)

    def test_the_flow_quote_age(self):
        self.assertEqual(float(one(r"at most (\d+) seconds older")), flow.MAX_AGE_S)

    def test_the_splits(self):
        n, perms = one(r"every group has (\d+) sessions, by shuffling whole sessions between groups ([\d,]+) times")
        self.assertEqual((int(n), int(perms.replace(",", ""))), (splits.MIN_GROUP, splits.PERMS))
        self.assertEqual(int(one(r"the split closest to testable needs (\d+) sessions")), splits.MIN_GROUP)

    def test_the_risk_windows(self):
        self.assertEqual(int(one(r"daily returns \(the last (\d+) sessions\)")), risk.WINDOW)
        bt, win = one(r"each of the last (\d+) sessions against the VaR made from the (\d+) sessions before it")
        self.assertEqual((int(bt), int(win)), (risk.BACKTEST, risk.WINDOW))


if __name__ == "__main__":
    unittest.main()
