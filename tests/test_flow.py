"""Fix 2 (owner, 12 Dec 2026): who bought, who sold. The classifier (gexsys/flow.py) branch by branch, the adjusted
GEX on a synthetic chain by hand, the walls equal to the engine's rule, the measures on fixtures with a known answer,
the bootstrap reproducible, nothing public (studies/positioning_v1.json)."""
import json
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

from gexsys import engine, flow, levels, marketcal
from gexsys.extras import compute_extras
from gexsys.providers.synthetic import make_chain
from gexpro import flow_study as F

Q = [(100.0, 1.00, 1.20)]                      # one quote at t=100: bid 1.00, ask 1.20, mid 1.10


class Classify(unittest.TestCase):
    def lab(self, trades, quotes=Q, root="NDXP"):
        return flow.classify(trades, quotes, root)

    def test_each_branch(self):
        self.assertEqual(self.lab([(110, 1.15, 1)]), ["buy"])
        self.assertEqual(self.lab([(110, 1.05, 1)]), ["sell"])
        self.assertEqual(self.lab([(110, 1.10, 1)]), ["unsigned"])                 # at the mid, nothing before
        self.assertEqual(self.lab([(105, 1.05, 1), (110, 1.10, 1)]), ["sell", "buy_tick"])   # up from 1.05
        self.assertEqual(self.lab([(105, 1.15, 1), (110, 1.10, 1)]), ["buy", "sell_tick"])   # down from 1.15
        self.assertEqual(self.lab([(105, 1.05, 1), (107, 1.10, 1), (110, 1.10, 1)]),
                         ["sell", "buy_tick", "buy_tick"])                           # the previous DIFFERENT price
        self.assertEqual(self.lab([(110, 0.94, 1)]), ["outside"])                    # below bid - 0.05
        self.assertEqual(self.lab([(110, 0.95, 1)]), ["sell"])                       # bid - 1 tick: still in
        self.assertEqual(self.lab([(110, 1.25, 1)]), ["buy"])                        # ask + 1 tick: still in
        self.assertEqual(self.lab([(99, 1.15, 1)]), ["no_quote"])                    # no quote before it
        self.assertEqual(self.lab([(110, 1.15, 1)], [(100.0, None, 1.2)]), ["no_quote"])   # one-sided quote

    def test_the_90_second_limit(self):
        self.assertEqual(self.lab([(190.0, 1.15, 1)]), ["buy"])
        self.assertEqual(self.lab([(190.001, 1.15, 1)]), ["no_quote"])

    def test_ticks(self):
        self.assertEqual((flow.tick_size("NDXP", 2.99), flow.tick_size("SPXW", 3.0), flow.tick_size("QQQ", 5)),
                         (0.05, 0.10, 0.01))
        self.assertEqual(self.lab([(110, 1.22, 1)], root="QQQ"), ["outside"])         # ETF: one cent
        self.assertEqual(flow.root_of("NDXP261207C13000000"), "NDXP")

    def test_net_and_counts(self):
        tr = [(110, 1.15, 3), (111, 1.05, 2), (112, 0.5, 7), (113, 1.10, 4)]
        lab = self.lab(tr)
        self.assertEqual(lab, ["buy", "sell", "outside", "buy_tick"])                  # 1.10 after 0.5: up
        self.assertEqual(flow.net(tr, lab), 3 - 2 + 4)
        c = flow.counts(tr, lab)
        self.assertEqual((c["outside"], flow.classified(c)), (7, 9))


def synthetic_pass():
    snap = make_chain("SPX", dtes=(0, 1, 3, 7, 14), n_strikes=30)
    cfg = engine.EngineConfig(recompute_greeks="always")
    res = engine.compute(snap, cfg)
    res.extras_em = compute_extras(snap, cfg, res)["expected_move"]["daily_points"]
    return res, F.pass_dict({"session": "2026-12-14", "market": "ES"}, res, res.totals["net"])


class Adjusted(unittest.TestCase):
    def test_walls_equal_the_engine_rule(self):
        res, p = synthetic_pass()
        s = levels.summarize(res)
        self.assertEqual(F.walls(p["by_strike"], p["spot"]),
                         {"call_wall": s["call_wall"]["price"], "put_wall": s["put_wall"]["price"]})
        self.assertEqual(p["walls_oi"], F.walls(p["by_strike"], p["spot"]))

    def test_one_contract_by_hand(self):
        res, p = synthetic_pass()
        self.assertTrue(F.scale_ok(res))
        r = max(res.rows, key=lambda r: abs(r.exposure))
        sym = r.contract.symbol
        net, bs = F.adjust(p, {sym: 250.0})                       # customers bought 250: dealers sold 250
        want = -250.0 * r.gamma * r.contract.multiplier * p["spot"] * p["spot"] * 0.01
        self.assertAlmostEqual((net - p["net"]) / want, 1.0, places=12)
        side = "call" if r.contract.option_type.name == "CALL" else "put"
        k = str(r.contract.level_strike)
        self.assertAlmostEqual(bs[k][side] - p["by_strike"][k][side], want, delta=abs(want) * 1e-12)
        self.assertEqual(F.adjust(p, {}), (p["net"], p["by_strike"]))


def day(p, sym, ticks, quotes, index):
    return {"ticks": {sym: ticks}, "quotes": {sym: quotes}, "index": index}


class Session(unittest.TestCase):
    D = date(2026, 12, 14)

    def t(self, h, m, s=0):
        return datetime(2026, 12, 14, h, m, s, tzinfo=marketcal.NY).timestamp()

    def test_a_session_end_to_end_and_the_window(self):
        res, p = synthetic_pass()
        near = [r for r in res.rows if r.dte <= 7 and abs(r.contract.level_strike / p["spot"] - 1) <= 0.05]
        sym = near[0].contract.symbol
        q = [(self.t(9, 45), 1.0, 1.2)]
        ticks = [(self.t(9, 29, 59), 1.15, 50),               # before the open: tick-test history only
                 (self.t(9, 45, 30), 1.15, 10), (self.t(9, 46), 1.05, 4), (self.t(11, 0), 1.15, 99)]   # 11:00: out
        idx = [(self.t(11, 0), p["spot"]), (self.t(13, 0), p["spot"] + 10), (self.t(16, 0), p["spot"] - 5)]
        row = F.session(p, day(p, sym, ticks, q, idx), self.D)
        self.assertEqual(row["counts"]["buy"] + row["counts"]["sell"], 14)
        self.assertEqual((row["coverage"], row["qualifies"], row["why"]), (1.0, True, None))
        self.assertEqual(row["customers_net"]["calls" if near[0].contract.option_type.name == "CALL" else "puts"], 6)
        self.assertAlmostEqual(row["afternoon"]["range_em"], 15 / p["em"])
        self.assertEqual(row["net_adj"], F.adjust(p, {sym: 6.0})[0])

    def test_low_coverage_and_a_missing_pass_are_named(self):
        res, p = synthetic_pass()
        sym = next(r.contract.symbol for r in res.rows if r.dte <= 7 and abs(r.contract.level_strike / p["spot"] - 1) <= .05)
        idx = [(self.t(11, 0), p["spot"]), (self.t(16, 0), p["spot"])]
        row = F.session(p, day(p, sym, [(self.t(10, 0), 1.15, 10)], [], idx), self.D)
        self.assertEqual((row["qualifies"], row["why"]), (False, "0% of near-term volume classified (80% needed)"))
        self.assertEqual(F.session({"session": "2026-12-14", "market": "ES", "why": "x"}, {}, self.D)["why"], "x")


def mk(day_, market, net_oi, net_adj, range_em, held_oi, held_adj):
    w = lambda h: {"call_wall": {"touched": True, "held": h}, "put_wall": None}
    return {"session": day_, "market": market, "qualifies": True, "roll_week": False, "net_oi": net_oi, "net_adj": net_adj,
            "afternoon": {"range_em": range_em, "walls_oi": w(held_oi), "walls_adj": w(held_adj)}}


class Measures(unittest.TestCase):
    def test_spearman_and_fisher(self):
        self.assertAlmostEqual(F.spearman([1, 2, 3, 4], [10, 20, 30, 40]), 1.0)
        self.assertAlmostEqual(F.spearman([1, 2, 3, 4], [4, 3, 2, 1]), -1.0)
        self.assertAlmostEqual(F.spearman([1, 2, 2, 3], [1, 2, 3, 4]), 0.9486832980505138)   # ties: mean ranks
        self.assertIsNone(F.spearman([1, 2], [1, 2]))

    def test_known_answers(self):
        # adjusted net ranks the ranges perfectly in reverse (rho -1), OI-only perfectly forward (rho +1)
        rows = [mk(f"2026-12-{14 + i:02d}", m, i, -i, i, False, True) for i in range(4) for m in ("NQ", "ES")]
        z = F.fisher(-1.0) - F.fisher(1.0)
        self.assertAlmostEqual(F.m1(rows), z)
        self.assertEqual(F.m2(rows), 1.0)
        defn = F.definition()[0]
        got = F.measures(rows, defn)
        self.assertEqual((got["status"], got["qualifying_days"], got["need"]), ("unproven", 4, 60))

    def test_the_test_at_60_days_reproducible(self):
        defn = F.definition()[0]
        days = [date.fromordinal(date(2027, 1, 1).toordinal() + i).isoformat() for i in range(60)]
        rows = [mk(d, m, i, -i, i, i % 2 == 0, True) for i, d in enumerate(days) for m in ("NQ", "ES")]
        a, b = F.measures(rows, defn), F.measures(rows, defn)
        self.assertEqual(a, b)
        self.assertEqual((a["status"], a["test_days"]), ("tested", 30))
        self.assertEqual(a["test"]["M2"]["verdict"], "the flow helps")
        self.assertEqual(a["test"]["M1"]["verdict"], "the flow helps")

    def test_definition(self):
        d, h = F.definition()
        self.assertTrue(d["written_before_any_result"])
        self.assertEqual((d["classification"]["max_quote_age_s"], d["test"]["sessions"], len(h)), (90, 60, 12))
        self.assertEqual((flow.MAX_AGE_S, F.QUALIFY, F.NEAR, F.NEAR_DTE), (90.0, 0.80, 0.05, 7.0))


class Component(unittest.TestCase):
    def test_never_public_and_writes_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = {"days": {"2026-12-04": {"status": "done", "want": {}}, "2026-12-07": {"status": "done", "settled": True}}}
            for u in ("NDX", "SPX"):
                (Path(tmp) / "tradier_raw" / u / "20261207").mkdir(parents=True)   # Tradier's first day here
            c = F.FlowStudy(Path(tmp), Path(tmp) / "snapshots", lambda: st,
                            clock=lambda: datetime(2026, 12, 8, 3, 0, tzinfo=timezone.utc))
            self.assertEqual(c.build_static(Path(tmp), Path(tmp)), {})
            self.assertEqual(list(c.routes()), ["/api/flow"])
            self.assertEqual(c.run_once(), ["pass/2026-12-07_NQ.json", "pass/2026-12-07_ES.json",
                                            "2026-12-07_NQ.json", "2026-12-07_ES.json"])
            self.assertEqual(c.run_once(), [])
            row = json.loads((Path(tmp) / "flow" / "2026-12-07_NQ.json").read_text())
            self.assertEqual((row["qualifies"], row["why"]),
                             (False, "no complete calculation pass was saved between 10:55 and 11:00 AM ET"))
            self.assertFalse((Path(tmp) / "flow" / "2026-12-04_NQ.json").exists())   # before Tradier: not a session
            p = c.payload()
            self.assertEqual((p["measures"]["status"], p["measures"]["qualifying"], p["waiting_for_tape"]),
                             ("unproven", 0, []))

    def test_the_pass_waits_for_11_and_part_2_for_the_tape(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = {"days": {"2026-12-14": {"status": "partial"}}}
            for u in ("NDX", "SPX"):
                (Path(tmp) / "tradier_raw" / u / "20261214").mkdir(parents=True)
            now = {"t": datetime(2026, 12, 14, 16, 5, tzinfo=timezone.utc)}       # 11:05 AM ET
            c = F.FlowStudy(Path(tmp), Path(tmp), lambda: st, clock=lambda: now["t"])
            self.assertEqual(c.run_once(), [])                                    # not 11:10 yet
            now["t"] = datetime(2026, 12, 14, 16, 10, tzinfo=timezone.utc)
            self.assertEqual(c.run_once(), ["pass/2026-12-14_NQ.json", "pass/2026-12-14_ES.json"])
            now["t"] = datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc)
            self.assertEqual(c.run_once(), [])                                    # the tape is not final
            self.assertEqual(c.payload()["waiting_for_tape"], ["2026-12-14"])


class AuditL12(unittest.TestCase):
    def test_a_pass_after_11_or_before_the_open_fails(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "stress"))
        import lookahead_audit as audit
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pass").mkdir()
            ok = {"session": "2026-12-14", "start": "2026-12-14T15:56:00+00:00", "end": "2026-12-14T15:58:00+00:00",
                  "asof": "2026-12-14T15:56:00+00:00"}
            (Path(tmp) / "pass" / "2026-12-14_NQ.json").write_text(json.dumps(ok))
            (Path(tmp) / "pass" / "2026-12-14_ES.json").write_text(json.dumps({"session": "2026-12-14", "why": "x"}))
            self.assertEqual(audit.audit_flow(Path(tmp)), [])
            late = dict(ok, end="2026-12-14T16:00:01+00:00")
            (Path(tmp) / "pass" / "2026-12-15_NQ.json").write_text(json.dumps(dict(late, session="2026-12-14")))
            early = dict(ok, start="2026-12-14T14:29:00+00:00")
            (Path(tmp) / "pass" / "2026-12-16_NQ.json").write_text(json.dumps(early))
            bad = audit.audit_flow(Path(tmp))
            self.assertEqual(len(bad), 2)
            self.assertTrue(all(b.startswith("L12") for b in bad))

    def test_the_data_time_is_the_pass_own_clock_just_before_its_first_response(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "stress"))
        import lookahead_audit as audit
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pass").mkdir()
            p = {"session": "2026-12-14", "start": "2026-12-14T15:56:00.565+00:00", "end": "2026-12-14T15:57:00+00:00",
                 "asof": "2026-12-14T15:55:59.746+00:00"}                     # 0.8 s before (12 Dec: as live)
            (Path(tmp) / "pass" / "2026-12-14_NQ.json").write_text(json.dumps(p))
            self.assertEqual(audit.audit_flow(Path(tmp)), [])
            (Path(tmp) / "pass" / "2026-12-14_NQ.json").write_text(json.dumps(dict(p, asof="2026-12-14T15:55:29+00:00")))
            self.assertEqual(len(audit.audit_flow(Path(tmp))), 1)                # 31 s before: not this pass


class RebuildClock(unittest.TestCase):
    """The rebuild is dated at the saved snapshot's as-of time, as the live pass was (12 Dec 2026: dated at its first
    response instead, 0.8 s later, the real 9:49 PM ET pass gave a net 5.9e-7 (NQ) and 2.4e-7 (ES) off the saved one,
    so every session would have failed the 1e-9 check; dated at the as-of, both matched exactly)."""
    def snap(self, root, asof, **kw):
        a = datetime.fromisoformat(asof)
        folder = root / "NQ-TRADIER" / a.astimezone(timezone.utc).strftime("%Y%m%d")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (a.astimezone(timezone.utc).strftime("%H%M%S_%f") + ".json")).write_text(
            json.dumps(dict({"asof": asof, "chain": "tradier", "net": -1.0}, **kw)))

    def test_saved_asof_is_the_pass_just_before_its_first_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            t0 = datetime(2026, 12, 14, 15, 56, 0, 565000, tzinfo=timezone.utc)
            self.assertIsNone(F.saved_asof(root, "NQ", t0))
            self.snap(root, "2026-12-14T15:55:00+00:00")                       # the pass before: too early
            self.snap(root, "2026-12-14T15:55:59.900000+00:00", backup=True)    # the OCC fallback: never
            self.snap(root, "2026-12-14T15:55:59.746000+00:00", chain="occ+vix")
            self.assertIsNone(F.saved_asof(root, "NQ", t0))
            self.snap(root, "2026-12-14T15:55:59.746655+00:00")
            self.assertEqual(F.saved_asof(root, "NQ", t0), datetime(2026, 12, 14, 15, 55, 59, 746655, tzinfo=timezone.utc))
            # a pass just after midnight UTC finds its snapshot in the previous UTC day's folder
            self.snap(root, "2026-12-14T23:59:59.500000+00:00")
            self.assertEqual(F.saved_asof(root, "NQ", datetime(2026, 12, 15, 0, 0, 0, 300000, tzinfo=timezone.utc)),
                             datetime(2026, 12, 14, 23, 59, 59, 500000, tzinfo=timezone.utc))

    def test_the_rebuild_is_dated_at_the_saved_asof(self):
        t0, t1 = (datetime(2026, 12, 14, 15, 56, 0, 565000, tzinfo=timezone.utc),
                  datetime(2026, 12, 14, 15, 57, 0, tzinfo=timezone.utc))
        asof = datetime(2026, 12, 14, 15, 55, 59, 746655, tzinfo=timezone.utc)
        seen = {}

        class Prov:
            def __init__(self, **kw):
                seen["clock"] = kw["clock"]()

            def fetch_snapshot(self, *a):
                raise RuntimeError("stop here")

        cut = datetime(2026, 12, 14, 16, 0, tzinfo=timezone.utc)
        with mock.patch.object(F, "load", return_value=({}, [(t0, "NDX,x"), (t1, "NDX,x")])), \
                mock.patch.object(F.tradier, "TradierProvider", Prov):
            res, why, span = F.pass_at(Path("."), "NDX", cut, None, when=lambda t: asof if t == t0 else None)
            self.assertEqual((res, span, seen["clock"]), (None, (t0, t1), asof.timestamp()))
            self.assertIn("could not be rebuilt", why)
            F.pass_at(Path("."), "NDX", cut, None)                                # no saved snapshot: its first response
            self.assertEqual(seen["clock"], t0.timestamp())


class Days(unittest.TestCase):
    def test_a_refused_day_names_the_cause_and_old_days_are_final(self):
        with tempfile.TemporaryDirectory() as tmp:
            for u in ("NDX", "SPX"):
                (Path(tmp) / "tradier_raw" / u / "20261209").mkdir(parents=True)
            why = "Tradier refused the key that day (HTTP 401/403), so no chain was saved"
            st = {"days": {"2026-12-09": {"status": "no chain", "settled": True, "want": {}, "why": why},
                           "2026-12-10": {"status": "no chain", "want": {}}}}           # never settled
            c = F.FlowStudy(Path(tmp), Path(tmp), lambda: st, clock=lambda: datetime(2026, 12, 19, 3, 0, tzinfo=timezone.utc))
            c.run_once()
            self.assertEqual(json.loads((Path(tmp) / "flow" / "2026-12-09_NQ.json").read_text())["why"], why)
            self.assertTrue(c.final(date(2026, 12, 10)))         # out of Tradier's 5-day window: nothing can change
            self.assertNotIn("2026-12-10", c.payload()["waiting_for_tape"])   # 14-18 Dec still wait: in the window
            self.assertFalse(F.FlowStudy(Path(tmp), Path(tmp), lambda: st,
                                         clock=lambda: datetime(2026, 12, 11, 3, 0, tzinfo=timezone.utc)).final(date(2026, 12, 10)))

    def test_rows_written_before_the_rule_are_served_with_the_cause(self):
        """8-10 Dec 2026 were written before #254 and said "no complete calculation pass..."; files are written once,
        so the cause is applied where the rows are served."""
        why = "Tradier refused the key that day (HTTP 401/403), so no chain was saved"
        st = {"days": {"2026-12-08": {"status": "no chain", "why": why}, "2026-12-07": {"status": "done"}}}
        with tempfile.TemporaryDirectory() as tmp:
            c = F.FlowStudy(Path(tmp), Path(tmp), lambda: st, clock=lambda: datetime(2026, 12, 19, 3, 0, tzinfo=timezone.utc))
            c.dir.mkdir(parents=True, exist_ok=True)
            old = "no complete calculation pass was saved between 10:55 and 11:00 AM ET"
            for d in ("2026-12-08", "2026-12-07"):
                (c.dir / f"{d}_NQ.json").write_text(json.dumps({"session": d, "market": "NQ", "qualifies": False, "why": old}))
            got = {r["session"]: r["why"] for r in c.payload()["sessions"]}
            self.assertEqual(got, {"2026-12-08": why, "2026-12-07": old})
            self.assertEqual(json.loads((c.dir / "2026-12-08_NQ.json").read_text())["why"], old)     # the file is untouched
        self.assertIsNone(F.cause({"session": "2026-12-08", "qualifies": True, "why": None}, st))
