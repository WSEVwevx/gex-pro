"""The OCC chain with today's live smile from LSE's stream (gexsys/livevol.py via OccProvider._live): 0DTE gets an IV,
the page line names the newest trade, and a stream that is down falls back to yesterday's smile, saying so.
A fake stream and synthetic trades: no network, no LSE value in the repo."""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from gexsys import config as cfgmod, marketcal
from gexsys.pipeline import run_once
from gexsys.providers.lse import CREDIT
from gexsys.providers.occ import OccProvider
from tests.test_livevol import ticks_for
from tests.test_occ_chain import ROOT, ndx_pages, opener_for
from tests.test_occ_lse import StubLse, landed

UTC = timezone.utc
FRI = datetime(2026, 11, 20, 19, 30, tzinfo=UTC)          # 14:30 ET Friday: NDXP / QQQ of the 20th expire today


class FakeStream:
    def __init__(self, ticks, live=True, reason=None):
        self.ticks, self.live, self.reason, self.started = ticks, live, reason, 0

    def start(self):
        self.started += 1
        return self

    def latest(self):
        newest = max((t["_rx"] for t in self.ticks.values()), default=None)
        return dict(self.ticks), {"live": self.live, "reason": self.reason, "newest": newest, "connected_since": FRI,
                                  "per_minute": 10, "contracts": len(self.ticks), "down_since": None, "month_gib": 0.1}

    def window(self, now):
        d = now.astimezone(marketcal.NY).date()
        return marketcal.rth_open_dt(d) - timedelta(minutes=5), marketcal.rth_close_dt(d) + timedelta(minutes=5)


def trades():
    return {**ticks_for("NDXP", date(2026, 11, 20), 26200, 25, now=FRI),
            **ticks_for("NDX", date(2026, 12, 18), 26200, 50, now=FRI, span=0.06)}


def snap(stream, now=FRI):
    p = OccProvider(cache_dir=None, opener=opener_for(ndx_pages()), clock=now.timestamp, lse=StubLse(landed()), stream=stream)
    return p.fetch_snapshot("NDX"), p


def today(s, root):
    return [c for c in s.contracts if c.root == root and c.expiration.astimezone(marketcal.NY).date() == date(2026, 11, 20)]


class Live(unittest.TestCase):
    def test_0dte_gets_todays_vol_and_the_page_says_so(self):
        st = FakeStream(trades())
        s, p = snap(st)
        self.assertEqual(st.started, 1)
        zero = today(s, "NDXP")
        self.assertTrue(zero)
        self.assertTrue(all(c.iv and 0.03 <= c.iv <= 3.0 for c in zero), [c.iv for c in zero])
        self.assertEqual(today(s, "NDX"), [])                       # AM-settled: expired at the open
        self.assertTrue(all(c.iv for c in today(s, "QQQ")))         # QQQ takes the NDX live smile at the same x
        line = s.warnings[0]
        self.assertTrue(line.startswith("vol: Data: London Strategic Edge, live trades, newest 2:29:00 PM ET; 0DTE in;"), line)
        self.assertFalse(any("0DTE left out" in w for w in s.warnings))
        self.assertIn("NDX", p.live_info)
        self.assertEqual(s.source, "occ+lse")

    def test_a_down_stream_falls_back_to_yesterdays_smile_and_says_why(self):
        s, p = snap(FakeStream(trades(), live=False, reason="no trade received for 5 minutes"))
        self.assertTrue(all(c.iv is None for c in today(s, "NDXP")))
        self.assertIn("vol: LSE stream down (no trade received for 5 minutes); yesterday's smile is used", s.warnings)
        dec = [c for c in s.contracts if c.expiration.month == 12]
        self.assertTrue(all(c.iv for c in dec))

    def test_after_the_close_a_quiet_stream_says_nothing(self):
        late = datetime(2026, 11, 20, 22, 0, tzinfo=UTC)
        s, _ = snap(FakeStream({}, live=False, reason="outside the session"), now=late)
        self.assertFalse(any(w.startswith("vol:") for w in s.warnings))

    def test_too_few_trades_is_yesterdays_smile_with_a_reason(self):
        one = dict(list(trades().items())[:2])
        s, _ = snap(FakeStream(one))
        self.assertTrue(any("too few NDX trades today" in w for w in s.warnings))
        self.assertTrue(all(c.iv is None for c in today(s, "NDXP")))

    def test_without_a_stream_nothing_changes(self):
        s, p = snap(None)
        self.assertEqual(p.live_info, {})
        self.assertTrue(all(c.iv is None for c in today(s, "NDXP")))


class Labels(unittest.TestCase):
    """Every place that names the vol says live when it is (the 1 Dec review: they all said "previous session")."""

    def test_the_snapshot_carries_the_live_state(self):
        s, p = snap(FakeStream(trades()))
        lv = p.smile_info["live"]
        self.assertEqual((lv["zero_dte"], p.smile_info["credit"]), (True, CREDIT))
        self.assertEqual(lv["newest"][:19], "2026-11-20T19:29:00")
        self.assertTrue(s.warnings[1].startswith("estimate: OCC open interest (end of day) with each strike's implied vol "
                                                 "from today's live smile"), s.warnings[1])

    def test_live_without_yesterdays_smile_is_still_occ_lse(self):
        p = OccProvider(cache_dir=None, opener=opener_for(ndx_pages()), clock=FRI.timestamp, lse=StubLse({}),
                        stream=FakeStream(trades()))
        s = p.fetch_snapshot("NDX")
        self.assertEqual(s.source, "occ+lse")
        self.assertTrue(all(c.iv for c in today(s, "NDXP")))
        dec = [c for c in s.contracts if c.expiration.month == 12]
        self.assertTrue(dec and all(c.iv for c in dec))

    def test_the_pipeline_note_says_live(self):
        with tempfile.TemporaryDirectory() as tmp:
            prov = OccProvider(cache_dir=None, opener=opener_for(ndx_pages()), clock=FRI.timestamp, lse=StubLse(landed()),
                               stream=FakeStream(trades()))
            cfg = cfgmod.load(ROOT / "configs/free_nq.json")
            cfg.storage = {"root": tmp}
            sm = run_once(cfg, prov)["summary"]
        self.assertEqual(sm["backup"], "OCC open interest + today's live per-strike smile (LSE trades): an estimate")
        self.assertTrue(sm["smile"]["live"]["zero_dte"])

    def test_the_health_row_says_live_in_et(self):
        from gexsys.component import GexComponent
        from tests.test_occ_chain import worker
        w = worker()
        w.result = {"summary": {"backup": "x", "chain": "occ+lse", "smile": {"credit": CREDIT, "live": {
            "newest": "2026-11-20T19:29:00+00:00", "contracts": 120, "fitted": 2, "zero_dte": True, "gap_pts": 0.01}}}}
        g = GexComponent([])
        g.workers = {"NQ-OCCLSE": w}
        with mock.patch.dict(os.environ, {"GEX_LSE": "", "LSE_KEY": ""}):
            r = next(r for r in g.sources() if r["name"] == "NQ options chain")
        self.assertEqual(r["provider"], f"OCC open interest + today's live smile ({CREDIT} stream) + Yahoo prices (NDX)")
        self.assertTrue(r["detail"].startswith("each strike's vol from today's live trades (newest 2:29:00 PM ET, 120 contracts"))
        self.assertIn("0DTE in", r["detail"])

    def test_the_page_names_live_vol_from_the_data(self):
        js = (ROOT / "dashboard/assets/app.js").read_text(encoding="utf-8")
        for bit in ("const liveVol = s =>", "Vol <b>live ${esc(liveAt(liveVol(s)))} ET</b>", "LSE live smile (${liveAt(lv)} ET)",
                    "Estimate · OCC + live smile"):
            self.assertIn(bit, js)


if __name__ == "__main__":
    unittest.main()
