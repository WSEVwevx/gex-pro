"""The Quant tab's Level odds panel (studies/quant/v2.json "odds"), from plain inputs (no I/O here).

Model: the price is a martingale, ln S a Brownian motion with drift -sigma^2/2 whose total standard deviation over the
plan's window is s = em / ref (the frozen plan's implied move in decimals). The chance of reaching a level H before
the window ends is the first-passage probability (b = ln(H/S), m = -s^2/2):
    above:  Phi((m - b)/s) + (S/H) Phi((-b - m)/s)
    below:  Phi((b - m)/s) + (S/H) Phi((b + m)/s)
(e^(2 nu b / sigma^2) = e^-b = S/H for this drift.) For the two nearest levels not yet reached, the chance that the
upper one is reached first is (S - L)/(U - L) (a martingale stopped at either).

Reality beside it, per level type, from graded sessions before the shown one: touched when the level lies between the
plan's price and the session's range, [min(ref, low), max(ref, high)] (index points; the futures trade overnight, so
a path from the plan's price to the cash range crosses every level in between); held = touched and the close stayed
on the plan's side. The range is the cash session's high and low (continuous), so no discrete-monitoring
(Broadie-Glasserman) shift applies.
"""
from __future__ import annotations

import math
from datetime import date, datetime
from typing import Optional, Sequence

from .. import marketcal
from . import stats

TYPES = (("ZG", "zg", "zero gamma"), ("CW", "cw", "call wall"), ("PW", "pw", "put wall"),
         ("Ab1", "ag", "largest |gamma| strike"))
STALE_S = 15 * 60                 # a live index price older than this is not used


def age_s(at, now: datetime) -> Optional[float]:
    """Seconds since an ISO time; None when it is missing or not a time."""
    try:
        return now.timestamp() - datetime.fromisoformat(str(at)).timestamp()
    except (TypeError, ValueError):
        return None


def touch(S: float, H: float, s: float) -> Optional[float]:
    """First-passage chance that a martingale price from S reaches H within a window of total log sd s."""
    if not (S > 0 and H > 0 and s > 0) or not all(map(math.isfinite, (S, H, s))):
        return None
    b = math.log(H / S)
    if b == 0:
        return 1.0
    m = -s * s / 2
    if b > 0:
        p = stats.ncdf((m - b) / s) + (S / H) * stats.ncdf((-b - m) / s)
    else:
        p = stats.ncdf((b - m) / s) + (S / H) * stats.ncdf((b + m) / s)
    return min(1.0, max(0.0, p))


def first_hit(S: float, lower: float, upper: float) -> Optional[float]:
    """Chance the upper level is reached before the lower one (a martingale, either eventually reached)."""
    if not (lower < S < upper):
        return None
    return (S - lower) / (upper - lower)


def reached(level: float, ref: float, low: float, high: float) -> bool:
    return min(ref, low) <= level <= max(ref, high)


def graded(sess: dict) -> Optional[dict]:
    """(plan, outcome) of a graded session whose outcome has the cash range and close; else None."""
    p, o = sess.get("plan") or {}, sess.get("outcome") or {}
    if not (p.get("ref") and p.get("em") and o.get("high") and o.get("low") and o.get("close")):
        return None
    return {"plan": p, "outcome": o}


def record(sessions: Sequence[dict], before: str) -> dict:
    """Per level type over graded sessions dated before `before`: touch rate and P(hold | touched) with Wilson
    intervals, beside the model's average chance at the plan (calibration) and its Brier score."""
    rows = {k: [] for k, _, _ in TYPES}
    every = []                                     # the pooled row counts a price once per session (PW = Ab1 is common)
    used, roll = [], 0
    for sess in sessions:
        g = graded(sess)
        if not g or (sess.get("session") or g["plan"].get("session") or "") >= before:
            continue
        p, o = g["plan"], g["outcome"]
        used.append(p["session"])
        roll += marketcal.roll_week(date.fromisoformat(p["session"]))
        s = p["em"] / p["ref"]
        prices = set()
        for key, pk, _ in TYPES:
            L = p.get(pk)
            if not L or L == p["ref"]:
                continue
            hit = reached(L, p["ref"], o["low"], o["high"])
            held = None
            if hit:
                held = o["close"] > L if p["ref"] > L else o["close"] < L
            row = {"p": touch(p["ref"], L, s), "hit": hit, "held": held}
            rows[key].append(row)
            if L not in prices:
                prices.add(L)
                every.append(row)
    out = {}
    for key, r in rows.items():
        n, k = len(r), sum(1 for x in r if x["hit"])
        h = [x["held"] for x in r if x["hit"]]
        out[key] = {"n": n, "touched": k, "rate": k / n if n else None, "ci": stats.wilson(k, n),
                    "model": sum(x["p"] for x in r) / n if n else None,
                    "brier": sum((x["p"] - x["hit"]) ** 2 for x in r) / n if n else None,
                    "held": sum(h), "hold_n": len(h), "hold_rate": sum(h) / len(h) if h else None,
                    "hold_ci": stats.wilson(sum(h), len(h))}
    n = len(every)
    return {"types": out, "sessions": len(used), "first": used[0] if used else None, "last": used[-1] if used else None,
            "roll_week_sessions": roll,
            "all": {"n": n, "touched": sum(x["hit"] for x in every),
                    "rate": sum(x["hit"] for x in every) / n if n else None,
                    "ci": stats.wilson(sum(x["hit"] for x in every), n),
                    "model": sum(x["p"] for x in every) / n if n else None,
                    "brier": sum((x["p"] - x["hit"]) ** 2 for x in every) / n if n else None}}


def level_odds(sessions: Sequence[dict], now: datetime, index_now: Optional[dict], seen: Optional[dict]) -> dict:
    """The newest plan's levels as touch chances: before the open and after the close from the plan's price and its
    whole move; during the cash session from the index now and the share of the session's variance left (the index
    moves in cash hours only, so the variance is spread evenly over them). `seen` = the index's range sampled so far
    in this session {"session", "low", "high", "since"}: a level inside [min(ref, low), max(ref, high)] is touched."""
    plans = [s for s in sessions if (s.get("plan") or {}).get("em") and (s.get("plan") or {}).get("ref")]
    if not plans:
        return {"status": "unavailable", "why": "no frozen plan yet"}
    sess = plans[-1]
    p, o = sess["plan"], sess.get("outcome") or {}
    d = date.fromisoformat(p["session"])
    op, cl = marketcal.rth_open_dt(d).timestamp(), marketcal.rth_close_dt(d).timestamp()
    t = now.timestamp()
    s_full = p["em"] / p["ref"]
    S, s, mode, note, rng = p["ref"], s_full, "plan", None, None
    if graded(sess):
        mode, rng = "final", (o["low"], o["high"])
    elif op <= t < cl:
        price, at = (index_now or {}).get("price"), (index_now or {}).get("asof")
        age = age_s(at, now)
        fresh = price and age is not None and age <= STALE_S
        if fresh:
            S, s, mode = price, s_full * math.sqrt((cl - t) / (cl - op)), "live"
        else:
            note = "no index price in the last 15 minutes: the plan's pre-open odds"
        if seen and seen.get("session") == p["session"]:
            rng = (seen["low"], seen["high"])
    elif t >= cl:
        mode, note = "closed", "not graded yet: the plan's pre-open odds"
        if seen and seen.get("session") == p["session"]:
            rng = (seen["low"], seen["high"])
    levels = []
    for key, pk, name in TYPES:
        L = p.get(pk)
        if not L:
            continue
        hit = reached(L, p["ref"], *rng) if rng else False
        levels.append({"key": key, "name": name, "price": L, "dist": L - S, "dist_sigma": (L - S) / (S * s) if s > 0 else None,
                       "side": "above" if L > S else "below", "touched": hit,
                       "p": None if hit and mode != "final" else touch(S, L, s),
                       "p_plan": touch(p["ref"], L, s_full)})
    levels.sort(key=lambda x: abs(x["dist"]))
    open_ = [x for x in levels if not x["touched"] or mode == "final"]
    up = next((x for x in open_ if x["price"] > S), None)
    dn = next((x for x in open_ if x["price"] < S), None)
    fh = {"upper": up["key"], "lower": dn["key"], "p_upper": first_hit(S, dn["price"], up["price"])} if up and dn else None
    nearest = open_[0] if open_ else None
    return {"status": "ok", "session": p["session"], "asof": p["asof"], "mode": mode, "note": note, "price": S,
            "price_asof": (index_now or {}).get("asof") if mode == "live" else p["asof"],
            "s": s, "sigma_points": S * s, "left": (cl - t) / (cl - op) if mode == "live" else None,
            "ref": p["ref"], "em": p["em"], "regime": p.get("regime"), "levels": levels, "first_hit": fh,
            "nearest": nearest["key"] if nearest else None,
            "range": {"low": rng[0], "high": rng[1], "since": (seen or {}).get("since") if mode != "final" else None,
                      "asof": sess.get("graded_at") if mode == "final" else (seen or {}).get("last")} if rng else None,
            "roll_week": marketcal.roll_week(d), "record": record(sessions, p["session"])}
