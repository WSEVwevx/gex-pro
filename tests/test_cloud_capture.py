"""Tradier captures in the private repo while the PC is off (gexpro/cloud_capture.py; owner, 7 Dec 2026).

The capture times come from marketcal; Tradier runs on GitHub only in the private repo's capture job; the PC pulls each
capture in after checking its SHA-256, never over a file and never beside its own pass; its heartbeat keeps the cloud
quiet while it captures; every cloud column on the heatmap says it is one; the workflows keep keys and data apart."""
import json
import os
import tarfile
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from gexpro import cloud_capture as cc
from gexsys import heatmap, marketcal
from gexsys.providers import tradier

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc


def et(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=marketcal.NY).astimezone(UTC)


class Slots(unittest.TestCase):
    def test_a_full_day(self):
        s = cc.slots(date(2026, 12, 8))
        self.assertEqual(len(s), 29)                                   # 9:20, 9:30 ... 3:45 (26), 4:20, the 5:05 grade
        self.assertEqual(s[0], et(2026, 12, 8, 9, 20))
        self.assertEqual(s[1], et(2026, 12, 8, 9, 30))
        self.assertEqual(s[-3], et(2026, 12, 8, 15, 45))
        self.assertEqual(s[-2], et(2026, 12, 8, 16, 20))
        self.assertEqual(s[-1], et(2026, 12, 8, 17, 5))
        self.assertTrue(cc.at_grade(et(2026, 12, 8, 17, 5)) and not cc.at_grade(et(2026, 12, 8, 16, 20)))
        self.assertTrue(all(b - a <= timedelta(minutes=35) for a, b in zip(s[:-1], s[1:-1])))

    def test_an_early_close_and_a_day_off(self):
        s = cc.slots(date(2026, 11, 27))                                # closes 1:00 PM ET (marketcal)
        self.assertEqual(s[-3], et(2026, 11, 27, 12, 45))
        self.assertEqual(s[-2], et(2026, 11, 27, 13, 20))
        self.assertEqual(s[-1], et(2026, 11, 27, 14, 5))                 # the grade, an hour after the early close
        self.assertEqual(len(s), 17)
        self.assertEqual(cc.slots(date(2026, 12, 12)), [])              # Saturday
        self.assertEqual(cc.slots(date(2026, 12, 25)), [])              # Christmas

    def test_the_next_slot_and_the_chain_plan(self):
        self.assertEqual(cc.next_slot(et(2026, 12, 8, 9, 30)), et(2026, 12, 8, 9, 45))     # never the one now
        self.assertEqual(cc.next_slot(et(2026, 12, 8, 9, 29, )), et(2026, 12, 8, 9, 30))
        self.assertEqual(cc.next_slot(et(2026, 12, 11, 17, 0)), et(2026, 12, 11, 17, 5))   # Friday's grade
        self.assertEqual(cc.next_slot(et(2026, 12, 11, 17, 10)), et(2026, 12, 14, 9, 20))  # Friday -> Monday
        self.assertEqual(cc.trigger_plan(et(2026, 12, 8, 9, 40)), (300, int(et(2026, 12, 8, 9, 45).timestamp())))
        self.assertEqual(cc.trigger_plan(et(2026, 12, 11, 17, 10)), (3300, None))          # far away: wait, next link


class GitHubFence(unittest.TestCase):
    def env(self, **kv):
        base = {k: v for k, v in os.environ.items() if k not in ("GITHUB_ACTIONS", "GITHUB_REPOSITORY", "GEX_TRADIER_CLOUD", "GEX_NO_LSE")}
        return mock.patch.dict(os.environ, {**base, **kv}, clear=True)

    def test_only_the_private_repos_capture_job(self):
        with self.env(GITHUB_ACTIONS="true"):
            self.assertIsNotNone(tradier.why_not_here())
        with self.env(GITHUB_ACTIONS="true", GITHUB_REPOSITORY="WSEVwevx/gex-pro", GEX_TRADIER_CLOUD="1"):
            self.assertIsNotNone(tradier.why_not_here())                 # the public repo: never
        with self.env(GITHUB_ACTIONS="true", GITHUB_REPOSITORY="WSEVwevx/gex-pro-data"):
            self.assertIsNotNone(tradier.why_not_here())                 # not asked for
        with self.env(GITHUB_ACTIONS="true", GITHUB_REPOSITORY="WSEVwevx/gex-pro-data", GEX_TRADIER_CLOUD="1"):
            self.assertIsNone(tradier.why_not_here())
        with self.env(GITHUB_ACTIONS="true", GITHUB_REPOSITORY="WSEVwevx/gex-pro-data", GEX_TRADIER_CLOUD="1", GEX_NO_LSE="1"):
            self.assertIsNotNone(tradier.why_not_here())                 # never the hosted build or the archive
        self.assertEqual(tradier.CLOUD_REPO, cc.REPO)

    def test_capture_refuses_anywhere_else(self):
        with self.env(), tempfile.TemporaryDirectory() as tmp, self.assertRaises(RuntimeError):
            cc.capture(Path(tmp))

    def test_each_snapshot_says_it_is_a_cloud_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = cc.CloudStore(tmp).save("NQ-TRADIER", {"asof": "2026-12-08T15:00:01.000001+00:00", "status": "OK"})
            self.assertEqual(json.loads(p.read_text())["capture"], "cloud")


def make_capture(folder: Path, snaps: dict, extra: dict = None) -> None:
    """snaps: {"NQ-TRADIER/20261208/150001_000001": {...}}"""
    for k, v in snaps.items():
        p = folder / "snapshots" / (k + ".json")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(v))
    for k, v in (extra or {}).items():
        p = folder / k
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(v)


class FakeGh:
    """The private repo's releases in a folder: {tag: {name: path}}."""
    def __init__(self, releases: dict, runs: list = (), uploaded: str = "2026-12-08T15:03:00Z"):
        self.releases, self.runs, self.calls, self.uploaded = releases, list(runs), [], uploaded

    def run(self, args):
        self.calls.append(args)
        if args[:2] == ["release", "list"]:
            return "\n".join(self.releases) + "\n"
        if args[:2] == ["run", "list"]:
            return json.dumps(self.runs)
        if args[:2] == ["variable", "set"]:
            return ""
        if args[:2] == ["secret", "list"]:                   # GitHub gives a secret's date, never its value
            return json.dumps([{"name": "TRADIER_KEY", "updatedAt": "2026-12-07T22:42:44Z"}])
        raise AssertionError(args)

    def assets(self, tag):
        r = self.releases.get(tag)
        return None if r is None else {n: 1 for n in r}

    def asset_info(self, tag):
        self.calls.append(["release", "view", tag])
        r = self.releases.get(tag)
        return None if r is None else {n: {"size": 1, "created_at": self.uploaded} for n in r}

    def download(self, tag, name, dest):
        out = Path(dest) / name
        out.write_bytes(Path(self.releases[tag][name]).read_bytes())
        return out


class Pull(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.base = self.t / "gexsys"
        self.now = et(2026, 12, 8, 16, 30)

    def tearDown(self):
        self.tmp.cleanup()

    def capture(self, snaps, started, extra=None, corrupt=False):
        src = self.t / f"cap{started:%H%M%S}"
        make_capture(src, snaps, extra)
        tag, tgz, sha = cc.pack(src, self.t / "out", started)
        if corrupt:
            sha.write_text("0" * 64 + "\n")
        return tag, {tgz.name: tgz, sha.name: sha}

    def comp(self, gh):
        return cc.CloudCapture(self.base, workers=lambda: {}, gh=gh, clock=lambda: self.now.timestamp())

    def test_brings_in_snapshots_checked_and_never_over_the_pcs_own(self):
        snap = lambda t: {"asof": t, "status": "OK", "capture": "cloud", "provider": "TRADIER"}
        tag, files = self.capture({"NQ-TRADIER/20261208/150001_000001": snap("2026-12-08T15:00:01+00:00"),
                                   "ES-TRADIER/20261208/150002_000002": snap("2026-12-08T15:00:02+00:00"),
                                   "NQ-TRADIER/20261208/151500_000003": snap("2026-12-08T15:15:00+00:00")},
                                  et(2026, 12, 8, 10, 0), extra={"tradier_raw/NDX/20261208/100000_1.gz": b"x",
                                                                 "report.json": b"{}"})
        self.assertEqual(tag, "cloud-20261208")
        own = self.base / "snapshots" / "NQ-TRADIER" / "20261208"
        own.mkdir(parents=True)
        (own / "151530_000000.json").write_text('{"mine": 1}')       # the PC's own pass 30 s later: it wins
        gh = FakeGh({tag: files, "2026-12": {}})
        c = self.comp(gh)
        self.assertEqual(c.pull(), {"captures": 1, "snapshots": 2, "raw": 1})
        self.assertTrue((own / "150001_000001.json").exists())
        seal = json.loads((own / "150001_000001.json").read_text())["cloud_seal"]
        tgz = next(p for n, p in files.items() if n.endswith(".tar.gz"))
        self.assertEqual(seal, {"release": "cloud-20261208", "asset": tgz.name, "sha256": cc._sha(tgz),
                                "uploaded_at": "2026-12-08T15:03:00+00:00"})       # GitHub's upload time, UTC
        self.assertFalse((own / "151500_000003.json").exists())
        self.assertTrue((self.base / "snapshots" / "ES-TRADIER" / "20261208" / "150002_000002.json").exists())
        self.assertFalse((self.base / "tradier_raw").exists())         # never mixed with this PC's own responses
        cloud_raw = self.base / "tradier_raw_cloud" / "NDX" / "20261208" / "100000_1.gz"
        self.assertEqual(cloud_raw.read_bytes(), b"x")                 # their own folder, for the tape
        self.assertFalse((self.base / "tradier_raw_cloud" / "report.json").exists())
        self.assertIsNone(c.state["error"])
        self.assertEqual(c.pull(), {"captures": 0, "snapshots": 0, "raw": 0})    # once only
        cloud_raw.write_bytes(b"kept")
        (own / "150001_000001.json").write_text('{"changed": 1}')
        c.state["imported"] = {}
        c.pull()
        self.assertEqual(json.loads((own / "150001_000001.json").read_text()), {"changed": 1})   # never overwritten
        self.assertEqual(cloud_raw.read_bytes(), b"kept")

    def test_a_pull_after_weeks_off_reaches_back_to_its_last_good_pull(self):
        tag, files = self.capture({"NQ-TRADIER/20261116/142100_000001": {"asof": "x", "capture": "cloud"}},
                                  et(2026, 11, 16, 9, 20))
        c = self.comp(FakeGh({tag: files}))
        c.state["last_ok"] = et(2026, 11, 16, 9, 0).isoformat()         # the PC's last good pull, three weeks ago
        self.assertEqual(c.first_day(self.now), date(2026, 11, 15))
        self.assertEqual(c.pull()["captures"], 1)
        self.assertEqual(c.first_day(self.now), date(2026, 11, 28))     # then the usual KEEP_DAYS

    def test_a_bad_checksum_brings_in_nothing_and_says_so(self):
        tag, files = self.capture({"NQ-TRADIER/20261208/150001_000001": {"asof": "x", "capture": "cloud"}},
                                  et(2026, 12, 8, 10, 0), corrupt=True)
        c = self.comp(FakeGh({tag: files}))
        c.pull()
        self.assertIn("SHA-256", c.state["error"])
        self.assertFalse((self.base / "snapshots").exists())

    def test_a_capture_waits_for_its_checksum_and_old_days_are_left(self):
        tag, files = self.capture({"NQ-TRADIER/20261208/150001_000001": {"asof": "x", "capture": "cloud"}},
                                  et(2026, 12, 8, 10, 0))
        files = {n: p for n, p in files.items() if not n.endswith(".sha256")}
        c = self.comp(FakeGh({tag: files, "cloud-20261101": {}}))
        self.assertEqual(c.pull(), {"captures": 0, "snapshots": 0, "raw": 0})
        self.assertNotIn(["release", "view", "cloud-20261101"], c.gh.calls)

    def test_unexpected_members_are_refused(self):
        src = self.t / "evil"
        src.mkdir()
        tgz = self.t / "evil.tar.gz"
        with tarfile.open(tgz, "w:gz") as tf:
            (src / "a").write_text("x")
            tf.add(src / "a", arcname="../outside.json")
        with tarfile.open(tgz) as tf, self.assertRaises(RuntimeError):
            cc.snapshot_members(tf)

    def test_a_snapshot_not_marked_cloud_is_refused(self):
        tag, files = self.capture({"NQ-TRADIER/20261208/150001_000001": {"asof": "x"}}, et(2026, 12, 8, 10, 0))
        c = self.comp(FakeGh({tag: files}))
        c.pull()
        self.assertIn("not marked as a cloud capture", c.state["error"])


class Heartbeat(unittest.TestCase):
    def worker(self, ok):
        return SimpleNamespace(provider=SimpleNamespace(primary=SimpleNamespace(last_ok=ok)))

    def test_keeps_the_cloud_quiet_while_the_pc_captures(self):
        now = et(2026, 12, 8, 10, 0)
        with tempfile.TemporaryDirectory() as tmp:
            gh = FakeGh({})
            ok = now - timedelta(seconds=50)
            ws = {"NQ": self.worker(ok), "ES": self.worker(None)}
            c = cc.CloudCapture(Path(tmp), workers=lambda: ws, gh=gh)
            self.assertTrue(c.heartbeat(now))
            # in the session: the Tradier tier (60 s) + one renewal (3 min) + 3 minutes after the last good pass
            self.assertEqual(gh.calls[-1], ["variable", "set", "PC_ACTIVE_UNTIL", "-R", "WSEVwevx/gex-pro-data",
                                            "--body", str(int(ok.timestamp()) + 420)])
            ws["NQ"] = self.worker(now + timedelta(minutes=1))
            self.assertFalse(c.heartbeat(now + timedelta(minutes=2)))          # at most every 3 minutes
            self.assertTrue(c.heartbeat(now + timedelta(minutes=3)))
            self.assertFalse(c.heartbeat(now + timedelta(minutes=6)))          # same pass, same value: not set again
            ws["NQ"] = self.worker(now - timedelta(minutes=10))                 # Tradier failing here: the cloud takes over
            self.assertFalse(c.heartbeat(now + timedelta(minutes=10)))
            self.assertEqual(len(gh.calls), 2)

    def test_overnight_the_cover_is_the_half_hour_pass_and_the_seal_always_runs(self):
        # 14 Dec 2026: the 9:20 and the 9:30 AM ET captures both ran with the PC on (a 12-minute cover from a pass every
        # 30 minutes). Now the 9:00:40 pass covers to 9:33:40, but never the 9:20 seal.
        ok = et(2026, 12, 14, 9, 0) + timedelta(seconds=40)
        with tempfile.TemporaryDirectory() as tmp:
            gh = FakeGh({})
            c = cc.CloudCapture(Path(tmp), workers=lambda: {"NQ": self.worker(ok)}, gh=gh)
            self.assertTrue(c.heartbeat(ok + timedelta(seconds=20)))
            seal = cc.seal(date(2026, 12, 14))
            self.assertEqual(seal, et(2026, 12, 14, 9, 20))
            self.assertEqual(int(gh.calls[-1][-1]), int(seal.timestamp()) - 1)        # the seal runs, PC on or off
            self.assertTrue(c.heartbeat(et(2026, 12, 14, 9, 21)))
            until = int(gh.calls[-1][-1])
            self.assertEqual(until, int(ok.timestamp()) + 33 * 60)                     # 30-minute cadence + 3 minutes
            self.assertGreater(until, et(2026, 12, 14, 9, 30).timestamp())             # the 9:30 capture is skipped
            # the cover never reaches a later seal either: Friday's last pass before a weekend
            fri = et(2026, 12, 18, 16, 59)
            self.assertLess(cc.CloudCapture(Path(tmp), workers=lambda: {}, gh=FakeGh({})).cover_until(fri, fri),
                            cc.seal(date(2026, 12, 21)).timestamp())

    def test_the_cover_follows_the_pcs_cadence(self):
        self.assertEqual(cc.cover_s("RTH"), 60 + 180 + 180)
        self.assertEqual(cc.cover_s("ETH"), 1800 + 180)
        self.assertEqual(cc.cover_s("CLOSED"), 3600 + 180)
        self.assertEqual(cc.cover_s("HOLIDAY"), 3600 + 180)
        # in the session the PC that stops is replaced at the next capture: the cover is shorter than the gap
        self.assertLess(cc.cover_s("RTH"), cc.EVERY.total_seconds())

    def test_the_last_good_pass_outlives_a_restart_but_never_renews_the_cover(self):
        now = et(2026, 12, 12, 21, 50)
        with tempfile.TemporaryDirectory() as tmp:
            ws = {"NQ": self.worker(now - timedelta(seconds=30))}
            c = cc.CloudCapture(Path(tmp), workers=lambda: ws, gh=FakeGh({}))
            self.assertTrue(c.heartbeat(now))
            c._save()
            after = cc.CloudCapture(Path(tmp), workers=lambda: {"NQ": self.worker(None)}, gh=FakeGh({}))   # restarted
            self.assertEqual(after.tradier_ok_at(), now - timedelta(seconds=30))
            self.assertFalse(after.heartbeat(now + timedelta(seconds=40)))      # no pass of its own yet: no cover

    def test_the_last_pass_error_is_named(self):
        bad = SimpleNamespace(provider=SimpleNamespace(primary=SimpleNamespace(last_ok=None, last_error="HTTP 401: refused")))
        with tempfile.TemporaryDirectory() as tmp:
            c = cc.CloudCapture(Path(tmp), workers=lambda: {"NQ": self.worker(None), "ES": bad}, gh=FakeGh({}))
            self.assertEqual(c.tradier_error(), "HTTP 401: refused")
            self.assertIsNone(cc.CloudCapture(Path(tmp), workers=lambda: {"NQ": self.worker(None)}, gh=FakeGh({})).tradier_error())

    def test_the_page_says_until_when_the_cloud_waits(self):
        now = et(2026, 12, 8, 10, 0)
        with tempfile.TemporaryDirectory() as tmp:
            c = cc.CloudCapture(Path(tmp), workers=lambda: {"NQ": self.worker(now - timedelta(seconds=30))}, gh=FakeGh({}),
                                clock=lambda: now.timestamp())
            c.started = True
            c.heartbeat(now)
            detail = c.sources()[0]["detail"]
            self.assertIn("this PC is capturing (the cloud waits until 10:06 AM ET; the seal 10 minutes before the open "
                          "runs anyway)", detail)
            c.clock = lambda: (now + timedelta(minutes=8)).timestamp()
            self.assertIn("this PC is not capturing now", c.sources()[0]["detail"])


class Pace(unittest.TestCase):
    """Both markets at once on one limiter: 115 a minute with the PC off, the PC's 90 at the seal."""
    def run_capture(self, now):
        seen = {"limiters": [], "threads": set()}

        class P:
            def __init__(self, raw=None, yahoo=None, limiter=None):
                seen["limiters"].append(limiter)
                self.calls = 3

        def run_once(cfg, p, store):
            import threading
            seen["threads"].add(threading.current_thread().name)
            return {"summary": {"asof": now.isoformat(), "status": "OK", "warnings": []}}

        env = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "WSEVwevx/gex-pro-data", "GEX_TRADIER_CLOUD": "1"}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, env), \
                mock.patch.object(tradier, "TradierProvider", P), mock.patch("gexsys.pipeline.run_once", run_once):
            os.environ.pop("GEX_NO_LSE", None)
            rep = cc.capture(Path(tmp), configs=[str(ROOT / "configs" / "free_nq.json"),
                                                 str(ROOT / "configs" / "free_es.json")], now=now)
        return rep, seen

    def test_the_cloud_paces_at_115_and_runs_both_markets_at_once(self):
        rep, seen = self.run_capture(et(2026, 12, 8, 10, 0))
        self.assertEqual(rep["pace_per_min"], 115)
        self.assertEqual(list(rep["markets"]), ["NQ", "ES"])
        self.assertIs(seen["limiters"][0], seen["limiters"][1])                 # one limiter for both
        self.assertAlmostEqual(seen["limiters"][0].interval, 60 / 115)
        self.assertEqual(seen["threads"], {"capture-NQ", "capture-ES"})
        self.assertTrue(all("seconds" in m for m in rep["markets"].values()))

    def test_the_seal_keeps_the_pcs_pace(self):
        rep, seen = self.run_capture(et(2026, 12, 8, 9, 20) + timedelta(seconds=40))
        self.assertEqual(rep["pace_per_min"], 90)
        self.assertTrue(cc.at_seal(et(2026, 12, 8, 9, 31)))                      # started late by GitHub: still 90
        self.assertFalse(cc.at_seal(et(2026, 12, 8, 9, 35)))
        self.assertFalse(cc.at_seal(et(2026, 12, 12, 9, 20)))                   # a Saturday has no seal
        self.assertLess(cc.CLOUD_PER_MIN, 120)                                    # the key's own limit


class Minutes(unittest.TestCase):
    def test_counts_jobs_that_ran_rounded_up(self):
        runs = [{"createdAt": "2026-12-08T15:00:05Z", "startedAt": "2026-12-08T15:00:10Z", "updatedAt": "2026-12-08T15:02:11Z", "conclusion": "success"},
                {"createdAt": "2026-12-08T15:15:05Z", "startedAt": "2026-12-08T15:15:10Z", "updatedAt": "2026-12-08T15:15:13Z", "conclusion": "skipped"},
                {"createdAt": "2026-12-08T15:30:05Z", "startedAt": "2026-12-08T15:30:10Z", "updatedAt": "2026-12-08T15:30:14Z", "conclusion": "success"},
                {"createdAt": "2026-11-30T15:00:05Z", "startedAt": "2026-11-30T15:00:10Z", "updatedAt": "2026-11-30T15:09:10Z", "conclusion": "success"}]
        with tempfile.TemporaryDirectory() as tmp:
            c = cc.CloudCapture(Path(tmp), workers=lambda: {}, gh=FakeGh({}, runs))
            got = c._runs(et(2026, 12, 8, 16, 0))
        # the 4-second success ran and was billed a minute; only a "skipped" job (the PC captures) costs nothing
        self.assertEqual(got, {"month": "2026-12", "started": 3, "captured": 2, "failed": 0, "minutes": 4,
                               "newest": "2026-12-08T15:30:05Z", "failed_in_a_row": 0, "failing_since": None,
                               "pending": False, "at": et(2026, 12, 8, 16, 0).isoformat()})

    def test_failures_in_a_row_are_named_and_counted_apart(self):
        run = lambda c, s, e, k, st="completed": {"createdAt": c, "startedAt": s, "updatedAt": e, "conclusion": k, "status": st}
        runs = [run("2026-12-11T15:00:02Z", "2026-12-11T15:00:10Z", "2026-12-11T15:01:00Z", "failure"),
                run("2026-12-11T14:45:02Z", "2026-12-11T14:45:05Z", "2026-12-11T14:45:08Z", "skipped"),
                run("2026-12-11T14:30:02Z", "2026-12-11T14:30:10Z", "2026-12-11T14:31:00Z", "failure"),
                run("2026-12-11T14:20:02Z", "2026-12-11T14:20:10Z", "2026-12-11T14:21:00Z", "failure"),
                run("2026-12-08T14:20:02Z", "2026-12-08T14:20:10Z", "2026-12-08T14:22:00Z", "success")]
        with tempfile.TemporaryDirectory() as tmp:
            c = cc.CloudCapture(Path(tmp), workers=lambda: {}, gh=FakeGh({}, runs))
            c.started = True
            c.pull(et(2026, 12, 11, 10, 5))
            c._now = lambda: et(2026, 12, 11, 10, 6)
            got, row = c.state["runs"], c.sources()[0]
        self.assertEqual((got["captured"], got["failed"], got["minutes"]), (1, 3, 5))
        self.assertEqual((got["failed_in_a_row"], got["failing_since"]), (3, "2026-12-11T14:20:02Z"))
        self.assertIn("the last 3 cloud captures failed, since Fri, Dec 11 9:20 AM ET", row["error"])
        self.assertIn("1 capture and 3 failed runs used about 5 of 2,000 free minutes", row["detail"])


class Ready(unittest.TestCase):
    """The Tradier record waits for this before it freezes a morning or calls it missed."""
    def test_ready_once_a_pull_after_the_open_has_run_and_nothing_is_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = cc.CloudCapture(Path(tmp), workers=lambda: {}, gh=FakeGh({}))
            d = date(2026, 12, 14)
            self.assertTrue(c.ready(d))                                  # no cloud capture runs for this PC
            c.started = True
            self.assertFalse(c.ready(d))                                 # never pulled
            c.state["last_ok"] = et(2026, 12, 14, 9, 59).isoformat()
            self.assertFalse(c.ready(d))
            c.state["last_ok"] = et(2026, 12, 14, 10, 0).isoformat()
            self.assertTrue(c.ready(d))
            c.state["runs"] = {"pending": True}                          # a capture still queued or running
            self.assertFalse(c.ready(d))

    def test_caught_up_after_a_pull_since_the_start_or_30_minutes(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = cc.CloudCapture(Path(tmp), workers=lambda: {}, gh=FakeGh({}))
            self.assertTrue(c.caught_up())                                   # no cloud capture runs for this PC
            start = et(2026, 12, 14, 12, 0)
            c.started, c.started_at = True, start
            c.state["last_ok"] = et(2026, 12, 11, 17, 0).isoformat()         # a pull from before this start
            self.assertFalse(c.caught_up(start + timedelta(seconds=30)))
            self.assertTrue(c.caught_up(start + timedelta(minutes=30)))      # pulls that keep failing: not for ever
            c.state["last_ok"] = (start + timedelta(minutes=1)).isoformat()
            self.assertTrue(c.caught_up(start + timedelta(minutes=1)))

    def test_the_minutes_say_when_they_were_counted_and_refresh_on_each_pull(self):
        runs = [{"createdAt": "2026-12-08T15:00:05Z", "startedAt": "2026-12-08T15:00:10Z", "updatedAt": "2026-12-08T15:02:11Z", "conclusion": "success"}]
        with tempfile.TemporaryDirectory() as tmp:
            gh = FakeGh({}, runs)
            c = cc.CloudCapture(Path(tmp), workers=lambda: {}, gh=gh)
            c.started = True
            c.pull(et(2026, 12, 8, 10, 10))
            c._now = lambda: et(2026, 12, 8, 10, 15)
            self.assertIn("1 capture used about 3 of 2,000 free minutes (from run times, counted 10:10 AM ET)", c.sources()[0]["detail"])
            gh.runs.append({"createdAt": "2026-12-08T15:15:05Z", "startedAt": "2026-12-08T15:15:10Z", "updatedAt": "2026-12-08T15:18:00Z", "conclusion": "success"})
            run = gh.run                                        # the release list fails: the minutes still refresh
            gh.run = lambda args: (_ for _ in ()).throw(RuntimeError("gh: 502")) if args[:2] == ["release", "list"] else run(args)
            c.pull(et(2026, 12, 8, 10, 20))
            c._now = lambda: et(2026, 12, 8, 10, 21)
            row = c.sources()[0]
            self.assertIn("2 captures used about 6 of 2,000 free minutes (from run times, counted 10:20 AM ET)", row["detail"])
            self.assertIsNotNone(row["error"])
            gh.run = lambda args: (_ for _ in ()).throw(RuntimeError("gh: 503")) if args[:2] == ["run", "list"] else run(args)
            c.pull(et(2026, 12, 8, 10, 30))                     # the run list fails: captures still come in
            self.assertEqual(c.state["last_ok"], et(2026, 12, 8, 10, 30).isoformat())
            self.assertIn("run list: RuntimeError", c.state["error"])
            self.assertIn("counted 10:20 AM ET", c.sources()[0]["detail"])   # the last count, with its own time

    def test_a_stopped_chain_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = cc.CloudCapture(Path(tmp), workers=lambda: {}, gh=FakeGh({}))
            c.state["runs"] = {"newest": "2026-12-08T14:30:05Z"}                 # 9:30 AM ET
            self.assertIn("has not started a capture since 9:30 AM ET", c.trigger_late(et(2026, 12, 8, 11, 0)))
            self.assertIsNone(c.trigger_late(et(2026, 12, 8, 10, 0)))
            self.assertIsNone(c.trigger_late(et(2026, 12, 12, 11, 0)))            # Saturday


class HeatmapLabel(unittest.TestCase):
    def test_a_cloud_column_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            day = Path(tmp) / "NQ-TRADIER" / "20261208"
            day.mkdir(parents=True)
            heat = {"base": 25000, "w": 10, "v": [1.0, -2.0]}
            for stem, t, cap in (("150000_000000", "2026-12-08T15:00:00+00:00", "cloud"), ("151600_000000", "2026-12-08T15:16:00+00:00", None)):
                s = {"asof": t, "status": "OK", "provider": "TRADIER", "heat": heat}
                if cap:
                    s["capture"] = cap
                (day / f"{stem}.json").write_text(json.dumps(s))
            cols = heatmap.columns_from(day.parent, datetime(2026, 12, 8, tzinfo=UTC), provider="TRADIER")
            srcs = [heatmap.label(c, heatmap.SOURCE_LABEL["TRADIER"]) for c in cols]
        self.assertEqual(srcs, ["GitHub: Tradier cloud capture", "this PC: Tradier full chain"])
        self.assertTrue(all("cloud" not in c for c in cols))


class Recount(unittest.TestCase):
    def test_the_recount_takes_the_pcs_own_pass(self):
        import sys
        sys.path.insert(0, str(ROOT / "tools"))
        import verify_tradier as vt
        with tempfile.TemporaryDirectory() as tmp:
            day = Path(tmp) / "20261208"
            day.mkdir()
            for stem, t, cap in (("150000_000000", "2026-12-08T15:00:00+00:00", None), ("151500_000000", "2026-12-08T15:15:00+00:00", "cloud")):
                (day / f"{stem}.json").write_text(json.dumps({"asof": t, "provider": "TRADIER", "status": "OK", **({"capture": cap} if cap else {})}))
            self.assertEqual(vt.latest_session_snapshot(Path(tmp))["asof"], "2026-12-08T15:00:00+00:00")


class Workflows(unittest.TestCase):
    TRIGGER = (ROOT / ".github" / "workflows" / "capture-trigger.yml").read_text(encoding="utf-8")

    def test_the_public_chain_only_dispatches_the_private_capture(self):
        t = self.TRIGGER
        self.assertIn("gh workflow run capture.yml -R WSEVwevx/gex-pro-data -f slot=", t)
        # the dispatch token cannot read the private repo's default branch (8 Dec: 27 of 44 runs failed on it)
        self.assertIn('-f slot="$slot" --ref main', t)
        self.assertIn("GH_TOKEN: ${{ secrets.CAPTURE_DISPATCH_TOKEN }}", t)
        self.assertIn("python -m gexpro --log-level WARNING cloud-next", t)
        self.assertIn("gh workflow run capture-trigger.yml --ref main", t)
        self.assertIn("cancel-in-progress: false", t)

    def test_no_public_workflow_touches_the_tradier_key_or_capture(self):
        for f in (ROOT / ".github" / "workflows").glob("*.yml"):
            text = f.read_text(encoding="utf-8")
            self.assertNotIn("TRADIER_KEY", text, f.name)
            self.assertNotIn("GEX_TRADIER_CLOUD", text, f.name)
            self.assertNotIn("cloud-capture", text, f.name)


if __name__ == "__main__":
    unittest.main()


class WhyFailing(unittest.TestCase):
    def comp(self, tmp, ok_at):
        c = cc.CloudCapture(Path(tmp), workers=lambda: {}, gh=FakeGh({}, []))
        c.tradier_ok_at = lambda: ok_at
        c.state["secret_at"] = "2026-12-07T22:42:44Z"
        return c

    def test_an_old_secret_while_this_pc_works_is_named(self):
        now = datetime(2026, 12, 13, 2, 30, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            c = self.comp(tmp, now - timedelta(minutes=2))
            got = c.why_failing(now, key_changed=datetime(2026, 12, 11, 22, 1, tzinfo=timezone.utc))
            self.assertEqual(got, "this PC's Tradier key works, and the private repo's TRADIER_KEY secret (set Mon, Dec 7 "
                             "5:42 PM ET) is older than this PC's key (changed Fri, Dec 11 5:01 PM ET): the cloud still has "
                             "the old key; the owner updates the secret in WSEVwevx/gex-pro-data's settings")
            # a newer secret, or this PC's pass not working: the run log is the place to look
            got = c.why_failing(now, key_changed=datetime(2026, 12, 6, tzinfo=timezone.utc))
            self.assertEqual(got, "the reason is in the run log of WSEVwevx/gex-pro-data's capture.yml; a refused "
                             "Tradier key fails this PC too, and this PC's key works now")
            c.tradier_ok_at = lambda: None
            self.assertTrue(c.why_failing(now, key_changed=datetime(2026, 12, 11, tzinfo=timezone.utc))
                            .endswith("a refused Tradier key fails this PC too"))

    def test_the_streak_has_its_day(self):
        self.assertEqual(cc.when_et("2026-12-09T14:20:04Z"), "Wed, Dec 9 9:20 AM ET")

    def test_a_fast_failure_counts_and_bills_a_minute(self):
        runs = [{"createdAt": "2026-12-11T21:20:04Z", "startedAt": "2026-12-11T21:20:04Z",
                 "updatedAt": "2026-12-11T21:20:16Z", "conclusion": "failure", "status": "completed"}]
        with tempfile.TemporaryDirectory() as tmp:
            got = cc.CloudCapture(Path(tmp), workers=lambda: {}, gh=FakeGh({}, runs))._runs(et(2026, 12, 12, 16, 0))
        self.assertEqual((got["failed"], got["minutes"], got["failed_in_a_row"]), (1, 1, 1))
