"""The OCC estimate's own track record (the owner, 2026-11-30: "Yes, add the series"): plans from the occ+vix estimate
the site shows since 19 Nov, graded apart from the main record, on this PC only. A plan frozen after its freeze window
(a past morning from saved pre-open data) is labelled rebuilt and never counted with live plans."""
import json
import os
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

from gexpro import components
from gexpro.context import pre_open
from tests.test_smile_series import BIAS, D, gex, snap
from trackrecord.occ_series import SINCE, OccTrackRecord

PAST = date(2026, 11, 24)                    # a Tuesday before the owner's word: frozen late, so rebuilt


def inp(d, asof):
    return {"market": "NQ", "underlying": "NDX", "asof": asof, "ref": 26000.0, "em": 300.0, "chain": "occ+vix",
            "paste": None, "bias": None}


def comp(tmp, now):
    plans = {D: inp(D, "2026-11-30T14:00:00+00:00"), PAST: inp(PAST, "2026-11-24T14:00:00+00:00")}
    return OccTrackRecord(pre_open=lambda d: {"NQ": plans.get(d)}, is_trading_day=lambda d: d.weekday() < 5,
                          session_close=lambda d: datetime(d.year, d.month, d.day, 21, tzinfo=timezone.utc),
                          store_dir=Path(tmp), clock=lambda: now)


def plan(tmp, d):
    return json.loads((Path(tmp) / "sessions" / f"{d}_NQ.json").read_text(encoding="utf-8"))["plan"]


class PreOpen(unittest.TestCase):
    def test_the_series_takes_only_the_occ_estimate(self):
        with tempfile.TemporaryDirectory() as tmp, BIAS:
            g = gex(tmp, {"120000_000000.json": snap("2026-11-30T12:00:00+00:00", "occ+vix"),
                          "130000_000000.json": snap("2026-11-30T13:00:00+00:00", "occ+lse"),
                          "150000_000000.json": snap("2026-11-30T15:00:00+00:00", "occ+vix")})     # after 09:30 ET
            got = pre_open(g, D, chain="occ+vix")["NQ"]
            self.assertEqual((got["asof"], got["chain"], got["paste"]), ("2026-11-30T12:00:00+00:00", "occ+vix", None))
            self.assertEqual(pre_open(g, D), {"NQ": None})                  # the main record still takes no estimate


class Series(unittest.TestCase):
    def test_a_plan_frozen_in_its_window_is_live(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = comp(tmp, datetime(2026, 11, 30, 15, 5, tzinfo=timezone.utc))          # 10:05 ET
            self.assertIn(f"{D}_NQ frozen", c.tick())
            self.assertNotIn("rebuilt", plan(tmp, D))

    def test_a_late_freeze_is_rebuilt_and_counted_apart(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = comp(tmp, datetime(2026, 11, 30, 16, 31, tzinfo=timezone.utc))         # 11:31 ET: past the window
            c.tick()
            for d in (D, PAST):
                self.assertTrue(plan(tmp, d)["rebuilt"]["late"], d)
            p = c.payload()
            self.assertEqual(p["stats"]["ALL"]["sessions"], 0)                         # nothing graded live
            self.assertEqual(p["started"], PAST.isoformat())                         # its first plan, not before SINCE
            self.assertGreaterEqual(p["started"], SINCE)

    def test_its_own_route_and_no_public_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = comp(tmp, datetime(2026, 11, 30, 15, 5, tzinfo=timezone.utc))
            self.assertEqual(list(c.routes()), ["/api/trackrecord-occ"])
            self.assertEqual((c.mirror(), c.build_static(Path(tmp), Path(tmp)), c.sources(), c.backtest()), ([], {}, [], {}))
            c.tick()
            self.assertFalse((Path(tmp) / "pastes").exists())
            p = c.payload()
            self.assertEqual((p["series"], p["credit"]), ("occ+vix", None))
            self.assertIn("no skew", p["label"])
            self.assertNotIn("London Strategic Edge", json.dumps(p))


class Switch(unittest.TestCase):
    def names(self, env):
        with mock.patch.dict(os.environ, env):
            return [c.name for c in components.default_components([])]

    def test_local_only(self):
        off = {"GEX_LSE": "", "GITHUB_ACTIONS": "", "GEX_NO_LSE": ""}
        self.assertIn("trackrecord_occ", self.names(off))                              # needs no LSE key
        self.assertNotIn("trackrecord_occ", self.names(dict(off, GITHUB_ACTIONS="true")))
        self.assertNotIn("trackrecord_occ", self.names(dict(off, GEX_NO_LSE="1")))     # the hosted build
        self.assertEqual(self.names(off)[-1], "health")

    def test_the_routes_do_not_clash(self):
        from gexpro.server import collect_routes
        with mock.patch.dict(os.environ, {"GEX_LSE": "1", "GITHUB_ACTIONS": "", "GEX_NO_LSE": ""}):
            r = collect_routes(components.default_components([]))
        self.assertTrue({"/api/trackrecord", "/api/trackrecord-smile", "/api/trackrecord-occ"} <= set(r))


class Page(unittest.TestCase):
    def test_the_card_asks_only_locally_and_has_its_reserve(self):
        root = Path(__file__).resolve().parents[1]
        js = (root / "dashboard/assets/app.js").read_text(encoding="utf-8")
        html = (root / "dashboard/index.html").read_text(encoding="utf-8")
        self.assertIn('if(STATIC) return;\n  try { const r = await fetchFresh("/api/trackrecord-occ")', js)
        self.assertIn('id="trkOcc" data-help="track_occ" hidden', html)
        self.assertLess(html.index('id="trkSmile"'), html.index('id="trkOcc"'))
        self.assertIn("trackView:[259,578,635,297,272,1661,300,300,370,365,365,320]", js)
        self.assertIn("renderTrackSmile(); renderTrackOcc();", js)
        self.assertIn("track_occ: {title:", js)


if __name__ == "__main__":
    unittest.main()
