"""Polish from the local sweep of 14 Dec 2026, 2:20-2:57 AM ET (after #273), each held by a test."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

from gexsys import clock as K, engine, extras
from gexsys.providers.synthetic import make_chain

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "dashboard" / "assets" / "terminal.css").read_text(encoding="utf-8")


def node(src: str):
    return json.loads(subprocess.run(["node"], input=src, capture_output=True, encoding="utf-8", check=True).stdout)


def block(start: str, end: str) -> str:
    return start + JS.split(start, 1)[1].split(end, 1)[0]


class CharmSign(unittest.TestCase):
    """The Cockpit's charm clock showed the dealers' delta change ("-$88M" per hour, red) beside Levels' "Dealers buy"
    and Bias's "buying about $2,097M" a day for the same flow. The clock now shows the hedge trade, + = buy."""

    def test_the_clocks_trade_is_levels_charm_flow_per_hour(self):
        # independent of the page: both numbers from one synthetic chain at the same time; tolerance fixed at 1% before
        # running (Levels divides by 365 days, the clock by YEAR_SECONDS / 3600 hours; rows without an IV differ)
        cfg = engine.EngineConfig(recompute_greeks="always")
        for root in ("SPX", "NDX"):
            snap = make_chain(root, dtes=(1, 3), n_strikes=6)
            res = engine.compute(snap, cfg)
            per_hour = K.clock(res, snap, cfg, at=[res.asof])["horizons"][0]["flow_per_hour"]
            day = extras.greek_exposures(snap, res)["charm_flow_usd_per_day"]
            self.assertNotEqual(day, 0)
            self.assertAlmostEqual(-per_hour * 24 / day, 1.0, delta=0.01, msg=root)    # same sign, same size

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_clock_row_shows_the_trade(self):
        src = ('const ET = {timeZone: "America/New_York"}; const etDay = d => d.toLocaleDateString("en-US", ET);'
               'const esc = x => String(x); const num = (x, d=2) => x == null || !isFinite(x) ? "-" : Number(x).toLocaleString("en-US",{minimumFractionDigits:d,maximumFractionDigits:d});'
               + block("const money = x =>", "\n") + "\n" + block("const tmET = ms =>", "\nconst ckSg") + "\n"
               + block("function ckClock(c, replay){", "\n// the level bands")
               + '\nconst h = {t: "2026-12-14T15:00:00Z", contracts: 10, zero_gamma: 1, call_wall: 2, put_wall: 0, levels: {P1: -0.001}};'
               + '\nconst c = {status: "ok", asof: "2026-12-14T07:30:00Z", levels_at: {P1: 26507}, horizons: [{...h, flow_per_hour: -88.4e6}, {...h, flow_per_hour: 1.5e6}]};'
               + "\nconsole.log(JSON.stringify(ckClock(c, false)))")
        html = node(src)
        self.assertIn('<span class="pos">+$88M</span>', html)       # delta change -88M: dealers buy 88M an hour
        self.assertIn('<span class="neg">-$2M</span>', html)
        self.assertNotIn("−0%", html)                               # a -0.1% strength change reads 0%
        self.assertIn(">0%<", html)

    def test_the_help_says_which_sign(self):
        self.assertIn("hedge flow per hour from time passing alone, in dollars of the index: + is demand (their purchases), − is supply", JS)
        self.assertNotIn("the modeled dealers' delta change per hour from time passing alone, in dollars of the index.", JS)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ReferenceLabel(unittest.TestCase):
    """Levels > More numbers read "NDX close / last 26,448.65": that was the live future converted back, and ES's
    "SPX close / last 7,112.35" was the SPXW parity forward. The label now names what the number is."""

    def name(self, fwd, source):
        src = ("const esc = x => String(x);" + block("function refName(", "\nfunction refSub(")
               + f"\nconsole.log(JSON.stringify(refName({{forward: {json.dumps(fwd)}}}, {{source: {json.dumps(source)}}})))")
        return node(src)

    def test_each_kind_of_reference(self):
        self.assertEqual(self.name({"reference_source": "SPXW 2026-12-14 parity forward"}, "SPX"), "SPXW options' forward")
        self.assertEqual(self.name({"moved_at": "2026-12-14T06:21:00+00:00"}, "NDX"), "NDX at the live future")
        self.assertEqual(self.name({"reference_source": "quoted price (no parity forward fitted)"}, "SPX"), "SPX")

    def test_the_card_uses_it(self):
        self.assertIn('refName(s, w) === esc(w.source) ? esc(w.source) + " close / last" : refName(s, w)', JS)



class Dated(unittest.TestCase):
    def test_a_finished_plans_odds_carry_its_day(self):
        # Quant read "PW 38% · 25,475 · the plan's chance · not reached" on Monday at 2 AM: Friday's plan, no date
        self.assertIn('(O.session ? sday(O.session) + ": " : "") + "the plan\'s chance · "', JS)


if __name__ == "__main__":
    unittest.main()
