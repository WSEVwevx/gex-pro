"""The Edge lab's hypothetical strategies (studies/rules/<name>_v1.json, each registered in studies/rules/tries.json).
Plain Python, no I/O. No order is ever placed: every trade here is hypothetical, and none of it is advice.

Sessions are the rule tester's (gexpro/rules.py join): {"session", "market", "regime", "ratio", "plan" (index ref and
em), "em" and "levels" in futures points, "ohlc": [[minute after 09:30, open, high, low, close], ...] RTH only,
"roll_week"}. Each rule makes at most one trade per session; a trade's points carry 1 tick of slippage on entry and on
exit, its dollars also the round-turn fees.

Scoring (score()): hit = dollars > 0; the 95% Wilson interval for show and the Sidak-level one for the verdict;
Newey-West standard errors (Bartlett kernel, lag floor(4 (n/100)^(2/9))) for the mean points and dollars and the
Sharpe t-stat; the maximum drawdown of cumulative dollars; half-Kelly from the lower end of the 95% interval.
deflate() adds the Deflated Sharpe ratio once the rows' Sharpe ratios are known (it needs their spread).
The NDX-SPX pair is a cointegration test only (engle_granger()).
"""
from __future__ import annotations

import math
from datetime import date
from typing import Optional, Sequence

from gexsys import marketcal

from . import edge, stats

EULER = 0.5772156649015329
TICK = 0.25
POINT = {"NQ": 20.0, "ES": 50.0}
FEES = 4.0
MAD_Z = 0.6744897501960817            # the median of |N(0,1)|


def _trade(s: dict, side: int, i_entry: int, exit_px: float, exit_min: int, why: str, extra: Optional[dict] = None) -> dict:
    """side +1 long, -1 short; entry at bar i_entry's open; exit_px before slippage."""
    bars = s["ohlc"]
    entry = bars[i_entry][1] + side * TICK
    exit_ = exit_px - side * TICK
    pts = (exit_ - entry) * side
    return {"session": s["session"], "market": s["market"], "side": "long" if side > 0 else "short",
            "entry_min": bars[i_entry][0], "exit_min": exit_min, "entry": entry, "exit": exit_, "pts": pts,
            "usd": pts * POINT[s["market"]] - FEES, "why": why, "roll_week": bool(s.get("roll_week")), **(extra or {})}


def _walk(s: dict, i_entry: int, side: int, stop: Optional[float], target: Optional[float], t_exit: Optional[int]) -> dict:
    """Bar by bar from the entry bar: the time exit, then the stop (the worse of it and the open), then the target;
    stop first inside one bar; else the last bar's close."""
    bars = s["ohlc"]
    e_min = bars[i_entry][0]
    for j in range(i_entry, len(bars)):
        m, o, h, lo, c = bars[j]
        if t_exit is not None and m >= e_min + t_exit:
            return _trade(s, side, i_entry, o, m, "time")
        if stop is not None and ((lo <= stop) if side > 0 else (h >= stop)):
            return _trade(s, side, i_entry, min(stop, o) if side > 0 else max(stop, o), m, "stop")
        if target is not None and ((h >= target) if side > 0 else (lo <= target)):
            return _trade(s, side, i_entry, target, m, "target")
    return _trade(s, side, i_entry, bars[-1][4], bars[-1][0], "close")


def session_minutes(s: dict) -> int:
    d = date.fromisoformat(s["session"])
    return int((marketcal.rth_close_dt(d) - marketcal.rth_open_dt(d)).total_seconds() // 60)


GAP_MIN = 5          # a session whose RTH bars skip more than this many minutes is left out (verifier, 12 Dec: the
                     # backfilled 30 Oct bars miss 14:53-15:03 ET and the bar after the gap opens at the previous close)


def bar_gap(s: dict) -> Optional[str]:
    """Why the session's bars cannot be traded on, or None: a gap of more than GAP_MIN minutes, or bars that do not
    start at the open or end within GAP_MIN minutes of the close."""
    bars = s.get("ohlc") or []
    if not bars:
        return "no bars"
    total = session_minutes(s)
    if bars[0][0] > GAP_MIN or bars[-1][0] < total - 1 - GAP_MIN:
        return f"bars from minute {bars[0][0]} to {bars[-1][0]} of {total}"
    for a, b in zip(bars, bars[1:]):
        if b[0] - a[0] - 1 > GAP_MIN:
            return f"no bars for minutes {a[0] + 1}-{b[0] - 1}"
    return None


# ---------------------------------------------------------------- the rules
def gamma_reversion(s: dict) -> Optional[dict]:
    """The first 1-sigma stretch from the running average price, faded toward it (any regime: the caller groups)."""
    bars, em = s["ohlc"], s.get("em")
    if not bars or not em:
        return None
    total = session_minutes(s)
    acc = 0.0
    for i, (m, o, h, lo, c) in enumerate(bars):
        acc += (h + lo + c) / 3
        anchor = acc / (i + 1)
        if m < 30 or m > total - 60 or i + 1 >= len(bars) or bars[i + 1][0] != m + 1:
            continue
        sig = em * math.sqrt((m + 1) / total)
        if abs(c - anchor) >= sig:
            side = -1 if c > anchor else 1
            entry = bars[i + 1][1] + side * TICK
            return _walk(s, i + 1, side, entry - side * sig, anchor, 60) | {"trigger_min": m, "anchor": anchor,
                                                                          "sigma": sig}
    return None


def opening_range(s: dict) -> Optional[dict]:
    bars, em = s["ohlc"], s.get("em")
    first = [b for b in bars if b[0] <= 29]
    nxt = next((i for i, b in enumerate(bars) if b[0] == 30), None)
    if not em or len(first) < 2 or nxt is None or first[-1][0] != 29:
        return None
    hi, lo = max(b[2] for b in first), min(b[3] for b in first)
    if hi - lo < 0.5 * em:
        return None
    d = first[-1][4] - first[0][1]
    if d == 0:
        return None
    side = 1 if d > 0 else -1
    return _walk(s, nxt, side, lo if side > 0 else hi, None, None) | {"range": hi - lo}


def opex_pin(s: dict) -> Optional[dict]:
    bars, k = s["ohlc"], (s.get("levels") or {}).get("Ab1")
    if not bars or k is None:
        return None
    start = session_minutes(s) - 60
    i = next((j for j, b in enumerate(bars) if b[0] == start), None)       # that exact bar, never a later one
    if i is None:
        return None
    o = bars[i][1]
    if abs(k - o) <= 4 * TICK:
        return None
    side = 1 if k > o else -1
    d = date.fromisoformat(s["session"])
    return _walk(s, i, side, None, None, None) | {"strike": k, "monthly": d == marketcal.third_friday(d.year, d.month)}


def realized_points(s: dict) -> Optional[float]:
    """The session's 09:30 close x sqrt(sum of squared 5-minute log returns of its RTH closes taken every 5 minutes)."""
    cl = [b[4] for b in s["ohlc"] if b[0] % 5 == 4]
    r = [math.log(b / a) for a, b in zip(cl, cl[1:]) if a > 0 and b > 0]
    if len(r) < 2:
        return None
    return s["ohlc"][0][4] * math.sqrt(sum(x * x for x in r))


def variance_premium(s: dict, prev: Optional[dict]) -> Optional[dict]:
    """A call: the signal session's range-day outcome, or None (no signal, or no previous session in the data)."""
    if not prev or not s.get("em") or not s.get("ohlc") or not (s.get("plan") or {}).get("ref"):
        return None
    rv = realized_points(prev)
    if not rv:
        return None
    ratio = s["em"] / rv
    if ratio < 1.25:
        return None
    close_idx = s["ohlc"][-1][4] / s["ratio"]
    em_idx = s["plan"]["em"]
    move = close_idx - s["plan"]["ref"]
    return {"session": s["session"], "market": s["market"], "ratio": ratio, "move": move, "em": em_idx,
            "hit": abs(move) < MAD_Z * em_idx, "roll_week": bool(s.get("roll_week"))}


# ---------------------------------------------------------------- statistics
def nw_var_mean(x: Sequence[float]) -> Optional[float]:
    """Newey-West (Bartlett) variance of the sample mean."""
    n = len(x)
    if n < 2:
        return None
    m = sum(x) / n
    d = [v - m for v in x]
    lag = int(math.floor(4 * (n / 100) ** (2 / 9)))
    s = sum(v * v for v in d) / n
    for L in range(1, min(lag, n - 1) + 1):
        w = 1 - L / (lag + 1)
        s += 2 * w * sum(d[t] * d[t - L] for t in range(L, n)) / n
    return max(s, 0.0) / n


def max_drawdown(usd: Sequence[float]) -> float:
    peak = cum = dd = 0.0
    for x in usd:
        cum += x
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    return dd


def score(trades: Sequence[dict], d: dict, n_tries: int) -> dict:
    """One trade row. d: the rule's definition (min_n, baseline, effect)."""
    n, p0 = len(trades), d["baseline"]
    alpha = edge.sidak_alpha(n_tries)
    k = sum(t["usd"] > 0 for t in trades)
    out = {"n": n, "k": k, "rate": k / n if n else None, "ci": stats.wilson(k, n), "baseline": p0,
           "needed": edge.power_n(p0, d["effect"], alpha), "min_n": d["min_n"], "effect": d["effect"],
           "first": min((t["session"] for t in trades), default=None),
           "last": max((t["session"] for t in trades), default=None),
           "roll_week_trades": sum(t["roll_week"] for t in trades)}
    if n:
        usd = [t["usd"] for t in trades]
        pts = [t["pts"] for t in trades]
        out.update(mean_pts=sum(pts) / n, mean_usd=sum(usd) / n, max_drawdown_usd=max_drawdown(usd))
        vp, vu = nw_var_mean(pts), nw_var_mean(usd)
        out.update(se_pts=math.sqrt(vp) if vp is not None else None, se_usd=math.sqrt(vu) if vu is not None else None)
        if n >= 2:
            m = sum(usd) / n
            sd = math.sqrt(sum((x - m) ** 2 for x in usd) / (n - 1))
            out["sharpe"] = m / sd if sd > 0 else None
            out["t_stat"] = m / math.sqrt(vu) if vu else None
            m2 = sum((x - m) ** 2 for x in usd) / n
            out["skew"] = sum((x - m) ** 3 for x in usd) / n / m2 ** 1.5 if m2 > 0 else None
            out["kurt_raw"] = sum((x - m) ** 4 for x in usd) / n / m2 ** 2 if m2 > 0 else None
        wins, losses = [x for x in usd if x > 0], [x for x in usd if x <= 0]
        ci = out["ci"]
        if wins and losses and ci and sum(losses) < 0:
            b = (sum(wins) / len(wins)) / abs(sum(losses) / len(losses))
            f = ci[0] - (1 - ci[0]) / b
            out["half_kelly"] = max(0.0, f / 2)
    out["verdict_ci"] = stats.wilson(k, n, edge.ninv(1 - alpha / 2)) if n else None
    return out


def deflate(rows: Sequence[dict], n_tries: int) -> None:
    """Adds dsr / sr0 to every row with a Sharpe ratio: SR0 = sd(SR)[(1-g) z(1 - 1/N) + g z(1 - 1/(N e))],
    DSR = Phi[(SR - SR0) sqrt(T - 1) / sqrt(1 - skew SR + (kurt - 1)/4 SR^2)], with sd(SR) the spread of the rows'
    Sharpe ratios (unavailable with fewer than 2)."""
    srs = [r["sharpe"] for r in rows if r.get("sharpe") is not None]
    if len(srs) < 2 or n_tries < 2:
        for r in rows:
            if r.get("sharpe") is not None:
                r["dsr_why"] = "needs the Sharpe ratios of at least 2 strategy rows"
        return
    m = sum(srs) / len(srs)
    sd = math.sqrt(sum((x - m) ** 2 for x in srs) / (len(srs) - 1))
    sr0 = sd * ((1 - EULER) * edge.ninv(1 - 1 / n_tries) + EULER * edge.ninv(1 - 1 / (n_tries * math.e)))
    for r in rows:
        sr = r.get("sharpe")
        if sr is None or r.get("skew") is None:
            continue
        den = 1 - r["skew"] * sr + (r["kurt_raw"] - 1) / 4 * sr * sr
        r["sr0"] = sr0
        if den <= 0 or r["n"] < 2:
            r["dsr_why"] = "the Sharpe ratio's variance term is not positive"
            continue
        r["dsr"] = stats.ncdf((sr - sr0) * math.sqrt(r["n"] - 1) / math.sqrt(den))


def verdict(r: dict, needs_dsr: bool) -> None:
    n = r["n"]
    if n < r["min_n"]:
        r.update(verdict=f"too few ({n})", status="few")
        return
    ci = r["verdict_ci"]
    above = ci and ci[0] > r["baseline"]
    if above and (not needs_dsr or (r.get("dsr") or 0) > 0.95):
        r.update(verdict="edge", status="edge")
    else:
        r.update(verdict="no edge found", status="none")


def call_row(calls: Sequence[dict], d: dict, n_tries: int) -> dict:
    n = len(calls)
    k = sum(c["hit"] for c in calls)
    alpha = edge.sidak_alpha(n_tries)
    r = {"n": n, "k": k, "rate": k / n if n else None, "ci": stats.wilson(k, n), "baseline": d["baseline"],
         "needed": edge.power_n(d["baseline"], d["effect"], alpha), "min_n": d["min_n"], "effect": d["effect"],
         "first": min((c["session"] for c in calls), default=None),
         "last": max((c["session"] for c in calls), default=None),
         "verdict_ci": stats.wilson(k, n, edge.ninv(1 - alpha / 2)) if n else None,
         "roll_week_trades": sum(c["roll_week"] for c in calls), "kind": "call"}
    verdict(r, False)
    return r


def run(sessions: Sequence[dict], defs: dict, n_tries: int) -> dict:
    """{market: {rule: row}} for the trade and call rules; defs: {rule: definition}."""
    out = {}
    for m in ("NQ", "ES"):
        every = sorted((s for s in sessions if s["market"] == m), key=lambda s: s["session"])
        gaps = {s["session"]: g for s in every for g in [bar_gap(s)] if g}
        ss = [s for s in every if s["session"] not in gaps]
        pos = [t for s in ss if (s.get("regime") or "").upper() == "POSITIVE" for t in [gamma_reversion(s)] if t]
        neg = [t for s in ss if (s.get("regime") or "").upper() == "NEGATIVE" for t in [gamma_reversion(s)] if t]
        orr = [t for s in ss for t in [opening_range(s)] if t]
        pin = [t for s in ss for t in [opex_pin(s)] if t]
        prev = {}
        for a, b in zip(ss, ss[1:]):
            if marketcal.previous_trading_day(date.fromisoformat(b["session"])).isoformat() == a["session"]:
                prev[b["session"]] = a
        vp = [c for s in ss for c in [variance_premium(s, prev.get(s["session"]))] if c]
        rows = {"gamma_reversion": score(pos, defs["gamma_reversion"], n_tries),
                "opening_range": score(orr, defs["opening_range"], n_tries),
                "opex_pin": score(pin, defs["opex_pin"], n_tries)}
        rows["gamma_reversion"]["comparison"] = {"regime": "NEGATIVE", "n": len(neg), "k": sum(t["usd"] > 0 for t in neg),
                                                 "mean_pts": sum(t["pts"] for t in neg) / len(neg) if neg else None}
        rows["opex_pin"]["monthly_trades"] = sum(t["monthly"] for t in pin)
        deflate(list(rows.values()), n_tries)
        for r in rows.values():
            r["kind"] = "trade"
            verdict(r, True)
        rows["variance_premium"] = call_row(vp, defs["variance_premium"], n_tries)
        out[m] = {"sessions": len(ss), "skipped": [{"session": k, "why": v} for k, v in sorted(gaps.items())],
                  "data_from": ss[0]["session"] if ss else None,
                  "data_through": ss[-1]["session"] if ss else None, "rows": rows}
    return out


# ---------------------------------------------------------------- the pair test
MK = (-3.33613, -6.1101, -6.823)       # MacKinnon (2010): two variables, constant, 5%


def ols(y: Sequence[float], xs: Sequence[Sequence[float]]) -> tuple:
    """Least squares y = X b (X given as columns); returns (b, residuals, standard errors). Small dense solve."""
    k, n = len(xs), len(y)
    xtx = [[sum(xs[i][t] * xs[j][t] for t in range(n)) for j in range(k)] for i in range(k)]
    xty = [sum(xs[i][t] * y[t] for t in range(n)) for i in range(k)]
    inv = _inverse(xtx)
    b = [sum(inv[i][j] * xty[j] for j in range(k)) for i in range(k)]
    res = [y[t] - sum(b[i] * xs[i][t] for i in range(k)) for t in range(n)]
    s2 = sum(e * e for e in res) / (n - k)
    return b, res, [math.sqrt(s2 * inv[i][i]) for i in range(k)]


def _inverse(a: list) -> list:
    n = len(a)
    m = [row[:] + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[p] = m[p], m[c]
        pv = m[c][c]
        if pv == 0:
            raise ValueError("singular")
        m[c] = [v / pv for v in m[c]]
        for r in range(n):
            if r != c:
                f = m[r][c]
                m[r] = [v - f * w for v, w in zip(m[r], m[c])]
    return [row[n:] for row in m]


def engle_granger(ndx: Sequence, spx: Sequence, n: int = 504) -> dict:
    """ndx, spx: [(date, close), ...]; the last n common dates."""
    a, b = dict(ndx), dict(spx)
    days = sorted(set(a) & set(b))[-n:]
    if len(days) < 100:
        return {"status": "unavailable", "why": f"needs 100 common daily closes, has {len(days)}"}
    y = [math.log(a[d]) for d in days]
    x = [math.log(b[d]) for d in days]
    (c0, beta), e, _ = ols(y, [[1.0] * len(days), x])
    de = [e[t] - e[t - 1] for t in range(1, len(e))]
    yy = de[1:]
    lagged = e[1:-1]
    dlag = de[:-1]
    (lam, phi), _, se = ols(yy, [lagged, dlag])
    T = len(yy)
    tstat = lam / se[0]
    cv = MK[0] + MK[1] / T + MK[2] / (T * T)
    hl = -math.log(2) / math.log(1 + lam) if -1 < lam < 0 else None
    coint = tstat < cv
    return {"status": "ok", "first": days[0], "last": days[-1], "n": len(days), "T": T, "beta": beta, "alpha": c0,
            "lambda": lam, "phi": phi, "t": tstat, "cv": cv, "half_life": hl, "cointegrated": coint,
            "verdict": "cointegrated: no pair rule registered yet" if coint else "no edge found: no cointegration"}
