"""Fix 1 (owner, 12 Dec 2026): the Tradier levels' own track record, on this PC only, frozen from this PC or the 9:20 AM
cloud capture (sealed with GitHub's upload time), graded like the main record, compared with the OCC estimate, and
copied to the private repo. Synthetic data only."""
import base64
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from gexpro import components
from gexpro.context import pre_open
from gexpro.record_backup import BRANCH, RecordBackup, blob_sha, may_replace
from trackrecord.score import make_plan
from trackrecord.tradier_series import (TradierTrackRecord, definition, paired_stats, rebuilt, sealed_in_time)
from gexsys import marketcal

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "stress"))
import lookahead_audit as audit  # noqa: E402

UTC = timezone.utc
D = date(2026, 12, 14)                                      # a Monday: open 14:30 UTC


def utc(h, mi, d=D):
    return datetime(d.year, d.month, d.day, h, mi, tzinfo=UTC)


def snap(asof, chain="tradier", **extra):
    return {"asof": asof, "status": "OK", "chain": chain, "ref_price": 26000.0, "underlying": "NDX", "regime": "NEGATIVE",
            "net": -1e9, "zero_gamma": {"price": 26100.0}, "call_wall": {"price": 26500.0}, "put_wall": {"price": 25500.0},
            "abs_gamma": {"price": 26000.0}, "extras": {"expected_move": {"daily_points": 300.0, "daily_iv": 0.2}}, **extra}


def gex(tmp, files):
    day = Path(tmp) / "NQ-TRADIER" / "20261214"
    day.mkdir(parents=True)
    for name, s in files.items():
        (day / name).write_text(json.dumps(s), encoding="utf-8")
    w = SimpleNamespace(cfg=SimpleNamespace(market="NQ"), store=SimpleNamespace(root=Path(tmp)), key="NQ-TRADIER")
    return SimpleNamespace(workers={"NQ-TRADIER": w})


BIAS = mock.patch("gexpro.context.bias.compute", return_value={"bias": "Bearish", "confidence": "low"})
PASTE = mock.patch("gexpro.context.open_paste", return_value="v=1;bt=20261214")
SEAL = {"release": "cloud-20261214", "asset": "cloud-20261214-092000.tar.gz", "sha256": "ab" * 32,
        "uploaded_at": utc(14, 22).isoformat()}


class PreOpen(unittest.TestCase):
    def test_takes_the_newest_tradier_snapshot_never_the_fallback_and_carries_the_seal(self):
        with tempfile.TemporaryDirectory() as tmp, BIAS, PASTE:
            g = gex(tmp, {"130000_000000.json": snap(utc(13, 0).isoformat()),
                          "141500_000000.json": snap(utc(14, 15).isoformat(), chain="occ+vix", backup="estimate"),
                          "141600_000000.json": snap(utc(14, 16).isoformat(), backup="estimate"),     # a fallback pass
                          "142100_000000.json": snap(utc(14, 21).isoformat(), capture="cloud", cloud_seal=SEAL),
                          "143500_000000.json": snap(utc(14, 35).isoformat())})                      # after the open
            got = pre_open(g, D, chain="tradier")["NQ"]
            self.assertEqual((got["asof"], got["frozen_from"], got["cloud_seal"], got["paste"]),
                             (utc(14, 21).isoformat(), "cloud", SEAL, "v=1;bt=20261214"))
            plan = make_plan(got, D.isoformat(), utc(15, 0).isoformat())
            self.assertEqual((plan["frozen_from"], plan["cloud_seal"], plan["chain"]), ("cloud", SEAL, "tradier"))
            self.assertEqual(pre_open(g, D), {"NQ": None})                 # the main record never takes Tradier

    def test_a_pc_snapshot_says_so(self):
        with tempfile.TemporaryDirectory() as tmp, BIAS, PASTE:
            g = gex(tmp, {"130000_000000.json": snap(utc(13, 0).isoformat())})
            got = pre_open(g, D, chain="tradier")["NQ"]
            self.assertEqual(got["frozen_from"], "pc")
            self.assertNotIn("cloud_seal", got)


def inp(asof=None, frm="pc", seal=None):
    return {"market": "NQ", "underlying": "NDX", "asof": asof or utc(14, 21).isoformat(), "ref": 26000.0, "em": 300.0,
            "chain": "tradier", "paste": "v=1;bt=20261214", "bias": {"bias": "Bearish"}, "frozen_from": frm,
            **({"cloud_seal": seal} if seal else {})}


class Series(unittest.TestCase):
    def comp(self, tmp, got, now, created=None, defer=None, missed_why=None):
        if created:
            Path(tmp).mkdir(parents=True, exist_ok=True)
            (Path(tmp) / "created.txt").write_text(created.isoformat())
        return TradierTrackRecord(pre_open=lambda d: {"NQ": got} if d == D else {"NQ": None},
                                  is_trading_day=lambda d: d.weekday() < 5,
                                  session_close=lambda d: datetime(d.year, d.month, d.day, 21, tzinfo=UTC),
                                  store_dir=Path(tmp), clock=lambda: now, defer=defer, missed_why=missed_why)

    def plan(self, tmp):
        return json.loads((Path(tmp) / "sessions" / f"{D}_NQ.json").read_text(encoding="utf-8"))["plan"]

    def test_local_only_route_and_nothing_public(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self.comp(tmp, inp(), utc(15, 5))
            self.assertEqual(list(c.routes()), ["/api/trackrecord-tradier"])
            self.assertEqual((c.mirror(), c.build_static(Path(tmp), Path(tmp)), c.backtest()), ([], {}, {}))

    def test_a_live_freeze_on_this_pc(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self.comp(tmp, inp(), utc(15, 5))
            self.assertIn(f"{D}_NQ frozen", c.tick())
            p = self.plan(tmp)
            self.assertEqual((p["frozen_from"], p.get("rebuilt")), ("pc", None))
            self.assertTrue((Path(tmp) / "pastes" / f"{D}_NQ.txt").exists())   # kept for the level-reaction study
            self.assertEqual(c.payload()["counts"], {"cloud": 0, "pc": 1, "rebuilt": 0, "backfilled": 0, "missed": 4})   # 8-11 Dec: no data, after SINCE

    def test_a_late_pc_freeze_is_rebuilt_and_before_the_record_existed_backfilled(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self.comp(tmp, inp(), utc(17, 0, date(2026, 12, 15)), created=date(2026, 12, 15))
            c.tick()
            p = self.plan(tmp)
            self.assertEqual((p["rebuilt"]["late"], p["rebuilt"]["backfilled"]), (True, True))
            self.assertEqual(c.payload()["counts"]["backfilled"], 1)

    def test_a_cloud_capture_sealed_in_time_counts_live_though_frozen_late(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self.comp(tmp, inp(frm="cloud", seal=SEAL), utc(19, 0))       # the PC came back at 2 PM ET
            c.tick()
            p = self.plan(tmp)
            self.assertNotIn("rebuilt", p)
            self.assertEqual(c.payload()["counts"]["cloud"], 1)
            self.assertFalse(rebuilt({"session": D.isoformat(), "plan": p}))

    def test_a_seal_after_the_live_window_or_none_is_rebuilt(self):
        late = dict(SEAL, uploaded_at=utc(16, 1).isoformat())                 # 11:01 AM ET
        for seal in (late, None):
            with tempfile.TemporaryDirectory() as tmp:
                c = self.comp(tmp, inp(frm="cloud", seal=seal), utc(19, 0))
                c.tick()
                self.assertTrue(self.plan(tmp)["rebuilt"]["late"])
        self.assertTrue(sealed_in_time(D, dict(SEAL, uploaded_at=utc(16, 0).isoformat())))   # 11:00 AM ET: still in
        self.assertFalse(sealed_in_time(D, late))

    def test_waits_while_deferred_neither_frozen_nor_missed(self):
        with tempfile.TemporaryDirectory() as tmp:
            wait = {"on": True}
            c = self.comp(tmp, None, utc(15, 5), defer=lambda d: wait["on"], missed_why=lambda d, m: "why")
            (Path(tmp) / "sessions").mkdir(parents=True)
            (Path(tmp) / "sessions" / "2026-12-11_NQ.json").write_text(json.dumps(
                {"session": "2026-12-11", "market": "NQ", "status": "graded", "plan": {"frozen_at": "x"}, "outcome": {}}))
            self.assertNotIn(f"{D}_NQ missed", c.tick())
            self.assertFalse((Path(tmp) / "sessions" / f"{D}_NQ.json").exists())
            wait["on"] = False
            self.assertIn(f"{D}_NQ missed", c.tick())
            s = json.loads((Path(tmp) / "sessions" / f"{D}_NQ.json").read_text())
            self.assertEqual(s["why"], "why")


def outcome(em, cw=None, bias=None):
    return {"em_close": em, "cw": cw, "pw": None, "bias_hit": bias}


HELD, BROKE = {"touched": True, "held": True}, {"touched": True, "held": False}


class Paired(unittest.TestCase):
    def setUp(self):
        self.defn = definition()[0]

    def test_point_differences_by_hand_and_too_few(self):
        pairs = [("2026-12-14", outcome(True, HELD, True), outcome(False, BROKE, False)),
                 ("2026-12-14", outcome(True, None, None), outcome(True, HELD, True)),
                 ("2026-12-15", outcome(False, HELD, False), outcome(True, None, True))]
        got = paired_stats(pairs, self.defn, roll_week=lambda d: d == date(2026, 12, 15))
        m = got["measures"]
        # Tradier em 2/3, OCC 2/3: |2/3 - 0.6827| - |2/3 - 0.6827| = 0
        self.assertAlmostEqual(m["em_calibration"]["diff"], 0.0)
        self.assertAlmostEqual(m["walls_held"]["diff"], 2 / 2 - 1 / 2)        # Tradier 2 of 2 touches, OCC 1 of 2
        self.assertAlmostEqual(m["bias_right"]["diff"], 1 / 2 - 2 / 3)        # Tradier 1 of 2 calls, OCC 2 of 3
        self.assertEqual((got["n"], got["days"], got["roll_week_pairs"], got["status"]), (3, 2, 1, "few"))
        self.assertEqual(m["walls_held"]["verdict"], "too few (3 of 20 pairs)")
        self.assertEqual(paired_stats(pairs, self.defn, lambda d: False)["measures"],
                         paired_stats(pairs, self.defn, lambda d: False)["measures"])   # the fixed seed

    def test_holm_at_twenty_pairs(self):
        day = lambda i: (date(2026, 12, 14) + timedelta(days=i)).isoformat()
        pairs = [(day(i), outcome(i % 3 != 0, HELD, None), outcome(i % 3 != 0, BROKE, None)) for i in range(20)]
        got = paired_stats(pairs, self.defn, lambda d: False)
        self.assertEqual(got["status"], "tested")
        self.assertEqual(got["measures"]["walls_held"]["verdict"], "the real chain grades better")
        self.assertEqual(got["measures"]["em_calibration"]["verdict"], "no difference found")
        self.assertEqual(got["measures"]["bias_right"]["verdict"], "not computable")

    def test_the_definition_was_written_first(self):
        d, h = definition()
        self.assertTrue(d["written_before_any_result"])
        self.assertEqual((d["bootstrap"]["seed"], d["test"]["min_pairs"], len(h)), (20261212, 20, 12))


class FakeApi:
    """The private repo's contents API, in memory."""
    def __init__(self):
        self.files, self.calls, self.branch = {}, [], False

    def run(self, args):
        self.calls.append(args)
        assert args[0] == "api" and args[3].startswith("repos/WSEVwevx/gex-pro-data/"), args
        method, path = args[2], args[3].split("/", 3)[3]
        body = json.loads(Path(args[args.index("--input") + 1]).read_text()) if "--input" in args else None
        if path == f"git/ref/heads/{BRANCH}":
            if not self.branch:
                raise RuntimeError("gh: Not Found (HTTP 404)")
            return "{}"
        if path == "git/trees":
            return json.dumps({"sha": "t1"})
        if path == "git/commits":
            assert body["parents"] == []
            return json.dumps({"sha": "c1"})
        if path == "git/refs":
            self.branch = True
            return "{}"
        name = path.split("?")[0][len("contents/"):]
        if method == "GET":
            if name not in self.files:
                raise RuntimeError("gh: Not Found (HTTP 404)")
            b = self.files[name]
            return json.dumps({"sha": blob_sha(b), "content": base64.b64encode(b).decode()})
        b = base64.b64decode(body["content"])
        if name in self.files:
            assert body.get("sha") == blob_sha(self.files[name]), "an update must name the old blob"
        self.files[name] = b
        return json.dumps({"content": {"sha": blob_sha(b)}})


class Backup(unittest.TestCase):
    def test_copies_once_lets_pending_become_graded_and_refuses_any_other_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = Path(tmp) / "trackrecord-tradier"
            (rec / "sessions").mkdir(parents=True)
            (rec / "pastes").mkdir()
            sess = rec / "sessions" / "2026-12-14_NQ.json"
            pend = {"session": "2026-12-14", "status": "pending", "plan": {"ref": 1}}
            sess.write_text(json.dumps(pend))
            (rec / "pastes" / "2026-12-14_NQ.txt").write_text("p")
            (rec / "history.csv").write_text("a\n")
            (rec / "created.txt").write_text("2026-12-12")                     # not a record file: not copied
            api = FakeApi()
            b = RecordBackup(rec, gh=SimpleNamespace(run=api.run), clock=lambda: utc(22, 0).timestamp())
            self.assertEqual(b.run_once(), {"pushed": 3, "refused": 0})
            self.assertTrue(api.branch)
            self.assertEqual(sorted(api.files), ["history.csv", "pastes/2026-12-14_NQ.txt", "sessions/2026-12-14_NQ.json"])
            self.assertEqual(b.run_once(), {"pushed": 0, "refused": 0})        # nothing new
            sess.write_text(json.dumps(dict(pend, status="graded", outcome={"close": 2})))
            (rec / "history.csv").write_text("a\nb\n")
            self.assertEqual(b.run_once(), {"pushed": 2, "refused": 0})
            sess.write_text(json.dumps(dict(pend, status="graded", outcome={"close": 3})))   # a graded file changed
            (rec / "pastes" / "2026-12-14_NQ.txt").write_text("changed")
            self.assertEqual(b.run_once(), {"pushed": 0, "refused": 2})
            self.assertEqual(json.loads(api.files["sessions/2026-12-14_NQ.json"])["outcome"], {"close": 2})
            self.assertEqual(api.files["pastes/2026-12-14_NQ.txt"], b"p")
            self.assertEqual(len(b.status()["refused"]), 2)
            self.assertIsNone(b.status()["error"])

    def test_the_rules(self):
        pend = json.dumps({"status": "pending", "plan": {"a": 1}}).encode()
        self.assertTrue(may_replace("sessions/x.json", pend, json.dumps({"status": "graded", "plan": {"a": 1}}).encode()))
        self.assertFalse(may_replace("sessions/x.json", pend, json.dumps({"status": "graded", "plan": {"a": 2}}).encode()))
        self.assertFalse(may_replace("minutes/x.json", b"1", b"2"))
        self.assertTrue(may_replace("history.csv", b"1", b"2"))


class Audit(unittest.TestCase):
    def run_audit(self, plan):
        rec = {"session": D.isoformat(), "market": "NQ", "status": "pending", "plan": plan, "outcome": None}
        files = {f"sessions/{D}_NQ.json": json.dumps(rec), f"sessions/{D}_ES.json": json.dumps(dict(rec, market="ES")),
                 "history.csv": f"session,market,status\n{D},NQ,pending\n{D},ES,pending\n"}
        g = lambda *a: files.get(a[1].split(":", 1)[1], "") if a[0] == "show" else ""
        return audit.audit_track(sorted(files), "", late_needs_rebuilt=True, src=(g, BRANCH), sealed=True)[3]

    def plan(self, **k):
        return dict({"asof": utc(14, 21).isoformat(), "frozen_at": utc(19, 0).isoformat(), "frozen_from": "cloud"}, **k)

    def test_a_late_cloud_plan_sealed_in_time_passes(self):
        self.assertEqual(self.run_audit(self.plan(cloud_seal=SEAL)), [])

    def test_a_late_cloud_plan_without_a_timely_seal_fails_l2b_and_l2c(self):
        bad = self.run_audit(self.plan())
        self.assertTrue(any(b.startswith("L2b") for b in bad) and any(b.startswith("L2c") for b in bad), bad)
        bad = self.run_audit(self.plan(cloud_seal=dict(SEAL, uploaded_at=utc(14, 0).isoformat())))   # before its data
        self.assertTrue(any(b.startswith("L2c") for b in bad), bad)


class LateStart(unittest.TestCase):
    """The PC off all morning and started at noon (or the next day): the morning's sealed 9:20 AM cloud capture comes
    in with the first pull, a minute after the start. The record must wait for it, not call the morning missed."""
    def cloud(self, tmp, started_at, last_ok):
        from gexpro.cloud_capture import CloudCapture
        c = CloudCapture(Path(tmp) / "c", workers=lambda: {}, gh=SimpleNamespace())
        c.started, c.started_at, c.state["last_ok"] = True, started_at, last_ok.isoformat()
        return c

    def test_the_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            noon = utc(17, 0)
            c = self.cloud(tmp, noon, datetime(2026, 12, 12, 3, 0, tzinfo=UTC))     # last pull: Friday night
            self.assertTrue(components.tradier_defer(c, D, noon + timedelta(seconds=30)))
            c.state["last_ok"] = (noon + timedelta(minutes=1)).isoformat()          # the first pull since the start
            self.assertFalse(components.tradier_defer(c, D, noon + timedelta(minutes=1)))
            c.started_at = utc(13, 0, date(2026, 12, 15))                            # restarted Tuesday morning
            self.assertTrue(components.tradier_defer(c, D, utc(13, 0, date(2026, 12, 15)) + timedelta(seconds=20)))
            self.assertFalse(components.tradier_defer(c, D, utc(13, 30, date(2026, 12, 15))))   # pulls failing 30 min
            c.started_at, c.state["last_ok"] = utc(12, 0), utc(14, 25).isoformat()   # on since 7 AM ET, pulled 9:25
            self.assertTrue(components.tradier_defer(c, D, utc(15, 0)))              # before the open + 30: as before
            self.assertFalse(components.tradier_defer(c, D, utc(15, 51)))            # past the open + HOLD

    def test_end_to_end_the_sealed_capture_is_frozen_live_not_missed(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = {"t": utc(17, 0)}
            got = {"inp": None}                                                      # not imported yet
            c = self.cloud(tmp, now["t"], datetime(2026, 12, 12, 3, 0, tzinfo=UTC))
            rec = TradierTrackRecord(pre_open=lambda d: {"NQ": got["inp"] if d == D else None},
                                     is_trading_day=lambda d: d.weekday() < 5,
                                     session_close=lambda d: datetime(d.year, d.month, d.day, 21, tzinfo=UTC),
                                     store_dir=Path(tmp) / "r", clock=lambda: now["t"],
                                     defer=lambda d: components.tradier_defer(c, d, now["t"]),
                                     missed_why=lambda d, m: "why")
            rec.tick()
            self.assertFalse((Path(tmp) / "r" / "sessions" / f"{D}_NQ.json").exists())
            now["t"] = utc(17, 1)                                                     # the first pull: it is in
            c.state["last_ok"] = now["t"].isoformat()
            got["inp"] = inp(frm="cloud", seal=SEAL)
            self.assertIn(f"{D}_NQ frozen", rec.tick())
            s = json.loads((Path(tmp) / "r" / "sessions" / f"{D}_NQ.json").read_text(encoding="utf-8"))
            self.assertEqual((s["status"], s["plan"]["frozen_from"], s["plan"].get("rebuilt")), ("pending", "cloud", None))


class Wiring(unittest.TestCase):
    def test_off_on_github(self):
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            self.assertFalse(components.tradier_series_on())

    def test_readiness_names_the_next_session_and_both_sources(self):
        cloud = SimpleNamespace(tradier_ok_at=lambda: None, state={"runs": {"failed_in_a_row": 3, "newest": "x"}})
        txt = components.tradier_readiness(cloud, now=datetime(2026, 12, 12, 23, 0, tzinfo=UTC))   # Saturday
        self.assertTrue(txt.startswith("next plan, Mon, Dec 14: from this PC's last Tradier calculation"), txt)
        self.assertIn("this PC has run no Tradier pass yet", txt)
        self.assertIn("the last 3 cloud captures failed", txt)
        ok = SimpleNamespace(tradier_ok_at=lambda: datetime(2026, 12, 14, 14, 0, tzinfo=UTC), state={})
        txt = components.tradier_readiness(ok, now=datetime(2026, 12, 14, 14, 5, tzinfo=UTC))
        self.assertIn("next plan, Mon, Dec 14", txt)
        self.assertIn("this PC's Tradier pass works (last 9:00 AM ET)", txt)
        self.assertEqual(marketcal.clock(datetime(2026, 12, 14, 14, 0, tzinfo=UTC)), "9:00 AM")

    def test_readiness_says_failing_only_when_a_pass_failed(self):
        sat = datetime(2026, 12, 13, 3, 45, tzinfo=UTC)                           # Sat 12 Dec 10:45 PM ET
        hour_old = SimpleNamespace(tradier_ok_at=lambda: datetime(2026, 12, 13, 2, 49, tzinfo=UTC),
                                   tradier_error=lambda: None, state={})
        txt = components.tradier_readiness(hour_old, now=sat)                     # passes run hourly in the evening
        self.assertIn("this PC's Tradier pass last worked Sat, Dec 12 9:49 PM ET", txt)
        self.assertNotIn("not working", txt)
        failing = SimpleNamespace(tradier_ok_at=lambda: datetime(2026, 12, 13, 2, 49, tzinfo=UTC),
                                  tradier_error=lambda: "HTTP 401: Tradier refused the key", state={})
        self.assertIn("this PC's Tradier pass is failing now (HTTP 401: Tradier refused the key); last worked Sat, Dec 12 "
                      "9:49 PM ET", components.tradier_readiness(failing, now=sat))
