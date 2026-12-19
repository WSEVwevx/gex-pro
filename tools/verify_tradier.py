"""An independent recount of the live Tradier levels from the raw responses (notes/prompts/go.md, D).

    python tools/verify_tradier.py [--market NQ|ES|both] [--base <folder holding tradier_raw/ and snapshots/>]

For each market: the newest snapshot the app saved in the regular session ({M}-TRADIER, made by Tradier, not the
fallback), the raw responses of that pass (the /markets/quotes call within 5 s of the snapshot's as-of, and every chain
call after it and before the next quotes call), and a recount with this file's own code: European BSM, IVs solved from
each two-sided mid (refused when half a cent cannot pin them to 2 vol points), ORATS' mid_iv without a two-sided quote,
else the borrowed IV of docs/METHODOLOGY.md ("IV order"). Nothing from gexsys's engine, pricing or parity is imported:
only marketcal (expiry times, the session) and the raw-store reader.
A snapshot made on the forward path (it carries "forward": engine forward_math) is recounted by recount_forward:
put-call parity forwards and discounts per (root, expiry), ETF options on the reference's basis (docs/METHODOLOGY.md 4a).
Each chain is the pass's own call, else the newest earlier one, as the app prices its far tier from its last batch.

Tolerances, fixed before any run: reference price exact (0.01), walls exact, net within 0.5%, zero gamma within 0.05%
of price, one step of the 201-point grid (notes/prompts/verify-all.md, 13 Dec 2026; were 2% and 0.3%, about 79 NQ
points, from go.md section 3.4). Prints one line per check and "ALL MATCH" when every market matches; a market with no
saved session pass is a SKIP. Exit 1 on a mismatch.
"""
from __future__ import annotations

import argparse
import bisect
import email.utils
import ast
import hashlib
import json
import math
import os
import statistics
import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from gexsys import marketcal  # noqa: E402
from gexsys.providers import tradier_raw  # noqa: E402

MARKETS = {"NQ": ("NDX", {"NDX", "NDXP"}, "QQQ"), "ES": ("SPX", {"SPX", "SPXW"}, "SPY")}
Q_DEFAULT = {"SPX": 0.013, "NDX": 0.007, "SPY": 0.013, "QQQ": 0.006}
MAX_DTE, GRID_PCT, GRID_N = 45, 0.05, 201            # configs/free_{nq,es}.json
TOL_NET, TOL_ZG = 0.005, 0.0005
# This file recounts with the app's rules as they are now. A pass saved before the last change to those rules was made
# by older code and is never rewritten, so it is a SKIP, not a mismatch (--any-age recounts it anyway). Last change:
# 18 Dec 2026, the smile's own IV solved only from a two-sided quote (bid above zero, as this file and the provider's
# "two-sided" rule always had it): a 0.00 / 4.00 far call put 50-90% IVs into the engine's smile and moved the NQ
# 14 Dec 9:30:40 AM ET pass 1.09% off this recount; on the new code all 61 passes of 14 Dec match. The cut-off is
# that day's close plus an hour: only cash-session passes are recounted, and the app restarts on the new code before
# the next session (Mon 21 Dec), so every session pass after the cut-off is the new code's. Earlier: 7b81f80, 8 Dec 2026 (a refused quote takes its
# parity twin's IV; 6a9a562: a chain answered after its expiry is left out). Move it with each rule change.
RULES_SINCE = datetime(2026, 12, 18, 22, 0, 0, tzinfo=timezone.utc)
# The files whose code makes the Tradier levels. Their code (comments, docstrings and layout left out) is hashed into
# RULES_HASH, and tests/test_verify_tradier.py fails when it changes, so a rule change is never left unseen (verify-all
# 1.4, 13 Dec 2026). On a change: python tools/replay_recount.py (the newest saved session on the new code); if it still
# matches, set RULES_HASH to rules_hash(); if not, fix this file to the new rule and move RULES_SINCE too.
RULE_FILES = ("gexsys/engine.py", "gexsys/pricing.py", "gexsys/parity.py", "gexsys/normalize.py", "gexsys/levels.py",
              "gexsys/providers/tradier.py", "gexsys/providers/common.py")
RULES_HASH = "594d0bf38f41e091280014bbbdee6ad4cb5cad70280f0dbe3fd72186b228ab30"
YEAR = 365.0 * 86400.0


def rules_hash(root: Path = Path(__file__).resolve().parent.parent) -> str:
    """sha256 of RULE_FILES' code: each file's syntax tree without its docstrings (any bare string statement), so a
    comment, a docstring or the layout can change and the hash does not."""
    def text(n):
        return isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)
    h = hashlib.sha256()
    for name in RULE_FILES:
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            for field in ("body", "orelse", "finalbody"):
                body = getattr(node, field, None)
                if isinstance(body, list) and any(text(n) for n in body):
                    setattr(node, field, [n for n in body if not text(n)] or [ast.Pass()])
        h.update(name.encode() + b"\0" + ast.dump(tree).encode() + b"\0")
    return h.hexdigest()

SQ2PI = math.sqrt(2.0 * math.pi)


def rate() -> float:
    return float(os.environ.get("GEX_RISK_FREE_RATE", 0.04))


def div(source: str) -> float:
    return float(os.environ.get(f"GEX_DIV_YIELD_{source}", Q_DEFAULT[source]))


def ncdf(x: float) -> float:
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


def bsm(call: bool, s, k, t, r, q, v) -> float:
    sv = v * math.sqrt(t)
    d1 = (math.log(s / k) + (r - q + 0.5 * v * v) * t) / sv
    d2 = d1 - sv
    if call:
        return s * math.exp(-q * t) * ncdf(d1) - k * math.exp(-r * t) * ncdf(d2)
    return k * math.exp(-r * t) * ncdf(-d2) - s * math.exp(-q * t) * ncdf(-d1)


def gamma(s, k, t, r, q, v) -> float:
    sv = v * math.sqrt(t)
    d1 = (math.log(s / k) + (r - q + 0.5 * v * v) * t) / sv
    return math.exp(-q * t) * math.exp(-0.5 * d1 * d1) / (SQ2PI * s * sv)


def solve(call: bool, price, s, k, t, r, q, lo=1e-4, hi=5.0):
    """The BSM vol of a quoted mid, or None: outside [lo, hi], or half a cent moves it more than 2 vol points."""
    if not (bsm(call, s, k, t, r, q, lo) <= price <= bsm(call, s, k, t, r, q, hi)):
        return None
    a, b = math.log(lo), math.log(hi)
    for _ in range(200):
        m = 0.5 * (a + b)
        if bsm(call, s, k, t, r, q, math.exp(m)) < price:
            a = m
        else:
            b = m
        if b - a < 1e-12:
            break
    v = math.exp(0.5 * (a + b))
    vega = s * math.exp(-q * t) * math.exp(-0.5 * ((math.log(s / k) + (r - q + 0.5 * v * v) * t) / (v * math.sqrt(t))) ** 2) / SQ2PI * math.sqrt(t)
    return v if vega > 0 and 0.005 / vega <= 0.02 else None


def borrow(curves: dict, root: str, exp, k: float):
    """The borrowed IV (docs/METHODOLOGY.md "IV order"): curves {(root, expiry) and (None, expiry): [(strike, iv)]
    sorted}; the contract's own root and expiry if it has any IV, else the expiry over every root; the IV at the
    strike, else linear between the nearest below and above, else the end's. None without a curve."""
    pts = curves.get((root, exp)) or curves.get((None, exp))
    if not pts:
        return None
    ks = [p[0] for p in pts]
    j = bisect.bisect_left(ks, k)
    if j < len(ks) and ks[j] == k:
        return pts[j][1]
    if j == 0 or j == len(ks):
        return pts[0 if j == 0 else -1][1]
    (k0, v0), (k1, v1) = pts[j - 1], pts[j]
    return v0 + (v1 - v0) * (k - k0) / (k1 - k0)


def _num(x):
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def pass_files(folder: Path, asof: datetime):
    """(quotes file, {(symbol, expiration): chain file}) of the pass whose quotes call is within 5 s of asof. Only
    answers with HTTP 200 are data: a call of the pass with none (Tradier's gateway answered 504 on 7 Dec 2026) maps to
    None, and the recount then does what the app does (see failed_legs)."""
    heads = []
    for name in sorted(os.listdir(folder)):
        if name.endswith(".gz"):
            h, _ = tradier_raw.read(folder / name)
            heads.append((datetime.fromisoformat(h["fetched_at"]), h["path"], h.get("params") or {}, name,
                          h.get("status", 200) == 200))
    quotes = [x for x in heads if x[1].endswith("/markets/quotes") and x[4]]
    q0 = min(quotes, key=lambda x: abs((x[0] - asof).total_seconds()), default=None)
    if q0 is None or abs((q0[0] - asof).total_seconds()) > 5:
        return None, {}
    nxt = min((x[0] for x in quotes if x[0] > q0[0]), default=datetime.max.replace(tzinfo=timezone.utc))
    # each chain: the pass's own call, else the newest earlier one (the app refreshes expiries past its near tier
    # less often and prices them from its last batch: gexsys/providers/tradier.py FAR_S)
    chains, earlier = {}, {}
    for t, path, p, name, ok in heads:
        key = (p.get("symbol"), p.get("expiration"))
        if path.endswith("/options/chains") and q0[0] <= t < nxt:
            if ok or key not in chains:
                chains[key] = name if ok else None       # the pass's last good answer (a retry after a failed one)
        elif path.endswith("/options/chains") and t < q0[0] and ok:
            earlier[key] = name
    return q0[3], {**earlier, **chains}


def failed_legs(chains: dict, index: str, etf: str) -> bool:
    """What the app does when a chain call of the pass got no good answer: an index chain fails the whole pass (no
    levels, so nothing to recount: LookupError), an ETF chain leaves the whole ETF out ("QQQ options not used").
    Returns True when the ETF is left out."""
    failed = sorted(k for k, n in chains.items() if n is None)
    if any(k[0] == index for k in failed):
        raise LookupError(f"the pass's {index} chain call for {failed[0][1]} got no good answer: the app made no "
                          "levels from this pass")
    return any(k[0] == etf for k in failed)


def answered(folder: Path, name: str) -> datetime:
    """When the server answered a saved response: its Date header, else the time this PC saved it."""
    h, _ = tradier_raw.read(folder / name)
    try:
        return email.utils.parsedate_to_datetime(h["date"])
    except (KeyError, TypeError, ValueError):
        return datetime.fromisoformat(h["fetched_at"])


def body(folder: Path, name: str) -> bytes:
    h, b = tradier_raw.read(folder / name)
    return b if b is not None else tradier_raw.read(folder / h["same_as"])[1]


def recount(folder: Path, market: str, asof: datetime) -> dict:
    index, roots, etf = MARKETS[market]
    qf, chains = pass_files(folder, asof)
    if qf is None:
        raise LookupError(f"no saved quotes call within 5 s of {asof.isoformat()}")
    qs = {q["symbol"]: q for q in json.loads(body(folder, qf))["quotes"]["quote"]}
    s, e = float(qs[index]["last"]), float(qs[etf]["last"])
    ratio, r = s / e, rate()
    now, today = asof, asof.astimezone(marketcal.NY).date()
    rows = []                                             # [root, call, strike (index terms), oi, t, expiry, iv, q]
    no_etf = failed_legs(chains, index, etf)
    for (sym, exp_s), name in sorted(chains.items()):
        if name is None or (sym == etf and no_etf) or sym not in (index, etf) \
                or not 0 <= (date.fromisoformat(exp_s) - today).days <= MAX_DTE + 1:     # by time below
            continue
        # a chain answered at or after an expiry the pass still prices is not used (docs/METHODOLOGY.md 4a)
        late = answered(folder, name)
        opts = (json.loads(body(folder, name)).get("options") or {}).get("option") or []
        for o in [opts] if isinstance(opts, dict) else opts:
            root = (o.get("root_symbol") or sym).upper()
            if sym == index and root not in roots:
                continue
            exp = marketcal.option_expiry_time(date.fromisoformat(o["expiration_date"]), root)
            if exp <= now or exp <= late:
                continue
            # the basket by the time left, as gexsys/engine.py select_basket: at most MAX_DTE days from now to the
            # contract's own settlement time (18 Dec 2026, 3:59:30 PM ET: SPXW 1 Feb 2027 is 45 calendar days out but
            # 45 days and 30 s away; counted by date it added a long fit, moved the short rate 4.111% -> 4.159% and the
            # ES reference 0.03 pt, and flipped an expiring at-the-money call between solved and borrowed)
            if (exp - now).total_seconds() > (MAX_DTE + 1e-9) * 86400.0:
                continue
            t = max((exp - now).total_seconds() / YEAR, 60.0 / YEAR)
            call, k = o["option_type"] == "call", float(o["strike"])
            under, q = (s, div(index)) if sym == index else (e, div(etf))
            bid, ask, iv = _num(o.get("bid")), _num(o.get("ask")), None
            if bid and ask and bid > 0 and ask >= bid:
                iv = solve(call, 0.5 * (bid + ask), under, k, t, r, q)
            else:
                ven = _num((o.get("greeks") or {}).get("mid_iv"))
                iv = ven if ven and 0 < ven <= 5.0 else None
            oi = _num(o.get("open_interest")) or 0.0
            kx, oix = (k, oi) if sym == index else (k * ratio, oi / ratio)
            rows.append([root, call, kx, oix * float(o.get("contract_size") or 100), t, exp, iv, q])
    smile: dict = {}
    for root, _c, k, _oi, _t, exp, iv, _q in rows:
        if iv is not None:
            for key in ((root, exp), (None, exp)):
                smile.setdefault(key, {}).setdefault(k, []).append(iv)
    curves = {key: sorted((k, sum(v) / len(v)) for k, v in d.items()) for key, d in smile.items()}
    borrowed = 0
    for row in rows:
        if row[6] is None:
            row[6] = borrow(curves, row[0], row[5], row[2])
            borrowed += row[6] is not None and row[3] > 0
    use = [x for x in rows if x[6] is not None and x[3] > 0]

    def expo(x, p):
        return (1 if x[1] else -1) * x[3] * gamma(p, x[2], x[4], r, x[7], x[6]) * p * p * 0.01

    listed = sorted({x[2] for x in rows if x[0] in roots})
    def strike_of(k):
        j = bisect.bisect_left(listed, k)
        return min((listed[i] for i in (j - 1, j) if 0 <= i < len(listed)), key=lambda z: abs(z - k))
    calls, puts, net = {}, {}, 0.0
    for x in use:
        v = expo(x, s)
        net += v
        d = calls if x[1] else puts
        d[strike_of(x[2])] = d.get(strike_of(x[2]), 0.0) + v
    cw = max((k for k in calls if k >= s), key=lambda k: abs(calls[k]), default=None)
    pw = max((k for k in puts if k <= s), key=lambda k: abs(puts[k]), default=None)
    grid = [s * (1 - GRID_PCT) + i * 2 * GRID_PCT * s / (GRID_N - 1) for i in range(GRID_N)]
    prof = [sum(expo(x, p) for x in use) for p in grid]
    cross = [grid[i] if prof[i] == 0 else grid[i] + (grid[i + 1] - grid[i]) * -prof[i] / (prof[i + 1] - prof[i])
             for i in range(GRID_N - 1) if prof[i] == 0 or prof[i] * prof[i + 1] < 0]
    zg = min(cross, key=lambda z: abs(z - s)) if cross else None
    return {"ref": s, "net": net, "call_wall": cw, "put_wall": pw, "zero_gamma": zg, "borrowed": borrowed,
            "contracts": len(use), "quotes_file": qf}


def black(call: bool, f, k, t, df, v) -> float:
    sv = v * math.sqrt(t)
    d1 = (math.log(f / k) + 0.5 * sv * sv) / sv
    d2 = d1 - sv
    return df * (f * ncdf(d1) - k * ncdf(d2)) if call else df * (k * ncdf(-d2) - f * ncdf(-d1))


def solve_on(price_of, price, lo=1e-4, hi=5.0):
    """The vol at which price_of(vol) equals price, by bisection on [lo, hi], or None outside it."""
    if not (price_of(lo) <= price <= price_of(hi)):
        return None
    for _ in range(200):
        m = 0.5 * (lo + hi)
        lo, hi = (m, hi) if price_of(m) < price else (lo, m)
        if hi - lo < 1e-10:
            break
    return 0.5 * (lo + hi)


def tick(root: str, mid: float) -> float:
    return 0.01 if root in ("SPY", "QQQ") else 0.05 if mid < 3.0 else 0.10


def v5(root: str, bid, ask) -> bool:
    """A quote fit for the parity fit: two-sided, not crossed, and no wider than max(one tick, 25% of the mid)."""
    if bid is None or ask is None or not (bid > 0 and ask > bid):
        return False
    mid = 0.5 * (bid + ask)
    return ask - bid <= max(tick(root, mid), 0.25 * mid) + 1e-9


def wmedian(xs, ws):
    pairs, half, acc = sorted(zip(xs, ws)), 0.5 * sum(ws), 0.0
    for x, w in pairs:
        acc += w
        if acc >= half:
            return x


def forward_fits(legs: dict, tof: dict, s: float, r0: float) -> tuple[dict, float]:
    """{(root, expiry): (F, DF)} from put-call parity, and the short-expiry rate. Expiries 30 days or more out: weighted
    least squares of C - P = DF (F - K) over strikes within 2% of F (weights 1 / (spread_C^2 + spread_P^2), at
    least 5 strikes, DF in [0.80, 1.02]), kept when the implied rate is within 1.5 points of r0 (V7) and the residual
    RMS is at most half the median C - P spread (V6). The rate for the rest is the median of the kept ones (r0 without
    any); their F is the weighted median of K + (C - P) / DF, kept when it passes V6 too."""
    def pts(key, f):
        return [(k, d["C"][0] - d["P"][0], 1.0 / (d["C"][1] ** 2 + d["P"][1] ** 2))
                for k, d in legs[key].items() if "C" in d and "P" in d and abs(k - f) / f <= 0.02]

    def v6(key, f, df):
        """V6: the residual RMS of C - P about DF (F - K) at most half the median C - P spread (summed spreads)."""
        p = pts(key, f)
        if not p:
            return False
        res = math.sqrt(sum((legs[key][k]["C"][0] - legs[key][k]["P"][0] - df * (f - k)) ** 2 for k, *_ in p) / len(p))
        return res <= 0.5 * statistics.median(legs[key][k]["C"][1] + legs[key][k]["P"][1] for k, *_ in p) + 1e-12
    fits = {}
    for key in legs:
        if tof[key] * 365 < 30:
            continue
        f, df = s, None
        for _ in range(50):
            p = pts(key, f)
            if len(p) < 5:
                df = None
                break
            w = sum(x[2] for x in p)
            kx, yy = sum(x[2] * x[0] for x in p) / w, sum(x[2] * x[1] for x in p) / w
            b = sum(x[2] * (x[0] - kx) * (x[1] - yy) for x in p) / sum(x[2] * (x[0] - kx) ** 2 for x in p)
            df = -b
            if not 0.80 <= df <= 1.02:
                df = None
                break
            fn = (yy - b * kx) / df
            if abs(fn - f) < 1e-9:
                break
            f = fn
        if df is None or abs(-math.log(df) / tof[key] - r0) > 0.015:
            continue
        if v6(key, fn, df):
            fits[key] = (fn, df)
    rates = [-math.log(df) / tof[k] for k, (_, df) in fits.items()]
    # the median, not the mean: gexsys/parity.py rate_curve (on 7 Dec at 3:59:57 PM ET the mean of 4.22%, 4.03% and
    # 3.45% put the carried-back reference 0.09 NDX points off)
    rr = statistics.median(rates) if rates else r0
    for key in legs:
        if key in fits:
            continue
        df, f = math.exp(-rr * tof[key]), s
        for _ in range(50):
            p = pts(key, f)
            if len(p) < 5:
                f = None
                break
            fn = wmedian([k + y / df for k, y, _ in p], [w for *_, w in p])
            if fn == f:
                break
            f = fn
        # V6 on every fit, short ones too (gexsys/parity.py fit_expiry): a same-day SPXW fit that failed it left the app
        # on the next day's forward carried back while this recount took today's, 0.2-0.5 points apart (7 Dec, ES)
        if f is not None and v6(key, f, df):
            fits[key] = (f, df)
    return fits, rr


def recount_forward(folder: Path, market: str, asof: datetime) -> dict:
    """The forward path (engine forward_math, docs/METHODOLOGY.md 4a): each index (root, expiry) priced on its own
    parity forward and discount; the reference is today's forward (else the nearest, carried back); ETF options in
    index terms at ratio = reference / ETF price, with IVs solved at the ETF's own price; an index contract without
    a fit, and every ETF option, on the old BSM path at the reference. IV: the quote's (fitted expiries: V5 quotes
    only), on a fitted expiry else the other type's quote IV at the same strike, else the vendor's (mid_iv, else smv_vol, 0 < IV <= 5; not after a refused solve of a two-sided quote on
    the old path), else the nearest strike's of the same expiry date."""
    index, roots, etf = MARKETS[market]
    qf, chains = pass_files(folder, asof)
    if qf is None:
        raise LookupError(f"no saved quotes call within 5 s of {asof.isoformat()}")
    qs = {q["symbol"]: q for q in json.loads(body(folder, qf))["quotes"]["quote"]}
    s, e = float(qs[index]["last"]), float(qs[etf]["last"])
    r, today = rate(), asof.astimezone(marketcal.NY).date()
    rows = []
    no_etf = failed_legs(chains, index, etf)
    for (sym, exp_s), name in sorted(chains.items()):
        if name is None or (sym == etf and no_etf) or sym not in (index, etf) \
                or not 0 <= (date.fromisoformat(exp_s) - today).days <= MAX_DTE + 1:     # by time below
            continue
        # a chain answered at or after an expiry the pass still prices is not used (docs/METHODOLOGY.md 4a)
        late = answered(folder, name)
        opts = (json.loads(body(folder, name)).get("options") or {}).get("option") or []
        for o in [opts] if isinstance(opts, dict) else opts:
            root = (o.get("root_symbol") or sym).upper()
            if (sym == index and root not in roots) or (sym == etf and root != etf):
                continue
            ed = date.fromisoformat(o["expiration_date"])
            exp = marketcal.option_expiry_time(ed, root)
            if exp <= asof or exp <= late:
                continue
            # the basket by the time left, as gexsys/engine.py select_basket: at most MAX_DTE days from now to the
            # contract's own settlement time (18 Dec 2026, 3:59:30 PM ET: SPXW 1 Feb 2027 is 45 calendar days out but
            # 45 days and 30 s away; counted by date it added a long fit, moved the short rate 4.111% -> 4.159% and the
            # ES reference 0.03 pt, and flipped an expiring at-the-money call between solved and borrowed)
            if (exp - asof).total_seconds() > (MAX_DTE + 1e-9) * 86400.0:
                continue
            g = o.get("greeks") or {}
            ven = _num(g.get("mid_iv")) or _num(g.get("smv_vol"))
            rows.append({"sym": sym, "root": root, "call": o["option_type"] == "call", "k0": float(o["strike"]),
                         "ed": ed, "exp": exp, "t": max((exp - asof).total_seconds() / YEAR, 60.0 / YEAR),
                         "bid": _num(o.get("bid")), "ask": _num(o.get("ask")),
                         "ven": ven if ven and 0 < ven <= 5.0 else None, "oi": _num(o.get("open_interest")) or 0.0,
                         "m": float(o.get("contract_size") or 100)})
    legs, tof = {}, {}
    for x in rows:
        tof[(x["root"], x["exp"])] = x["t"]
        if x["sym"] == index and v5(x["root"], x["bid"], x["ask"]):
            legs.setdefault((x["root"], x["exp"]), {}).setdefault(x["k0"], {})["C" if x["call"] else "P"] = (
                0.5 * (x["bid"] + x["ask"]), x["ask"] - x["bid"])
    fits, _ = forward_fits(legs, tof, s, r)
    same = sorted((k for k in fits if k[1].astimezone(marketcal.NY).date() == today), key=lambda k: tof[k])
    if same:
        ref = fits[same[0]][0]
    elif fits:
        k = min(fits, key=lambda k: tof[k])
        f, df = fits[k]
        ref = f * math.exp(-(-math.log(df) / tof[k] - div(index)) * tof[k])
    else:
        ref = s
    ratio = ref / e
    for x in rows:
        fit = fits.get((x["root"], x["exp"])) if x["sym"] == index else None
        x["fit"], x["iv"], refused = fit, None, False
        mid = 0.5 * (x["bid"] + x["ask"]) if x["bid"] and x["ask"] and x["bid"] > 0 and x["ask"] >= x["bid"] else None
        # both solves refuse a mid that half a cent cannot pin to 2 vol points (docs/METHODOLOGY.md "IV order");
        # Black on (F, DF) is BSM with S = F and r = q = -ln(DF) / T. Without the refusal (before 8 Dec 2026) the
        # 3:59:57 PM ET NQ pass kept 0DTE QQQ IVs such as 491% from a 4.34/4.50 put 3 s before expiry.
        if fit:
            if v5(x["root"], x["bid"], x["ask"]):
                rf = -math.log(fit[1]) / x["t"]
                x["iv"] = solve(x["call"], mid, fit[0], x["k0"], x["t"], rf, rf)
        elif mid is not None:
            under, q = (ref, div(index)) if x["sym"] == index else (e, div(etf))
            x["iv"] = solve(x["call"], mid, under, x["k0"], x["t"], r, q)
            refused = x["iv"] is None
        x["refused"] = refused
        x["k"], x["oi"] = (x["k0"], x["oi"]) if x["sym"] == index else (x["k0"] * ratio, x["oi"] / ratio)
    # a fitted contract without its own quote IV takes the other type's at the same root, expiry and strike, from
    # that one's own quote, before the vendor's (launch audit P1, 8 Dec 2026: parity gives a put and a call one IV)
    own_q = {(x["root"], x["exp"], x["k0"], x["call"]): x["iv"] for x in rows if x["fit"] and x["iv"] is not None}
    twins = 0
    for x in rows:
        if x["iv"] is None and x["fit"]:
            x["iv"] = own_q.get((x["root"], x["exp"], x["k0"], not x["call"]))
            twins += x["iv"] is not None
        if x["iv"] is None and x["ven"] and not x["refused"]:
            x["iv"] = x["ven"]
    # the borrowed IV (docs/METHODOLOGY.md "IV order"), the same rule as recount: the smile of every contract's own IV
    # (the vendor's without a two-sided quote, else the BSM solve of its mid; a refused solve gives none), by (root,
    # exact expiry), linear in strike. Before 8 Dec 2026 this took the nearest strike's final IV by expiry date.
    smile: dict = {}
    for x in rows:
        two = x["bid"] is not None and x["ask"] is not None and x["bid"] > 0 and x["ask"] >= x["bid"]
        if not two:
            own = x["ven"]
        else:
            under, q = (ref, div(index)) if x["sym"] == index else (e, div(etf))
            own = solve(x["call"], 0.5 * (x["bid"] + x["ask"]), under, x["k0"], x["t"], r, q)
        if own is not None:
            for key in ((x["root"], x["exp"]), (None, x["exp"])):
                smile.setdefault(key, {}).setdefault(x["k"], []).append(own)
    curves = {key: sorted((k, sum(v) / len(v)) for k, v in d.items()) for key, d in smile.items()}
    borrowed = 0
    for x in rows:
        if x["iv"] is None:
            x["iv"] = borrow(curves, x["root"], x["exp"], x["k"])
            borrowed += x["iv"] is not None and x["oi"] > 0

    use = [x for x in rows if x["iv"] is not None and x["oi"] > 0]

    def expo(x, p):
        sv = x["iv"] * math.sqrt(x["t"])
        if x["fit"]:
            cc = x["fit"][0] / ref
            f = cc * p
            d1 = (math.log(f / x["k"]) + 0.5 * sv * sv) / sv
            g = x["fit"][1] * math.exp(-0.5 * d1 * d1) / (SQ2PI * f * sv) * cc * cc
        else:
            g = gamma(p, x["k"], x["t"], r, div(x["sym"]), x["iv"])
        return (1 if x["call"] else -1) * x["oi"] * g * x["m"] * p * p * 0.01

    listed = sorted({x["k0"] for x in rows if x["sym"] == index})
    gaps = sorted(b - a for a, b in zip(listed, listed[1:]) if b > a)
    tol = 0.75 * (gaps[len(gaps) // 2] if gaps else 1.0)

    def strike_of(k):
        j = bisect.bisect_left(listed, k)
        n = min((listed[i] for i in (j - 1, j) if 0 <= i < len(listed)), key=lambda z: abs(z - k))
        return n if abs(n - k) <= tol else round(k, 2)
    calls, puts, net = {}, {}, 0.0
    for x in use:
        v = expo(x, ref)
        net += v
        d = calls if x["call"] else puts
        d[strike_of(x["k"])] = d.get(strike_of(x["k"]), 0.0) + v
    cw = max((k for k in calls if k >= ref), key=lambda k: abs(calls[k]), default=None)
    pw = max((k for k in puts if k <= ref), key=lambda k: abs(puts[k]), default=None)
    grid = [ref * (1 - GRID_PCT) + i * 2 * GRID_PCT * ref / (GRID_N - 1) for i in range(GRID_N)]
    prof = [sum(expo(x, p) for x in use) for p in grid]
    cross = [grid[i] if prof[i] == 0 else grid[i] + (grid[i + 1] - grid[i]) * -prof[i] / (prof[i + 1] - prof[i])
             for i in range(GRID_N - 1) if prof[i] == 0 or prof[i] * prof[i + 1] < 0]
    zg = min(cross, key=lambda z: abs(z - ref)) if cross else None
    return {"ref": ref, "net": net, "call_wall": cw, "put_wall": pw, "zero_gamma": zg, "borrowed": borrowed, "twins": twins,
            "contracts": len(use), "quotes_file": qf, "fits": len(fits)}


def latest_session_snapshot(folder: Path):
    """The newest Tradier-made snapshot taken in the regular session, or None."""
    for day in sorted((d for d in os.listdir(folder) if d.isdigit()), reverse=True):
        for name in sorted((f for f in os.listdir(folder / day) if f.endswith(".json") and not f.endswith(".chain.json")),
                           reverse=True):
            s = json.loads((folder / day / name).read_text(encoding="utf-8"))
            t = datetime.fromisoformat(s["asof"])
            # a cloud capture's raw responses are in the private repo, not this PC's tradier_raw (gexpro/cloud_capture.py)
            if s.get("provider") == "TRADIER" and s.get("status") != "UNAVAILABLE" and marketcal.session_state(t) == "RTH" \
                    and s.get("capture") != "cloud":
                return s
    return None


def _p(x):
    return x.get("price") if isinstance(x, dict) else x


def compare(app: dict, mine: dict) -> list:
    """[(name, ok, text)] for the fixed tolerances."""
    out = [("reference", abs(app["ref_price"] - mine["ref"]) <= 0.01, f"app {app['ref_price']:.2f} recount {mine['ref']:.2f}")]
    for k in ("call_wall", "put_wall"):
        a, b = _p(app.get(k)), mine[k]
        out.append((k, a is not None and b is not None and abs(a - b) < 1e-6, f"app {a} recount {b}"))
    a, b = app["net"], mine["net"]
    out.append(("net", abs(a - b) <= TOL_NET * abs(b), f"app {a / 1e9:.3f}B recount {b / 1e9:.3f}B ({(a - b) / abs(b):+.2%})"))
    a, b = _p(app.get("zero_gamma")), mine["zero_gamma"]
    ok = (a is None and b is None) or (a is not None and b is not None and abs(a - b) <= TOL_ZG * mine["ref"])
    out.append(("zero_gamma", ok, f"app {a} recount {b}"))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--market", default="both", choices=("NQ", "ES", "both"))
    ap.add_argument("--any-age", action="store_true", help="also recount a pass saved before RULES_SINCE")
    ap.add_argument("--base", default=r"\\localhost\C$\Users\justf\AppData\Local\gexsys")
    ap.add_argument("--raw", help="the folder holding the raw responses, if not <base>/tradier_raw "
                                  "(tools/replay_recount.py: snapshots of a replay, the PC's own raw responses)")
    a = ap.parse_args(argv)
    base, bad, done = Path(a.base), 0, 0
    for m in (("NQ", "ES") if a.market == "both" else (a.market,)):
        snap_dir = base / "snapshots" / f"{m}-TRADIER"
        app = latest_session_snapshot(snap_dir) if snap_dir.is_dir() else None
        if app is None:
            print(f"SKIP {m}: no Tradier snapshot from a regular session in {snap_dir}")
            continue
        asof = datetime.fromisoformat(app["asof"])
        if asof < RULES_SINCE and not a.any_age:
            print(f"SKIP {m}: the newest session pass, {asof.isoformat()}, was saved before the rules of "
                  f"{RULES_SINCE.isoformat()} and is never rewritten; the next Tradier session pass is checked")
            continue
        folder = (Path(a.raw) if a.raw else base / "tradier_raw") / MARKETS[m][0] / asof.astimezone(marketcal.NY).strftime("%Y%m%d")
        try:
            mine = (recount_forward if app.get("forward") else recount)(folder, m, asof)
        except (LookupError, OSError, ValueError, KeyError) as e:
            print(f"FAIL {m} {asof.isoformat()}: {type(e).__name__}: {e}")
            bad += 1
            continue
        done += 1
        print(f"{m} pass {asof.isoformat()} ({mine['contracts']} contracts, {mine['borrowed']} borrowed IVs)")
        for name, ok, text in compare(app, mine):
            print(f"  {'OK  ' if ok else 'FAIL'} {name}: {text}")
            bad += not ok
    if bad:
        print(f"{bad} MISMATCH(ES)")
        return 1
    print("ALL MATCH" if done else "NOTHING TO CHECK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
