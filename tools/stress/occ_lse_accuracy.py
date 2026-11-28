"""Study occ_lse_accuracy v2, part A (studies/occ_lse_accuracy/v2.json): the smile's IV vs the VIX-family curve's,
both against Cboe's own closing ATM IV of 9-19 Nov 2026. v3 (v3.json, --v3): the same at the weekly and monthly
expiries of the same truth snapshots.

  python tools/stress/occ_lse_accuracy.py pairs [--v3]            the points and their truth (no request)
  python tools/stress/occ_lse_accuracy.py fetch --budget N [--v3]  LSE flow for points not yet on disk (at most N calls)
  python tools/stress/occ_lse_accuracy.py run [--v3]              the comparison, from disk + Yahoo closes

Local only: LSE prints and per-pair results stay in %LOCALAPPDATA%/gexsys/studies/occ_lse_accuracy/ (LSE licence).
The definition's hash is printed with every result."""
from __future__ import annotations

import hashlib
import json
import math
import os
import sys
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from gexsys import marketcal, smile as SM  # noqa: E402
from gexsys.providers.common import dividend_yield, risk_free_rate  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DEF = ROOT / "studies/occ_lse_accuracy/v2.json"
DEF3 = ROOT / "studies/occ_lse_accuracy/v3.json"
UTC = timezone.utc
MARKETS = {"NQ": ("NDX", "NDXP", "^NDX"), "ES": ("SPX", "SPXW", "^GSPC")}     # source, LSE root, Yahoo index
BAND = 0.04


def store() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "gexsys" / "studies" / "occ_lse_accuracy"


def def_hash(path: Path = DEF) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


# ---------------------------------------------------------------- truth
def session_after_close(t: datetime) -> date | None:
    """Session d when t is after rth_close(d) + 15 min and before the next session's open; else None."""
    c = marketcal.last_close(t)
    d = c.astimezone(marketcal.NY).date()
    nxt = d + timedelta(days=1)
    while not marketcal.is_trading_day(nxt):
        nxt += timedelta(days=1)
    return d if c + timedelta(minutes=15) <= t < marketcal.rth_open_dt(nxt) else None


def next_session(d: date) -> date:
    n = d + timedelta(days=1)
    while not marketcal.is_trading_day(n):
        n += timedelta(days=1)
    return n


def pairs(snap_root: Path) -> tuple[list[dict], list[str]]:
    """The first after-close snapshot per (market, session): the truth (v2 A_iv_level.truth). Also what was dropped."""
    out, dropped = {}, []
    for m in MARKETS:
        for f in sorted((snap_root / f"{m}-CBOE").glob("*/*.json")):
            try:
                s = json.loads(f.read_text(encoding="utf-8"))
                t = datetime.fromisoformat(s["asof"])
            except (OSError, ValueError, KeyError):
                continue
            d = session_after_close(t)
            if d is None or (m, d) in out and out[(m, d)]["_t"] <= t:
                continue
            em = (s.get("extras") or {}).get("expected_move") or {}
            out[(m, d)] = {"_t": t, "market": m, "session": d.isoformat(), "file": f"{f.parent.name}/{f.name}",
                           "expiry": em.get("daily_iv_expiry"), "iv": em.get("daily_iv"), "S": em.get("anchor"),
                           "t0": em.get("variance_from"),
                           "tenors": {t: (em.get(f"{t}_expiry"), em.get(f"{t}_iv")) for t in ("weekly", "monthly")}}
    good = []
    for (m, d), p in sorted(out.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        p.pop("_t")
        if not (p["iv"] and p["S"] and p["t0"]) or p["expiry"] != next_session(d).isoformat():
            dropped.append(f"{m} {d}: truth incomplete or not for the next session ({p['expiry']})")
            continue
        good.append(p)
    return good, dropped


def points_v3(got: list[dict]) -> tuple[list[dict], list[str]]:
    """v3 points: each v2 pair's weekly and monthly expiry from the same snapshot (v3.json points), an expiry used
    once per pair and only when later than the daily one. Also what was dropped and why."""
    out, dropped = [], []
    for p in got:
        used = {p["expiry"]}
        for tenor, (e, iv) in p["tenors"].items():
            why = ("missing field" if not (e and iv) else "not after the daily expiry" if e <= p["expiry"]
                   else "expiry already used" if e in used else None)
            if why:
                dropped.append(f"{p['market']} {p['session']} {tenor} {e}: {why}")
                continue
            used.add(e)
            out.append({**{k: v for k, v in p.items() if k != "tenors"}, "tenor": tenor, "expiry": e, "iv": iv})
    return out, dropped


def flow_file(p: dict, v3: bool) -> Path:
    if v3:
        return store() / "flow_v3" / f"{p['market']}_{p['session']}_{p['expiry']}.json"
    return store() / "flow" / f"{p['market']}_{p['session']}.json"


def study_points(v3: bool) -> tuple[list[dict], list[str]]:
    got, dropped = pairs(Path(os.environ["LOCALAPPDATA"]) / "gexsys" / "snapshots")
    if not v3:
        return got, dropped
    pts, d3 = points_v3(got)
    return pts, dropped + d3


# ---------------------------------------------------------------- LSE flow -> one row per contract
def flow_params(p: dict) -> dict:
    d = date.fromisoformat(p["session"])
    c = marketcal.rth_close_dt(d).astimezone(UTC)
    s = float(p["S"])
    return {"underlying": MARKETS[p["market"]][1], "expiry": p["expiry"], "strike_min": math.floor(s * (1 - BAND)),
            "strike_max": math.ceil(s * (1 + BAND)), "from": (c - SM.LAST_WINDOW).strftime("%Y-%m-%d %H:%M:%S"),
            "to": c.strftime("%Y-%m-%d %H:%M:%S"), "order": "desc", "limit": 5000}


def collapse(prints: list[dict], price_at=None) -> tuple[list[dict], int]:
    """Flow prints -> chain-shaped rows (v2 smile_same.rows): the contract's last print, its IV and underlying price
    (else price_at(ts), the index's 1-minute close), volume = the window's summed sizes. Also prints dropped."""
    by, vol, dropped = {}, {}, 0
    for pr in prints:
        ts = SM.stamp(pr.get("ts"))
        if ts is None or SM.kind(pr) is None:
            dropped += 1
            continue
        key = (float(pr.get("strike") or 0), SM.kind(pr))
        vol[key] = vol.get(key, 0) + float(pr.get("size") or 0)
        if key not in by or SM.stamp(by[key]["ts"]) < ts:
            by[key] = pr
    rows = []
    for key, pr in by.items():
        s = pr.get("underlying_price")
        if s is None and price_at:
            s = price_at(SM.stamp(pr["ts"]))
        if s is None:
            dropped += 1
            continue
        rows.append({"strike": key[0], "contract_type": pr.get("contract_type"), "expiry": pr.get("expiry"),
                     "iv": pr.get("iv"), "greeks_underlying_price": s, "volume_today": vol[key],
                     "last_trade_at": pr.get("ts")})
    return rows, dropped


def fetch(budget: int, v3: bool = False) -> None:
    from gexsys.providers import lse
    got, _ = study_points(v3)
    c = lse.LseClient(budget=budget)
    for p in got:
        f = flow_file(p, v3)
        f.parent.mkdir(parents=True, exist_ok=True)
        if f.exists():
            continue
        try:
            d = c.get("/v3/options/flow", **flow_params(p))
        except Exception as e:                      # the client's errors carry the status and code only, never the key
            print(f"{p['market']} {p['session']} {p['expiry']}: {e}")
            if "budget" in str(e):
                break
            continue
        f.write_text(json.dumps(d), encoding="utf-8")
        print(f"{p['market']} {p['session']} {p['expiry']}: {len(d.get('rows') or [])} prints")
    print(f"LSE calls this run: {c.limiter.used}")


# ---------------------------------------------------------------- the comparison
def yahoo_minutes(sym: str, d: date) -> dict:
    """{minute (UTC, aware): close} of the index on session d (Yahoo chart, interval 1m), for the price fallback."""
    from gexsys.providers.occ import OccProvider
    o, c = marketcal.rth_open_dt(d), marketcal.rth_close_dt(d)
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?interval=1m"
           f"&period1={int(o.timestamp())}&period2={int(c.timestamp()) + 60}")
    j = json.loads(OccProvider(cache_dir=None)._get(url, f"y1m_{sym}_{d}"))["chart"]["result"][0]
    q = j["indicators"]["quote"][0]["close"]
    return {datetime.fromtimestamp(t, UTC): v for t, v in zip(j["timestamp"], q) if v}


def bootstrap(ds: list[float], seed: int, n: int = 10000) -> tuple[float, float]:
    import numpy as np
    rng = np.random.default_rng(seed)
    a = np.array(ds)
    med = np.median(a[rng.integers(0, len(a), size=(n, len(a)))], axis=1)
    return float(np.percentile(med, 2.5)), float(np.percentile(med, 97.5))


def verdict(ds: list[float], ci: tuple[float, float]) -> str:
    """The v1 pass bar (approved 2026-11-28), on the pairs with both arms. ds in vol points."""
    if len(ds) < 8:
        return "can't tell (n too small)"
    med = sorted(ds)[len(ds) // 2] if len(ds) % 2 else (sorted(ds)[len(ds) // 2 - 1] + sorted(ds)[len(ds) // 2]) / 2
    closer = sum(1 for x in ds if x < 0) / len(ds)
    if med <= -0.5 and ci[1] < 0 and closer >= 0.70:
        return "better"
    return "no worse (not better)" if med <= 0.25 else "no better"


def run(v3: bool = False) -> dict:
    from gexsys.providers.occ import CURVE, VOL_SYM, VOL_URL, OccProvider, daily_closes
    defn = DEF3 if v3 else DEF
    spec = json.loads(defn.read_text(encoding="utf-8"))
    got, dropped = study_points(v3)
    prov = OccProvider(cache_dir=None)
    hist = {n: daily_closes(prov._get(VOL_URL.format(sym=urllib.parse.quote(VOL_SYM[n])), f"yvol_{n}"))
            for n in [c for c, _ in CURVE] + ["VXN"]}
    rows_out = []
    for p in got:
        m, d = p["market"], date.fromisoformat(p["session"])
        src, root, ysym = MARKETS[m]
        t0, s0 = datetime.fromisoformat(p["t0"]), float(p["S"])
        exp = marketcal.option_expiry_time(date.fromisoformat(p["expiry"]), root)
        T = (exp - t0).total_seconds() / SM.YEAR_S
        curve = prov._curve_on(src, hist, d)
        rec = {k: p[k] for k in ("market", "session", "expiry", "file")}
        rec["tenor"] = p.get("tenor", "daily")
        rec.update(cboe=p["iv"], T_days=T * 365, vix=curve(T) if curve else None)
        f = flow_file(p, v3)
        if not f.exists():
            rec["smile_why"] = "no LSE flow on disk"
        else:
            fl = json.loads(f.read_text(encoding="utf-8"))
            prints = fl.get("rows") or []
            rec["prints"], rec["truncated"] = len(prints), len(prints) >= 5000
            mins = {}

            def price_at(ts, mins=mins):
                if not mins:
                    mins.update(yahoo_minutes(ysym, d) or {0: None})
                return mins.get(ts.replace(second=0, microsecond=0))
            rows, rec["prints_dropped"] = collapse(prints, price_at)
            r, q = risk_free_rate(), dividend_yield(src)
            pts = SM.points(rows, exp, marketcal.rth_open_dt(d), marketcal.rth_close_dt(d), r, q)
            sig = curve(T) if curve else None
            fit, why = SM.fit(exp, pts, sig) if sig else (None, "no VIX-family curve")
            rec["contracts"], rec["points"] = len(rows), len(pts)
            if fit:
                rec["smile"] = SM.Surface({exp: fit}, r, q).iv(exp, s0, s0, t0)
                rec["fit"] = fit.info()
            else:
                rec["smile_why"] = why
        for a in ("vix", "smile"):
            if rec.get(a) is not None:
                rec[f"err_{a}"] = (rec[a] - rec["cboe"]) * 100
        rows_out.append(rec)
    both = [x for x in rows_out if "err_vix" in x and "err_smile" in x]
    ds = [abs(x["err_smile"]) - abs(x["err_vix"]) for x in both]
    ci = bootstrap(ds, spec["seed"]) if len(ds) >= 2 else (float("nan"), float("nan"))
    res = {"definition": defn.relative_to(ROOT).as_posix(), "version": spec["version"], "sha256": def_hash(defn),
           "computed": datetime.now(UTC).isoformat(),
           "pairs": rows_out, "dropped": dropped, "n_both": len(both), "D": ds, "D_ci95": ci,
           "verdict": verdict(ds, ci) if ds else "can't tell (n too small)"}
    store().mkdir(parents=True, exist_ok=True)
    (store() / f"result_v{spec['version']}.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    return res


def summary(res: dict, extra: list | None = None) -> str:
    med = lambda v: sorted(v)[len(v) // 2] if len(v) % 2 else (sorted(v)[len(v) // 2 - 1] + sorted(v)[len(v) // 2]) / 2
    out = [f"occ_lse_accuracy v{res.get('version', 2)}  {res['definition']}  sha256 {res['sha256']}  "
           f"computed {res['computed'][:16]} UTC", ""]
    out.append("market session    tenor   expiry      Cboe   VIX    smile  errVIX errSmile  D     note")
    for x in res["pairs"]:
        out.append(f"{x['market']:6s} {x['session']} {x.get('tenor', 'daily'):7s} {x['expiry']} {x['cboe']*100:6.2f} "
                   + (f"{x['vix']*100:6.2f} " if x.get("vix") else "   -   ")
                   + (f"{x['smile']*100:6.2f} " if x.get("smile") else "   -   ")
                   + (f"{x['err_vix']:+6.2f} " if "err_vix" in x else "   -   ")
                   + (f"{x['err_smile']:+6.2f}  " if "err_smile" in x else "   -    ")
                   + (f"{abs(x['err_smile']) - abs(x['err_vix']):+5.2f} " if "err_smile" in x and "err_vix" in x else "  -   ")
                   + (x.get("smile_why") or ("truncated" if x.get("truncated") else "")))
    ds = res["D"]
    out.append("")
    for a in ("vix", "smile"):
        e = [abs(x[f"err_{a}"]) for x in res["pairs"] if f"err_{a}" in x]
        b = [x[f"err_{a}"] for x in res["pairs"] if f"err_{a}" in x]
        if e:
            out.append(f"{a:5s}: n {len(e)}, median |error| {med(e):.2f} vol pts, mean error {sum(b)/len(b):+.2f}, worst {max(e):.2f}")
    if ds:
        out.append(f"D (|smile err| - |VIX err|): n {len(ds)}, median {med(ds):+.2f} vol pts, 95% CI "
                   f"[{res['D_ci95'][0]:+.2f}, {res['D_ci95'][1]:+.2f}], smile closer in {sum(1 for x in ds if x < 0)} of {len(ds)}")
    out.append(f"dropped: {len(res['dropped'])}" + (f" ({'; '.join(res['dropped'])})" if res["dropped"] else ""))
    out.append(f"VERDICT: {res['verdict']}")
    if extra:                                     # v3 also_reported: v2's daily points with v3's, description only
        out += ["", "by tenor, v2 daily and v3 together (description only; the verdict above is v3's points alone):"]
        allp = extra + res["pairs"]
        for t in ("daily", "weekly", "monthly"):
            d = [abs(x["err_smile"]) - abs(x["err_vix"]) for x in allp
                 if x.get("tenor", "daily") == t and "err_smile" in x and "err_vix" in x]
            if d:
                out.append(f"  {t:7s} n {len(d)}, median D {med(d):+.2f} vol pts, smile closer in "
                           f"{sum(1 for v in d if v < 0)} of {len(d)}")
    return "\n".join(out)


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    v3 = "--v3" in sys.argv
    if cmd == "pairs":
        got, dropped = study_points(v3)
        for p in got:
            print(p["market"], p["session"], p.get("tenor", "daily"), p["expiry"], p["iv"], p["S"], p["t0"], p["file"],
                  flow_params(p))
        print(f"{len(got)} points; dropped:", dropped)
    elif cmd == "fetch":
        fetch(int(sys.argv[sys.argv.index("--budget") + 1]), v3)
    else:
        res = run(v3)
        f2 = store() / "result_v2.json"
        extra = json.loads(f2.read_text(encoding="utf-8"))["pairs"] if v3 and f2.exists() else None
        print(summary(res, extra))
    return 0


if __name__ == "__main__":
    sys.exit(main())
