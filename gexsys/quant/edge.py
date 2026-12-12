"""The Quant tab's Edge lab, system-signal rows (studies/quant/v3.json "edge"), from plain inputs (no I/O but the two
session counters, which read the app's own folders).

Each row is a pre-registered study with one verdict:
  "too few (n)"     below the study's minimum sample (written before any result);
  "edge"            the hit rate's Wilson interval at the Sidak level 1 - 0.95^(1/N) clears the baseline, N = every
                    try in studies/rules/tries.json (so each new test raises the bar for all of them);
  "no edge found"   otherwise.
Rows:
  bias          the plan's Bullish/Bearish call against the cash close (the record's bias_hit), baseline 50%
  walls         the level-reaction study (studies/level_reaction/v2.json) for CW and PW: first-touch rejections
                against random levels the same distance away; its own verdict (Benjamini-Hochberg, Backtesting tab)
  band width    studies/band_width/v1.json: sessions collected so far (it is graded once it reaches its minimum)
  pin           studies/pin_forecast/v1.json: the same
Power: sessions needed to see an effect p against p0 with 80% power, two-sided at the verdict's Sidak level a,
n = [(z_(1-a/2) sqrt(p0 q0) + z_0.8 sqrt(p q)) / (p - p0)]^2.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Optional, Sequence

from .. import marketcal
from . import stats

Z80 = 0.8416212335729143                 # Phi^-1(0.80)
Z975 = 1.959963984540054


def ninv(p: float) -> float:
    """Phi^-1(p) by bisection on stats.ncdf (to 1e-12 in z): exact enough and with no tables."""
    if not 0 < p < 1:
        raise ValueError("p must be in (0, 1)")
    lo, hi = -40.0, 40.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if stats.ncdf(mid) < p:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-13:
            break
    return (lo + hi) / 2


def sidak_alpha(n_tries: int) -> float:
    return 1 - 0.95 ** (1 / max(1, n_tries))


def power_n(p0: float, p: float, alpha: float = 0.05) -> Optional[int]:
    """Sessions needed to tell p from p0 with 80% power, two-sided at level alpha (the verdict's own level: Sidak)."""
    if p == p0 or not (0 < p0 < 1 and 0 < p < 1) or not 0 < alpha < 1:
        return None
    za = ninv(1 - alpha / 2)
    return math.ceil(((za * math.sqrt(p0 * (1 - p0)) + Z80 * math.sqrt(p * (1 - p))) / (p - p0)) ** 2)


def verdict(k: int, n: int, p0: float, min_n: int, n_tries: int) -> dict:
    """A hit-rate row: the 95% Wilson interval for show, the Sidak-level one for the verdict."""
    out = {"k": k, "n": n, "rate": k / n if n else None, "ci": stats.wilson(k, n), "baseline": p0, "min_n": min_n,
           "tries": n_tries, "luck": 1 - 0.95 ** n_tries}
    if n < min_n:
        return dict(out, verdict=f"too few ({n})", status="few")
    z = ninv(1 - sidak_alpha(n_tries) / 2)
    lo, hi = stats.wilson(k, n, z)
    out.update(ci_sidak=(lo, hi), z_sidak=z)
    if lo > p0:
        return dict(out, verdict="edge", status="edge", direction="above")
    if hi < p0:
        return dict(out, verdict="edge", status="edge", direction="below")
    return dict(out, verdict="no edge found", status="none")


def bias_row(sessions: Sequence[dict], d: dict, n_tries: int) -> dict:
    hits = [(s.get("outcome") or {}).get("bias_hit") for s in sessions]
    hits = [bool(h) for h in hits if h is not None]
    row = verdict(sum(hits), len(hits), d["baseline"], d["min_n"], n_tries)
    days = [s["plan"]["session"] for s in sessions if (s.get("outcome") or {}).get("bias_hit") is not None]
    return dict(row, key="bias", name="Bias call", study=d["file"], first=days[0] if days else None,
                last=days[-1] if days else None, needed=power_n(d["baseline"], d["effect"], sidak_alpha(n_tries)), effect=d["effect"])


def wall_rows(studies: Optional[dict], market: str) -> list:
    """CW and PW from the Backtesting tab's saved level-reaction result (never recomputed here)."""
    m = ((studies or {}).get("markets") or {}).get(market)
    if not m:
        why = (studies or {}).get("unavailable") or "the Backtesting studies have not run on this PC yet"
        return [{"key": k.lower(), "name": f"{k} holds (first touch)", "status": "unavailable", "verdict": "unavailable",
                 "why": why} for k in ("CW", "PW")]
    edge = " ".join(m.get("verdict", {}).get("edge") or [])
    need = {r.get("study"): r for r in m.get("needs") or []}
    out = []
    for k in ("CW", "PW"):
        r = next((x for x in m.get("level_reaction") or [] if x.get("type") == k), None)
        if not r:
            out.append({"key": k.lower(), "name": f"{k} holds (first touch)", "status": "unavailable",
                        "verdict": "unavailable", "why": "no level-reaction row"})
            continue
        n = r.get("touches") or 0
        named = f"level {k}:" in edge
        status = "edge" if named else ("few" if r.get("small") or r.get("interval") is None else "none")
        out.append({"key": k.lower(), "name": f"{k} holds (first touch)", "study": "studies/level_reaction/v2.json",
                    "n": n, "sessions": r.get("sessions"), "rate": r.get("reject"), "baseline": r.get("baseline"),
                    "difference": r.get("difference"), "interval": r.get("interval"), "p_value": r.get("p_value"),
                    "status": status, "verdict": "edge" if named else (f"too few ({n})" if status == "few" else "no edge found"),
                    "needed": r.get("sessions_needed_80pct"), "have_sessions": (need.get("level_reaction") or {}).get("have"),
                    "need_sessions": (need.get("level_reaction") or {}).get("need"),
                    "paused_since": (need.get("level_reaction") or {}).get("paused_since"),
                    "data_through": m.get("data_through")})
    return out


def count_row(key: str, name: str, days: list, d: dict) -> dict:
    n = len(days)
    ready = n >= d["min_n"]
    return {"key": key, "name": name, "study": d["file"], "n": n, "min_n": d["min_n"], "needed": d["min_n"],
            "status": "ready" if ready else "few",
            "verdict": "ready to grade: not graded yet" if ready else f"too few ({n})",
            "first": days[0] if days else None, "last": days[-1] if days else None}


STRATEGY_NAMES = {"gamma_reversion": "Gamma-regime reversion", "opening_range": "Opening range trend",
                  "variance_premium": "Variance premium: range day", "opex_pin": "Expiry-day pin drift"}


def strategy_rows(studies: Optional[dict], market: str, pair: Optional[dict]) -> list:
    """The hypothetical strategies: the Backtesting runner's saved rows (gexpro/studies.py; never recomputed here),
    the wall-touch rule's own result (fade_first_touch, already registered: shown, not run again) and the NDX-SPX
    cointegration test."""
    m = ((studies or {}).get("markets") or {}).get(market)
    why = (studies or {}).get("unavailable") or "the Backtesting studies have not run on this PC yet"
    out = []
    st = (m or {}).get("strategies")
    for key, name in STRATEGY_NAMES.items():
        r = ((st or {}).get("rows") or {}).get(key)
        if not r:
            out.append({"key": key, "name": name, "study": f"studies/rules/{key}_v1.json", "status": "unavailable",
                        "verdict": "unavailable", "why": why if not m else "not computed yet: the studies recompute when their key changes"})
            continue
        out.append(dict(r, key=key, name=name, study=f"studies/rules/{key}_v1.json",
                        data_through=st.get("data_through"), sessions=st.get("sessions"),
                        skipped=st.get("skipped") or []))
    ru = (m or {}).get("rules")
    if ru:
        n = ru.get("oos_trades", 0)
        named = "rule fade_first_touch:" in " ".join((m.get("verdict") or {}).get("edge") or [])
        tested = ru.get("status") == "tested"
        row = {"key": "fade_first_touch", "name": "Wall touch (fade the first touch)", "kind": "trade",
               "study": "studies/rules/fade_first_touch_v1.json", "n": n, "min_n": 30, "needed": 30,
               "status": "edge" if named else ("none" if tested else "few"),
               "verdict": "edge" if named else ("no edge found" if tested else f"too few ({n})"),
               "data_through": ru.get("data_through"), "note": "walk-forward over 8 grid points (Backtesting tab)"}
        if tested:
            per = (ru.get("per_trade") or {}).get("usd") or {}
            row.update(rate=ru.get("win_rate"), mean_usd=per.get("mean"), max_drawdown_usd=ru.get("max_drawdown_usd"))
        out.append(row)
    else:
        out.append({"key": "fade_first_touch", "name": "Wall touch (fade the first touch)", "status": "unavailable",
                    "verdict": "unavailable", "why": why, "study": "studies/rules/fade_first_touch_v1.json"})
    p = pair or {"status": "unavailable", "why": "no daily history yet"}
    row = {"key": "ndx_spx_pair", "name": "NDX-SPX pair", "kind": "test", "study": "studies/rules/ndx_spx_pair_v1.json"}
    if p.get("status") != "ok":
        out.append(dict(row, status="unavailable", verdict="unavailable", why=p.get("why")))
    else:
        out.append(dict(row, **{k: p[k] for k in ("t", "cv", "half_life", "lambda", "beta", "n", "first", "last")},
                        status="none", verdict=p["verdict"]))
    return out


# ------------------------------------------------------------------ session counters (moved from tools/band_studies.py)
def band_sessions(root: Path) -> dict:
    """{(market, chain): [ET days with a bands pass whose calculation is before 09:30 ET]}."""
    out: dict = {}
    for folder in sorted((root / "bands").glob("*-*")) if (root / "bands").is_dir() else []:
        if not folder.is_dir():
            continue
        market, chain = folder.name.split("-", 1)
        for f in sorted(folder.glob("*.jsonl")):
            day = datetime.strptime(f.stem, "%Y%m%d").date()
            if not marketcal.is_trading_day(day):
                continue
            opened = marketcal.rth_open_dt(day)
            for line in f.read_text(encoding="utf-8").splitlines():
                try:
                    if datetime.fromisoformat(json.loads(line)["asof"]) < opened:
                        out.setdefault((market, chain), []).append(day.isoformat())
                        break
                except (ValueError, KeyError):
                    continue
    return out


def pin_sessions(root: Path) -> dict:
    """{(market, provider): [ET days with a pin candidate in a snapshot from 9:55 to 10:00 AM ET]}."""
    out: dict = {}
    snaps = root / "snapshots"
    for folder in sorted(snaps.glob("*-*")) if snaps.is_dir() else []:
        if not folder.is_dir():
            continue
        market, prov = folder.name.split("-", 1)
        days = set()
        for day_dir in sorted(folder.glob("????????")):
            for f in sorted(day_dir.glob("*.json")):
                if f.name.endswith(".chain.json"):
                    continue
                try:
                    s = json.loads(f.read_text(encoding="utf-8"))
                    t = datetime.fromisoformat(s["asof"]).astimezone(marketcal.NY)
                except (OSError, ValueError, KeyError):
                    continue
                ten = datetime.combine(t.date(), time(10, 0), marketcal.NY)
                if ten - timedelta(minutes=5) <= t <= ten and (s.get("clock") or {}).get("pin_candidate") is not None:
                    days.add(t.date().isoformat())
        if days:
            out[(market, prov)] = sorted(days)
    return out


def best(found: dict, market: str) -> list:
    """The longest series for this market across chains / providers."""
    return max((v for (m, _), v in found.items() if m == market), key=len, default=[])


def system_signals(market: str, sessions: Sequence[dict], studies: Optional[dict], bands: dict, pins: dict,
                   d: dict, n_tries: int) -> dict:
    rows = [bias_row(sessions, d["bias"], n_tries), *wall_rows(studies, market),
            count_row("band_width", "Narrow band holds more", best(bands, market), d["band_width"]),
            count_row("pin", "Pin candidate beats baselines", best(pins, market), d["pin"])]
    return {"status": "ok", "market": market, "rows": rows, "tries": n_tries, "luck": 1 - 0.95 ** n_tries,
            "sidak_alpha": sidak_alpha(n_tries), "hypothetical": True}
