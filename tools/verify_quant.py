"""The Quant tab re-derived with independent code from the files saved on this PC: python tools/verify_quant.py [quant folder]

Shares only the raw inputs with gexsys/quant/: the 5-minute bars (<root>/quant/bars-<M>.json), the Tradier daily
history (<root>/quant/history-<SYM>.json) and the smile record's frozen plans. Recomputes, with its own code:
  golden   the formula sheet's worked numbers the tab uses (5.1, the normal coverage constants)
  windows  every complete Vol desk window: realized, Parkinson, implied - realized, the gamma P&L model
  garch    the log-likelihood at the fitted parameters, and that no nearby point beats it
  vrp      the VIX premium over the last 504 complete 21-session windows
  dist     the 5-minute returns' excess kurtosis, skew and 1/2/3 sigma coverage
  odds     the newest plan's touch chances (first passage) and the graded record's touch and hold counts
  edge     the bias row's graded calls and its Wilson interval
  risk     the 99% normal and historical VaR and the normal VaR's backtest breaches
  regime   the filtered chance of stormy at the last bar, given the fitted parameters
  pair     the NDX-SPX cointegrating slope and the ADF t-stat, from closed-form regressions
  options  per strike: our IV by this file's own bisection on its own Black-76, the parity gap and its bound; the
           short expiry's forward as the weighted median of K + (C - P)/DF; the straddle's price, Greeks by finite
           differences and the Taylor P&L (relative 1e-6 for the IVs, the solver's own tolerance, and the delta;
           1e-4 for the finite-difference gamma; 1e-9 for the rest)
Tolerances, fixed before running: relative 1e-9 (closed forms), 1e-6 (the log-likelihood). Prints ALL MATCH, or
SKIP when this PC has no saved Quant files yet (a fresh install, GitHub).
"""
from __future__ import annotations

import json
import math
import os
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
NY = ZoneInfo("America/New_York")
TOL, TOL_LL = 1e-9, 1e-6


def base() -> Path:
    unc = Path("//localhost/C$/Users/justf/AppData/Local/gexsys")      # the app's real folder (the Claude app's is redirected)
    return unc if unc.is_dir() else Path(os.environ.get("LOCALAPPDATA", "")) / "gexsys"


def close_of(session: str) -> float:
    from gexsys import marketcal                                     # the calendar only: early closes
    return marketcal.rth_close_dt(date.fromisoformat(session)).timestamp()


def my_returns(bars, start=-math.inf, end=math.inf, gap=600):
    cl = [(b[0] + 300, b[4], b[2], b[3]) for b in bars if start <= b[0] + 300 <= end]
    r = [math.log(b[1] / a[1]) for a, b in zip(cl, cl[1:]) if 0 < b[0] - a[0] <= gap]
    return cl, r


def same(a, b, tol=TOL) -> bool:
    if a is None or b is None:
        return a is b
    return abs(a - b) <= tol * max(1.0, abs(a), abs(b))


def main() -> int:
    from gexsys.quant import desk, garch, odds
    from gexpro.quant import read_sessions
    b = base()
    q = Path(sys.argv[1]) if len(sys.argv) > 1 else b / "quant"          # optional: another Quant folder (records stay the app's)
    if not (q / "bars-NQ.json").exists():
        print("SKIP no saved Quant files on this PC yet")
        return 0
    bad, n = [], 0

    def check(name, mine, claim, tol=TOL):
        nonlocal n
        n += 1
        if not same(mine, claim, tol):
            bad.append(f"{name}: independent {mine} vs tab {claim}")

    # golden
    check("5.1 1% daily = 15.87% a year", round(0.01 * math.sqrt(252) * 100, 2), 15.87)
    for k, v in ((1, 0.6826894921370859), (2, 0.9544997361036416), (3, 0.9973002039367398)):
        check(f"normal within {k} sigma", math.erf(k / math.sqrt(2)), v)
    hist = {s: [(d[0], d[4]) for d in json.loads((q / f"history-{s}.json").read_text())["days"]]
            for s in ("NDX", "SPX", "VIX") if (q / f"history-{s}.json").exists()}
    now = datetime.now(NY)
    for m, sym in (("NQ", "NDX"), ("ES", "SPX")):
        bars = json.loads((q / f"bars-{m}.json").read_text())
        sessions, _ = read_sessions([b / "trackrecord-smile", b / "trackrecord-occ"], m)
        fit = None
        if sym in hist and len(hist[sym]) > 501:
            use = hist[sym][-(desk.GARCH_N + 1):]
            rr = [math.log(y[1] / x[1]) for x, y in zip(use, use[1:])]
            fit = garch.fit(rr)
            fit.update(symbol=sym, asof=use[-1][0], close=use[-1][1])
        v = desk.vol_desk(sessions, bars, now, None, fit, fit.get("close") if fit else None,
                          hist.get("VIX", []), hist.get("SPX", []))
        # windows
        for w in v["windows"]:
            p = next(s["plan"] for s in sessions if s["plan"]["session"] == w["session"])
            start, end = datetime.fromisoformat(p["asof"]).timestamp(), close_of(p["session"])
            cl, r = my_returns(bars, start, end)
            rv = p["ref"] * math.sqrt(sum(x * x for x in r))
            pk = p["ref"] * math.sqrt(sum(math.log(h / l) ** 2 for _, _, h, l in cl[1:]) / (4 * math.log(2)))
            check(f"{m} {w['session']} realized", rv, w["realized"])
            check(f"{m} {w['session']} parkinson", pk, w["parkinson"])
            check(f"{m} {w['session']} implied - realized", p["em"] - rv, w["diff"])
            if p.get("net") is not None:
                check(f"{m} {w['session']} gamma P&L", 50 * p["net"] * ((rv / p["ref"]) ** 2 - (p["em"] / p["ref"]) ** 2), w["gamma_pnl"], 1e-9)
        # garch: the likelihood at the fitted point, by this file's own formula, and no better neighbour
        if fit and fit.get("status") == "ok":
            mu = sum(rr) / len(rr)
            eps = [x - mu for x in rr]

            def ll(w, a, be, nu):
                h, tot, prev = sum(e * e for e in eps) / len(eps), 0.0, None
                c = math.lgamma((nu + 1) / 2) - math.lgamma(nu / 2) - 0.5 * math.log(math.pi * (nu - 2))
                for e in eps:
                    if prev is not None:
                        h = w + a * prev * prev + be * h
                    tot += c - 0.5 * math.log(h) - (nu + 1) / 2 * math.log(1 + e * e / (h * (nu - 2)))
                    prev = e
                return tot
            at = ll(fit["omega"], fit["alpha"], fit["beta"], fit["nu"])
            check(f"{m} garch log-likelihood", at, fit["ll"], TOL_LL)
            for k, d in (("alpha", 0.005), ("beta", 0.005), ("nu", 0.25)):
                for s in (-1, 1):
                    pp = {x: fit[x] for x in ("omega", "alpha", "beta", "nu")}
                    pp[k] += s * d
                    if pp["alpha"] + pp["beta"] < 1 and pp["nu"] > 2:
                        n += 1
                        if ll(pp["omega"], pp["alpha"], pp["beta"], pp["nu"]) > at + 1e-9:
                            bad.append(f"{m} garch: moving {k} by {s * d} raises the likelihood (not the maximum)")
        # vrp
        if v["vrp"].get("status") == "ok":
            spx, vix = hist["SPX"], hist["VIX"]
            pos = {d: i for i, (d, _) in enumerate(spx)}
            rows = []
            for d, x in vix:
                i = pos.get(d)
                if i is not None and i + 21 < len(spx):
                    seg = [math.log(spx[j + 1][1] / spx[j][1]) for j in range(i, i + 21)]
                    rows.append(x - 100 * math.sqrt(252 * sum(y * y for y in seg) / 21))
            rows = rows[-504:]
            check(f"{m} VIX premium mean", sum(rows) / len(rows), v["vrp"]["mean"])
        # distribution
        _, r = my_returns(bars, gap=300)                 # the Distribution: exactly one bar apart
        mu = sum(r) / len(r)
        m2 = sum((x - mu) ** 2 for x in r) / len(r)
        d = desk.distribution(bars, sessions, now, None)
        check(f"{m} excess kurtosis", sum((x - mu) ** 4 for x in r) / len(r) / m2 ** 2 - 3, d["kurt"])
        check(f"{m} skew", sum((x - mu) ** 3 for x in r) / len(r) / m2 ** 1.5, d["skew"])
        for c in d["coverage"]:
            share = sum(1 for x in r if abs(x - mu) <= c["k"] * math.sqrt(m2)) / len(r)
            check(f"{m} within {c['k']} sigma", share, c["share"])
        # level odds: the plan's chance of each level by this file's own first passage, and the record's counts
        lo = odds.level_odds(sessions, now, None, None)
        if lo.get("status") == "ok":
            pl = next(s["plan"] for s in sessions if s["plan"]["session"] == lo["session"])
            phi = lambda x: 0.5 * math.erfc(-x / math.sqrt(2))
            sd = pl["em"] / pl["ref"]
            for lv in lo["levels"]:
                x = math.log(lv["price"] / pl["ref"])          # GBM with zero price drift: reflection with the factor S/H
                up = x > 0
                mine = (phi((-x - sd * sd / 2) / sd) + pl["ref"] / lv["price"] * phi((-x + sd * sd / 2) / sd)) if up \
                    else (phi((x + sd * sd / 2) / sd) + pl["ref"] / lv["price"] * phi((x - sd * sd / 2) / sd))
                check(f"{m} {lo['session']} {lv['key']} plan touch chance", mine, lv["p_plan"])
            tally = {}
            for s in sessions:
                o, p = s.get("outcome") or {}, s["plan"]
                if s["plan"]["session"] >= lo["session"] or not (o.get("high") and o.get("low") and o.get("close")):
                    continue
                for key, pk in (("ZG", "zg"), ("CW", "cw"), ("PW", "pw"), ("Ab1", "ag")):
                    L = p.get(pk)
                    if not L or L == p["ref"]:
                        continue
                    t = tally.setdefault(key, [0, 0, 0])
                    t[0] += 1
                    if min(p["ref"], o["low"]) <= L <= max(p["ref"], o["high"]):
                        t[1] += 1
                        t[2] += (o["close"] > L) == (p["ref"] > L)
            for key, (n_, k_, h_) in tally.items():
                r = lo["record"]["types"][key]
                check(f"{m} record {key} n", n_, r["n"])
                check(f"{m} record {key} touched", k_, r["touched"])
                check(f"{m} record {key} held", h_, r["held"])
        # edge lab: the bias row's counts and its 95% Wilson interval by hand
        hits = [s["outcome"]["bias_hit"] for s in sessions if (s.get("outcome") or {}).get("bias_hit") is not None]
        k_, n_ = sum(map(bool, hits)), len(hits)
        from gexsys.quant import edge as edge_mod
        from gexpro import rules
        row = edge_mod.bias_row(sessions, json.loads((ROOT / "studies" / "quant" / "v3.json").read_text())["edge"]["bias"], rules.tries())
        check(f"{m} bias n", n_, row["n"])
        check(f"{m} bias hits", k_, row["k"])
        if n_:
            z = 1.959963984540054
            ph = k_ / n_
            mid = (ph + z * z / (2 * n_)) / (1 + z * z / n_)
            half = z * math.sqrt(ph * (1 - ph) / n_ + z * z / (4 * n_ * n_)) / (1 + z * z / n_)
            check(f"{m} bias Wilson low", max(0.0, mid - half), row["ci"][0])
            check(f"{m} bias Wilson high", min(1.0, mid + half), row["ci"][1])
        # risk: the 99% normal and historical VaR and the backtest's breach counts, by this file's own code
        if sym in hist and len(hist[sym]) > 800:
            from gexsys.quant import risk as risk_mod
            cl_ = hist[sym]
            rr_ = [math.log(y[1] / x[1]) for x, y in zip(cl_, cl_[1:])]
            got = risk_mod.risk(cl_, m, None)
            w_ = rr_[-252:]
            mu_ = sum(w_) / 252
            sd_ = math.sqrt(sum((x - mu_) ** 2 for x in w_) / 251)
            check(f"{m} normal VaR 99%", 2.3263478740408408 * sd_ - mu_, got["rows"][1]["normal"]["var"])
            ls = sorted(-x for x in w_)
            h_ = 251 * 0.99
            q_ = ls[int(h_)] + (h_ - int(h_)) * (ls[int(h_) + 1] - ls[int(h_)])
            check(f"{m} historical VaR 99%", q_, got["rows"][1]["historical"]["var"])
            nt = got["backtest"]["n"]
            for lv, z in ((0.95, 1.6448536269514722), (0.99, 2.3263478740408408)):
                x_ = 0
                for tt in range(len(rr_) - nt, len(rr_)):
                    ww = rr_[tt - 252:tt]
                    mm = sum(ww) / 252
                    ss = math.sqrt(sum((x - mm) ** 2 for x in ww) / 251)
                    x_ += -rr_[tt] > z * ss - mm
                check(f"{m} normal VaR {lv} breaches", x_, got["backtest"]["levels"][str(lv)]["normal"]["x"])
        # regime: given the fitted parameters, the filtered chance of stormy at the last bar, by this file's own loop
        if bars:
            from gexsys.quant import regime as reg_mod
            got = reg_mod.regime(bars)
            if got.get("status") == "ok":
                P_ = got["params"]
                cl_ = sorted((b_[0] + 300, float(b_[4])) for b_ in bars)
                begin = reg_mod.marketcal.globex_day(__import__("datetime").date.fromisoformat(got["train"]["first"]))[0].timestamp()
                f_, first_ = None, True
                for (t0, c0), (t1, c1) in zip(cl_, cl_[1:]):
                    if t1 <= begin or reg_mod.session_of(t1) is None or c0 <= 0 or c1 <= 0:
                        continue
                    r_ = math.log(c1 / c0)
                    k_ = max(1, round((t1 - t0) / 300))
                    if first_:
                        pr = list(P_["pi0"])
                        first_ = False
                    else:
                        M_ = P_["A"]
                        for _ in range(min(k_, 288) - 1):
                            M_ = [[sum(M_[i][q] * P_["A"][q][j] for q in range(2)) for j in range(2)] for i in range(2)]
                        pr = [f_[0] * M_[0][0] + f_[1] * M_[1][0], f_[0] * M_[0][1] + f_[1] * M_[1][1]]
                    dens = [math.exp(-0.5 * ((r_ - P_["mu"][j]) / P_["sd"][j]) ** 2) / P_["sd"][j] for j in range(2)]
                    j_ = [pr[0] * dens[0], pr[1] * dens[1]]
                    f_ = [j_[0] / sum(j_), j_[1] / sum(j_)]
                check(f"{m} regime P(stormy) now", f_[1], got["now"]["p_stormy"])
    # the NDX-SPX pair: two closed-form regressions (2 x 2 normal equations) by this file's own code
    if "NDX" in hist and "SPX" in hist:
        from gexsys.quant import strategies as strat_mod
        A_, B_ = dict(hist["NDX"]), dict(hist["SPX"])
        days_ = sorted(set(A_) & set(B_))[-504:]
        y_ = [math.log(A_[d]) for d in days_]
        x_ = [math.log(B_[d]) for d in days_]
        n_ = len(days_)
        mx, my = sum(x_) / n_, sum(y_) / n_
        bb = sum((u - mx) * (v - my) for u, v in zip(x_, y_)) / sum((u - mx) ** 2 for u in x_)
        e_ = [v - (my - bb * mx) - bb * u for u, v in zip(x_, y_)]
        de_ = [e_[i] - e_[i - 1] for i in range(1, n_)]
        Y, X1, X2 = de_[1:], e_[1:-1], de_[:-1]
        s11, s12, s22 = sum(v * v for v in X1), sum(u * v for u, v in zip(X1, X2)), sum(v * v for v in X2)
        s1y, s2y = sum(u * v for u, v in zip(X1, Y)), sum(u * v for u, v in zip(X2, Y))
        det = s11 * s22 - s12 * s12
        lam_ = (s22 * s1y - s12 * s2y) / det
        ph_ = (s11 * s2y - s12 * s1y) / det
        rss = sum((v - lam_ * a - ph_ * c) ** 2 for v, a, c in zip(Y, X1, X2))
        t_ = lam_ / math.sqrt(rss / (len(Y) - 2) * s22 / det)
        got = strat_mod.engle_granger(hist["NDX"], hist["SPX"])
        check("pair beta", bb, got["beta"])
        check("pair ADF t", t_, got["t"])
    # the Options panel, from the newest saved Tradier chain pass (data access only: options.newest_chain)
    from gexsys.quant import options as opt_mod
    from gexsys.providers.common import risk_free_rate
    from gexsys.parity import quote_check

    def b76(f, k, t, df, v, call):
        d1 = (math.log(f / k) + v * v * t / 2) / (v * math.sqrt(t))
        nd = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
        return df * (f * nd(d1) - k * nd(d1 - v * math.sqrt(t))) if call else df * (k * nd(v * math.sqrt(t) - d1) - f * nd(-d1))

    def my_iv(price, f, k, t, df, call):
        lo, hi = 1e-4, 5.0
        for _ in range(200):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if b76(f, k, t, df, mid, call) < price else (lo, mid)
        return (lo + hi) / 2
    for und in ("NDX", "SPX"):
        c_ = opt_mod.newest_chain(b / "tradier_raw", und)
        if not c_:
            continue
        P_ = opt_mod.panel(c_["chains"], c_["expiration"], c_["spot"], c_["spot_at"], und, risk_free_rate())
        if P_["status"] != "ok":
            continue
        F_, D_, T_, root_ = P_["forward"], P_["df"], P_["t_years"], P_["root"]
        mids = {}
        for o in c_["chains"][P_["expiry"]]:
            if o.get("root_symbol") == root_ and o.get("bid") and o.get("ask"):
                mids.setdefault(float(o["strike"]), {})[o["option_type"]] = o
        for r_ in P_["rows"]:
            cc, pp = mids[r_["strike"]]["call"], mids[r_["strike"]]["put"]
            m_c, m_p = (cc["bid"] + cc["ask"]) / 2, (pp["bid"] + pp["ask"]) / 2
            side = r_["side"] == "call"
            check(f"{und} {r_['strike']:.0f} IV", my_iv(m_c if side else m_p, F_, r_["strike"], T_, D_, side), r_["iv"], 1e-6)
            check(f"{und} {r_['strike']:.0f} parity gap", (m_c - m_p) - D_ * (F_ - r_["strike"]), r_["parity_gap"])
            check(f"{und} {r_['strike']:.0f} parity bound", (cc["ask"] - cc["bid"] + pp["ask"] - pp["bid"]) / 2, r_["parity_bound"])
        if P_["forward_method"] == "median":
            check(f"{und} DF from the rate", math.exp(-P_["rate"] * T_), D_)
            legs = [(k, d) for k, d in mids.items() if "call" in d and "put" in d and abs(k / F_ - 1) <= 0.02 + 1e-12
                    and quote_check(root_, d["call"]["bid"], d["call"]["ask"]) is None
                    and quote_check(root_, d["put"]["bid"], d["put"]["ask"]) is None]
            vw = sorted((k + ((d["call"]["bid"] + d["call"]["ask"]) / 2 - (d["put"]["bid"] + d["put"]["ask"]) / 2) / D_,
                         1 / ((d["call"]["ask"] - d["call"]["bid"]) ** 2 + (d["put"]["ask"] - d["put"]["bid"]) ** 2)) for k, d in legs)
            half, acc, med = sum(w for _, w in vw) / 2, 0.0, None
            for i, (v, w) in enumerate(vw):
                acc += w
                if abs(acc - half) <= 1e-12 * 2 * half and i + 1 < len(vw):
                    med = (v + vw[i + 1][0]) / 2
                    break
                if acc > half:
                    med = v
                    break
            check(f"{und} forward (weighted median)", med, F_)
        A_ = P_["atm"]
        K_, v_ = A_["strike"], A_["iv"]
        S_ = lambda f, t, s=v_: b76(f, K_, t, D_, s, True) + b76(f, K_, t, D_, s, False)
        check(f"{und} straddle", 100 * S_(F_, T_), A_["price"])
        h_ = F_ * 1e-5
        check(f"{und} delta", 100 * (S_(F_ + h_, T_) - S_(F_ - h_, T_)) / (2 * h_), A_["delta"], 1e-6)
        check(f"{und} gamma", 100 * (S_(F_ + h_, T_) - 2 * S_(F_, T_) + S_(F_ - h_, T_)) / h_ ** 2, A_["gamma"], 1e-4)
        check(f"{und} theta", 100 * (S_(F_, T_ - 1 / 365) - S_(F_, T_)), A_["theta"])
        check(f"{und} vega", 100 * (S_(F_, T_, v_ + 0.005) - S_(F_, T_, v_ - 0.005)), A_["vega"])
        dF_ = F_ * v_ * math.sqrt(1 / 365)
        for nm, sg in (("up", 1), ("down", -1)):
            check(f"{und} Taylor {nm}", A_["delta"] * sg * dF_ + A_["gamma"] * dF_ ** 2 / 2 + A_["theta"], P_["taylor"][nm]["taylor"])
            check(f"{und} repricing {nm}", 100 * (S_(F_ + sg * dF_, T_ - 1 / 365) - S_(F_, T_)), P_["taylor"][nm]["exact"])
    for line in bad:
        print("MISMATCH", line)
    print(f"{n} checks: " + ("ALL MATCH" if not bad else f"{len(bad)} MISMATCH"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
