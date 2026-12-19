"""Briefings bugs found 18 Dec 2026 (upgrade plan 3.4), each with its test:
1. the briefs read the main record, which stopped on 20 Nov: their history, "last session, graded" and their own
   grades stood still since. They read the lead record now (this PC's Tradier record; the OCC estimate's on the site);
2. a rebuilt plan (frozen later from saved data) counted in the history: it is graded apart, and labelled when shown;
3. "1 positive gamma sessions";
4. "since the close" listed only what moved: ES showed one line beside NQ's four. What did not move is named too."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from briefings import morning
from gexpro.components import brief_record, brief_sessions


def row(session, market="NQ", regime="POSITIVE", rebuilt=None, close=100.0):
    plan = {"regime": regime, "bias": "Neutral", **({"rebuilt": rebuilt} if rebuilt else {})}
    return {"session": session, "market": market, "status": "graded", "plan": plan,
            "outcome": {"range_em": 0.8, "em_close": True, "move_em": 0.2, "close": close, "high": 101.0, "low": 99.0}}


M = {"market": "NQ", "price": 100.0, "regime": "POSITIVE", "zero_gamma": 99.0, "em": {"daily": 2.0}}


class Lead(unittest.TestCase):
    def test_the_lead_record_tradier_then_occ_then_main(self):
        trad, occ, main = object(), object(), object()
        self.assertEqual(brief_record([trad, "backup"], [occ], main), (trad, "this PC's Tradier record"))
        self.assertEqual(brief_record([], [occ], main), (occ, "the OCC estimate's record"))
        self.assertEqual(brief_record([], [], main), (main, "the main record"))

    def test_the_history_names_its_record_and_counts_one_session_as_one(self):
        reg = morning.regime_block(M, morning._graded([row("2026-12-14")], "2026-12-18"), "this PC's Tradier record")
        self.assertEqual(reg["history"], "1 positive gamma session graded in this PC's Tradier record so far: "
                                         "not enough yet (20 needed).")


class Rebuilt(unittest.TestCase):
    def test_the_tradier_records_own_rule_marks_a_late_freeze_without_a_seal(self):
        # tradier_series.rebuilt: frozen late (here the evening after) with no timely cloud seal, and no label
        late = dict(row("2026-12-15"), plan={"regime": "POSITIVE", "frozen_at": "2026-12-15T23:00:00+00:00"})
        trad = [SimpleNamespace(sessions=lambda: [late, row("2026-12-14")])]
        rows = brief_sessions(trad[0], trad)
        self.assertEqual([bool(r.get("rebuilt")) for r in rows], [True, False])
        self.assertEqual([r["session"] for r in morning._graded(rows, "2026-12-18")], ["2026-12-14"])

    def test_left_out_of_the_history_and_labelled_when_it_is_the_last_session(self):
        rec = [row("2026-12-14"), row("2026-12-15", rebuilt={"late": True})]
        self.assertEqual([r["session"] for r in morning._graded(rec, "2026-12-18")], ["2026-12-14"])
        y = morning.yesterday_block("NQ", rec, "2026-12-18")
        self.assertTrue(y["text"].startswith("Tue Dec 15 (rebuilt from saved data, graded apart): closed inside"), y["text"])


class Changes(unittest.TestCase):
    def test_what_did_not_move_is_named(self):
        m = dict(M, call_wall=110.0, put_wall=90.0, em={"daily": 2.0},
                 prev={"day": "2026-12-17", "zero_gamma": 98.0, "call_wall": 110.0, "put_wall": 90.0, "regime": "POSITIVE",
                       "em": 2.0})
        self.assertEqual(morning.changes_block(m)["items"], ["Zero gamma 98.00 → 99.00 (+1.00).",
                                                             "Unchanged: call wall, put wall and the expected move."])
        same = dict(m, zero_gamma=98.0)
        self.assertEqual(morning.changes_block(same)["items"], ["No change since Thu Dec 17's close."])



class BeforeOpen(unittest.TestCase):
    """gexpro/context.py snapshot_before_open: the brief's context from calculations saved before the open."""
    def saved(self, folder, hhmmss, backup=False, ref=27400.0):
        t = datetime(2026, 12, 18, int(hhmmss[:2]), int(hhmmss[2:4]), int(hhmmss[4:]), tzinfo=timezone.utc)
        s = {"asof": t.isoformat(), "status": "OK", "chain": "occ+vix" if backup else "tradier", "backup": backup,
             "capture": None if backup else "cloud", "ref_price": ref, "ref_quality": "DL", "options_source": "NDX",
             "etf": "QQQ", "regime": "POSITIVE", "net": 1e9, "zero_gamma": {"price": 27100.0},
             "call_wall": {"price": 27500.0}, "put_wall": {"price": 27300.0}, "abs_gamma": {"price": 27500.0},
             "futures_map": {"factor": 1.0001, "offset": 0.0},
             "extras": {"expected_move": {"anchor": ref, "daily_points": 450.0}, "nearest": {"label": "0DTE"}}}
        (folder / f"{hhmmss}_000000.json").write_text(json.dumps(s), encoding="utf-8")

    def test_the_newest_full_chain_before_the_open_in_futures_prices(self):
        from gexpro import context
        with tempfile.TemporaryDirectory() as tmp:
            day = Path(tmp) / "NQ-TRADIER" / "20261218"
            day.mkdir(parents=True)
            self.saved(day, "142022")                               # 9:20 AM ET, the cloud capture
            self.saved(day, "142500", backup=True)                  # 9:25 AM ET, an estimate: not before the chain
            self.saved(day, "150000", ref=27900.0)                  # 10:00 AM ET, after the open: never
            w = SimpleNamespace(cfg=SimpleNamespace(market="NQ", source="NDX"), store=SimpleNamespace(root=Path(tmp)),
                                key="NQ-TRADIER", silent=False)
            gex = SimpleNamespace(workers={"NQ-TRADIER": w})
            feeds = SimpleNamespace(calendar=SimpleNamespace(get=lambda: {"events": [], "fetched_at": "x"}),
                                    posts=SimpleNamespace(get=lambda: {"posts": []}))
            d = datetime(2026, 12, 18).date()
            with mock.patch.object(context, "prev_close", return_value=None):
                self.assertIsNone(context.snapshot_before_open(gex, feeds, d, now=datetime(2026, 12, 18, 14, 29, tzinfo=timezone.utc)))
                ctx = context.snapshot_before_open(gex, feeds, d, now=datetime(2026, 12, 18, 18, 0, tzinfo=timezone.utc))
        (m,) = ctx["markets"]
        self.assertEqual((m["asof"][11:19], m["capture"], m["backup"]), ("14:20:22", "cloud", False))
        self.assertAlmostEqual(m["price"], 27400.0 * 1.0001)
        self.assertEqual(m["zero_gamma"], 27102.75)                 # 27100 x 1.0001 = 27102.71, to the 0.25 tick
        self.assertAlmostEqual(m["em"]["daily"], 450.0 * 1.0001)
        self.assertAlmostEqual(m["em"]["anchor"], 27400.0 * 1.0001)


if __name__ == "__main__":
    unittest.main()
