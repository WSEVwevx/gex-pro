"""Session context from the saved snapshots: what changed today, where the levels stood at the open, and how
price has reacted at each kind of level.

  key_levels(summary)     the levels a trader watches, from one snapshot (index prices):
                          C1 C2 P1 P2 Ab1 (first expiry, the indicator's 'auto' chain), flip (its zero gamma),
                          ZG CW PW (all expiries) and the regime
  changes(snaps)          the day's steady changes, e.g. C1 29800 -> 29885 at 10:42 ET; a change counts once
                          it holds for two snapshots, so one-snapshot flickers are ignored
  open_levels(snaps)      the levels in the first snapshot at or after today's cash open
  prior_levels(folder)    zero gamma and the walls at the close of each of the last few sessions (paste field H)
  reaction_stats(...)     every past touch of each level kind, replayed on futures candles: did price hold
                          (no close beyond it within an hour) and how far it moved back away (the bounce)

Everything stays in index prices except the stats, which are measured on futures candles with the futures
factor (prices) and reported in futures points.
"""
from __future__ import annotations

import json
import statistics
from datetime import datetime, timedelta, time, timezone
from pathlib import Path
from typing import Iterable, Optional

from . import marketcal

WATCH = ("C1", "C2", "P1", "P2", "Ab1", "flip", "ZG", "CW", "PW")
STAT_KINDS = ("C1", "P1", "Ab1", "flip", "ZG", "CW", "PW")


def _p(v):
    return v.get("price") if isinstance(v, dict) else v


def key_levels(s: dict) -> dict:
    """The watched levels from one summary (index prices); missing ones are left out."""
    out: dict = {"regime": s.get("regime")}
    n = (s.get("extras") or {}).get("nearest") or {}
    rk = n.get("ranked") or n.get("ranked_etf") or {}            # index + ETF together; the ETF alone only without the index
    for side, code, k in (("call", "C", 2), ("put", "P", 2), ("abs", "Ab", 1)):
        for i, x in enumerate((rk.get(side) or [])[:k]):
            out[f"{code}{i + 1}"] = _p(x)
    if _p(n.get("zero_gamma")) is not None:
        out["flip"] = _p(n["zero_gamma"])
    for k, key in (("ZG", "zero_gamma"), ("CW", "call_wall"), ("PW", "put_wall")):
        if _p(s.get(key)) is not None:
            out[k] = _p(s[key])
    return out


def session_start(now: datetime) -> datetime:
    """Start of the futures session that contains `now`: 18:00 ET on the previous evening."""
    t = now.astimezone(marketcal.NY)
    start = datetime.combine(t.date(), time(18), marketcal.NY)
    return start if t >= start else start - timedelta(days=1)


# A saved summary never changes once written, so each file is parsed once and kept in the small form the readers
# here use (asof, status and what key_levels reads). Re-parsing every one of the day's files on every refresh,
# and 12 days of them for the hourly reaction stats, was 0.7 s and 3.2 s a refresh (perf_profile, 2026-11-13).
_LIGHT: dict = {}
LIGHT_MAX = 40_000      # 12 days of saved summaries for both markets is ~11,000


def _light(s: dict) -> dict:
    n = (s.get("extras") or {}).get("nearest") or {}
    trim = lambda rk: {side: (rk.get(side) or [])[:2] for side in ("call", "put", "abs")} if rk else rk
    mps = (s.get("extras") or {}).get("max_pain") or []
    return {"asof": s["asof"], "status": s.get("status"), "regime": s.get("regime"), "zero_gamma": s.get("zero_gamma"),
            "call_wall": s.get("call_wall"), "put_wall": s.get("put_wall"), "abs_gamma": s.get("abs_gamma"),
            # for the Bias chart replay (gexsys/timeline.py): the mapping saved with it, or what estimates it
            "futures_map": s.get("futures_map"), "ref_price": s.get("ref_price"), "ref_time": s.get("ref_time"),
            # for the Cockpit's replay (levels_at): the day's expected move, index points
            "em_daily": ((s.get("extras") or {}).get("expected_move") or {}).get("daily_points"),
            "mp0": mps[0].get("price") if n.get("label") == "0DTE" and mps else None,
            "extras": {"nearest": {"ranked": trim(n.get("ranked")), "ranked_etf": trim(n.get("ranked_etf")),
                                   "etf_share": n.get("etf_share"), "zero_gamma": n.get("zero_gamma")}}}


def _read_light(f: Path) -> Optional[dict]:
    st = f.stat()
    key = (str(f), st.st_mtime_ns, st.st_size)
    hit = _LIGHT.get(key)
    if hit is None:
        hit = _LIGHT[key] = _light(json.loads(f.read_text(encoding="utf-8")))
    return hit


def summaries_since(folder: Path, since: datetime, until: Optional[datetime] = None) -> list:
    """Saved summaries (not raw chains) with asof >= since, oldest first; only the day folders that can hold them.
    Each is the reduced form above: what the session and reaction-stat readers use, nothing else. With `until`, the
    day folders after until's (UTC) day are not read (the caller still filters by asof)."""
    out = []
    first = (since - timedelta(days=1)).strftime("%Y%m%d")
    last = (until + timedelta(days=1)).strftime("%Y%m%d") if until else None
    for day in sorted(folder.glob("????????")):
        if not day.is_dir() or day.name < first or (last and day.name > last):
            continue
        for f in sorted(day.glob("*.json")):
            if f.name.endswith(".chain.json"):
                continue
            try:
                s = _read_light(f)
                if datetime.fromisoformat(s["asof"]) >= since and s.get("status") != "UNAVAILABLE":
                    out.append(s)
            except (OSError, ValueError, KeyError):
                continue
    if len(_LIGHT) > LIGHT_MAX:                     # pruned folders leave entries behind: start over (rare, cheap)
        _LIGHT.clear()
    out.sort(key=lambda s: s["asof"])
    return out


def levels_at(folder: Path, t: datetime, back: timedelta = timedelta(hours=30)) -> Optional[dict]:
    """The watched levels as the newest saved snapshot at or before t had them (never one after t), in futures prices
    with the mapping saved with that snapshot (the Cockpit's replay): {"asof", "regime", "levels", "sigma", "space"};
    None when no usable snapshot was saved in the `back` window before t."""
    snaps = [s for s in summaries_since(folder, t - back, t) if datetime.fromisoformat(s["asof"]) <= t]
    if not snaps:
        return None
    s = snaps[-1]
    fm = s.get("futures_map") or {}
    f, o = (fm["factor"], fm.get("offset") or 0.0) if isinstance(fm.get("factor"), (int, float)) else (None, None)
    fut = (lambda p: round((p * f + o) * 4) / 4) if f is not None else (lambda p: p)
    lv = key_levels(s)
    em = s.get("em_daily")
    return {"asof": s["asof"], "regime": lv.pop("regime", None), "space": "futures" if f is not None else "index",
            "levels": {k: fut(v) for k, v in lv.items() if isinstance(v, (int, float))},
            "sigma": (em * f if f is not None else em) if isinstance(em, (int, float)) else None}


def changes(snaps: Iterable[dict], limit: int = 40) -> list:
    """[{t, what, frm, to, map}] newest first: a watched level (or the regime) moved and the new value held for
    two snapshots in a row. `map` is the futures mapping saved with the snapshot of the change (None if none)."""
    seq = [(s["asof"], key_levels(s), s.get("futures_map")) for s in snaps]
    out = []
    for k in WATCH + ("regime",):
        cur = None
        vals = [(t, lv.get(k)) for t, lv, _ in seq]
        for i, (t, v) in enumerate(vals):
            if v is None:
                continue
            if cur is None:
                cur = v
                continue
            nxt = vals[i + 1][1] if i + 1 < len(vals) else None
            if v != cur and nxt == v:
                out.append({"t": t, "what": k, "frm": cur, "to": v, "map": seq[i][2]})
                cur = v
    out.sort(key=lambda c: c["t"], reverse=True)
    return out[:limit]


def open_levels(snaps: Iterable[dict], now: datetime) -> Optional[dict]:
    """Levels at today's cash open (the first snapshot within an hour after the open), from the open until the
    evening session change; None outside that window or if no snapshot was taken near the open. `map` is the
    futures mapping saved with that snapshot: the one frozen at the open."""
    t = now.astimezone(marketcal.NY)
    if not marketcal.is_trading_day(t.date()) or not marketcal.RTH_OPEN <= t.time() < marketcal.GLOBEX_REOPEN:
        return None
    o = marketcal.rth_open_dt(t.date())
    first = next((s for s in snaps if o <= datetime.fromisoformat(s["asof"]) <= o + timedelta(hours=1)), None)
    return dict(key_levels(first), asof=first["asof"], map=first.get("futures_map")) if first else None


def reaction_stats(snaps: list, candles: list, factor: float, offset: float = 0.0,
                   tol_pct: float = 0.0002, break_pct: float = 0.0005, horizon: int = 12, gap: int = 6) -> dict:
    """{kind: {n, held, bounce}} from every touch of each level kind on the candles ([t, o, h, l, c], one bar
    each, e.g. 5 minutes).

    A touch: a bar reaching within tol of the level in force at that time (the latest snapshot before the
    bar), at least `gap` bars after the previous touch of that kind. Held: no close beyond the level by
    break_pct within `horizon` bars (an hour on 5-minute bars). Bounce: the furthest price then moved back
    away from the level on the side it came from, in futures points. Median bounce over held touches."""
    if not snaps or not candles or not factor:
        return {}
    seq = [(datetime.fromisoformat(s["asof"]).timestamp(), key_levels(s)) for s in snaps]
    res: dict = {k: {"n": 0, "held": 0, "b": []} for k in STAT_KINDS}
    last_touch = {k: -10 ** 9 for k in STAT_KINDS}
    j = -1
    for i, (t, o, h, lo, c, *_) in enumerate(candles):      # [t, o, h, l, c] or with volume (heatmap VWAP)
        while j + 1 < len(seq) and seq[j + 1][0] <= t:
            j += 1
        if j < 0 or i == 0:
            continue
        prev_close = candles[i - 1][4]
        for k in STAT_KINDS:
            v = seq[j][1].get(k)
            if v is None:
                continue
            lv = v * factor + offset
            tol, brk = lv * tol_pct, lv * break_pct
            if not (lo <= lv + tol and h >= lv - tol) or i - last_touch[k] < gap:
                continue
            last_touch[k] = i
            above = prev_close >= lv                        # approached from above: a support test
            after = candles[i + 1:i + 1 + horizon]
            if len(after) < horizon // 2:
                continue                                    # too recent to judge
            broke = any((x[4] < lv - brk) if above else (x[4] > lv + brk) for x in after)
            r = res[k]
            r["n"] += 1
            if not broke:
                r["held"] += 1
                r["b"].append(max((x[2] - lv) if above else (lv - x[3]) for x in after))
    return {k: {"n": r["n"], "held": r["held"], "bounce": round(statistics.median(r["b"]), 1) if r["b"] else None}
            for k, r in res.items() if r["n"]}


def stats_token(stats: dict) -> str:
    """S token for the paste: kind:touches:held:median bounce, e.g. C1:10:7:18.5,P1:6:4:22"""
    return ",".join(f"{k}:{v['n']}:{v['held']}:{'' if v['bounce'] is None else v['bounce']}" for k, v in stats.items())


def _session_snapshot(folder: Path, lo: datetime, hi: datetime) -> Optional[dict]:
    """The last usable saved summary with lo <= asof <= hi. Files are named by their UTC asof (HHMMSS_us), so
    only the folders of those UTC days are listed and only the chosen file is read."""
    a, b = lo.astimezone(timezone.utc), hi.astimezone(timezone.utc)
    days = sorted({a.date(), b.date()}, reverse=True)
    for day in days:
        for f in sorted((folder / day.strftime("%Y%m%d")).glob("*.json"), reverse=True):
            if f.name.endswith(".chain.json"):
                continue
            try:
                s = json.loads(f.read_text(encoding="utf-8"))
                t = datetime.fromisoformat(s["asof"])
            except (OSError, ValueError, KeyError):
                continue
            if t < a:
                break                                        # older than the window: nothing earlier in this folder fits
            if t <= b and s.get("status") != "UNAVAILABLE":
                return s
    return None


def prior_levels(folder: Path, now: datetime, n: int = 5) -> list:
    """[(date, {"ZG", "CW", "PW"}), ...] newest first for the last n cash sessions that have closed: each from the
    last usable snapshot of that session (09:30 ET to 20 minutes after its close, for the 15-minute-delayed data)."""
    out, d = [], now.astimezone(marketcal.NY).date()
    for _ in range(16):
        if len(out) >= n:
            break
        if marketcal.is_trading_day(d):
            close = marketcal.rth_close_dt(d)
            if close <= now:
                s = _session_snapshot(folder, marketcal.rth_open_dt(d), close + timedelta(minutes=20))
                lv = key_levels(s) if s else {}
                keep = {k: lv[k] for k in ("ZG", "CW", "PW") if lv.get(k) is not None}
                if keep:
                    out.append((d, keep))
        d -= timedelta(days=1)
    return out


def history_token(prior: list) -> str:
    """H token: past sessions' closing levels in index prices, newest first, "yyyymmdd:zg:cw:pw" (a level that
    was missing is left empty), e.g. 20261104:29293.0:28810.0:28100.0,20261103:29120.5:28800.0:27900.0"""
    f = lambda v: "" if v is None else f"{v:.1f}"
    return ",".join(f"{d:%Y%m%d}:{f(lv.get('ZG'))}:{f(lv.get('CW'))}:{f(lv.get('PW'))}" for d, lv in prior)


def open_token(lv: dict) -> str:
    """O token: the open's levels in index prices, e.g. C1:29800.00,P1:29560.00,Ab1:29700.00,flip:29470.00"""
    return ",".join(f"{k}:{lv[k]:.2f}" for k in ("C1", "P1", "Ab1", "flip") if lv.get(k) is not None)
