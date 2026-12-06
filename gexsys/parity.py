"""Forward and discount per expiry from put-call parity, the quote filter, and gamma with respect to spot on each
expiry's own forward (notes/prompts/tradier.md step 2; checks V5, V6, V7). Pure functions: nothing here fetches.

V5  quote filter: two-sided, not crossed or locked, fresh enough, spread <= max(1 tick, 25% of mid).
    Ticks, measured on 65,000+ saved Tradier quotes (6 Dec 2026): index roots $0.05 below $3.00, $0.10 from $3.00;
    QQQ/SPY $0.01.
Parity (European index options only): C - P = DF * (F - K), a straight line in K, fitted per (root, expiry) on the
    strikes within NEAR of F where both legs pass V5, at least MIN_STRIKES, weighted by 1/(spread_C^2 + spread_P^2).
    T >= LONG_DAYS: weighted least squares of (C - P) on K; slope = -DF, intercept = DF * F.
    Shorter: DF = exp(-r T) with r from the long expiries' implied rates (else the fallback rate); F is the weighted
    median of K + (C - P) / DF.
V6  residual RMS <= half the median spread of the C - P quotes.
V7  the implied rate of a long expiry within RATE_BAND of the reference rate.
Gamma w.r.t. spot: V = DF * B(F) with F = c * S, so Gamma_S = DF * B''(F) * c^2, B the undiscounted Black price.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Iterable, Optional

from . import pricing

INDEX_TICKS = (3.0, 0.05, 0.10)        # (break, tick below, tick at or above)
ETF_TICK = 0.01
ETF_ROOTS = {"QQQ", "SPY"}
MAX_SPREAD_SHARE = 0.25
NEAR = 0.02                             # strikes within 2% of F (the error from a wrong r stays under 0.3 NDX pt)
MIN_STRIKES = 5
LONG_DAYS = 30.0
RATE_BAND = 0.015                       # V7: +-1.5 rate points
DF_RANGE = (0.80, 1.02)                 # a fitted DF outside this is not a discount factor: the fit fails
YEAR_S = 365.0 * 86400.0


def tick(root: str, price: float) -> float:
    if root.upper() in ETF_ROOTS:
        return ETF_TICK
    brk, lo, hi = INDEX_TICKS
    return lo if price < brk else hi


def quote_check(root: str, bid: Optional[float], ask: Optional[float], age_s: Optional[float] = None,
                max_age_s: Optional[float] = None) -> Optional[str]:
    """V5. None when the quote passes, else the reason it doesn't."""
    if bid is None or ask is None or not (bid > 0 and ask > 0):
        return "not two-sided"
    if ask < bid:
        return "crossed"
    if ask == bid:
        return "locked"
    if max_age_s is not None and (age_s is None or age_s > max_age_s):
        return "too old" if age_s is not None else "no quote time"
    mid = 0.5 * (bid + ask)
    if ask - bid > max(tick(root, mid), MAX_SPREAD_SHARE * mid) + 1e-9:
        return "spread too wide"
    return None


@dataclass
class Leg:
    strike: float
    call_mid: float
    put_mid: float
    call_spread: float
    put_spread: float


@dataclass
class Fit:
    root: str
    expiry: datetime
    t: float                            # years, the same T as the pricing
    forward: Optional[float] = None
    df: Optional[float] = None
    rate: Optional[float] = None        # -ln(DF)/T
    method: str = ""                    # "regression" | "median"
    n: int = 0
    resid_rms: Optional[float] = None
    median_spread: Optional[float] = None
    ok: bool = False
    why: str = ""
    checks: list = field(default_factory=list)
    fallback: str = ""                  # why a long expiry's rate was fixed instead of fitted


def weighted_median(values: list[float], weights: list[float]) -> float:
    """The smallest value at which the cumulative weight reaches half; the mean of the two middle values on an
    exact tie (so equal weights give the ordinary median)."""
    pairs = sorted(zip(values, weights))
    total = sum(w for _, w in pairs)
    acc = 0.0
    for i, (v, w) in enumerate(pairs):
        acc += w
        if abs(acc - total / 2) <= 1e-12 * total and i + 1 < len(pairs):
            return 0.5 * (v + pairs[i + 1][0])
        if acc > total / 2:
            return v
    return pairs[-1][0]


def _near(legs: list[Leg], f: float) -> list[Leg]:
    return [g for g in legs if abs(g.strike / f - 1.0) <= NEAR + 1e-12]


def fit_expiry(root: str, expiry: datetime, t: float, legs: list[Leg], f_guess: float,
               short_rate: Optional[float] = None, ref_rate: Optional[float] = None, fixed_rate: bool = False) -> Fit:
    """One (root, expiry). legs: strikes where both legs passed V5. short_rate: the rate for T < LONG_DAYS (from
    rate_curve, else the fallback). ref_rate: V7's reference. fixed_rate: take DF from short_rate whatever T is."""
    fit = Fit(root, expiry, t)
    legs = [g for g in legs if g.call_spread > 0 and g.put_spread > 0]     # a zero spread has no weight (V5 drops them)
    if t <= 0:
        fit.why = "expired"
        return fit
    long = t * 365.0 >= LONG_DAYS and not fixed_rate
    if not long and short_rate is None:
        fit.why = "no rate for a short expiry"
        return fit
    f = f_guess
    for _ in range(3):                  # the 2% window depends on F: refit until the strikes used stop changing
        use = _near(legs, f)
        if len(use) < MIN_STRIKES:
            fit.n, fit.why = len(use), f"{len(use)} strikes within {NEAR:.0%} of F (need {MIN_STRIKES})"
            return fit
        y = [g.call_mid - g.put_mid for g in use]
        k = [g.strike for g in use]
        w = [1.0 / (g.call_spread ** 2 + g.put_spread ** 2) for g in use]
        if long:
            sw = sum(w)
            mk = sum(wi * ki for wi, ki in zip(w, k)) / sw
            my = sum(wi * yi for wi, yi in zip(w, y)) / sw
            sxx = sum(wi * (ki - mk) ** 2 for wi, ki in zip(w, k))
            if sxx <= 0:
                fit.why = "strikes do not vary"
                return fit
            slope = sum(wi * (ki - mk) * (yi - my) for wi, ki, yi in zip(w, k, y)) / sxx
            df = -slope
            if not DF_RANGE[0] < df < DF_RANGE[1]:
                fit.n, fit.why = len(use), f"fitted DF {df:.4f} is not a discount factor"
                return fit
            new_f = (my - slope * mk) / df
            fit.method = "regression"
        else:
            df = math.exp(-short_rate * t)
            new_f = weighted_median([ki + yi / df for ki, yi in zip(k, y)], w)
            fit.method = "median"
        same = {g.strike for g in _near(legs, new_f)} == {g.strike for g in use}
        f = new_f
        if same:
            break
    fit.forward, fit.df, fit.n = f, df, len(use)
    fit.rate = -math.log(df) / t
    resid = [yi - df * (f - ki) for ki, yi in zip(k, y)]
    fit.resid_rms = math.sqrt(sum(r * r for r in resid) / len(resid))
    spreads = sorted(g.call_spread + g.put_spread for g in use)
    m = len(spreads)
    fit.median_spread = spreads[m // 2] if m % 2 else 0.5 * (spreads[m // 2 - 1] + spreads[m // 2])
    v6 = fit.resid_rms <= 0.5 * fit.median_spread + 1e-12
    fit.checks.append({"id": "V6", "status": "pass" if v6 else "fail",
                       "detail": f"residual RMS {fit.resid_rms:.4f} vs half the median C-P spread "
                                 f"{0.5 * fit.median_spread:.4f}; {fit.n} strikes", "n": fit.n})
    if long and ref_rate is not None:
        v7 = abs(fit.rate - ref_rate) <= RATE_BAND
        fit.checks.append({"id": "V7", "status": "pass" if v7 else "fail",
                           "detail": f"implied rate {fit.rate:.2%} vs {ref_rate:.2%} (band {RATE_BAND:.1%})", "n": fit.n})
    fit.ok = all(c["status"] == "pass" for c in fit.checks)
    fit.why = "" if fit.ok else "; ".join(c["detail"] for c in fit.checks if c["status"] != "pass")
    return fit


def rate_curve(fits: Iterable[Fit]) -> Optional[Callable[[float], float]]:
    """r for the short expiries: the median implied rate of the long expiries that passed V6 and V7, flat in T.
    Not interpolated: on 4 Dec's closing quotes SPX (AM) at 41.7 days gave 5.11% and SPXW at 42 days 3.06%, so a
    line through the points jumped 2 rate points within hours; a short expiry's F moves by at most (F - K) T dr,
    so a robust level matters and a term structure does not. None without any long fit."""
    rates = sorted(f.rate for f in fits if f.ok and f.method == "regression")
    if not rates:
        return None
    m = len(rates)
    r = rates[m // 2] if m % 2 else 0.5 * (rates[m // 2 - 1] + rates[m // 2])
    return lambda t: r


def fit_chain(groups: dict, f_guess: float, fallback_rate: float) -> dict:
    """groups: {(root, expiry): (t, [Leg])}. The long expiries first (those passing V6 and V7 set the rate curve),
    then the short ones with DF from the curve (else fallback_rate). A long expiry whose regression failed is refit
    the short way, its rate fixed, the reason kept in .fallback: on 4 Dec's closing NDX quotes (half-spreads of 60+
    points on C - P) the slope gave rates from -11% to +24%, while F itself was well determined."""
    out = {}
    for key, (t, legs) in groups.items():
        if t * 365.0 >= LONG_DAYS:
            out[key] = fit_expiry(key[0], key[1], t, legs, f_guess, ref_rate=fallback_rate)
    curve = rate_curve(out.values())
    for key, (t, legs) in groups.items():
        first = out.get(key)
        if first is not None and first.ok:
            continue
        fit = fit_expiry(key[0], key[1], t, legs, f_guess, short_rate=curve(t) if curve else fallback_rate,
                         fixed_rate=True)
        if first is not None:
            fit.fallback = first.why
        out[key] = fit
    return out


# ------------------------------------------------------------------------------------- pricing on the forward
def _d1(f: float, k: float, t: float, vol: float) -> float:
    t = max(t, pricing.MIN_T)
    vol = max(vol, pricing.MIN_VOL)
    return (math.log(f / k) + 0.5 * vol * vol * t) / (vol * math.sqrt(t))


def black_price(f: float, k: float, t: float, df: float, vol: float, is_call: bool) -> float:
    """DF * B(F): Black-76 on the expiry's own forward and discount."""
    if t <= 0:
        return df * max(0.0, (f - k) if is_call else (k - f))
    d1 = _d1(f, k, t, vol)
    d2 = d1 - max(vol, pricing.MIN_VOL) * math.sqrt(max(t, pricing.MIN_T))
    if is_call:
        return df * (f * pricing.norm_cdf(d1) - k * pricing.norm_cdf(d2))
    return df * (k * pricing.norm_cdf(-d2) - f * pricing.norm_cdf(-d1))


def spot_gamma(f: float, k: float, t: float, df: float, vol: float, c: float) -> float:
    """Gamma with respect to spot: DF * B''(F) * c^2, with F = c * S and B''(F) = n(d1) / (F vol sqrt(T))."""
    t = max(t, pricing.MIN_T)
    vol = max(vol, pricing.MIN_VOL)
    return df * pricing.norm_pdf(_d1(f, k, t, vol)) / (f * vol * math.sqrt(t)) * c * c


def implied_vol(price: float, f: float, k: float, t: float, df: float, is_call: bool,
                price_tol: Optional[float] = pricing.QUOTE_TOL,
                max_vol_err: float = pricing.QUOTE_MAX_VOL_ERR) -> tuple[Optional[float], str]:
    """The Black-76 IV on (F, DF): BSM with S = F and q = r = -ln(DF)/T is exactly DF * B(F)."""
    t = max(t, pricing.MIN_T)
    r = -math.log(df) / t
    return pricing.implied_vol_status(price, f, k, t, r, r, is_call, price_tol, max_vol_err)
