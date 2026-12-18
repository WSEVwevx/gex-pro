"""The briefings component.

Same shape as every GEX PRO component (see gexpro/components.py):
  routes()                    /api/briefings: the latest NY AM, Asia and weekly write-ups, recent history, next times
  start() / stop()            a background check every minute that writes a briefing when one is due
  build_static(data, state)   briefings.json for the hosted site (history kept in state/briefings)

Inputs come from the app shell: context() -> data snapshot (see compose.py), is_trading_day(date),
and an optional notify(title, body) for a Windows notification when a briefing is written.

The local app also copies in, hourly, every briefing the public site has that it is missing (mirror()),
so the page has history even when this PC was off at briefing time. Briefings written here win.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from . import schedule
from . import morning
from .compose import compose
from .weekly import VERSION as WEEKLY_VERSION, recap

log = logging.getLogger("briefings")
KEEP = 40                 # daily briefings kept; weekly recaps are kept for good
WEEK_RETRY_S = 1800       # a recap waiting on prices tries again this often
MIRROR_URL = "https://wsevwevx.github.io/gex-pro/data/briefings.json"      # the public copy ($GEXPRO_BRIEFINGS_MIRROR)


def _default_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "gexsys" / "briefings"


class BriefingsComponent:
    name = "briefings"

    def __init__(self, context: Callable[[], dict], is_trading_day: Callable, notify: Optional[Callable] = None,
                 store_dir: Optional[Path] = None, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 week_data: Optional[Callable] = None, record: Optional[Callable[[], list]] = None,
                 session_close: Optional[Callable] = None, record_name: Optional[Callable[[], str]] = None,
                 before_open: Optional[Callable] = None, corrections: Optional[Callable[[], list]] = None):
        self.context, self.is_trading_day, self.notify, self.clock = context, is_trading_day, notify, clock
        self.session_close = session_close     # date -> the session's close (ET, early closes included)
        self.record = record                   # the lead record's sessions: the brief's history and its grades
        self.record_name = record_name         # what that record is called, for the history line
        # session -> the context from calculations saved before its open, or None before the open (gexpro/context.py
        # snapshot_before_open): a NY AM brief written after the open never reads live, post-open data
        self.before_open = before_open
        self.corrections = corrections         # another record's sessions whose corrected closes regrade older briefs
        self.week_data = week_data
        self._week_try: Optional[datetime] = None
        self._why: dict = {}                   # slot id -> why its brief is not written (the Data health row says it)
        self.dir = Path(store_dir) if store_dir else _default_dir()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ---------------------------------------------------------------- storage
    def _path(self, sid: str) -> Path:
        return self.dir / f"{sid}.json"

    def _load(self, sid: str) -> Optional[dict]:
        try:
            return json.loads(self._path(sid).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _save(self, sid: str, b: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self._path(sid)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")   # one per writer (gexsys/atomic.py)
        tmp.write_text(json.dumps(b), encoding="utf-8")
        tmp.replace(path)
        for old in sorted(f for f in self.dir.glob("*.json") if not f.stem.endswith("-weekly"))[:-KEEP]:
            old.unlink(missing_ok=True)

    def history(self) -> list[dict]:
        out = []
        for f in self.dir.glob("*.json"):
            try:
                out.append(json.loads(f.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return sorted(out, key=lambda b: b.get("slot", ""), reverse=True)      # newest first, by slot time

    def mirror(self, url: Optional[str] = None, fetch: Optional[Callable[[str], bytes]] = None) -> list[str]:
        """Copy briefings from the public site that this app does not have. Returns the ids copied."""
        url = url or os.environ.get("GEXPRO_BRIEFINGS_MIRROR") or MIRROR_URL
        if not url or url == "off":
            return []
        def get(u):
            req = urllib.request.Request(u, headers={"User-Agent": "GEX PRO briefings"})
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.read()
        try:
            remote = json.loads((fetch or get)(url)).get("by_id") or {}
        except Exception as e:
            log.warning("briefings mirror %s failed: %s", url, e)
            return []
        copied = []
        with self._lock:
            for sid, b in sorted(remote.items()):
                if not isinstance(b, dict) or not b.get("kind") or not b.get("slot") or self._path(sid).exists():
                    continue
                try:
                    if schedule.slot_id(b["kind"], datetime.fromisoformat(b["slot"])) != sid:
                        continue                                   # only well-formed briefings
                except (ValueError, TypeError):
                    continue
                self._save(sid, b)
                copied.append(sid)
        return copied

    # ---------------------------------------------------------------- writing
    def tick(self, weekly: bool = True) -> list[str]:
        """Write every briefing that is due and not written yet. Returns the ids written.
        weekly=False leaves the recap to the background check: gathering its data takes about 40 seconds."""
        written = []
        with self._lock:
            now = self.clock()
            for kind in schedule.KINDS:
                d = schedule.due(kind, now, self.is_trading_day, self.session_close)
                if not d:
                    continue
                slot, session = d
                sid = schedule.slot_id(kind, slot)
                old = self._load(sid) if self._path(sid).exists() else None
                # written once and then frozen; a brief in an older format is replaced while its window is still open
                if self._path(sid).exists() and (old or {}).get("version", 1) >= (WEEKLY_VERSION if kind == "weekly" else morning.VERSION):
                    continue
                if kind == "weekly":
                    if not weekly or not self.week_data or (self._week_try and (now - self._week_try).total_seconds() < WEEK_RETRY_S):
                        continue
                    self._week_try = now
                    try:
                        b = recap(self.week_data(session), session, slot, now)
                    except Exception:
                        log.exception("weekly recap prices failed")
                        b = None
                    if not b:
                        log.info("weekly recap %s waiting for final prices", sid)
                        continue
                else:
                    ctx = self.before_open(session) if kind == "nyam" and self.before_open else None
                    rebuilt = ctx is not None
                    ctx = ctx or self.context()
                    if not any(m.get("price") and any(m.get(k) is not None for k in ("zero_gamma", "call_wall", "put_wall")) for m in ctx.get("markets", [])):
                        if rebuilt:                        # after the open, never live data: nothing saved before it
                            if sid not in self._why:
                                log.warning("briefing %s not written: no calculation was saved before the open", sid)
                            self._why[sid] = "no calculation was saved before the open, and this brief never uses live data"
                            continue
                        # no zero gamma is a result (no crossing near price, as on the backup), not a wait
                        log.info("briefing %s waiting for GEX levels", sid)
                        continue
                    try:
                        b = compose(kind, ctx, slot, session, record=self._record(), past=self.history(),
                                    record_name=self.record_name() if self.record_name else None)
                    except ValueError as e:                # data stamped after the brief's own time: wait for a clean read
                        log.warning("briefing %s not written: %s", sid, e)
                        continue
                    if rebuilt:
                        b["rebuilt"] = morning.rebuilt_note(ctx.get("markets", []), now)
                self._save(sid, b)
                written.append(sid)
                log.info("briefing %s written", sid)
                if self.notify:
                    try:
                        self.notify(f"GEX PRO {b['title']}", b["headline"][:200])
                    except Exception:                     # a notification problem never blocks the briefing
                        log.exception("briefing notification failed")
            try:
                self.grade_due()
            except Exception:
                log.exception("briefing grading failed")
        return written

    # ---------------------------------------------------------------- grading the NY AM brief
    def _record(self) -> list:
        try:
            return self.record() if self.record else []
        except Exception:
            log.exception("track record unavailable to the briefings")
            return []

    def _grades(self) -> list:
        """Every grade row written so far: {"id", "market", "type", "hit", "base"}. A line cut off by a crash is
        skipped on its own; it must not make the whole file read as empty (every brief would be graded again)."""
        try:
            text = (self.dir / "scores.jsonl").read_text(encoding="utf-8")
        except OSError:
            return []
        out = []
        for x in text.splitlines():
            try:
                g = json.loads(x)
            except ValueError:
                continue
            if isinstance(g, dict) and "id" in g:
                out.append(g)
        return out

    def _current_grades(self) -> list:
        """The stored grade rows, except where the Track record later corrected a session's close: those markets'
        rows are graded again on the corrected outcome (the file keeps what was written)."""
        grades = self._grades()
        more = []
        if self.corrections:
            try:
                more = self.corrections()
            except Exception:
                log.exception("corrections unavailable to the briefings")
        # the lead record's own correction wins where both records hold the session
        fixed = {(r["session"], r["market"]): r["outcome"] for r in [*more, *self._record()] if r.get("correction") and r.get("outcome")}
        done = {(g["id"], g.get("market")) for g in grades}
        redo = {}
        for b in self.history() if fixed else []:
            if b.get("kind") != "nyam" or b.get("version", 1) < morning.VERSION:
                continue
            sid = schedule.slot_id("nyam", datetime.fromisoformat(b["slot"]))
            for mb in b.get("markets", []):
                o = fixed.get((b["session"], mb.get("market")))
                if o and (sid, mb["market"]) in done:
                    redo[(sid, mb["market"])] = [dict(g, id=sid, market=mb["market"], corrected=True) for g in morning.grade(mb, o)]
        if not redo:
            return grades
        return [g for g in grades if (g["id"], g.get("market")) not in redo] + [g for rows in redo.values() for g in rows]

    def grade_due(self) -> list[str]:
        """Grade each NY AM brief once its session has a Track record outcome. The brief itself is never edited:
        grades are appended to scores.jsonl, which outlives the briefs' own history. Each market is graded when its
        own outcome arrives: the Track record grades NQ and ES separately."""
        done = {(g["id"], g.get("market")) for g in self._grades()}
        sid_of = lambda b: schedule.slot_id("nyam", datetime.fromisoformat(b["slot"]))
        # a brief rebuilt after the open is shown, never graded: its grades would sit beside ones written before it
        todo = [b for b in self.history() if b.get("kind") == "nyam" and b.get("version", 1) >= morning.VERSION
                and not b.get("rebuilt")
                and any((sid_of(b), mb.get("market")) not in done for mb in b.get("markets", []))]
        if not todo:
            return []
        outcome = {(r["session"], r["market"]): r["outcome"] for r in self._record() if r.get("outcome")}
        graded, lines = [], []
        for b in todo:
            sid = sid_of(b)
            rows = [(mb["market"], g) for mb in b.get("markets", [])
                    if (b["session"], mb["market"]) in outcome and (sid, mb["market"]) not in done
                    for g in morning.grade(mb, outcome[(b["session"], mb["market"])])]
            if rows:
                lines += [json.dumps(dict(g, id=sid, market=mk)) for mk, g in rows]
                graded.append(sid)
        if lines:
            self.dir.mkdir(parents=True, exist_ok=True)
            path = self.dir / "scores.jsonl"
            cut = path.exists() and path.stat().st_size and not path.read_bytes().endswith(b"\n")
            with open(path, "a", encoding="utf-8") as f:
                f.write(("\n" if cut else "") + "".join(x + "\n" for x in lines))     # never glued onto a cut-off line
        return graded

    def payload(self) -> dict:
        hist = self.history()
        grades = self._current_grades()
        latest = {k: next((b for b in hist if b.get("kind") == k), None) for k in schedule.KINDS}
        now = self.clock()
        nxt = {k: (lambda s: s.isoformat() if s else None)(schedule.next_slot(k, now, self.is_trading_day)) for k in schedule.KINDS}
        return {"latest": latest, "next": nxt,
                # the span the score covers: its first and newest graded session (ids start with the session's date)
                "score": {"rows": morning.score(grades), "briefs": len({g["id"] for g in grades}), "min": morning.MIN,
                          "first": min((g["id"][:10] for g in grades), default=None),
                          "newest": max((g["id"][:10] for g in grades), default=None),
                          "grades": {sid: [g for g in grades if g["id"] == sid] for sid in {g["id"] for g in grades[-200:]}}},
                "history": [{"id": schedule.slot_id(b["kind"], datetime.fromisoformat(b["slot"])), "kind": b["kind"],
                             "title": b["title"], "session": b["session"], "slot": b["slot"]} for b in hist],
                "by_id": {schedule.slot_id(b["kind"], datetime.fromisoformat(b["slot"])): b for i, b in enumerate(hist) if i < 20 or b["kind"] == "weekly"}}

    def sources(self) -> list:
        """The Data health page's row: flags a briefing still missing 30 minutes after its time."""
        now = self.clock()
        missing = []
        for kind in schedule.KINDS:
            d = schedule.due(kind, now, self.is_trading_day, self.session_close)
            if d and now - d[0] > timedelta(minutes=30) and not self._path(schedule.slot_id(kind, d[0])).exists():
                why = self._why.get(schedule.slot_id(kind, d[0]))
                missing.append(f"{schedule.TITLES[kind]} for {d[0].astimezone(schedule.NY):%a} {d[0].astimezone(schedule.NY).strftime('%I:%M %p').lstrip('0')} ET"
                               + (f" ({why})" if why else ""))
        hist = self.history()
        last = (hist[0].get("generated_at") or hist[0].get("slot")) if hist else None
        return [{"name": "Briefings", "provider": "GEX PRO (from the sources above)", "pages": ["Briefings"],
                 "last_ok": last, "error": "not written yet: " + ", ".join(missing) if missing else None}]

    # ---------------------------------------------------------------- component contract
    def routes(self) -> dict:
        def get(q):
            if not self._lock.locked():                    # catch up on request too, but never wait on a background write
                self.tick(weekly=False)
            return 200, self.payload()
        return {"/api/briefings": get}

    def start(self) -> None:
        def loop():
            last_mirror = 0.0
            while not self._stop.is_set():
                try:
                    if datetime.now(timezone.utc).timestamp() - last_mirror > 3600:
                        last_mirror = datetime.now(timezone.utc).timestamp()
                        self.mirror()
                    self.tick()
                except Exception:
                    log.exception("briefing check failed")
                self._stop.wait(60)
        self._thread = threading.Thread(target=loop, daemon=True, name="briefings")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def build_static(self, data: Path, state: Path) -> dict:
        self.dir = state / "briefings"
        self.tick()
        data.mkdir(parents=True, exist_ok=True)
        (data / "briefings.json").write_text(json.dumps(self.payload()), encoding="utf-8")
        return {}
