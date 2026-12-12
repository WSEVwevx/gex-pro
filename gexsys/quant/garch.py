"""GARCH(1,1) with Student-t errors, fitted by maximum likelihood in plain Python (studies/quant/v1.json "garch").

Model, on daily log returns r_t (decimals), eps_t = r_t - mean(r) (the mean is fixed first: a two-step fit):
    h_t = omega + alpha * eps_{t-1}^2 + beta * h_{t-1},   h_0 = the sample variance of eps
    eps_t / sqrt(h_t) ~ standardized Student-t with nu > 2 degrees of freedom (variance 1)
    log-likelihood = sum_t [ lnG((nu+1)/2) - lnG(nu/2) - 0.5 ln(pi (nu-2)) - 0.5 ln h_t
                             - (nu+1)/2 ln(1 + eps_t^2 / (h_t (nu-2))) ]
Constraints by construction: omega > 0, alpha, beta > 0, alpha + beta < 1, nu > 2.1 (omega = e^a, (alpha, beta) =
(e^x, e^y) / (1 + e^x + e^y), nu = 2.1 + e^u). omega is estimated, not targeted to the sample variance.
The optimizer is Nelder-Mead, restarted from its best point until a restart gains less than 1e-9; the fit is called
converged when the numerical gradient of the log-likelihood in those coordinates is below GRAD_TOL.
Forecast: next session's variance h_{T+1} = omega + alpha eps_T^2 + beta h_T; long-run variance omega / (1 - a - b).
"""
from __future__ import annotations

import math
from typing import Optional, Sequence

MIN_N = 500
GRAD_TOL = 1e-3
SCALE = 100.0                   # fitted on percent returns for conditioning; results converted back to decimals


def _unpack(th):
    a, x, y, u = th
    ex, ey = math.exp(x), math.exp(y)
    den = 1.0 + ex + ey
    return math.exp(a), ex / den, ey / den, 2.1 + math.exp(min(u, 6.2))


def _nll(th, eps, h0):
    try:
        w, al, be, nu = _unpack(th)
    except OverflowError:
        return math.inf
    c = math.lgamma((nu + 1) / 2) - math.lgamma(nu / 2) - 0.5 * math.log(math.pi * (nu - 2))
    k = (nu + 1) / 2
    h, prev, ll = h0, None, 0.0
    for e in eps:
        if prev is not None:
            h = w + al * prev * prev + be * h
        if h <= 0:
            return math.inf
        ll += c - 0.5 * math.log(h) - k * math.log1p(e * e / (h * (nu - 2)))
        prev = e
    return -ll


def nelder_mead(f, x0, step=0.5, iters=4000, ftol=1e-12):
    n = len(x0)
    pts = [list(x0)] + [[x0[j] + (step if j == i else 0.0) for j in range(n)] for i in range(n)]
    vals = [f(p) for p in pts]
    it = 0
    for it in range(iters):
        order = sorted(range(n + 1), key=lambda i: vals[i])
        pts, vals = [pts[i] for i in order], [vals[i] for i in order]
        if abs(vals[-1] - vals[0]) <= ftol * (abs(vals[0]) + 1e-30) and \
                max(abs(pts[-1][j] - pts[0][j]) for j in range(n)) < 1e-9:
            break
        cen = [sum(p[j] for p in pts[:-1]) / n for j in range(n)]
        refl = [cen[j] + (cen[j] - pts[-1][j]) for j in range(n)]
        fr = f(refl)
        if fr < vals[0]:
            exp_ = [cen[j] + 2 * (cen[j] - pts[-1][j]) for j in range(n)]
            fe = f(exp_)
            pts[-1], vals[-1] = (exp_, fe) if fe < fr else (refl, fr)
        elif fr < vals[-2]:
            pts[-1], vals[-1] = refl, fr
        else:
            outside = fr < vals[-1]                     # contract toward the reflected point, else toward the worst
            tgt = refl if outside else pts[-1]
            con = [cen[j] + 0.5 * (tgt[j] - cen[j]) for j in range(n)]
            fc = f(con)
            if fc <= (fr if outside else vals[-1]) and fc < vals[-1]:
                pts[-1], vals[-1] = con, fc
            else:
                for i in range(1, n + 1):
                    pts[i] = [pts[0][j] + 0.5 * (pts[i][j] - pts[0][j]) for j in range(n)]
                    vals[i] = f(pts[i])
    best = min(range(n + 1), key=lambda i: vals[i])
    return pts[best], vals[best], it + 1


def _grad(f, x, h=1e-5):
    g = []
    for i in range(len(x)):
        up = list(x); up[i] += h
        dn = list(x); dn[i] -= h
        g.append((f(up) - f(dn)) / (2 * h))
    return g


def fit(returns: Sequence[float]) -> dict:
    """{"status": "ok", omega, alpha, beta, nu, ll, next_var, longrun_var, ...} in decimal units, or
    {"status": "unavailable" | "fit failed", "why": ...}."""
    r = [float(x) for x in returns if x is not None and math.isfinite(x)]
    n = len(r)
    if n < MIN_N:
        return {"status": "unavailable", "why": f"{n} daily returns; the fit needs at least {MIN_N}", "n": n}
    mu = sum(r) / n
    eps = [(x - mu) * SCALE for x in r]
    h0 = sum(e * e for e in eps) / n
    if h0 <= 0:
        return {"status": "unavailable", "why": "no movement in the returns", "n": n}
    f = lambda th: _nll(th, eps, h0)
    a0 = math.log(h0 * (1 - 0.08 - 0.90))
    x = [a0, math.log(0.08 / 0.02), math.log(0.90 / 0.02), math.log(8.0 - 2.1)]
    best, fx, iters = nelder_mead(f, x)
    for _ in range(8):                                   # restarts: a fresh simplex around the best point
        nb, nf, k = nelder_mead(f, best, step=0.1)
        iters += k
        gain = fx - nf
        if nf < fx:
            best, fx = nb, nf
        if gain < 1e-9:
            break
    if not math.isfinite(fx):
        return {"status": "fit failed", "why": "the likelihood could not be evaluated", "n": n}
    g = _grad(f, best)
    gnorm = math.sqrt(sum(v * v for v in g))
    w, al, be, nu = _unpack(best)
    if gnorm > GRAD_TOL:
        return {"status": "fit failed", "why": f"the optimizer did not settle (gradient {gnorm:.2g})", "n": n}
    # back to decimals: h scales by SCALE^2; each observation's log-density gains ln(SCALE)
    s2 = SCALE * SCALE
    h, prev = h0, None
    for e in eps:
        if prev is not None:
            h = w + al * prev * prev + be * h
        prev = e
    nxt = (w + al * eps[-1] ** 2 + be * h) / s2
    ll = -fx + n * math.log(SCALE)
    return {"status": "ok", "n": n, "mean": mu, "omega": w / s2, "alpha": al, "beta": be, "nu": nu,
            "persistence": al + be, "ll": ll, "next_var": nxt, "longrun_var": (w / s2) / (1 - al - be),
            "half_life_days": math.log(0.5) / math.log(al + be) if 0 < al + be < 1 else None,
            "iterations": iters, "grad_norm": gnorm}


def loglik(returns: Sequence[float], omega: float, alpha: float, beta: float, nu: float) -> Optional[float]:
    """The log-likelihood (decimal returns) at given parameters: what the verifier recomputes."""
    r = list(returns)
    if not r:
        return None
    mu = sum(r) / len(r)
    eps = [x - mu for x in r]
    h = sum(e * e for e in eps) / len(eps)
    c = math.lgamma((nu + 1) / 2) - math.lgamma(nu / 2) - 0.5 * math.log(math.pi * (nu - 2))
    ll, prev = 0.0, None
    for e in eps:
        if prev is not None:
            h = omega + alpha * prev * prev + beta * h
        ll += c - 0.5 * math.log(h) - (nu + 1) / 2 * math.log1p(e * e / (h * (nu - 2)))
        prev = e
    return ll
