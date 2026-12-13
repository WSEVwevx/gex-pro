"""Additional options levels beyond the core GEX set.

All prices are in the options-underlying space (mapped to futures in mapping.py).

* 0DTE / next-expiration levels - the core GEX levels recomputed on the NEAREST expiration in
  the basket only.  Labeled "0DTE" only when it expires today (ET), else "next <MM-DD>".
* Volume walls - strikes within +/-5% of the reference price with the largest call / put VOLUME summed
  over the basket (calls at/above price, puts at/below, like the GEX walls).  Volume is
  today's (15-min delayed) and therefore moves intraday, unlike open interest (EOD).
  Outside the session it is the last session's volume.
* OI walls - strikes within +/-5% of the reference price with the largest raw call / put open interest
  (no gamma weighting).
* Max pain - per expiration, the settlement price that minimises the total intrinsic value
  paid to option holders:  argmin_K* sum_calls OI*max(0,K*-K) + sum_puts OI*max(0,K-K*),
  searched over that expiration's strikes.  A popular statistic, not a price target.
* Expected-move bands - from implied total variance, w(e) = IV_atm(e)^2 * T(e), with T in calendar
  years exactly as the IVs are annualized (so no 252-vs-365 mismatch):
    daily : variance of one full session. Outside RTH: w of the expiration that settles at the next
            session's close (it covers exactly the overnight plus that session). During RTH: the
            forward variance w(next session) - w(today) between the two session-close expirations.
            Without daily expirations: w(first expiration) / sessions until it.
    weekly: through this week's last expiration: w(that expiration) outside RTH; during RTH today's
            full-session variance plus w(week) - w(today).
  1-sd points = price * sqrt(variance). Anchor = previous session close during RTH, the last close
  outside RTH (so the bands are fixed for the whole session instead of moving with every snapshot).
* GEX profile - net exposure aggregated into equal-width price bins around the reference price,
  scaled to integers -99..99 for compact transport to TradingView.
"""
from __future__ import annotations

import dataclasses
import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Optional

from . import engine as eng
from . import marketcal, pricing
from .levels import RANK0_N, RANK0_WINDOW, LevelConfig, ranked_levels, summarize
from .models import ChainSnapshot, OptionContract, OptionType
from .providers.common import rebase_etf
from .providers.occ import curve_iv

NICE_WIDTHS = (0.5, 1, 2, 2.5, 5, 10, 25, 50, 100, 250)


def _basket_contracts(snap: ChainSnapshot, basket: list[str]) -> list[OptionContract]:
    b = set(basket)
    return [c for c in snap.contracts if c.expiration.date().isoformat() in b]


def nearest_expiry_levels(snap: ChainSnapshot, cfg: eng.EngineConfig, res: eng.GexResult,
                          move_to: Optional[dict] = None) -> Optional[dict]:
    if not res.basket:
        return None
    today = res.asof.astimezone(marketcal.NY).date().isoformat()
    # the first expiry with usable vols: before the open the previous session's smile leaves today's expiry out
    # (2 Dec 2026, after midnight: Dec 3 0DTE came back UNAVAILABLE and the plan and the paste lost every C / P / Ab
    # until the live stream), so the next expiry stands in, labelled with its own date; `skipped` names the one left out
    skipped = []
    for exp0 in res.basket[:3]:
        sub = eng.compute(snap, dataclasses.replace(cfg, expirations=[exp0]), asof=res.asof, move_to=move_to)
        if sub.status != "UNAVAILABLE" and sub.by_strike:
            break
        skipped.append(exp0)
    else:
        exp0, skipped = res.basket[0], []
        sub = eng.compute(snap, dataclasses.replace(cfg, expirations=[exp0]), asof=res.asof, move_to=move_to)
    label = "0DTE" if exp0 == today else f"next {exp0[5:]}"
    s = summarize(sub, LevelConfig(top_n=0))
    # the chart's tags: this expiry's strongest levels close to price (C1-C7, P1-P7, Ab1-Ab3), two ways:
    #   ranked      index + ETF options together, on the index strike grid (neighbours folded together)
    #   ranked_etf  the ETF's options alone at its own strikes (QQQ $1 = ~41 NQ points), drawn only in the
    #               chart's "ETF only" mode; etf_share says which chain holds more of this expiry's gamma
    etf: dict = {}
    for r in sub.rows:
        if r.contract.group_strike is not None:                     # converted ETF leg: exact strike x ratio
            b = etf.setdefault(round(r.contract.strike, 2), {"net": 0.0, "abs": 0.0})
            b["net"] += r.exposure
            b["abs"] += abs(r.exposure)
    total = sum(v["abs"] for v in sub.by_strike.values()) if sub.by_strike else 0.0
    ok = bool(sub.by_strike and sub.spot)
    return {"expiration": exp0, "label": label, "status": sub.status,
            "zero_gamma": s["zero_gamma"], "call_wall": s["call_wall"], "put_wall": s["put_wall"],
            "net": s["net"], "regime": s["regime"],
            "ranked": ranked_levels(sub.by_strike, sub.spot, RANK0_WINDOW, RANK0_N) if ok else None,
            "ranked_etf": ranked_levels(etf, sub.spot, RANK0_WINDOW, RANK0_N, banded=False) if ok and etf else None,
            "etf_share": sum(v["abs"] for v in etf.values()) / total if total else 0.0, "skipped": skipped}


def _argmax_by_strike(contracts, typ: OptionType, attr: str) -> Optional[dict]:
    tot: dict[float, float] = defaultdict(float)
    for c in contracts:
        v = getattr(c, attr)
        if c.option_type == typ and v is not None and v > 0:
            tot[c.level_strike] += v
    if not tot:
        return None
    k = max(tot, key=lambda x: (tot[x], -x))
    return {"price": k, "value": tot[k], "metric": f"max {typ.name.lower()} {attr.replace('_', ' ')}"}


def volume_and_oi_walls(snap: ChainSnapshot, basket: list[str], window_pct: float = 0.05) -> dict:
    """Searched within +/-window_pct of the reference price: far-OTM hedges are real but not intraday levels."""
    s = snap.spot or 0.0
    cs = [c for c in _basket_contracts(snap, basket) if s and abs(c.strike / s - 1.0) <= window_pct]
    calls = [c for c in cs if c.strike >= s]     # same side rule as the GEX walls: calls at/above price,
    puts = [c for c in cs if c.strike <= s]      # puts at/below
    return {"vol_call": _argmax_by_strike(calls, OptionType.CALL, "volume"),
            "vol_put": _argmax_by_strike(puts, OptionType.PUT, "volume"),
            "oi_call": _argmax_by_strike(calls, OptionType.CALL, "open_interest"),
            "oi_put": _argmax_by_strike(puts, OptionType.PUT, "open_interest")}


_MAX_PAIN: dict = {}


def max_pain(contracts: list[OptionContract]) -> Optional[float]:
    """Strike minimising total intrinsic payout to holders (ties -> lower strike)."""
    calls = [(c.strike, c.open_interest) for c in contracts if c.option_type == OptionType.CALL and c.open_interest]
    puts = [(c.strike, c.open_interest) for c in contracts if c.option_type == OptionType.PUT and c.open_interest]
    # candidate settlement prices: the listed (level) strikes; payouts use each contract's exact strike
    strikes = sorted({c.level_strike for c in contracts if c.open_interest})
    if not strikes:
        return None
    # It depends on strikes and open interest only, and OI is end-of-day: the same answer all session. Kept by its
    # exact inputs (55 expirations x strikes x contracts was ~75% of the extras on every refresh; perf_profile).
    key = (tuple(calls), tuple(puts), tuple(strikes))
    if key in _MAX_PAIN:
        return _MAX_PAIN[key]
    best, best_pay = None, math.inf
    for s in strikes:
        pay = sum(oi * max(0.0, s - k) for k, oi in calls) + sum(oi * max(0.0, k - s) for k, oi in puts)
        if pay < best_pay - 1e-9:
            best, best_pay = s, pay
    if len(_MAX_PAIN) > 1000:                       # a new day's OI: the old entries are never asked for again
        _MAX_PAIN.clear()
    _MAX_PAIN[key] = best
    return best


def max_pain_by_expiry(snap: ChainSnapshot, basket: list[str]) -> list[dict]:
    by: dict[str, list] = defaultdict(list)
    for c in _basket_contracts(snap, basket):
        by[c.expiration.date().isoformat()].append(c)
    out = []
    for e in sorted(by):
        mp = max_pain(by[e])
        if mp is not None:
            out.append({"expiration": e, "price": mp, "oi": sum(c.open_interest or 0 for c in by[e])})
    return out


def atm_iv(contracts: list[OptionContract], expiry: str, spot: float) -> Optional[float]:
    cs = [c for c in contracts if c.expiration.date().isoformat() == expiry and c.iv]
    own = [c for c in cs if c.group_strike is None]     # the index's own options; converted ETF ones only as fallback
    cs = own or cs
    if not cs:
        return None
    # nearest strike quoted on both sides: a lone call or put IV is skewed whenever the vendor prices
    # off spot instead of the forward (seen on NDX: 20.9% call vs 17.2% put at the same strike)
    both = {c.strike for c in cs if c.option_type == OptionType.CALL} & {c.strike for c in cs if c.option_type == OptionType.PUT}
    k = min(both or {c.strike for c in cs}, key=lambda x: abs(x - spot))
    ivs = [c.iv for c in cs if c.strike == k]
    return sum(ivs) / len(ivs)


def session_date(asof: datetime) -> date:
    """The trading session the bands are for: today during/before RTH, else the next trading day."""
    t = asof.astimezone(marketcal.NY)
    d = t.date()
    if marketcal.is_trading_day(d) and t.time() < marketcal.rth_close(d):
        return d
    d += timedelta(days=1)
    while not marketcal.is_trading_day(d):
        d += timedelta(days=1)
    return d


def _session_close_expiry(w: dict, d: date) -> Optional[datetime]:
    """The expiration settling at the close of session d (the latest one dated d)."""
    return max((e for e in w if e.astimezone(marketcal.NY).date() == d), default=None)


def _sessions(first: date, last: date) -> int:
    return sum(1 for i in range((last - first).days + 1) if marketcal.is_trading_day(first + timedelta(days=i)))


SESSIONS_A_YEAR = 252       # as in the VIX1D methodology (v2.0)


def quote_clock(contracts: list[OptionContract], e: datetime, t0: datetime, asof: datetime) -> datetime:
    """Where expiry e's implied variance is counted from: the time its IVs were solved at. A provider that stamps
    quotes off hours (Tradier: greeks_time, the quote's own time, later than the close only for Cboe GTH roots) gives
    the median stamp of that expiry's contracts; otherwise t0. 7 Dec 2026 overnight: SPXW quotes from the overnight
    session counted from Friday's close made a 175-197 point ES "daily" band, three calendar days of variance."""
    ts = sorted(c.greeks_time for c in contracts if c.expiration == e and c.iv and c.greeks_time is not None)
    if not ts:
        return t0
    return min(max(ts[len(ts) // 2], t0), asof)

def expected_moves(snap: ChainSnapshot, basket: list[str], asof: datetime, ivs_from: list[OptionContract]) -> Optional[dict]:
    if snap.spot is None or not basket:
        return None
    rth = marketcal.session_state(asof) == "RTH"
    anchor = snap.prev_close if (rth and snap.prev_close) else snap.spot
    anchor_kind = "previous close" if (rth and snap.prev_close) else "last close/price"
    # the centre in a few words for the page: outside RTH the index's last value is its close
    anchor_label = "prior close" if (rth and snap.prev_close) else "price" if rth else "last close"
    sd = session_date(asof)
    out = {"anchor": anchor, "anchor_kind": anchor_kind, "anchor_label": anchor_label, "session": sd.isoformat()}
    # implied total variance to each expiration: ATM IV^2 x calendar years remaining. Outside RTH the
    # free quotes (and their IVs) stay frozen at the close, so the clock starts at the quote time, not at
    # asof: otherwise the band would shrink all night on unchanged prices.
    t0 = asof
    if not rth and snap.spot_time and snap.spot_time < asof:
        t0 = max(snap.spot_time, marketcal.last_close(asof))
    b = set(basket)
    days = sorted({c.expiration.date().isoformat() for c in ivs_from if c.iv and c.expiration > asof
                   and c.expiration.date().isoformat() in b})
    w, iv_of = {}, {}
    for e in sorted({c.expiration for c in ivs_from if c.iv and c.expiration > asof and c.expiration.date().isoformat() in b}):
        iv = atm_iv([c for c in ivs_from if c.expiration == e], e.date().isoformat(), snap.spot)
        # the backup's IVs are not frozen quotes: they are its vol curve read at the time left from now, which rises
        # toward VIX1D while the clock here stands still (NQ 2026-11-21: 1,257 to 1,324 on unchanged prices). Read the
        # curve at this clock instead; nothing else uses it, and during RTH t0 = asof, so nothing changes then.
        if iv and snap.vol_points and t0 < asof:
            iv = curve_iv(snap.vol_points, (e - t0).total_seconds() / 86400)
        if iv:
            w[e], iv_of[e] = iv * iv * (e - quote_clock(ivs_from, e, t0, asof)).total_seconds() / eng.YEAR_SECONDS, iv
    if not w or not days:
        return None                     # no usable IV for the session's expirations: no band (not a centre alone)
    nxt = sd + timedelta(days=1)
    while not marketcal.is_trading_day(nxt):
        nxt += timedelta(days=1)
    e_today = _session_close_expiry(w, sd) if rth else None
    e_next = _session_close_expiry(w, nxt if rth else sd)
    dvar, used = None, None
    if rth:
        # one full session of forward variance, between the first two session closes with an expiration: today's and
        # the next session's in the usual case. Without one of them (no next-session expiration, or no IV for today's:
        # the previous session's smile leaves 0DTE out) the variance between the two is shared over the sessions after
        # the first. Dividing the variance from now by the sessions left counted today's remaining hours as a whole
        # session (verify-all golden case; NQ occ+lse 2 Dec 2026 9:30 AM ET: 306 points where a full session read ~380)
        closes = sorted({_session_close_expiry(w, e.astimezone(marketcal.NY).date()) for e in w})
        if len(closes) >= 2 and w[closes[1]] > w[closes[0]]:
            e1, e2 = closes[0], closes[1]
            n = max(_sessions(e1.astimezone(marketcal.NY).date() + timedelta(days=1), e2.astimezone(marketcal.NY).date()), 1)
            dvar, used = (w[e2] - w[e1]) / n, e2
            method = "forward variance between session expirations" + (f", per session over {n} sessions" if n > 1 else "")
    elif e_next:
        dvar, used, method = w[e_next], e_next, "variance to the next session's expiration"
    if dvar is None:
        used = min(w)
        n = _sessions(sd, used.astimezone(marketcal.NY).date())
        dvar, method = w[used] / max(n, 1), f"average per session over {max(n, 1)} sessions"
    day_iv = iv_of[used]
    one = None if rth else next((v for d, v in snap.vol_points or () if d == 1.0 and v), None)
    if one:
        # the OCC backup with the market closed: one trading session at VIX1D, whatever the calendar gap. Study
        # weekend_move v1 (definition 9d53ae9b, PR 76): over 230 weekends calendar days were too wide, and over 882
        # ordinary nights too narrow; one session scored better on both indexes. The VIX1D methodology counts 252 sessions a year.
        dvar, day_iv, method = one * one / SESSIONS_A_YEAR, one, "one session at VIX1D (backup, market closed)"
    out.update(daily_points=snap.spot * math.sqrt(dvar), daily_iv=day_iv,
               daily_iv_expiry=used.date().isoformat(), daily_method=method,
               variance_from=quote_clock(ivs_from, used, t0, asof).isoformat())
    # where price sits in the prior-close band, in band widths (decision 001, C1). Only while the band is centred on
    # the prior close (RTH); elsewhere it is centred on price and the figure would always be 0. NQ 2026-11-23 17:39 UTC:
    # +1.99 after a +7% day, which the page did not say. Unitless, so the futures mapping leaves it unchanged.
    if rth and snap.prev_close and out["daily_points"] > 0:
        out["spot_sigma"] = (snap.spot - anchor) / out["daily_points"]
    friday = sd + timedelta(days=(4 - sd.weekday()) % 7)
    weekly = [e for e in w if sd <= e.astimezone(marketcal.NY).date() <= friday]
    if weekly:
        we = max(weekly)
        if rth and e_today:
            wvar = dvar + max(0.0, w[we] - w[e_today])      # today's full session + the rest of the week
        else:
            wvar = max(w[we], dvar)                         # never less than the day inside it
        out.update(weekly_points=snap.spot * math.sqrt(wvar), weekly_iv=iv_of[we],
                   weekly_expiry=we.date().isoformat(), weekly_days=_sessions(sd, we.astimezone(marketcal.NY).date()))
    # monthly: through the next standard monthly expiration (third Friday, holiday-adjusted), same construction
    nm = marketcal.quarterly_expiry(sd.year, sd.month)
    if nm < sd:
        y, m = (sd.year + 1, 1) if sd.month == 12 else (sd.year, sd.month + 1)
        nm = marketcal.quarterly_expiry(y, m)
    monthly = [e for e in w if e.astimezone(marketcal.NY).date() == nm]
    if monthly:
        me = max(monthly)                                   # the PM-settled one when AM and PM both list
        mvar = dvar + max(0.0, w[me] - w[e_today]) if rth and e_today else max(w[me], dvar)
        out.update(monthly_points=snap.spot * math.sqrt(mvar), monthly_iv=iv_of[me],
                   monthly_expiry=me.date().isoformat(), monthly_days=_sessions(sd, nm))
    return out


def profile_bins(res: eng.GexResult, window_pct: float = 0.025, target_bins: int = 40) -> Optional[dict]:
    """Net exposure in equal-width bins around the reference price, scaled to ints -99..99."""
    s = res.spot
    if not res.by_strike or not s or not math.isfinite(s):
        return None
    span = 2 * window_pct * s
    width = min(NICE_WIDTHS, key=lambda w: abs(span / w - target_bins))
    lo = math.floor((s * (1 - window_pct)) / width) * width
    n = int(math.ceil(span / width)) + 1
    vals = [0.0] * n
    for k, v in res.by_strike.items():
        i = int(round((k - lo) / width))
        if 0 <= i < n:
            vals[i] += v["net"]
    m = max((abs(v) for v in vals), default=0.0)
    if m <= 0:
        return None
    return {"base": lo, "width": width, "values": [int(round(99 * v / m)) for v in vals], "max_abs": m}


def greek_exposures(snap: ChainSnapshot, res: eng.GexResult) -> Optional[dict]:
    """Dealer vanna and charm exposure under the same positioning signs as GEX.

    vanna_usd_per_vol_pt = sum s*OI*M*vanna*S*0.01  -> change in dealer dollar delta if implied vol rises 1 point
    charm_usd_per_day    = sum s*OI*M*charm*S/365   -> change in dealer dollar delta per calendar day of decay
    Dealers stay hedged by trading the OPPOSITE of their delta change, so the implied hedge flow is the
    negative of each number (charm_flow_usd_per_day).  Only contracts with an IV contribute; coverage says how much.
    """
    s = res.spot
    rows = [r for r in res.rows if r.iv]
    if not rows or not s:
        return None
    vex = cex = 0.0
    for r in rows:
        c = r.contract
        q = eng.contract_q(c, snap)
        w = r.sign * c.open_interest * c.multiplier * s
        vex += w * pricing.bsm_vanna(s, c.strike, r.t_years, snap.rate, q, r.iv) * 0.01
        cex += w * pricing.bsm_charm(s, c.strike, r.t_years, snap.rate, q, r.iv, c.option_type == OptionType.CALL) / 365.0
    gross = sum(abs(r.exposure) for r in res.rows)
    return {"vanna_usd_per_vol_pt": vex, "charm_usd_per_day": cex, "charm_flow_usd_per_day": -cex,
            "coverage": sum(abs(r.exposure) for r in rows) / gross if gross else 0.0}


def flow_ratios(snap: ChainSnapshot, basket: list[str]) -> dict:
    """Put/call open interest and volume over the basket, plus 0DTE's share of today's volume."""
    cs = _basket_contracts(snap, basket)
    tot = {(t, a): sum((getattr(c, a) or 0.0) for c in cs if c.option_type == t)
           for t in (OptionType.CALL, OptionType.PUT) for a in ("open_interest", "volume")}
    c_oi, p_oi = tot[(OptionType.CALL, "open_interest")], tot[(OptionType.PUT, "open_interest")]
    c_v, p_v = tot[(OptionType.CALL, "volume")], tot[(OptionType.PUT, "volume")]
    first = basket[0] if basket else None
    vol0 = sum((c.volume or 0.0) for c in cs if first and c.expiration.date().isoformat() == first)
    return {"call_oi": c_oi, "put_oi": p_oi, "pc_oi": p_oi / c_oi if c_oi else None,
            "call_volume": c_v, "put_volume": p_v, "pc_volume": p_v / c_v if c_v else None,
            "nearest_volume_share": vol0 / (c_v + p_v) if (c_v + p_v) else None}


def compute_extras(snap: ChainSnapshot, cfg: eng.EngineConfig, res: eng.GexResult) -> dict:
    if res.status == "UNAVAILABLE":
        return {}
    # only contracts still alive: on a monthly expiry day the AM-settled series settle at 09:30, and matching the
    # basket by DATE kept them in max pain, the OI / volume walls and the ratios until 16:00 (stress test B1)
    snap = dataclasses.replace(snap, contracts=[c for c in snap.contracts if c.expiration > res.asof])
    quoted = snap.spot if res.forward else None
    if res.forward:
        # the forward path's reference and the ETF options on its basis (gexsys/engine.py, docs/METHODOLOGY.md 4a), so
        # the walls, bands and max pain below share the levels' price; the first-expiry tags then rebase by exactly 1
        snap = dataclasses.replace(snap, spot=res.spot, contracts=rebase_etf(snap.contracts, res.forward.get("etf_rebase", 1.0)))
    basket_cs = _basket_contracts(snap, res.basket)
    # outside the cash session the bands stay centred on the index's last close, as expected_moves labels them, not
    # on the forward path's reference
    em_snap = snap if quoted is None or marketcal.session_state(res.asof) == "RTH" else dataclasses.replace(snap, spot=quoted)
    # IVs for the bands: the engine's own (vendor IV or solved), so contracts with solved IV count too
    with_iv = [r.contract if r.contract.iv else dataclasses.replace(r.contract, iv=r.iv) for r in res.rows if r.iv]
    # overnight on the futures' price (engine move_to): the first-expiry tags are computed the same way, from the
    # close's reference with the same move, never from the moved price as if the options' quotes were there
    held = (res.forward or {}).get("held_reference")
    move = {"price": res.spot, "time": datetime.fromisoformat(res.forward["moved_at"]),
            "label": res.forward["reference_source"], "futures": res.forward.get("moved_futures"),
            "basis": res.forward.get("moved_basis")} if held is not None else None
    return {
        "nearest": nearest_expiry_levels(dataclasses.replace(snap, spot=held) if move else snap, cfg, res, move),
        **volume_and_oi_walls(snap, res.basket),
        "max_pain": max_pain_by_expiry(snap, res.basket),
        "expected_move": expected_moves(em_snap, res.basket, res.asof, with_iv or basket_cs),
        "profile": profile_bins(res),
        "ratios": flow_ratios(snap, res.basket),
        "greeks": greek_exposures(snap, res),
    }
