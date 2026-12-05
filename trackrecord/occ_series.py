"""The OCC estimate's own track record: a separate series (the owner, 2026-11-30: "Yes, add the series"). Since 4 Dec
2026 it is written on GitHub (OccPublicRecord, below; the owner: "github can grade the public estimate if thats
needed") and this PC keeps a read-only copy (OccMirror). OccTrackRecord, the original local writer described next, is
no longer created by the app (gexpro/components.py); its folder is left as it was.

Since 19 Nov 2026 the levels come from OCC open interest with one VIX-family vol per expiry (snapshots whose chain is
"occ+vix", gexsys/providers/occ.py). The main record freezes only full-chain plans, so it stopped growing; this series
grades the estimate the site actually shows, exactly as the main record grades, but kept apart:
  - its own folder (%LOCALAPPDATA%/gexsys/trackrecord-occ), never mixed with the main record or its Cboe-era grades;
  - its own endpoint, /api/trackrecord-occ; no TradingView pastes, no public copy (not mirrored, not built);
  - a plan frozen after its session's freeze window (a past morning frozen from saved pre-open snapshots, or a morning
    this PC was off) is labelled rebuilt and graded apart: never one hit rate with plans frozen live."""
from __future__ import annotations

import json
import logging
import os
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from . import reactions
from .component import FREEZE_AFTER, NY, OPEN
from .score import grade, make_plan
from .smile_series import SmileTrackRecord

log = logging.getLogger("trackrecord.occ")

SINCE = "2026-11-19"          # the first session on the OCC estimate (Cboe's free chains stopped answering on 19 Nov)
LIVE_WINDOW = timedelta(minutes=60)     # frozen within an hour of its freeze time: live; later: rebuilt


def _default_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "gexsys" / "trackrecord-occ"


class OccTrackRecord(SmileTrackRecord):
    name = "trackrecord_occ"

    def __init__(self, *a, store_dir=None, **k):
        super().__init__(*a, store_dir=store_dir or _default_dir(), **k)

    def routes(self) -> dict:
        def get(q):
            self.tick()
            return 200, self.payload()
        return {"/api/trackrecord-occ": get}

    def _pre_open(self, d) -> dict:
        got = super()._pre_open(d) or {}
        now = self.clock()
        if now <= datetime.combine(d, OPEN, NY) + FREEZE_AFTER + LIVE_WINDOW:
            return got
        late = {"built_at": now.isoformat(), "late": True}          # inputs from before the open, frozen afterwards
        return {m: (dict(inp, rebuilt=inp.get("rebuilt") or late) if inp else inp) for m, inp in got.items()}

    def _started(self):
        firsts = [s["session"] for s in self.sessions() if s.get("plan")]
        return max(min(firsts) if firsts else SINCE, SINCE)

    def payload(self) -> dict:
        out = super().payload()
        out.update(series="occ+vix", credit=None,
                   label="estimate: OCC open interest + one VIX-family vol per expiry (no skew)")
        return out


# ---------------------------------------------------------------- the public series (graded on GitHub)
FIRST_PUBLIC = "2026-11-25"   # the first archived OCC estimate (23-24 Nov have none); SINCE stays for the old folder
PUBLIC_DIR = "occ"            # inside $GEXPRO_TRACK_DIR (the track-record branch): occ/sessions, occ/pastes, ...


class OccPublicRecord(OccTrackRecord):
    """The OCC estimate's record, written by the hosted build on GitHub (the owner, 4 Dec 2026: "github can grade the
    public estimate if thats needed"), so it no longer depends on this PC being on at 10:00 ET.

    It never touches the main record: its folder is $GEXPRO_TRACK_DIR/occ, its files data/trackrecord-occ.json and
    data/pastes-occ.json, and it never falls back to TrackRecordComponent.build_static. Before its first tick of a build
    it backfills, from the archive, every session from FIRST_PUBLIC to the newest archived day that has no file yet
    (seed: gexpro/occ_seed.py entries), each labelled rebuilt and graded with the same grader on daily prices fetched
    from FIRST_PUBLIC on (not the 30-day cache). Then tick() freezes and grades as usual: a freeze in its window
    (about 10:04 ET on GitHub) is live, a later one rebuilt."""
    name = "trackrecord_occ_public"

    def __init__(self, *a, seed: Optional[Callable[[set], list]] = None, **k):
        super().__init__(*a, **k)
        self.seed = seed

    def routes(self) -> dict:
        return {}                                    # hosted only; this PC reads it through OccMirror

    def start(self) -> None:
        pass

    def _started(self):
        firsts = [s["session"] for s in self.sessions() if s.get("plan")]
        return max(min(firsts) if firsts else FIRST_PUBLIC, FIRST_PUBLIC)

    def have(self) -> set:
        return {p.stem for p in (self.dir / "sessions").glob("*.json")}

    def seed_from(self, entries: list) -> list:
        """Write the backfilled sessions (gexpro/occ_seed.py entry shape); a session that has a file is never touched."""
        now, changed = self.clock(), []
        daily: dict = {}
        first = date.fromisoformat(FIRST_PUBLIC)
        with self._lock:
            for e in entries:
                d, m = date.fromisoformat(e["session"]), e["market"]
                path = self._path(d, m)
                if path.exists():
                    continue
                inp = e.get("inp")
                plan = make_plan(inp, d.isoformat(), now.isoformat()) if inp else None
                if not plan:
                    self._write(path, {"session": d.isoformat(), "market": m, "status": "missed", "plan": None,
                                       "outcome": None, "why": e.get("why") or "no usable pre-open estimate was archived"})
                    changed.append(f"{d}_{m} missed")
                    continue
                if inp.get("paste") and not self._paste_path(d, m).exists():
                    self._put(self._paste_path(d, m), inp["paste"])
                s = {"session": d.isoformat(), "market": m, "status": "pending", "plan": plan, "outcome": None}
                und = plan.get("underlying") or ""
                if now >= self.session_close(d) + timedelta(minutes=20):
                    if und not in daily:
                        daily[und] = self.src.daily(und, since=first) or {}
                    bar = daily[und].get(d.isoformat())
                    if bar:
                        s.update(status="graded", outcome=grade(plan, bar), graded_at=now.isoformat())
                self._write(path, s)
                changed.append(f"{d}_{m} {s['status']} (backfill)")
                end = reactions.session_minutes(self.session_close(d))
                bars = [b for b in (e.get("bars") or []) if b[0] < end]
                rec = reactions.minutes_record(s, bars, end) if s["status"] == "graded" else None
                if rec and not self._minutes_path(d, m).exists():
                    self._put(self._minutes_path(d, m), json.dumps(rec, separators=(",", ":")))
            if changed:
                self.write_history()
        return changed

    def build_static(self, data, state) -> dict:
        track = os.environ.get("GEXPRO_TRACK_DIR")
        if not track:
            return {}                                # no branch folder to write to: nothing (never the main folder)
        self.dir = Path(track) / PUBLIC_DIR
        self.cache_dir = Path(state) / "trackrecord-occ-cache"
        self.seed_error = None
        if self.seed:
            try:
                self.seed_from(self.seed(self.have()))
            except Exception as e:                   # the live freeze still runs; the gap is named on Data health
                log.exception("OCC record backfill failed")
                self.seed_error = f"{type(e).__name__}: {e}"[:200]
        self.tick()
        data = Path(data)
        data.mkdir(parents=True, exist_ok=True)
        (data / "trackrecord-occ.json").write_text(json.dumps(self.payload()), encoding="utf-8")
        (data / "pastes-occ.json").write_text(json.dumps(self.pastes_payload()), encoding="utf-8")
        return {}

    def payload(self) -> dict:
        out = super().payload()
        out.update(where="github", first=FIRST_PUBLIC,
                   early_close=sorted({s["session"] for s in out["sessions"] if (s.get("plan") or {}).get("early_close")}))
        return out

    def sources(self) -> list:
        ss = self.sessions()
        graded = [s["graded_at"] for s in ss if s.get("graded_at")]
        newest = max((s["session"] for s in ss if s.get("plan")), default=None)
        now = self.clock()
        waiting = [s for s in ss if s.get("status") == "pending"
                   and now > self.session_close(date.fromisoformat(s["session"])) + timedelta(hours=3)]
        why = [f"backfill: {self.seed_error}"] if getattr(self, "seed_error", None) else []
        why += [f"{len(waiting)} session(s) past the close still waiting for a final price"] if waiting else []
        # 120 h: the longest gap between two gradings is the Christmas weekend (24 Dec 13:00 close to 28 Dec 16:00)
        return [{"name": "OCC estimate record", "provider": "GEX PRO on GitHub (track-record branch, occ/)",
                 "pages": ["Track record"], "last_ok": max(graded, default=None), "fresh_h": 120,
                 "error": "; ".join(why) or None,
                 "detail": f"{len(graded)} graded since {FIRST_PUBLIC}; newest plan {newest or 'none yet'}"}]


def _public_copy_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "gexsys" / "trackrecord-occ-public"


class OccMirror(OccTrackRecord):
    """This PC's read-only copy of the public OCC record: fetched from git (the track-record branch's occ/ folder), never
    from the hosted pages, into its own folder. It never freezes, grades or writes a plan: no tick, no pre-open.
    It owns /api/trackrecord-occ (the old local writer, which missed 13 of its 18 sessions, is no longer created; its
    folder is left untouched). copy: (dest) -> {"files", "changed", "newest"} (gexpro/occ_seed.py copy_branch)."""
    name = "trackrecord_occ"
    EVERY = 1800                                    # seconds between copies (the record changes about twice a day)

    def __init__(self, copy: Callable[[Path], dict], store_dir=None, clock=None):
        never = lambda *a: (_ for _ in ()).throw(RuntimeError("the OCC mirror never freezes"))
        super().__init__(pre_open=never, is_trading_day=lambda d: d.weekday() < 5, session_close=never,
                         store_dir=store_dir or _public_copy_dir(), **({"clock": clock} if clock else {}))
        self.copy = copy
        self.last: dict = {"ok_at": None, "error": None, "newest": None, "tried_at": None}

    def tick(self) -> list:
        return []                                   # read-only: plans and grades come from GitHub

    def save_minutes(self) -> list:
        return []

    def _started(self):
        firsts = [s["session"] for s in self.sessions() if s.get("plan")]
        return max(min(firsts) if firsts else FIRST_PUBLIC, FIRST_PUBLIC)

    def refresh(self) -> dict:
        now = self.clock().isoformat()
        try:
            got = self.copy(self.dir)
            self.last.update(ok_at=now, error=None, newest=got.get("newest"), tried_at=now)
        except Exception as e:
            log.warning("OCC record copy failed: %s", e)
            self.last.update(error=f"{type(e).__name__}: {e}"[:200], tried_at=now)
        return self.last

    def routes(self) -> dict:
        return {"/api/trackrecord-occ": lambda q: (200, self.payload())}

    def start(self) -> None:
        def loop():
            while not self._stop.is_set():
                self.refresh()
                self._stop.wait(self.EVERY)
        self._thread = threading.Thread(target=loop, daemon=True, name="trackrecord-occ-copy")
        self._thread.start()

    def payload(self) -> dict:
        out = super().payload()
        out.update(where="github", first=FIRST_PUBLIC, copy=dict(self.last),
                   early_close=sorted({s["session"] for s in out["sessions"] if (s.get("plan") or {}).get("early_close")}))
        return out

    def sources(self) -> list:
        return [{"name": "OCC estimate record (copy from GitHub)", "provider": "git: track-record branch, occ/",
                 "pages": ["Track record"], "last_ok": self.last["ok_at"], "error": self.last["error"], "fresh_h": 2,
                 "detail": f"newest session {self.last['newest'] or 'none yet'}; copied every {self.EVERY // 60} min "
                           "while the app runs"}]
