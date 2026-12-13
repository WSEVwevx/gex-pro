"""The Backtesting tab's studies (Phases 2-6) as one file: data/studies.json on the hosted site, /api/studies locally.

The three studies (gexpro/reaction_lab.py, gexpro/splits.py, gexpro/rules.py) take a few seconds together, and their
inputs change at most a few times a day, so the result is recomputed only when a key changes: the track-record and
archive branch heads, the definition files and the study code. Otherwise the copy saved in the state folder is reused.
A failed run keeps the last good result and says so (with its own computed-at time); nothing is shown as newer than
it is.

What the page shows per market:
  verdict       "no proven edge yet", unless a study has evidence, each named with its direction: a level type whose
                interval excludes 0 and whose p-value survives Benjamini-Hochberg (q = 0.10) across that market's tested
                level types; a split that survives its own Benjamini-Hochberg; a rule whose interval excludes 0 with a
                p-value below 0.05 after adjusting for every try.
  needs         per study: sessions it has, sessions it needs and the date that is reached at today's rate (trading
                days from marketcal, after the last data day). The rates (best case, all labelled estimates):
                  level reaction  per level type: 20 x the sessions that have that level / its touches; the smallest
                                  (every session has every level type now: the 9:30 pastes, which give C1-C3 and
                                  P1-P3, started after the track record did, so have and need count the sessions
                                  with that level)
                  splits          per split: 20 x the market's sessions / its smallest group; the smallest
                (the date is the (need - have)-th trading day after the last data day)
                  rules           20 training sessions + 30 / (counted touches per track-record session); "have" counts
                                  the track-record sessions that also have 1-minute bars (the ones the rule can use)
                A study whose series has stopped gets no date: when more than PAUSE_AFTER sessions have closed
                (marketcal) after the series' newest graded session (history.csv, status "graded"), each row says
                "paused" with that date and the reason (the newest note of a session that was not graded). The build
                time is made once in payload(); the viewer's clock is never used.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import math
import os
import subprocess
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from gexsys import atomic, marketcal
from gexsys.quant import strategies as Q

from . import reaction_lab as L
from . import rules as R
from . import splits as S

log = logging.getLogger("gexpro.studies")
CODE = ["reaction_lab.py", "splits.py", "rules.py", "uncertainty.py", "studies.py"]
DEFS = {"level_reaction": L.DEFINITION, "splits": S.DEFINITION, "rules": R.DEFINITION}
STRATEGIES = ("gamma_reversion", "opening_range", "variance_premium", "opex_pin")    # the Quant tab's Edge lab rows
STRAT_DEFS = {n: L.ROOT / "studies" / "rules" / f"{n}_v1.json" for n in STRATEGIES}
STRAT_CODE = [L.ROOT / "gexsys" / "quant" / f for f in ("strategies.py", "edge.py", "stats.py")]
SHIFT_UP, SHIFT_DOWN = {"NQ": 5.0, "ES": 1.0}, {"NQ": -5.0, "ES": -1.0}
FETCH_EVERY_S = 300        # 12 Dec 2026: every request ran `git fetch` (~0.6 s) and the first visitor after a new
WARM_EVERY_S = 300         # commit waited 2-7 s for the recompute; now fetched at most every 5 min and recomputed
_fetched = {"at": None}    # in the background, one run per series at a time
_locks = {"main": threading.Lock(), "tradier": threading.Lock()}
PAUSE_AFTER = 5                                  # closed sessions with no grade before a series counts as stopped
SERIES = "main track record"                     # the hosted site's studies read it (paused since 20 Nov 2026)
# fix 5 (12 Dec 2026): locally the studies also run on the Tradier record (trackrecord/tradier_series.py), the same
# folder layout as the track-record branch; its result never leaves this PC (never in build_static)
SERIES_NAMES = {"main": SERIES, "tradier": "Tradier record (this PC)"}
SPLIT_LABEL = {"regime": "gamma regime", "zg_distance": "distance from zero gamma", "vol_tercile": "VIX / VXN third",
               "event_day": "event day", "weekday": "weekday", "opex_week": "opex week", "zero_dte_tercile": "0DTE share third"}


# ---------------------------------------------------------------- cache key
def tradier_dir() -> Path:
    from trackrecord.tradier_series import _default_dir
    return _default_dir()


def read_folder(folder: Path) -> dict[str, bytes]:
    """A record folder as the same {path: bytes} dict read_branch gives: history.csv, sessions/, minutes/, pastes/."""
    out = {}
    for f in sorted(folder.rglob("*")) if folder.is_dir() else []:
        rel = f.relative_to(folder).as_posix()
        if f.is_file() and (rel == "history.csv" or rel.startswith(("sessions/", "minutes/", "pastes/"))):
            out[rel] = f.read_bytes()
    return out


def record_files(series: str = "main") -> dict[str, bytes]:
    want = lambda f: f == "history.csv" or f.startswith(("sessions/", "minutes/", "pastes/"))
    return read_folder(tradier_dir()) if series == "tradier" else L.read_branch(want=want)


def key(series: str = "main") -> str:
    """Branch heads (or the Tradier record's files), the build's own commit (any code the studies call), definitions
    and study code: any change recomputes."""
    git = lambda *a: subprocess.run(["git", *a], cwd=L.ROOT, capture_output=True, text=True).stdout.strip()
    if _fetched["at"] is None or time.monotonic() - _fetched["at"] >= FETCH_EVERY_S:
        _fetched["at"] = time.monotonic()
        git("fetch", "-q", "origin", "track-record", "archive")
    h = hashlib.sha256(series.encode())
    for part in (git("rev-parse", "origin/track-record"), git("rev-parse", "origin/archive"), git("rev-parse", "HEAD")):
        h.update(part.encode())
    if series == "tradier":
        for name, b in read_folder(tradier_dir()).items():
            h.update(name.encode() + hashlib.sha256(b).digest())
    for p in [*DEFS.values(), *STRAT_DEFS.values(), *STRAT_CODE, R.TRIES, *(Path(__file__).parent / f for f in CODE)]:
        h.update(p.read_bytes())
    for p in sorted(R.BACKFILL.glob("*/*.json")):                 # backfilled bars (committed, so also in HEAD)
        h.update(p.name.encode() + p.read_bytes())
    h.update(last_close_day(datetime.now(timezone.utc)).encode())   # "paused" counts closes: re-check after each one
    return h.hexdigest()


def last_close_day(now: datetime) -> str:
    """The day of the newest regular-session close at or before now."""
    return marketcal.last_close(now).astimezone(marketcal.NY).date().isoformat()


# ---------------------------------------------------------------- sample needed
def trading_days_after(d: str, n: int) -> str:
    day, k = date.fromisoformat(d), 0
    while k < n:
        day += timedelta(days=1)
        k += marketcal.is_trading_day(day)
    return day.isoformat()


def closed_since(last: str, now: datetime) -> int:
    """Sessions after day `last` whose regular-session close is at or before now."""
    day, end, n = date.fromisoformat(last) + timedelta(days=1), now.astimezone(marketcal.NY).date(), 0
    while day <= end:
        n += marketcal.is_trading_day(day) and marketcal.rth_close_dt(day) <= now
        day += timedelta(days=1)
    return n


def first_verdict(row: dict, first: Optional[str], last: Optional[str]) -> Optional[str]:
    """An Edge lab row still "too few": the trading day it reaches its minimum sample at the pace so far (its n per
    trading day from the series' first to its newest session), an estimate; None when the pace is 0 or unknown."""
    n, need = row.get("n") or 0, row.get("min_n")
    if row.get("status") != "few" or not need or not n or not first or not last:
        return None
    days, d = 0, date.fromisoformat(first)
    while d <= date.fromisoformat(last):
        days += marketcal.is_trading_day(d)
        d += timedelta(days=1)
    return trading_days_after(last, math.ceil((need - n) * days / n)) if days else None


def short_note(note: str) -> str:
    """A track-record note without its pointer to other records (the smile record is local only: never on the site)."""
    for cut in (": see the ", "; see the "):
        note = note.split(cut, 1)[0]
    return note.strip().rstrip(".")


def series_state(history: Optional[bytes]) -> dict[str, dict]:
    """{market: {"graded_through", "reason"}} from a track record's history.csv: its newest graded session and the
    note of its newest session after that which was not graded (shortened; None when none has a note)."""
    out: dict[str, dict] = {}
    if not history:
        return out
    notes: dict[str, list[tuple[str, str]]] = {}
    for r in csv.DictReader(io.StringIO(history.decode("utf-8"))):
        m, d = r.get("market"), r.get("session") or ""
        st = out.setdefault(m, {"graded_through": None, "reason": None})
        if r.get("status") == "graded":
            st["graded_through"] = max(st["graded_through"] or d, d)
        elif (r.get("note") or "").strip():
            notes.setdefault(m, []).append((d, short_note(r["note"])))
    for m, st in out.items():
        after = [x for x in notes.get(m, []) if x[0] > (st["graded_through"] or "")]
        st["reason"] = max(after)[1] if after else None
    return out


def need_row(study: str, have: int, need: Optional[int], last: str, basis: str, now: Optional[datetime] = None,
             series: Optional[dict] = None) -> dict:
    row = {"study": study, "have": have, "need": need, "basis": basis}
    if need is not None:
        row["reached"] = have >= need
        row["est_date"] = None if have >= need else trading_days_after(last, need - have)
    g = (series or {}).get("graded_through")
    if now is not None and g and closed_since(g, now) > PAUSE_AFTER:
        row.update(est_date=None, paused_since=g, paused_reason=series.get("reason"), series=series.get("name", SERIES))
    return row


def needs(m: str, lab_rows: list[dict], split_tests: list[dict], sessions: int, touches_per_session: Optional[float],
          rule_sessions: int, last: str, d_rules: dict, now: Optional[datetime] = None,
          series: Optional[dict] = None) -> list[dict]:
    """`rule_sessions`: the sessions the rule tester can use (track-record sessions with 1-minute bars). `now`: the
    build time; with `series` ({"graded_through", "reason"}) a stopped series gets "paused" instead of a date."""
    lvl = [(math.ceil(20 * r["all"]["sessions"] / r["all"]["touches"]) - r["all"]["sessions"], r) for r in lab_rows
           if r["all"]["touches"]]
    _, r = min(lvl, key=lambda x: x[0]) if lvl else (None, None)
    out = [need_row("level_reaction", r["all"]["sessions"] if r else sessions,
                    math.ceil(20 * r["all"]["sessions"] / r["all"]["touches"]) if r else None, last,
                    f"nearest level type {r['type']}: 20 touches at {r['all']['touches']} in its {r['all']['sessions']} sessions"
                    if r else "no level touched yet", now, series)]
    sp = []
    for t in split_tests:
        g = [v["sessions"] for v in t["groups"].values()]
        if min(g) > 0:
            sp.append((math.ceil(20 * sessions / min(g)), t))
    n, t = min(sp, key=lambda x: x[0]) if sp else (None, None)
    out.append(need_row("splits", sessions, n, last, f"nearest split {SPLIT_LABEL.get(t['split'], t['split'])}: 20 sessions in its smallest group; "
                        f"the other {len(split_tests) - 1} need as long or longer" if t
                        else "every split has an empty group", now, series))
    k0, oos = d_rules["walk_forward"]["min_train_sessions"], d_rules["min_oos_trades"]
    n = k0 + math.ceil(oos / touches_per_session) if touches_per_session else None
    out.append(need_row("rules", rule_sessions, n, last,
                        f"sessions with 1-minute futures bars: {k0} to train + {oos} trades at {touches_per_session:.2f} "
                        f"touches per session (best case)"
                        if touches_per_session else "no level touched yet", now, series))
    return out


# ---------------------------------------------------------------- the page's file
def _lab_row(r: dict, up: dict, down: dict) -> dict:
    c, keep = r["all"], ("sessions", "touches", "small", "reject", "baseline", "difference", "interval", "interval_method",
                         "p_value", "sessions_needed_80pct", "headline", "unavailable")
    row = {"type": r["type"], **{k: c[k] for k in keep if k in c}}
    nr = r["no_roll_weeks"]
    row["no_roll_weeks"] = {"touches": nr["touches"], "difference": nr.get("difference")}
    row["shifted"] = {f"{SHIFT_UP[r['market']]:+g}": up.get("difference"), f"{SHIFT_DOWN[r['market']]:+g}": down.get("difference")}
    return row


def payload(lab: dict, splits: dict, rules: dict, sessions: list[dict], archive_days: dict[str, int],
            series: Optional[dict[str, dict]] = None, now: Optional[datetime] = None,
            strategies: Optional[dict] = None, series_id: str = "main") -> dict:
    """`series`: series_state() of the track record the studies read; `now`: the build time (made here once)."""
    name = SERIES_NAMES[series_id]
    now = now or datetime.now(timezone.utc)
    series = {m: dict(v, name=name) for m, v in (series or {}).items()}
    for m, st in (strategies or {}).items():
        ss = [s["session"] for s in sessions if s["market"] == m]
        for r in ((st or {}).get("rows") or {}).values():
            g = (series.get(m) or {}).get("graded_through")
            if g and closed_since(g, now) > PAUSE_AFTER:
                continue                                  # a stopped series has no pace to project
            fv = first_verdict(r, min(ss, default=None), max(ss, default=None))
            if fv:
                r["first_verdict"] = fv
    main, d_rules = lab["main"], R.definition()[0]
    now = now or datetime.now(timezone.utc)
    alt = {k: {(x["market"], x["type"]): x["all"] for x in lab[k]["table"]} for k in ("shift_up", "shift_down")}
    out = {"computed_at": now.isoformat(), "hypothetical": True,
           "definitions": {"level_reaction": main["definition_sha256"], "splits": splits["definition_sha256"],
                           "rules": rules["definition_sha256"]},
           "seed": main["seed"], "markets": {},
           "series": {"id": series_id, "name": name, "sessions": len(sessions), "rebuilt": 0,
                      "data_from": min((s["session"] for s in sessions), default=None),
                      "data_through": max((s["session"] for s in sessions), default=None)}}
    for m in R.MARKETS:
        ss = [s for s in sessions if s["market"] == m]
        rows = [x for x in main["table"] if x["market"] == m]
        tests = [t for t in splits["tests"] if t["market"] == m]
        rm = rules["markets"].get(m, {})
        last = max((s["session"] for s in ss), default=None)
        touches = sum(x["all"]["touches"] for x in rows)
        lab_rows = [_lab_row(x, alt["shift_up"].get((m, x["type"]), {}), alt["shift_down"].get((m, x["type"]), {})) for x in rows]
        tested = {r["type"]: r["p_value"] for r in lab_rows if r.get("interval") and r.get("p_value") is not None}
        keep, excl = S.bh(tested), lambda iv: not (iv[0] <= 0 <= iv[1])
        edge = [f"level {r['type']}: {'more' if r['difference'] > 0 else 'fewer'} rejections than random levels"
                for r in lab_rows if r["type"] in keep and excl(r["interval"])]
        edge += [f"split {t['split']}: the groups differ" for t in tests if t.get("survives")]
        e = (rm.get("per_trade") or {}).get("r") or {}
        if e.get("interval") and excl(e["interval"]) and (rm.get("p_adjusted") or 1) < 0.05:
            edge.append(f"rule {rules['rule']}: {'gains' if e['mean'] > 0 else 'loses'} out of sample (hypothetical)")
        out["markets"][m] = {
            "sessions": len(ss), "data_from": min((s["session"] for s in ss), default=None), "data_through": last,
            "archive_sessions": archive_days.get(m, 0), "roll_week_sessions": sum(s["roll_week"] for s in ss),
            "verdict": {"edge": edge, "text": ("evidence: " + "; ".join(edge)) if edge else f"no proven edge yet ({len(ss)} sessions)"},
            "counts": {"level_types": len(rows), "level_types_20": sum(not x["all"].get("small") for x in rows),
                       "splits_registered": len(tests), "splits_tested": sum(t["status"] == "tested" for t in tests),
                       "oos_trades": rm.get("oos_trades", 0), "oos_needed": d_rules["min_oos_trades"]},
            "needs": needs(m, rows, tests, len(ss), touches / len(ss) if ss and touches else None,
                           rm.get("sessions", 0), last, d_rules, now, (series or {}).get(m)) if last else [],
            "level_reaction": lab_rows,
            "splits": [{k: t[k] for k in ("split", "status", "groups", "unavailable", "p_value", "survives", "verdict",
                                           "named_events") if k in t} for t in tests],
            "rules": rm,
            "strategies": (strategies or {}).get(m)}
    out["strategy_definitions"] = {n: hashlib.sha256(p.read_bytes()).hexdigest() for n, p in STRAT_DEFS.items()}
    out["studies"] = {
        "level_reaction": {"version": main["version"], "sha256": main["definition_sha256"], "data_through": main["data_through"],
                           "baseline_per_type": main["baseline_per_type"], "reps": main["bootstrap_reps"]},
        "splits": {"version": splits["version"], "sha256": splits["definition_sha256"], "registered": splits["registered"],
                   "tested": splits["tested"], "survivors": splits["survivors"], "q": splits["q"], "permutations": splits["permutations"]},
        "rules": {"rule": rules["rule"], "version": rules["version"], "sha256": rules["definition_sha256"], "tries": rules["tries"],
                  "fees_round_turn_usd": rules["fees_round_turn_usd"], "grid_points": d_rules["grid"]["points"],
                  "min_train_sessions": d_rules["walk_forward"]["min_train_sessions"], "min_oos_trades": d_rules["min_oos_trades"],
                  "data_from": rules["data_from"], "data_through": rules["data_through"],
                  "backfilled_from": min(rules["backfilled"], default=None), "backfilled_through": max(rules["backfilled"], default=None)}}
    return out


def compute(series: str = "main") -> dict:
    from trackrecord import prices
    files = record_files(series)
    sessions = L.load(files=files)
    if not sessions and series != "main":           # a new series: say so, never a crash on an empty sample
        return {"computed_at": datetime.now(timezone.utc).isoformat(), "hypothetical": True,
                "unavailable": f"the {SERIES_NAMES[series]} has no graded session with a 1-minute record yet",
                "series": {"id": series, "name": SERIES_NAMES[series], "sessions": 0, "rebuilt": 0,
                           "data_from": None, "data_through": None}}
    lab = {"main": L.run(sessions), "shift_up": L.run(sessions, SHIFT_UP), "shift_down": L.run(sessions, SHIFT_DOWN)}
    rules_def = L.definition()[0]["rules"]
    real = lab["main"]["levels"]
    rand = L.baseline(sessions, real, rules_def, L.DRAWS, L.SEED)
    cals, shares = S.read_archive()
    closes = {m: prices.vol_index(u) for m, u in S.VOL.items()}
    if not all(closes.values()):                     # never cache a split result built on a failed download
        raise RuntimeError("the VIX / VXN history did not download (Yahoo)")
    sp = S.run(sessions, S.counts(real, rand), closes, cals, {m: S.dte_labels(v) for m, v in shares.items()})
    bars = R.read_bars()
    ru = R.run(sessions, bars)
    days = {m: sum(1 for (_, mm) in bars if mm == m) for m in R.MARKETS}
    st = Q.run(R.join(sessions, bars), {n: json.loads(p.read_bytes()) for n, p in STRAT_DEFS.items()}, R.tries())
    out = payload(lab, sp, ru, sessions, days, series_state(files.get("history.csv")), strategies=st, series_id=series)
    out["series"]["rebuilt"] = rebuilt_count(files, sessions)
    return out


def rebuilt_count(files: dict[str, bytes], sessions: list[dict]) -> int:
    """Sessions the studies used whose plan was frozen late (their inputs are still pre-open: kept, and counted)."""
    used = {(s["session"], s["market"]) for s in sessions}
    n = 0
    for f in (x for x in files if x.startswith("sessions/")):
        s = json.loads(files[f])
        n += (s.get("session"), s.get("market")) in used and bool((s.get("plan") or {}).get("rebuilt"))
    return n


def current(state: Path, series: str = "main") -> dict:
    """The saved result when its key still matches, else a fresh run (a failure keeps the last good one, flagged)."""
    f = state / ("studies.json" if series == "main" else f"studies-{series}.json")
    with _locks.setdefault(series, threading.Lock()):           # a request waits for a run in progress, never a second one
        return _current(f, series)


def _current(f: Path, series: str) -> dict:
    try:
        old = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = None
    try:
        k = key(series)
        if old and old.get("key") == k and not old.get("error"):
            return old
        res = dict(compute(series), key=k)
    except Exception as e:                                       # keep the last good result, and say why it is old
        log.exception("studies failed")
        msg = f"{type(e).__name__}: {e}"[:300]
        return dict(old, error=msg) if old else {"unavailable": f"the studies could not run: {msg}"}
    f.parent.mkdir(parents=True, exist_ok=True)
    atomic.write_text(f, json.dumps(res))
    return res


class StudiesComponent:
    name = "studies"

    def __init__(self, state: Optional[Path] = None, tradier: bool = False) -> None:
        self.state = state or Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "gexsys"
        self.tradier = tradier                       # the Tradier series: local only (components.tradier_series_on)
        self._stop = threading.Event()

    def warm(self) -> list[str]:
        """Bring each series' saved result up to date, so a page finds it ready. Returns the series checked."""
        done = []
        for s in ("main", "tradier") if self.tradier else ("main",):
            try:
                current(self.state, s)
                done.append(s)
            except Exception:                          # noqa: BLE001 - current() keeps the last good result; retried
                log.exception("studies warm-up failed (%s)", s)
        return done

    def routes(self) -> dict:
        def get(q):
            s = ((q.get("series") or ["main"])[0] or "main").lower()
            if s == "tradier" and not self.tradier:
                return 404, {"unavailable": "the Tradier record runs on this PC only, with Tradier on"}
            return 200, current(self.state, "tradier" if s == "tradier" else "main")
        return {"/api/studies": get}

    def start(self) -> None:
        def loop():
            while not self._stop.wait(WARM_EVERY_S):
                self.warm()
        threading.Thread(target=loop, daemon=True, name="studies-warm").start()

    def stop(self) -> None:
        self._stop.set()

    def build_static(self, data: Path, state: Path) -> dict:
        self.state = state
        data.mkdir(parents=True, exist_ok=True)
        (data / "studies.json").write_text(json.dumps(current(state)), encoding="utf-8")
        return {}

    def sources(self) -> list:
        """One Data health row, read from the saved result (never recomputed here)."""
        try:
            x = json.loads((self.state / "studies.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            x = None
        row = {"name": "Backtesting studies", "provider": "GEX PRO (track record, archive, Yahoo VIX / VXN)",
               "pages": ["Backtesting"], "fresh_h": 72,
               "detail": "recomputed when the track record, the archive or a study definition changes"}
        if not x:
            return [dict(row, last_ok=None, error=None, note="runs the first time the Backtesting page loads")]
        return [dict(row, last_ok=x.get("computed_at"), error=x.get("error") or x.get("unavailable"))]
