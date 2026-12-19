"""The site's motion and loading system (dashboard/assets/terminal.css, app.js, index.html): one set of durations and
curves, no endless animation, a shape wherever something is loading, and failures that say what happens next."""
import json
import re
import unittest
from pathlib import Path

DASH = Path(__file__).resolve().parent.parent / "dashboard"
CSS = (DASH / "assets" / "terminal.css").read_text(encoding="utf-8")
JS = (DASH / "assets" / "app.js").read_text(encoding="utf-8")
HTML = (DASH / "index.html").read_text(encoding="utf-8")
TICKER = "animation:mq var(--mq-dur,80s) linear infinite"      # the one exception: the scrolling ticker is content, not an effect


class TestMotionTokens(unittest.TestCase):
    def test_three_durations_two_curves_nothing_over_300ms(self):
        root = CSS.split(":root{", 1)[1].split("}", 1)[0]
        got = dict(re.findall(r"--(t-\w+|ease[\w-]*):([^;]+);", root))
        self.assertEqual(sorted(got), ["ease", "ease-out", "t-fast", "t-slow", "t-std"])
        for k in ("t-fast", "t-std", "t-slow"):
            self.assertLessEqual(int(got[k].replace("ms", "")), 300, k)

    def test_every_transition_and_animation_uses_the_tokens(self):
        for decl in re.findall(r"(?:transition|animation):[^;}]*", CSS):
            if decl in (TICKER, "animation:none"):
                continue
            self.assertNotRegex(decl, r"(?<![\w-])\d*\.?\d+m?s\b", f"a duration outside the tokens: {decl}")
            self.assertIn("var(--t-", decl, decl)
            self.assertRegex(decl, r"var\(--ease(-out)?\)", f"a curve outside the tokens: {decl}")

    def test_nothing_loops_but_the_ticker(self):
        self.assertEqual(CSS.count("infinite"), 1)
        self.assertIn(TICKER, CSS)
        self.assertEqual(sorted(re.findall(r"@keyframes ([\w-]+)", CSS)), ["fade-in", "moved", "mq", "rp-flash"])

    def test_reduced_motion_is_one_switch(self):
        self.assertIn("@media(prefers-reduced-motion:reduce){:root{--t-fast:0ms; --t-std:0ms; --t-slow:0ms}}", CSS)
        self.assertIn('matchMedia("(prefers-reduced-motion: reduce)")', JS)
        self.assertIn("const calm = REDUCED || document.hidden;", JS)             # nor in a background tab: no queued burst
        self.assertNotIn('behavior: "smooth"', JS)                                 # scrolling has no token, so it is instant

    def test_script_sets_no_durations_of_its_own(self):
        self.assertNotRegex(JS, r"\.style\.(transition|animation)\s*=")
        self.assertNotRegex(JS, r"transition\s*:\s*[^;\"'`]*\d+m?s")


class TestLoadingAndStates(unittest.TestCase):
    def test_loading_is_always_a_shape(self):
        # the word "Loading" survives only inside a skeleton (for screen readers); nothing shows it as plain text
        for name, src in (("index.html", HTML), ("app.js", JS)):
            for m in re.finditer(r"Loading", src):
                before = src[max(0, m.start() - 60):m.start()]
                self.assertRegex(before, r'class="skeleton[^"]*"[^>]*>$', f"{name}: plain loading text near ...{before[-40:]!r}")
        self.assertIn(".skeleton{font-size:0;color:transparent", CSS)

    def test_every_data_card_starts_as_a_skeleton(self):
        for card in ("regimeCard", "priceCard", "netCard", "planCard", "biasCard", "drvSum", "trkKpis"):
            self.assertRegex(HTML, rf'id="{card}">(?:<div class="eyebrow">[^<]*</div>)?<div class="skeleton"', card)

    def test_cards_keep_their_height_between_visits(self):
        for piece in ("function reserve()", "c.style.minHeight = h ? h + \"px\" : \"\"", "function settle()", "store.set(HKEY, JSON.stringify(cardH))"):
            self.assertIn(piece, JS)

    def test_a_first_visit_reserves_the_usual_heights(self):
        m = re.search(r"const DEFAULT_H = \{wide: (\{.*?\}),\s+narrow: (\{.*?\})\};", JS, re.S)
        self.assertIsNotNone(m)
        views = set(re.findall(r'<div id="(\w+View)"', HTML))
        for block in m.groups():
            got = dict(re.findall(r"(\w+View):\[([\d,]+)\]", block))
            self.assertEqual(set(got), views, "a page has no default heights")
            self.assertTrue(all(h.replace(',', '').isdigit() for h in got.values()))

    def test_empty_states_say_what_is_missing_and_when(self):
        self.assertGreaterEqual(JS.count('stateHtml("empty"'), 8)
        for vague in ('>No data.<', '>No data yet.<', '>No sessions yet.<', '>Nothing graded yet.<', "Not available right now (needs"):
            self.assertNotIn(vague, JS)

    def test_a_failure_says_what_is_shown_and_what_happens_next(self):
        self.assertNotRegex(JS, r"(?<![\w.])OFFLINE(?!\w)")
        self.assertIn("Showing the ${lastGood()} ET numbers.", JS)
        self.assertIn("Retrying by itself.", JS)
        self.assertNotIn('"Data error: "', JS)                                    # no raw error text on the page
        self.assertIn('document.body.classList.toggle("stale-data", !!lag || slow);', JS)  # old data is marked on each market card
        self.assertIn("body.stale-data", CSS)

    def test_a_real_move_follows_the_replay_rule(self):
        self.assertIn("Math.abs(now - was) >= 0.001 * Math.abs(was)", JS)         # zero gamma: 0.1%, as gexsys/timeline.py MOVE_ZG
        from gexsys import timeline
        self.assertEqual(timeline.MOVE_ZG, 0.001)


class TestBiasPage(unittest.TestCase):
    def test_the_gauge_flips_where_the_model_flips(self):
        src = (DASH.parent / "gexsys" / "bias.py").read_text(encoding="utf-8")
        self.assertIn('"Bullish" if score >= 0.75 else "Bearish" if score <= -0.75', src)
        self.assertIn("const BIAS_FLIP = 0.75, GAUGE_MAX = 2;", JS)
        for piece in ("at(-BIAS_FLIP)", "at(BIAS_FLIP)", "at(b.score)"):
            self.assertIn(piece, JS)

    def test_one_verdict_card_and_nothing_said_twice(self):
        view = HTML.split('<div id="biasView"', 1)[1].split("<!--", 1)[0]
        self.assertEqual(view.count('class="card'), 5)                     # verdict, chart, factors, regime strip, positioning
        self.assertNotIn("b.summary", JS)                                  # the sentence that repeated the cards
        self.assertIn('$("biasSummary").textContent = "";', JS)
        self.assertIn("#biasSummary:empty{display:none}", CSS)

    def test_levels_on_the_page_are_whole_points(self):
        body = JS.split("function renderBias(w){", 1)[1].split("function drawReplay", 1)[0]
        self.assertNotRegex(body, r"num\((b\.target|b\.range\[\d\]|ref|p\[1\])\)")
        self.assertIn("const whole = t =>", JS)

    def test_factors_are_bars_that_add_up_to_the_score(self):
        for piece in ('class="fx-bar"', 'f.name === "Gamma side"', "The leans added up.", 'class="fx fx-sum"'):
            self.assertIn(piece, JS)

    def test_the_heatmap_says_when_its_data_is_from(self):
        """The subtitle's times come from the file (newest snapshot and candle), shown in ET; run in node."""
        import shutil, subprocess
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        grab = lambda start, end: start + JS.split(start, 1)[1].split(end, 1)[0]
        src = "\n".join([grab("const ET =", "\n"), grab("const etDay =", "\n"), grab("const tmET =", "\n};") + "\n};",
                          grab("const hmFmt = {", "\n};") + "\n};",
                         "const overAge = () => \"\";",         # its age notes: tests/test_freshness.py
                         grab("function hmAsOf(h, tf, live = true){", "\n}") + "\n}"])
        h = {"columns": [{"t": 1795060000}, {"t": 1795066948}], "candles": [[1795066200], [1795066500]]}   # 2026-11-19 05:42 / 05:35 UTC
        run = lambda x: subprocess.run(["node", "-e", src + f"\nconsole.log(hmAsOf({json.dumps(x)}, '5m'))"],
                                       capture_output=True, encoding="utf-8", check=True).stdout.strip()
        self.assertEqual(run(h), "2 GEX snapshots, latest Thu, Nov 19, 12:42 AM ET · candles 5m, delayed, last Nov 19 12:35 AM ET")
        self.assertEqual(run({"columns": [], "candles": []}), "0 GEX snapshots · candles 5m, delayed")
        self.assertIn('$("hmSub").textContent = `${market} futures · ${hmAsOf(hm, hmTf)}`;', JS)      # every snapshot is saved now

    def test_the_plan_marks_one_zone(self):
        """Today's plan marks exactly the zone price is in, even when C1 sits below the flip (ES on 2026-11-18:
        C1 7,329, P1 7,319, flip 7,545, price 7,342 was marked both "above C1" and "between P1 and the flip")."""
        import shutil, subprocess
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        src = "function planHere(" + JS.split("function planHere(", 1)[1].split("\n}", 1)[0] + "\n}"
        cases = [((7342, 7329, 7319, 7545), "lower"), ((7600, 7329, 7319, 7545), "above"), ((7300, 7329, 7319, 7545), "below"),
                 ((105, 110, 90, 100), "upper"), ((115, 110, 90, 100), "above"), ((95, 110, 90, 100), "lower"),
                 ((85, 110, 90, 100), "below"), ((100, 110, 90, 100), "upper"), ((99, 110, 98, 100), "lower"),
                 ((99, 110, 101, 100), "below"), ((115, 110, 90, None), "above"), ((100, 110, 90, None), None)]
        js = src + "\nconsole.log(JSON.stringify(" + json.dumps([c for c, _ in cases]) + ".map(a => planHere(...a))))"
        got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, encoding="utf-8", check=True).stdout)
        self.assertEqual(got, [w for _, w in cases])
        self.assertEqual(JS.count('here === "'), 4)                        # each plan row asks planHere, nothing else

    def test_no_failure_banner_when_the_close_is_already_shown(self):
        """The 'data source failed' banner stays away while the market is shut and the close's numbers are shown."""
        self.assertIn("h.last_error && !h.holds_latest ?", JS)
    def test_the_band_says_what_it_is_centred_on(self):
        """The +/-1 sigma range names its centre (the prior close in RTH), in the key strip and the plan; results
        saved before the field existed keep the old text. Both labels were measured to fit on one line at 375 px."""
        self.assertIn('${em.anchor_label ? "· " + esc(em.anchor_label) : "(1σ)"}', JS)
        self.assertIn('${em.anchor_label ? "Day ±1σ from " + esc(em.anchor_label) : "Day range ±1σ"}', JS)

    def test_the_plan_zones_never_overlap(self):
        """Each price lies in exactly one plan row, and it is the marked one, even when P1 sits above the flip
        (NQ on 2026-11-19: C1 27,460, P1 27,731, flip 27,035, price 27,647 was marked "above C1" while the
        plan also listed "below P1 27,731")."""
        import shutil, subprocess
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        src = ("function planHere(" + JS.split("function planHere(", 1)[1].split("\n}", 1)[0] + "\n}\n"
               + "const planEdges" + JS.split("const planEdges", 1)[1].split("\n", 1)[0])
        self.assertIn("const [hi, lo] = planEdges(C1, P1, F)", JS)
        # the Cockpit's plan uses the same edges (sweep, 14 Dec 2026: its "Below P1" overlapped when P1 sat above the flip)
        self.assertIn("const [hiE, loE] = planEdges(P.C1, P.P1, F)", JS)
        self.assertIn('`Below ${loE === P.P1 ? "P1" : fl} ${p0(loE)}`', JS)
        self.assertIn('`Above ${hiE === P.C1 ? "C1" : fl} ${p0(hiE)}`', JS)
        self.assertNotIn("`Below P1 ${p0(P.P1)}`", JS)
        levels = [(27460, 27731, 27035), (7329, 7319, 7545), (110, 90, 100), (95, 105, 100), (110, 101, 100), (99, 90, 100)]
        refs = list(range(80, 125)) + [7000, 7325, 7340, 7600, 26900, 27100, 27500, 27647, 27800]
        cases = [(r, c, q, f) for c, q, f in levels for r in refs]
        js = src + "\nconsole.log(JSON.stringify(" + json.dumps(cases) + ".map(a => [planHere(...a), planEdges(a[1], a[2], a[3])])))"
        got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, encoding="utf-8", check=True).stdout)
        for (ref, c1, p1, f), (here, (hi, lo)) in zip(cases, got):
            zones = {"above": ref >= hi, "upper": c1 > f and f <= ref < c1,          # the same rows renderPlan draws
                     "lower": p1 < f and p1 <= ref < f, "below": ref < lo}
            self.assertEqual([k for k, v in zones.items() if v], [here], (ref, c1, p1, f))
        self.assertEqual(got[cases.index((27647, 27460, 27731, 27035))], ["above", [27460, 27035]])
        # run the Cockpit's own zone lines: with P1 above the flip, the outer zone starts at the flip, not at P1
        ck = "const [hiE, loE] = planEdges(P.C1" + JS.split("const [hiE, loE] = planEdges(P.C1", 1)[1].split(".filter(z => z[0]);", 1)[0] + ".filter(z => z[0]);"
        run = (src + "\nconst p0 = x => String(x);\nconsole.log(JSON.stringify(" + json.dumps(levels) + ".map(([C1, P1, F]) => {"
               "const P = {C1, P1, flip: F}; " + ck + " return zones.map(z => z[2]); })))")
        labels = json.loads(subprocess.run(["node", "-e", run], capture_output=True, encoding="utf-8", check=True).stdout)
        self.assertEqual(labels[levels.index((110, 101, 100))], ["Above C1 110", "Flip 100 – C1 110", "Below Flip 100"])
        self.assertEqual(labels[levels.index((99, 90, 100))], ["Above Flip 100", "P1 90 – Flip 100", "Below P1 90"])
        self.assertEqual(labels[levels.index((110, 90, 100))], ["Above C1 110", "Flip 100 – C1 110", "P1 90 – Flip 100",
                                                                "Below P1 90"])
        # no 0DTE flip: the edge is zero gamma, named ZG, and the gamma is not called 0DTE
        run0 = (src + "\nconst p0 = x => String(x);\nconst P = {C1: 110, P1: 101, flip: null, ZG: 100}, F = P.flip ?? P.ZG;\n"
                + ck + "\nconsole.log(JSON.stringify(zones.map(z => [z[2], z[3]])))")
        self.assertEqual(json.loads(subprocess.run(["node", "-e", run0], capture_output=True, encoding="utf-8", check=True).stdout),
                         [["Above C1 110", "positive-gamma extension: rallies tend to slow"],
                          ["ZG 100 – C1 110", "positive gamma: two-way trade"], ["Below ZG 100", "hedging adds to selling"]])

    def test_the_reference_price_says_when_it_is_from(self):
        """The reference price shows its own time (ref_time), so the 16:00 print never reads as a live quote."""
        import shutil, subprocess
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        src = "const ET =" + JS.split("const ET =", 1)[1].split("\n", 1)[0] + "\nconst refAt =" + JS.split("const refAt =", 1)[1].split("\n", 1)[0]
        js = src + "\nconsole.log(JSON.stringify([refAt('2026-11-18T16:14:59-05:00'), refAt(null)]))"
        got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, encoding="utf-8", check=True).stdout)
        self.assertEqual(got, [" · Nov 18, 4:14 PM ET", ""])
        self.assertIn('<div class="eyebrow">Reference price${refAt(s.ref_time)}</div>', JS)
        self.assertNotIn('" future, live"', JS)                              # a time, not a claim that it is live

    def test_every_view_of_the_reference_price_has_its_time(self):
        """The 16:00 reference price carries its time wherever it is the headline number: Levels card, plan, Live table."""
        for piece in ('<div class="eyebrow">Reference price${refAt(s.ref_time)}</div>', "<span>Price${refAt(s.ref_time)}</span>",
                      '(s.etf ? "+" + s.etf : ""))}${refAt(s.ref_time)}</div>'):
            self.assertIn(piece, JS)

    def test_one_centre_for_the_1_sigma_range(self):
        """Levels' key strip and Today's plan centre the 1σ range on the same anchor (they differed by a point), and
        the Bias card's wider or narrower range is labelled as the model's, not as the 1σ range."""
        self.assertIn("const emc = em.anchor_fut ?? fut;", JS)
        self.assertIn("`${num(emc - emd, 0)} – ${num(emc + emd, 0)} ${em.anchor_label ? ", JS)      # the centre is now named
        self.assertIn("a = em.anchor_fut ?? em.anchor", JS)                    # the plan's centre
        self.assertIn("<span>Model range</span>", JS)
        self.assertNotIn("<span>Expected range</span><b>${num(b.range[0]", JS)

    def test_phone_status_chips_keep_one_height(self):
        """On a phone the status chips take 64 px with the next-event chip and 40.5 px without it: the space stays
        reserved after drawing (not only while empty), packed at the top, so a day with no event doesn't jump 23 px."""
        self.assertIn(".pagebar #status{flex-basis:100%;min-height:64px;align-content:flex-start}", CSS)
        self.assertNotIn("#status:empty{min-height:64px}", CSS)

    def test_plan_zones_name_their_scope(self):
        """Today's plan: the Regime row counts every expiry, the zones use the first expiry's flip; on 2026-11-19 NQ read
        "negative gamma" with price in a "positive gamma" zone. The zones now say 0DTE and the note says which is which."""
        self.assertIn('g0 = lv.flip != null ? "0DTE " : ""', JS)
        self.assertIn("`positive ${g0}gamma: expect", JS)
        self.assertIn("`negative ${g0}gamma: moves can extend`", JS)
        self.assertIn("the regime counts every expiry.", JS)

    def test_a_gap_in_the_replay_is_not_an_alarm(self):
        self.assertNotRegex(CSS, r"\.rp-marks s\{[^}]*(gradient|warn)")
        self.assertNotIn("no update since", JS)

    def test_every_font_size_is_on_the_type_scale(self):
        """19 sizes (10 to 26 px, half-pixel steps) became 8 tokens in terminal.css; a raw px size is a new step."""
        import re
        for name, src in (("terminal.css", CSS), ("app.js", JS), ("index.html", HTML)):
            self.assertEqual(re.findall(r"font(?:-size)?: ?(?:[1-9]00 )?[0-9.]+px", src), [], name)
        self.assertEqual(len(set(re.findall(r"--fs-[a-z0-9]+:", CSS))), 8)

    def test_health_count_names_every_row(self):
        """Data health: with problems, the summary named only them (e.g. "2 of 25 need attention") while "Not checked
        yet" rows were listed below but counted nowhere; it now adds ", 3 not checked yet"."""
        self.assertIn("`${n} of ${rows.length} need attention` + (wait ? `, ${wait} not checked yet` : \"\")", JS)


if __name__ == "__main__":
    unittest.main()
