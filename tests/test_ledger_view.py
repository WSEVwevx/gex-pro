"""The ledger's readers (Phase 2.6): the pages' view of the levels ledger (gexpro/ledger.py view, /api/ledger,
data/ledger-{M}.json), the Bias page's "Regime by half-hour" card, and tools/verify_ledger.py, the independent recount
of every row against the snapshot it names."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "tools"))
from test_ledger import D, et, save, summ, epoch  # noqa: E402
import verify_ledger as V  # noqa: E402

from gexpro import ledger as L  # noqa: E402

JS = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
KEYS = lambda: [("NQ", "NQ-TRADIER", "primary"), ("NQ", "NQ-OCCLSE", "comparison")]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.snaps, self.base = self.root / "snapshots", self.root / "ledger"
        f = self.snaps / "NQ-TRADIER"
        save(f, summ(et(D - timedelta(days=1), 17, 31)))
        for s in L.slots(D):                          # a pass 40 s after every slot, every 5 minutes in the session
            save(f, summ(s + timedelta(seconds=40), zg=26000.0 + s.minute))
        t = et(D, 9, 31)
        while t < et(D, 16, 0):
            save(f, summ(t, zg=26100.0))
            t += timedelta(minutes=5)
        save(self.snaps / "NQ-OCCLSE", summ(et(D, 9, 0)))
        self.led(et(D, 17, 10)).run_once()

    def tearDown(self):
        self.tmp.cleanup()

    def led(self, now, keys=KEYS):
        return L.Ledger(self.snaps, self.base, keys, clock=lambda: epoch(now))


class View(Base):
    def test_the_shown_source_its_three_levels_and_never_the_paste(self):
        v = self.led(et(D, 17, 10)).view("NQ")
        self.assertEqual((v["key"], v["source"], v["where"], v["writer"]), ("NQ-TRADIER", "Tradier", "this PC", "pc"))
        day = v["days"][-1]
        self.assertEqual((day["day"], day["slots"], len(day["rows"])), (D.isoformat(), 47, 47))
        stored = {r["slot"]: r for r in L.read_rows(L.day_file(self.base, "NQ-TRADIER", D))}
        for r in day["rows"]:
            self.assertNotIn("payload", json.dumps(r))                       # pages read the calculation only
            s = stored[r["slot"]]
            self.assertEqual(r["calc"]["regime"], s["calc"]["regime"])
            self.assertEqual(r["calc"]["net"], s["calc"]["net"])
            want = {x["name"]: {"index": x["index"], "fut": x["fut"]} for x in s["calc"]["levels"] if x["name"] in L.VIEW_LEVELS}
            self.assertEqual(r["calc"]["levels"], want)
            self.assertEqual(set(want), {"zero_gamma", "call_wall", "put_wall"})
            self.assertEqual(r["cash"], L.in_cash_session(datetime.fromisoformat(r["slot"])))
        self.assertEqual(sum(r["cash"] for r in day["rows"]), 15)          # 9:30 to 16:00 every half-hour, plus 9:45

    def test_no_slot_after_now_even_when_its_row_exists(self):
        """A replay never shows the future: at 10:02 ET the 10:00 slot is not due yet (rows land 3 minutes after)."""
        now = et(D, 10, 2)
        day = self.led(now).view("NQ", now=now)["days"][-1]
        self.assertEqual(day["rows"][-1]["slot"], et(D, 9, 45).isoformat())
        self.assertTrue(all(datetime.fromisoformat(r["slot"]) + L.WRITE_AFTER <= now for r in day["rows"]))

    def test_a_slot_without_a_row_says_why(self):
        early = date(2026, 12, 11)                                         # before LIVE_FROM, no file
        rows = L.view_day(self.base, "NQ-TRADIER", early, et(D, 17, 10))["rows"]
        self.assertEqual(len(rows), 47)
        self.assertTrue(all(r["missing"] and r["calc"] is None and "before the ledger began" in r["why"] for r in rows))
        later = L.view_day(self.base, "NQ-OCCLSE", D, et(D, 17, 10))["rows"]
        self.assertTrue(any(r["calc"] for r in later))
        gone = L.view_day(self.base, "NQ-TRADIER", D + timedelta(days=1), et(D + timedelta(days=1), 17, 10))["rows"]
        self.assertEqual({r["why"] for r in gone}, {"not written yet"})

    def test_five_trading_days_oldest_first_and_no_day_not_begun(self):
        fri = date(2026, 12, 18)
        now = et(fri, 19, 30)                                              # Friday evening: Monday's ledger day
        self.assertEqual(L.ledger_day(now), date(2026, 12, 21))
        v = self.led(now).view("NQ", now=now)
        self.assertEqual([d["day"] for d in v["days"]], ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"])
        self.assertEqual(len(self.led(now).view("NQ", days=2, now=now)["days"]), 2)

    def test_the_route_on_this_pc_only(self):
        led = self.led(et(D, 17, 10))
        code, v = led.routes()["/api/ledger"]({"market": ["nq"], "days": ["2"]})
        self.assertEqual((code, len(v["days"])), (200, 2))
        self.assertEqual(led._view({"market": ["NQ"], "days": ["x"]})[1]["days"][-1]["day"], D.isoformat())
        self.assertEqual(led._view({"market": ["NQ"], "days": ["99"]})[1]["days"].__len__(), L.VIEW_DAYS)
        self.assertEqual(led._view({"market": ["CL"]})[0], 404)
        self.assertEqual(L.Ledger(None, None, KEYS, writer="hosted").routes(), {})
        none = self.led(et(D, 17, 10), keys=lambda: [("NQ", "NQ-OCCLSE", "comparison")]).view("NQ")
        self.assertEqual((none["key"], none["days"]), (None, []))
        self.assertIn("no levels source", none["why"])

    def test_the_hosted_build_writes_the_pages_copy(self):
        state = self.root / "state"
        f = state / "snapshots" / "NQ-OCC"
        for s in L.slots(D):
            save(f, summ(s + timedelta(seconds=60), chain="occ+vix", provider="OCC"))
        now = et(D, 17, 10)
        led = L.Ledger(None, None, lambda: [("NQ", "NQ-OCC", "primary")], writer="hosted", clock=lambda: epoch(now))
        led.build_static(self.root / "_site" / "data", state)
        got = json.loads((self.root / "_site" / "data" / "ledger-NQ.json").read_text(encoding="utf-8"))
        self.assertEqual((got["key"], got["source"], got["where"]), ("NQ-OCC", "OCC estimate", "GitHub"))
        self.assertEqual(len(got["days"][-1]["rows"]), 47)
        self.assertIn('data/ledger-${m}.json', JS)


class Recount(Base):
    def rows(self):
        return L.read_rows(L.day_file(self.base, "NQ-TRADIER", D))

    def check(self, rows):
        bad, cache = [], {}
        for r in rows:
            bad += V.check_row(r, self.snaps, cache)[0]
        return bad

    def test_every_row_matches_its_snapshot(self):
        rows = self.rows()
        self.assertEqual(self.check(rows), [])
        self.assertTrue(any((r.get("map") or {}).get("kind", "").startswith("frozen") for r in rows))   # the 9:30 rule ran
        self.assertEqual(V.main(["--root", str(self.root)]), 0)

    def test_a_changed_value_is_caught(self):
        r = next(x for x in self.rows() if x["calc"])
        for change, word in ((lambda c: c.update(regime="POSITIVE"), "regime"), (lambda c: c.update(net=1.0), "net"),
                             (lambda c: c["levels"][0].update(index=c["levels"][0]["index"] + 0.25), "zero_gamma"),
                             (lambda c: c["levels"][1].update(fut=c["levels"][1]["fut"] + 0.25), "futures")):
            bad = json.loads(json.dumps(r))
            change(bad["calc"])
            self.assertTrue(any(word in p for p in self.check([bad])), word)

    def test_a_newer_calculation_passed_over_is_caught(self):
        rows = self.rows()
        r = next(x for x in rows if x["slot"] == et(D, 12, 0).isoformat())
        save(self.snaps / "NQ-TRADIER", summ(et(D, 11, 59, 30)))             # newer than the row's 11:56, before 12:00
        self.assertTrue(any("passed over" in p for p in self.check([r])))
        save(self.snaps / "NQ-TRADIER", summ(et(D, 12, 0, 30)))              # after the slot: never a reason
        r2 = next(x for x in rows if x["slot"] == et(D, 11, 30).isoformat())
        self.assertEqual(self.check([r2]), [])

    def test_a_wrong_factor_is_caught_even_when_the_points_agree_with_it(self):
        for r in (next(x for x in self.rows() if (x.get("map") or {}).get("kind", "").startswith("frozen")),
                  next(x for x in self.rows() if x["calc"] and not (x.get("map") or {}).get("kind", "").startswith("frozen"))):
            r["map"]["factor"] += 0.0005
            for x in r["calc"]["levels"]:
                x["fut"] = round(x["index"] * r["map"]["factor"], 2)          # consistent with the wrong factor
            got = self.check([r])
            self.assertTrue(any("but its file has" in p for p in got), r["slot"])
            self.assertTrue(any("futures" in p for p in got), r["slot"])

    def test_a_file_saved_just_after_the_slot_but_timed_before_it_counts(self):
        r = next(x for x in self.rows() if x["slot"] == et(D, 12, 0).isoformat())
        save(self.snaps / "NQ-TRADIER", summ(et(D, 11, 59, 50)), name_time=et(D, 12, 0, 20))   # named 20 s after
        self.assertTrue(any("passed over" in p for p in self.check([r])))

    def test_an_empty_row_with_a_usable_calculation_already_saved_is_caught(self):
        slot = et(D + timedelta(days=1), 12, 0)                              # a day with no saved calculation
        r = {"market": "NQ", "source": "TRADIER", "slot": slot.isoformat(), "writer": "pc", "calc": None,
             "why": "no usable calculation", "written_at": (slot + timedelta(minutes=3)).isoformat()}
        self.assertEqual(self.check([r]), [])                                # nothing usable was there
        f = save(self.snaps / "NQ-TRADIER", summ(datetime.fromisoformat(r["slot"]) - timedelta(minutes=2)))
        late = datetime.fromisoformat(r["written_at"]).timestamp() + 60
        import os
        os.utime(f, (late, late))                                            # saved after the row: never a miss
        self.assertEqual(self.check([r]), [])
        early = datetime.fromisoformat(r["written_at"]).timestamp() - 60
        os.utime(f, (early, early))
        self.assertTrue(any("was usable and already saved" in p for p in self.check([r])))

    def test_a_mapping_not_the_frozen_one_is_caught(self):
        r = next(x for x in self.rows() if (x.get("map") or {}).get("kind", "").startswith("frozen"))
        r["map"]["file"] = "NQ-TRADIER/20261216/000000_000000.json"
        self.assertTrue(any("mapping frozen" in p for p in self.check([r])))

    def plan(self, **kw):
        """A Tradier record session file whose plan froze the 9:30 row's calculation, as trackrecord/score.make_plan."""
        r = next(x for x in self.rows() if x["slot"] == et(D, 9, 30).isoformat())
        lv = {x["name"]: x["index"] for x in r["calc"]["levels"]}
        p = {"asof": r["calc"]["asof"], "regime": r["calc"]["regime"], "net": round(r["calc"]["net"]),
             "ref": round(r["calc"]["ref"], 2), "zg": round(lv["zero_gamma"], 2), "cw": round(lv["call_wall"], 2),
             "pw": round(lv["put_wall"], 2)}
        p.update(kw)
        f = self.root / "trackrecord-tradier" / "sessions" / f"{D}_NQ.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"session": D.isoformat(), "market": "NQ", "status": "graded", "plan": p}), encoding="utf-8")
        return V.check_plans(self.root, self.base)

    def test_the_track_records_plan_is_the_rows_calculation(self):
        self.assertEqual(self.plan(), ([], 1, 1, []))
        self.assertIn("zg", self.plan(zg=1.0)[0][0])
        self.assertIn("regime", self.plan(regime="POSITIVE")[0][0])
        older = self.plan(asof=et(D, 8, 30, 40).astimezone(timezone.utc).isoformat())
        self.assertEqual((older[0], older[2], len(older[3])), ([], 0, 1))         # listed, not failed
        late = self.plan(asof=et(D, 9, 31).astimezone(timezone.utc).isoformat())[0]
        self.assertTrue(any("not before the open" in x for x in late))

    def test_skip_without_a_ledger_and_fail_on_a_mismatch(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(V.main(["--root", t]), 0)
        p = L.day_file(self.base, "NQ-TRADIER", D)
        rows = self.rows()
        rows[5]["calc"]["regime"] = "POSITIVE"
        p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        self.assertEqual(V.main(["--root", str(self.root)]), 1)


class TheCard(unittest.TestCase):
    def test_one_cell_per_slot_its_reason_and_labels_from_the_slots(self):
        """renderLedger in node: one cell per row, a missing row hatched with its reason, the time axis from the
        rows' own times and cash flags, and the grey legend only when a cell is grey."""
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        grab = lambda start, end: start + JS.split(start, 1)[1].split(end, 1)[0]
        src = "\n".join([grab("const esc =", "\n"), grab("const num =", "\n"), grab("const money =", "\n"),
                         grab("const ET =", "\n"), grab("const etTime =", "\n"), grab("const lg = {", "\n"),
                         grab("const lgDay =", "\n"), grab("function lgTip(", "\n}") + "\n}",
                         grab("function renderLedger(", "\n}") + "\n}"])
        s = lambda h, m: f"2026-12-16T{h:02d}:{m:02d}:00-05:00"
        calc = lambda reg, net: {"asof": "2026-12-16T14:58:00+00:00", "regime": reg, "net": net, "cloud": True, "sealed": True,
                                 "levels": {"zero_gamma": {"index": 26000.4, "fut": 26013.2}}}
        rows = [{"slot": s(9, 30), "calc": calc("POSITIVE", 2e9), "cash": True},
                {"slot": s(10, 0), "calc": None, "why": "no usable calculation", "cash": True},
                {"slot": s(12, 0), "calc": calc("NEGATIVE", -1e9), "cash": True, "rebuilt": True}]
        L_ = {"source": "Tradier", "where": "this PC", "days": [{"day": "2026-12-16", "slots": 3, "rows": rows}]}
        js = src + ("\nconst el = {}; const $ = id => (el[id] = el[id] || {});\nlet market = 'NQ';\n"
                    f"Object.assign(lg, {{m: 'NQ', d: {json.dumps(L_)}}});\nrenderLedger();\n"
                    "console.log(JSON.stringify({sub: el.lgSub.textContent, html: el.lgBody.innerHTML}));")
        got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, encoding="utf-8", check=True).stdout)
        self.assertEqual(got["sub"], "Tradier · this PC · 2 of 3 half-hours with levels · as of Wed, Dec 16 12:00 PM ET")
        self.assertEqual(got["html"].count('class="lg-c '), 3 + 3)          # three cells, three legend swatches
        self.assertIn('class="lg-c none cash"', got["html"])
        self.assertIn("10:00 AM ET · no levels: no usable calculation", got["html"])
        self.assertIn("positive gamma · net +$2.00B per 1% · zero gamma 26,000 (futures 26,013.20)", got["html"])
        self.assertIn("from the cloud capture, sealed by GitHub", got["html"])
        self.assertIn("row written after its slot", got["html"])
        self.assertNotIn("No clear regime", got["html"])
        self.assertIn(">9:30 AM</span>", got["html"])                      # the first cash slot is labelled
        self.assertIn(">12 PM</span>", got["html"])


if __name__ == "__main__":
    unittest.main()
