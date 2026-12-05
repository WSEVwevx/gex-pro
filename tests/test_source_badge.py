"""Which math is on screen (GEX PRO 1.0, L2): one source badge beside the key number, and a banner that names the smile
when the smile made the numbers (before 2026-11-29 it said "no skew" either way). The page's own functions, run in node."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "dashboard" / "assets" / "terminal.css").read_text(encoding="utf-8")


def grab(start, end="\n"):
    i = JS.index(start)
    return JS[i:JS.index(end, i) + len(end)]


def badge(summary, short=False):
    src = ('const ET = {timeZone: "America/New_York"};\nconst esc = s => String(s);\n'
           + grab("const provName") + grab("const liveVol") + grab("const liveAt") + grab("const smileDay") + grab("function srcText(s, short){", "\n}\n")
           + f"console.log(JSON.stringify(srcText({json.dumps(summary)}, {json.dumps(short)})));")
    return json.loads(subprocess.run(["node", "-e", src], capture_output=True, encoding="utf-8", check=True).stdout)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Badge(unittest.TestCase):
    def test_the_vix_curve(self):
        self.assertEqual(badge({"backup": "x", "chain": "occ"}), "Estimate · OCC OI (end of day) + VIX-family vols · no 0DTE, top levels only (one vol per expiry)")
        self.assertEqual(badge({"backup": "x", "chain": "occ"}, True), "Estimate · OCC + VIX vols · no 0DTE, top levels only (one vol per expiry)")

    def test_the_smile_names_its_session(self):
        s = {"backup": "x", "chain": "occ+lse", "smile": {"session": "2026-11-27"}}
        self.assertEqual(badge(s), "Estimate · OCC OI (end of day) + LSE smile (Nov 27) · 0DTE out (yesterday's smile)")
        self.assertEqual(badge(s, True), "Estimate · OCC + smile Nov 27 · 0DTE out (yesterday's smile)")

    def test_a_rebuilt_morning_says_when_in_et(self):
        s = {"backup": "x", "chain": "occ", "rebuilt": {"built_at": "2026-11-30T19:02:00Z"}}
        self.assertEqual(badge(s), "Estimate · OCC OI (end of day) + VIX-family vols · no 0DTE, top levels only (one vol per expiry) · Rebuilt 2:02 PM ET")

    def test_a_full_chain_needs_no_badge(self):
        self.assertEqual(badge({"chain": "cboe"}), "")

    def test_a_live_smile_names_its_newest_trade_in_et(self):
        s = {"backup": "x", "chain": "occ+lse", "smile": {"session": "2026-11-30", "live": {"newest": "2026-12-01T19:48:48+00:00"}}}
        self.assertEqual(badge(s), "Estimate · OCC OI (end of day) + LSE live smile (2:48:48 PM ET) · 0DTE out (too few trades yet)")
        self.assertEqual(badge(s, short=True), "Estimate · OCC + live smile · 0DTE out (too few trades yet)")


class Page(unittest.TestCase):
    def test_no_estimate_banner_the_tag_says_it(self):
        # owner, 3 Dec 2026: no yellow banner; the price's tag keeps what it said (source, smile, 0DTE in or out)
        self.assertNotIn('<div class="banner backup">', JS)
        self.assertIn('lv.zero_dte ? "0DTE in" : "0DTE out (too few trades yet)"', JS)

    def test_the_badge_sits_with_the_key_number(self):
        self.assertIn('<div class="lvh-big">${num(ref)}</div>', JS)
        self.assertIn("${srcBadge(s)}</div>", JS)

    def test_no_internal_provider_name_on_screen(self):
        self.assertIn('const provName = p => ({OCCLSE: "OCC", OCC: "OCC", TRADIER: "Tradier"})[p] || p;', JS)
        # the status chip shows `used`: "OCC + LSE" on the local app, never on the public site (owner, 3 Dec 2026)
        self.assertIn('const prov = (s && s.provider) || w.provider, used = !STATIC && prov === "OCCLSE" ? "OCC + LSE" : provName(prov)', JS)
        for line in JS.splitlines():
            if re.search(r"\$\{esc\((?:s\.provider|w\.provider)", line) and "provName" not in line:
                self.fail(line.strip()[:120])

    def test_the_head_reserves_the_badge_line(self):
        self.assertIn("min-height:160px}", CSS)
        self.assertIn("min-height:195px}", CSS)


if __name__ == "__main__":
    unittest.main()
