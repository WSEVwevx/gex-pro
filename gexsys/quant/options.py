"""The Quant tab's Options panel (studies/quant/v7.json "options"): the at-the-money smile, Greeks, a one-day Taylor P&L
and the put-call parity gap, from one saved Tradier chain (quotes and Tradier's Greeks) with LSE's trade IVs beside it.
Plain Python, no I/O. Local only (Tradier and LSE stay on this PC). Hypothetical: no position is ever taken.

  expiry     the nearest PM-settled expiry (SPXW / NDXP) at least 1 calendar day after the quotes' time
  quotes     t = the newest bid/ask time (Tradier bid_date / ask_date) of the near-ATM rows that carry a size; when none
             does (Tradier's end-of-day rows: SPXW stamped 22:00 UTC with size 0, verifier 12 Dec), the newest stamp
             capped at the option close (the cash close + 15 minutes), labelled "end of day"; T = (E - t) in calendar
             years (365 days)
  strikes    the STRIKES strikes nearest F with a two-sided call AND put quote (bid > 0, ask > bid)
  forward    the engine's own parity fit (gexsys/parity.fit_chain, docs/METHODOLOGY.md 4a) over every saved expiry of
             that pass, quotes passing V5: the long expiries set the rate, a short one takes DF = e^(-rT) and F = the
             weighted median of K + (C_mid - P_mid) / DF over strikes within 2% of F
  parity     a strike's gap = (C_mid - P_mid) - DF (F - K); inside when |gap| <= half the call's spread plus half the
             put's (the bid/ask bound)
  smile      per strike, the out-of-the-money side (call when K >= F, else put): our Black-76 IV from its mid (F, DF);
             Tradier's mid_iv beside it; LSE's IV of that contract's newest trade at or before t (and its age)
  ATM        K* = the strike nearest F; sigma = the mean of the call's and the put's own IVs at K*; the straddle (one
             call + one put at K*), per contract (x100), Black-76 on (F, DF): delta and gamma against the forward
             (the index's quote can be stale out of hours; F is what the options price), theta = V(T - 1 day) - V(T)
             with F and DF held, vega = [V(sigma + 0.5 pt) - V(sigma - 0.5 pt)] per vol point; Tradier's Greeks
             beside (theirs are against their own spot, per share: x100 here)
  Taylor     one calendar day, the forward +/- 1 sigma: dF = F sigma sqrt(1/365); Taylor = delta dF + gamma dF^2 / 2
             + theta; exact = V(F + dF, T - 1 day) - V(F, T); both in dollars per straddle. Their gap is the Taylor
             error (gamma itself grows as expiry nears; the expansion holds it at today's value)
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Optional, Sequence

from gexsys import marketcal, parity, pricing

STRIKES = 11
DAY = 1 / 365
MULT = 100.0
PM_ROOTS = {"SPX": "SPXW", "NDX": "NDXP"}
SPOT_TOL = 0.003     # Tradier's index quote this far from the parity forward is flagged (likely stale: on 12 Dec
                     # its NDX last was 26,484.91 against a forward of 26,343 and NQ at 26,329)


def ms_time(x) -> Optional[datetime]:
    try:
        return datetime.fromtimestamp(float(x) / 1000, timezone.utc) if x else None
    except (TypeError, ValueError, OverflowError):
        return None


def two_sided(o: dict) -> bool:
    b, a = o.get("bid"), o.get("ask")
    return b is not None and a is not None and b > 0 and a > b


def pick_expiry(expirations: Sequence[str], root: str, t: datetime) -> Optional[str]:
    """The nearest expiry whose settlement is at least 1 calendar day after t."""
    for e in sorted(expirations):
        d = datetime.fromisoformat(e).date()
        if marketcal.option_expiry_time(d, root) >= t + timedelta(days=1):
            return e
    return None


def forwards(chains: dict, root: str, t0: datetime, spot: float, rate: float) -> dict:
    """{expiry date: parity.Fit} for `root`, as the engine fits them (gexsys/engine.forward_terms)."""
    legs = {}
    for e, rows in chains.items():
        E = marketcal.option_expiry_time(datetime.fromisoformat(e).date(), root)
        t = (E - t0).total_seconds() / (365 * 86400)
        if t <= 0:
            continue
        by = {}
        for o in rows:
            if (o.get("root_symbol") or "").upper() == root and parity.quote_check(root, o.get("bid"), o.get("ask")) is None:
                by.setdefault(float(o["strike"]), {})[o.get("option_type")] = o
        lg = [parity.Leg(k, (d["call"]["bid"] + d["call"]["ask"]) / 2, (d["put"]["bid"] + d["put"]["ask"]) / 2,
                         d["call"]["ask"] - d["call"]["bid"], d["put"]["ask"] - d["put"]["bid"])
              for k, d in by.items() if "call" in d and "put" in d]
        if lg:
            legs[(root, e)] = (t, lg)
    return {k[1]: f for k, f in parity.fit_chain(legs, spot, rate).items()} if legs else {}


def straddle(f: float, k: float, t: float, df: float, vol: float) -> float:
    return parity.black_price(f, k, t, df, vol, True) + parity.black_price(f, k, t, df, vol, False)


def panel(chains: dict, expiry: str, spot: float, spot_at: Optional[str], underlying: str, rate: float,
          lse: Optional[dict] = None, fetched_at: Optional[datetime] = None) -> dict:
    """chains: {expiry date: Tradier rows (as Tradier sends them, greeks included)} of one pass; expiry: the one shown;
    rate: the fallback rate of the parity fit (the app's, gexsys/providers/common.risk_free_rate); lse: {symbol: tick};
    fetched_at: when the pass was saved (outside cash hours the quote time is capped as the levels cap it)."""
    from gexsys.providers.tradier import quote_clock
    root = PM_ROOTS.get(underlying, underlying)
    if not spot:
        return {"status": "unavailable", "why": f"no {underlying} quote saved with the chain"}
    rows = [o for o in chains.get(expiry) or [] if (o.get("root_symbol") or "").upper() == root]
    if not rows:
        return {"status": "unavailable", "why": f"no {root} rows in the chain"}
    by = {}
    for o in rows:
        by.setdefault(float(o["strike"]), {})[o.get("option_type")] = o
    both = [k for k, v in by.items() if two_sided(v.get("call") or {}) and two_sided(v.get("put") or {})]
    near = [k for k in both if abs(k / spot - 1) <= parity.NEAR] or both      # a quote 2%+ off: every strike
    stamps = [(ms_time(by[k][s].get(f)), (by[k][s].get("bidsize") or 0) > 0 or (by[k][s].get("asksize") or 0) > 0)
              for k in near for s in ("call", "put") for f in ("bid_date", "ask_date")]
    sized = [x for x, z in stamps if x and z]
    if sized:
        t0, quote_kind = max(sized), "quoted"                # the quotes' time: the newest sized bid/ask near the money
    else:
        bare = [x for x, _ in stamps if x]
        if not bare:
            return {"status": "unavailable", "why": "no two-sided quotes with a time within 2% of the index"}
        # Tradier's end-of-day rows (SPXW: 22:00 UTC, size 0, no exchange) are the close's quotes: at most 4:15 pm ET
        day = max(bare).astimezone(marketcal.NY).date()
        cap = (marketcal.rth_close_dt(day) + timedelta(minutes=15)).astimezone(timezone.utc)
        t0, quote_kind = min(max(bare), cap), "end of day"
    if fetched_at and marketcal.session_state(fetched_at) != "RTH":
        # outside cash hours Tradier restamps the last session's quotes (Mon 7 Dec 2026: Friday's NDXP quotes stamped
        # 3:00 am ET); a root that does not trade overnight is capped at its close + 15 minutes, as the levels do
        capped = quote_clock(root, t0, marketcal.last_close(fetched_at), fetched_at).astimezone(timezone.utc)
        if capped < t0:
            quote_kind = "end of day"
        t0 = capped
    exp = datetime.fromisoformat(expiry).date()
    E = marketcal.option_expiry_time(exp, root)
    T = (E - t0).total_seconds() / (365 * 86400)
    if T <= DAY:
        return {"status": "unavailable", "why": "the expiry is less than a day after the quotes"}
    fit = forwards(chains, root, t0, spot, rate).get(expiry)
    if fit is None or fit.forward is None or not fit.ok:
        return {"status": "unavailable", "why": "the parity forward did not fit: " + (fit.why if fit else "no fit")}
    F, df = fit.forward, fit.df
    full = sorted(sorted(both, key=lambda k: abs(k - F))[:STRIKES])          # the strikes nearest the forward
    if len(full) < 5:
        return {"status": "unavailable", "why": f"{len(full)} strikes with two-sided call and put quotes; 5 needed"}
    mid = lambda o: (o["bid"] + o["ask"]) / 2
    y = [mid(by[k]["call"]) - mid(by[k]["put"]) for k in full]
    out_rows, inside = [], 0
    for k, yk in zip(full, y):
        c, p = by[k]["call"], by[k]["put"]
        gap = yk - (df * F - df * k)
        bound = (c["ask"] - c["bid"]) / 2 + (p["ask"] - p["bid"]) / 2
        inside += abs(gap) <= bound
        side = c if k >= F else p
        iv, why = parity.implied_vol(mid(side), F, k, T, df, side is c)
        g = side.get("greeks") or {}
        tick = (lse or {}).get(side.get("symbol"))
        lt = None
        if tick and tick.get("ts"):
            try:
                lt = datetime.fromisoformat(str(tick["ts"]).replace("Z", "+00:00"))
            except ValueError:
                lt = None
        ok_lse = bool(tick and tick.get("iv") and lt and lt <= t0)
        out_rows.append({"strike": k, "side": "call" if side is c else "put", "symbol": side.get("symbol"),
                         "bid": side["bid"], "ask": side["ask"], "mid": mid(side), "iv": iv, "iv_why": None if iv else why,
                         "iv_tradier": g.get("mid_iv"), "iv_lse": tick.get("iv") if ok_lse else None,
                         "lse_price": tick.get("price") if ok_lse else None, "lse_at": lt.isoformat() if ok_lse else None,
                         "lse_age_s": (t0 - lt).total_seconds() if ok_lse else None,
                         "parity_gap": gap, "parity_bound": bound, "inside": abs(gap) <= bound})
    ks = min(full, key=lambda k: abs(k - F))
    c, p = by[ks]["call"], by[ks]["put"]
    ivc, _ = parity.implied_vol(mid(c), F, ks, T, df, True)
    ivp, _ = parity.implied_vol(mid(p), F, ks, T, df, False)
    if not ivc or not ivp:
        return {"status": "unavailable", "why": "the at-the-money IV would not solve"}
    vol = (ivc + ivp) / 2
    d1 = parity._d1(F, ks, T, vol)
    delta_f = df * (pricing.norm_cdf(d1) - pricing.norm_cdf(-d1))
    gamma_f = 2 * df * pricing.norm_pdf(d1) / (F * vol * math.sqrt(T))
    v0 = straddle(F, ks, T, df, vol)
    theta = straddle(F, ks, T - DAY, df, vol) - v0
    vega = (straddle(F, ks, T, df, vol + 0.005) - straddle(F, ks, T, df, vol - 0.005)) / 1.0     # per vol point
    dF = F * vol * math.sqrt(DAY)
    taylor = {}
    for sgn_, name in ((1, "up"), (-1, "down")):
        ds = sgn_ * dF
        approx = delta_f * ds + 0.5 * gamma_f * ds * ds + theta
        exact = straddle(F + ds, ks, T - DAY, df, vol) - v0
        taylor[name] = {"dF": ds, "taylor": approx * MULT, "exact": exact * MULT, "error": (approx - exact) * MULT}
    tg = {s: (by[ks][s].get("greeks") or {}) for s in ("call", "put")}
    return {"status": "ok", "underlying": underlying, "root": root, "expiry": exp.isoformat(), "settles": E.isoformat(),
            "quotes_at": t0.isoformat(), "quote_kind": quote_kind, "t_years": T, "spot": spot, "spot_at": spot_at, "spot_gap": spot / F - 1,
            "spot_stale": abs(spot / F - 1) > SPOT_TOL, "forward": F, "df": df,
            "rate": fit.rate, "forward_method": fit.method, "forward_n": fit.n, "rows": out_rows,
            "parity": {"n": len(full), "inside": inside,
                       "median_abs_gap": sorted(abs(r["parity_gap"]) for r in out_rows)[len(out_rows) // 2]},
            "atm": {"strike": ks, "iv": vol, "iv_call": ivc, "iv_put": ivp, "price": v0 * MULT,
                    "delta": delta_f * MULT, "gamma": gamma_f * MULT, "theta": theta * MULT, "vega": vega * MULT,
                    "tradier": {"delta": ((tg["call"].get("delta") or 0) + (tg["put"].get("delta") or 0)) * MULT,
                                "gamma": ((tg["call"].get("gamma") or 0) + (tg["put"].get("gamma") or 0)) * MULT,
                                "theta": ((tg["call"].get("theta") or 0) + (tg["put"].get("theta") or 0)) * MULT,
                                "vega": ((tg["call"].get("vega") or 0) + (tg["put"].get("vega") or 0)) * MULT,
                                "mid_iv": [tg["call"].get("mid_iv"), tg["put"].get("mid_iv")],
                                "updated_at": tg["call"].get("updated_at")} if tg["call"] and tg["put"] else None},
            "taylor": {"one_sigma_points": dF, **taylor},
            "lse": {"matched": sum(r["iv_lse"] is not None for r in out_rows), "of": len(out_rows)},
            "hypothetical": True}


# ------------------------------------------------------------------ inputs from disk (the raw store, the stream minutes)
PASS = timedelta(minutes=15)          # chain files this close to the newest one belong to its pass


def _rows(body: bytes) -> list:
    import json
    o = (json.loads(body).get("options") or {}).get("option") or []
    return o if isinstance(o, list) else [o]


def newest_chain(raw_root, underlying: str) -> Optional[dict]:
    """The newest saved /markets/options/chains pass for `underlying` (every expiry saved within PASS of the newest
    chain file, the newest file per expiry) and the /markets/quotes response saved nearest it within PASS, with the
    expiry pick_expiry chooses; an older pass when the newest offers no expiry. The raw store files a response under
    its ET day, so a pass that crosses midnight ET spans two folders: they are read as one sequence (verifier, 12 Dec
    2026). Reads only what the app already saved: no call."""
    import json
    from pathlib import Path
    from gexsys.providers import tradier, tradier_raw
    root = PM_ROOTS.get(underlying, underlying)
    folders = sorted((p for p in (Path(raw_root) / underlying).glob("2*") if p.is_dir()), reverse=True)[:3]

    def finish(chains, quotes, newest):
        exp = pick_expiry(list(chains), root, newest) if chains else None
        if not exp:
            return None
        spot = spot_at = note = None
        near = [(abs((at - newest).total_seconds()), body) for at, body in quotes if abs(at - newest) <= PASS]
        if near:
            qs = (json.loads(min(near, key=lambda x: x[0])[1]).get("quotes") or {}).get("quote") or []
            for q in qs if isinstance(qs, list) else [qs]:
                if q.get("symbol") == underlying:
                    # the levels' rule: outside cash hours a derived index (NDX, no trade time) is the last close
                    spot, st, note = tradier.index_reference(underlying, tradier.quote_fields(q), newest)
                    spot_at = st.astimezone(timezone.utc).isoformat() if st else None     # none: shown as unknown
        return {"chains": {e: _rows(b) for e, b in chains.items()}, "spot": spot, "spot_at": spot_at, "spot_note": note,
                "fetched_at": newest.isoformat(), "expiration": exp, "folder": newest.astimezone(marketcal.NY).strftime("%Y%m%d")}

    chains, quotes, newest = {}, [], None
    for f in (f for d in folders for f in sorted(d.glob("*.gz"), reverse=True)):      # newest first, across days
        try:
            h, body = tradier_raw.read(f)
            if body is None and h.get("same_as"):
                body = tradier_raw.read(f.parent / h["same_as"])[1]
            at = datetime.fromisoformat(h["fetched_at"])
        except (OSError, ValueError, KeyError):
            continue
        if newest is not None and at < newest - PASS:          # the pass is complete
            got = finish(chains, quotes, newest)
            if got:
                return got
            chains, newest = {}, None                          # quotes stay: finish() takes the nearest
        if body is None or h.get("status") != 200:
            continue
        prm = h.get("params") or {}
        if h["path"] == "/markets/options/chains" and prm.get("symbol") == underlying:
            newest = newest or at
            chains.setdefault(prm.get("expiration"), body)
        elif h["path"] == "/markets/quotes" and underlying in str(prm.get("symbols", "")).split(","):
            quotes.append((at, body))
    return finish(chains, quotes, newest) if newest else None
