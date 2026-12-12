"""The Quant tab's Risk panel (studies/quant/v4.json "risk"), from plain inputs (no I/O here). Hypothetical: one long
contract held for one session, close to close; no position is ever taken.

Daily index log returns (Tradier history), the last WINDOW sessions; losses L = -r. Per level a in (0.95, 0.99):
  normal       VaR = (z_a sigma - mu) S,  ES = (sigma phi(z_a)/(1 - a) - mu) S      (sample mean and sd)
  GARCH        the same with sigma = the GARCH(1,1)-t next-session sd (gexsys/quant/garch.py), mu = 0
  historical   VaR = the a-quantile of the losses (linear interpolation), ES = the mean loss at or beyond it
  Cornish-Fisher  z_cf = z + (z^2-1)S/6 + (z^3-3z)K/24 - (2z^3-5z)S^2/36 (K = EXCESS kurtosis), only where z_cf is
               increasing in z over [-4, 4] (else "not valid": the expansion folds over)
Points = VaR (decimal) x the last close; dollars = points x the contract multiplier (NQ $20, ES $50 a point; the index
stands in for the future).
Kupiec backtest: for each of the last BACKTEST sessions, the VaR from the WINDOW sessions before it only (no look-ahead),
a breach when that session's loss exceeds it; LR = -2 ln[(1-p)^(n-x) p^x] + 2 ln[(1-x/n)^(n-x) (x/n)^x],
p-value from chi-square with 1 degree of freedom, P = erfc(sqrt(LR/2)).
"""
from __future__ import annotations

import math
from datetime import date
from typing import Optional, Sequence

from gexsys import marketcal

from . import stats

LEVELS = (0.95, 0.99)
Z = {0.95: 1.6448536269514722, 0.99: 2.3263478740408408}
WINDOW = 252
BACKTEST = 508
MULT = {"NQ": 20.0, "ES": 50.0}


def quantile(xs: Sequence[float], q: float) -> float:
    """Linear interpolation between order statistics (type 7)."""
    s = sorted(xs)
    h = (len(s) - 1) * q
    lo = math.floor(h)
    return s[lo] + (h - lo) * (s[min(lo + 1, len(s) - 1)] - s[lo])


def cf_z(z: float, S: float, K: float) -> float:
    return z + (z * z - 1) * S / 6 + (z ** 3 - 3 * z) * K / 24 - (2 * z ** 3 - 5 * z) * S * S / 36


def cf_valid(S: float, K: float) -> bool:
    """Cornish-Fisher is usable only while z_cf increases with z (checked on a 0.01 grid over [-4, 4])."""
    prev = cf_z(-4.0, S, K)
    for i in range(1, 801):
        cur = cf_z(-4.0 + i * 0.01, S, K)
        if cur <= prev:
            return False
        prev = cur
    return True


def historical(losses: Sequence[float], a: float) -> tuple:
    v = quantile(losses, a)
    tail = [x for x in losses if x >= v]
    return v, sum(tail) / len(tail), len(tail)


def var_table(r: Sequence[float], close: float, mult: float, garch_sd: Optional[float]) -> list:
    n = len(r)
    mu = sum(r) / n
    sd = math.sqrt(sum((x - mu) ** 2 for x in r) / (n - 1))
    m2 = sum((x - mu) ** 2 for x in r) / n
    S = sum((x - mu) ** 3 for x in r) / n / m2 ** 1.5
    K = sum((x - mu) ** 4 for x in r) / n / m2 ** 2 - 3
    losses = [-x for x in r]
    ok = cf_valid(S, K)
    rows = []
    for a in LEVELS:
        z = Z[a]
        tail = stats.npdf(z) / (1 - a)
        hv, he, hn = historical(losses, a)
        row = {"level": a, "normal": {"var": z * sd - mu, "es": sd * tail - mu},
               "historical": {"var": hv, "es": he, "tail_n": hn},
               "cornish_fisher": {"var": cf_z(z, S, K) * sd - mu, "es": None} if ok else {"var": None, "es": None, "why": "not valid: the expansion folds over at this skew and kurtosis"},
               "garch": {"var": z * garch_sd, "es": garch_sd * tail} if garch_sd else None}
        for k in ("normal", "historical", "cornish_fisher", "garch"):
            v = row[k]
            if v and v.get("var") is not None:
                v["points"] = v["var"] * close
                v["usd"] = v["points"] * mult
                if v.get("es") is not None:
                    v["es_points"] = v["es"] * close
                    v["es_usd"] = v["es_points"] * mult
        rows.append(row)
    return rows, {"n": n, "mean": mu, "sd": sd, "skew": S, "kurt": K, "cf_valid": ok}


def kupiec(x: int, n: int, p: float) -> dict:
    """Unconditional coverage: x breaches in n at a breach chance p."""
    if n <= 0:
        return {"x": x, "n": n}
    ph = x / n
    ll0 = (n - x) * math.log(1 - p) + x * math.log(p)
    ll1 = ((n - x) * math.log(1 - ph) if x < n else 0.0) + (x * math.log(ph) if x > 0 else 0.0)
    lr = max(0.0, -2 * (ll0 - ll1))
    return {"x": x, "n": n, "expected": n * p, "rate": ph, "lr": lr, "p_value": math.erfc(math.sqrt(lr / 2)),
            "ci": stats.wilson(x, n)}


def backtest(r: Sequence[float]) -> dict:
    """Rolling one-day VaR (normal and historical, 95% and 99%) from the WINDOW returns before each test day."""
    n_test = min(BACKTEST, len(r) - WINDOW)
    if n_test < 50:
        return {"status": "unavailable", "why": f"needs {WINDOW + 50} daily returns, has {len(r)}"}
    out = {}
    for a in LEVELS:
        hits = {"normal": 0, "historical": 0}
        for t in range(len(r) - n_test, len(r)):
            w = r[t - WINDOW:t]
            mu = sum(w) / WINDOW
            sd = math.sqrt(sum((x - mu) ** 2 for x in w) / (WINDOW - 1))
            loss = -r[t]
            hits["normal"] += loss > Z[a] * sd - mu
            hits["historical"] += loss > quantile([-x for x in w], a)
        out[str(a)] = {k: kupiec(v, n_test, 1 - a) for k, v in hits.items()}
    return {"status": "ok", "n": n_test, "window": WINDOW, "levels": out}


def risk(closes: Sequence, market: str, fit: Optional[dict]) -> dict:
    """closes: [(date, close), ...] oldest first (the index's daily history)."""
    if len(closes) < WINDOW + 1:
        return {"status": "unavailable", "why": f"needs {WINDOW + 1} daily closes, has {len(closes)}"}
    r = [math.log(b[1] / a[1]) for a, b in zip(closes, closes[1:])]
    w = r[-WINDOW:]
    if max(w) == min(w):
        return {"status": "unavailable", "why": "no movement"}
    close = closes[-1][1]
    gsd = math.sqrt(fit["next_var"]) if fit and fit.get("status") == "ok" and fit.get("next_var") else None
    rows, mom = var_table(w, close, MULT[market], gsd)
    try:
        roll = marketcal.roll_week(date.fromisoformat(closes[-1][0]))
    except (TypeError, ValueError):
        roll = None
    return {"status": "ok", "market": market, "asof": closes[-1][0], "close": close, "mult": MULT[market],
            "roll_week": roll,                         # the first return's date: n returns span n sessions
            "window": {"first": closes[-WINDOW][0], "last": closes[-1][0], **mom}, "rows": rows,
            "garch": bool(gsd), "backtest": backtest(r), "hypothetical": True}
