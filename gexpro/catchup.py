"""The catch-up (GEX PRO 1.0, claim 4): a morning this PC slept through is rebuilt from GitHub's morning save.

GitHub saves the OCC estimate's raw inputs before every open (gexpro/rawsave.py, the `raw` branch). When the app starts,
and every 10 minutes while it runs, this component:
  1. fetches the database branches with git (`raw`, `archive`, `track-record`: public, no key, no Pages files, so it
     keeps working after the website stops);
  2. for each trading day of the last LOOKBACK_DAYS whose morning this PC has no snapshot of, takes the last save
     stamped before that day's 09:30 ET and runs the existing engine on those exact bytes, at the save's own time
     (the provider's clock), so nothing later than the save can enter;
  3. adds the previous session's LSE smile when this PC is set up for it (GEX_LSE=1, gexsys/config.py): the client
     reads the chain whose Greeks are for the vol date, from its cache or from LSE when LSE still serves that session;
     the Greeks are the previous session's, stamped before the open. Otherwise the VIX-family curve, as on any
     morning without LSE;
  4. saves the snapshot where the live app would have, labelled `rebuilt` with the time it was built. The track record
     then freezes its plan as on any morning and keeps rebuilt days apart in its statistics.

What it never does: change a session the track record already holds (a day marked missed stays missed), rebuild a day
with no morning save (it stays missed, with that reason), or ask LSE for anything after the morning in question.
LSE may correct its history, so a rebuilt day can differ from what was knowable live (docs/MAP.md says so)."""
from __future__ import annotations

import json
import logging
import subprocess
import threading
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from gexsys import marketcal

log = logging.getLogger("gexpro.catchup")

ROOT = Path(__file__).resolve().parents[1]
BRANCHES = ("raw", "archive", "track-record")
LOOKBACK_DAYS = 10                       # = trackrecord.component.LOOKBACK_DAYS: older days are never planned
EVERY = timedelta(minutes=10)
PRE_OPEN_WINDOW = timedelta(hours=30)    # = gexpro.context.PRE_OPEN_WINDOW: a snapshot the plan can use


def git(*a: str, cwd: Path = ROOT, timeout: float = 120) -> str:
    r = subprocess.run(["git", *a], cwd=cwd, capture_output=True, timeout=timeout)
    if r.returncode != 0:
        raise OSError(r.stderr.decode("utf-8", "replace").strip()[:300] or f"git {a[0]} failed")
    return r.stdout.decode("utf-8", "replace")


def git_bytes(*a: str, cwd: Path = ROOT) -> bytes:
    r = subprocess.run(["git", *a], cwd=cwd, capture_output=True, timeout=120)
    if r.returncode != 0:
        raise OSError(r.stderr.decode("utf-8", "replace").strip()[:300])
    return r.stdout


class RawBranch:
    """The `raw` branch as git holds it: origin/raw after a fetch (ref may be any branch-ish, for tests)."""

    def __init__(self, cwd: Path = ROOT, ref: str = "origin/raw"):
        self.cwd, self.ref = cwd, ref

    def fetch(self) -> list[str]:
        """git fetch of the database branches that exist on the remote; returns the ones fetched."""
        heads = {line.split("refs/heads/")[-1] for line in git("ls-remote", "--heads", "origin", cwd=self.cwd).splitlines()}
        have = [b for b in BRANCHES if b in heads]
        if have:
            git("fetch", "-q", "origin", *[f"+refs/heads/{b}:refs/remotes/origin/{b}" for b in have], cwd=self.cwd)
        return have

    def saves(self, d: date) -> list[str]:
        """The save folders of session d (HHMMSSZ, UTC), oldest first; [] when the branch or the day is missing."""
        try:
            out = git("ls-tree", "--name-only", f"{self.ref}:days/{d.isoformat()}", cwd=self.cwd)
        except OSError:
            return []
        return sorted(x for x in out.split() if len(x) == 7 and x.endswith("Z") and x[:6].isdigit())

    def manifest(self, d: date, save: str) -> dict:
        return json.loads(git_bytes("show", f"{self.ref}:days/{d.isoformat()}/{save}/manifest.json", cwd=self.cwd))

    def file(self, d: date, save: str, name: str) -> bytes:
        return git_bytes("show", f"{self.ref}:days/{d.isoformat()}/{save}/{name}.txt", cwd=self.cwd)


def morning_of(raw: RawBranch, d: date) -> Optional[tuple[datetime, dict[str, bytes]]]:
    """(fetch time, {input name: bytes}) of the last save stamped before d's 09:30 ET, or None."""
    opens = marketcal.rth_open_dt(d)
    for save in reversed(raw.saves(d)):
        man = raw.manifest(d, save)
        at = datetime.fromisoformat(man["fetched_at"])
        if man.get("session") != d.isoformat() or not at < opens:
            continue
        files = {n: raw.file(d, save, n) for n, e in man["files"].items() if "error" not in e}
        return at, files
    return None


def saved_opener(files: dict[str, bytes]):
    """The OCC provider's opener answering from one morning save, by URL (gexpro/rawsave.py inputs); anything else is
    refused, so a rebuilt morning can only see what was saved."""
    from gexpro import rawsave
    by_url = {url: name for name, url in rawsave.inputs().items()}

    class Resp:
        def __init__(self, b):
            self.b = b

        def read(self):
            return self.b

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        name = by_url.get(url)
        if name is None or name not in files:
            raise urllib.error.URLError(f"not in the morning save ({name or url.split('/')[2]})")
        return Resp(files[name])
    return opener


class _Labelled:
    """A snapshot store that labels every summary it saves as rebuilt (the live store underneath)."""

    def __init__(self, store, built_at: str, save_at: str):
        self.store, self.label = store, {"rebuilt": {"built_at": built_at, "from_save": save_at}}

    def latest(self, *a, **k):
        return self.store.latest(*a, **k)

    def save(self, key, summary, raw=None):
        return self.store.save(key, dict(summary, **self.label), raw=raw)


def has_morning(store_root: Path, market: str, d: date) -> bool:
    """A snapshot of the OCC chain (either flavour) stamped after the previous session's close and before d's open.
    (Not the plan's whole 30-hour window: that reaches back to the previous MORNING, whose data is a day old; the
    weekend test found Tuesday planned from Monday's 08:00 snapshot that way.)"""
    opens = marketcal.rth_open_dt(d)
    lo = max(opens - PRE_OPEN_WINDOW, marketcal.rth_close_dt(marketcal.previous_trading_day(d)))
    for folder in store_root.glob(f"{market}-OCC*"):
        for day in {lo.astimezone(timezone.utc).date() + timedelta(days=i) for i in range(3)}:
            for f in (folder / day.strftime("%Y%m%d")).glob("*.json"):
                if f.name.endswith(".chain.json"):
                    continue
                try:
                    t = datetime.fromisoformat(json.loads(f.read_text(encoding="utf-8"))["asof"])
                except (OSError, ValueError, KeyError):
                    continue
                if lo <= t < opens:
                    return True
    return False


class CatchUpComponent:
    name = "catchup"

    def __init__(self, workers: Callable[[], dict], raw: Optional[RawBranch] = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc), fetch: bool = True):
        self.workers, self.raw, self.clock, self.do_fetch = workers, raw or RawBranch(), clock, fetch
        self.state = {"last_run": None, "fetched": [], "fetch_error": None, "built": [], "missed": {}, "lse_calls": 0}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.started = False                        # only `serve` starts it: the hosted build never does

    # ---------------------------------------------------------------- one pass
    def run(self) -> dict:
        with self._lock:
            now = self.clock()
            if self.do_fetch:
                try:
                    self.state["fetched"], self.state["fetch_error"] = self.raw.fetch(), None
                except (OSError, subprocess.TimeoutExpired) as e:
                    self.state["fetch_error"] = f"git fetch failed: {e}"[:300]
            today = now.astimezone(marketcal.NY).date()
            for back in range(LOOKBACK_DAYS, -1, -1):
                d = today - timedelta(days=back)
                if not marketcal.is_trading_day(d) or now < marketcal.rth_open_dt(d):
                    continue
                for w in self.workers().values():
                    if (w.cfg.provider or {}).get("name") != "occ":
                        continue
                    self._one(w, d, now)
            self.state["last_run"] = now.isoformat()
            return dict(self.state)

    def _one(self, w, d: date, now: datetime) -> None:
        key = f"{d.isoformat()} {w.cfg.market}"
        if has_morning(w.store.root, w.cfg.market, d):
            self.state["missed"].pop(key, None)
            return
        try:
            got = morning_of(self.raw, d)
        except (OSError, ValueError, KeyError) as e:
            self.state["missed"][key] = f"the morning save could not be read: {e}"[:200]
            return
        if got is None:
            self.state["missed"][key] = "no morning save before the open on the raw branch"
            return
        at, files = got
        from gexsys.pipeline import run_once
        from gexsys.providers.occ import OccProvider
        lse = getattr(w.provider, "lse", None)
        used0 = lse.limiter.today() if lse is not None else 0
        prov = OccProvider(cache_dir=None, opener=saved_opener(files), clock=lambda: at.timestamp(), lse=lse)
        try:
            r = run_once(w.cfg, prov, _Labelled(w.store, now.isoformat(), at.isoformat()))
        except Exception as e:                      # a refused rebuild is named, never a crash of the app
            self.state["missed"][key] = f"rebuild failed: {type(e).__name__}: {e}"[:200]
            return
        if lse is not None:
            self.state["lse_calls"] += max(0, lse.limiter.today() - used0)
        s = r.get("summary") or {}
        self.state["missed"].pop(key, None)
        self.state["built"] = (self.state["built"] + [{"session": d.isoformat(), "market": w.cfg.market,
                                                       "save": at.isoformat(), "built_at": now.isoformat(),
                                                       "status": s.get("status"), "chain": s.get("chain")}])[-40:]

    # ---------------------------------------------------------------- component contract
    def routes(self) -> dict:
        return {}

    def busy(self) -> bool:
        return self._lock.locked()                  # a rebuild is mid-write: the window's idle stop waits

    def start(self) -> None:
        self.started = True
        try:
            self.run()                              # before the track record's first look at the day
        except Exception:
            log.exception("catch-up failed")

        def loop():
            while not self._stop.wait(EVERY.total_seconds()):
                try:
                    self.run()
                except Exception:
                    log.exception("catch-up failed")
        self._thread = threading.Thread(target=loop, daemon=True, name="catchup")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def build_static(self, data, state) -> dict:
        return {}                                   # local only: the hosted build has its own morning

    def sources(self) -> list:
        if not self.started:
            return []                               # the hosted build: no catch-up runs there, so no row
        st = self.state
        last = st["built"][-1] if st["built"] else None
        week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).date().isoformat()
        detail = [f"last morning rebuilt: {last['session']} {last['market']} (built {last['built_at'][:16]} UTC)"
                  if last else "no morning rebuilt yet"]
        detail += missed_lines({k: v for k, v in st["missed"].items() if k[:10] >= week_ago})
        detail.append(f"LSE calls for rebuilds: {st['lse_calls']}")
        return [{"name": "Morning catch-up (raw branch)", "provider": "GitHub: the raw branch (git fetch, no key)",
                 "pages": ["Track record"],
                 "last_ok": st["last_run"] if not st["fetch_error"] else None,
                 "error": st["fetch_error"], "detail": "rebuilds a morning this PC slept through from GitHub's save before "
                 "the open. " + "; ".join(detail),
                 "note": None}]               # past mornings without a save are history: listed in the detail


def missed_lines(missed: dict) -> list:
    """The last week's missed mornings, one line per reason (owner, 3 Dec 2026: the row said the same thing six
    times): {"2026-12-01 ES": why, "2026-12-01 NQ": why} -> ["no GitHub save for Dec 1 (NQ, ES): why"]."""
    by_why: dict = {}
    for key, why in sorted(missed.items()):
        day, _, mkt = key.partition(" ")
        by_why.setdefault(why, {}).setdefault(day, []).append(mkt)
    out = []
    for why, days in by_why.items():
        mkts = {tuple(sorted(m)) for m in days.values()}
        label = lambda d: datetime.strptime(d, "%Y-%m-%d").strftime("%b %d").replace(" 0", " ")
        if len(mkts) == 1:                    # every day missed the same markets: name them once
            when = ", ".join(label(d) for d in days) + f" ({', '.join(next(iter(mkts)))})"
        else:
            when = ", ".join(f"{label(d)} {'/'.join(sorted(m))}" for d, m in days.items())
        out.append(f"missed {when}: {why}")
    return out
