"""The Tradier record graded in the private repo (owner, STOP 1, 14 Dec 2026: "Grade in the private repo"): at the
grade's slot, an hour after the close, the job reads the day's seal back from its own release and grades the plan
frozen from it on the session's daily bar, with the record's own code. This PC's pull keeps the graded file where it
has none for that session, and never writes over one of its own (one graded file per session)."""
import json
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

from gexpro import cloud_capture as cc
from gexsys import marketcal
from tests.test_cloud_capture import FakeGh, make_capture

UTC = timezone.utc
D = date(2026, 12, 15)                  # a Tuesday


def et(h, mi, s=0):
    return datetime(2026, 12, 15, h, mi, s, tzinfo=marketcal.NY).astimezone(UTC)


def snap(t, market="NQ", ref=25600.0):
    key = f"{market}-TRADIER/{t:%Y%m%d}/{t:%H%M%S_%f}"
    return key, {"asof": t.isoformat(), "status": "OK", "capture": "cloud", "provider": "TRADIER", "chain": "tradier",
                 "underlying": "NDX" if market == "NQ" else "SPX", "regime": "NEGATIVE", "net": -1e9, "ref_price": ref,
                 "zero_gamma": {"price": ref + 100}, "call_wall": {"price": ref + 400}, "put_wall": {"price": ref - 400},
                 "abs_gamma": {"price": ref}, "extras": {"expected_move": {"daily_points": 300.0, "daily_iv": 0.2}}}


class Prices:
    """The session's daily bars, by underlying."""
    def __init__(self, bars):
        self.bars = bars

    def daily(self, underlying, since=None):
        return self.bars.get(underlying, {})


BAR = {"NDX": {D.isoformat(): {"open": 25610.0, "high": 25800.0, "low": 25450.0, "close": 25700.0}}}
BIAS = mock.patch("gexpro.context.bias.compute", return_value={"bias": "Bearish", "confidence": "low"})


class Grade(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.rel = {}

    def tearDown(self):
        self.tmp.cleanup()

    def upload(self, started, *snaps):
        src = self.t / f"src{started:%H%M%S}"
        make_capture(src, dict(snaps))
        tag, tgz, sha = cc.pack(src, self.t / "rel", started)
        self.rel.setdefault(tag, {}).update({tgz.name: tgz, sha.name: sha})

    def grade(self, now, uploaded="2026-12-15T14:21:30Z", bars=BAR):
        with BIAS:
            return cc.grade(self.t / "out", now, gh=FakeGh(self.rel, uploaded=uploaded), source=Prices(bars))

    def graded(self, market="NQ"):
        return json.loads((self.t / "out" / "graded" / "trackrecord-tradier" / f"{D.isoformat()}_{market}.json")
                          .read_text(encoding="utf-8"))

    def test_grades_the_plan_frozen_from_the_seal_as_live(self):
        self.upload(et(9, 20, 5), snap(et(9, 20, 40)))
        self.upload(et(10, 0, 5), snap(et(10, 0, 40), ref=25900.0))          # after the open: never the plan's
        got = self.grade(et(17, 5, 30))
        self.assertEqual(got, {"graded": ["NQ"], "why": None})
        g = self.graded()
        self.assertEqual((g["session"], g["market"], g["status"], g["graded_in"]), (D.isoformat(), "NQ", "graded", "cloud"))
        self.assertEqual(g["plan"]["asof"], et(9, 20, 40).isoformat())
        self.assertEqual(g["plan"]["ref"], 25600.0)
        self.assertEqual(g["plan"]["cloud_seal"]["uploaded_at"], "2026-12-15T14:21:30+00:00")
        self.assertFalse(g["plan"].get("rebuilt"))                            # sealed by 9:20: a live plan
        self.assertIsNone(g["plan"].get("paste"))                            # the PC keeps the paste
        self.assertEqual(g["outcome"]["close"], 25700.0)

    def test_a_seal_uploaded_after_the_live_window_is_graded_rebuilt(self):
        self.upload(et(9, 20, 5), snap(et(9, 20, 40)))
        self.grade(et(17, 5, 30), uploaded="2026-12-15T18:00:00Z")
        self.assertTrue(self.graded()["plan"]["rebuilt"]["late"])

    def test_no_seal_no_bar_or_a_bad_checksum_say_why(self):
        self.assertEqual(self.grade(et(17, 5, 30))["why"], "no capture before the open today: nothing sealed to grade")
        self.upload(et(9, 20, 5), snap(et(9, 20, 40)))
        got = self.grade(et(17, 5, 30), bars={})
        self.assertEqual(got["graded"], [])
        self.assertIn("no final daily bar yet", got["why"])
        sha = next(p for n, p in self.rel["cloud-20261215"].items() if n.endswith(".sha256"))
        sha.write_text("00" * 32 + "  x\n", encoding="utf-8")
        self.assertIn("SHA-256 differs", self.grade(et(17, 5, 30))["why"])


class PullGraded(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cap = cc.CloudCapture(base=self.base, workers=lambda: {}, gh=FakeGh({}))

    def tearDown(self):
        self.tmp.cleanup()

    def file(self):
        return self.base / "trackrecord-tradier" / "sessions" / f"{D.isoformat()}_NQ.json"

    def body(self, close=25700.0):
        return json.dumps({"session": D.isoformat(), "market": "NQ", "status": "graded", "plan": {"ref": 25600.0},
                           "outcome": {"close": close}, "graded_in": "cloud"}).encode("utf-8")

    def test_kept_where_this_pc_has_none_and_never_over_its_own(self):
        self.cap._graded(D.isoformat(), "NQ", self.body())
        self.assertEqual(json.loads(self.file().read_text(encoding="utf-8"))["graded_in"], "cloud")
        self.assertEqual((self.cap.state["graded_in"], self.cap.state["graded_newest"]), (1, f"{D.isoformat()}_NQ"))
        self.file().write_text(json.dumps({"session": D.isoformat(), "market": "NQ", "status": "graded",
                                           "outcome": {"close": 25700.0}}), encoding="utf-8")
        before = self.file().read_bytes()
        self.cap._graded(D.isoformat(), "NQ", self.body(close=25690.0))
        self.assertEqual(self.file().read_bytes(), before)                     # never rewritten
        self.assertEqual(self.cap.state["grade_differs"],
                         {f"{D.isoformat()}_NQ": "this PC's grade and the cloud's differ (this PC's file is kept)"})

    def test_data_health_names_the_cloud_grades_and_a_difference(self):
        self.cap.started = True
        self.cap.state.update(graded_in=1, graded_newest=f"{D.isoformat()}_NQ",
                              grade_differs={f"{D.isoformat()}_ES": "this PC's grade and the cloud's differ (this PC's file is kept)"})
        (row,) = self.cap.sources()
        self.assertIn("1 session graded in the cloud (the newest 2026-12-15 NQ)", row["detail"])
        self.assertIn("2026-12-15 ES: this PC's grade and the cloud's differ (this PC's file is kept)", row["error"])

    def test_skips_and_names_a_file_that_is_not_that_sessions_grade_never_stopping_the_pull(self):
        self.cap._graded("2026-12-16", "NQ", self.body())
        self.cap._graded(D.isoformat(), "NQ", b"not json")
        self.assertFalse(self.file().exists())
        self.assertEqual(set(self.cap.state["grade_differs"]), {"2026-12-16_NQ", f"{D.isoformat()}_NQ"})

    def test_never_over_a_file_the_record_froze_meanwhile(self):
        # the record froze the session from the pulled seal a moment before: its pending file stays, and it grades it
        from trackrecord.component import TrackRecordComponent
        self.assertTrue(TrackRecordComponent._put_new(self.file(), json.dumps({"session": D.isoformat(), "status": "pending"})))
        self.cap._graded(D.isoformat(), "NQ", self.body())
        self.assertEqual(json.loads(self.file().read_text(encoding="utf-8"))["status"], "pending")
        self.assertFalse(TrackRecordComponent._put_new(self.file(), "{}"))         # and never the other way round
        self.assertNotIn("graded_in", self.cap.state)


if __name__ == "__main__":
    unittest.main()
