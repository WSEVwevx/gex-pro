"""The Quant tab's statistics, in plain Python (no numpy): the samples are small and this runs everywhere, CI included.

Every function takes plain lists and returns plain numbers, or None when the input cannot give an honest answer
(too few points, no movement). Definitions and units: studies/quant/v1.json and docs/METHODOLOGY.md (Quant tab).
"""
from __future__ import annotations

import math
from typing import Optional, Sequence

BAR_S = 300                    # 5-minute bars
MAX_GAP_S = 600                # two closes further apart than this are not one return (a session break, a hole)
PARKINSON_K = 1.0 / (4.0 * math.log(2.0))


def ncdf(x: float) -> float:
    """Standard normal CDF through erfc: accurate in the tails (1 - cdf is never computed by subtraction)."""
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


def npdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def wilson(k: int, n: int, z: float = 1.959963984540054) -> Optional[tuple]:
    """Wilson score interval for k successes in n (the same formula as trackrecord/score.py, unrounded)."""
    if n <= 0:
        return None
    p = k / n
    den = 1.0 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (max(0.0, mid - half), min(1.0, mid + half))


def closes_in(bars: Sequence, start: float, end: float) -> list:
    """[(close time, close, high, low)] of the 5-minute bars whose close (open time + 5 min) is in [start, end].
    Bars are [unix open time, open, high, low, close, ...], oldest first."""
    out = []
    for b in bars:
        t = b[0] + BAR_S
        if start <= t <= end:
            out.append((t, float(b[4]), float(b[2]), float(b[3])))
    return out


def log_returns(closes: Sequence, max_gap: float = MAX_GAP_S) -> list:
    """Close-to-close log returns of consecutive closes at most max_gap apart (a wider gap is skipped, not bridged:
    an overnight or weekend jump is not a 5-minute return). Realized variance keeps a return over one missing bar
    (its window's movement must all count); the Distribution asks for exactly one bar (max_gap = BAR_S)."""
    out = []
    for (t0, c0, *_), (t1, c1, *_) in zip(closes, closes[1:]):
        if 0 < t1 - t0 <= max_gap and c0 > 0 and c1 > 0:
            out.append(math.log(c1 / c0))
    return out


def realized(bars: Sequence, start: float, end: float) -> Optional[dict]:
    """Realized variance over [start, end] from 5-minute bars: the sum of squared log returns, and Parkinson's
    high-low estimate over the same bars, sum (ln H/L)^2 / (4 ln 2). Decimal variances (not annualized)."""
    cl = closes_in(bars, start, end)
    r = log_returns(cl)
    if len(r) < 2:
        return None
    hl = [math.log(h / l) ** 2 for _, _, h, l in cl[1:] if h > 0 and l > 0 and h >= l]
    return {"var": sum(x * x for x in r), "parkinson_var": PARKINSON_K * sum(hl) if hl else None, "n": len(r),
            "first": cl[0][0], "last": cl[-1][0]}


def moments(xs: Sequence) -> Optional[dict]:
    """Mean, standard deviation (population), skew and EXCESS kurtosis (m4 / m2^2 - 3; normal = 0)."""
    n = len(xs)
    if n < 4:
        return None
    m = sum(xs) / n
    d = [x - m for x in xs]
    m2 = sum(x * x for x in d) / n
    if m2 <= 0:
        return None
    m3 = sum(x ** 3 for x in d) / n
    m4 = sum(x ** 4 for x in d) / n
    return {"n": n, "mean": m, "sd": math.sqrt(m2), "skew": m3 / m2 ** 1.5, "kurt": m4 / (m2 * m2) - 3.0}


def coverage(z: Sequence, ks=(1, 2, 3)) -> list:
    """Share of standardized returns with |z| <= k, its Wilson interval, and the normal share 2 Phi(k) - 1."""
    n = len(z)
    out = []
    for k in ks:
        hit = sum(1 for x in z if abs(x) <= k)
        out.append({"k": k, "hit": hit, "n": n, "share": hit / n if n else None, "ci": wilson(hit, n),
                    "normal": 2 * ncdf(k) - 1})
    return out


def histogram(z: Sequence, lo: float = -4.5, hi: float = 4.5, bins: int = 15) -> dict:
    """Counts of z in equal bins on [lo, hi]; values beyond the ends go to the end bins (they hold the tails). The
    normal curve's expected counts use the same rule: the end bins take the whole tail."""
    w = (hi - lo) / bins
    edges = [lo + i * w for i in range(bins + 1)]
    counts = [0] * bins
    for x in z:
        i = int((x - lo) // w)
        counts[min(max(i, 0), bins - 1)] += 1
    n = len(z)
    cdf = [0.0] + [ncdf(e) for e in edges[1:-1]] + [1.0]
    normal = [n * (cdf[i + 1] - cdf[i]) for i in range(bins)]
    return {"edges": edges, "counts": counts, "normal": normal}
