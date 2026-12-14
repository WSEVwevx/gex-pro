"""GEX live table: every exposure lands in exactly one expiration, rows are evenly spaced around price."""
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from gexsys import ladder
from gexsys.service import MarketWorker
from gexsys.models import ChainSnapshot, OptionContract, OptionType, Quality, SourceKind
from tests.test_integration import synth_cfg


class TestLadder(unittest.TestCase):
    def test_totals_rows_and_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = MarketWorker(synth_cfg(tmp))
            w.step()
            L = w.result["ladder"]
        s = w.result["summary"]
        self.assertAlmostEqual(sum(e["net"] for e in L["expirations"]), s["net"], delta=abs(s["net"]) * 1e-6 + 2 * len(L["expirations"]))
        ks = [r["k"] for r in L["rows"]]
        self.assertEqual(ks, sorted(ks, reverse=True))                       # highest strike first, like a ladder
        self.assertTrue(all(abs(k - L["spot"]) <= ladder.WINDOW * L["spot"] + L["width"] for k in ks))
        self.assertTrue(all(abs((k / L["width"]) - round(k / L["width"])) < 1e-6 for k in ks))
        cell = next(iter(L["rows"][len(ks) // 2]["x"].values()))
        self.assertEqual(len(cell), len(L["fields"]))
        self.assertGreaterEqual(min(cell[2:]), 0)                             # OI and volume are counts

    def test_put_call_totals_are_every_strike(self):
        # 14 Dec 2026: the Live table's put/call summed only its rows near price and contracts with open interest, so it
        # differed from the Levels page's. Each expiration now carries its whole chain's totals, the same contracts as
        # extras.flow_ratios; recounted here by hand from the chain below (exact: whole contracts)
        utc = timezone.utc
        asof = datetime(2026, 12, 14, 15, 0, tzinfo=utc)
        e1, e2, gone = (datetime(2026, 12, 14, 21, 0, tzinfo=utc), datetime(2026, 12, 18, 21, 0, tzinfo=utc),
                        datetime(2026, 12, 14, 14, 30, tzinfo=utc))
        C, P = OptionType.CALL, OptionType.PUT
        mk = lambda t, k, e, oi, v: OptionContract(f"X{k}{t.value}", "NDXP", "NDX", t, k, e, 100.0, oi, v, iv=0.2)
        cs = [mk(C, 21000, e1, 100, 50), mk(P, 21000, e1, 300, 80),
              mk(C, 21000, e1, 0, 400),                             # no open interest, traded today: volume counts
              mk(P, 30000, e1, 70, 5),                              # far from price: outside the rows, still counted
              mk(C, 21000, e2, 20, 1), mk(P, 20900, e2, 10, 2),
              mk(P, 21000, gone, 999, 999)]                         # settled before asof: never counted
        snap = ChainSnapshot("NDX", SourceKind.INDEX, 21000.0, asof, Quality.REALTIME, cs, "test")
        rows = [SimpleNamespace(contract=c, exposure=1.0, sign=1, t_years=0.01, iv=0.2)
                for c in cs if c.open_interest and c.expiration > asof]
        res = SimpleNamespace(spot=21000.0, rows=rows, asof=asof, basket=["2026-12-14", "2026-12-18"], unit="usd_per_1pct")
        E = ladder.build_ladder(res, snap)["expirations"]
        self.assertEqual([(e["date"], e["oi"], e["vol"]) for e in E],
                         [("2026-12-14", [100.0, 370.0], [450.0, 85.0]), ("2026-12-18", [20.0, 10.0], [1.0, 2.0])])
        # the rows near price hold less: the far put is not in them (what the table used to sum)
        row_put_oi = sum(v[3] for r in ladder.build_ladder(res, snap)["rows"] for v in r["x"].values())
        self.assertEqual(row_put_oi, 310.0)
        # an ETF option on the forward path counts as extras counts it: OI and volume / the rebase factor (2.0 here)
        etf = OptionContract("QQQ1", "QQQ", "QQQ", P, 21000, e2, 100.0, 40, 8, iv=0.2, div_yield=0.005)
        snap.contracts.append(etf)
        res.forward = {"etf_rebase": 2.0}
        E = ladder.build_ladder(res, snap)["expirations"]
        self.assertEqual((E[1]["oi"], E[1]["vol"]), ([20.0, 30.0], [1.0, 6.0]))

    def test_expiry_strip_selection(self):
        ny = timezone(timedelta(hours=-4))
        days = [datetime(2026, 10, d, 16, tzinfo=ny) for d in (26, 27, 28, 29, 30)] + \
               [datetime(2026, 11, 20, 9, 30, tzinfo=ny), datetime(2026, 11, 20, 16, tzinfo=ny), datetime(2026, 11, 24, 16, tzinfo=ny)]
        got = ladder.pick_expirations(days)
        self.assertEqual(got[:3], days[:3])                                   # the 3 nearest
        self.assertIn(days[4], got)                                           # a Friday
        self.assertIn(days[5], got)                                           # the monthly (AM and PM)
        self.assertNotIn(days[3], got)                                        # a Thursday after the first 3
        self.assertNotIn(days[7], got)                                        # a Tuesday after the first 3
        self.assertTrue(ladder._monthly(days[6].date()))
        # defect 27: Good Friday 26 Mar 2027 is a holiday, so that week's weekly expires Thursday; Juneteenth (Fri 19
        # Jun 2026) is June's third Friday, so June's monthly expires Thursday the 18th
        et = timezone(timedelta(hours=-4))
        holiday = [datetime(2027, 3, d, 16, tzinfo=et) for d in (15, 16, 17, 18, 22, 25, 29)]
        got = ladder.pick_expirations(holiday)
        self.assertIn(holiday[5], got)                                        # Thu 25 Mar: the week's last day
        self.assertNotIn(holiday[4], got)                                     # Mon 22 Mar: an ordinary day
        self.assertTrue(ladder._monthly(date(2026, 6, 18)))
        self.assertFalse(ladder._monthly(date(2026, 6, 19)))
        self.assertTrue(ladder._monthly(date(2027, 3, 19)))
        self.assertFalse(ladder._monthly(date(2027, 3, 25)))
        self.assertTrue(ladder._monthly(date(2026, 11, 20)))
        self.assertEqual(ladder.band_width(29000.0), 40)                          # NDX: 40-point rows
        self.assertEqual(ladder.band_width(7650.0), 10)                           # SPX: 10-point rows


if __name__ == "__main__":
    unittest.main()
