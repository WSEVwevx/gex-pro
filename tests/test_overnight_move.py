"""Overnight, NQ's options do not trade but the futures do (owner, 8 Dec 2026: "gex is never still"). The close's chain
is priced at the index price the futures imply: IVs stay solved at the close, gamma and everything after it move.
The gammas are recounted here with this file's own Black-76 (math only), sharing only the synthetic chain.
Tolerances fixed before running: 1e-9 relative on gammas and sums, exact on prices."""
import math
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from gexsys import basis, engine, extras, heatmap, marketcal
import tests.test_forward_engine as tfe

NIGHT = datetime(2026, 12, 8, 6, 30, tzinfo=timezone.utc)          # Tue 1:30 AM ET: futures trade, NDX options do not
CFG = engine.EngineConfig(forward_math=True, max_dte=60)


def night_chain():
    keep = tfe.ASOF
    tfe.ASOF = NIGHT
    try:
        snap = tfe.chain()
    finally:
        tfe.ASOF = keep
    return snap


def b76_spot_gamma(f, k, t, df, vol, c):
    sv = vol * math.sqrt(t)
    d1 = (math.log(f / k) + 0.5 * sv * sv) / sv
    return df * math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi) / (f * sv) * c * c


class EngineMove(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snap = night_chain()
        cls.s0 = cls.snap.spot
        cls.held = engine.compute(cls.snap, CFG, NIGHT)
        cls.p = cls.s0 * 1.008                                          # futures up 0.8%
        cls.mv = {"price": cls.p, "time": NIGHT - timedelta(minutes=9), "label": "NQ futures test"}
        cls.moved = engine.compute(cls.snap, CFG, NIGHT, move_to=cls.mv)

    def test_the_held_result_is_the_close(self):
        self.assertFalse(self.held.forward["options_live"])
        self.assertEqual(self.held.spot, self.s0)
        self.assertNotIn("held_reference", self.held.forward)

    def test_the_reference_is_the_futures_price_and_says_so(self):
        self.assertEqual(self.moved.spot, self.p)
        f = self.moved.forward
        self.assertEqual((f["reference"], f["held_reference"], f["reference_source"]), (self.p, self.s0, "NQ futures test"))
        self.assertEqual(f["moved_at"], (NIGHT - timedelta(minutes=9)).isoformat())

    def test_the_inputs_are_kept_as_numbers(self):
        # launch audit P3: the futures price and the basis are saved, so the reference can be recounted later
        bs = 1.001426
        fut = round(self.p * bs, 2)                                      # a futures print, in ticks
        r = engine.compute(self.snap, CFG, NIGHT, move_to=dict(self.mv, price=fut / bs, futures=fut, basis=bs))
        self.assertEqual((r.forward["moved_futures"], r.forward["moved_basis"]), (fut, bs))
        self.assertAlmostEqual(r.forward["reference"] * r.forward["moved_basis"], fut, delta=1e-9 * fut)
        self.assertIsNone(self.moved.forward["moved_futures"])          # a move given without them says so

    def test_ivs_stay_and_gammas_are_recounted_at_the_futures_price(self):
        held = {r.contract.symbol: r for r in self.held.rows}
        n = 0
        for r in self.moved.rows:
            h = held[r.contract.symbol]
            self.assertEqual(r.iv, h.iv)                                  # solved at the close's quotes either way
            self.assertEqual(r.carry, h.carry)                            # cT = F / close, DF
            ct, df = r.carry
            want = b76_spot_gamma(ct * self.p, r.contract.strike, r.t_years, df, r.iv, ct)
            self.assertLess(abs(r.gamma / want - 1), 1e-9, r.contract.symbol)
            # exposure per 1%: sign x OI x gamma x multiplier x P^2 x 1%
            ex = r.sign * r.contract.open_interest * want * r.contract.multiplier * self.p * self.p * 0.01
            self.assertLess(abs(r.exposure - ex), 1e-9 * abs(ex) + 1e-9)
            n += 1
        self.assertGreater(n, 200)
        self.assertNotEqual(self.moved.totals["net"], self.held.totals["net"])

    def test_the_sweep_agrees_at_the_new_reference(self):
        mid = self.moved.profile[len(self.moved.profile) // 2]
        self.assertLess(abs(mid[0] / self.p - 1), 1e-12)
        self.assertLess(abs(mid[1] - self.moved.totals["net"]), 1e-9 * self.moved.totals["gross"])
        # zero gamma is a sweep over prices of the same contracts: it does not depend on where the reference sits
        if self.held.zero_gamma is not None and self.moved.zero_gamma is not None:
            self.assertLess(abs(self.held.zero_gamma - self.moved.zero_gamma), self.p * 0.001)

    def test_moving_to_the_close_changes_nothing(self):
        same = engine.compute(self.snap, CFG, NIGHT, move_to=dict(self.mv, price=self.s0))
        self.assertEqual(same.totals["net"], self.held.totals["net"])

    def test_live_options_ignore_it(self):
        day = tfe.chain()                                               # Mon 10:00 AM ET: the options trade
        a = engine.compute(day, CFG, tfe.ASOF)
        b = engine.compute(day, CFG, tfe.ASOF, move_to=dict(self.mv, price=day.spot * 1.01))
        self.assertEqual((a.spot, a.totals["net"]), (b.spot, b.totals["net"]))
        self.assertNotIn("held_reference", b.forward)

    def test_the_first_expiry_tags_move_the_same_way(self):
        ex = extras.compute_extras(self.snap, CFG, self.moved)
        n = ex["nearest"]
        exp0 = n["expiration"]
        self.assertLess(abs(n["net"] - self.moved.by_expiry[exp0]["net"]), 1e-9 * self.moved.totals["gross"])
        held = extras.compute_extras(self.snap, CFG, self.held)["nearest"]
        self.assertLess(abs(held["net"] - self.held.by_expiry[exp0]["net"]), 1e-9 * self.held.totals["gross"])


class FuturesImplied(unittest.TestCase):
    T = int(datetime(2026, 12, 8, 6, 38, tzinfo=timezone.utc).timestamp())
    ASOF = datetime(2026, 12, 8, 6, 48, tzinfo=timezone.utc)
    BASIS = (1.001426, datetime(2026, 12, 7, 20, 59, tzinfo=timezone.utc), "measured")

    def run_with(self, bars, asof=None, ob=BASIS, held=26454.18):
        with mock.patch.object(basis, "_yahoo_1m", return_value=bars), mock.patch.object(basis, "observed_basis", return_value=ob):
            return basis.futures_implied("NDX", held, asof or self.ASOF)

    def test_futures_over_the_close_basis(self):
        got = self.run_with({self.T - 60: 26690.0, self.T: 26701.0, self.T + 1200: 26999.0})   # a bar after asof is not used
        self.assertEqual(got["futures"], 26701.0)
        self.assertEqual(got["price"], 26701.0 / 1.001426)
        self.assertEqual(got["time"], datetime.fromtimestamp(self.T, timezone.utc))
        self.assertIn("1:38 AM ET", got["label"])

    def test_held_when_it_cannot_be_trusted(self):
        why = lambda r: (self.assertNotIn("price", r), r["why"])[1]
        self.assertEqual(why(self.run_with({self.T - 1500: 26701.0})), "the newest NQ=F bar is 1:13 AM ET, 35 minutes old")
        self.assertIn("basis is unavailable", why(self.run_with({self.T: 26701.0}, ob=None)))
        self.assertIn("+7.6% from the close", why(self.run_with({self.T: 28500.0})))
        self.assertIn("no NQ=F bar", why(self.run_with({})))
        rth = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)
        self.assertEqual(why(self.run_with({int(rth.timestamp()) - 60: 26701.0}, asof=rth)), "the futures are not trading")
        sat = datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)
        self.assertEqual(why(self.run_with({int(sat.timestamp()) - 60: 26701.0}, asof=sat)), "the futures are not trading")
        with mock.patch.object(basis, "_yahoo_1m", side_effect=OSError("offline")):
            self.assertIn("unavailable (OSError: offline)", why(basis.futures_implied("NDX", 26454.18, self.ASOF)))

    def test_only_inputs_before_asof(self):
        self.assertEqual(marketcal.session_state(self.ASOF), "ETH")
        got = self.run_with({self.T: 26701.0})
        self.assertLessEqual(got["time"], self.ASOF)


class BarCache(unittest.TestCase):
    def test_a_copy_fetched_to_the_close_does_not_serve_now(self):
        # 8 Dec 2026 1:41 AM CT: the basis at the close cached NQ=F bars to 4:59 PM; the futures price then read them
        import io, json as js
        calls = []

        def fake(req, timeout=15):
            p2 = int(req.full_url.split("period2=")[1])
            calls.append(p2)
            body = {"chart": {"result": [{"timestamp": [p2 - 120, p2 - 60], "indicators": {"quote": [{"close": [1.0, 2.0]}]}}]}}
            return io.BytesIO(js.dumps(body).encode())
        close = datetime(2026, 12, 7, 22, 0, tzinfo=timezone.utc)
        now = datetime(2026, 12, 8, 7, 41, tzinfo=timezone.utc)
        basis._cache.clear()
        with mock.patch.object(basis.urllib.request, "urlopen", fake):
            basis._yahoo_1m("NQ=F", close)
            got = basis._yahoo_1m("NQ=F", now)
            again = basis._yahoo_1m("NQ=F", now)
        basis._cache.clear()
        self.assertEqual(len(calls), 2)                                  # refetched for now, then served from the cache
        self.assertEqual(max(got), int(now.timestamp()) - 60 - (int(now.timestamp()) - 60) % 60)
        self.assertIs(got, again)

class HeatmapSaysWhich(unittest.TestCase):
    def test_moved_columns_are_marked(self):
        s = {"forward": {"options_live": False, "held_reference": 26454.18}}
        self.assertTrue(heatmap.held(s))
        import json, tempfile
        from pathlib import Path
        snap = {"asof": "2026-12-08T06:30:00+00:00", "status": "OK", "heat": {"base": 1, "w": 1, "v": [1]}, **s}
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "20261208").mkdir()
            (Path(d) / "20261208" / "063000_0.json").write_text(json.dumps(snap))
            col = heatmap.columns_from(Path(d), datetime(2026, 12, 8, tzinfo=timezone.utc))[0]
        self.assertTrue(col["held"] and col["moved"])


if __name__ == "__main__":
    unittest.main()
