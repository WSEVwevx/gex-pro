"""An independent recount of the live Tradier levels from the raw responses (notes/prompts/go.md, D).

    python tools/verify_tradier.py [--market NQ|ES|both] [--base <folder holding tradier_raw/ and snapshots/>]

For each market: the newest snapshot the app saved in the regular session ({M}-TRADIER, made by Tradier, not the
fallback), the raw responses of that pass (the /markets/quotes call within 5 s of the snapshot's as-of, and every chain
call after it and before the next quotes call), and a recount with this file's own code: European BSM, IVs solved from
each two-sided mid (refused when half a cent cannot pin them to 2 vol points), ORATS' mid_iv without a two-sided quote,
else the borrowed IV of docs/METHODOLOGY.md ("IV order"). Nothing from gexsys's engine, pricing or parity is imported:
only marketcal (expiry times, the session) and the raw-store reader.

Tolerances, fixed before any run (go.md section 3.4): reference price exact (0.01), walls exact, net within 2%, zero
gamma within 0.3% of price. Prints one line per check and "ALL MATCH" when every market matches; a market with no
saved session pass is a SKIP. Exit 1 on a mismatch.
"""
from __future__ import annotations

import argparse
import bisect
import json
import math
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from gexsys import marketcal  # noqa: E402
from gexsys.providers import tradier_raw  # noqa: E402

MARKETS = {"NQ": ("NDX", {"NDX", "NDXP"}, "QQQ"), "ES": ("SPX", {"SPX", "SPXW"}, "SPY")}
Q_DEFAULT = {"SPX": 0.013, "NDX": 0.007, "SPY": 0.013, "QQQ": 0.006}
MAX_DTE, GRID_PCT, GRID_N = 45, 0.05, 201            # configs/free_{nq,es}.json
TOL_NET, TOL_ZG = 0.02, 0.003
YEAR = 365.0 * 86400.0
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


def _num(x):
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def pass_files(folder: Path, asof: datetime):
    """(quotes file, {(symbol, expiration): chain file}) of the pass whose quotes call is within 5 s of asof."""
    heads = []
    for name in sorted(os.listdir(folder)):
        if name.endswith(".gz"):
            h, _ = tradier_raw.read(folder / name)
            heads.append((datetime.fromisoformat(h["fetched_at"]), h["path"], h.get("params") or {}, name))
    quotes = [x for x in heads if x[1].endswith("/markets/quotes")]
    q0 = min(quotes, key=lambda x: abs((x[0] - asof).total_seconds()), default=None)
    if q0 is None or abs((q0[0] - asof).total_seconds()) > 5:
        return None, {}
    nxt = min((x[0] for x in quotes if x[0] > q0[0]), default=datetime.max.replace(tzinfo=timezone.utc))
    chains = {}
    for t, path, p, name in heads:
        if path.endswith("/options/chains") and q0[0] <= t < nxt:
            chains.setdefault((p.get("symbol"), p.get("expiration")), name)
    return q0[3], chains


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
    for (sym, exp_s), name in sorted(chains.items()):
        if sym not in (index, etf) or not 0 <= (date.fromisoformat(exp_s) - today).days <= MAX_DTE:
            continue
        opts = (json.loads(body(folder, name)).get("options") or {}).get("option") or []
        for o in [opts] if isinstance(opts, dict) else opts:
            root = (o.get("root_symbol") or sym).upper()
            if sym == index and root not in roots:
                continue
            exp = marketcal.option_expiry_time(date.fromisoformat(o["expiration_date"]), root)
            if exp <= now:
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
            pts = curves.get((row[0], row[5])) or curves.get((None, row[5]))
            if pts:
                ks = [p[0] for p in pts]
                j = bisect.bisect_left(ks, row[2])
                if j < len(ks) and ks[j] == row[2]:
                    row[6] = pts[j][1]
                elif j == 0 or j == len(ks):
                    row[6] = pts[0 if j == 0 else -1][1]
                else:
                    (k0, v0), (k1, v1) = pts[j - 1], pts[j]
                    row[6] = v0 + (v1 - v0) * (row[2] - k0) / (k1 - k0)
                borrowed += row[3] > 0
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


def latest_session_snapshot(folder: Path):
    """The newest Tradier-made snapshot taken in the regular session, or None."""
    for day in sorted((d for d in os.listdir(folder) if d.isdigit()), reverse=True):
        for name in sorted((f for f in os.listdir(folder / day) if f.endswith(".json") and not f.endswith(".chain.json")),
                           reverse=True):
            s = json.loads((folder / day / name).read_text(encoding="utf-8"))
            t = datetime.fromisoformat(s["asof"])
            if s.get("provider") == "TRADIER" and s.get("status") != "UNAVAILABLE" and marketcal.session_state(t) == "RTH":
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
    ap.add_argument("--base", default=r"\\localhost\C$\Users\justf\AppData\Local\gexsys")
    a = ap.parse_args(argv)
    base, bad, done = Path(a.base), 0, 0
    for m in (("NQ", "ES") if a.market == "both" else (a.market,)):
        snap_dir = base / "snapshots" / f"{m}-TRADIER"
        app = latest_session_snapshot(snap_dir) if snap_dir.is_dir() else None
        if app is None:
            print(f"SKIP {m}: no Tradier snapshot from a regular session in {snap_dir}")
            continue
        asof = datetime.fromisoformat(app["asof"])
        folder = base / "tradier_raw" / MARKETS[m][0] / asof.astimezone(marketcal.NY).strftime("%Y%m%d")
        try:
            mine = recount(folder, m, asof)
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
