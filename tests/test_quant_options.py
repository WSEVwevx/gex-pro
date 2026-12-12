"""The Quant tab's Options panel (PR 7): a Black-76 chain built by hand with a known forward, rate and vol must come back
exactly - the forward, the IVs, the parity gaps, the straddle's Greeks and the one-day Taylor P&L - and LSE's trades
are matched only when they are older than the quotes. Hypothetical: no position is ever taken."""
import math
import unittest
from datetime import datetime, timedelta, timezone

from gexsys import marketcal, parity, pricing
from gexsys.quant import options as O

T0 = datetime(2026, 12, 14, 21, 0, tzinfo=timezone.utc)                 # 4:00 pm ET, Monday
EXP = "2026-12-21"
F, R, VOL = 7080.0, 0.04, 0.16


def years(exp=EXP, root="SPXW"):
    return (marketcal.option_expiry_time(datetime.fromisoformat(exp).date(), root) - T0).total_seconds() / (365 * 86400)


def chain(f=F, r=R, vol=VOL, exp=EXP, half=0.05, step=5.0, n=40, root="SPXW", t0=T0):
    t = (marketcal.option_expiry_time(datetime.fromisoformat(exp).date(), root) - t0).total_seconds() / (365 * 86400)
    df = math.exp(-r * t)
    ms = int(t0.timestamp() * 1000)
    rows = []
    for i in range(-n, n + 1):
        k = round(f / step) * step + i * step
        for cp, call in (("call", True), ("put", False)):
            p = parity.black_price(f, k, t, df, vol, call)
            if p - half <= 0:
                continue
            sym = f"{root}{exp[2:4]}{exp[5:7]}{exp[8:]}{'C' if call else 'P'}{int(k * 1000):08d}"
            rows.append({"symbol": sym, "root_symbol": root, "option_type": cp, "strike": k, "expiration_date": exp,
                         "bid": p - half, "ask": p + half, "bid_date": ms, "ask_date": ms, "bidsize": 10, "asksize": 10,
                         "greeks": {"delta": 0.5, "gamma": 0.001, "theta": -1.0, "vega": 2.0, "mid_iv": vol}})
    return rows


class Panel(unittest.TestCase):
    def setUp(self):
        self.p = O.panel({EXP: chain()}, EXP, 7075.0, "2026-12-14T21:00:00+00:00", "SPX", R)

    def test_forward_rate_and_ivs_come_back(self):
        p = self.p
        self.assertEqual(p["status"], "ok")
        self.assertAlmostEqual(p["forward"], F, places=6)                # a short expiry: DF from the rate, F the median
        self.assertAlmostEqual(p["df"], math.exp(-R * years()), places=12)
        self.assertEqual(p["quotes_at"], T0.isoformat())
        self.assertAlmostEqual(p["t_years"], years(), places=12)
        self.assertEqual(len(p["rows"]), O.STRIKES)
        self.assertEqual([r["strike"] for r in p["rows"]], [F + 5 * i for i in range(-5, 6)])
        for r in p["rows"]:
            self.assertEqual(r["side"], "call" if r["strike"] >= F else "put")    # the out-of-the-money side
            self.assertAlmostEqual(r["iv"], VOL, places=6)
            self.assertAlmostEqual(r["parity_gap"], 0.0, places=6)
            self.assertAlmostEqual(r["parity_bound"], 0.10, places=12)        # half of each 0.10 spread
            self.assertTrue(r["inside"])
        self.assertEqual(p["parity"]["inside"], O.STRIKES)
        self.assertFalse(p["spot_stale"])                                 # 7075 vs 7080: 0.07%
        self.assertAlmostEqual(p["spot_gap"], 7075 / F - 1, places=6)

    def test_atm_greeks_by_hand(self):
        a, t, df = self.p["atm"], years(), math.exp(-R * years())
        self.assertEqual(a["strike"], F)
        self.assertAlmostEqual(a["iv"], VOL, places=6)
        v = lambda f, tt, s=VOL: parity.black_price(f, F, tt, df, s, True) + parity.black_price(f, F, tt, df, s, False)
        self.assertAlmostEqual(a["price"], 100 * v(F, t), places=3)
        h = 0.01                                                        # finite differences on the same pricer
        self.assertAlmostEqual(a["delta"], 100 * (v(F + h, t) - v(F - h, t)) / (2 * h), places=4)
        self.assertAlmostEqual(a["gamma"], 100 * (v(F + 1, t) - 2 * v(F, t) + v(F - 1, t)), places=4)
        self.assertAlmostEqual(a["theta"], 100 * (v(F, t - 1 / 365) - v(F, t)), places=3)
        self.assertAlmostEqual(a["vega"], 100 * (v(F, t, VOL + 0.005) - v(F, t, VOL - 0.005)), places=3)
        d1 = (0.5 * VOL * VOL * t) / (VOL * math.sqrt(t))                # closed form at K = F
        self.assertAlmostEqual(a["gamma"], 100 * 2 * df * pricing.norm_pdf(d1) / (F * VOL * math.sqrt(t)), places=9)
        self.assertEqual(a["tradier"]["vega"], 400.0)                    # Tradier's per share x 100, call + put

    def test_taylor_by_hand(self):
        a, tay, t, df = self.p["atm"], self.p["taylor"], years(), math.exp(-R * years())
        dF = F * VOL * math.sqrt(1 / 365)
        self.assertAlmostEqual(tay["one_sigma_points"], dF, places=6)
        v = lambda f, tt: parity.black_price(f, F, tt, df, VOL, True) + parity.black_price(f, F, tt, df, VOL, False)
        for name, s in (("up", 1), ("down", -1)):
            x = tay[name]
            self.assertAlmostEqual(x["taylor"], a["delta"] * s * dF + 0.5 * a["gamma"] * dF * dF + a["theta"], places=6)
            self.assertAlmostEqual(x["exact"], 100 * (v(F + s * dF, t - 1 / 365) - v(F, t)), places=6)
            self.assertAlmostEqual(x["error"], x["taylor"] - x["exact"], places=9)

    def test_lse_trades_only_before_the_quotes(self):
        rows = chain()
        sym = next(r["symbol"] for r in rows if r["strike"] == F + 10 and r["option_type"] == "call")
        sym2 = next(r["symbol"] for r in rows if r["strike"] == F - 10 and r["option_type"] == "put")
        lse = {sym: {"ts": (T0 - timedelta(minutes=3)).isoformat(), "iv": 0.17, "price": 40.0},
               sym2: {"ts": (T0 + timedelta(seconds=1)).isoformat(), "iv": 0.18, "price": 41.0}}   # after: never used
        p = O.panel({EXP: rows}, EXP, 7075.0, None, "SPX", R, lse)
        by = {r["strike"]: r for r in p["rows"]}
        self.assertEqual((by[F + 10]["iv_lse"], by[F + 10]["lse_age_s"]), (0.17, 180.0))
        self.assertIsNone(by[F - 10]["iv_lse"])
        self.assertEqual(p["lse"], {"matched": 1, "of": O.STRIKES})

    def test_a_size_zero_stamp_is_not_a_quote(self):
        rows = chain()
        late = int((T0 + timedelta(hours=1)).timestamp() * 1000)          # SPXW's 22:00 UTC end-of-day stamp, size 0
        rows[len(rows) // 2].update(bid_date=late, ask_date=late, bidsize=0, asksize=0)
        self.assertEqual(O.panel({EXP: rows}, EXP, 7075.0, None, "SPX", R)["quotes_at"], T0.isoformat())
        bare = chain(t0=datetime(2026, 12, 14, 22, 0, tzinfo=timezone.utc))
        for r in bare:
            r.update(bidsize=0, asksize=0)                                # only end-of-day stamps: capped at 4:15 pm ET
        p = O.panel({EXP: bare}, EXP, 7075.0, None, "SPX", R)
        self.assertEqual((p["quotes_at"], p["quote_kind"]), ("2026-12-14T21:15:00+00:00", "end of day"))
        self.assertEqual(self.p["quote_kind"], "quoted")

    def test_a_pass_across_midnight_et_is_read_whole(self):
        # the raw store files a response under its ET day: one pass from 11:59:50 pm to 12:00:10 am spans two folders
        import json
        import tempfile
        from pathlib import Path
        from gexsys.providers.tradier_raw import RawStore
        late = datetime(2026, 12, 15, 4, 59, 50, tzinfo=timezone.utc)                  # 11:59:50 pm ET, 14 Dec
        body = lambda rows: json.dumps({"options": {"option": rows}}).encode()
        quote = json.dumps({"quotes": {"quote": {"symbol": "SPX", "last": 7075.0, "trade_date": 0}}}).encode()
        with tempfile.TemporaryDirectory() as tmp:
            s = RawStore(Path(tmp))
            old = late - timedelta(hours=2)                                        # an earlier, complete pass
            for e in ("2026-12-21", "2026-12-28"):
                s.save("SPX", "/markets/options/chains", {"symbol": "SPX", "expiration": e}, 200, {}, body([{"strike": 1}]), now=old)
            s.save("SPX", "/markets/options/chains", {"symbol": "SPX", "expiration": "2026-12-21"}, 200, {}, body(chain()), now=late)
            s.save("SPX", "/markets/quotes", {"symbols": "SPX"}, 200, {}, quote, now=late + timedelta(seconds=10))
            s.save("SPX", "/markets/options/chains", {"symbol": "SPX", "expiration": "2026-12-28"}, 200, {},
                   body(chain(exp="2026-12-28")), now=late + timedelta(seconds=20))
            self.assertEqual(sorted(p.name for p in (Path(tmp) / "SPX").iterdir()), ["20261214", "20261215"])
            c = O.newest_chain(tmp, "SPX")
        self.assertEqual(sorted(c["chains"]), ["2026-12-21", "2026-12-28"])
        self.assertEqual(len(c["chains"]["2026-12-21"]), len(chain()))                 # this pass's file, not the older one
        self.assertEqual((c["expiration"], c["spot"], c["fetched_at"]), ("2026-12-21", 7075.0, (late + timedelta(seconds=20)).isoformat()))

    def test_outside_cash_hours_a_restamped_quote_is_capped_at_the_close(self):
        # Mon 7 Dec 2026: Tradier stamped Friday's NDXP quotes 3:00 am ET; the levels cap a non-GTH root at close + 15 min
        fri = datetime(2026, 12, 11, 21, 0, tzinfo=timezone.utc)                     # Friday's 4:00 pm ET close
        mon = datetime(2026, 12, 14, 8, 0, tzinfo=timezone.utc)                      # 3:00 am ET, Monday
        rows = chain(exp="2026-12-21", root="NDXP", t0=mon, f=26000.0, step=25.0)
        for r in rows:
            r.update(root_symbol="NDXP")
        P = O.panel({"2026-12-21": rows}, "2026-12-21", 26000.0, None, "NDX", R, fetched_at=mon + timedelta(hours=4))
        self.assertEqual((P["quotes_at"], P["quote_kind"]), ((fri + timedelta(minutes=15)).isoformat(), "end of day"))
        live = O.panel({"2026-12-21": rows}, "2026-12-21", 26000.0, None, "NDX", R, fetched_at=mon)
        self.assertEqual(live["quotes_at"], (fri + timedelta(minutes=15)).isoformat())   # 3:00 am is outside hours too
        rth = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)                     # 10:00 am ET: a live session
        P = O.panel({"2026-12-21": rows}, "2026-12-21", 26000.0, None, "NDX", R, fetched_at=rth)
        self.assertEqual((P["quotes_at"], P["quote_kind"]), (mon.isoformat(), "quoted"))

    def test_outside_cash_hours_the_derived_index_is_the_last_close(self):
        import json
        import tempfile
        from pathlib import Path
        from gexsys.providers.tradier_raw import RawStore
        sat = datetime(2026, 12, 12, 19, 45, tzinfo=timezone.utc)
        rows = chain(exp="2026-12-21", root="NDXP", f=26000.0, step=25.0)
        q = {"symbol": "NDX", "last": 26484.91, "close": 26312.85, "prevclose": 26000.0, "trade_date": 0}
        with tempfile.TemporaryDirectory() as tmp:
            s = RawStore(Path(tmp))
            s.save("NDX", "/markets/options/chains", {"symbol": "NDX", "expiration": "2026-12-21"}, 200, {},
                   json.dumps({"options": {"option": rows}}).encode(), now=sat)
            s.save("NDX", "/markets/quotes", {"symbols": "NDX,QQQ"}, 200, {}, json.dumps({"quotes": {"quote": [q]}}).encode(), now=sat)
            c = O.newest_chain(tmp, "NDX")
        self.assertEqual((c["spot"], c["spot_at"]), (26312.85, marketcal.last_close(sat).astimezone(timezone.utc).isoformat()))
        self.assertIn("derived value 26,484.91 not used", c["spot_note"])

    def test_stale_spot_flagged_and_unavailable_cases(self):
        p = O.panel({EXP: chain()}, EXP, F * 1.0054, None, "SPX", R)    # 12 Dec's NDX: 0.54% from the forward
        self.assertTrue(p["spot_stale"])
        self.assertAlmostEqual(p["forward"], F, places=6)               # the forward does not move with a stale quote
        self.assertEqual(O.panel({EXP: chain()}, EXP, None, None, "SPX", R)["status"], "unavailable")
        self.assertEqual(O.panel({EXP: chain(n=1)}, EXP, F, None, "SPX", R)["status"], "unavailable")
        self.assertEqual(O.panel({EXP: chain(root="SPX")}, EXP, F, None, "SPX", R)["why"], "no SPXW rows in the chain")
        near = "2026-12-15"                                              # 1 day after the quotes: kept only if >= 1 day
        self.assertEqual(O.pick_expiry(["2026-12-14", near, EXP], "SPXW", T0), near)
        self.assertEqual(O.pick_expiry(["2026-12-14", near, EXP], "SPXW", T0 + timedelta(minutes=1)), EXP)


if __name__ == "__main__":
    unittest.main()
