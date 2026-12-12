"""The Quant tab's Regime panel (studies/quant/v5.json "regime"): a 2-state Gaussian hidden Markov model on 5-minute
futures log returns. Plain Python, no I/O.

States are ordered by variance: 0 = calm, 1 = stormy. Parameters (pi0, A, mu_k, sd_k) are fitted by Baum-Welch (EM,
log-sum-exp throughout) on the sessions BEFORE the one shown; the returns are split into runs at every gap (a missing
bar, the daily break, a weekend) and each run starts from pi0. The page shows FILTERED probabilities only,
P(state_t | returns up to t), never smoothed ones (smoothing would use later bars). Across a gap of k bar steps the
filter applies A^k with no observation (for two states A^k = Pi + lam^k (I - Pi), Pi the stationary rows,
lam = a00 + a11 - 1; k capped at one day of steps).

Bayes after a big print (|r - mu_calm| > BIG sd_calm): the prior written down is the chance of a switch into stormy
before the print is seen, P(calm at t-1 | up to t-1) a_01; the posterior is
P(calm at t-1, stormy at t | up to t) = P(calm_{t-1}) a_01 f_1(r_t) / sum_ij P(i_{t-1}) a_ij f_j(r_t).
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Optional, Sequence

from gexsys import marketcal

from . import stats

BIG = 3.0                    # a big print: more than 3 calm standard deviations from the calm mean
MIN_TRAIN = 500              # single-step returns before the shown session
TRAIN_SESSIONS = 20          # the fit uses at most the last 20 sessions before the shown one
MAX_ITER = 300
TOL = 1e-9                   # stop when the log-likelihood gains less than TOL x |ll|
MAX_GAP_STEPS = 288          # a gap's A^k is capped at one day of 5-minute steps
WINDOW_DAYS = 40             # calendar days of bars looked at: 21 sessions with holidays to spare
LOG2PI = math.log(2 * math.pi)


def lse(a: float, b: float) -> float:
    m = a if a > b else b
    if m == -math.inf:
        return -math.inf
    return m + math.log(math.exp(a - m) + math.exp(b - m))


def logpdf(x: float, mu: float, sd: float) -> float:
    z = (x - mu) / sd
    return -0.5 * (LOG2PI + z * z) - math.log(sd)


def _log(a: float) -> float:
    return math.log(a) if a > 0 else -math.inf


def steps(closes: Sequence) -> list:
    """[(t, r, k, close)]: each close's log return against the close before it, k = bar steps between them
    (1 normally, more across a gap)."""
    out = []
    for (t0, c0, *_), (t1, c1, *_) in zip(closes, closes[1:]):
        if c0 > 0 and c1 > 0 and t1 > t0:
            out.append((t1, math.log(c1 / c0), max(1, round((t1 - t0) / stats.BAR_S)), c1))
    return out


def segments(obs: Sequence) -> list:
    """Runs of consecutive single-step returns: a gap (k > 1) ends a run, and its return is not used."""
    segs, cur = [], []
    for o in obs:
        if o[2] == 1:
            cur.append(o[1])
        elif cur:
            segs.append(cur)
            cur = []
    if cur:
        segs.append(cur)
    return segs


def stationary(A) -> tuple:
    p01, p10 = A[0][1], A[1][0]
    s = p01 + p10
    return (0.5, 0.5) if s <= 0 else (p10 / s, p01 / s)


def a_pow(A, k: int) -> list:
    k = min(k, MAX_GAP_STEPS)
    pi = stationary(A)
    lam = (A[0][0] + A[1][1] - 1) ** k
    return [[pi[j] + lam * ((1.0 if i == j else 0.0) - pi[j]) for j in range(2)] for i in range(2)]


def _fb(x: Sequence[float], lp0, lA, mu, sd):
    """Forward-backward in logs for one run: (log-likelihood, gamma[t][k], xi summed over t [i][j])."""
    n = len(x)
    le = [(logpdf(v, mu[0], sd[0]), logpdf(v, mu[1], sd[1])) for v in x]
    la = [None] * n
    la[0] = (lp0[0] + le[0][0], lp0[1] + le[0][1])
    for t in range(1, n):
        a0, a1 = la[t - 1]
        la[t] = (le[t][0] + lse(a0 + lA[0][0], a1 + lA[1][0]), le[t][1] + lse(a0 + lA[0][1], a1 + lA[1][1]))
    ll = lse(*la[-1])
    lb = [(0.0, 0.0)] * n
    for t in range(n - 2, -1, -1):
        b0 = le[t + 1][0] + lb[t + 1][0]
        b1 = le[t + 1][1] + lb[t + 1][1]
        lb[t] = (lse(lA[0][0] + b0, lA[0][1] + b1), lse(lA[1][0] + b0, lA[1][1] + b1))
    gam = [(math.exp(la[t][0] + lb[t][0] - ll), math.exp(la[t][1] + lb[t][1] - ll)) for t in range(n)]
    xi = [[0.0, 0.0], [0.0, 0.0]]
    for t in range(n - 1):
        for i in range(2):
            for j in range(2):
                xi[i][j] += math.exp(la[t][i] + lA[i][j] + le[t + 1][j] + lb[t + 1][j] - ll)
    return ll, gam, xi


def loglik(segs: Sequence[Sequence[float]], p: dict) -> float:
    """The model's log-likelihood of the runs (forward pass only)."""
    lA = [[_log(a) for a in row] for row in p["A"]]
    lp0 = [_log(a) for a in p["pi0"]]
    mu, sd = p["mu"], p["sd"]
    tot = 0.0
    for x in segs:
        a0, a1 = lp0[0] + logpdf(x[0], mu[0], sd[0]), lp0[1] + logpdf(x[0], mu[1], sd[1])
        for v in x[1:]:
            a0, a1 = (logpdf(v, mu[0], sd[0]) + lse(a0 + lA[0][0], a1 + lA[1][0]),
                      logpdf(v, mu[1], sd[1]) + lse(a0 + lA[0][1], a1 + lA[1][1]))
        tot += lse(a0, a1)
    return tot


def fit(segs: Sequence[Sequence[float]]) -> dict:
    """Baum-Welch from a fixed start (no random draws): means the pooled mean, sd 0.5x and 2x the pooled sd, stay 0.98,
    pi0 even. Each sd is floored at 1e-4 of the pooled sd (no state collapses onto one return)."""
    segs = [s for s in segs if s]
    allx = [v for s in segs for v in s]
    n = len(allx)
    if n < MIN_TRAIN:
        return {"status": "unavailable", "why": f"needs {MIN_TRAIN} five-minute returns before this session, has {n}"}
    m = sum(allx) / n
    s0 = math.sqrt(sum((x - m) ** 2 for x in allx) / n)
    if s0 <= 0:
        return {"status": "unavailable", "why": "no movement"}
    floor = 1e-4 * s0
    pi0, A, mu, sd = [0.5, 0.5], [[0.98, 0.02], [0.02, 0.98]], [m, m], [0.5 * s0, 2 * s0]
    prev, conv, it = -math.inf, False, 0
    for it in range(1, MAX_ITER + 1):
        lA = [[_log(a) for a in row] for row in A]
        lp0 = [_log(a) for a in pi0]
        ll, g0, xs, gams = 0.0, [0.0, 0.0], [[0.0, 0.0], [0.0, 0.0]], []
        for x in segs:
            l, gam, xi = _fb(x, lp0, lA, mu, sd)
            ll += l
            gams.append(gam)
            g0[0] += gam[0][0]
            g0[1] += gam[0][1]
            for i in range(2):
                for j in range(2):
                    xs[i][j] += xi[i][j]
        if ll - prev < TOL * abs(ll):
            conv = True
            break
        prev = ll
        w = [sum(g[k] for gam in gams for g in gam) for k in range(2)]
        pi0 = [g0[k] / len(segs) for k in range(2)]
        A = [[xs[i][j] / (xs[i][0] + xs[i][1]) if xs[i][0] + xs[i][1] > 0 else 0.5 for j in range(2)] for i in range(2)]
        mu = [sum(g[k] * v for x, gam in zip(segs, gams) for v, g in zip(x, gam)) / w[k] if w[k] > 0 else m
              for k in range(2)]
        sd = [max(floor, math.sqrt(sum(g[k] * (v - mu[k]) ** 2 for x, gam in zip(segs, gams) for v, g in zip(x, gam))
                                   / w[k])) if w[k] > 0 else s0 for k in range(2)]
    if sd[0] > sd[1]:                                   # order by variance: 0 = calm
        pi0, mu, sd = pi0[::-1], mu[::-1], sd[::-1]
        A = [[A[1][1], A[1][0]], [A[0][1], A[0][0]]]
    p = {"pi0": pi0, "A": A, "mu": mu, "sd": sd}
    return {"status": "ok", **p, "ll": loglik(segs, p), "n": n, "runs": len(segs), "iterations": it,
            "converged": conv}


def filtered(obs: Sequence, p: dict, start: Optional[tuple] = None) -> list:
    """[(t, P(stormy_t | up to t), switch, prior)] for each observation; switch/prior are the Bayes switch chance
    after this return and its prior (None across a gap). A gap of k steps applies A^k with no observation; a run of
    the training data's kind starts from pi0 after any gap longer than one day."""
    A, mu, sd = p["A"], p["mu"], p["sd"]
    f = list(start) if start else list(p["pi0"])
    out = []
    first = start is None
    for t, r, k, _c in obs:
        lead = first                                   # the very first return: no step before it
        if first:
            pred = list(p["pi0"])
            first = False
        else:
            M = A if k == 1 else a_pow(A, k)
            pred = [f[0] * M[0][0] + f[1] * M[1][0], f[0] * M[0][1] + f[1] * M[1][1]]
        le = [logpdf(r, mu[0], sd[0]), logpdf(r, mu[1], sd[1])]
        lj = [_log(pred[0]) + le[0], _log(pred[1]) + le[1]]
        z = lse(*lj)
        sw = prior = None
        if k == 1 and not lead:                        # the switch calm -> stormy at this step
            prior = f[0] * A[0][1]
            sw = math.exp(_log(prior) + le[1] - z) if prior > 0 else 0.0
        f = [math.exp(lj[0] - z), math.exp(lj[1] - z)]
        out.append((t, f[1], sw, prior))
    return out


def session_of(t: float):
    """The Globex session (its ET trading day) a bar closing at unix time t belongs to: the day whose
    globex_day window holds t, else None (a closed hour)."""
    d = datetime.fromtimestamp(t, timezone.utc).astimezone(marketcal.NY).date()
    nxt = d + timedelta(days=1)
    while not marketcal.is_trading_day(nxt):
        nxt += timedelta(days=1)
    for cand in (d, nxt):                              # the evening after 18:00 belongs to the next trading day
        if not marketcal.is_trading_day(cand):
            continue
        a, b = marketcal.globex_day(cand)
        if a.timestamp() < t <= b.timestamp():
            return cand
    return None


def regime(bars: Sequence, cache: Optional[dict] = None) -> dict:
    """The Regime panel from the kept 5-minute futures bars: fit on the sessions before the newest one, filter
    through the newest one. cache (a dict kept by the caller) holds the last fit, keyed by its exact training data,
    so the fit runs once a session, not every pass."""
    cl = stats.closes_in(bars, -math.inf, math.inf)
    obs = steps(cl)
    if not obs:
        return {"status": "unavailable", "why": "no five-minute bars"}
    obs = [o for o in obs if o[0] >= obs[-1][0] - WINDOW_DAYS * 86400]     # the bars only grow: keep what 20 sessions need
    tagged = [(o, session_of(o[0])) for o in obs]
    days = sorted({d for _, d in tagged if d})
    if not days:
        return {"status": "unavailable", "why": "no bars inside a session"}
    shown = days[-1]
    before = days[:-1][-TRAIN_SESSIONS:]
    train = [o for o, d in tagged if d in set(before)]
    segs = segments(train)
    key = (tuple(before), len(train), sum(o[1] for o in train), sum(o[0] for o in train))
    if cache is not None and cache.get("key") == key:
        fitd = cache["fit"]
    else:
        fitd = fit(segs)
        if cache is not None:
            cache.update(key=key, fit=fitd)
    if fitd["status"] != "ok":
        return {**fitd, "session": shown.isoformat()}
    per = {}
    for o, d in tagged:
        if d in set(before) and o[2] == 1:
            per[d] = per.get(d, 0) + 1
    partial = [d.isoformat() for d in before if per.get(d, 0) < 0.9 * max(per.values(), default=0)]
    begin = before[0]
    run = [o for o, d in tagged if d and d >= begin]   # filter from the training start (the same parameters)
    fl = filtered(run, fitd)
    today = [(o, x) for o, x in zip(run, fl) if session_of(o[0]) == shown]
    sd0, mu0 = fitd["sd"][0], fitd["mu"][0]
    ribbon = [[o[0], x[1]] for o, x in today]
    big = []
    for o, x in today:
        if o[2] == 1 and abs(o[1] - mu0) > BIG * sd0:
            big.append({"t": o[0], "r": o[1], "points": o[3] * (1 - math.exp(-o[1])), "z_calm": (o[1] - mu0) / sd0,
                        "prior": x[3], "posterior": x[2], "p_stormy": x[1]})
    last = today[-1] if today else None
    close = last[0][3] if last else None
    A = fitd["A"]
    return {"status": "ok", "session": shown.isoformat(), "roll_week": marketcal.roll_week(shown),
            "train": {"first": before[0].isoformat(), "last": before[-1].isoformat(), "sessions": len(before),
                      "n": fitd["n"], "runs": fitd["runs"], "partial": partial, "ll": fitd["ll"], "iterations": fitd["iterations"],
                      "converged": fitd["converged"]},
            "params": {"pi0": fitd["pi0"], "A": A, "mu": fitd["mu"], "sd": fitd["sd"],
                       "stay_bars": [1 / (1 - A[k][k]) if A[k][k] < 1 else None for k in range(2)],
                       "stationary": stationary(A)},
            "sd_points": [s * close for s in fitd["sd"]] if close else None,
            "now": {"t": last[0][0], "p_stormy": last[1][1]} if last else None,
            "ribbon": ribbon, "big": big, "big_threshold": BIG}
