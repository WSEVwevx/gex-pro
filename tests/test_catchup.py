"""The catch-up (gexpro/catchup.py) and the weekend test (GEX PRO 1.0, claim 4).

The weekend test: the PC is off from Friday 27 Nov 17:00 ET to Tuesday 1 Dec 14:00 ET (09:00 ET). GitHub saved both
mornings to the `raw` branch (here: a local git repository, no network). LSE (a fake server) now serves Monday's
Greeks; this PC's LSE cache holds Wednesday's (it was on that evening). Expected, written before the first run:
  - Monday and Tuesday are rebuilt for NQ and ES, each from its own save, at the save's time (before 09:30);
  - Monday's smile is Wednesday's moved to Friday's vol level (Friday's Greeks never reached this PC), and says so;
    Tuesday's is Monday's (LSE still serves it); nothing stamped after either 09:30 is used;
  - the smile track record freezes both, marks them rebuilt, grades Monday from its final bar, keeps Tuesday pending,
    and counts them apart from live days;
  - a day with no save stays missed, with that reason; a day this PC already has is left alone."""
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import verify_smile as V  # noqa: E402

from gexpro import catchup, rawsave  # noqa: E402
from gexpro.context import pre_open  # noqa: E402
from gexsys import config as cfgmod, marketcal  # noqa: E402
from gexsys.providers import lse  # noqa: E402
from gexsys.storage import SnapshotStore  # noqa: E402
from tests.test_verify_smile import chart, occ_text, trading_days  # noqa: E402
from trackrecord.smile_series import SmileTrackRecord  # noqa: E402

NY = marketcal.NY
MON, TUE, FRI, WED = date(2026, 11, 30), date(2026, 12, 1), date(2026, 11, 27), date(2026, 11, 25)
NOW = datetime(2026, 12, 1, 19, 0, tzinfo=timezone.utc)                 # Tue 14:00 ET: the PC comes back
SAVE = {MON: datetime(2026, 11, 30, 13, 0, tzinfo=timezone.utc), TUE: datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc)}
GREEKS = {WED: "2026-11-25 21:30:00", MON: "2026-11-30 21:30:00"}


def market(last: date, seed: int) -> dict:
    """tests/test_verify_smile.py's synthetic market, with closes up to `last` (the vol date of the next morning)."""
    rnd = random.Random(seed)
    days = trading_days(date(2026, 11, 2), last)
    raw = {n: chart({d: v * (1 + 0.01 * (i % 3)) for i, d in enumerate(days)},
                    tz="America/Chicago" if n == "VIX" else "America/New_York")
           for n, v in (("VIX1D", 14.5), ("VIX9D", 15.2), ("VIX", 16.1), ("VIX3M", 17.4), ("VXN", 20.3))}
    raw["^GSPC_1mo"] = chart({d: 7300.0 for d in days})
    for sym, px in (("^GSPC", 7300.0), ("SPY", 730.5), ("^NDX", 26700.0), ("QQQ", 650.2)):
        meta = json.loads(chart({last: px}, price=px, prev=px))
        meta["chart"]["result"][0]["meta"]["regularMarketTime"] = int(marketcal.rth_close_dt(last).timestamp())
        raw[sym] = json.dumps(meta).encode()
    raw["occ_SPX"] = occ_text("SPX", ("SPX", "SPXW"), 7300.0, 25, rnd)
    raw["occ_SPY"] = occ_text("SPY", ("SPY",), 730.5, 2.5, rnd)
    raw["occ_NDX"] = occ_text("NDX", ("NDX", "NDXP"), 26700.0, 100, rnd)
    raw["occ_QQQ"] = occ_text("QQQ", ("QQQ",), 650.2, 2.5, rnd)
    return raw


def as_saved(raw: dict) -> dict:
    """market() keys -> the morning save's input names (gexpro/rawsave.py)."""
    out = {f"occ_{s}": raw[f"occ_{s}"] for s in ("NDX", "SPX", "QQQ", "SPY")}
    out.update({f"yvol_{n}": raw[n] for n in ("VIX1D", "VIX9D", "VIX", "VIX3M", "VXN")})
    out.update({"price_NDX": raw["^NDX"], "price_SPX": raw["^GSPC"], "price_QQQ": raw["QQQ"], "price_SPY": raw["SPY"]})
    return out


def git(cwd, *a):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)


def raw_repo(path: Path, mornings: dict) -> None:
    """A git repository with a `raw` branch laid out as rawsave writes it."""
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q", "-b", "raw")
    git(path, "config", "user.email", "test@example.invalid")
    git(path, "config", "user.name", "test")
    for d, (at, files) in mornings.items():
        folder = path / "days" / d.isoformat() / f"{at:%H%M%S}Z"
        folder.mkdir(parents=True)
        man = {"rules": rawsave.RULES, "session": d.isoformat(), "fetched_at": at.isoformat(), "files": {}}
        for name, url in rawsave.inputs().items():
            (folder / f"{name}.txt").write_bytes(files[name])
            man["files"][name] = {"url": url, "status": 200, "bytes": len(files[name])}
        (folder / "manifest.json").write_text(json.dumps(man, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "saves")


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeLse:
    """LSE now: every root's newest Greeks are Monday's."""

    def __init__(self, rows):
        self.rows, self.urls = rows, []

    def __call__(self, req, timeout=None):
        self.urls.append(req.full_url)
        a = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query).items()}
        rs = self.rows.get(a["underlying"], [])
        off, lim = int(a.get("offset", 0)), int(a["limit"])
        return Resp(json.dumps({"underlying": a["underlying"], "greeks_as_of": GREEKS[MON], "contracts": len(rs),
                                "rows": rs[off:off + lim]}).encode())


class Worker:
    def __init__(self, cfg, store, client):
        self.cfg, self.store = cfg, store
        self.provider = type("P", (), {"lse": client})()
        self.key = f"{cfg.market}-OCCLSE"


class Weekend(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = Path(cls.tmp.name)
        env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_ACTIONS", "GEX_NO_LSE")}
        cls.env = mock.patch.dict(os.environ, env, clear=True)
        cls.env.start()
        mon, tue = market(FRI, 1), market(MON, 2)
        raw_repo(t / "repo", {MON: (SAVE[MON], as_saved(mon)), TUE: (SAVE[TUE], as_saved(tue))})
        ivf_mon, _ = V.ivfs(mon, SAVE[MON])
        ivf_tue, _ = V.ivfs(tue, SAVE[TUE])
        wed_rows = V.synthetic_rows(mon, WED, SAVE[MON], ivf_mon, 11, 0.002)
        mon_rows = V.synthetic_rows(tue, MON, SAVE[TUE], ivf_tue, 12, 0.002)
        cache = t / "lse"
        for root, rows in wed_rows.items():                           # this PC was on on Wednesday evening
            f = cache / "chains" / f"{root}_{WED.isoformat()}.json"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps({"root": root, "session": WED.isoformat(), "landed": True, "rows": rows,
                                     "greeks_as_of": GREEKS[WED], "fetched_at": 0}), encoding="utf-8")
        cls.fake = FakeLse(mon_rows)
        client = lse.LseClient(key="test-key", opener=cls.fake, clock=lambda: NOW.timestamp(), sleep=lambda s: None,
                               cache_dir=str(cache))
        cls.store = SnapshotStore(str(t / "snapshots"))
        cls.workers = {m: Worker(cfgmod.load(ROOT / f"configs/free_{m.lower()}.json"), cls.store, client)
                       for m in ("NQ", "ES")}
        cls.catch = catchup.CatchUpComponent(workers=lambda: cls.workers, raw=catchup.RawBranch(t / "repo", "raw"),
                                             clock=lambda: NOW, fetch=False)
        cls.state = cls.catch.run()
        gex = type("G", (), {"workers": cls.workers})()

        class Prices:
            @staticmethod
            def daily(underlying, since=None):
                return {MON.isoformat(): {"open": 7300.0, "high": 7350.0, "low": 7260.0, "close": 7320.0,
                                          "source": "test"}} if underlying in ("SPX", "NDX") else {}
        cls.track = SmileTrackRecord(pre_open=lambda d: pre_open(gex, d, chain="occ+lse"),
                                     is_trading_day=marketcal.is_trading_day,
                                     session_close=lambda d: datetime.combine(d, marketcal.rth_close(d), NY),
                                     store_dir=t / "track", clock=lambda: NOW + timedelta(hours=2), source=Prices)
        cls.changed = cls.track.tick()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        cls.tmp.cleanup()

    def snapshots(self, market):
        out = []
        for f in sorted((self.store.root / f"{market}-OCCLSE").rglob("*.json")):
            if not f.name.endswith(".chain.json"):
                out.append(json.loads(f.read_text(encoding="utf-8")))
        return out

    def test_both_mornings_are_rebuilt_from_their_own_save(self):
        built = {(b["session"], b["market"]): b for b in self.state["built"]}
        self.assertEqual(set(built), {(d.isoformat(), m) for d in (MON, TUE) for m in ("NQ", "ES")}, self.state)
        for m in ("NQ", "ES"):
            snaps = {datetime.fromisoformat(s["asof"]): s for s in self.snapshots(m)}
            self.assertEqual(set(snaps), {SAVE[MON], SAVE[TUE]})
            for at, s in snaps.items():
                self.assertLess(at, marketcal.rth_open_dt(at.astimezone(NY).date()))
                self.assertEqual(s["chain"], "occ+lse")
                self.assertEqual(s["rebuilt"], {"built_at": NOW.isoformat(), "from_save": at.isoformat()})

    def test_mondays_smile_is_wednesdays_moved_and_tuesdays_is_mondays(self):
        for m in ("NQ", "ES"):
            snaps = {datetime.fromisoformat(s["asof"]).date(): s for s in self.snapshots(m)}
            mon_w, tue_w = " ".join(snaps[MON].get("warnings", [])), " ".join(snaps[TUE].get("warnings", []))
            self.assertIn("implied vols of the Nov 25 session", mon_w)
            self.assertIn("Greeks for Nov 27 have not landed; the Nov 25 smile is moved", mon_w)
            self.assertIn("implied vols of the Nov 30 session", tue_w)
            self.assertNotIn("have not landed", tue_w)

    def test_lse_was_asked_only_for_the_chain_endpoint(self):
        self.assertTrue(self.fake.urls)
        self.assertTrue(all("/v3/options/chain?" in u for u in self.fake.urls))

    def test_the_track_record_freezes_both_grades_monday_and_keeps_them_apart(self):
        ss = {(s["session"], s["market"]): s for s in self.track.sessions()}
        for m in ("NQ", "ES"):
            mon, tue = ss[(MON.isoformat(), m)], ss[(TUE.isoformat(), m)]
            self.assertEqual(mon["plan"]["rebuilt"]["from_save"], SAVE[MON].isoformat())
            self.assertEqual(tue["plan"]["rebuilt"]["from_save"], SAVE[TUE].isoformat())
            self.assertLess(datetime.fromisoformat(mon["plan"]["asof"]), marketcal.rth_open_dt(MON))   # lookahead L1
            self.assertEqual(tue["status"], "pending")
        self.assertEqual(ss[(MON.isoformat(), "ES")]["status"], "graded")
        p = self.track.payload()
        self.assertEqual(p["stats"]["ALL"]["sessions"], 0)                  # no live day
        self.assertGreaterEqual(p["stats_rebuilt"]["ALL"]["sessions"], 1)

    def test_a_second_pass_changes_nothing(self):
        before = sorted(str(p) for p in self.store.root.rglob("*.json"))
        self.catch.run()
        self.assertEqual(sorted(str(p) for p in self.store.root.rglob("*.json")), before)

    def test_the_health_row(self):
        self.catch.started = True
        (row,) = self.catch.sources()
        self.assertIsNone(row["error"])
        self.assertIn("last morning rebuilt: 2026-12-01", row["detail"])


class Missed(unittest.TestCase):
    def test_no_save_is_named_and_the_hosted_build_has_no_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            git(t, "init", "-q", "-b", "raw")
            store = SnapshotStore(str(t / "snapshots"))
            w = Worker(cfgmod.load(ROOT / "configs/free_es.json"), store, None)
            c = catchup.CatchUpComponent(workers=lambda: {"ES": w}, raw=catchup.RawBranch(t, "raw"),
                                         clock=lambda: NOW, fetch=False)
            st = c.run()
            self.assertEqual(st["built"], [])
            self.assertEqual(st["missed"]["2026-12-01 ES"], "no morning save before the open on the raw branch")
            self.assertEqual(c.sources(), [])                              # never started: the hosted build

    def test_a_save_after_the_open_is_never_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            late = datetime.combine(MON, time(9, 31), NY).astimezone(timezone.utc)
            raw_repo(t, {MON: (late, as_saved(market(FRI, 3)))})
            self.assertIsNone(catchup.morning_of(catchup.RawBranch(t, "raw"), MON))

    def test_the_saved_opener_refuses_anything_not_saved(self):
        op = catchup.saved_opener({"occ_SPX": b"x"})
        import urllib.request
        url = rawsave.inputs()["occ_SPX"]
        self.assertEqual(op(urllib.request.Request(url)).read(), b"x")
        with self.assertRaises(OSError):
            op(urllib.request.Request(rawsave.inputs()["occ_NDX"]))
        with self.assertRaises(OSError):
            op(urllib.request.Request("https://example.invalid/"))


class PreOpenWindow(unittest.TestCase):
    def test_the_previous_mornings_snapshot_never_plans_today(self):
        # bug found by the weekend test (2026-11-29): the 30-hour window reached the previous session's 08:00 ET
        # snapshot, so a PC that woke after the open planned Tuesday from Monday's data
        with tempfile.TemporaryDirectory() as tmp:
            store = SnapshotStore(tmp)
            w = Worker(cfgmod.load(ROOT / "configs/free_es.json"), store, None)
            w.key = "ES-OCC"
            summ = {"asof": SAVE[MON].isoformat(), "status": "OK", "ref_price": 7300.0, "underlying": "SPX",
                    "extras": {"expected_move": {"daily_points": 60.0}}, "backup": None}
            store.save("ES-OCC", summ)
            gex = type("G", (), {"workers": {"ES": w}})()
            self.assertIsNotNone(pre_open(gex, MON)["ES"])                  # Monday's own morning: used
            self.assertIsNone(pre_open(gex, TUE)["ES"])                     # Tuesday: not from Monday's morning
            self.assertFalse(catchup.has_morning(Path(tmp), "ES", TUE))

    def test_a_snapshot_from_the_session_never_enters_its_plan(self):
        # defect 18: live levels (from 09:30 on) must never write into a graded plan; the newest snapshot before
        # 09:30 ET wins, even when a later one (09:30:00 exactly, 10:00, or a live occ+lse one) is newer
        with tempfile.TemporaryDirectory() as tmp:
            store = SnapshotStore(tmp)
            w = Worker(cfgmod.load(ROOT / "configs/free_es.json"), store, None)
            w.key = "ES-OCC"
            base = {"status": "OK", "underlying": "SPX", "extras": {"expected_move": {"daily_points": 60.0}}, "backup": None}
            for at, ref in ((datetime(2026, 12, 1, 14, 29, 59, tzinfo=timezone.utc), 7300.0),     # 09:29:59 ET
                            (datetime(2026, 12, 1, 14, 30, 0, tzinfo=timezone.utc), 7400.0),      # 09:30:00 ET
                            (datetime(2026, 12, 1, 15, 0, 0, tzinfo=timezone.utc), 7500.0)):      # 10:00 ET
                store.save("ES-OCC", dict(base, asof=at.isoformat(), ref_price=ref))
                late = at + timedelta(milliseconds=1)                                # files are named by time
                store.save("ES-OCC", dict(base, asof=late.isoformat(), ref_price=ref + 1, chain="occ+lse", backup="x"))
            gex = type("G", (), {"workers": {"ES": w}})()
            self.assertEqual(pre_open(gex, TUE)["ES"]["ref"], 7300.0)
            self.assertEqual(pre_open(gex, TUE, chain="occ+lse")["ES"]["ref"], 7301.0)

    def test_a_main_record_miss_with_only_estimates_says_so(self):
        # defect 37 (2 Dec): the main record grades full chains only; with nothing but estimates saved before the
        # open, its missed day names that, not the app's uptime
        from gexpro.context import estimates_only
        from trackrecord.component import TrackRecordComponent
        with tempfile.TemporaryDirectory() as tmp:
            store = SnapshotStore(tmp)
            w = Worker(cfgmod.load(ROOT / "configs/free_es.json"), store, None)
            w.key = "ES-OCC"
            gex = type("G", (), {"workers": {"ES": w}})()
            self.assertIsNone(estimates_only(gex, TUE, "ES"))                     # nothing saved: not this reason
            base = {"status": "OK", "underlying": "SPX", "extras": {"expected_move": {"daily_points": 60.0}}}
            store.save("ES-OCC", dict(base, asof=SAVE[TUE].isoformat(), ref_price=7300.0, chain="occ+lse", backup="x"))
            self.assertIn("only estimates were saved before the open", estimates_only(gex, TUE, "ES"))
            self.assertIsNone(estimates_only(gex, TUE, "NQ"))                     # another market: nothing seen
            track = TrackRecordComponent(pre_open=lambda d: pre_open(gex, d), is_trading_day=marketcal.is_trading_day,
                                         session_close=lambda d: marketcal.rth_close_dt(d), store_dir=Path(tmp) / "tr",
                                         clock=lambda: NOW, source=mock.Mock(),
                                         missed_why=lambda d, m: estimates_only(gex, d, m))
            track.up_since = datetime(2026, 11, 1, tzinfo=timezone.utc)
            track._started = lambda: "2026-11-01"
            track.tick()
            got = {s["session"]: s for s in track.sessions() if s["market"] == "ES"}
            self.assertEqual(got["2026-12-01"]["status"], "missed")
            self.assertIn("full quoted option chains only", got["2026-12-01"]["why"])
            self.assertNotIn("only estimates", got["2026-11-30"]["why"])          # Monday: nothing saved at all
            later = SAVE[TUE] + timedelta(minutes=5)
            store.save("ES-OCC", dict(base, asof=later.isoformat(), ref_price=7301.0, backup=None))
            self.assertIsNone(estimates_only(gex, TUE, "ES"))                     # a full chain was there


if __name__ == "__main__":
    unittest.main()
