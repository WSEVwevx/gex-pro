"""Independent recount of study occ_lse_accuracy v3's smile arm and statistics (studies/occ_lse_accuracy/v3.json,
"verifier"). Shares only the raw inputs with tools/stress/occ_lse_accuracy.py: the LSE flow files and the truth
snapshots' fields. Its own print collapse; the fit is tools/verify_smile.py's independent one; its own expiry time,
moneyness, median, closer count and bootstrap. The VIX-family arm is taken from the result file (it is v2's code
path, not recounted here) and used as sigma_ref and in D.

  python tools/stress/occ_lse_recount.py        prints each point, its difference from the result, and the verdict

Tolerances, fixed before the first run: smile IV 1e-9 absolute; D, its median and its 95% interval 1e-9 vol points.
Local only: reads %LOCALAPPDATA%/gexsys/studies/occ_lse_accuracy/ and prints numbers derived from LSE prints."""
from __future__ import annotations

import json
import math
import os
import sys
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import verify_smile as V  # noqa: E402

NY = ZoneInfo("America/New_York")
STORE = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "gexsys" / "studies" / "occ_lse_accuracy"
IDX = {"ES": "SPX", "NQ": "NDX"}
TOL = 1e-9


def collapse(prints):
    """One row per (strike, type): the latest print's IV and price, the window's summed size."""
    last, size = {}, {}
    for p in prints:
        t = V.utc(p.get("ts"))
        cp = str(p.get("contract_type") or "").lower()
        if t is None or cp not in ("call", "put"):
            continue
        key = (float(p.get("strike") or 0), cp)
        size[key] = size.get(key, 0.0) + float(p.get("size") or 0)
        if key not in last or last[key][0] < t:
            last[key] = (t, p)
    return [{"strike": k[0], "contract_type": k[1], "iv": p.get("iv"), "greeks_underlying_price": p["underlying_price"],
             "volume_today": size[k], "last_trade_at": p.get("ts")}
            for k, (t, p) in last.items() if p.get("underlying_price") is not None]


def median(v):
    v = sorted(v)
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def main() -> int:
    import numpy as np
    res = json.loads((STORE / "result_v3.json").read_text(encoding="utf-8"))
    seed = json.loads((ROOT / "studies/occ_lse_accuracy/v3.json").read_text(encoding="utf-8"))["seed"]
    snaps = Path(os.environ["LOCALAPPDATA"]) / "gexsys" / "snapshots"
    bad, ds = 0, []
    for x in res["pairs"]:
        m, d, e = x["market"], date.fromisoformat(x["session"]), date.fromisoformat(x["expiry"])
        em = json.loads((snaps / f"{m}-CBOE" / x["file"]).read_text(encoding="utf-8"))["extras"]["expected_move"]
        iv_cboe = em[f"{x['tenor']}_iv"]
        assert em[f"{x['tenor']}_expiry"] == x["expiry"] and iv_cboe == x["cboe"], (m, d, e)
        S, t0 = float(em["anchor"]), datetime.fromisoformat(em["variance_from"])
        E = datetime.combine(e, time(16, 0), NY)              # SPXW / NDXP: PM-settled; 13 and 20 Nov close at 16:00
        q = V.VM.Q[IDX[m]]
        prints = json.loads((STORE / "flow_v3" / f"{m}_{d}_{e}.json").read_text(encoding="utf-8")).get("rows") or []
        f = V.fit_expiry(collapse(prints), E, d, V.VM.R, q, x["vix"])
        T0 = (E - t0).total_seconds() / V.YEAR
        mine = f(math.log(S / (S * math.exp((V.VM.R - q) * T0))) / math.sqrt(T0)) if f else None
        theirs = x.get("smile")
        ok = (mine is None and theirs is None) or (mine is not None and theirs is not None and abs(mine - theirs) <= TOL)
        bad += not ok
        print(f"{'OK ' if ok else 'BAD'} {m} {d} {x['tenor']:7s} {e}  smile mine "
              + (f"{mine * 100:8.4f}" if mine is not None else "    none")
              + "  result " + (f"{theirs * 100:8.4f}" if theirs is not None else "    none")
              + (f"  diff {abs(mine - theirs):.1e}" if mine is not None and theirs is not None else ""))
        if mine is not None and x.get("vix") is not None:
            ds.append(abs(mine - iv_cboe) * 100 - abs(x["vix"] - iv_cboe) * 100)
    a = np.array(ds)
    rng = np.random.default_rng(seed)
    meds = np.median(a[rng.integers(0, len(a), size=(10000, len(a)))], axis=1)
    ci = (float(np.percentile(meds, 2.5)), float(np.percentile(meds, 97.5)))
    closer = sum(1 for v in ds if v < 0)
    checks = [("n", len(ds), res["n_both"], 0), ("median D", median(ds), median(res["D"]), TOL),
              ("CI low", ci[0], res["D_ci95"][0], TOL), ("CI high", ci[1], res["D_ci95"][1], TOL)]
    for name, mine, theirs, tol in checks:
        ok = abs(mine - theirs) <= tol
        bad += not ok
        print(f"{'OK ' if ok else 'BAD'} {name}: mine {mine:+.6f} result {theirs:+.6f}")
    verdict = ("can't tell (n too small)" if len(ds) < 8 else
               "better" if median(ds) <= -0.5 and ci[1] < 0 and closer / len(ds) >= 0.70 else
               "no worse (not better)" if median(ds) <= 0.25 else "no better")
    ok = verdict == res["verdict"]
    bad += not ok
    print(f"{'OK ' if ok else 'BAD'} verdict: mine {verdict!r}, result {res['verdict']!r} (closer {closer} of {len(ds)})")
    print("ALL MATCH" if not bad else f"{bad} MISMATCH(ES)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
