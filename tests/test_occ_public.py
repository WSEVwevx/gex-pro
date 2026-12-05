"""The OCC estimate's public record (notes edge.md 0b; the owner, 4 Dec 2026: "github can grade the public estimate if
thats needed"): written by the hosted build into occ/ of the track-record branch, backfilled from the archive before
its first tick, never touching the main record; this PC keeps a read-only copy from git."""
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from gexpro import context, occ_seed
from gexsys import marketcal
from trackrecord.occ_series import FIRST_PUBLIC, OccMirror, OccPublicRecord

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "stress"))
import lookahead_audit  # noqa: E402

UTC = timezone.utc
BIAS = mock.patch("gexpro.context.bias.compute", return_value={"bias": "Neutral", "confidence": "Low"})
SEED_BIAS = mock.patch("gexpro.occ_seed.bias.compute", return_value={"bias": "Neutral", "confidence": "Low"})
PINE = mock.patch("gexsys.export.pine_payload", side_effect=lambda s, m, *a, **k: f"GEX1;mkt={m};ts={s['asof']};END")


def snap(asof, chain="occ+vix", **kw):
    s = {"asof": asof, "status": "OK", "backup": "estimate", "chain": chain, "source": "occ+vix", "ref_price": 26000.0,
         "underlying": "NDX", "regime": "POSITIVE", "net": 1e9, "zero_gamma": {"price": 25800.0},
         "call_wall": {"price": 26500.0}, "put_wall": {"price": 25500.0}, "abs_gamma": {"price": 26000.0},
         "extras": {"expected_move": {"daily_points": 300.0, "daily_iv": 0.2}}}
    s.update(kw)
    if chain is None:
        del s["chain"]
    return s


def at(d, hh, mm=0):
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=marketcal.NY).astimezone(UTC).isoformat()


class FakeArchive:
    def __init__(self, files):                       # {(day iso, name): dict}
        self.files = files

    def days(self):
        return sorted({d for d, _ in self.files})

    def json(self, d, name):
        return self.files.get((d.isoformat(), name))


CFG = SimpleNamespace(market="NQ", source="occ", method="m")
CFGS = [CFG]
D1, D2, D3 = date(2026, 11, 25), date(2026, 11, 27), date(2026, 11, 30)       # 27 Nov: 13:00 close
BARS = {"bars": [[int(datetime.fromisoformat(at(D1, 9, 30)).timestamp()) + 60 * i, 26000 + i, 26001 + i, 25999 + i,
                  26000.5 + i, 1] for i in range(395)]}


def archive():
    return FakeArchive({
        ("2026-11-25", "NQ-open-estimate.json"): snap(at(D1, 9, 28), chain=None),          # before the chain key
        ("2026-11-25", "NQ-close-estimate.json"): snap(at(D1, 15, 59), chain=None, zero_gamma={"price": 25900.0}),
        ("2026-11-25", "NQF-1m.json"): BARS,
        ("2026-11-27", "NQ-open-estimate.json"): snap(at(D2, 7, 41), chain=None),
        ("2026-11-30", "NQ-open-estimate.json"): snap(at(D3, 9, 29)),
    })


class Series(unittest.TestCase):
    def test_what_counts_as_the_occ_estimate(self):
        self.assertTrue(occ_seed.in_series(snap("x")))
        self.assertTrue(occ_seed.in_series(snap("x", chain=None)))                   # 25 and 27 Nov: no chain key
        self.assertFalse(occ_seed.in_series(snap("x", chain=None, backup=None)))     # not an estimate
        self.assertFalse(occ_seed.in_series(snap("x", chain="occ+lse")))             # the smile: local only
        self.assertFalse(occ_seed.in_series(snap("x", smile={"fit": 1})))
        self.assertFalse(occ_seed.in_series(snap("x", chain=None, source="cboe:delayed")))
        self.assertFalse(occ_seed.in_series(None))

    def test_live_pre_open_takes_both_forms_never_the_smile(self):
        g = lambda files: SimpleNamespace(workers={"w": SimpleNamespace(cfg=SimpleNamespace(market="NQ"), store=None, key="k")})
        for s, want in ((snap(at(D3, 9, 0)), True), (snap(at(D3, 9, 0), chain=None), True),
                        (snap(at(D3, 9, 0), chain="occ+lse"), False), (snap(at(D3, 9, 0), smile={"x": 1}), False)):
            with BIAS, mock.patch.object(context, "_before_open", return_value=[(datetime.fromisoformat(s["asof"]), s)]), \
                    mock.patch.object(context, "open_paste", return_value="P"):
                got = context.pre_open(g({}), D3, chain="occ+vix")["NQ"]
            self.assertEqual(bool(got), want, s.get("chain"))


class Backfill(unittest.TestCase):
    def entries(self, have=()):
        with SEED_BIAS, PINE:
            return {(e["session"], e["market"]): e for e in
                    occ_seed.entries(CFGS, set(have), datetime(2026, 12, 5, 6, tzinfo=UTC), arc=archive())}

    def test_every_trading_day_from_the_first_to_the_newest_archived(self):
        e = self.entries()
        self.assertEqual(sorted(e), [("2026-11-25", "NQ"), ("2026-11-27", "NQ"), ("2026-11-30", "NQ")])   # 26 Nov: holiday
        self.assertEqual(sorted(self.entries({"2026-11-27_NQ"})), [("2026-11-25", "NQ"), ("2026-11-30", "NQ")])

    def test_a_seeded_plan_is_labelled_and_flagged(self):
        e = self.entries()
        inp = e[("2026-11-25", "NQ")]["inp"]
        self.assertEqual((inp["chain"], inp["early_close"], inp["rebuilt"]["from"], inp["rebuilt"]["late"]),
                         ("occ+vix", False, "archive open-estimate", True))
        self.assertEqual(inp["rebuilt"]["snapshot_asof"], at(D1, 9, 28))
        self.assertTrue(e[("2026-11-27", "NQ")]["inp"]["early_close"])
        self.assertEqual(len(e[("2026-11-25", "NQ")]["bars"]), 390)                  # the cash session only
        self.assertEqual(e[("2026-11-25", "NQ")]["bars"][0][0], 0)

    def test_the_seeded_paste_is_open_paste_for_the_same_snapshots(self):
        e = self.entries()
        s30 = archive().json(D3, "NQ-open-estimate.json")
        with tempfile.TemporaryDirectory() as tmp, PINE:
            folder = Path(tmp) / "k"
            for d, name in (("2026-11-25", "NQ-close-estimate.json"), ("2026-11-30", "NQ-open-estimate.json")):
                s = archive().files[(d, name)]
                t = datetime.fromisoformat(s["asof"])
                f = folder / t.strftime("%Y%m%d") / t.strftime("%H%M%S_%f.json")
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps(s), encoding="utf-8")
            w = SimpleNamespace(cfg=CFG, store=SimpleNamespace(root=Path(tmp)), key="k")
            live = context.open_paste(w, s30, D3, marketcal.rth_open_dt(D3))
        seeded = e[("2026-11-30", "NQ")]["inp"]["paste"]
        self.assertEqual(seeded, live)
        self.assertIn("H=20261125:25900.0:26500.0:25500.0;", seeded)                 # the 25 Nov close-estimate
        self.assertEqual(e[("2026-11-30", "NQ")]["inp"]["rebuilt"]["h_from"], ["2026-11-25 close-estimate"])

    def test_a_snapshot_outside_the_live_window_or_series_gives_no_plan(self):
        arc = archive()
        arc.files[("2026-11-30", "NQ-open-estimate.json")] = snap(at(D2, 12, 0))      # before 27 Nov's close
        arc.files[("2026-11-27", "NQ-open-estimate.json")] = snap(at(D2, 7, 0), chain="occ+lse")
        with SEED_BIAS, PINE:
            e = {x["session"]: x for x in occ_seed.entries(CFGS, set(), datetime(2026, 12, 5, tzinfo=UTC), arc=arc)}
        self.assertIsNone(e["2026-11-30"]["inp"])
        self.assertIn("outside the plan's pre-open window", e["2026-11-30"]["why"])
        self.assertIn("not the occ+vix estimate", e["2026-11-27"]["why"])


class Daily:
    def __init__(self):
        self.calls = []

    def daily(self, und, since):
        self.calls.append((und, since))
        return {"2026-11-25": {"open": 26000.0, "high": 26200.0, "low": 25900.0, "close": 26100.0, "source": "t"},
                "2026-11-27": {"open": 26100.0, "high": 26300.0, "low": 26000.0, "close": 26250.0, "source": "t"},
                "2026-11-30": {"open": 26250.0, "high": 26400.0, "low": 26100.0, "close": 26300.0, "source": "t"}}


def writer(now, pre=None, seed=None, src=None):
    return OccPublicRecord(pre_open=pre or (lambda d: {"NQ": None}), is_trading_day=marketcal.is_trading_day,
                           session_close=marketcal.rth_close_dt, clock=lambda: now, source=src or Daily(),
                           store_dir=Path("never-used"), seed=seed)


def seed_fn(have):
    with SEED_BIAS, PINE:
        return occ_seed.entries(CFGS, have, datetime(2026, 12, 1, 6, tzinfo=UTC), arc=archive())


class Writer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.track, self.data, self.state = (Path(self.tmp.name) / x for x in ("track", "data", "state"))
        main = {"sessions/2026-11-20_NQ.json": '{"status": "graded"}', "history.csv": "session,market\n",
                "pastes/2026-11-20_NQ.txt": "GEX1;END", "minutes/2026-11-20_NQ.json": "{}"}
        for f, text in main.items():
            (self.track / f).parent.mkdir(parents=True, exist_ok=True)
            (self.track / f).write_bytes(text.encode())
        self.main = {f: (self.track / f).read_bytes() for f in main}
        self.env = mock.patch.dict(os.environ, {"GEXPRO_TRACK_DIR": str(self.track)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def occ(self, name):
        return json.loads((self.track / "occ" / name).read_text(encoding="utf-8"))

    def test_backfill_then_tick_and_the_main_record_untouched(self):
        src = Daily()
        live = {"market": "NQ", "underlying": "NDX", "asof": at(D3, 9, 0), "ref": 1.0, "em": 1.0, "chain": "occ+vix"}
        w = writer(datetime(2026, 12, 1, 6, tzinfo=UTC), pre=lambda d: {"NQ": dict(live, asof=at(d, 9, 0))}, seed=seed_fn, src=src)
        self.assertEqual(w.build_static(self.data, self.state), {})
        for f, b in self.main.items():
            self.assertEqual((self.track / f).read_bytes(), b, f)                       # byte for byte
        self.assertEqual(sorted(p.name for p in self.data.iterdir()), ["pastes-occ.json", "trackrecord-occ.json"])
        s25 = self.occ("sessions/2026-11-25_NQ.json")
        self.assertEqual((s25["status"], s25["plan"]["rebuilt"]["from"], s25["outcome"]["close"]),
                         ("graded", "archive open-estimate", 26100.0))
        self.assertEqual(self.occ("sessions/2026-11-30_NQ.json")["plan"]["asof"], at(D3, 9, 29))   # the archive, not .state
        self.assertTrue(self.occ("sessions/2026-11-27_NQ.json")["plan"]["early_close"])
        self.assertEqual(src.calls[0], ("NDX", date(2026, 11, 25)))                   # the backfill: from the first day
        self.assertEqual(self.occ("minutes/2026-11-25_NQ.json")["close_min"], 390)
        self.assertTrue((self.track / "occ" / "pastes" / "2026-11-30_NQ.txt").exists())
        self.assertIn("2026-11-30,NQ,graded", (self.track / "occ" / "history.csv").read_text(encoding="utf-8"))
        p = json.loads((self.data / "trackrecord-occ.json").read_text(encoding="utf-8"))
        self.assertEqual((p["started"], p["early_close"], p["stats"]["ALL"]["sessions"]), (FIRST_PUBLIC, ["2026-11-27"], 0))
        self.assertEqual(p["stats_rebuilt"]["ALL"]["sessions"], 3)                    # rebuilt: counted apart
        # 1 Dec (in the lookback, not archived yet) is frozen by tick from the build's own snapshots, after the backfill
        self.assertFalse((self.track / "occ" / "sessions" / "2026-12-01_NQ.json").exists())    # its 10:00 is not here yet

    def test_a_second_build_seeds_only_what_is_missing(self):
        w = writer(datetime(2026, 12, 1, 6, tzinfo=UTC), seed=seed_fn)
        w.build_static(self.data, self.state)
        before = {p: p.read_bytes() for p in (self.track / "occ").rglob("*") if p.is_file()}
        asked = []
        w2 = writer(datetime(2026, 12, 1, 7, tzinfo=UTC), seed=lambda have: asked.append(set(have)) or seed_fn(have))
        w2.build_static(self.data, self.state)
        self.assertEqual(asked, [{"2026-11-25_NQ", "2026-11-27_NQ", "2026-11-30_NQ"}])
        for p, b in before.items():
            if p.name != "history.csv":
                self.assertEqual(p.read_bytes(), b, p)

    def test_a_failed_backfill_is_named_and_the_live_freeze_still_runs(self):
        def boom(have):
            raise OSError("git fetch failed")
        live = {"market": "NQ", "underlying": "NDX", "asof": at(date(2026, 12, 1), 9, 0), "ref": 1.0, "em": 1.0, "chain": "occ+vix"}
        w = writer(datetime(2026, 12, 1, 15, 5, tzinfo=UTC), pre=lambda d: {"NQ": live if d == date(2026, 12, 1) else None}, seed=boom)
        w.build_static(self.data, self.state)
        self.assertIn("backfill: OSError: git fetch failed", w.sources()[0]["error"])
        self.assertNotIn("rebuilt", self.occ("sessions/2026-12-01_NQ.json")["plan"])    # 10:05 ET: live

    def test_a_session_still_ungraded_three_hours_after_the_close_is_named(self):
        live = {"market": "NQ", "underlying": "NDX", "asof": at(date(2026, 12, 1), 9, 0), "ref": 1.0, "em": 1.0, "chain": "occ+vix"}
        none = type("NoPrices", (), {"daily": lambda self, und, since: {}})()
        pre = lambda d: {"NQ": live if d == date(2026, 12, 1) else None}
        writer(datetime(2026, 12, 1, 15, 5, tzinfo=UTC), pre=pre, src=none).build_static(self.data, self.state)
        late = writer(datetime(2026, 12, 2, 0, 1, tzinfo=UTC), pre=pre, src=none)    # 19:01 ET: close + 3 h 1 min
        late.dir = self.track / "occ"
        self.assertIn("1 session(s) past the close still waiting", late.sources()[0]["error"])
        self.assertEqual(late.sources()[0]["fresh_h"], 120)

    def test_no_track_folder_writes_nothing(self):
        with mock.patch.dict(os.environ, {"GEXPRO_TRACK_DIR": ""}):
            w = writer(datetime(2026, 12, 1, 6, tzinfo=UTC), seed=seed_fn)
            self.assertEqual(w.build_static(self.data, self.state), {})
        self.assertFalse(self.data.exists())
        self.assertFalse((self.track / "occ").exists())
        self.assertEqual(w.routes(), {})


class Mirror(unittest.TestCase):
    def test_read_only_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = {"occ/sessions/2026-11-25_NQ.json": json.dumps({"session": "2026-11-25", "market": "NQ", "status": "graded",
                                                                     "plan": {"rebuilt": {"late": True}}, "outcome": None}).encode(),
                     "occ/history.csv": b"session\n"}
            got = occ_seed.copy_branch(Path(tmp), read=lambda br, want: {f: b for f, b in files.items() if want(f)})
            self.assertEqual(got, {"files": 2, "changed": 2, "newest": "2026-11-25"})
            self.assertEqual(occ_seed.copy_branch(Path(tmp), read=lambda br, want: files)["changed"], 0)
            with self.assertRaises(OSError):
                occ_seed.copy_branch(Path(tmp), read=lambda br, want: {})
            m = OccMirror(copy=lambda dest: occ_seed.copy_branch(dest, read=lambda br, want: files), store_dir=Path(tmp),
                          clock=lambda: datetime(2026, 12, 7, 15, tzinfo=UTC))
            self.assertEqual(list(m.routes()), ["/api/trackrecord-occ"])
            with mock.patch.object(OccMirror, "tick", side_effect=AssertionError("ticked")):
                code, body = m.routes()["/api/trackrecord-occ"]({})
            self.assertEqual((code, body["started"], body["where"]), (200, FIRST_PUBLIC, "github"))
            self.assertEqual(m.tick(), [])
            m.refresh()
            self.assertEqual((m.last["newest"], m.last["error"]), ("2026-11-25", None))
            m.copy = lambda dest: (_ for _ in ()).throw(OSError("offline"))
            m.refresh()
            row = m.sources()[0]
            self.assertIn("offline", row["error"])
            self.assertEqual(row["last_ok"], "2026-12-07T15:00:00+00:00")             # the last good copy is kept
            self.assertEqual(m.build_static(Path(tmp), Path(tmp)), {})


class Audit(unittest.TestCase):
    def test_late_freeze_window(self):
        d = date(2026, 11, 30)
        self.assertFalse(lookahead_audit.late_freeze(d, datetime(2026, 11, 30, 11, 0, tzinfo=marketcal.NY)))
        self.assertTrue(lookahead_audit.late_freeze(d, datetime(2026, 11, 30, 11, 0, 1, tzinfo=marketcal.NY)))
        self.assertTrue(lookahead_audit.late_freeze(d, datetime(2026, 12, 5, 1, 0, tzinfo=UTC)))   # a backfill


if __name__ == "__main__":
    unittest.main()
