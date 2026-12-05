"""The Backtesting tab's file (gexpro/studies.py): sample-needed estimates, the verdict, and the cache that recomputes
only when its key changes and keeps the last good result, flagged, when a run fails."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from gexpro import rules as R
from gexpro import studies as ST

D_RULES = R.definition()[0]


def lab_row(t, touches, small=True, **c):
    cell = {"sessions": 21, "touches": touches, **({"small": True} if small else {}), **c}
    return {"market": "NQ", "type": t, "all": cell, "no_roll_weeks": {"touches": touches}}


def split(name, **groups):
    return {"split": name, "market": "NQ", "status": "not enough data", "groups": {g: {"sessions": n} for g, n in groups.items()},
            "unavailable": {}}


class TestNeeds(unittest.TestCase):
    def test_trading_days_skip_weekends_and_holidays(self):
        self.assertEqual(ST.trading_days_after("2026-11-25", 1), "2026-11-27")        # Thanksgiving 11-26
        self.assertEqual(ST.trading_days_after("2026-11-20", 1), "2026-11-23")
        self.assertEqual(ST.trading_days_after("2026-11-20", 0), "2026-11-20")

    def test_needs_count_every_session_of_the_market(self):
        rows = [lab_row("ZG", 4), lab_row("CW", 2), lab_row("C1", 0), dict(lab_row("P2", 3), all={"sessions": 13, "touches": 3})]
        tests = [split("regime", POSITIVE=1, NEGATIVE=17), split("zg_distance", near=5, far=16), split("vol_tercile", low=0, mid=5, high=16)]
        n = ST.needs("NQ", rows, tests, 21, 21 / 21, 1, "2026-11-18", D_RULES)
        self.assertEqual([(x["study"], x["have"], x["need"]) for x in n],
                         [("level_reaction", 13, 87), ("splits", 21, 84), ("rules", 1, 50)])
        # ZG: 20x21/4 = 105, 84 more; P2: 20x13/3 = 87, 74 more (nearest); splits 20x21/5; rules 20 + 30/1
        self.assertIn("P2", n[0]["basis"])
        self.assertIn("distance from zero gamma", n[1]["basis"])
        self.assertEqual(n[0]["est_date"], ST.trading_days_after("2026-11-18", 74))
        self.assertFalse(n[2]["reached"])

    def test_nothing_touched_and_reached(self):
        n = ST.needs("NQ", [lab_row("ZG", 0)], [split("regime", POSITIVE=0, NEGATIVE=3)], 3, None, 0, "2026-11-18", D_RULES)
        self.assertEqual([x["need"] for x in n], [None, None, None])
        self.assertEqual(n[0]["basis"], "no level touched yet")
        r = ST.need_row("splits", 90, 84, "2026-11-18", "x")
        self.assertEqual((r["reached"], r["est_date"]), (True, None))


NOTE = ("only estimates were saved before the open (OCC open interest with modeled vols); this record grades full quoted "
        "option chains only, which the app no longer has: see the OCC and smile records")
HEAD = "session,market,status,data_asof,em,note\n"


def history(*rows):
    return (HEAD + "".join(f"{d},{m},{st},,,\"{n}\"\n" for d, m, st, n in rows)).encode()


def utc(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)


class TestPaused(unittest.TestCase):
    """A study whose track record stopped growing gets "paused since", never a date it cannot reach (edge.md 0a)."""
    STOPPED = {"graded_through": "2026-11-20", "reason": "only estimates were saved"}

    def test_closed_sessions_follow_marketcal(self):
        # after 20 Nov: 23, 24, 25, 27 Nov (26 Nov Thanksgiving), 30 Nov, 1-4 Dec = 9 closes by 4 Dec 23:49 ET
        self.assertEqual(ST.closed_since("2026-11-20", utc(2026, 12, 5, 4, 49)), 9)
        self.assertEqual(ST.closed_since("2026-11-20", utc(2026, 12, 4, 20, 59)), 8)    # 15:59 ET: 4 Dec not closed
        self.assertEqual(ST.closed_since("2026-11-20", utc(2026, 12, 4, 21, 0)), 9)     # 16:00 ET close
        self.assertEqual(ST.closed_since("2026-11-26", utc(2026, 11, 27, 18, 0)), 1)    # 27 Nov closed 13:00 ET
        self.assertEqual(ST.closed_since("2026-11-26", utc(2026, 11, 27, 17, 59)), 0)
        self.assertEqual(ST.closed_since("2026-12-04", utc(2026, 12, 4, 23, 0)), 0)

    def test_a_stopped_series_has_no_date(self):
        r = ST.need_row("splits", 23, 77, "2026-11-20", "x", utc(2026, 12, 5, 4, 49), self.STOPPED)
        self.assertEqual((r["est_date"], r["paused_since"], r["paused_reason"], r["reached"]),
                         (None, "2026-11-20", "only estimates were saved", False))
        self.assertEqual(r["series"], "main track record")
        n = ST.needs("NQ", [lab_row("ZG", 0)], [split("regime", POSITIVE=0, NEGATIVE=3)], 3, None, 0, "2026-11-20", D_RULES,
                     utc(2026, 12, 5, 4, 49), self.STOPPED)
        self.assertEqual([(x["need"], x["paused_since"]) for x in n], [(None, "2026-11-20")] * 3)   # even with no estimate
        self.assertTrue(all("est_date" not in x or x["est_date"] is None for x in n))

    def test_a_growing_series_has_a_date(self):
        g = {"graded_through": "2026-12-03", "reason": None}
        r = ST.need_row("splits", 23, 77, "2026-12-03", "x", utc(2026, 12, 5, 4, 49), g)
        self.assertEqual(r["est_date"], ST.trading_days_after("2026-12-03", 54))
        self.assertNotIn("paused_since", r)
        self.assertNotIn("paused_since", ST.need_row("splits", 23, 77, "2026-11-20", "x"))     # no build time: as before

    def test_five_closes_is_not_yet_paused(self):
        g = {"graded_through": "2026-11-20", "reason": "r"}
        self.assertNotIn("paused_since", ST.need_row("splits", 1, 9, "2026-11-20", "x", utc(2026, 11, 30, 21, 30), g))  # 5
        self.assertIn("paused_since", ST.need_row("splits", 1, 9, "2026-11-20", "x", utc(2026, 12, 1, 21, 0), g))       # 6

    def test_a_holiday_week_does_not_trip_it_early(self):
        g = {"graded_through": "2026-11-19", "reason": "r"}
        # 30 Nov 09:00 ET: closes 20, 23, 24, 25, 27 Nov = 5 (six weekdays, one of them Thanksgiving)
        self.assertNotIn("paused_since", ST.need_row("splits", 1, 9, "2026-11-19", "x", utc(2026, 11, 30, 14, 0), g))

    def test_reached_stays_reached(self):
        r = ST.need_row("splits", 90, 84, "2026-11-20", "x", utc(2026, 12, 5, 4, 49), self.STOPPED)
        self.assertTrue(r["reached"])

    def test_the_reason_is_the_newest_note_without_other_records(self):
        h = history(("2026-11-20", "NQ", "graded", ""), ("2026-11-19", "NQ", "graded", ""),
                    ("2026-11-23", "NQ", "missed", "no GEX PRO calculation from before this session's open was saved"),
                    ("2026-12-04", "NQ", "missed", NOTE), ("2026-12-03", "NQ", "missed", "older"),
                    ("2026-11-20", "ES", "graded", ""), ("2026-11-24", "ES", "missed", "es note"))
        st = ST.series_state(h)
        self.assertEqual(st["NQ"], {"graded_through": "2026-11-20", "reason": (
            "only estimates were saved before the open (OCC open interest with modeled vols); this record grades full "
            "quoted option chains only, which the app no longer has")})
        self.assertEqual(st["ES"], {"graded_through": "2026-11-20", "reason": "es note"})
        self.assertEqual(ST.series_state(None), {})
        self.assertEqual(ST.short_note("x; see the smile record"), "x")
        self.assertEqual(ST.short_note("the PC was off."), "the PC was off")          # the page adds its own full stop
        older = ST.series_state(history(("2026-11-10", "NQ", "missed", "old"), ("2026-11-20", "NQ", "graded", ""),
                                        ("2026-11-23", "NQ", "missed", "")))
        self.assertEqual(older["NQ"], {"graded_through": "2026-11-20", "reason": None})   # never a note from before

    def test_the_page_never_names_the_smile_record(self):
        lab, sp, ru, ss = fake_inputs()
        st = ST.series_state(history(("2026-11-18", "NQ", "graded", ""), ("2026-12-04", "NQ", "missed", NOTE)))
        p = ST.payload(lab, sp, ru, ss, {"NQ": 1}, st, utc(2026, 12, 5, 4, 49))
        self.assertEqual(p["computed_at"], "2026-12-05T04:49:00+00:00")          # one build time for the file
        self.assertEqual({n["paused_since"] for n in p["markets"]["NQ"]["needs"]}, {"2026-11-18"})
        self.assertNotIn("smile", json.dumps(p).lower())

    def test_the_rule_row_counts_sessions_it_can_use(self):
        lab, sp, ru, ss = fake_inputs()
        n = ST.payload(lab, sp, ru, ss, {"NQ": 32})["markets"]["NQ"]["needs"]
        self.assertEqual(n[2]["have"], 1)                     # the rule's own sessions, not the 32 days with bars

    def test_the_cache_key_changes_after_a_close(self):
        self.assertEqual(ST.last_close_day(utc(2026, 12, 4, 20, 59)), "2026-12-03")
        self.assertEqual(ST.last_close_day(utc(2026, 12, 4, 21, 0)), "2026-12-04")
        self.assertEqual(ST.last_close_day(utc(2026, 12, 6, 12, 0)), "2026-12-04")       # a weekend: unchanged


def fake_inputs(edge_level=False, survive=False):
    cell = {"sessions": 21, "touches": 25, "reject": 0.6, "baseline": 0.3, "difference": 0.3, "interval": [0.1, 0.5],
            "interval_method": "expanded percentile", "p_value": 0.01} if edge_level else {"sessions": 21, "touches": 4, "small": True}
    row = {"market": "NQ", "type": "ZG", "all": cell, "no_roll_weeks": {"touches": cell["touches"]}}
    lab = {"main": {"definition_sha256": "a" * 64, "seed": 1, "version": 2, "data_through": "2026-11-18",
                    "baseline_per_type": 1000, "bootstrap_reps": 10000, "table": [row]},
           "shift_up": {"table": [row]}, "shift_down": {"table": [row]}}
    test = dict(split("regime", POSITIVE=20, NEGATIVE=20), status="tested", p_value=0.01, survives=survive,
                verdict="difference found" if survive else "no difference found")
    sp = {"definition_sha256": "b" * 64, "version": 1, "registered": 14, "tested": 1, "survivors": ["regime:NQ"] if survive else [],
          "q": 0.1, "permutations": 10000, "tests": [test]}
    ru = {"rule": "fade_first_touch", "version": 1, "definition_sha256": "c" * 64, "tries": 8, "fees_round_turn_usd": 4.0,
          "data_from": "2026-11-16", "data_through": "2026-11-18", "backfilled": ["2026-11-16", "2026-11-17"],
          "markets": {"NQ": {"status": "not enough data", "oos_trades": 0, "sessions": 1}, "ES": {"status": "not enough data", "oos_trades": 0}}}
    sessions = [{"session": f"2026-11-{d:02d}", "market": "NQ", "roll_week": False} for d in (16, 17, 18)]
    return lab, sp, ru, sessions


class TestPayload(unittest.TestCase):
    def test_no_edge_and_counts(self):
        p = ST.payload(*fake_inputs(), {"NQ": 1})
        m = p["markets"]["NQ"]
        self.assertEqual(m["verdict"], {"edge": [], "text": "no proven edge yet (3 sessions)"})
        self.assertEqual(m["counts"], {"level_types": 1, "level_types_20": 0, "splits_registered": 1, "splits_tested": 1,
                                       "oos_trades": 0, "oos_needed": 30})
        self.assertEqual((m["data_from"], m["data_through"], m["archive_sessions"]), ("2026-11-16", "2026-11-18", 1))
        self.assertEqual(m["level_reaction"][0]["shifted"], {"+5": None, "-5": None})
        self.assertEqual(p["markets"]["ES"]["needs"], [])                     # no ES sessions: nothing to estimate
        self.assertEqual(p["definitions"], {"level_reaction": "a" * 64, "splits": "b" * 64, "rules": "c" * 64})
        ru = p["studies"]["rules"]
        self.assertEqual((ru["data_from"], ru["backfilled_from"], ru["backfilled_through"]), ("2026-11-16", "2026-11-16", "2026-11-17"))

    def test_evidence_names_the_study(self):
        m = ST.payload(*fake_inputs(edge_level=True, survive=True), {"NQ": 1})["markets"]["NQ"]
        self.assertEqual(m["verdict"]["edge"], ["level ZG: more rejections than random levels", "split regime: the groups differ"])
        self.assertEqual(m["level_reaction"][0]["shifted"], {"+5": 0.3, "-5": 0.3})


    def test_level_evidence_needs_benjamini_hochberg_and_states_direction(self):
        lab, sp, ru, ss = fake_inputs()
        cells = {"ZG": (0.04, -0.2, [-0.35, -0.05]), "CW": (0.5, 0.05, [-0.1, 0.2]), "PW": (0.6, 0.0, [-0.2, 0.2])}
        rows = [{"market": "NQ", "type": t, "all": {"sessions": 21, "touches": 25, "reject": 0.3, "baseline": 0.4, "difference": d,
                 "interval": iv, "interval_method": "expanded percentile", "p_value": p}, "no_roll_weeks": {"touches": 25}}
                for t, (p, d, iv) in cells.items()]
        for k in ("main", "shift_up", "shift_down"):
            lab[k]["table"] = rows
        self.assertEqual(ST.payload(lab, sp, ru, ss, {})["markets"]["NQ"]["verdict"]["edge"], [])   # 0.04 > 1 x 0.10 / 3
        cells["ZG"] = (0.01, -0.2, [-0.35, -0.05])
        rows[0]["all"]["p_value"] = 0.01
        self.assertEqual(ST.payload(lab, sp, ru, ss, {})["markets"]["NQ"]["verdict"]["edge"],
                         ["level ZG: fewer rejections than random levels"])

    def test_a_failed_vol_download_is_not_a_result(self):
        with mock.patch("trackrecord.prices.vol_index", return_value={}),              mock.patch.object(ST.L, "read_branch", return_value={}), mock.patch.object(ST.L, "load", return_value=[]), mock.patch.object(ST.L, "run", return_value={"levels": []}),              mock.patch.object(ST.L, "baseline", return_value=[]), mock.patch.object(ST.S, "read_archive", return_value=({}, {})):
            with self.assertRaisesRegex(RuntimeError, "VIX / VXN"):
                ST.compute()


class TestCache(unittest.TestCase):
    def test_reuses_recomputes_and_keeps_the_last_good_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = Path(tmp)
            with mock.patch.object(ST, "key", return_value="k1"), mock.patch.object(ST, "compute", return_value={"n": 1}) as c:
                self.assertEqual(ST.current(st), {"n": 1, "key": "k1"})
                self.assertEqual(ST.current(st), {"n": 1, "key": "k1"})
                self.assertEqual(c.call_count, 1)                              # same key: the saved copy
            with mock.patch.object(ST, "key", return_value="k2"), mock.patch.object(ST, "compute", side_effect=OSError("git down")):
                got = ST.current(st)
                self.assertEqual((got["n"], got["key"], got["error"]), (1, "k1", "OSError: git down"))
            self.assertEqual(json.loads((st / "studies.json").read_text())["key"], "k1")   # the failure is not saved
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(ST, "key", side_effect=OSError("no git")):
                self.assertEqual(ST.current(Path(tmp)), {"unavailable": "the studies could not run: OSError: no git"})


class TestHealthRow(unittest.TestCase):
    def test_row_from_the_saved_result(self):
        from datetime import datetime, timezone
        from gexpro.health import status
        now = datetime(2026, 11, 19, 3, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            c = ST.StudiesComponent(Path(tmp))
            self.assertEqual(status(c.sources()[0], now), "waiting")
            (Path(tmp) / "studies.json").write_text(json.dumps({"computed_at": "2026-11-19T02:00:00+00:00"}))
            self.assertEqual(status(c.sources()[0], now), "ok")
            (Path(tmp) / "studies.json").write_text(json.dumps({"computed_at": "2026-11-15T02:00:00+00:00", "error": "OSError: x"}))
            row = c.sources()[0]
            self.assertEqual((status(row, now), row["error"]), ("failing", "OSError: x"))

if __name__ == "__main__":
    unittest.main()
