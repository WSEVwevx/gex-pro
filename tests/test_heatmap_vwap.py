"""Heatmap VWAP (owner, 8 Dec 2026): the futures VWAP from each session start, with a toggle beside Levels.
The chart's code is run in node and checked against a recount written here from the definition alone."""
import json
import random
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")


def js_vwap(candles, starts):
    fn = "function hmVwap(candles, starts){" + JS.split("function hmVwap(candles, starts){", 1)[1].split("\n}\n", 1)[0] + "\n}"
    src = fn + f"\nconsole.log(JSON.stringify(hmVwap({json.dumps(candles)}, {json.dumps(starts)})))"
    return json.loads(subprocess.run(["node"], input=src, capture_output=True, encoding="utf-8", check=True).stdout)


def recount(candles, starts):
    """VWAP = sum((H+L+C)/3 * V) / sum(V) since the session's first bar; the first bar of a later session is a break."""
    out, num, den = [], 0.0, 0.0
    for i, (t, _o, h, low, c, v) in enumerate(candles):
        if i in starts:
            num = den = 0.0
        num += (h + low + c) / 3 * v
        den += v
        out.append(None if (i in starts and i > 0) or den == 0 else num / den)
    return out


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Vwap(unittest.TestCase):
    def test_by_hand(self):
        c = [[0, 10, 12, 9, 11, 100], [60, 11, 13, 10, 12, 300]]
        got = js_vwap(c, [0])
        self.assertAlmostEqual(got[0]["value"], 32 / 3, places=2)                       # (12+9+11)/3
        self.assertAlmostEqual(got[1]["value"], (32 / 3 * 100 + 35 / 3 * 300) / 400, places=2)

    def test_against_the_recount_over_sessions_and_zero_volume(self):
        rng = random.Random(20261208)                                                    # fixed seed
        c, p = [], 26000.0
        for i in range(300):
            o = p; cl = o + rng.uniform(-8, 8); h = max(o, cl) + rng.uniform(0, 4); low = min(o, cl) - rng.uniform(0, 4)
            c.append([i * 60, round(o, 2), round(h, 2), round(low, 2), round(cl, 2), 0 if i % 37 == 0 else rng.randint(1, 900)])
            p = cl
        starts = [0, 120, 250]
        got, want = js_vwap(c, starts), recount(c, set(starts))
        self.assertEqual([g["time"] for g in got], [x[0] for x in c])                    # one point per candle
        for g, w in zip(got, want):
            if w is None:
                self.assertNotIn("value", g)
            else:
                self.assertLessEqual(abs(g["value"] - w), 0.006)                         # rounded to the cent

    def test_no_volume_yet_means_no_value(self):
        self.assertEqual(js_vwap([[0, 1, 2, 0.5, 1.5, 0]], [0]), [{"time": 0}])


class Toggle(unittest.TestCase):
    def test_the_box_beside_levels_and_its_memory(self):
        self.assertIn('id="hmVwap" checked> VWAP</label>', HTML)
        self.assertLess(HTML.index('id="hmLevels"'), HTML.index('id="hmVwap"'))
        self.assertIn('store.set("gex.hmvw"', JS)
        self.assertIn("hmVw.setData(hmVwap(hm.candles, hm._starts || [0]));", JS)


if __name__ == "__main__":
    unittest.main()
