"""The Quant tab's Risk panel (PR 4): VaR and ES by hand, Cornish-Fisher validity, the Kupiec test, no look-ahead."""
import math
import random
import unittest

from gexsys.quant import risk, stats


def closes_from(returns, start=100.0):
    out, c = [("2020-01-01", start)], start
    for i, r in enumerate(returns):
        c *= math.exp(r)
        out.append((f"d{i:05d}", c))
    return out


class Risk(unittest.TestCase):
    def test_quantile_is_type_7(self):
        self.assertEqual(risk.quantile([1, 2, 3, 4], 0.5), 2.5)
        self.assertAlmostEqual(risk.quantile(list(range(101)), 0.95), 95.0)
        self.assertAlmostEqual(risk.quantile([0, 10], 0.95), 9.5)

    def test_normal_var_and_es_by_hand(self):
        rnd = random.Random(1)
        r = [rnd.gauss(0.0005, 0.01) for _ in range(252)]
        rows, mom = risk.var_table(r, 1000.0, 20.0, None)
        mu = sum(r) / 252
        sd = math.sqrt(sum((x - mu) ** 2 for x in r) / 251)
        n95 = rows[0]["normal"]
        self.assertAlmostEqual(n95["var"], 1.6448536269514722 * sd - mu, places=15)
        self.assertAlmostEqual(n95["es"], sd * stats.npdf(1.6448536269514722) / 0.05 - mu, places=15)
        self.assertAlmostEqual(n95["usd"], n95["var"] * 1000.0 * 20.0, places=9)
        self.assertIsNone(rows[0]["garch"])
        # the 99% normal ES constant: phi(2.326) / 0.01 = 2.6652
        self.assertAlmostEqual(stats.npdf(2.3263478740408408) / 0.01, 2.6652142203457, places=9)

    def test_historical_var_and_es(self):
        losses = list(range(1, 101))                 # 1..100
        v, e, n = risk.historical(losses, 0.95)
        self.assertEqual(n, 5)
        self.assertAlmostEqual(v, 95.05)
        self.assertAlmostEqual(e, sum(range(96, 101)) / 5)

    def test_cornish_fisher_and_its_validity(self):
        self.assertEqual(risk.cf_z(1.645, 0, 0), 1.645)
        self.assertTrue(risk.cf_valid(0, 0))
        self.assertTrue(risk.cf_valid(-0.2, 3.0))
        self.assertFalse(risk.cf_valid(0.0, 12.0))     # large excess kurtosis folds the expansion over
        # K = 6.05, S = 0 at 95%: z + (z^3 - 3z) K / 24 = 1.5228, below the normal 1.645 (fat tails thin the 95% loss)
        z = 1.6448536269514722
        self.assertAlmostEqual(risk.cf_z(z, 0, 6.05), z + (z ** 3 - 3 * z) * 6.05 / 24, places=15)
        self.assertAlmostEqual(risk.cf_z(z, 0, 6.05), 1.52276, places=5)
        # with skew: S = 0.22 adds (z^2 - 1) S / 6 and takes off (2z^3 - 5z) S^2 / 36
        self.assertAlmostEqual(risk.cf_z(z, 0.22, 6.05) - risk.cf_z(z, 0, 6.05),
                               (z * z - 1) * 0.22 / 6 - (2 * z ** 3 - 5 * z) * 0.22 ** 2 / 36, places=15)
        self.assertFalse(risk.cf_valid(0.0, 8.5))     # dz_cf/dz = 1 - K/8 at z = 0: folds once K > 8

    def test_kupiec_by_hand(self):
        k = risk.kupiec(15, 508, 0.01)
        ph = 15 / 508
        lr = -2 * (493 * math.log(0.99) + 15 * math.log(0.01) - 493 * math.log(1 - ph) - 15 * math.log(ph))
        self.assertAlmostEqual(k["lr"], lr, places=12)
        self.assertAlmostEqual(k["p_value"], math.erfc(math.sqrt(lr / 2)), places=15)
        self.assertEqual(risk.kupiec(0, 100, 0.05)["x"], 0)
        self.assertAlmostEqual(risk.kupiec(5, 100, 0.05)["lr"], 0.0, places=12)

    def test_backtest_uses_only_earlier_returns(self):
        rnd = random.Random(7)
        r = [rnd.gauss(0, 0.01) for _ in range(800)]
        a = risk.backtest(r)
        b = risk.backtest(r[:-1] + [-0.5])            # a crash on the last day: a breach then, nothing earlier changes
        w = r[-253:-1]                                # the window before the last day: the same in both series
        mu = sum(w) / 252
        sd = math.sqrt(sum((x - mu) ** 2 for x in w) / 251)
        for lv, z in (("0.95", 1.6448536269514722), ("0.99", 2.3263478740408408)):
            last_a = -r[-1] > z * sd - mu
            self.assertEqual(b["levels"][lv]["normal"]["x"], a["levels"][lv]["normal"]["x"] - last_a + 1)
        self.assertEqual(a["n"], 508)
        self.assertEqual(risk.backtest(r[:200])["status"], "unavailable")

    def test_panel(self):
        rnd = random.Random(3)
        c = closes_from([rnd.gauss(0, 0.01) for _ in range(900)])
        out = risk.risk(c, "ES", {"status": "ok", "next_var": 0.0001})
        self.assertEqual(out["status"], "ok")
        g = out["rows"][1]["garch"]
        self.assertAlmostEqual(g["var"], 2.3263478740408408 * 0.01, places=15)
        self.assertAlmostEqual(g["usd"], g["var"] * c[-1][1] * 50.0, places=6)
        self.assertEqual(out["window"]["n"], 252)
        self.assertEqual(out["window"]["first"], c[-252][0])        # the first return's date, not its base close
        self.assertIsNone(out["roll_week"])                          # fixture dates are not ISO
        self.assertEqual(risk.risk(c[:100], "NQ", None)["status"], "unavailable")
        flat = [("d", 100.0)] * 300
        self.assertEqual(risk.risk(flat, "NQ", None)["why"], "no movement")


if __name__ == "__main__":
    unittest.main()
