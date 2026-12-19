"""Tradier chains while this PC is off: captured on GitHub's servers in the PRIVATE repo, pulled back here.

The owner wants the Tradier data whether the PC is on or not (7 Dec 2026). They allowed Tradier captures in the
private repo while the PC is off (5 Dec 2026). The key is that repo's secret TRADIER_KEY, added by the owner.
Nothing from Tradier goes to the public repo or the site.

How it runs:
  1. The public repo's chain (.github/workflows/capture-trigger.yml) wakes at each capture time (slots(), from
     marketcal) and starts the private repo's capture.yml with that time. It only dispatches: it never sees a key or
     any data. Public runs are free; GitHub's own schedule is unreliable here (cloud.yml notes 1 run of about 70).
  2. capture.yml is skipped, at no cost, while this PC captures: the PC keeps the private repo's variable
     PC_ACTIVE_UNTIL at its last good Tradier pass + its own cadence in that session state + 3 minutes
     (CloudCapture.heartbeat, cover_s), never past the next 9:20 seal (10 minutes before the open), which runs every
     trading day, PC on or off: GitHub's upload time proves the plan's inputs were fixed before the open. Otherwise it
     runs `python -m gexpro cloud-capture` at the newest tested public commit: the same
     pipeline as the PC (gexsys/pipeline.py run_once), every response kept byte for byte (tradier_raw), each
     snapshot marked "capture": "cloud". It uploads one tar.gz per capture, with its SHA-256, to the private
     release cloud-YYYYMMDD (ET day).
  3. This PC (CloudCapture.pull, every 10 minutes) downloads new captures, checks each SHA-256, and copies their
     snapshots into its own Tradier snapshot folders, never over a file and never where it has its own snapshot
     within a minute. The heatmap, the history and the levels' history then cover the time the PC was off, each
     cloud column named "GitHub: Tradier cloud capture". Each imported snapshot gets a "cloud_seal": the release,
     the asset, its SHA-256 and GitHub's own upload time (`createdAt`), the proof a morning plan frozen later from it
     was fixed before the open (trackrecord/tradier_series.py). The capture's raw responses are copied too, into
     tradier_raw_cloud/ (same layout as tradier_raw/, never over a file, never archived again: they are already in
     the private release), so the nightly trade tape finds the contracts of a day the PC was off.
     Each pull scans back to the day before its last good pull, however long the PC was off.

Capture times: 10 minutes before the open (the plan's inputs), every 15 minutes in the session, and 20 minutes after
the close (grading and history). About 28 a day. Each capture asks both markets at once on one limiter: 115 calls a
minute with the PC off (the key allows 120), the PC's own 90 at the seal, when the PC may be passing too; the job then
fits in a billed minute (owner, STOP 1, 14 Dec 2026: "Budget" approved, about 1,240 minutes a month at 100% PC off).
None runs while the PC captures, except the seal.
"""
from __future__ import annotations

import functools
import hashlib
import json
import logging
import math
import re
import tarfile
import tempfile
import threading
import time
from datetime import time as time_of_day
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from gexsys import atomic, marketcal
from gexsys.storage import SnapshotStore

from .tradier_archive import Gh, REPO

log = logging.getLogger(__name__)

PRE_OPEN = timedelta(minutes=10)       # before the open: the plan's inputs
EVERY = timedelta(minutes=15)          # in the session
AFTER_CLOSE = timedelta(minutes=20)    # after the close: history (the 4:00 PM ledger row)
GRADE_AFTER = timedelta(minutes=65)    # the grade: the record takes the daily bar an hour after the close (component.py)
BEAT_S = 3 * 60                        # the PC's heartbeat is renewed at most this often...
MARGIN_S = 3 * 60                      # ...to its last good pass + its cadence + this (cover_s)
CLOUD_PER_MIN = 115                    # the cloud's pace with the PC off: the key allows 120 a minute (X-Ratelimit)
SEAL_PER_MIN = 90                      # at the seal the PC may pass too: its own pace (gexsys/providers/tradier.py)
PULL_S = 10 * 60
KEEP_DAYS = 10                         # releases looked at by each pull
KEY_FILE = Path.home() / ".tradier_key"     # only its date is read here (gexsys/providers/tradier.py reads the key)
MINUTES_FREE = 2000                    # GitHub Free: private repos' Actions minutes a month
CLOUD_LABEL = "GitHub: Tradier cloud capture"
SNAP = re.compile(r"^snapshots/(NQ|ES)-TRADIER/(\d{8})/(\d{6}_\d{6})\.json$")
GRADED = re.compile(r"^graded/trackrecord-tradier/(\d{4}-\d{2}-\d{2})_(NQ|ES)\.json$")
LEDGER_ROWS = re.compile(r"^ledger/((NQ|ES)-TRADIER)/(\d{4}-\d{2}-\d{2})\.jsonl$")
CAPTURE_NAME = re.compile(r"^cloud-(\d{8})-(\d{6})\.tar\.gz$")
RAW = re.compile(r"^tradier_raw/([A-Z]+)/(\d{8})/([\w.-]+)$")
CLOUD_RAW = "tradier_raw_cloud"        # this PC's copy of the captures' raw responses (gexpro/tradier_tape.py reads it)
READY_AFTER = timedelta(minutes=30)    # a pull this long after the open has the 9:20 capture, or it failed
CATCH_UP = timedelta(minutes=30)       # after the app starts, the Tradier record waits this long at most for a pull
RELEASES = 200                         # releases listed per pull: about 8 months of cloud days plus the archive's
PENDING = ("queued", "in_progress", "waiting", "requested", "pending")
FREE_CONFIGS = ("configs/free_nq.json", "configs/free_es.json")
# Overnight ES every 30 minutes (owner, STOP 1, 14 Dec 2026: "Add ES Tradier every 30 min", 6 PM-9 AM ET, in this
# private repo), switched on only once the 1-minute captures are proven on real runs: until then no night slot exists.
OVERNIGHT_ES = False
NIGHT_CONFIGS = ("configs/free_es.json",)
NIGHT_FROM, NIGHT_UNTIL = time_of_day(18, 0), time_of_day(9, 0)   # the owner's window, ET; marketcal says if ES trades
NIGHT_EVERY = timedelta(minutes=30)


# ------------------------------------------------------------------------------------------------- when
def slots(d: date) -> list[datetime]:
    """The capture times of one ET day (UTC-aware), from marketcal: none on a day without a session."""
    if not marketcal.is_trading_day(d):
        return []
    o, c = marketcal.rth_open_dt(d), marketcal.rth_close_dt(d)
    out, t = [o - PRE_OPEN], o
    while t < c:
        out.append(t)
        t += EVERY
    out += [c + AFTER_CLOSE, c + GRADE_AFTER]
    return [x.astimezone(timezone.utc) for x in out]


def night_slots(d: date) -> list[datetime]:
    """ES's overnight captures before trading day d (UTC-aware): every 30 minutes from 6 PM ET to 9 AM ET on every
    night since the previous trading day's close (a weekend's or a holiday's evenings included), where marketcal says
    the futures trade (ETH). None while OVERNIGHT_ES is off."""
    if not OVERNIGHT_ES or not marketcal.is_trading_day(d):
        return []
    t = datetime.combine(marketcal.previous_trading_day(d), NIGHT_FROM, marketcal.NY).astimezone(timezone.utc)
    end = datetime.combine(d, NIGHT_UNTIL, marketcal.NY).astimezone(timezone.utc)
    out = []
    while t <= end:
        h = t.astimezone(marketcal.NY).time()
        if (h >= NIGHT_FROM or h <= NIGHT_UNTIL) and marketcal.session_state(t) == "ETH":
            out.append(t)
        t += NIGHT_EVERY
    return out


def _next_session(x: date) -> date:
    """The first trading day after ET day x (within two weeks)."""
    return next((x + timedelta(days=i) for i in range(1, 15) if marketcal.is_trading_day(x + timedelta(days=i))), x)


def at_night(now: datetime) -> bool:
    """now is one of ES's overnight captures (to 15 minutes after its slot): that capture asks ES only. A night's
    slots belong to the next trading day: this ET day's (its morning) or the next session's (any evening)."""
    x = now.astimezone(marketcal.NY).date()
    return any(t - timedelta(minutes=1) <= now < t + timedelta(minutes=15)
               for day in {x, _next_session(x)} for t in night_slots(day))


def at_grade(now: datetime) -> bool:
    """now is the grade's time: from its slot to 30 minutes after (a late start still grades, and captures nothing)."""
    d = now.astimezone(marketcal.NY).date()
    if not marketcal.is_trading_day(d):
        return False
    g = marketcal.rth_close_dt(d) + GRADE_AFTER
    return g - timedelta(minutes=1) <= now < g + timedelta(minutes=30)


def seal(d: date) -> Optional[datetime]:
    """Day d's seal: the capture 10 minutes before the open (UTC-aware), or None on a day without a session."""
    s = slots(d)
    return s[0] if s else None


def next_seal(now: datetime) -> Optional[datetime]:
    """The first seal after now, within the next two weeks."""
    d0 = now.astimezone(marketcal.NY).date()
    return next((t for i in range(15) if (t := seal(d0 + timedelta(days=i))) and t > now), None)


def at_seal(now: datetime) -> bool:
    """now is from a minute before the day's seal to 5 minutes after its open: the seal's capture (also when GitHub
    starts it late), when the PC may pass too (overnight at :00 and :30, then at the open)."""
    d = now.astimezone(marketcal.NY).date()
    s = seal(d)
    return s is not None and s - timedelta(minutes=1) <= now < marketcal.rth_open_dt(d) + timedelta(minutes=5)


@functools.lru_cache(maxsize=None)
def cover_s(state: str) -> int:
    """How long after its last good Tradier pass the PC still counts as capturing, by that pass's session state: its
    own cadence (the Tradier tier in the session, renewed every BEAT_S; the configs' refresh otherwise) + MARGIN_S."""
    from gexsys import config as cfgmod
    from gexsys.providers.tradier import TIER_RTH_S
    r = cfgmod.load(Path(__file__).resolve().parent.parent / FREE_CONFIGS[0]).refresh
    every = {"RTH": TIER_RTH_S + BEAT_S, "ETH": r.eth_seconds}.get(state, r.closed_seconds)
    return int(every + MARGIN_S)


def next_slot(now: datetime) -> datetime:
    """The first capture time more than 30 seconds after now (within the next two weeks)."""
    d0 = now.astimezone(marketcal.NY).date()
    for i in range(15):
        for t in sorted(set(night_slots(d0 + timedelta(days=i)) + slots(d0 + timedelta(days=i)))):
            if t > now + timedelta(seconds=30):
                return t
    raise RuntimeError("no capture time in the next two weeks")


def trigger_plan(now: datetime, max_wait_s: int = 3300) -> tuple[int, Optional[int]]:
    """(seconds to wait, the slot to start then as unix seconds, or None when the next slot is further than
    max_wait_s: the chain then just waits and starts its next link)."""
    t = next_slot(now)
    wait = (t - now).total_seconds()
    return (max(0, math.ceil(wait)), int(t.timestamp())) if wait <= max_wait_s else (max_wait_s, None)


# ------------------------------------------------------------------------------------------------- the capture (GitHub)
class CloudStore(SnapshotStore):
    """The snapshot store of a cloud capture: every snapshot says where it was made."""
    def save(self, market, summary, raw=None):
        return super().save(market, dict(summary, capture="cloud"), raw)


def capture(out: Path, configs=FREE_CONFIGS, now: Optional[datetime] = None) -> dict:
    """One capture of both markets into out/ (snapshots/, tradier_raw/, report.json). Only in the private repo's
    capture job (gexsys/providers/tradier.py cloud_capture_here). Returns the report."""
    from gexsys import config as cfgmod
    from gexsys.pipeline import run_once
    from gexsys.providers import tradier
    from gexsys.providers.tradier_raw import RawStore
    if not tradier.cloud_capture_here():
        raise RuntimeError("cloud capture runs only in the private repo's capture job")
    from gexsys.providers.base import RateLimiter
    out = Path(out)
    now = now or datetime.now(timezone.utc)
    raw, store = RawStore(out / "tradier_raw"), CloudStore(str(out / "snapshots"))
    if tuple(configs) == FREE_CONFIGS and at_night(now):
        configs = NIGHT_CONFIGS                    # overnight: ES only (the owner's choice)
    pace = SEAL_PER_MIN if at_seal(now) else CLOUD_PER_MIN
    limiter = RateLimiter(pace, burst=5)       # both markets on one limiter: each calculates while the other fetches
    report = {"started": now.isoformat(), "markets": {}, "pace_per_min": pace}
    cfgs = [cfgmod.load(path) for path in configs]

    def one(cfg) -> None:
        p = tradier.TradierProvider(raw=raw, yahoo=tradier.yahoo_price, limiter=limiter)
        t0 = time.monotonic()
        try:
            s = run_once(cfg, p, store)["summary"]
            got = {"asof": s["asof"], "status": s["status"], "calls": p.calls, "warnings": len(s.get("warnings") or [])}
        except Exception as e:                    # noqa: BLE001 - one market's failure must not lose the other
            got = {"error": f"{type(e).__name__}: {str(e)[:200]}", "calls": p.calls}
        report["markets"][cfg.market] = dict(got, seconds=round(time.monotonic() - t0, 1))

    threads = [threading.Thread(target=one, args=(c,), name=f"capture-{c.market}") for c in cfgs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    report["markets"] = {c.market: report["markets"][c.market] for c in cfgs}    # the configs' order, whoever ended first
    report["raw_saved"], report["raw_failed"] = raw.saved, raw.failed
    atomic.write_text(out / "report.json", json.dumps(report, indent=1, sort_keys=True))
    return report


def capture_time(name: str) -> Optional[datetime]:
    """When a capture started (UTC), from its asset name cloud-YYYYMMDD-HHMMSS.tar.gz (ET); None for any other name."""
    m = CAPTURE_NAME.match(name)
    if not m:
        return None
    return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").replace(tzinfo=marketcal.NY).astimezone(timezone.utc)


def _extract_snapshots(tgz: Path, dest: Path) -> int:
    n = 0
    with tarfile.open(tgz) as tf:
        for m, key, day, stem in snapshot_members(tf):
            f = dest / key / day / f"{stem}.json"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(tf.extractfile(m).read())
            n += 1
    return n


def write_ledger(out: Path, now: datetime, markets: list, gh: Optional[Gh] = None,
                 started: Optional[datetime] = None) -> dict:
    """write_ledger_rows, never raising: a capture is packed and uploaded whatever happens to its rows."""
    try:
        return write_ledger_rows(out, now, markets, gh, started)
    except Exception as e:                        # noqa: BLE001 - the capture itself must never be lost
        log.exception("ledger rows")
        return {"rows": 0, "why": f"the rows could not be written ({type(e).__name__}: {str(e)[:160]})"}


def write_ledger_rows(out: Path, now: datetime, markets: list, gh: Optional[Gh] = None,
                      started: Optional[datetime] = None) -> dict:
    """The levels-ledger rows (gexpro/ledger.py, writer "cloud") of every paste slot since the previous capture of
    the same ET day, into out/ledger/{M}-TRADIER/{ledger day}.jsonl, so they leave inside this capture's tar.gz and
    GitHub's upload time seals them. Each row's calculation is the newest at or before its slot (ledger.choose), from
    this capture and the day's earlier ones read back from the release: the previous capture and the seal (the
    mapping frozen with the plan). The slots run to this capture's start (`started`, else now): a slot is written by
    the first capture that started at or after it, once. Only the markets this capture made. The seal writes none (no earlier
    capture that day: the overnight rows are the PC's, or the public OCC estimate's while it is off). Returns
    {"rows": n, "why": None or why none were written}."""
    from . import ledger
    gh = gh or Gh()
    upto = started or now
    tag = f"cloud-{upto.astimezone(marketcal.NY):%Y%m%d}"
    try:
        assets = gh.asset_info(tag) or {}
    except RuntimeError as e:
        return {"rows": 0, "why": f"the day's earlier captures could not be read ({str(e)[:160]})"}
    caps = sorted((t, n) for n in assets if n + ".sha256" in assets and (t := capture_time(n)) and t < upto
                  and not at_grade(t))                  # a grade's tar holds no snapshot
    if not caps:
        return {"rows": 0, "why": "no earlier capture today: the rows start with the next capture"}
    prev = caps[-1][0]
    open_t = marketcal.rth_open_dt(upto.astimezone(marketcal.NY).date())
    want = {caps[-1][1]} | set([n for t, n in caps if t < open_t][-1:])      # the previous capture and the seal
    with tempfile.TemporaryDirectory() as tmp:
        snaps = Path(tmp) / "snapshots"
        try:
            for name in sorted(want):
                tgz = gh.download(tag, name, Path(tmp))
                sha = gh.download(tag, name + ".sha256", Path(tmp)).read_text(encoding="utf-8").split()[0]
                if _sha(tgz) != sha:
                    return {"rows": 0, "why": f"{name}: SHA-256 differs from its .sha256"}
                _extract_snapshots(tgz, snaps)
        except (RuntimeError, OSError, tarfile.TarError) as e:
            return {"rows": 0, "why": f"the day's earlier captures could not be read ({type(e).__name__}: {str(e)[:160]})"}
        for f in (Path(out) / "snapshots").rglob("*.json"):
            dest = snaps / f.relative_to(Path(out) / "snapshots")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(f.read_bytes())
        n = 0
        days = sorted({ledger.ledger_day(prev), ledger.ledger_day(upto)})
        for market in markets:
            key = f"{market}-TRADIER"
            for d in days:
                rows = [ledger.build_row(snaps / key, market, "TRADIER", slot, "cloud", now)
                        for slot in ledger.slots(d) if prev < slot <= upto]
                if rows:
                    ledger.append_rows(Path(out) / "ledger" / key / f"{d.isoformat()}.jsonl", rows)
                    n += len(rows)
    return {"rows": n, "why": None}


def grade(out: Path, now: datetime, gh: Optional[Gh] = None, source=None) -> dict:
    """The Tradier record of today's session, graded in the private repo (owner, STOP 1, 14 Dec 2026: "Grade in the
    private repo"), with trackrecord/tradier_series.py's own code: the plan frozen from the day's 9:20 seal (read back
    from the release, with GitHub's upload time as its cloud_seal, so it counts as live), graded on the session's daily
    bar. Writes out/graded/trackrecord-tradier/{session}_{market}.json; this PC's pull keeps it where it has no file
    of its own for that session (one graded file per session, never rewritten). No paste: the PC adds its own from the
    same snapshot. Returns {"graded": [...], "why": None or why none}."""
    from types import SimpleNamespace

    from gexsys import config as cfgmod
    from gexsys.storage import SnapshotStore
    from trackrecord.tradier_series import TradierTrackRecord
    from .context import pre_open
    gh = gh or Gh()
    d = now.astimezone(marketcal.NY).date()
    tag = f"cloud-{d:%Y%m%d}"
    try:
        assets = gh.asset_info(tag) or {}
        caps = sorted((t, n) for n in assets if n + ".sha256" in assets and (t := capture_time(n))
                      and t < marketcal.rth_open_dt(d))
        if not caps:
            return {"graded": [], "why": "no capture before the open today: nothing sealed to grade"}
        name = caps[-1][1]
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            tgz = gh.download(tag, name, tmp)
            sha = gh.download(tag, name + ".sha256", tmp).read_text(encoding="utf-8").split()[0]
            if _sha(tgz) != sha:
                return {"graded": [], "why": f"{name}: SHA-256 differs from its .sha256"}
            snaps = tmp / "snapshots"
            _extract_snapshots(tgz, snaps)
            seal_ = {"release": tag, "asset": name, "sha256": sha, "uploaded_at": utc_iso(assets[name].get("created_at"))}
            for f in snaps.rglob("*.json"):            # as the pull seals them on this PC
                f.write_text(json.dumps(dict(json.loads(f.read_text(encoding="utf-8")), cloud_seal=seal_)), encoding="utf-8")
            root = Path(__file__).resolve().parent.parent
            store = SnapshotStore(str(snaps))
            workers = {}
            for path in FREE_CONFIGS:
                cfg = cfgmod.load(root / path)
                workers[cfg.market] = SimpleNamespace(cfg=cfg, store=store, key=f"{cfg.market}-TRADIER")
            gex = SimpleNamespace(workers=workers)

            def plan_inputs(day):
                return {m: (dict(i, paste=None) if i else None) for m, i in pre_open(gex, day, chain="tradier").items()}

            rec = TradierTrackRecord(
                pre_open=plan_inputs, is_trading_day=lambda x: x == d,
                session_close=lambda x: datetime.combine(x, marketcal.rth_close(x), marketcal.NY),
                store_dir=tmp / "record", clock=lambda: now, roll_week=marketcal.roll_week,
                **({"source": source} if source is not None else {}))
            rec.save_minutes = lambda: []                 # this PC keeps the minutes; the grade needs the daily bar
            rec.tick()
            graded = []
            for m in workers:
                got = rec._read(rec._path(d, m))
                if got and got.get("status") == "graded":
                    dest = Path(out) / "graded" / "trackrecord-tradier" / f"{d.isoformat()}_{m}.json"
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(json.dumps(dict(got, graded_in="cloud"), indent=1), encoding="utf-8")
                    graded.append(m)
            why = None if graded else "no plan was graded (no Tradier calculation in the seal, or no final daily bar yet)"
            return {"graded": graded, "why": why}
    except (RuntimeError, OSError, ValueError, tarfile.TarError) as e:
        return {"graded": [], "why": f"could not grade ({type(e).__name__}: {str(e)[:160]})"}


def pack(out: Path, dest: Path, started: datetime) -> tuple[str, Path, Path]:
    """(release tag, the tar.gz, its .sha256) of one capture folder."""
    et = started.astimezone(marketcal.NY)
    tag, name = f"cloud-{et:%Y%m%d}", f"cloud-{et:%Y%m%d-%H%M%S}.tar.gz"
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    tgz = dest / name
    with tarfile.open(tgz, "w:gz") as tf:
        for f in sorted(p for p in Path(out).rglob("*") if p.is_file()):
            tf.add(f, arcname=f.relative_to(out).as_posix())
    sha = dest / (name + ".sha256")
    sha.write_text(_sha(tgz) + "\n", encoding="utf-8")
    return tag, tgz, sha


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


# ------------------------------------------------------------------------------------------------- this PC
def snapshot_members(tf: tarfile.TarFile) -> list[tuple[tarfile.TarInfo, str, str, str]]:
    """(member, folder key, ET day folder, stem) of each snapshot in a capture; anything unexpected is refused."""
    out = []
    for m in tf.getmembers():
        if not m.isfile() or m.name.startswith(("/", "\\")) or ".." in Path(m.name).parts:
            raise RuntimeError(f"unexpected member {m.name!r}")
        g = SNAP.match(m.name)
        if g:
            out.append((m, f"{g.group(1)}-TRADIER", g.group(2), g.group(3)))
    return out


def utc_iso(x: Optional[str]) -> Optional[str]:
    """GitHub's "2026-12-07T23:31:03Z" as an ISO time with its zone; None stays None."""
    return datetime.fromisoformat(x.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat() if x else None


def _secs_run(r: dict) -> float:
    return (datetime.fromisoformat(r["updatedAt"].replace("Z", "+00:00"))
            - datetime.fromisoformat(r["startedAt"].replace("Z", "+00:00"))).total_seconds()


def when_et(iso: str) -> str:
    """"Wed 9 Dec 9:20 AM ET" from an ISO time (GitHub's "Z" accepted)."""
    t = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(marketcal.NY)
    return f"{t:%a}, {t:%b} {t.day} {marketcal.clock(t)} ET"


def _ran(r: dict) -> bool:
    """A capture job that ran (and was billed). A skipped one (the PC captures: the job's `if:`) ends "skipped" and
    costs nothing; a failure ran, even one Tradier refused in 12 seconds (12 Dec 2026: 83 such failures were left out
    of the month's count and its minutes by a 20-second rule)."""
    return r.get("conclusion") in ("success", "failure") and bool(r.get("startedAt")) and bool(r.get("updatedAt"))


def _secs(stem: str) -> int:
    return int(stem[0:2]) * 3600 + int(stem[2:4]) * 60 + int(stem[4:6])


def own_within(folder: Path, stem: str, s: int = 60) -> bool:
    """This PC already has a snapshot within s seconds of stem in folder (its own pass wins)."""
    t = _secs(stem)
    return folder.is_dir() and any(abs(_secs(p.stem[:13]) - t) <= s for p in folder.glob("*.json")
                                   if re.match(r"^\d{6}_\d{6}$", p.stem) and p.stem != stem)


class CloudCapture:
    """This PC's side: the heartbeat that keeps the cloud quiet while the PC captures, and the pull that brings the
    cloud's captures in. Runs in the local app with Tradier on (gexsys/providers/tradier.py enabled)."""
    name = "cloud_capture"

    def __init__(self, base: Path, workers: Callable[[], dict], gh: Optional[Gh] = None,
                 clock: Callable[[], float] = time.time):
        self.base = Path(base)
        self.snapshots = self.base / "snapshots"
        self.cloud_raw = self.base / CLOUD_RAW
        self.workers = workers
        self.gh = gh or Gh()
        self.clock = clock
        self.state_path = self.base / "cloud_capture.json"
        self.state = self._load()
        self.started = False
        self.started_at: Optional[datetime] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"imported": {}, "last_pull": None, "last_ok": None, "error": None, "beat_at": None,
                    "beat_error": None, "runs": None}

    def _save(self) -> None:
        atomic.write_text(self.state_path, json.dumps(self.state, indent=1, sort_keys=True))

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), timezone.utc)

    # -------------------------------------------------------------------------------- heartbeat
    def _providers(self) -> list:
        return [p for w in (self.workers() or {}).values()
                if (p := getattr(getattr(w, "provider", None), "primary", None)) is not None]

    def _live_ok(self) -> Optional[datetime]:
        """The newest successful Tradier pass of any market since this app started (what the heartbeat trusts)."""
        ts = [t for p in self._providers() if isinstance(t := getattr(p, "last_ok", None), datetime)]
        return max(ts, default=None)

    def tradier_ok_at(self) -> Optional[datetime]:
        """The newest successful Tradier pass of any market on this PC, kept across restarts (the state file): just
        after a restart the page said "not working" until the next pass, an hour away in the evening (12 Dec 2026)."""
        live, saved = self._live_ok(), self.state.get("tradier_ok_at")
        saved = datetime.fromisoformat(saved) if saved else None
        return max((t for t in (live, saved) if t), default=None)

    def tradier_error(self) -> Optional[str]:
        """Why this PC's last Tradier pass failed, when a market's newest pass failed; else None."""
        return next((str(e) for p in self._providers() if (e := getattr(p, "last_error", None))), None)

    def cover_until(self, ok: datetime, now: datetime) -> int:
        """PC_ACTIVE_UNTIL for a last good pass at ok: ok + cover_s(its session state), never at or past the next seal
        (it runs PC on or off). Unix seconds."""
        until = ok + timedelta(seconds=cover_s(marketcal.session_state(ok)))
        s = next_seal(now)
        if s is not None and until >= s:
            until = s - timedelta(seconds=1)
        return int(until.timestamp())

    def heartbeat(self, now: Optional[datetime] = None) -> bool:
        """While this PC's Tradier pass works, keep PC_ACTIVE_UNTIL (unix seconds) at cover_until: the private repo
        skips its captures until then. Set when the value changes, at most every BEAT_S; nothing once the cover has
        run out (the PC is behind: the cloud takes over at its next capture time). This app is the variable's only
        writer, so an unchanged value is not sent again. True when it was set now."""
        now = now or self._now()
        ok = self._live_ok()
        if ok and (not self.state.get("tradier_ok_at") or datetime.fromisoformat(self.state["tradier_ok_at"]) < ok):
            self.state["tradier_ok_at"] = ok.isoformat()           # saved with the state (the loop saves each minute)
        if ok is None:
            return False
        until = self.cover_until(ok, now)
        if until <= now.timestamp() or until == self.state.get("beat_until"):
            return False
        last = self.state.get("beat_at")
        if last and (now - datetime.fromisoformat(last)).total_seconds() < BEAT_S:
            return False
        try:
            self.gh.run(["variable", "set", "PC_ACTIVE_UNTIL", "-R", REPO, "--body", str(until)])
            self.state.update(beat_at=now.isoformat(), beat_until=until, beat_error=None)
            return True
        except RuntimeError as e:
            self.state["beat_error"] = str(e)[:200]
            return False

    # -------------------------------------------------------------------------------- pull
    def pull(self, now: Optional[datetime] = None) -> dict:
        """Bring in every new capture since the day before the last good pull (at least the last KEEP_DAYS days).
        Returns {"captures": n, "snapshots": n, "raw": n}."""
        now = now or self._now()
        got = {"captures": 0, "snapshots": 0, "raw": 0}
        with self._lock:
            self.state["last_pull"] = now.isoformat()
            runs_error = None
            try:                                       # apart: the minutes stay current even if a release fails
                self.state["runs"] = self._runs(now)
                self.state["secret_at"] = self._secret_at()
            except (RuntimeError, OSError, ValueError) as e:
                runs_error = f"run list: {type(e).__name__}: {str(e)[:200]}"
            try:
                first = self.first_day(now).strftime("%Y%m%d")
                tags = [t for t in self.gh.run(["release", "list", "-R", REPO, "-L", str(RELEASES), "--json", "tagName",
                                                "-q", ".[].tagName"]).split()
                        if re.match(r"^cloud-\d{8}$", t) and t[6:] >= first]
                for tag in sorted(tags):
                    assets = self.gh.asset_info(tag) or {}
                    for name in sorted(n for n in assets if n.endswith(".tar.gz")):
                        if name in self.state["imported"] or name + ".sha256" not in assets:
                            continue                       # done, or its checksum is not up yet
                        n, r = self._import(tag, name, utc_iso(assets[name].get("created_at")))
                        self.state["imported"][name] = n
                        got["captures"] += 1
                        got["snapshots"] += n
                        got["raw"] += r
                self.state.update(last_ok=now.isoformat(), error=runs_error)
            except (RuntimeError, OSError, ValueError, tarfile.TarError) as e:
                self.state["error"] = f"{type(e).__name__}: {str(e)[:200]}"
            self._save()
        return got

    def first_day(self, now: datetime) -> date:
        """The oldest ET day a pull looks at: KEEP_DAYS back, or the day before the last good pull if that is older
        (a PC off for three weeks still brings in every capture)."""
        first = now.astimezone(marketcal.NY).date() - timedelta(days=KEEP_DAYS)
        last = self.state.get("last_ok")
        if last:
            first = min(first, datetime.fromisoformat(last).astimezone(marketcal.NY).date() - timedelta(days=1))
        return first

    def ready(self, d: date) -> bool:
        """Whether session d's morning captures are all on this PC: true where this PC runs no cloud capture, or
        once a pull succeeded READY_AFTER after d's open with no capture run still queued or running (the 9:20 AM
        capture is uploaded within minutes of its slot, or it failed). The Tradier record waits for this before it
        freezes d or calls it missed (trackrecord/tradier_series.py)."""
        if not self.started:
            return True
        ok = self.state.get("last_ok")
        return bool(ok) and datetime.fromisoformat(ok) >= marketcal.rth_open_dt(d) + READY_AFTER \
            and not (self.state.get("runs") or {}).get("pending")

    def caught_up(self, now: Optional[datetime] = None) -> bool:
        """Whether this app has pulled since it started (or waited CATCH_UP for a pull that keeps failing). Until then
        the Tradier record freezes nothing: a PC started at noon, or the next day, would otherwise call a morning
        "missed" for good a minute before the first pull brought in its sealed 9:20 AM capture (found 12 Dec 2026)."""
        if not self.started or self.started_at is None:
            return True
        ok = self.state.get("last_ok")
        if ok and datetime.fromisoformat(ok) >= self.started_at:
            return True
        return (now or self._now()) >= self.started_at + CATCH_UP

    def _import(self, tag: str, name: str, uploaded_at: Optional[str] = None) -> tuple[int, int]:
        """Copy one capture's snapshots (each sealed), raw responses and ledger rows in. Returns (snapshots, raw files)
        added; the rows added are counted in the state (ledger_rows)."""
        added = raw = rows_in = 0
        with tempfile.TemporaryDirectory() as tmp:
            tgz = self.gh.download(tag, name, Path(tmp))
            want = self.gh.download(tag, name + ".sha256", Path(tmp)).read_text(encoding="utf-8").split()[0]
            if _sha(tgz) != want:
                raise RuntimeError(f"{name}: SHA-256 differs from its .sha256")
            with tarfile.open(tgz) as tf:
                for m, key, day, stem in snapshot_members(tf):
                    folder = self.snapshots / key / day
                    dest = folder / f"{stem}.json"
                    if dest.exists() or own_within(folder, stem):
                        continue
                    data = json.loads(tf.extractfile(m).read().decode("utf-8"))
                    if data.get("capture") != "cloud":
                        raise RuntimeError(f"{name}: {m.name} is not marked as a cloud capture")
                    # added here, not by the cloud: where the snapshot was sealed and when GitHub says it was uploaded
                    data["cloud_seal"] = {"release": tag, "asset": name, "sha256": want, "uploaded_at": uploaded_at}
                    folder.mkdir(parents=True, exist_ok=True)
                    atomic.write_text(dest, json.dumps(data, separators=(",", ":")))
                    added += 1
                for m in tf.getmembers():                  # every member was checked by snapshot_members above
                    g = GRADED.match(m.name)
                    if g:
                        self._graded(g.group(1), g.group(2), tf.extractfile(m).read())
                        continue
                    g = LEDGER_ROWS.match(m.name)
                    if g:
                        rows_in += self._ledger_rows(g.group(1), g.group(3), tf.extractfile(m).read(),
                                                     {"release": tag, "asset": name, "sha256": want,
                                                      "uploaded_at": uploaded_at})
                        continue
                    g = RAW.match(m.name)
                    if not g:
                        continue
                    dest = self.cloud_raw / g.group(1) / g.group(2) / g.group(3)
                    if dest.exists():
                        continue
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    atomic.write_bytes(dest, tf.extractfile(m).read())
                    raw += 1
        if rows_in:
            self.state["ledger_rows"] = self.state.get("ledger_rows", 0) + rows_in
        return added, raw

    def _graded(self, session: str, market: str, data: bytes) -> None:
        """A session graded in the private repo, into this PC's Tradier record where it has no file for it (written
        whole, never over one). Where it has its own graded file the two are compared, and a difference is kept in the
        state for Data health (they grade the same sealed plan on the same daily bar, so they should agree)."""
        key = f"{session}_{market}"
        try:
            got = json.loads(data.decode("utf-8"))
            ok = got.get("session") == session and got.get("market") == market and got.get("status") == "graded"
        except (ValueError, AttributeError):
            ok = False
        if not ok:                      # skipped and named, never a stop: the pull goes on with every later capture
            self.state.setdefault("grade_differs", {})[key] = "the cloud's graded file was not a grade of that session"
            return
        dest = self.base / "trackrecord-tradier" / "sessions" / f"{key}.json"
        if atomic.write_new(dest, json.dumps(got, indent=1)):       # never over a file the record wrote meanwhile
            self.state["graded_in"] = int(self.state.get("graded_in") or 0) + 1
            self.state["graded_newest"] = max(key, self.state.get("graded_newest") or "")
            return
        try:
            mine = json.loads(dest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if mine.get("status") == "graded" and mine.get("outcome") != got.get("outcome"):
            self.state.setdefault("grade_differs", {})[key] = "this PC's grade and the cloud's differ (this PC's file is kept)"

    def _ledger_rows(self, key: str, day: str, data: bytes, proof: dict) -> int:
        """A capture's ledger rows into this PC's ledger day file, for the slots it has no row for: one row per slot,
        the first written wins (the PC's own while it captured; the cloud's when the pull brings it first, which the
        PC's ledger waits for: gexpro/components.py ready). Each row is added as the cloud wrote it, with where it
        came from and GitHub's upload time (`proof`). Never over a row, never twice."""
        from . import ledger
        path = ledger.day_file(self.base / "ledger", key, date.fromisoformat(day))
        rows = [r for r in ledger.read_rows_bytes(data) if r.get("writer") == "cloud" and r.get("slot")]
        with ledger.locked(path):
            have = {r.get("slot") for r in ledger.read_rows(path)}
            new = [dict(r, proof=proof) for r in rows if r["slot"] not in have]
            if new:
                ledger.append_rows(path, new)
        return len(new)

    def _secret_at(self) -> Optional[str]:
        """When the private repo's TRADIER_KEY secret was last set (GitHub gives the date, never the value)."""
        rows = json.loads(self.gh.run(["secret", "list", "-R", REPO, "--json", "name,updatedAt"]) or "[]")
        return next((r.get("updatedAt") for r in rows if r.get("name") == "TRADIER_KEY"), None)

    def _runs(self, now: datetime) -> dict:
        """This month's capture runs from GitHub's run list: started, captured (ran and succeeded), failed, and billed
        minutes (each job that ran rounded up to a whole minute, as GitHub bills; from the runs' start and end times).
        Over every run listed: how many of the newest ones that ran failed in a row (skipped runs passed over) and
        since when, and whether one is still queued or running."""
        out = self.gh.run(["run", "list", "-R", REPO, "-w", "capture.yml", "-L", "500", "--json",
                           "createdAt,startedAt,updatedAt,conclusion,status"])
        every = sorted(json.loads(out or "[]"), key=lambda r: str(r.get("createdAt", "")), reverse=True)
        month = now.strftime("%Y-%m")
        runs = [r for r in every if str(r.get("createdAt", "")).startswith(month)]
        mins = ran = failed = 0
        for r in runs:
            if _ran(r):
                mins += max(1, math.ceil(_secs_run(r) / 60))       # GitHub bills each job at least a minute
                ran += r.get("conclusion") == "success"
                failed += r.get("conclusion") == "failure"
        streak, since = 0, None
        for r in every:
            if r.get("conclusion") == "failure":
                streak, since = streak + 1, r.get("createdAt")
            elif _ran(r) and r.get("conclusion") == "success":
                break
        newest = every[0].get("createdAt") if every else None
        return {"month": month, "started": len(runs), "captured": ran, "failed": failed, "minutes": mins,
                "newest": newest, "failed_in_a_row": streak, "failing_since": since,
                "pending": any(r.get("status") in PENDING for r in every), "at": now.isoformat()}

    # -------------------------------------------------------------------------------- app component
    def routes(self) -> dict:
        return {}

    def busy(self) -> bool:
        return False

    def start(self) -> None:
        from gexsys.providers import tradier
        if tradier.why_not_here() or not tradier.enabled():
            return
        self.started = True
        self.started_at = self._now()

        def loop():
            last_pull = 0.0
            while not self._stop.wait(60):
                try:
                    self.heartbeat()
                    if time.time() - last_pull >= PULL_S:
                        last_pull = time.time()
                        self.pull()
                    else:
                        self._save()
                except Exception:          # noqa: BLE001 - the loop must outlive any error
                    log.exception("cloud capture loop")
        threading.Thread(target=loop, daemon=True, name="cloud-capture").start()

    def stop(self) -> None:
        self._stop.set()

    def build_static(self, data, state) -> dict:
        return {}

    def trigger_late(self, now: datetime) -> Optional[str]:
        """Why the public chain looks stopped: no capture run started for 45 minutes during capture times."""
        newest = (self.state.get("runs") or {}).get("newest")
        due = [t for t in slots(now.astimezone(marketcal.NY).date()) if t <= now - timedelta(minutes=45)]
        if not due:
            return None
        if newest is None or datetime.fromisoformat(newest.replace("Z", "+00:00")) < due[-1]:
            return ("the public capture chain has not started a capture since "
                    + (marketcal.clock(datetime.fromisoformat(newest.replace("Z", "+00:00"))) + " ET" if newest else "it began")
                    + " (.github/workflows/capture-trigger.yml)")
        return None

    def why_failing(self, now: datetime, key_changed: Optional[datetime] = None) -> str:
        """The likely cause, from what this PC can see without the run logs: when this PC's own Tradier pass works and
        the repo's TRADIER_KEY secret is older than this PC's key file, the cloud still has the old key (12 Dec 2026:
        the key file was replaced Fri 11 Dec, the secret was set Mon 7 Dec, and every cloud run got HTTP 401)."""
        ok = self.tradier_ok_at()
        sec = self.state.get("secret_at")
        if key_changed is None:
            try:
                key_changed = datetime.fromtimestamp(KEY_FILE.stat().st_mtime, timezone.utc)
            except OSError:
                key_changed = None
        pc_ok = ok is not None and now - ok < timedelta(minutes=30)
        if pc_ok and sec and key_changed and datetime.fromisoformat(sec.replace("Z", "+00:00")) < key_changed:
            return (f"this PC's Tradier key works, and the private repo's TRADIER_KEY secret (set {when_et(sec)}) is "
                    f"older than this PC's key (changed {when_et(key_changed.isoformat())}): the cloud still has the "
                    f"old key; the owner updates the secret in {REPO}'s settings")
        return (f"the reason is in the run log of {REPO}'s capture.yml; a refused Tradier key fails this PC too"
                + (", and this PC's key works now" if pc_ok else ""))

    def sources(self) -> list:
        if not self.started:
            return []
        st, now = self.state, self._now()
        runs = st.get("runs") or {}
        n = sum(1 for k in (st.get("imported") or {}) if not ((t := capture_time(k)) and at_grade(t)))   # grades apart
        until = st.get("beat_until")
        cover = (f"this PC is capturing (the cloud waits until "
                 f"{marketcal.clock(datetime.fromtimestamp(until, timezone.utc))} ET; the seal 10 minutes before the "
                 f"open runs anyway)"
                 if isinstance(until, int) and until > now.timestamp() else
                 "this PC is not capturing now: the cloud captures every 15 minutes in the session")
        detail = (f"{cover}. {n} cloud capture{'' if n == 1 else 's'} brought in"
                  + (f"; this month {runs.get('captured', 0)} capture{'' if runs.get('captured') == 1 else 's'}"
                     + (f" and {runs['failed']} failed run{'' if runs['failed'] == 1 else 's'}" if runs.get("failed") else "")
                     + f" used about {runs.get('minutes', 0)} of "
                     f"{MINUTES_FREE:,} free minutes (from run times"
                     + (f", counted {marketcal.clock(datetime.fromisoformat(runs['at']))} ET" if runs.get("at") else "")
                     + ")" if runs else "")
                  + (f". {st['ledger_rows']} levels-ledger row{'' if st['ledger_rows'] == 1 else 's'} added from the cloud"
                     if st.get("ledger_rows") else "")
                  + (f". {st['graded_in']} session{'' if st['graded_in'] == 1 else 's'} graded in the cloud "
                     f"(the newest {(st.get('graded_newest') or '').replace('_', ' ')})" if st.get("graded_in") else "")
                  + f". Captures 10 minutes before the open (every trading day: the seal), every 15 minutes in the "
                    f"session and 20 minutes after the close, and grades the Tradier record an hour after the close, "
                    f"in the private repo {REPO}; the PC's own captures and grades always win. "
                  + ("ES also every 30 minutes overnight (6 PM to 9 AM ET)." if OVERNIGHT_ES else
                     "Overnight ES every 30 minutes is built and not switched on yet: it starts once the cloud's "
                     "1-minute captures are proven on real runs."))
        streak = runs.get("failed_in_a_row") or 0
        failing = streak and (f"the last {streak} cloud capture{'' if streak == 1 else 's'} failed"
                              + (f", since {when_et(runs['failing_since'])}" if runs.get("failing_since") else "")
                              + f" ({self.why_failing(now)})")
        differs = st.get("grade_differs") or {}
        differs = differs and "; ".join(f"{k.replace('_', ' ')}: {v}" for k, v in sorted(differs.items()))
        err = "; ".join(x for x in (st.get("error"), st.get("beat_error") and f"heartbeat: {st['beat_error']}",
                                    failing, self.trigger_late(now), differs) if x) or None
        if runs and runs.get("minutes", 0) > 0.8 * MINUTES_FREE:
            err = (err + "; " if err else "") + f"{runs['minutes']} of {MINUTES_FREE:,} free minutes used this month"
        return [{"name": "Tradier cloud capture (private GitHub repo)", "provider": f"GitHub Actions, {REPO} (private)",
                 "pages": ["heatmap", "levels"], "last_ok": st.get("last_ok"), "error": err, "fresh_h": 1,
                 "detail": detail, "note": None}]
