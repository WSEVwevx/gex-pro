"""The levels ledger (gexpro/ledger.py): a row or a reason for every paste slot, never past the slot, never twice."""
import base64
import gzip
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from gexpro import ledger as L
from gexpro.record_backup import RecordBackup, blob_sha
from gexsys import marketcal, publish

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "stress"))
import lookahead_audit as audit  # noqa: E402

NY = marketcal.NY
D = date(2026, 12, 16)              # a Wednesday after LIVE_FROM, full session, roll week (Dec 18 expiry)


def et(d, hh, mm, ss=0):
    return datetime.combine(d, time(hh, mm, ss), NY)


def summ(t, status="OK", zg=26000.0, factor=1.0005, capture=None, **kw):
    s = {"asof": t.astimezone(timezone.utc).isoformat(), "status": status, "regime": "NEGATIVE", "net": -1e9,
         "zero_gamma": {"price": zg}, "call_wall": {"price": zg + 200}, "put_wall": {"price": zg - 200},
         "max_positive": {"price": zg - 300}, "max_negative": {"price": zg + 50}, "abs_gamma": {"price": zg + 200},
         "ranked": {"call": [{"price": zg + 250}, {"price": zg + 275}], "put": [{"price": zg - 250}], "abs": [{"price": zg}]},
         "concentrations": [{"price": zg + 10, "sign": "+"}],
         "extras": {"nearest": {"expiration": "2026-12-16", "zero_gamma": {"price": zg + 5}, "call_wall": {"price": zg + 100},
                                "put_wall": {"price": zg - 100}, "ranked": {"call": [{"price": zg + 120}]},
                                "ranked_etf": {"put": [{"price": zg - 121.5}]}},
                    "vol_call": {"price": zg + 300}, "oi_put": {"price": zg - 400},
                    "max_pain": [{"expiration": "2026-12-16", "price": zg}, {"expiration": "2026-12-17", "price": zg + 25}],
                    "expected_move": {"anchor": zg, "daily_points": 100.0, "weekly_points": 250.0}},
         "futures_map": {"factor": factor, "offset": 0.0, "method": "ratio"}, "ref_price": zg, "chain": "tradier",
         "provider": "TRADIER", "warnings": ["w"]}
    if capture:
        s["capture"] = capture
    s.update(kw)
    return s


def save(folder: Path, s: dict, name_time: datetime = None) -> Path:
    u = (name_time or datetime.fromisoformat(s["asof"])).astimezone(timezone.utc)
    f = folder / u.strftime("%Y%m%d") / u.strftime("%H%M%S_%f.json")
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(s), encoding="utf-8")
    return f


def publish_file(snapshots: Path, market: str, key: str, slot: datetime, prov: str, calc: datetime):
    ms = int(calc.timestamp() * 1000)
    p = {"slot_et": slot.astimezone(NY).strftime("%Y-%m-%d %H:%M"), "published_at": (slot + timedelta(seconds=40)).isoformat(),
         "payload": f"GEX1;fv=6;prov={prov};mkt={market};ts={ms};zg=26000.00", "provider": "TRADIER"}
    snapshots.mkdir(parents=True, exist_ok=True)
    (snapshots / f"published_{market}-{key}.json").write_text(json.dumps(p), encoding="utf-8")


def epoch(t: datetime) -> float:
    return t.timestamp()


class Slots(unittest.TestCase):
    def test_every_paste_slot_belongs_to_exactly_one_ledger_day(self):
        cfg = publish.PublishConfig()
        seen: dict = {}
        d = date(2026, 10, 1)
        while d <= date(2027, 12, 31):                      # two DST changes a year, every holiday and early close
            for s in slots_of_date(d, cfg):
                seen[s] = seen.get(s, 0)
            d += timedelta(days=1)
        d = date(2026, 10, 2)
        while d <= date(2027, 12, 30):
            for s in L.slots(d):
                lo, hi = marketcal.globex_day(d)
                self.assertTrue(lo <= s < hi)
                self.assertEqual(L.ledger_day(s), d)
                if s in seen:
                    seen[s] += 1
            d += timedelta(days=1)
        inner = {s: n for s, n in seen.items() if date(2026, 10, 3) <= s.date() <= date(2027, 12, 28)}
        self.assertTrue(inner)
        self.assertEqual({n for n in inner.values()}, {1})          # none twice, none missing

    def test_a_regular_day_has_47_slots_from_the_evening_before(self):
        s = L.slots(D)
        self.assertEqual(len(s), 47)                         # 18:00-23:30 (12) + 00:00-16:30 (34) + 9:45
        self.assertEqual(s[0], et(D - timedelta(days=1), 18, 0))
        self.assertEqual(s[-1], et(D, 16, 30))
        self.assertIn(et(D, 9, 45), s)
        self.assertNotIn(et(D, 17, 0), s)                    # the daily halt

    def test_sunday_open_belongs_to_monday(self):
        self.assertEqual(L.slots(date(2026, 12, 14))[0], et(date(2026, 12, 13), 18, 0))
        self.assertEqual(L.ledger_day(et(date(2026, 12, 13), 18, 0)), date(2026, 12, 14))
        self.assertEqual(L.slots(date(2026, 12, 13)), [])    # Sunday is no ledger day

    def test_early_close_stops_at_the_halt(self):
        s = L.slots(date(2026, 11, 27))                      # the day after Thanksgiving: CME halts at 13:15 ET
        self.assertEqual(s[-1], et(date(2026, 11, 27), 13, 0))

    def test_holiday_morning_and_full_closures(self):
        mlk = date(2027, 1, 18)                              # Globex trades until 13:00 ET; the cash market is shut
        self.assertEqual(L.ledger_day(et(mlk, 12, 30)), date(2027, 1, 19))
        self.assertIn(et(mlk, 12, 30), L.slots(date(2027, 1, 19)))
        self.assertNotIn(et(mlk, 13, 30), L.slots(date(2027, 1, 19)))
        self.assertEqual(L.slots(date(2026, 12, 25)), [])    # Christmas
        self.assertEqual(L.slots(date(2026, 12, 28))[0], et(date(2026, 12, 27), 18, 0))

    def test_dst_weeks_keep_wall_clock_slots(self):
        for d in (date(2026, 11, 2), date(2027, 3, 15)):     # the Mondays after the clocks change
            s = L.slots(d)
            self.assertEqual(len(s), 47)
            self.assertTrue(all(x.astimezone(NY).minute in (0, 30, 45) for x in s))
            self.assertEqual(s[0].astimezone(NY).hour, 18)

    def test_age_limit_counts_9_30_as_overnight(self):
        self.assertEqual(L.age_limit(et(D, 9, 30)), timedelta(minutes=35))
        self.assertEqual(L.age_limit(et(D, 10, 0)), timedelta(minutes=6))
        self.assertEqual(L.age_limit(et(D, 10, 0), capture="cloud"), timedelta(minutes=16))
        self.assertEqual(L.age_limit(et(D, 10, 0), "hosted"), timedelta(minutes=15))
        self.assertEqual(L.age_limit(et(D, 18, 0)), timedelta(minutes=65))     # after the daily halt
        self.assertEqual(L.age_limit(et(D, 3, 0)), timedelta(minutes=35))


def slots_of_date(d, cfg):
    lo = datetime.combine(d, time(0), NY)
    return publish.slots_between(lo, lo + timedelta(days=1), cfg)


class Choose(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.f = Path(self.tmp.name) / "NQ-TRADIER"

    def tearDown(self):
        self.tmp.cleanup()

    def test_newest_at_or_before_the_slot(self):
        slot = et(D, 11, 0)
        for dt in (-200, -10, 0, 1, 40):
            save(self.f, summ(slot + timedelta(seconds=dt), zg=26000 + dt))
        f, s, why = L.choose(self.f, slot)
        self.assertEqual(datetime.fromisoformat(s["asof"]), slot)
        self.assertIsNone(why)

    def test_never_past_the_slot_even_when_the_file_name_says_so(self):
        slot = et(D, 11, 0)
        save(self.f, summ(slot + timedelta(seconds=5)), name_time=slot - timedelta(seconds=5))     # named before, timed after
        save(self.f, summ(slot - timedelta(seconds=100), zg=1.0))
        f, s, why = L.choose(self.f, slot)
        self.assertEqual(s["zero_gamma"]["price"], 1.0)

    def test_age_limits(self):
        slot = et(D, 11, 0)
        save(self.f, summ(slot - timedelta(minutes=6, seconds=1)))
        self.assertIsNone(L.choose(self.f, slot)[1])
        save(self.f, summ(slot - timedelta(minutes=5, seconds=59)))
        self.assertIsNotNone(L.choose(self.f, slot)[1])
        slot = et(D, 3, 0)
        save(self.f, summ(slot - timedelta(minutes=35, seconds=1)))
        self.assertIsNone(L.choose(self.f, slot)[1])
        save(self.f, summ(slot - timedelta(minutes=34, seconds=59)))
        self.assertIsNotNone(L.choose(self.f, slot)[1])
        slot = et(D, 9, 30)                                    # the PC passed at 9:00:40: overnight's limit
        save(self.f, summ(et(D, 9, 0, 40)))
        self.assertIsNotNone(L.choose(self.f, slot)[1])

    def test_a_cloud_capture_counts_up_to_16_minutes_in_the_session(self):
        slot = et(D, 11, 0)
        save(self.f, summ(slot - timedelta(minutes=14, seconds=30)))                  # this PC's: too old
        self.assertIsNone(L.choose(self.f, slot)[1])
        save(self.f, summ(slot - timedelta(minutes=14, seconds=20), capture="cloud"))
        self.assertEqual(L.choose(self.f, slot)[1]["capture"], "cloud")

    def test_unavailable_is_passed_over_and_named(self):
        slot = et(D, 11, 0)
        save(self.f, summ(slot - timedelta(seconds=10), status="UNAVAILABLE", warnings=["Tradier refused the key"]))
        self.assertIsNone(L.choose(self.f, slot)[1])
        self.assertIn("unavailable (Tradier refused the key)", L.choose(self.f, slot)[2])
        save(self.f, summ(slot - timedelta(seconds=90)))
        self.assertEqual(L.choose(self.f, slot)[1]["status"], "OK")

    def test_why_names_the_newest_before(self):
        slot = et(D, 11, 0)
        save(self.f, summ(slot - timedelta(minutes=90)))
        why = L.choose(self.f, slot)[2]
        self.assertIn("6 minutes", why)
        self.assertIn("90 min before it", why)
        self.assertIn("nor in the 3 days", L.choose(Path(self.tmp.name) / "none", slot)[2])


class Rows(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.snaps = Path(self.tmp.name) / "snapshots"
        self.f = self.snaps / "NQ-TRADIER"

    def tearDown(self):
        self.tmp.cleanup()

    def test_levels_by_name_in_index_and_futures_points(self):
        save(self.f, summ(et(D, 9, 20), factor=1.001))                                 # the plan's mapping
        save(self.f, summ(et(D, 10, 59, 20), factor=1.002))
        r = L.build_row(self.f, "NQ", "TRADIER", et(D, 11, 0), "pc", et(D, 11, 3))
        names = [x["name"] for x in r["calc"]["levels"]]
        for n in ("zero_gamma", "call_wall", "put_wall", "max_positive", "max_negative", "abs_gamma", "call_1", "call_2",
                  "put_1", "abs_1", "concentration_1", "nearest_zero_gamma", "nearest_call_1", "nearest_etf_put_1",
                  "vol_call", "oi_put", "max_pain", "em_anchor", "em_daily_high", "em_daily_low", "em_weekly_high"):
            self.assertIn(n, names)
        self.assertEqual(names.count("max_pain"), 2)
        zg = next(x for x in r["calc"]["levels"] if x["name"] == "zero_gamma")
        self.assertEqual(zg["index"], 26000.0)
        self.assertEqual(zg["fut"], round(26000.0 * 1.001, 2))                        # the frozen mapping, not 1.002
        self.assertEqual(r["map"]["kind"], "frozen with the plan before 9:30 AM ET")
        self.assertEqual(r["calc_map"]["factor"], 1.002)
        self.assertEqual(next(x for x in r["calc"]["levels"] if x["name"] == "em_daily_high")["index"], 26100.0)
        self.assertEqual((r["contract"], r["front"], r["roll_week"]), ("NQZ6", "NQH7", True))
        self.assertEqual(r["state"], "RTH")
        self.assertIsNone(r["rebuilt"])

    def test_outside_the_session_the_calculations_own_mapping(self):
        save(self.f, summ(et(D, 2, 59), factor=1.003))
        r = L.build_row(self.f, "NQ", "TRADIER", et(D, 3, 0), "pc", et(D, 3, 3))
        self.assertEqual(r["map"]["factor"], 1.003)
        self.assertEqual(r["map"]["kind"], "the calculation's own")

    def test_no_pre_open_calculation_says_so(self):
        save(self.f, summ(et(D, 10, 59)))
        r = L.build_row(self.f, "NQ", "TRADIER", et(D, 11, 0), "pc", et(D, 11, 3))
        self.assertEqual(r["map"]["kind"], "the calculation's own (no calculation before 9:30 AM ET)")

    def test_the_paste_goes_to_the_source_that_made_it(self):
        slot = et(D, 11, 0)
        save(self.f, summ(slot - timedelta(seconds=30)))
        save(self.snaps / "NQ-OCCLSE", summ(slot - timedelta(seconds=60), chain="occ+lse", provider="OCCLSE"))
        publish_file(self.snaps, "NQ", "TRADIER", slot, "TRADIER", slot + timedelta(seconds=35))
        pastes = L.payloads(self.snaps, "NQ")
        r = L.build_row(self.f, "NQ", "TRADIER", slot, "pc", slot + timedelta(minutes=3), pastes=pastes)
        self.assertTrue(r["shown"])
        self.assertEqual(r["payload"]["calc_after_slot_s"], 35.0)                     # kept beside, never the calc
        self.assertLessEqual(datetime.fromisoformat(r["calc"]["asof"]), slot)
        o = L.build_row(self.snaps / "NQ-OCCLSE", "NQ", "OCCLSE", slot, "pc", slot + timedelta(minutes=3), "comparison", pastes)
        self.assertFalse(o["shown"])
        self.assertIn("came from Tradier", o["payload_why"])
        # Tradier failed: the shown worker's fallback made the paste, so the OCC + LSE row holds it
        publish_file(self.snaps, "NQ", "TRADIER", slot, "OCCLSE", slot + timedelta(seconds=35))
        pastes = L.payloads(self.snaps, "NQ")
        o = L.build_row(self.snaps / "NQ-OCCLSE", "NQ", "OCCLSE", slot, "pc", slot + timedelta(minutes=3), "comparison", pastes)
        self.assertTrue(o["shown"])
        t = L.build_row(self.f, "NQ", "TRADIER", slot, "pc", slot + timedelta(minutes=3), pastes=pastes)
        self.assertIn("came from OCC + LSE", t["payload_why"])

    def test_a_late_row_is_rebuilt(self):
        save(self.f, summ(et(D, 10, 59)))
        r = L.build_row(self.f, "NQ", "TRADIER", et(D, 11, 0), "pc", et(D, 11, 31))
        self.assertEqual(r["rebuilt"]["file"], r["calc"]["file"])
        self.assertEqual(r["payload_why"], "no paste was frozen at this slot")
        old = date(2026, 12, 9)
        save(self.f, summ(et(old, 10, 59)))
        r = L.build_row(self.f, "NQ", "TRADIER", et(old, 11, 0), "pc", et(D, 1, 0))
        self.assertIn("before the ledger", r["payload_why"])

    def test_the_close_keeps_the_sessions_mapping(self):
        save(self.f, summ(et(D, 9, 20), factor=1.001))
        save(self.f, summ(et(D, 15, 59), factor=1.002))
        r = L.build_row(self.f, "NQ", "TRADIER", et(D, 16, 0), "pc", et(D, 16, 3))
        self.assertEqual(r["state"], "RTH")
        self.assertEqual(r["map"]["factor"], 1.001)
        save(self.f, summ(et(D, 16, 29), factor=1.002))
        self.assertEqual(L.build_row(self.f, "NQ", "TRADIER", et(D, 16, 30), "pc", et(D, 16, 33))["map"]["factor"], 1.002)


class Writer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.snaps, self.base = self.root / "snapshots", self.root / "ledger"
        self.keys = lambda: [("NQ", "NQ-TRADIER", "primary")]

    def tearDown(self):
        self.tmp.cleanup()

    def day_of_passes(self, gap=(et(D, 1, 0), et(D, 3, 0))):
        """This PC's passes: hourly in the daily halt, at each overnight slot + 40 s, every 5 minutes in the session;
        none in the gap."""
        f = self.snaps / "NQ-TRADIER"
        save(f, summ(et(D - timedelta(days=1), 17, 31)))
        for s in L.slots(D):
            t = s + timedelta(seconds=40)
            if not gap[0] <= t < gap[1]:
                save(f, summ(t))
        t = et(D, 9, 31)
        while t < et(D, 16, 0):
            save(f, summ(t))
            t += timedelta(minutes=5)

    def writer(self, now, **kw):
        return L.Ledger(self.snaps, self.base, self.keys, clock=lambda: epoch(now), **kw)

    def test_every_slot_gets_a_row_or_a_reason(self):
        self.day_of_passes()
        now = et(D, 17, 10)
        w = self.writer(now)
        got = w.run_once()
        rows = L.read_rows(L.day_file(self.base, "NQ-TRADIER", D))
        self.assertEqual(len(rows), 47)
        self.assertEqual(got["rows"], 47)                     # the backfill starts at the oldest snapshot's ledger day
        self.assertEqual(w.oldest_day("NQ-TRADIER"), D)   # the 5:31 PM halt pass: D's
        self.assertEqual([r["slot"] for r in rows], [s.isoformat() for s in L.slots(D)])
        self.assertTrue(all(r["calc"] or r["why"] for r in rows))
        empty = [r["slot"][11:16] for r in rows if not r["calc"]]
        self.assertEqual(empty, ["01:30", "02:00", "02:30", "03:00"])                  # passes at :40 after: 1:00 holds 0:30:40
        self.assertEqual(w.state["done"]["NQ-TRADIER"], D.isoformat())
        self.assertIsNone(w.state["error"])

    def test_never_rewritten_and_never_twice(self):
        self.day_of_passes()
        w = self.writer(et(D, 11, 10))
        w.run_once()
        path = L.day_file(self.base, "NQ-TRADIER", D)
        first = path.read_bytes()
        w.run_once()
        self.assertEqual(path.read_bytes(), first)                                      # nothing new: nothing added
        w2 = self.writer(et(D, 12, 40))
        w2.run_once()
        self.assertTrue(path.read_bytes().startswith(first))
        slots = [r["slot"] for r in L.read_rows(path)]
        self.assertEqual(len(slots), len(set(slots)))
        self.assertEqual(slots[-1], et(D, 12, 30).isoformat())

    def test_waits_after_the_slot_and_for_the_cloud_pull(self):
        self.day_of_passes()
        path = L.day_file(self.base, "NQ-TRADIER", D)
        self.writer(et(D, 11, 2)).run_once()
        self.assertNotIn(et(D, 11, 0).isoformat(), {r["slot"] for r in L.read_rows(path)})
        self.writer(et(D, 11, 3)).run_once()
        self.assertIn(et(D, 11, 0).isoformat(), {r["slot"] for r in L.read_rows(path)})
        pulled = {"at": et(D, 11, 20)}
        ready = lambda key, slot: pulled["at"] >= slot
        self.writer(et(D, 11, 45), ready=ready).run_once()
        have = {r["slot"] for r in L.read_rows(path)}
        self.assertIn(et(D, 11, 0).isoformat(), have)
        self.assertNotIn(et(D, 11, 30).isoformat(), have)                               # waits for a pull after 11:30
        self.writer(et(D, 17, 40), ready=ready).run_once()                              # 6 hours later: written anyway
        self.assertIn(et(D, 11, 30).isoformat(), {r["slot"] for r in L.read_rows(path)})

    def test_a_waiting_row_keeps_its_paste(self):
        self.day_of_passes()
        slot = et(D, 11, 0)
        publish_file(self.snaps, "NQ", "TRADIER", slot, "TRADIER", slot + timedelta(seconds=40))
        self.writer(et(D, 11, 5), ready=lambda key, s: False).run_once()           # the pull is late
        path = L.day_file(self.base, "NQ-TRADIER", D)
        self.assertNotIn(slot.isoformat(), {r["slot"] for r in L.read_rows(path)})
        publish_file(self.snaps, "NQ", "TRADIER", et(D, 11, 30), "TRADIER", et(D, 11, 30, 40))   # the next slot replaces it
        self.writer(et(D, 11, 50)).run_once()
        r = next(r for r in L.read_rows(path) if r["slot"] == slot.isoformat())
        self.assertTrue(r["shown"])
        self.assertEqual(r["payload"]["calc_after_slot_s"], 40.0)
        self.assertEqual(len(L.read_rows(L.pastes_file(self.base, "NQ", D))), 2)

    def test_after_a_day_off_rows_wait_for_the_first_pull(self):
        self.day_of_passes()
        w = self.writer(et(D, 20, 0), ready=lambda key, s: False)
        w.started_at = et(D, 20, 0)                                                   # the app started at 8 PM
        w.run_once()
        self.assertEqual(L.read_rows(L.day_file(self.base, "NQ-TRADIER", D)), [])
        self.assertEqual(L.read_rows(L.day_file(self.base, "NQ-TRADIER", D - timedelta(days=1))), [])
        w.clock = lambda: epoch(et(D, 20, 0) + L.WAIT_MAX)                            # the pull never came: written
        w.run_once()
        self.assertEqual(len(L.read_rows(L.day_file(self.base, "NQ-TRADIER", D))), 47)

    def test_a_line_that_is_no_row_is_passed_over(self):
        self.day_of_passes()
        path = L.day_file(self.base, "NQ-TRADIER", D)
        path.parent.mkdir(parents=True)
        path.write_bytes(b"null\n[1]\n")
        w = self.writer(et(D, 1, 10))
        w.run_once()
        self.assertIsNone(w.state["error"])
        self.assertTrue(path.read_bytes().startswith(b"null\n[1]\n"))
        self.assertTrue(L.read_rows(path))

    def test_two_writers_race_and_each_slot_has_one_row(self):
        self.day_of_passes()
        now = et(D, 17, 10)
        ws = [self.writer(now) for _ in range(4)]
        ts = [threading.Thread(target=w.run_once) for w in ws]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        rows = L.read_rows(L.day_file(self.base, "NQ-TRADIER", D))
        self.assertEqual(len(rows), 47)
        self.assertEqual(len({r["slot"] for r in rows}), 47)
        self.assertTrue(all(w.state["error"] is None for w in ws))

    def test_a_cut_line_is_kept_and_closed(self):
        self.day_of_passes()
        path = L.day_file(self.base, "NQ-TRADIER", D)
        path.parent.mkdir(parents=True)
        path.write_bytes(b'{"slot": "cut')
        self.writer(et(D, 1, 10)).run_once()
        b = path.read_bytes()
        self.assertTrue(b.startswith(b'{"slot": "cut\n'))
        self.assertEqual(len(L.read_rows(path)), len([s for s in L.slots(D) if s <= et(D, 1, 7)]))

    def test_before_live_from_a_row_only_where_a_snapshot_exists(self):
        d = date(2026, 12, 9)
        f = self.snaps / "NQ-TRADIER"
        save(f, summ(et(d, 10, 58)))
        save(f, summ(et(d, 14, 29)))
        w = self.writer(et(date(2026, 12, 10), 2, 0))
        w.run_once()
        rows = L.read_rows(L.day_file(self.base, "NQ-TRADIER", d))
        self.assertEqual([r["slot"][11:16] for r in rows], ["11:00", "14:30"])
        self.assertTrue(all(r["rebuilt"] for r in rows))
        self.assertEqual(w.state["done"]["NQ-TRADIER"], d.isoformat())

    def test_finished_tradier_days_are_packed_for_the_private_repo_only(self):
        self.day_of_passes()
        self.keys = lambda: [("NQ", "NQ-TRADIER", "primary"), ("NQ", "NQ-OCCLSE", "comparison")]
        for s in L.slots(D):
            save(self.snaps / "NQ-OCCLSE", summ(s - timedelta(seconds=30), chain="occ+lse"))
        w = self.writer(et(D, 17, 10))
        w.run_once()
        gz = L.day_file(self.base, "NQ-TRADIER", D).with_suffix(".jsonl.gz")
        self.assertEqual(gzip.decompress(gz.read_bytes()), L.day_file(self.base, "NQ-TRADIER", D).read_bytes())
        self.assertEqual(gz.read_bytes(), gzip.compress(L.day_file(self.base, "NQ-TRADIER", D).read_bytes(), mtime=0))
        self.assertFalse(L.day_file(self.base, "NQ-OCCLSE", D).with_suffix(".jsonl.gz").exists())
        self.assertTrue(w.closed(f"NQ-TRADIER/{D}.jsonl.gz"))
        self.assertFalse(w.closed(f"NQ-TRADIER/{D}.jsonl"))
        self.assertFalse(w.closed(f"NQ-OCCLSE/{D}.jsonl.gz"))
        self.assertFalse(w.closed(f"NQ-TRADIER/{D + timedelta(days=1)}.jsonl.gz"))
        self.assertEqual(audit.audit_ledger(self.base), [])

    def test_health_counts_today(self):
        self.day_of_passes()
        w = self.writer(et(D, 3, 10))
        w.run_once()
        w.started = True
        row = w.sources()[0]
        self.assertEqual(row["name"], "Levels ledger: Tradier (this PC)")
        self.assertIn("NQ 15 of 19", row["detail"])                     # 18:00-03:00 is 19 slots; 01:30-03:00 empty
        self.assertIn("NQ 3:00 AM ET", row["note"])
        self.assertIsNone(row["error"])
        stuck = self.writer(et(D, 4, 0), ready=lambda key, slot: False)
        stuck.started = True
        self.assertIsNone(stuck.sources()[0]["error"])                  # waiting for the pull is not a failure
        late = self.writer(et(D, 4, 10))
        late.started = True
        self.assertIn("not written 30 minutes after their time", late.sources()[0]["error"])


class PrivateCopy(unittest.TestCase):
    class Api:
        def __init__(self):
            self.files, self.branch = {}, False

        def run(self, args):
            method, path = args[2], args[3].split("/", 3)[3]
            body = json.loads(Path(args[args.index("--input") + 1]).read_text()) if "--input" in args else None
            if path == "git/ref/heads/ledger":
                if not self.branch:
                    raise RuntimeError("gh: Not Found (HTTP 404)")
                return "{}"
            if path in ("git/trees", "git/commits"):
                return json.dumps({"sha": "x"})
            if path == "git/refs":
                self.branch = True
                return "{}"
            name = path.split("?")[0][len("contents/"):]
            if method == "GET":
                if name not in self.files:
                    raise RuntimeError("gh: Not Found (HTTP 404)")
                return json.dumps({"sha": blob_sha(self.files[name]), "content": base64.b64encode(self.files[name]).decode()})
            self.files[name] = base64.b64decode(body["content"])
            assert body["branch"] == "ledger"
            return json.dumps({"content": {"sha": blob_sha(self.files[name])}})

    def test_copies_finished_days_once_and_never_replaces(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "ledger"
            (base / "NQ-TRADIER").mkdir(parents=True)
            (base / "NQ-OCCLSE").mkdir(parents=True)
            for k in ("NQ-TRADIER", "NQ-OCCLSE"):
                (base / k / "2026-12-15.jsonl").write_bytes(b"{}\n")
                (base / k / "2026-12-15.jsonl.gz").write_bytes(gzip.compress(b"{}\n", mtime=0))
            led = L.Ledger(Path(tmp) / "snapshots", base, lambda: [])
            led.state["done"] = {"NQ-TRADIER": "2026-12-15", "NQ-OCCLSE": "2026-12-15"}
            api = self.Api()
            b = RecordBackup(base, gh=SimpleNamespace(run=api.run), state_path=Path(tmp) / "lb.json", branch="ledger",
                             select=led.closed, replace=lambda *a: False, label="Levels ledger")
            self.assertEqual(b.run_once(), {"pushed": 1, "refused": 0})
            self.assertEqual(sorted(api.files), ["NQ-TRADIER/2026-12-15.jsonl.gz"])           # never OCC + LSE
            (base / "NQ-TRADIER" / "2026-12-15.jsonl.gz").write_bytes(b"changed")
            self.assertEqual(b.run_once(), {"pushed": 0, "refused": 1})
            self.assertEqual(api.files["NQ-TRADIER/2026-12-15.jsonl.gz"], gzip.compress(b"{}\n", mtime=0))


class Audit(unittest.TestCase):
    def test_l13_flags_each_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            slot = et(D, 11, 0)
            good = {"slot": slot.isoformat(), "day": D.isoformat(), "market": "NQ", "source": "TRADIER", "writer": "pc",
                    "calc": {"asof": (slot - timedelta(seconds=30)).isoformat()}, "why": None,
                    "written_at": (slot + timedelta(minutes=3)).isoformat(), "rebuilt": None}
            rows = [good,
                    dict(good, slot=et(D, 11, 30).isoformat(), calc={"asof": (et(D, 11, 30) + timedelta(seconds=1)).isoformat()}),
                    dict(good, slot=et(D, 12, 0).isoformat(), calc={"asof": (et(D, 12, 0) - timedelta(minutes=7)).isoformat()}),
                    dict(good, slot=et(D, 12, 30).isoformat(), calc=None, why=None),
                    dict(good, slot=et(D, 13, 0).isoformat(), calc={"asof": et(D, 12, 59).isoformat()},
                         written_at=et(D, 14, 0).isoformat()),
                    dict(good, slot=et(D, 13, 10).isoformat(), calc={"asof": et(D, 13, 9).isoformat()}),
                    good]
            f = L.day_file(base, "NQ-TRADIER", D)
            f.parent.mkdir(parents=True)
            f.write_text("".join(json.dumps(r) + "\n" for r in rows))
            with f.open("ab") as fh:
                fh.write(b'{"slot": "cut\n{}\n')                    # a kept cut line is no violation; a row that is no row is
            bad = audit.audit_ledger(base)
            self.assertEqual(len(bad), 7, bad)
            self.assertIn("not a valid row (KeyError", bad[-1])
            text = "\n".join(bad)
            for want in ("is after the slot", "older than the slot's age limit", "no calculation and no reason",
                         "not marked rebuilt", "not a paste slot", "a second row for the slot"):
                self.assertIn(want, text)



def git(cwd, *a):
    import subprocess
    return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, check=True).stdout


class Hosted(unittest.TestCase):
    """The hosted build's OCC estimate: rows in the build's state, finished days added once to the archive branch."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        f = self.state / "snapshots" / "NQ-OCC"
        for s in L.slots(D):                                                   # a build every 5 minutes or so
            save(f, summ(s - timedelta(minutes=4), chain="occ+vix", provider="OCC"))
        t = et(D, 9, 31)
        while t < et(D, 16, 0):
            save(f, summ(t, chain="occ+vix", provider="OCC"))
            t += timedelta(minutes=5)
        publish_file(self.state / "snapshots", "NQ", "OCC", et(D, 16, 30), "OCC", et(D, 16, 30, 20))

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, now):
        led = L.Ledger(None, None, lambda: [("NQ", "NQ-OCC", "primary")], writer="hosted", clock=lambda: epoch(now))
        led.build_static(self.root / "_site" / "data", self.state)
        return led

    def test_rows_in_the_state_and_a_packed_day(self):
        led = self.build(et(D, 17, 10))
        rows = L.read_rows(L.day_file(self.state / "ledger", "NQ-OCC", D))
        self.assertEqual(len(rows), 47)
        self.assertTrue(all(r["writer"] == "hosted" and r["calc"] for r in rows))
        self.assertTrue(rows[-1]["shown"])                                     # the 16:30 paste, prov=OCC
        self.assertEqual(L.archive_files(self.state), {f"ledger/NQ-OCC/{D}.jsonl.gz":
                                                       L.day_file(self.state / "ledger", "NQ-OCC", D).with_suffix(".jsonl.gz")})
        row = led.sources()[0]
        self.assertEqual(row["name"], "Levels ledger: OCC estimate (GitHub)")
        self.assertIn("public archive branch", row["detail"])
        self.assertIsNone(row["error"])
        self.assertEqual(L.Ledger(None, None, lambda: [], writer="pc").build_static(None, self.state), {})
        idle = L.Ledger(None, None, lambda: [("NQ", "NQ-OCC", "primary")], writer="hosted")
        idle.start()
        self.assertEqual((idle.run_once(), idle.started, idle.sources()), ({"rows": 0, "days": 0}, False, []))

    def test_added_to_the_archive_branch_once(self):
        from unittest import mock
        import importlib.util
        from gexpro import archive as A
        self.build(et(D, 17, 10))
        git(self.root, "init", "-q", "--bare", "origin.git")
        git(self.root / "origin.git", "config", "uploadpack.allowFilter", "true")
        git(self.root, "init", "-q", "work")
        work = self.root / "work"
        git(work, "remote", "add", "origin", (self.root / "origin.git").as_uri())
        old = os.getcwd()
        os.chdir(work)
        try:
            with mock.patch.object(A, "due_days", lambda now, have: []):        # only the ledger is due here
                i1 = A.run(self.state, now=et(D, 17, 30))
                first = git(self.root / "origin.git", "rev-parse", "archive").strip()
                i2 = A.run(self.state, now=et(D, 17, 40))                      # nothing new: no commit
                (self.state / "archive-ledger.json").unlink()                  # the state cache lost: found on the branch
                i3 = A.run(self.state, now=et(D, 17, 50))
                again = git(self.root / "origin.git", "rev-parse", "archive").strip()
                spec = importlib.util.spec_from_file_location(
                    "la", Path(__file__).resolve().parent.parent / "tools" / "stress" / "lookahead_audit.py")
                la = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(la)
                bad = la.audit_archive()
                A.run(self.state, now=et(D + timedelta(days=9), 17, 50))       # 9 days on: the state copy is pruned
        finally:
            os.chdir(old)
        self.assertEqual((i1["error"], i1["ledger_files"]), (None, 1))
        self.assertEqual((i2["error"], i2["ledger_files"], i3["error"], i3["ledger_files"]), (None, 1, None, 1))
        self.assertEqual(first, again)
        files = git(self.root / "origin.git", "ls-tree", "-r", "--name-only", "archive").split()
        self.assertEqual(files, [f"ledger/NQ-OCC/{D}.jsonl.gz"])
        blob = subprocess_bytes(self.root / "origin.git", "show", f"archive:ledger/NQ-OCC/{D}.jsonl.gz")
        self.assertEqual(len(L.read_rows_bytes(gzip.decompress(blob))), 47)
        self.assertEqual(bad, [])
        self.assertFalse(L.day_file(self.state / "ledger", "NQ-OCC", D).exists())
        self.assertFalse(L.pastes_file(self.state / "ledger", "NQ", D).exists())

    def test_l15_flags_a_bad_row_on_the_branch(self):
        rows = [{"slot": et(D, 11, 0).isoformat(), "day": D.isoformat(), "market": "NQ", "source": "OCC",
                 "writer": "hosted", "calc": {"asof": et(D, 11, 1).isoformat()}, "why": None,
                 "written_at": et(D, 11, 5).isoformat(), "rebuilt": None}]
        git(self.root, "init", "-q", "repo")
        repo = self.root / "repo"
        p = repo / "ledger" / "NQ-OCC" / f"{D}.jsonl.gz"
        p.parent.mkdir(parents=True)
        p.write_bytes(gzip.compress("".join(json.dumps(r) + "\n" for r in rows).encode(), mtime=0))
        (repo / "ledger" / "NQ-OCC" / "notes.txt").write_text("x")
        git(repo, "add", "-A")
        git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x")
        old = os.getcwd()
        os.chdir(repo)
        try:
            bad = audit.audit_ledger_branch("HEAD", [f"ledger/NQ-OCC/{D}.jsonl.gz", "ledger/NQ-OCC/notes.txt"])
        finally:
            os.chdir(old)
        self.assertEqual(len(bad), 2, bad)
        self.assertIn("L15", bad[0])
        self.assertIn("is after the slot", bad[0])
        self.assertIn("not a ledger day file", bad[1])


def subprocess_bytes(cwd, *a) -> bytes:
    import subprocess
    return subprocess.run(["git", *a], cwd=cwd, capture_output=True, check=True).stdout


if __name__ == "__main__":
    unittest.main()
