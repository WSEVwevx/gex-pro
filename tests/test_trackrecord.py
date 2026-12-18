"""Track record: grading rules, statistics, the vol-index backtest, the freeze/grade schedule, pre-open levels."""
import json
import math
import os
import tempfile
import unittest
from unittest import mock
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from trackrecord import backtest, prices
from trackrecord.component import TrackRecordComponent
from trackrecord.score import grade, make_plan, summarize, wilson

NY = ZoneInfo("America/New_York")


def plan(**kw):
    base = {"market": "NQ", "underlying": "NDX", "asof": "2026-10-21T20:15:00+00:00", "ref": 100.0, "em": 10.0,
            "regime": "POSITIVE", "zg": 95.0, "cw": 108.0, "pw": 92.0, "ag": 101.0,
            "bias": {"bias": "Bullish", "confidence": "Low", "day_type": "Range / pin", "side": "positive", "target": 104.0}}
    base.update(kw)
    return make_plan(base, "2026-10-22", "2026-10-22T14:00:00+00:00")


def bar(o, h, l, c):
    return {"open": o, "high": h, "low": l, "close": c, "source": "test"}


class TestGrade(unittest.TestCase):
    def test_quiet_up_day(self):
        g = grade(plan(), bar(100, 107.6, 99, 103))
        self.assertTrue(g["em_close"] and g["em_range"])
        self.assertFalse(g["em_up_break"] or g["em_down_break"])
        self.assertAlmostEqual(g["range_em"], 0.86)
        self.assertTrue(g["cw"]["touched"] and g["cw"]["held"])        # 107.6 is within 0.5 (5% of em) of 108
        self.assertFalse(g["pw"]["touched"])
        self.assertTrue(g["bias_hit"])
        self.assertTrue(g["target_beat"])                              # |103-104| < |103-100|
        self.assertFalse(g["magnet"])                                  # opened 1 from 101, closed 2 away
        self.assertEqual(g["zg"], {"open_side": "above", "crossed": False})

    def test_breakdown_day(self):
        g = grade(plan(), bar(99, 100, 88, 89))
        self.assertFalse(g["em_close"] or g["em_range"])
        self.assertTrue(g["em_down_break"])
        self.assertTrue(g["pw"]["touched"] and g["pw"]["closed_beyond"] and not g["pw"]["held"])
        self.assertTrue(g["zg"]["crossed"])
        self.assertFalse(g["bias_hit"])

    def test_levels_already_behind_price_and_neutral_are_not_graded(self):
        g = grade(plan(cw=99.0, pw=None, bias={"bias": "Neutral", "target": 100.0}, regime="NEGATIVE"), bar(100, 101, 99, 100.5))
        self.assertIsNone(g["cw"])
        self.assertIsNone(g["pw"])
        self.assertIsNone(g["bias_hit"])
        self.assertIsNone(g["target_beat"])                            # target equal to ref says nothing
        self.assertIsNone(g["magnet"])                                 # only graded in positive gamma

    def test_unusable_plan(self):
        self.assertIsNone(make_plan({"market": "NQ", "ref": 100, "em": None}, "2026-10-22", "x"))


class TestStats(unittest.TestCase):
    def test_wilson(self):
        lo, hi = wilson(7, 10)
        self.assertAlmostEqual(lo, 0.3968, places=3)                   # textbook values for 7/10
        self.assertAlmostEqual(hi, 0.8922, places=3)
        self.assertIsNone(wilson(0, 0))

    def test_summary(self):
        rows = [{"plan": plan(), "outcome": grade(plan(), bar(100, 107.6, 99, 103))},
                {"plan": plan(regime="NEGATIVE"), "outcome": grade(plan(regime="NEGATIVE"), bar(99, 100, 88, 89))},
                {"plan": plan(), "outcome": None}]
        s = summarize(rows)
        self.assertEqual(s["sessions"], 2)
        self.assertTrue(s["early"])
        self.assertEqual((s["em_close"]["k"], s["em_close"]["n"]), (1, 2))
        self.assertEqual(s["range_em"]["positive"]["mean"], 0.86)
        self.assertEqual(s["range_em"]["negative"]["mean"], 1.2)
        self.assertEqual((s["walls_held"]["k"], s["walls_held"]["n"]), (1, 2))
        self.assertEqual((s["bias"]["k"], s["bias"]["n"], s["bias"]["baseline"]), (1, 2, 0.5))


class TestBacktest(unittest.TestCase):
    def test_band_convention_and_counts(self):
        bars, vol = {}, {}
        d, c = date(2024, 1, 1), 100.0
        for i in range(60):
            d += timedelta(days=1 if d.weekday() < 4 else 3)
            bars[d.isoformat()] = {"open": c, "high": c + 2, "low": c - 2, "close": c + (1 if i % 2 else -1)}
            vol[d.isoformat()] = 36.5
            c = bars[d.isoformat()]["close"]
        r = backtest.run("SPX", "VIX", bars, vol)
        rows = backtest.days(bars, vol)
        first = rows[0]
        prev = sorted(bars)[0]
        gap = (date.fromisoformat(first["date"]) - date.fromisoformat(prev)).days
        self.assertAlmostEqual(first["em"], bars[prev]["close"] * 0.365 * math.sqrt(gap / 365))   # IV x sqrt(days/365)
        self.assertEqual(r["overall"]["n"], 59)
        self.assertEqual(sum(r["hist"]["counts"]), 59)
        self.assertAlmostEqual(sum(r["hist"]["normal"]), 59, places=0)
        self.assertEqual(r["overall"]["close_in"]["rate"], 1.0)        # +/-1 moves against a ~1.9-point band
        self.assertEqual(r["after_gap"]["weekend_or_holiday"]["n"] + r["after_gap"]["one_day"]["n"], 59)

    def test_plain_levels_use_the_walls_test(self):
        # the same rule as score._wall: touched within 5% of em, held when the close stays on the near side
        rows = [{"high_em": 0.97, "low_em": -0.2, "move_em": 0.5},     # reaches 0.95: touches 1.0 above, closes under it
                {"high_em": 1.4, "low_em": -0.1, "move_em": 1.2},      # touches 1.0 and closes beyond it
                {"high_em": 1.0, "low_em": -1.0, "move_em": 1.0},      # a close exactly on the level has not gone beyond it
                {"high_em": 0.9, "low_em": -0.1, "move_em": 0.2}]      # never gets within 5% of 1.0
        t = backtest.level_table(rows)
        one = next(x for x in t["above"] if x["d"] == 1.0)
        self.assertEqual((one["touched"], one["held"]), (3, 2))
        low = next(x for x in t["below"] if x["d"] == 1.0)
        self.assertEqual((low["touched"], low["held"]), (1, 1))

    def test_wall_baseline_matches_each_touched_wall(self):
        tab = {"above": [{"d": 0.5, "touched": 10, "held": 4}, {"d": 1.0, "touched": 10, "held": 2}],
               "below": [{"d": 0.5, "touched": 10, "held": 6}, {"d": 1.0, "touched": 0, "held": 0}]}
        mk = {"NQ": {"levels": tab, "overall": {"n": 100}}}
        ss = [{"market": "NQ", "outcome": {"cw": {"touched": True, "dist_em": 0.9}, "pw": {"touched": True, "dist_em": 0.4}}},
              {"market": "NQ", "outcome": {"cw": {"touched": False, "dist_em": 0.5}, "pw": {"touched": True, "dist_em": 0.95}}},   # no history at that level
              {"market": "ES", "outcome": {"cw": {"touched": True, "dist_em": 0.5}}}]                                                # no table for ES
        self.assertEqual(backtest.wall_baseline(ss, mk), {"rate": 0.4, "walls": 2, "days": 100})         # (0.2 + 0.6) / 2
        self.assertIsNone(backtest.wall_baseline([], mk))

    def test_parsers(self):
        raw = json.dumps({"chart": {"result": [{"meta": {"exchangeTimezoneName": "America/New_York"},
                                                "timestamp": [1792589400, 1792675800],          # 21 and 22 Oct 2026, 09:30 ET
                                                "indicators": {"quote": [{"open": [17.25, 0], "high": [17.58, 70.9],
                                                                          "low": [16.51, 68.6], "close": [16.68, 70.2]}]}}]}}).encode()
        self.assertEqual(list(prices.parse_yahoo_daily(raw, "Yahoo")), ["2026-10-21"])     # no-open rows dropped
        self.assertEqual(prices.parse_yahoo_daily(raw, "Yahoo")["2026-10-21"]["close"], 16.68)
        self.assertEqual(prices.DAILY, {"SPX": "^GSPC", "NDX": "^NDX"})
        self.assertFalse(hasattr(prices, "intraday"))                                     # no same-evening intraday bars


class FakeSource:
    VOL_INDEX = prices.VOL_INDEX

    def __init__(self):
        self.daily_bars = {}

    def daily(self, underlying, since=None):
        return self.daily_bars

    def vol_index(self, underlying):
        return {}


class TestSchedule(unittest.TestCase):
    def make(self, tmp, now, levels):
        self.now = now
        self.src = FakeSource()
        return TrackRecordComponent(pre_open=lambda d: levels(d), is_trading_day=lambda d: d.weekday() < 5,
                                    session_close=lambda d: datetime.combine(d, datetime.min.time().replace(hour=16), NY),
                                    store_dir=Path(tmp), clock=lambda: self.now, source=self.src)

    def test_a_missed_day_says_why(self):
        # defect 17: the reason names what the app knows, when it started (as on this PC: CI sets GITHUB_ACTIONS)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict("os.environ", {}, clear=False):
            os.environ.pop("GITHUB_ACTIONS", None)
            c = self.make(tmp, datetime(2026, 10, 20, 10, 5, tzinfo=NY), lambda d: {"NQ": {"market": "NQ", "underlying": "NDX",
                          "ref": 100.0, "em": 10.0, "regime": "POSITIVE"}} if d == date(2026, 10, 20) else {"NQ": None})
            self.assertEqual(c.tick(), ["2026-10-20_NQ frozen"])
            self.now = datetime(2026, 10, 21, 10, 5, tzinfo=NY)                   # the same app, up since before the open
            self.assertEqual(c.tick(), ["2026-10-21_NQ missed"])
            self.now = datetime(2026, 10, 23, 11, 0, tzinfo=NY)                   # a new app start, after the open
            c2 = self.make(tmp, self.now, lambda d: {"NQ": None})
            c2.tick()
            why = {s["session"]: s.get("why", "") for s in c2.sessions() if s["status"] == "missed"}
            self.assertIn("the app was running but had no usable calculation", why["2026-10-21"])
            self.assertIn("not running that day (it started 23 Oct 11:00 AM ET)", why["2026-10-22"])
            self.assertIn("the app started at 11:00 AM ET, after the open", why["2026-10-23"])
        # the hosted build starts fresh every few minutes: its start time is no reason, so it says nothing more
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict("os.environ", {"GITHUB_ACTIONS": "true"}):
            c = self.make(tmp, datetime(2026, 10, 23, 11, 0, tzinfo=NY), lambda d: {"NQ": None})
            self.assertEqual(c._missed_why(date(2026, 10, 23)), "no GEX PRO calculation from before this session's open was saved")

    def test_a_frozen_day_is_not_read_again(self):
        # 8 Dec 2026: every page load re-read every pre-open snapshot of 11 days (2.3 s); a day with its plans on disk
        # has nothing left to freeze, so its pre-open read is skipped; a day still short of a plan keeps being read
        inp = {"market": "NQ", "underlying": "NDX", "ref": 100.0, "em": 10.0, "regime": "POSITIVE"}
        asked = []
        def levels(d):
            asked.append(d)
            return {"NQ": dict(inp), "ES": dict(inp, market="ES") if d == date(2026, 10, 22) else None}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict("os.environ", {"GITHUB_ACTIONS": "true"}):
            c = self.make(tmp, datetime(2026, 10, 22, 10, 5, tzinfo=NY), levels)
            c.tick()
            self.assertIn(date(2026, 10, 22), asked)
            asked.clear()
            c.tick()
            self.assertNotIn(date(2026, 10, 22), asked)          # both markets frozen: not read again
            self.assertIn(date(2026, 10, 21), asked)              # ES had nothing that day and no "missed" yet: still read

    def test_freeze_once_then_grade(self):
        inp = {"market": "NQ", "underlying": "NDX", "ref": 100.0, "em": 10.0, "regime": "POSITIVE", "cw": 108.0}
        with tempfile.TemporaryDirectory() as tmp:
            c = self.make(tmp, datetime(2026, 10, 22, 9, 50, tzinfo=NY), lambda d: {"NQ": dict(inp)} if d == date(2026, 10, 22) else {"NQ": None})
            self.assertEqual(c.tick(), [])                             # before 10:00 ET nothing is frozen
            self.now = datetime(2026, 10, 22, 10, 5, tzinfo=NY)
            self.assertEqual(c.tick(), ["2026-10-22_NQ frozen"])
            inp["ref"] = 999.0                                         # later data never changes a frozen plan
            self.assertEqual(c.tick(), [])
            self.now = datetime(2026, 10, 22, 16, 59, tzinfo=NY)
            self.src.daily_bars = {"2026-10-22": {"date": "2026-10-22", "open": 100, "high": 104, "low": 98, "close": 103, "source": "d"}}
            self.assertEqual(c.tick(), [])                             # the same evening: the bar settles for an hour
            self.now = datetime(2026, 10, 22, 17, 0, tzinfo=NY)
            self.assertEqual(c.tick(), ["2026-10-22_NQ graded"])
            s = c.sessions()[0]
            self.assertEqual((s["plan"]["ref"], s["outcome"]["close"], s["outcome"]["em_close"]), (100.0, 103.0, True))
            # the next day the app saw nothing before the open: recorded as missed, not skipped
            self.now = datetime(2026, 10, 23, 11, 0, tzinfo=NY)
            self.assertEqual(c.tick(), ["2026-10-23_NQ missed"])
            p = c.payload()
            self.assertEqual(p["started"], "2026-10-22")
            self.assertEqual(p["stats"]["NQ"]["sessions"], 1)
            self.assertEqual([x["status"] for x in p["sessions"]], ["missed", "graded"])
            # Data health says why nothing is graded after the 22nd (no plan), rather than "working" with no word
            row = c.sources()[0]
            self.assertEqual(row["detail"], "nothing to grade since 2026-10-22: 1 session(s) after it have no plan (2026-10-23 to 2026-10-23)")
            self.assertIsNone(row["error"])
            self.assertEqual(row["note"], row["detail"])                 # amber on Data health, never green

    def test_open_paste_saved_once(self):
        inp = {"market": "NQ", "underlying": "NDX", "ref": 100.0, "em": 10.0, "paste": "GEX1;mkt=NQ;bt=20261022;END"}
        with tempfile.TemporaryDirectory() as tmp:
            c = self.make(tmp, datetime(2026, 10, 22, 10, 5, tzinfo=NY), lambda d: {"NQ": dict(inp)} if d == date(2026, 10, 22) else {"NQ": None})
            self.assertIn("2026-10-22_NQ paste", c.tick())
            inp["paste"] = "GEX1;mkt=NQ;changed;END"                  # a later rebuild never replaces the saved paste
            c.tick()
            self.assertEqual(c.pastes(), [{"session": "2026-10-22", "market": "NQ", "paste": "GEX1;mkt=NQ;bt=20261022;END"}])
            self.assertIn("/api/pastes", c.routes())
            # the local app copies in the public site's pastes it does not have
            pub = {"pastes": [{"session": "2026-10-21", "market": "ES", "paste": "GEX1;mkt=ES;bt=20261021;END"},
                              {"session": "2026-10-21", "market": "../x", "paste": "GEX1;END"}]}
            fetch = lambda u: json.dumps(pub if u.endswith("pastes.json") else {"sessions": []}).encode()
            self.assertEqual(c.mirror(url="https://x/trackrecord.json", fetch=fetch), ["2026-10-21_ES paste"])
            self.assertEqual([x["session"] + x["market"] for x in c.pastes()], ["2026-10-22NQ", "2026-10-21ES"])

    def test_a_paste_cut_off_by_a_crash_is_written_again(self):
        # 2026-11-17 audit: the 9:30 paste was written in place and only ever written if missing, so a write cut
        # off by a crash left a damaged paste in the public record for good
        from unittest import mock
        inp = {"market": "NQ", "underlying": "NDX", "ref": 100.0, "em": 10.0, "paste": "GEX1;mkt=NQ;bt=20261022;END"}
        real = Path.write_text

        def crash(self, text, *a, **k):
            real(self, text[: len(text) // 2], *a, **k)
            raise OSError("power cut")
        with tempfile.TemporaryDirectory() as tmp:
            c = self.make(tmp, datetime(2026, 10, 22, 10, 5, tzinfo=NY), lambda d: {"NQ": dict(inp)} if d == date(2026, 10, 22) else {"NQ": None})
            with mock.patch.object(Path, "write_text", crash), self.assertRaises(OSError):
                c.tick()
            c.tick()
            self.assertEqual([x["paste"] for x in c.pastes()], ["GEX1;mkt=NQ;bt=20261022;END"])

    def test_a_pre_fix_close_is_shown_on_the_official_close_and_the_file_is_untouched(self):
        # 2026-11-17 audit: closes graded on the 15:59 bar missed the closing print; graded files are never rewritten,
        # so the session is regraded on the official close the record holds (the next plan's pre-open reference)
        plan = lambda day, ref, asof: {"underlying": "NDX", "ref": ref, "em": 300.0, "cw": 27500.0, "pw": 27000.0, "regime": "NEGATIVE",
                                      "bias": "Neutral", "asof": asof, "frozen_at": asof}
        bar = {"open": 27229.95, "high": 27258.84, "low": 26580.86, "close": 26946.73, "source": "Cboe 1-minute"}
        with tempfile.TemporaryDirectory() as tmp:
            c = self.make(tmp, datetime(2026, 11, 18, 11, 0, tzinfo=NY), lambda d: {})
            p17 = plan("2026-11-17", 27197.15, "2026-11-17T14:28:00+00:00")
            c._write(c._path(date(2026, 11, 17), "NQ"), {"session": "2026-11-17", "market": "NQ", "status": "graded", "plan": p17,
                                                         "outcome": grade(p17, bar), "graded_at": "2026-11-17T21:22:50+00:00"})
            raw = c._path(date(2026, 11, 17), "NQ").read_bytes()
            s = [x for x in c.sessions() if x["session"] == "2026-11-17"][0]
            self.assertNotIn("correction", s)                                    # no next plan yet: as recorded
            self.assertFalse(s["outcome"]["pw"]["held"])
            c._write(c._path(date(2026, 11, 18), "NQ"), {"session": "2026-11-18", "market": "NQ", "status": "pending",
                                                         "plan": plan("2026-11-18", 27001.79, "2026-11-18T14:28:00+00:00"), "outcome": None})
            s = [x for x in c.sessions() if x["session"] == "2026-11-17"][0]
            self.assertEqual((s["outcome"]["close"], s["correction"]["recorded"], s["correction"]["official"]), (27001.79, 26946.73, 27001.79))
            self.assertTrue(s["outcome"]["pw"]["held"])                          # the grade the official close gives
            self.assertEqual(s["correction"]["original"]["close"], 26946.73)
            self.assertEqual(c._path(date(2026, 11, 17), "NQ").read_bytes(), raw)    # the graded file itself never changes
            self.assertIn("corrected from 26946.73", (Path(tmp) / "history.csv").read_text(encoding="utf-8") if c.write_history() else "")
            # a fresh copy of the public record takes the original outcome, never the corrected one
            with tempfile.TemporaryDirectory() as tmp2:
                c2 = self.make(tmp2, datetime(2026, 11, 18, 11, 0, tzinfo=NY), lambda d: {})
                c2.mirror("x", fetch=lambda u: json.dumps({"sessions": c.sessions()} if u == "x" else {"pastes": []}).encode())
                self.assertEqual(c2._read(c2._path(date(2026, 11, 17), "NQ"))["outcome"]["close"], 26946.73)
                self.assertNotIn("correction", c2._read(c2._path(date(2026, 11, 17), "NQ")))

    def test_partial_daily_bar_is_never_used(self):
        inp = {"market": "ES", "underlying": "SPX", "ref": 100.0, "em": 10.0}
        with tempfile.TemporaryDirectory() as tmp:
            c = self.make(tmp, datetime(2026, 10, 22, 15, 55, tzinfo=NY), lambda d: {"ES": dict(inp)} if d == date(2026, 10, 22) else {})
            c.tick()
            self.src.daily_bars = {"2026-10-22": {"open": 100, "high": 101, "low": 99, "close": 100.5, "source": "partial"}}
            c._daily_bars("SPX", self.now)                             # cached before the close
            self.now = datetime(2026, 10, 22, 17, 0, tzinfo=NY)               # the same evening: an hour after the close
            self.src.daily_bars = {"2026-10-22": {"open": 100, "high": 103, "low": 95, "close": 96, "source": "final"}}
            c.tick()
            s = [x for x in c.sessions() if x["session"] == "2026-10-22"][0]
            self.assertEqual(s["outcome"]["source"], "final")

    def test_daily_bar_later_and_give_up(self):
        inp = {"market": "ES", "underlying": "SPX", "ref": 100.0, "em": 10.0}
        with tempfile.TemporaryDirectory() as tmp:
            c = self.make(tmp, datetime(2026, 10, 22, 10, 30, tzinfo=NY), lambda d: {"ES": dict(inp)} if d == date(2026, 10, 22) else {})
            c.tick()
            self.now = datetime(2026, 10, 23, 8, 0, tzinfo=NY)
            self.src.daily_bars = {"2026-10-22": {"open": 100, "high": 101, "low": 95, "close": 96, "source": "d"}}
            c._daily.clear()
            self.assertEqual(c.tick(), ["2026-10-22_ES graded"])
        with tempfile.TemporaryDirectory() as tmp:
            c = self.make(tmp, datetime(2026, 10, 22, 10, 30, tzinfo=NY), lambda d: {"ES": dict(inp)} if d == date(2026, 10, 22) else {})
            c.tick()
            self.now = datetime(2026, 10, 30, 17, 0, tzinfo=NY)
            self.assertIn("2026-10-22_ES no_prices", c.tick())


    def test_hosted_build_writes_the_page_data(self):
        import os
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            c = self.make(tmp, datetime(2026, 10, 22, 10, 30, tzinfo=NY), lambda d: {"ES": {"market": "ES", "underlying": "SPX", "ref": 100.0, "em": 10.0}})
            with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "me/repo"}):
                os.environ.pop("GEXPRO_TRACK_DIR", None)
                c.build_static(Path(tmp) / "data", Path(tmp) / "state")
            p = json.loads((Path(tmp) / "data" / "trackrecord.json").read_text(encoding="utf-8"))
            self.assertEqual(p["proof_url"], "https://github.com/me/repo/commits/track-record")
            self.assertIn("pending", {s["status"] for s in p["sessions"]})
            self.assertTrue((Path(tmp) / "state" / "trackrecord" / "sessions").is_dir())
            self.assertIn("ALL", p["stats"])


    def test_history_csv_and_public_mirror(self):
        import csv
        inp = {"market": "NQ", "underlying": "NDX", "ref": 100.0, "em": 10.0, "regime": "POSITIVE", "cw": 108.0}
        with tempfile.TemporaryDirectory() as tmp:
            c = self.make(tmp, datetime(2026, 10, 22, 17, 5, tzinfo=NY), lambda d: {"NQ": dict(inp)} if d == date(2026, 10, 22) else {"NQ": None})
            self.src.daily_bars = {"2026-10-22": {"date": "2026-10-22", "open": 100, "high": 104, "low": 98, "close": 103, "source": "d"}}
            c.tick()
            rows = list(csv.DictReader((Path(tmp) / "history.csv").read_text(encoding="utf-8").splitlines()))
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["session"], rows[0]["status"], rows[0]["close"], rows[0]["close_in_band"], rows[0]["call_wall_result"]),
                             ("2026-10-22", "graded", "103.0", "yes", "not reached"))
            # the public record has the same day graded differently plus a day this PC never saw
            remote = {"sessions": [
                {"session": "2026-10-22", "market": "NQ", "status": "graded", "plan": {"ref": 1.0}, "outcome": {"close": 1.0}},
                {"session": "2026-10-21", "market": "NQ", "status": "graded", "plan": dict(inp, session="2026-10-21"), "outcome": {"close": 99.0}},
                {"session": "2026-10-20", "market": "NQ", "status": "missed", "plan": None, "outcome": None}]}
            got = c.mirror("https://example.test/tr.json", fetch=lambda u: json.dumps(remote).encode())
            self.assertEqual(got, ["2026-10-21_NQ graded", "2026-10-20_NQ missed"])
            self.assertEqual(c._read(c._path(date(2026, 10, 22), "NQ"))["outcome"]["close"], 103.0)   # own grade kept
            self.assertEqual(c.mirror("x", fetch=lambda u: json.dumps(remote).encode()), [])          # nothing new the second time
            self.assertEqual(len(list(csv.DictReader((Path(tmp) / "history.csv").read_text(encoding="utf-8").splitlines()))), 3)
            self.assertEqual(c.mirror("x", fetch=lambda u: (_ for _ in ()).throw(OSError("offline"))), [])   # offline: no harm


class TestStopped(unittest.TestCase):
    """The main record's end is named with its cause (owner, STOP 1, 14 Dec 2026), only while nothing later is graded."""
    STOP = {"after": "2026-11-20", "why": "Cboe blocked the free chain on 19 Nov 2026 (docs/JOURNAL.md)"}

    def comp(self, tmp, stopped=STOP):
        return TrackRecordComponent(pre_open=lambda d: {}, is_trading_day=lambda d: d.weekday() < 5,
                                    session_close=lambda d: datetime.combine(d, datetime.min.time().replace(hour=16), NY),
                                    store_dir=Path(tmp), source=FakeSource(), stopped=stopped)

    def test_named_with_its_newest_graded_session_until_a_later_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self.comp(tmp)
            g = [{"session": "2026-11-19"}, {"session": "2026-11-20"}]
            self.assertEqual(c._stopped(g), {"why": self.STOP["why"], "through": "2026-11-20"})
            self.assertEqual(c._stopped([]), {"why": self.STOP["why"], "through": None})
            self.assertIsNone(c._stopped(g + [{"session": "2026-11-23"}]))      # it grows again: no label
            self.assertIsNone(self.comp(tmp, stopped=None)._stopped(g))         # the other records have none

class TestPreOpen(unittest.TestCase):
    def test_last_snapshot_before_the_open(self):
        from gexpro.context import pre_open
        from gexsys.component import GexComponent
        from gexsys.service import MarketWorker
        from tests.test_integration import synth_cfg
        with tempfile.TemporaryDirectory() as tmp:
            w = MarketWorker(synth_cfg(tmp))
            w.step()
            s = w.result["summary"]
            o = datetime(2026, 10, 22, 9, 30, tzinfo=NY)
            for t, ref in ((o - timedelta(hours=40), 1.0), (o - timedelta(hours=2), 2.0), (o - timedelta(minutes=1), 3.0), (o + timedelta(minutes=5), 4.0)):
                w.store.save(w.key, dict(s, asof=t.astimezone(timezone.utc).isoformat(), ref_price=ref))
            no_em = dict(s, extras=dict(s["extras"], expected_move=None))                 # unusable: skipped, not chosen
            w.store.save(w.key, dict(no_em, asof=(o - timedelta(seconds=30)).astimezone(timezone.utc).isoformat(), ref_price=9.0))
            got = pre_open(GexComponent.from_workers({w.key: w}), date(2026, 10, 22))["NQ"]
            self.assertEqual(got["ref"], 3.0)                          # the last one before 09:30, never after
            self.assertEqual(got["underlying"], s["underlying"])
            self.assertIsNotNone(got["em"])
            self.assertIsNotNone(got["bias"])
            self.assertIsNone(pre_open(GexComponent.from_workers({w.key: w}), date(2026, 10, 27))["NQ"])


if __name__ == "__main__":
    unittest.main()
