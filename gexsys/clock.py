"""The charm clock: today's chain repriced at later times in the cash session (owner, 9 Dec 2026).

Only time changes. Each contract keeps its implied volatility, open interest, positioning sign and the price it was
priced at (sticky strike, as gexsys/engine.py gamma_profile); T shrinks to (expiry - h) / YEAR_SECONDS, floored at
pricing.MIN_T as the engine floors it, and a contract whose expiry (its own settlement time, so AM-settled roots go
at the open) is at or before h drops out. A contract on its own forward keeps its carry rates: c_T and DF scale as
exp(rate x T), so c_T(h) = c_T ** (T_h / T) and DF(h) = DF ** (T_h / T).

Charm (d delta / d calendar time, per year) on the forward path is BSM's with the rates the carry implies:
DF = exp(-r T) and c_T = exp((r - q) T) give r = -ln DF / T and q = r - ln c_T / T, and DF x c_T = exp(-q T) is
exactly the delta factor of an option on F = c_T x S. Futures options (Black-76) are BSM with q = r.

Everything here is a model: "time decay only; price, IV and open interest held". Levels are in the options'
underlying (index) prices; the futures mapping frozen at 9:30 converts them, as for every level (CLAUDE.md).
docs: notes/bands-charm/math.md, docs/METHODOLOGY.md.
"""
from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Optional

from . import marketcal, pricing
from .ladder import band_width
from .engine import (YEAR_SECONDS, ContractExposure, EngineConfig, GexResult, _contract_gamma_at, _is_futures,
                     contract_q, find_crossings, gamma_profile, unit_scale)
from .models import ChainSnapshot, OptionType
from .parity import spot_gamma

VERSION = "clock-v1"
TIMING: dict = {}          # underlying -> seconds of the last run (Data health); kept out of the result, which must be reproducible
FLOW_LABEL = "model: hedging from time decay alone, price and positions held"


def horizons(asof: datetime) -> list[datetime]:
    """The times the clock reprices at, from the market calendar: now + 30 min, each full hour after it, the close
    - 15 min and the close - 1 min. Before the open they start from the open; at or after the close - 1 min, none
    (the session is over). Early closes come from marketcal."""
    now = asof.astimezone(marketcal.NY)
    d = now.date()
    if not marketcal.is_trading_day(d):
        return []
    o, c = marketcal.rth_open_dt(d), marketcal.rth_close_dt(d)
    last = c - timedelta(minutes=1)
    if now >= last:
        return []
    start = max(now, o)
    out = []
    first = start + timedelta(minutes=30)
    if first < c - timedelta(minutes=15):
        out.append(first)
        h = first.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        while h < c - timedelta(minutes=15):
            out.append(h)
            h += timedelta(hours=1)
    for x in (c - timedelta(minutes=15), last):
        if x > start:
            out.append(x)
    return sorted(set(out))


def _carry_at(carry: tuple, t: float, t_h: float) -> tuple:
    ct, df = carry
    k = t_h / t if t > 0 else 1.0
    return ct ** k, df ** k


def gamma_at(r: ContractExposure, s: float, t_h: float, snap: ChainSnapshot) -> float:
    """The row's gamma priced at s with t_h years left; with t_h = r.t_years it is the engine's own value."""
    if r.carry is not None:
        ct, df = _carry_at(r.carry, r.t_years, t_h)
        return spot_gamma(ct * s, r.contract.strike, t_h, df, r.iv, ct)
    return _contract_gamma_at(r.contract, s, t_h, r.iv, snap)


def charm_at(r: ContractExposure, s: float, t_h: float, snap: ChainSnapshot) -> float:
    """d(delta)/d(calendar time) per year, the row's own model (see the module note)."""
    t = max(t_h, pricing.MIN_T)
    is_call = r.contract.option_type == OptionType.CALL
    if r.carry is not None:
        ct, df = _carry_at(r.carry, r.t_years, t_h)
        rate = -math.log(df) / t
        return pricing.bsm_charm(s, r.contract.strike, t, rate, rate - math.log(ct) / t, r.iv, is_call)
    if _is_futures(snap):
        return pricing.bsm_charm(s, r.contract.strike, t, snap.rate, snap.rate, r.iv, is_call)
    return pricing.bsm_charm(s, r.contract.strike, t, snap.rate, contract_q(r.contract, snap), r.iv, is_call)


def rows_at(res: GexResult, snap: ChainSnapshot, cfg: EngineConfig, h: datetime) -> list[ContractExposure]:
    """The result's rows as they would stand at h: expired contracts out, T shortened, gamma and exposure repriced."""
    s, scale, out = res.spot, unit_scale(cfg.unit, res.spot), []
    for r in res.rows:
        if r.contract.expiration <= h or r.iv is None or r.iv <= 0:
            continue
        t_h = (r.contract.expiration - h).total_seconds() / YEAR_SECONDS
        g = gamma_at(r, s, t_h, snap)
        if not math.isfinite(g) or g < 0:
            continue
        ct = _carry_at(r.carry, r.t_years, t_h) if r.carry is not None else None
        out.append(replace(r, t_years=t_h, dte=t_h * 365.0, gamma=g, carry=ct,
                           exposure=r.sign * r.contract.open_interest * g * r.contract.multiplier * scale))
    return out


def _by_strike(rows: list[ContractExposure]) -> dict:
    bs: dict[float, dict] = {}
    for r in rows:
        d = bs.setdefault(r.contract.level_strike, {"call": 0.0, "put": 0.0, "net": 0.0})
        d["call" if r.contract.option_type == OptionType.CALL else "put"] += r.exposure
        d["net"] += r.exposure
    return bs


def _wall(bs: dict, side: str, s: float, above: bool) -> Optional[float]:
    c = [(k, v[side]) for k, v in bs.items() if v[side] != 0 and (k >= s if above else k <= s)]
    return max(c, key=lambda kv: abs(kv[1]))[0] if c else None


def _strength(rows: list[ContractExposure], k: float, w: float) -> float:
    """A level's gamma strength: total |exposure| of the strikes it gathers (within half a band width, as
    gexsys/levels.py ranked_levels gathers a level's neighbours). Sign ignored, so a % change stays meaningful."""
    return sum(abs(r.exposure) for r in rows if abs(r.contract.level_strike - k) < w / 2)


def _state(rows, snap, cfg, s):
    bs = _by_strike(rows)
    prof, _cov = gamma_profile(rows, snap, cfg, s) if rows else ([], 0.0)
    xs = find_crossings(prof)
    return bs, (min(xs, key=lambda x: abs(x - s)) if xs else None)


def levels_of(summary: dict) -> dict:
    """The named levels the clock follows, in index prices: CW, PW and the ranked C1-C3, P1-P3, Ab1."""
    p = lambda x: x.get("price") if isinstance(x, dict) else x
    out = {"CW": p(summary.get("call_wall")), "PW": p(summary.get("put_wall"))}
    rk = summary.get("ranked") or {}
    for side, tag, n in (("call", "C", 3), ("put", "P", 3), ("abs", "Ab", 1)):
        for i, x in enumerate((rk.get(side) or [])[:n]):
            out[f"{tag}{i + 1}"] = p(x)
    return {k: v for k, v in out.items() if v is not None}


def clock(res: GexResult, snap: ChainSnapshot, cfg: EngineConfig, levels: Optional[dict] = None,
          sigma: Optional[float] = None, at: Optional[list] = None) -> dict:
    """The clock for one calculation. levels: {name: strike (index price)} to follow (levels_of); sigma: the
    session's 1-sigma move in index points (for the pin candidate); at: the horizons (default horizons(res.asof))."""
    hs = horizons(res.asof) if at is None else at
    base = {"version": VERSION, "asof": res.asof.isoformat(), "unit": cfg.unit, "label": FLOW_LABEL,
            "held": "time decay only; price, IV and open interest held"}
    if res.status == "UNAVAILABLE" or not res.rows:
        return {**base, "status": "unavailable", "reason": "no calculation to reprice"}
    if not hs:
        day = res.asof.astimezone(marketcal.NY).date()
        why = "the session is over" if marketcal.is_trading_day(day) else "no cash session today"
        return {**base, "status": "unavailable", "reason": why}
    s = res.spot
    w = band_width(s)
    lv = {n: float(k) for n, k in (levels or {}).items() if k is not None}
    g0 = {n: _strength(res.rows, k, w) for n, k in lv.items()}
    out = []
    for h in hs:
        rows = rows_at(res, snap, cfg, h)
        bs, zg = _state(rows, snap, cfg, s)
        flow = sum(r.sign * r.contract.open_interest * r.contract.multiplier * s * charm_at(r, s, r.t_years, snap)
                   for r in rows) * 3600.0 / YEAR_SECONDS
        out.append({
            "t": h.isoformat(), "contracts": len(rows), "zero_gamma": zg,
            "call_wall": _wall(bs, "call", s, True), "put_wall": _wall(bs, "put", s, False),
            "net": sum(r.exposure for r in rows),
            "levels": {n: (None if not g0[n] else _strength(rows, k, w) / g0[n] - 1.0) for n, k in lv.items()},
            "flow_per_hour": flow,
        })
    pin = None
    ph = marketcal.rth_close_dt(res.asof.astimezone(marketcal.NY).date()) - timedelta(minutes=15)
    if sigma and sigma > 0 and ph in hs:
        last = rows_at(res, snap, cfg, ph)
        near = {k: abs(v["net"]) for k, v in _by_strike(last).items() if abs(k - s) <= 0.5 * sigma}
        pin = max(near, key=near.get) if near else None
    return {**base, "status": "ok", "ref_price": s, "levels_at": lv, "horizons": out, "pin_candidate": pin,
            "pin_note": "where modeled gamma concentrates at the close - 15 min, within 0.5 sigma of the price"}
