"""Independent recount of the golden case (tests/fixtures/golden/chain.json).

Written from docs/METHODOLOGY.md only, plus the two passages METHODOLOGY 4a relies on for the ETF merge
(docs/DATA_PROVIDERS.md "How an ETF option joins the index chain", docs/LIMITATIONS.md item 11). The engine
(gexsys, gexpro, trackrecord), the tests and the other tools were neither read nor imported, and no app output
was looked at. Standard library only.

Reads  tests/fixtures/golden/chain.json    raw inputs: an SPX chain with two expirations, an SPY leg, a futures ref
Writes tests/fixtures/golden/expected.json every number at full float precision (only the futures levels are
                                           rounded, to the tick, as METHODOLOGY 11 says)

Usage: python tools/verify_golden.py [--chain PATH] [--out PATH]

Settings (the app's config for this case): positioning "conventional" (calls +1, puts -1), USD per 1% move,
0DTE included, max 45 DTE, zero-gamma grid +/-5% with 201 points, min_share 0.04, top_n 6, forward/parity math
off (each contract's own IV; BSM with the index's r and q for SPX; SPY valued in its own terms with SPY's q and
then expressed in SPX terms), market ES, futures tick 0.25, mapping "ratio".

Every point where the documentation is silent or ambiguous is listed in AMBIGUITIES and written to expected.json.
"""
import argparse
import json
import math
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

# ---- settings (METHODOLOGY section in brackets) ---------------------------------------------------------------
SIGN = {"C": 1.0, "P": -1.0}          # [3] conventional: dealers long calls, short puts
PCT = 0.01                            # [2] GEX_usd_per_1pct = base * S * S * 0.01
INCLUDE_0DTE = True                   # [6]
MAX_DTE = 45                          # [6]
GRID_PCT = 0.05                       # [7] g
GRID_STEPS = 201                      # [7]
MIN_PROFILE_COVERAGE = 0.80           # [7]
MIN_SHARE = 0.04                      # [8] concentrations
TOP_N = 6                             # [8]
WALL_SIDE_FILTER = True               # [8] default
NEAR_SPOT_PCT = 0.01                  # [8] near-spot concentration, +/-1% of S
EXTRA_WINDOW_PCT = 0.05               # [8 extras] volume and OI walls, +/-5% of S
RANKED_WINDOW_PCT = 0.06              # [8 extras] ranked tags R: within 6% of the reference
RANKED_N = {"call": 5, "put": 5, "abs": 3}   # R: C1-C5, P1-P5, Ab1-Ab3
REGIME_BAND = 0.05                    # [9]
ZG_BAND_PCT = 0.0015                  # [9]
MIN_T_SECONDS = 60.0                  # [4] T floor of one minute
YEAR_SECONDS = 365.0 * 86400.0        # [1] ACT/365
GROUP_TOL = 0.75                      # DATA_PROVIDERS: within 0.75 of the usual strike spacing
MARKET_OPEN = True                    # fixture "about": 11:00 AM ET, regular session (no marketcal import allowed)


AMBIGUITIES = [
    "Sec 4a / DATA_PROVIDERS ETF merge: 'the usual strike spacing' is not defined. Assumed: the median gap between "
    "adjacent distinct index strikes in the basket (here 50, so the grouping window is 37.5 points). With SPX's real "
    "5-point listing grid the window would be 3.75 and no SPY strike would group.",
    "Sec 4a: 'the nearest listed index strike' does not say listed in which expiration, nor how a tie between two "
    "index strikes is broken. Assumed: any index strike in the basket; a tie goes to the lower strike (no tie occurs here).",
    "Sec 4 / 4b: the risk-free rate for SPY is not in the fixture's etf block. Assumed the single GEX_RISK_FREE_RATE "
    "(the index block's 0.04) applies to SPY too; SPY uses its own dividend yield 0.012 (fixture), not the 1.3% default.",
    "Sec 1 / 4e: YEAR_SECONDS is named but not defined. Assumed ACT/365 from sec 1: 365 * 86400 s.",
    "Sec 2 / 4a: 'S' for an ETF row. Assumed per the task: gamma at SPY's own price 501.2 (per 1 SPY dollar) and "
    "exposure OI*Gamma*100*S_spy^2*0.01, which the 4a identity makes equal to the converted contract's "
    "(OI/r)*Gamma(rS,rK)*100*(rS)^2*0.01 (checked to 1e-12 below). On the zero-gamma grid an index price P means "
    "SPY at P/r.",
    "Sec 7: the grid points are not spelled out. Assumed P_i = S(1-g) + (S(1+g)-S(1-g)) * i/(steps-1), i = 0..200 "
    "(step 2.5 here). A grid value exactly 0 counts as a crossing at that point; a tie in distance to S goes to the "
    "lower crossing.",
    "Sec 8: walls, max +/-GEX, abs gamma, concentrations, gamma-weighted distance and near-spot concentration are "
    "'by strike': assumed the grouped strike (4a says ETF strikes are grouped 'when levels, walls and max-pain "
    "candidates are built'). Exact converted strikes are used for the BSM math and for the expected-move ATM search "
    "(sec 8 says 'a QQQ strike x the ratio').",
    "Sec 8 Near-spot concentration: 'within +/-1% of S' does not say whether the edge counts. Here two strikes sit "
    "exactly on the edges (4950 = S*0.99, 5050 = S*1.01), so this decides the answer: inclusive (|K-S| <= 0.01*S, "
    "assumed) gives 1.0; exclusive would count only strike 5000. With exact SPY strikes instead of grouped ones, "
    "SPY 495 (4938.15) would fall outside.",
    "Sec 8 Concentrations: the output order is not documented. Assumed |net| descending (top_n implies a ranking); "
    "share = |net_k| / sum_k |net_k| over every grouped strike in the basket; sign written as +1 / -1.",
    "Sec 8 Call wall 'oi': assumed the call OI at that grouped strike in index-contract units (SPY OI / r included, "
    "DATA_PROVIDERS: 'Walls ... in index-contract units'). Same for the put wall.",
    "Sec 8 extras Ranked tags: 'one band width (gexsys/ladder.py band_width)' is not defined in the docs, so the "
    "merge rule cannot be applied from documentation. Assumed the band width is below this fixture's 50-point strike "
    "spacing, so no strike merges. If band_width >= 50, adjacent strikes would merge and C/P/Ab values would differ. "
    "The ranked 'share' is not defined either: assumed C and P: |net_k| / sum of |net| over the window's strikes; "
    "Ab: total gamma_k / sum of total gamma over the window's strikes. Values: C and P signed net, Ab total gamma.",
    "Sec 8 Expected move: a tie in distance to S between two ATM strikes is not resolved (assumed lower). "
    "'straddle_mid_points' is null: the fixture has no bid/ask. 'the mean of every IV at that strike' assumed to be "
    "the plain mean over every contract (all roots, both types) whose exact index-term strike equals the ATM strike.",
    "Sec 8 extras Daily expected move, market open: 'w(next session) - w(today)' needs an expiration on the next "
    "session (Wed 21 Oct); the fixture has none (only today, A, and Fri 23 Oct, B). The 'No daily expirations' "
    "rule (w(first) / sessions until it) is for a basket without dailies, which this is not. Assumed the forward "
    "variance between today's expiry and the next expiry, per session: V = (w(B) - w(A)) / 3 (Wed, Thu, Fri). "
    "Alternatives give different numbers (see daily_expected_move.alternatives).",
    "Sec 8 extras Daily/weekly expected move: 'S' in 'anchor +/- S*sqrt(V)' assumed to be the index spot (5000), "
    "and w(e) uses IV_atm(e) from the sec 8 Expected move ATM rule applied to expiration e (both a call and a put "
    "with IV, closest to S); T(e) from the quote time (asof).",
    "Sec 8 extras Expected-move anchor: the previous session close is needed during RTH, and the fixture does not "
    "carry one. The anchor is written as null with that reason; only the half-widths (points) are computed.",
    "Sec 8 extras Weekly expected move: 'this week's last expiration' assumed to mean the last basket expiration "
    "whose ET date falls in the same Monday-Friday week as asof (B, Fri 23 Oct). During RTH V_w = V_daily + "
    "w(B) - w(A), floored at V_daily.",
    "Sec 8 extras Volume and OI walls: 'within +/-5% of S' assumed inclusive, by grouped strike, with SPY volume and "
    "OI divided by r (DATA_PROVIDERS: 'open interest and volume / r'). 'Raw' OI read as raw OI (not gamma-weighted), "
    "still in index-contract units. No side filter (none is documented for these walls).",
    "Sec 8 extras Max pain: 'max-pain candidates' are grouped (4a), but the payoff strike K for an SPY row is not "
    "stated. Assumed candidates K* = that expiration's grouped strikes; payoff uses the exact converted strike K*r "
    "and OI/r (4a: exact strikes 'for the math'). The alternative (payoff at the grouped strike) is written beside "
    "it. A tie goes to the lower strike.",
    "Sec 8 extras 0DTE / next-expiration levels: assumed the same grid (+/-5% of the spot, 201 points), the same "
    "side-filtered wall rule and grouping, on the nearest expiration's contracts only. Label '0DTE' because "
    "expiration A's ET date equals asof's ET date.",
    "Sec 9 Regime: 'S within 0.15% of the zero-gamma estimate' does not say 0.15% of what. Assumed |S - ZG| <= "
    "0.0015 * S, inclusive. The |net|/gross test is strict (< 5%).",
    "Sec 11 Mapping: the rounding rule to the tick (ties) is not stated. Assumed round half up: floor(x/tick + 0.5) "
    "* tick. max_skew_s has no documented value; F and U are both stamped 15:00:00 UTC here, so skew is 0 s.",
    "Sec 6: DTE is not defined in days of which calendar. Assumed the ET calendar date of the expiry minus the ET date "
    "of asof (A = 0, B = 3).",
]


def norm_pdf(x):
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def bsm_gamma(S, K, T, sigma, r, q):
    """METHODOLOGY 4: Gamma = e^{-qT} phi(d1) / (S sigma sqrt T), d1 of BSM with continuous dividend yield q."""
    vt = sigma * math.sqrt(T)
    d1 = (math.log(S / K) + (r - q + 0.5 * sigma * sigma) * T) / vt
    return math.exp(-q * T) * norm_pdf(d1) / (S * vt)


def parse_t(s):
    return datetime.fromisoformat(s)


def fkey(k):
    k = float(k)
    return str(int(k)) if k.is_integer() else repr(k)


def median(xs):
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n % 2 else 0.5 * (xs[n // 2 - 1] + xs[n // 2])


def argbest(items, key_value, better):
    """items: list of (strike, value). Returns the strike with the best value; ties go to the lower strike."""
    best = None
    for k, v in sorted(items):
        if best is None or better(v, best[1]):
            best = (k, v)
    return best


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)
    ap = argparse.ArgumentParser()
    ap.add_argument("--chain", default=os.path.join(root, "tests", "fixtures", "golden", "chain.json"))
    ap.add_argument("--out", default=os.path.join(root, "tests", "fixtures", "golden", "expected.json"))
    args = ap.parse_args()

    with open(args.chain, encoding="utf-8") as fh:
        raw = json.load(fh)

    asof = parse_t(raw["asof"])
    idx = raw["index"]
    etf = raw["etf"]
    S = float(idx["spot"])
    r_rate = float(idx["rate"])
    q_idx = float(idx["div_yield"])
    S_etf = float(etf["spot"])
    q_etf = float(etf["div_yield"])
    ratio = S / S_etf                                   # 4a: the index price over the ETF price
    exp_times = {k: parse_t(v) for k, v in raw["expirations"].items()}

    # ---- expiration basket (sec 6) ----
    asof_et_date = asof.astimezone(ET).date()
    basket = {}
    for k, t in exp_times.items():
        secs = (t - asof).total_seconds()
        dte = (t.astimezone(ET).date() - asof_et_date).days
        if secs <= 0:
            continue
        if dte > MAX_DTE:
            continue
        if dte == 0 and not INCLUDE_0DTE:
            continue
        basket[k] = {"secs": secs, "dte": dte, "T": max(secs, MIN_T_SECONDS) / YEAR_SECONDS}

    # ---- contracts ----
    rows = []
    for c in raw["contracts"]:
        if c["exp"] not in basket:
            continue
        is_etf = c["root"] == etf["symbol"]
        T = basket[c["exp"]]["T"]
        iv = float(c["iv"])
        assert 0.0 < iv <= 5.0
        K = float(c["strike"])
        oi = float(c["oi"])
        M = float(etf["multiplier"] if is_etf else idx["multiplier"])
        S_own = S_etf if is_etf else S
        q = q_etf if is_etf else q_idx
        s = SIGN[c["type"]]
        g = bsm_gamma(S_own, K, T, iv, r_rate, q)
        expo = s * oi * g * M * S_own * S_own * PCT
        row = {
            "key": "%s %s %s %s" % (c["root"], c["exp"], c["type"], fkey(K)),
            "root": c["root"], "exp": c["exp"], "type": c["type"], "is_etf": is_etf,
            "K": K, "K_idx": K * ratio if is_etf else K,
            "oi": oi, "oi_idx": oi / ratio if is_etf else oi,
            "vol": float(c["volume"]), "vol_idx": float(c["volume"]) / ratio if is_etf else float(c["volume"]),
            "iv": iv, "T": T, "M": M, "q": q, "sign": s, "S_own": S_own,
            "gamma": g, "exposure": expo,
        }
        if is_etf:
            # 4a identity: the converted contract carries exactly the ETF option's dollar gamma.
            g_conv = bsm_gamma(ratio * S_etf, K * ratio, T, iv, r_rate, q)
            e_conv = s * (oi / ratio) * g_conv * M * (ratio * S_etf) ** 2 * PCT
            assert abs(e_conv - expo) <= 1e-12 * abs(expo), (e_conv, expo)
            row["exposure_index_terms_check"] = e_conv
        rows.append(row)

    # ---- grouping of ETF strikes onto listed index strikes (4a, DATA_PROVIDERS) ----
    index_strikes = sorted({r["K"] for r in rows if not r["is_etf"]})
    gaps = [b - a for a, b in zip(index_strikes, index_strikes[1:])]
    spacing = median(gaps) if gaps else None
    for r in rows:
        if not r["is_etf"]:
            r["G"] = r["K"]
            continue
        x = r["K_idx"]
        near = min(index_strikes, key=lambda k: (abs(k - x), k)) if index_strikes else None
        if near is not None and spacing is not None and abs(near - x) <= GROUP_TOL * spacing:
            r["G"] = near
        else:
            r["G"] = x

    def by_strike(rs):
        out = {}
        for r in rs:
            d = out.setdefault(r["G"], {"call": 0.0, "put": 0.0, "net": 0.0, "abs": 0.0,
                                         "call_oi": 0.0, "put_oi": 0.0, "call_vol": 0.0, "put_vol": 0.0})
            if r["type"] == "C":
                d["call"] += r["exposure"]
                d["call_oi"] += r["oi_idx"]
                d["call_vol"] += r["vol_idx"]
            else:
                d["put"] += r["exposure"]
                d["put_oi"] += r["oi_idx"]
                d["put_vol"] += r["vol_idx"]
            d["net"] += r["exposure"]
            d["abs"] += abs(r["exposure"])
        return out

    def net_at(P, rs):
        tot = 0.0
        for r in rs:
            if r["is_etf"]:
                p = P / ratio                        # SPY valued in its own terms at the index price P
            else:
                p = P
            g = bsm_gamma(p, r["K"], r["T"], r["iv"], r_rate, r["q"])
            tot += r["sign"] * r["oi"] * g * r["M"] * p * p * PCT
        return tot

    def zero_gamma(rs):
        gross = sum(abs(r["exposure"]) for r in rs)
        cov = sum(abs(r["exposure"]) for r in rs if r["iv"] > 0) / gross if gross else 0.0
        if cov < MIN_PROFILE_COVERAGE:
            return {"price": None, "status": "UNAVAILABLE", "crossings": [], "coverage": cov}
        lo, hi = S * (1.0 - GRID_PCT), S * (1.0 + GRID_PCT)
        grid = [lo + (hi - lo) * i / (GRID_STEPS - 1) for i in range(GRID_STEPS)]
        vals = [net_at(P, rs) for P in grid]
        cross = []
        for i in range(GRID_STEPS - 1):
            a, b = vals[i], vals[i + 1]
            if a == 0.0:
                cross.append(grid[i])
            elif a * b < 0.0:
                cross.append(grid[i] + (grid[i + 1] - grid[i]) * (-a) / (b - a))
        if vals[-1] == 0.0:
            cross.append(grid[-1])
        if not cross:
            return {"price": None, "status": "NO CROSSING", "crossings": [], "coverage": cov}
        best = min(cross, key=lambda x: (abs(x - S), x))
        return {"price": best, "status": "OK", "crossings": cross, "coverage": cov}

    def walls(bs):
        calls = [(k, abs(d["call"])) for k, d in bs.items()
                 if (k >= S or not WALL_SIDE_FILTER) and d["call"] != 0.0]
        puts = [(k, abs(d["put"])) for k, d in bs.items()
                if (k <= S or not WALL_SIDE_FILTER) and d["put"] != 0.0]
        cw = argbest(calls, None, lambda v, b: v > b)
        pw = argbest(puts, None, lambda v, b: v > b)
        return ({"price": cw[0], "value": cw[1], "oi": bs[cw[0]]["call_oi"]} if cw else None,
                {"price": pw[0], "value": pw[1], "oi": bs[pw[0]]["put_oi"]} if pw else None)

    bs = by_strike(rows)
    net = sum(r["exposure"] for r in rows)
    gross = sum(abs(r["exposure"]) for r in rows)
    call_total = sum(r["exposure"] for r in rows if r["type"] == "C")
    put_total = sum(r["exposure"] for r in rows if r["type"] == "P")

    zg = zero_gamma(rows)
    cw, pw = walls(bs)
    pos = argbest([(k, d["net"]) for k, d in bs.items() if d["net"] > 0], None, lambda v, b: v > b)
    neg = argbest([(k, d["net"]) for k, d in bs.items() if d["net"] < 0], None, lambda v, b: v < b)
    absg = argbest([(k, d["abs"]) for k, d in bs.items()], None, lambda v, b: v > b)

    # ---- regime (sec 9) ----
    if gross == 0 or abs(net) / gross < REGIME_BAND:
        regime = "INDETERMINATE"
    elif zg["price"] is not None and abs(S - zg["price"]) <= ZG_BAND_PCT * S:
        regime = "INDETERMINATE"
    else:
        regime = "POSITIVE" if net > 0 else "NEGATIVE"

    # ---- concentrations (sec 8) ----
    sum_abs_net = sum(abs(d["net"]) for d in bs.values())
    conc = []
    for k, d in bs.items():
        share = abs(d["net"]) / sum_abs_net if sum_abs_net else 0.0
        if share >= MIN_SHARE:
            conc.append({"price": k, "net": d["net"], "share": share, "sign": 1 if d["net"] > 0 else -1})
    conc.sort(key=lambda e: (-abs(e["net"]), e["price"]))
    conc = conc[:TOP_N]

    # ---- ranked tags R (sec 8 extras), no merging (band width undefined: see AMBIGUITIES) ----
    win = {k: d for k, d in bs.items() if abs(k - S) <= RANKED_WINDOW_PCT * S}
    w_abs_net = sum(abs(d["net"]) for d in win.values())
    w_abs = sum(d["abs"] for d in win.values())
    c_list = sorted([(k, d["net"]) for k, d in win.items() if d["net"] > 0], key=lambda e: (-e[1], e[0]))
    p_list = sorted([(k, d["net"]) for k, d in win.items() if d["net"] < 0], key=lambda e: (e[1], e[0]))
    a_list = sorted([(k, d["abs"]) for k, d in win.items()], key=lambda e: (-e[1], e[0]))
    ranked = {
        "call": [{"price": k, "value": v, "share": abs(v) / w_abs_net} for k, v in c_list[:RANKED_N["call"]]],
        "put": [{"price": k, "value": v, "share": abs(v) / w_abs_net} for k, v in p_list[:RANKED_N["put"]]],
        "abs": [{"price": k, "value": v, "share": v / w_abs} for k, v in a_list[:RANKED_N["abs"]]],
    }

    # ---- expected move (sec 8) ----
    exps_sorted = sorted(basket, key=lambda e: exp_times[e])

    def atm(exp_key):
        at = {}
        for r in rows:
            if r["exp"] != exp_key:
                continue
            d = at.setdefault(r["K_idx"], {"C": [], "P": [], "all": []})
            d[r["type"]].append(r["iv"])
            d["all"].append(r["iv"])
        cands = [k for k, d in at.items() if d["C"] and d["P"]]
        if not cands:
            return None, None
        k = min(cands, key=lambda x: (abs(x - S), x))
        ivs = at[k]["all"]
        return k, sum(ivs) / len(ivs)

    near_exp = exps_sorted[0]
    k_atm, iv_atm = atm(near_exp)
    T_near = basket[near_exp]["T"]
    em = {
        "expiration": near_exp,
        "expiration_time": exp_times[near_exp].isoformat(),
        "atm_strike": k_atm,
        "t_years": T_near,
        "atm_iv": iv_atm,
        "one_sigma_points": S * iv_atm * math.sqrt(T_near),
        "straddle_mid_points": None,
        "straddle_note": "unavailable: the fixture has no bid/ask",
    }

    # ---- gamma-weighted distance, near-spot concentration (sec 8) ----
    gwd = sum(abs(d["net"]) * abs(k - S) for k, d in bs.items()) / sum_abs_net
    near_gross = sum(d["abs"] for k, d in bs.items() if abs(k - S) <= NEAR_SPOT_PCT * S)
    near_spot = near_gross / gross

    # ---- nearest expiration levels (sec 8 extras) ----
    rows_n = [r for r in rows if r["exp"] == near_exp]
    bs_n = by_strike(rows_n)
    zg_n = zero_gamma(rows_n)
    cw_n, pw_n = walls(bs_n)
    exp_et = exp_times[near_exp].astimezone(ET)
    label = "0DTE" if exp_et.date() == asof_et_date else "next %s" % exp_et.strftime("%m-%d")
    nearest = {
        "expiration": near_exp,
        "zero_gamma": zg_n["price"], "zero_gamma_status": zg_n["status"], "zero_gamma_crossings": zg_n["crossings"],
        "call_wall": cw_n, "put_wall": pw_n,
        "net": sum(r["exposure"] for r in rows_n),
        "label": label,
    }

    # ---- volume and OI walls (sec 8 extras) ----
    in5 = {k: d for k, d in bs.items() if abs(k - S) <= EXTRA_WINDOW_PCT * S}
    vcw = argbest([(k, d["call_vol"]) for k, d in in5.items()], None, lambda v, b: v > b)
    vpw = argbest([(k, d["put_vol"]) for k, d in in5.items()], None, lambda v, b: v > b)
    ocw = argbest([(k, d["call_oi"]) for k, d in in5.items()], None, lambda v, b: v > b)
    opw = argbest([(k, d["put_oi"]) for k, d in in5.items()], None, lambda v, b: v > b)

    # ---- max pain per expiration (sec 8 extras) ----
    max_pain = {}
    for e in exps_sorted:
        rs = [r for r in rows if r["exp"] == e]
        cands = sorted({r["G"] for r in rs})

        def pain(ks, field):
            tot = 0.0
            for r in rs:
                kk = r[field]
                if r["type"] == "C":
                    tot += r["oi_idx"] * max(0.0, ks - kk)
                else:
                    tot += r["oi_idx"] * max(0.0, kk - ks)
            return tot

        main_ = argbest([(k, pain(k, "K_idx")) for k in cands], None, lambda v, b: v < b)
        alt = argbest([(k, pain(k, "G")) for k in cands], None, lambda v, b: v < b)
        max_pain[e] = {"price": main_[0], "pain": main_[1],
                       "pain_by_candidate": {fkey(k): pain(k, "K_idx") for k in cands},
                       "alt_payoff_at_grouped_strike": {"price": alt[0], "pain": alt[1]}}

    # ---- daily and weekly expected moves (sec 8 extras) ----
    w = {}
    atm_by_exp = {}
    for e in exps_sorted:
        k_e, iv_e = atm(e)
        atm_by_exp[e] = {"atm_strike": k_e, "atm_iv": iv_e, "T": basket[e]["T"]}
        w[e] = iv_e * iv_e * basket[e]["T"]
    today = [e for e in exps_sorted if exp_times[e].astimezone(ET).date() == asof_et_date]
    later = [e for e in exps_sorted if exp_times[e].astimezone(ET).date() > asof_et_date]

    def weekdays_after(d0, d1):
        n, d = 0, d0
        while d < d1:
            d += timedelta(days=1)
            if d.weekday() < 5:
                n += 1
        return n

    daily = {"anchor": None, "anchor_note": "unavailable: the fixture has no previous session close"}
    if MARKET_OPEN and today and later:
        e_t, e_n = today[0], later[0]
        n_sess = weekdays_after(asof_et_date, exp_times[e_n].astimezone(ET).date())
        if n_sess == 1:
            V_d = w[e_n] - w[e_t]
            rule = "w(next session) - w(today)"
        else:
            V_d = (w[e_n] - w[e_t]) / n_sess
            rule = "(w(%s) - w(%s)) / %d sessions (no expiration on the next session)" % (e_n, e_t, n_sess)
        n_until_first = n_sess
        daily.update({
            "variance": V_d, "points": S * math.sqrt(V_d), "rule": rule,
            "alternatives": {
                "w(B)/sessions_after_today(3)": S * math.sqrt(w[e_n] / n_until_first),
                "w(B)/sessions_incl_today(4)": S * math.sqrt(w[e_n] / (n_until_first + 1)),
                "w(B)-w(A) (whole span as one session)": S * math.sqrt(w[e_n] - w[e_t]),
            },
        })
        wk_start = asof_et_date - timedelta(days=asof_et_date.weekday())
        wk_end = wk_start + timedelta(days=4)
        in_week = [e for e in exps_sorted if wk_start <= exp_times[e].astimezone(ET).date() <= wk_end]
        e_w = in_week[-1]
        V_w = max(V_d, V_d + w[e_w] - w[e_t])
        weekly = {"anchor": None, "anchor_note": daily["anchor_note"], "variance": V_w,
                  "points": S * math.sqrt(V_w), "expiration": e_w,
                  "rule": "V_daily + w(%s) - w(%s), floored at V_daily" % (e_w, e_t)}
    else:
        raise SystemExit("only the RTH case with a 0DTE expiry is implemented for this fixture")
    daily["w"] = w
    daily["atm_by_expiration"] = atm_by_exp

    # ---- mapping to futures (sec 11, ratio) ----
    fut = raw["futures_ref"]
    F = float(fut["price"])
    tick = float(fut["tick"])
    skew_s = abs((parse_t(fut["time"]) - parse_t(idx["spot_time"])).total_seconds())
    factor = F / S

    def to_fut(L):
        if L is None:
            return None
        return math.floor(L * factor / tick + 0.5) * tick

    mapping = {
        "method": "ratio", "factor": factor, "skew_s": skew_s,
        "zero_gamma": to_fut(zg["price"]), "zero_gamma_unrounded": None if zg["price"] is None else zg["price"] * factor,
        "call_wall": to_fut(cw["price"] if cw else None),
        "put_wall": to_fut(pw["price"] if pw else None),
    }

    # ---- output ----
    per_contract = {}
    for r in rows:
        d = {"T_years": r["T"], "dte": basket[r["exp"]]["dte"], "sign": r["sign"], "S_own": r["S_own"], "q": r["q"],
             "iv": r["iv"], "gamma": r["gamma"], "exposure": r["exposure"]}
        if r["is_etf"]:
            d.update({"converted_strike": r["K_idx"], "grouping_strike": r["G"], "oi_index_units": r["oi_idx"],
                      "volume_index_units": r["vol_idx"]})
        per_contract[r["key"]] = d

    out = {
        "about": "Independent recount of tests/fixtures/golden/chain.json by tools/verify_golden.py, from "
                 "docs/METHODOLOGY.md only. Units: exposure in USD per 1% move; prices in SPX points.",
        "asof": raw["asof"],
        "ratio_index_over_etf": ratio,
        "strike_spacing_for_grouping": spacing,
        "per_contract": per_contract,
        "by_strike": {fkey(k): {"call": d["call"], "put": d["put"], "net": d["net"]} for k, d in sorted(bs.items())},
        "by_strike_detail": {fkey(k): d for k, d in sorted(bs.items())},
        "net": net, "gross": gross, "call_total": call_total, "put_total": put_total,
        "zero_gamma": zg["price"], "zero_gamma_status": zg["status"], "zero_gamma_crossings": zg["crossings"],
        "profile_coverage": zg["coverage"],
        "call_wall": cw, "put_wall": pw,
        "max_positive": {"price": pos[0], "value": pos[1]} if pos else None,
        "max_negative": {"price": neg[0], "value": neg[1]} if neg else None,
        "abs_gamma": {"price": absg[0], "value": absg[1]} if absg else None,
        "regime": regime, "net_over_gross": net / gross,
        "concentrations": conc,
        "ranked": ranked,
        "expected_move": em,
        "gamma_weighted_distance": gwd,
        "near_spot_concentration": near_spot,
        "nearest_expiry": nearest,
        "volume_walls": {"call": {"price": vcw[0], "value": vcw[1]}, "put": {"price": vpw[0], "value": vpw[1]}},
        "oi_walls": {"call": {"price": ocw[0], "value": ocw[1]}, "put": {"price": opw[0], "value": opw[1]}},
        "max_pain": max_pain,
        "daily_expected_move": daily,
        "weekly_expected_move": weekly,
        "mapping": mapping,
        "ambiguities": AMBIGUITIES,
    }
    with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(out, fh, indent=1)
        fh.write("\n")
    print("wrote", args.out)


if __name__ == "__main__":
    main()
