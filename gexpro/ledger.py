"""The levels ledger: what the trader got at every half-hour, kept for good.

The owner, 14 Dec 2026: "are the levels being captured and snapshotted for every 30 minutes of every day? If not fix
this" (notes/prompts/upgrade-all.md, Phase 1). The workers already save one snapshot per calculation, and the paste
keeps only its latest. The ledger adds one row per market, source and paste slot, written once and never changed.

Slots are the paste's own times (gexsys/publish.py: every :00 and :30 ET, plus 9:45, while the futures trade). A
ledger day is trading day d's Globex day (marketcal.globex_day: the previous trading day's 18:00 ET to d's 17:00 ET),
as for the archive's 1-minute bars; every slot belongs to exactly one day.

A row is one JSON line in ledger/{M}-{SOURCE}/{YYYY-MM-DD}.jsonl:
  slot, day, market, source, writer      writer: "pc" (this PC) or "hosted" (the public build)
  state      the session state just before the slot (9:30 counts as the overnight session, when passes were 30 min apart)
  calc       the newest saved calculation of that source with asof at or before the slot and not UNAVAILABLE, no older
             than the age limit for that state (AGE; a cloud capture in the cash session CLOUD_RTH); null when there is
             none, and `why` says why. It holds the snapshot file, asof and age, status, regime, reference price, the
             expected move and every level the paste carries, by name, in index points and in futures points.
  map        the futures mapping the futures points use: in the cash session the one frozen with the plan (that
             source's newest calculation before 9:30 ET, within 30 h); otherwise the calculation's own (`calc_map`)
  contract, front, roll_week   the contract the futures prices are (Yahoo's continuous series), the active contract
             after the roll, and the roll-week flag (marketcal)
  payload    the paste the publisher froze for that slot, when this source made it (its prov= token: the shown worker
             falls back to OCC + LSE when Tradier fails), with its own calculation time. The publisher calculates at the
             slot, so the paste's calculation can be a pass after it: it is kept beside the row's calculation, never
             used as it. Null with `payload_why` otherwise.
  shown      this row holds the paste the trader got
  written_at, rebuilt   rebuilt is null, or {"file", "on"} for a row written more than LATE_AFTER after its slot
             (calc.rebuilt is the snapshot's own label: a morning the catch-up rebuilt, gexpro/catchup.py)
A row is never rewritten and never written twice (the day file only grows; its earlier bytes are checked unchanged
before each write). From LIVE_FROM every slot gets a row, with a calculation or a reason. Earlier slots get a row only
where a snapshot still exists: the backfill, every row rebuilt.

Studies read `calc` (no look-ahead: tools/stress/lookahead_audit.py L13); `payload` is the record of what was pasted.

Two writers. This PC (writer "pc"): every worker's folder, rows in %LOCALAPPDATA%/gexsys/ledger, finished Tradier days
copied to the private repo. The hosted build (writer "hosted", the public OCC estimate): the same rows in the build's
state on every build (state/ledger), and each finished day added once, gzipped, to the public archive branch as
ledger/{M}-OCC/{day}.jsonl.gz by the archive step (gexpro/archive.py; audit L15). The build's state keeps 7 days of
snapshots, so its backfill starts there; a day already on the branch is never written again.

A third writer, "cloud": the private repo's Tradier capture (gexpro/cloud_capture.py write_ledger) writes the rows of
the slots since its previous capture into its own tar.gz, sealed by GitHub's upload time. This PC's pull adds them to
its day files where it has no row for the slot, with that proof; the first row written for a slot is the one kept, and
a cloud row stays in the release where this PC's own came first.
"""
from __future__ import annotations

import contextlib
import gzip
import json
import logging
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional

from gexsys import atomic, freshness, marketcal, publish

log = logging.getLogger("gexpro.ledger")

VERSION = 1
LIVE_FROM = date(2026, 12, 15)          # the first ledger day with a row for every slot (the Globex day from 14 Dec 18:00 ET)
WRITE_AFTER = timedelta(minutes=3)      # a slot's row is written this long after it at the earliest
LATE_AFTER = timedelta(minutes=30)      # a row written later than this after its slot is marked rebuilt
WAIT_MAX = timedelta(hours=6)           # how long a row waits for the cloud pull before it is written without it
PRE_OPEN_WINDOW = timedelta(hours=30)   # the plan's own window (gexpro/context.py, gexpro/archive.py)
LOOK_BACK = timedelta(days=3)           # how far `why` looks for the newest calculation before a slot
EVERY_S = 60
MIN = timedelta(minutes=1)
# the age limit of a row's calculation, by the session state just before the slot. This PC: Tradier passes about every
# 72 s in the cash session, OCC + LSE every 5 minutes, both every 30 minutes overnight and hourly when the futures are
# shut (configs/free_*.json refresh; the publisher wakes the worker at each slot). The hosted build runs every 3-6
# minutes while the futures trade, later when GitHub is slow.
AGE = {w: freshness.levels_age(w) for w in ("pc", "hosted", "cloud")}    # one table with the site's "behind" notes
CLOUD_RTH = 16 * MIN                    # a cloud capture runs every 15 minutes in the cash session
NAMES = {"TRADIER": "Tradier", "OCCLSE": "OCC + LSE", "OCC": "OCC estimate"}
WHERE = {"pc": "this PC", "hosted": "GitHub", "cloud": "the private repo's cloud capture"}


# ------------------------------------------------------------------------------------------------- days and slots
def ledger_day(slot: datetime) -> date:
    """The trading day whose Globex day holds this slot (a slot is always a time the futures trade)."""
    d = slot.astimezone(marketcal.NY).date()
    while not marketcal.is_trading_day(d):
        d += timedelta(days=1)
    if slot >= marketcal.globex_day(d)[1]:          # after d's halt: the next trading day's Globex day
        d += timedelta(days=1)
        while not marketcal.is_trading_day(d):
            d += timedelta(days=1)
    return d


def slots(d: date, cfg: Optional[publish.PublishConfig] = None) -> list[datetime]:
    """Every paste slot of ledger day d (ET, oldest first): the publisher's own rule, never a second clock."""
    if not marketcal.is_trading_day(d):
        return []
    lo, hi = marketcal.globex_day(d)
    return publish.slots_between(lo, hi, cfg or publish.PublishConfig())


def in_cash_session(slot: datetime) -> bool:
    """Whether a slot's levels use the mapping frozen with the plan: the cash session, its 9:30 open and its close
    (16:00, or 13:00 on an early close, holds a calculation of the session just ended)."""
    return "RTH" in (marketcal.session_state(slot), marketcal.session_state(slot - timedelta(seconds=1)))


def age_limit(slot: datetime, writer: str = "pc", capture: Optional[str] = None) -> timedelta:
    state = marketcal.session_state(slot - timedelta(seconds=1))
    if capture == "cloud" and state == "RTH":
        return CLOUD_RTH
    return AGE[writer][state]


# ------------------------------------------------------------------------------------------------- the snapshots
def _stem_time(day: str, stem: str) -> Optional[datetime]:
    try:
        return datetime.strptime(day + stem[:13], "%Y%m%d%H%M%S_%f").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def calcs(folder: Path, lo: datetime, hi: datetime) -> list[tuple[datetime, Path]]:
    """(time from the file name, file) of every saved calculation in [lo, hi], newest first. Snapshot files sit in UTC
    day folders named by their asof (gexsys/storage.py); the time is checked again from the file before use."""
    out = []
    day = lo.astimezone(timezone.utc).date()
    while day <= hi.astimezone(timezone.utc).date():
        sub = folder / day.strftime("%Y%m%d")
        if sub.is_dir():
            for f in sub.glob("*.json"):
                if f.name.endswith(".chain.json"):
                    continue
                t = _stem_time(sub.name, f.stem)
                if t is not None and lo <= t <= hi:
                    out.append((t, f))
        day += timedelta(days=1)
    return sorted(out, key=lambda x: x[0], reverse=True)


def _read(f: Path) -> Optional[dict]:
    try:
        s = json.loads(f.read_text(encoding="utf-8"))
        datetime.fromisoformat(s["asof"])
        return s
    except (OSError, ValueError, KeyError, TypeError):
        return None


def choose(folder: Path, slot: datetime, writer: str = "pc") -> tuple[Optional[Path], Optional[dict], Optional[str]]:
    """(file, summary, None) of the newest usable calculation at or before the slot within its age limit, or
    (None, None, why). Never looks past the slot: a file is used only when its own asof is at or before it."""
    widest = max(CLOUD_RTH, max(AGE[writer].values()))
    unusable = []
    for _, f in calcs(folder, slot - widest - MIN, slot + MIN):
        s = _read(f)
        if s is None:
            continue
        asof = datetime.fromisoformat(s["asof"])
        if asof > slot or slot - asof > age_limit(slot, writer, s.get("capture")):
            continue
        if s.get("status") == "UNAVAILABLE":
            unusable.append(s)
            continue
        return f, s, None
    return None, None, why_none(folder, slot, writer, unusable)


def why_none(folder: Path, slot: datetime, writer: str, unusable: list) -> str:
    limit = int(age_limit(slot, writer).total_seconds() // 60)
    if unusable:
        w = (unusable[0].get("warnings") or ["no reason given"])[-1]
        return (f"{len(unusable)} calculation{'' if len(unusable) == 1 else 's'} in the {limit} minutes before the slot "
                f"{'was' if len(unusable) == 1 else 'were'} unavailable ({str(w)[:160]})")
    for _, f in calcs(folder, slot - LOOK_BACK, slot):
        s = _read(f)
        if s is not None and datetime.fromisoformat(s["asof"]) <= slot and s.get("status") != "UNAVAILABLE":
            t = datetime.fromisoformat(s["asof"])
            return (f"no usable calculation in the {limit} minutes before the slot; the newest was "
                    f"{marketcal.day_text(t)} {marketcal.clock(t)} ET, {_age_text(slot - t)} before it")
    return f"no usable calculation in the {limit} minutes before the slot, nor in the {LOOK_BACK.days} days before it"


def _age_text(td: timedelta) -> str:
    m = int(td.total_seconds() // 60)
    return f"{m} min" if m < 120 else f"{m // 60} h {m % 60} min"


# ------------------------------------------------------------------------------------------------- one row
def _p(v) -> Optional[float]:
    if isinstance(v, dict):
        v = v.get("price")
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


CORE = ("zero_gamma", "call_wall", "put_wall", "max_positive", "max_negative", "abs_gamma")


def levels(s: dict) -> list[dict]:
    """Every price level the paste carries, by name, in index points: the core six, the ranked call/put/abs strikes,
    the concentrations, the nearest expiry's zero gamma, walls and ranked strikes (index, and ETF-only), the volume
    and open-interest walls, max pain by expiry and the expected move's anchor and bounds."""
    out: list[dict] = []

    def add(name: str, v, **kw) -> None:
        p = _p(v)
        if p is not None:
            out.append({"name": name, "index": round(p, 4), **{k: x for k, x in kw.items() if x is not None}})

    for k in CORE:
        add(k, s.get(k))
    for side in ("call", "put", "abs"):
        for i, x in enumerate(((s.get("ranked") or {}).get(side)) or []):
            add(f"{side}_{i + 1}", x)
    for i, x in enumerate(s.get("concentrations") or []):
        add(f"concentration_{i + 1}", x, sign=x.get("sign") if isinstance(x, dict) else None)
    e = s.get("extras") or {}
    n = e.get("nearest") or {}
    for k in ("zero_gamma", "call_wall", "put_wall"):
        add(f"nearest_{k}", n.get(k), expiry=n.get("expiration"))
    for key, pre in (("ranked", "nearest"), ("ranked_etf", "nearest_etf")):
        for side in ("call", "put", "abs"):
            for i, x in enumerate(((n.get(key) or {}).get(side)) or []):
                add(f"{pre}_{side}_{i + 1}", x, expiry=n.get("expiration"))
    for k in ("vol_call", "vol_put", "oi_call", "oi_put"):
        add(k, e.get(k))
    for x in e.get("max_pain") or []:
        if isinstance(x, dict):
            add("max_pain", x, expiry=x.get("expiration"))
    em = e.get("expected_move") or {}
    a = _p(em.get("anchor"))
    if a is not None:
        add("em_anchor", a)
        for span in ("daily", "weekly"):
            pts = _p(em.get(f"{span}_points"))
            if pts is not None:
                add(f"em_{span}_high", a + pts)
                add(f"em_{span}_low", a - pts)
    return out


def _map_of(s: Optional[dict]) -> Optional[dict]:
    m = (s or {}).get("futures_map") or {}
    if not isinstance(m.get("factor"), (int, float)):
        return None
    return {"factor": m["factor"], "offset": m.get("offset") or 0.0, "method": m.get("method"),
            "asof": s.get("asof"), "futures_ref_mode": m.get("futures_ref_mode")}


def frozen_map(folder: Path, d: date) -> Optional[dict]:
    """The mapping frozen with the plan: that source's newest usable calculation before d's 9:30 ET, within 30 h."""
    o = marketcal.rth_open_dt(d)
    for _, f in calcs(folder, o - PRE_OPEN_WINDOW, o):
        s = _read(f)
        if s and datetime.fromisoformat(s["asof"]) < o and s.get("status") != "UNAVAILABLE" and _map_of(s):
            return dict(_map_of(s), file=_rel(f))
    return None


def _rel(f: Path) -> str:
    return f"{f.parent.parent.name}/{f.parent.name}/{f.name}"


def _token(payload: str, key: str) -> Optional[str]:
    return next((kv[len(key) + 1:] for kv in payload.split(";") if kv.startswith(key + "=")), None)


def payloads(snapshots: Path, market: str) -> dict[str, dict]:
    """{slot "YYYY-MM-DD HH:MM" ET: {"text", "published_at", "prov", "calc_asof"}} from the publisher's files (each
    keeps only its latest paste: the ledger copies it before the next slot replaces it)."""
    out = {}
    for f in sorted(snapshots.glob(f"published_{market}-*.json")):
        try:
            p = json.loads(f.read_text(encoding="utf-8"))
            text = p["payload"]
            ts = _token(text, "ts")
            out[p["slot_et"]] = {"text": text, "published_at": p.get("published_at"), "prov": _token(text, "prov"),
                                 "calc_asof": datetime.fromtimestamp(int(ts) / 1000, timezone.utc).isoformat() if ts else None}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


def pastes_file(base: Path, market: str, d: date) -> Path:
    return base / "pastes" / market / f"{d.isoformat()}.jsonl"


def keep_pastes(base: Path, snapshots: Path, market: str) -> int:
    """Copy each paste the publisher froze into pastes/{M}/{ledger day}.jsonl (one line per slot, never changed), on
    every run, whether or not its row is due: the publisher's file holds only its latest paste, and a row can wait
    for the cloud pull past the next slot. Returns the number of pastes added."""
    added = 0
    for slot_et, p in payloads(snapshots, market).items():
        try:
            slot = datetime.strptime(slot_et, "%Y-%m-%d %H:%M").replace(tzinfo=marketcal.NY)
        except ValueError:
            continue
        path = pastes_file(base, market, ledger_day(slot))
        with locked(path):
            if slot_et not in {r["slot"] for r in read_rows(path)}:
                append_rows(path, [dict(p, slot=slot_et)])
                added += 1
    return added


def kept_pastes(base: Path, market: str, d: date) -> dict[str, dict]:
    """payloads() of ledger day d as kept by keep_pastes."""
    return {r["slot"]: r for r in read_rows(pastes_file(base, market, d))}


_LOOK_UP = object()


def build_row(folder: Path, market: str, source: str, slot: datetime, writer: str, now: datetime,
              role: str = "primary", pastes: Optional[dict] = None, frozen=_LOOK_UP) -> dict:
    """One row (see the module docstring). pastes: payloads() of this market (None: none kept); frozen: the day's
    frozen mapping (frozen_map, None when there is none), looked up when not given."""
    d = ledger_day(slot)
    state = marketcal.session_state(slot - timedelta(seconds=1))
    f, s, why = choose(folder, slot, writer)
    late = now - slot > LATE_AFTER
    row = {"v": VERSION, "slot": slot.astimezone(marketcal.NY).isoformat(), "day": d.isoformat(), "market": market,
           "source": source, "writer": writer, "role": role, "state": state, "calc": None, "why": why,
           "map": None, "calc_map": None, "contract": None, "front": marketcal.front_contract(market, d),
           "roll_week": marketcal.roll_week(d), "payload": None, "payload_why": None, "shown": False,
           "written_at": now.astimezone(timezone.utc).isoformat(), "rebuilt": None}
    if s is not None:
        asof = datetime.fromisoformat(s["asof"])
        in_session = in_cash_session(slot)
        fm = (frozen_map(folder, d) if frozen is _LOOK_UP else frozen) if in_session else None
        own = _map_of(s)
        use = dict(fm, kind="frozen with the plan before 9:30 AM ET") if fm else (
            dict(own, kind="the calculation's own" + (" (no calculation before 9:30 AM ET)" if in_session else "")) if own else None)
        fut = (lambda p: round(p * use["factor"] + use["offset"], 2)) if use else (lambda p: None)
        em = ((s.get("extras") or {}).get("expected_move")) or {}
        row.update(
            calc={"file": _rel(f), "asof": asof.isoformat(), "age_s": round((slot - asof).total_seconds(), 1),
                  "status": s.get("status"), "chain": s.get("chain"), "provider": s.get("provider"),
                  "capture": s.get("capture"), "cloud_seal": s.get("cloud_seal"), "rebuilt": s.get("rebuilt"),
                  "regime": s.get("regime"),
                  "net": s.get("net"), "ref": s.get("ref_price"), "ref_quality": s.get("ref_quality"),
                  "em": {k: em.get(k) for k in ("anchor", "daily_points", "daily_iv", "weekly_points", "weekly_iv")
                         if em.get(k) is not None} or None,
                  "levels": [dict(x, fut=fut(x["index"])) for x in levels(s)]},
            map=use, calc_map=own, contract=marketcal.continuous_contract(market, asof))
    if late:
        row["rebuilt"] = {"file": row["calc"]["file"] if row["calc"] else None, "on": now.astimezone(timezone.utc).date().isoformat()}
    key = slot.astimezone(marketcal.NY).strftime("%Y-%m-%d %H:%M")
    p = (pastes or {}).get(key)
    if p and p.get("prov") == source:
        after = None
        if p.get("calc_asof"):
            after = round((datetime.fromisoformat(p["calc_asof"]) - slot).total_seconds(), 1)
        row.update(payload={"text": p["text"], "published_at": p.get("published_at"), "calc_asof": p.get("calc_asof"),
                            "calc_after_slot_s": after}, shown=True)
    elif p:
        row["payload_why"] = f"the paste at this slot came from {NAMES.get(p.get('prov'), p.get('prov'))}"
    elif role == "comparison":
        row["payload_why"] = "this source's worker freezes no paste (a comparison beside the shown one)"
    elif writer == "cloud":
        row["payload_why"] = "a cloud capture keeps no paste: the paste is frozen on this PC"
    elif d < LIVE_FROM:
        row["payload_why"] = "not kept: before the ledger the app kept only its latest paste"
    else:
        row["payload_why"] = "no paste was frozen at this slot"
    return row


# --------------------------------------------------------------------------------------------------- the readers
VIEW_DAYS = 5                             # the pages read the last five ledger days (trading days)
VIEW_LEVELS = ("zero_gamma", "call_wall", "put_wall")


def view_row(r: dict) -> dict:
    """A row as the pages read it: the calculation only, never the paste (studies and pages read `calc`: no
    look-ahead), with the three levels the strip names in index and futures points."""
    c = r.get("calc")
    out = {"slot": r.get("slot"), "state": r.get("state"), "writer": r.get("writer"), "why": r.get("why"),
           "rebuilt": bool(r.get("rebuilt")), "calc": None}
    if c:
        out["calc"] = {"asof": c.get("asof"), "age_s": c.get("age_s"), "regime": c.get("regime"), "net": c.get("net"),
                       "ref": c.get("ref"), "cloud": c.get("capture") == "cloud", "sealed": bool(c.get("cloud_seal")),
                       "rebuilt": bool(c.get("rebuilt")),
                       "levels": {x["name"]: {"index": x["index"], "fut": x.get("fut")}
                                  for x in c.get("levels") or [] if x.get("name") in VIEW_LEVELS}}
    return out


def view_day(base: Path, key: str, d: date, now: datetime, cfg: Optional[publish.PublishConfig] = None) -> dict:
    """Ledger day d of one folder for the pages: every slot already due (a later slot is not shown: no future), its
    row when there is one, and why not when there is none."""
    rows = {r.get("slot"): r for r in read_rows(day_file(base, key, d))}
    every = slots(d, cfg)
    out = []
    for s in every:
        if s + WRITE_AFTER > now:
            break
        iso = s.astimezone(marketcal.NY).isoformat()
        r = rows.get(iso)
        v = view_row(r) if r else {"slot": iso, "calc": None, "missing": True, "why": (
            "before the ledger began (15 Dec 2026), only slots with a saved calculation have a row"
            if d < LIVE_FROM else "not written yet")}
        v["cash"] = in_cash_session(s)
        out.append(v)
    return {"day": d.isoformat(), "slots": len(every), "rows": out}


# ------------------------------------------------------------------------------------------------- the day files
def day_file(base: Path, key: str, d: date) -> Path:
    return base / key / f"{d.isoformat()}.jsonl"


def read_rows(path: Path) -> list[dict]:
    """The rows of one day file; a damaged line is skipped (and kept: the file is never rewritten without it)."""
    try:
        return read_rows_bytes(path.read_bytes())
    except OSError:
        return []


def read_rows_bytes(b: bytes) -> list[dict]:
    """The rows in a day file's bytes (see read_rows)."""
    out = []
    for ln in b.split(b"\n"):
        if ln.strip():
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if isinstance(r, dict) and isinstance(r.get("slot"), str):
                out.append(r)
    return out


def _try_lock(fh) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(fh) -> None:
    with contextlib.suppress(OSError):
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def locked(path: Path, wait_s: float = 30.0):
    """One writer at a time for a day file, across threads and processes: an OS lock on {file}.lock (one handle each,
    so threads exclude each other too), released by the OS if its holder dies, so no lock is ever taken over. Raises
    TimeoutError when another writer holds it longer than wait_s."""
    lock = path.with_name(path.name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    end = time.monotonic() + wait_s
    with open(lock, "a+b") as fh:
        while not _try_lock(fh):
            if time.monotonic() > end:
                raise TimeoutError(f"{path.name} is being written by another writer")
            time.sleep(0.05)
        try:
            yield
        finally:
            _unlock(fh)


def append_rows(path: Path, rows: list[dict]) -> None:
    """Add rows to a day file: whole-or-nothing, and only if the file's earlier bytes stay exactly as they were. The
    caller holds locked(path) and has read the file's slots inside it."""
    try:
        old = path.read_bytes()
    except FileNotFoundError:
        old = b""
    if old and not old.endswith(b"\n"):
        old += b"\n"                         # a line cut by a crash stays, closed; never removed
    new = old + b"".join((json.dumps(r, separators=(",", ":"), sort_keys=True) + "\n").encode() for r in rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic.write_bytes(path, new, durable=True)
    if not path.read_bytes().startswith(old):
        raise RuntimeError(f"{path.name}: earlier rows changed while writing")


def pack(path: Path) -> Optional[Path]:
    """A finished day's copy for the private repo: {day}.jsonl.gz beside it, gzip with no time in it (the same bytes
    every time), written once; None when the day has no rows."""
    if not path.exists():
        return None
    gz = path.with_name(path.name + ".gz")
    if not gz.exists():
        atomic.write_bytes(gz, gzip.compress(path.read_bytes(), mtime=0), durable=True)
    return gz


# ------------------------------------------------------------------------------------------------- the public copy
ARCHIVE_DIR = "ledger"                  # on the public archive branch: ledger/{M}-OCC/{day}.jsonl.gz
KEEP_ARCHIVED_DAYS = 8                  # the build's state keeps a day this long after it is on the branch


def archive_files(state: Path) -> dict[str, Path]:
    """{branch path: local .gz} of every finished hosted day in the build's state (state/ledger/{M}-OCC/{day}.jsonl.gz,
    written once the day was done). The archive step adds those the branch does not have."""
    base = Path(state) / "ledger"
    done = _load_json(base / "ledger.json").get("done") or {}
    out = {}
    for gz in sorted(base.glob("*-OCC/*.jsonl.gz")):
        key, day = gz.parent.name, gz.name[:-len(".jsonl.gz")]
        if done.get(key) and day <= done[key]:
            out[f"{ARCHIVE_DIR}/{key}/{gz.name}"] = gz
    return out


def prune_archived(state: Path, on_branch: set[str], today: date) -> int:
    """Remove from the build's state the day files (and their pastes) already on the branch and older than
    KEEP_ARCHIVED_DAYS: the branch holds them for good, the state cache stays small. Returns the files removed."""
    base, n = Path(state) / "ledger", 0
    for branch_path, gz in archive_files(state).items():
        d = date.fromisoformat(gz.name[:-len(".jsonl.gz")])
        if branch_path not in on_branch or (today - d).days <= KEEP_ARCHIVED_DAYS:
            continue
        market = gz.parent.name.split("-", 1)[0]
        for f in (gz, gz.with_name(gz.name[:-3]), gz.with_name(gz.name[:-3] + ".lock"),
                  pastes_file(base, market, d), pastes_file(base, market, d).with_name(f"{d.isoformat()}.jsonl.lock")):
            with contextlib.suppress(FileNotFoundError):
                f.unlink()
                n += 1
    return n


def _load_json(f: Path) -> dict:
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------------------------------------------- the writer
class Ledger:
    """Writes the rows of every (market, source) folder it is given, for the slots that are due, and backfills the
    past from the snapshots still kept. keys() -> [(market, folder key, role)], e.g. ("NQ", "NQ-TRADIER", "primary").
    ready(key, slot) -> whether that slot may be written yet (this PC's Tradier rows wait for a cloud pull after the
    slot and after this app started, so a capture made while the PC was off is in the row; at most WAIT_MAX after the
    later of the two). Pastes are kept as they are published (keep_pastes), so a row that waits keeps its paste."""
    name = "ledger"

    def __init__(self, snapshots: Optional[Path], base: Optional[Path], keys: Callable[[], Iterable[tuple[str, str, str]]],
                 writer: str = "pc", cfg: Optional[publish.PublishConfig] = None,
                 ready: Optional[Callable[[str, datetime], bool]] = None, clock: Callable[[], float] = time.time,
                 backup=None, first_day: Optional[date] = None):
        self.keys, self.writer = keys, writer
        self.cfg = cfg or publish.PublishConfig()
        self.ready = ready or (lambda key, slot: True)
        self.clock = clock
        self.backup = backup
        self.first_day = first_day
        self.state = {"done": {}, "last_ok": None, "error": None, "written": 0}
        if snapshots is not None and base is not None:     # the hosted build gives its folders in build_static
            self._at(Path(snapshots), Path(base))
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.started = False
        self.started_at: Optional[datetime] = None
        self._pushed = 0.0

    def _at(self, snapshots: Path, base: Path) -> None:
        self.snapshots, self.base = snapshots, base
        self.state_path = self.base / "ledger.json"
        self.state = self._load()

    def _load(self) -> dict:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"done": {}, "last_ok": None, "error": None, "written": 0}

    def _save(self) -> None:
        atomic.write_text(self.state_path, json.dumps(self.state, indent=1, sort_keys=True))

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), timezone.utc)

    def _wait_from(self, slot: datetime) -> datetime:
        """A row waits for the cloud pull at most WAIT_MAX after its slot or after this app started, whichever is
        later: after a day off, the first pull (a minute after the start) brings in the day's cloud captures."""
        return max(slot, self.started_at) if self.started_at else slot

    def oldest_day(self, key: str) -> Optional[date]:
        """The ledger day of the oldest snapshot in this folder (where the backfill starts)."""
        folder = self.snapshots / key
        days = sorted(p.name for p in folder.iterdir() if p.is_dir() and p.name.isdigit() and len(p.name) == 8) \
            if folder.is_dir() else []
        for name in days:
            ts = [t for f in (folder / name).glob("*.json") if (t := _stem_time(name, f.stem))]
            if ts:
                return ledger_day(min(ts))
        return None

    def run_once(self, now: Optional[datetime] = None) -> dict:
        """Write every due row. Returns {"rows": n, "days": n}."""
        now = now or self._now()
        got = {"rows": 0, "days": 0}
        if getattr(self, "base", None) is None:          # a hosted ledger before its build gave it the state folder
            return got
        with self._lock:
            try:
                keys = list(self.keys())
                for market in sorted({k[0] for k in keys}):
                    keep_pastes(self.base, self.snapshots, market)
                for market, key, role in keys:
                    got = self._key(market, key, role, now, got)
                self.state.update(last_ok=now.isoformat(), error=None)
            except Exception as e:          # noqa: BLE001 - shown on Data health, never only in the log
                log.exception("ledger")
                self.state["error"] = f"{type(e).__name__}: {str(e)[:200]}"
            self._save()
        return got

    def _key(self, market: str, key: str, role: str, now: datetime, got: dict) -> dict:
        folder, source = self.snapshots / key, key.split("-", 1)[1]
        done = self.state["done"].get(key)
        start = date.fromisoformat(done) + timedelta(days=1) if done else (self.first_day or self.oldest_day(key) or LIVE_FROM)
        today = ledger_day(now)
        d = start
        while d <= today:
            if not marketcal.is_trading_day(d):
                d += timedelta(days=1)
                continue
            path = day_file(self.base, key, d)
            pastes = kept_pastes(self.base, market, d)
            with locked(path):                    # another writer's rows are read inside the lock: a slot is written once
                have = {r.get("slot") for r in read_rows(path)}
                frozen, new, waiting = _LOOK_UP, [], False
                for slot in slots(d, self.cfg):
                    iso = slot.astimezone(marketcal.NY).isoformat()
                    if iso in have:
                        continue
                    if now < slot + WRITE_AFTER:
                        waiting = True
                        break
                    if not self.ready(key, slot) and now < self._wait_from(slot) + WAIT_MAX:
                        waiting = True
                        break
                    if frozen is _LOOK_UP and in_cash_session(slot):
                        frozen = frozen_map(folder, d)
                    row = build_row(folder, market, source, slot, self.writer, now, role, pastes, frozen)
                    if row["calc"] is None and d < LIVE_FROM:
                        continue                  # before the ledger: a row only where a snapshot still exists
                    new.append(row)
                if new:
                    append_rows(path, new)
                    got["rows"] += len(new)
                    self.state["written"] = self.state.get("written", 0) + len(new)
            if waiting:
                break
            if marketcal.globex_day(d)[1] + WRITE_AFTER <= now:
                if key.endswith("-TRADIER") or self.writer == "hosted":
                    pack(path)                    # the copy that leaves: the private repo, or the public archive
                self.state["done"][key] = d.isoformat()
                got["days"] += 1
            d += timedelta(days=1)
        return got

    # -------------------------------------------------------------------------------- Data health
    def today_counts(self, key: str, now: datetime) -> dict:
        """Today's ledger day: slots due (written or not), rows with a calculation, rows without one, slots overdue
        (due + 30 min and still not written), and the newest row without a calculation."""
        d = ledger_day(now)
        rows = {r["slot"]: r for r in read_rows(day_file(self.base, key, d))}
        due = [s for s in slots(d, self.cfg) if s + WRITE_AFTER <= now]
        filled = [s for s in due if (r := rows.get(s.astimezone(marketcal.NY).isoformat())) and r.get("calc")]
        empty = [rows[k] for s in due if (k := s.astimezone(marketcal.NY).isoformat()) in rows and not rows[k].get("calc")]
        # not written though due: only from LIVE_FROM (before it a slot without a snapshot gets no row), and only once
        # the writer had no reason to wait (the cloud pull)
        overdue = [s for s in due if d >= LIVE_FROM and s.astimezone(marketcal.NY).isoformat() not in rows
                   and now - s > LATE_AFTER and (self.ready(key, s) or now >= self._wait_from(s) + WAIT_MAX)]
        return {"day": d, "due": len(due), "filled": len(filled), "empty": empty, "overdue": overdue}

    def sources(self) -> list:
        if not self.started:
            return []
        now = self._now()
        by_source: dict[str, list] = {}
        for market, key, role in self.keys():
            by_source.setdefault(key.split("-", 1)[1], []).append((market, key))
        out = []
        for source, mk in sorted(by_source.items()):
            counts = {m: self.today_counts(k, now) for m, k in mk}
            day = next(iter(counts.values()))["day"] if counts else ledger_day(now)
            parts = [f"{m} {c['filled']} of {c['due']}" for m, c in sorted(counts.items())]
            empty = sorted((r for c in counts.values() for r in c["empty"]), key=lambda r: r["slot"])
            overdue = sorted(s for c in counts.values() for s in c["overdue"])
            where = (f"kept for good in ledger/ on {WHERE[self.writer]}" if self.writer != "hosted" else
                     f"kept in the build's state; each finished day added once to the public archive branch "
                     f"(ledger/{{M}}-OCC/, {len(_load_json(self.base.parent / 'archive-ledger.json') or [])} files so far)")
            detail = (f"half-hours with levels today (ledger day {marketcal.day_text(day)}): {', '.join(parts)}. "
                      f"One row per paste slot, {where}"
                      + (f"; finished Tradier days copied to the private repo's branch ledger "
                         f"({len((self.backup.state or {}).get('pushed') or {})} so far)"
                         if source == "TRADIER" and self.backup is not None else "")
                      + ".")
            note = None
            if empty:
                r = empty[-1]
                t = datetime.fromisoformat(r["slot"])
                note = f"last half-hour without levels: {r['market']} {marketcal.clock(t)} ET ({r['why']})"
            err = self.state.get("error")
            if overdue:
                err = "; ".join(x for x in (err, f"{len(overdue)} slot(s) not written 30 minutes after their time, the "
                                            f"oldest {marketcal.clock(overdue[0])} ET") if x)
            if source == "TRADIER" and self.backup is not None and self.backup.state.get("error"):
                err = "; ".join(x for x in (err, f"private copy: {self.backup.state['error']}") if x)
            out.append({"name": f"Levels ledger: {NAMES.get(source, source)} ({WHERE[self.writer]})",
                        "provider": "GEX PRO's own calculations (gexpro/ledger.py)", "pages": ["Data health"],
                        "last_ok": self.state.get("last_ok"), "error": err or None, "note": note, "fresh_h": 1,
                        "detail": detail})
        return out

    # -------------------------------------------------------------------------------- the private copy
    def closed(self, rel: str) -> bool:
        """Whether a file (path relative to the ledger folder) goes to the private repo: a finished Tradier day's .gz
        copy (OCC + LSE rows never leave this PC: LSE is local only)."""
        parts = rel.split("/")
        if len(parts) != 2 or not parts[0].endswith("-TRADIER") or not parts[1].endswith(".jsonl.gz"):
            return False
        done = self.state.get("done", {}).get(parts[0])
        return bool(done) and parts[1][:-9] <= done

    # -------------------------------------------------------------------------------- app component
    def view(self, market: str, days: int = VIEW_DAYS, now: Optional[datetime] = None) -> dict:
        """The last `days` ledger days of the market's shown source (role primary), oldest first, for the pages."""
        now = now or self._now()
        out = {"market": market, "writer": self.writer, "where": WHERE[self.writer], "now": now.isoformat(),
               "key": None, "source": None, "days": []}
        key = next((k for m, k, role in self.keys() if m == market and role == "primary"), None)
        if key is None or getattr(self, "base", None) is None:
            out["why"] = f"no levels source runs for {market} here"
            return out
        src = key.split("-", 1)[1]
        out.update(key=key, source=NAMES.get(src, src))
        d = ledger_day(now)
        for _ in range(4 * days + 10):
            if len(out["days"]) == days:
                break
            v = view_day(self.base, key, d, now, self.cfg) if marketcal.is_trading_day(d) else None
            if v and v["rows"]:                          # a day not begun yet (Friday evening: Monday's) is not shown
                out["days"].append(v)
            d -= timedelta(days=1)
        out["days"].reverse()
        return out

    def _view(self, q):
        m = (q.get("market") or [""])[0].upper()
        if m not in {k[0] for k in self.keys()}:
            return 404, {"error": "unknown market"}
        try:
            n = max(1, min(VIEW_DAYS, int((q.get("days") or [VIEW_DAYS])[0])))
        except ValueError:
            n = VIEW_DAYS
        return 200, self.view(m, n)

    def routes(self) -> dict:
        return {"/api/ledger": self._view} if self.writer == "pc" else {}

    def busy(self) -> bool:
        return False

    BACKUP_EVERY_S = 600

    def start(self) -> None:
        if self.writer == "hosted":                      # the hosted build writes in build_static, never in a thread
            return
        self.started = True
        self.started_at = self._now()

        def loop():
            while not self._stop.wait(EVERY_S):
                try:
                    self.run_once()
                    if self.backup is not None and time.time() - self._pushed >= self.BACKUP_EVERY_S:
                        self._pushed = time.time()
                        self.backup.run_once()
                except Exception:          # noqa: BLE001 - the loop must outlive any error
                    log.exception("ledger loop")
        threading.Thread(target=loop, daemon=True, name="ledger").start()

    def stop(self) -> None:
        self._stop.set()

    def build_static(self, data, state) -> dict:
        """The hosted build: this build's rows, in its state (the archive step adds finished days to the branch)."""
        if self.writer != "hosted":
            return {}
        self._at(Path(state) / "snapshots", Path(state) / "ledger")
        self.started = True
        self.run_once()
        data = Path(data)
        data.mkdir(parents=True, exist_ok=True)
        for m in sorted({k[0] for k in self.keys()}):         # the pages' copy: data/ledger-{M}.json
            atomic.write_text(data / f"ledger-{m}.json", json.dumps(self.view(m)))
        return {}
