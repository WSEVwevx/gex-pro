"""Who bought, who sold: each option trade classified against the quote before it (studies/positioning_v1.json;
notes/prompts/fix-1245.md PR 4). Pure functions: no I/O, no clock.

A trade is (time, price, size); a quote is (time, bid, ask). Times are any comparable numbers (epoch seconds here).
  quote      the newest quote at or before the trade, at most MAX_AGE_S old, with both bid and ask
  outside    a price outside [bid - 1 tick, ask + 1 tick]: excluded, counted
  above mid  customer buy;  below mid: customer sell
  at mid     the tick test against the contract's previous different trade price: up buy, down sell (flagged);
             no previous different price: unsigned
"""
from __future__ import annotations

from bisect import bisect_right
from typing import Optional, Sequence

MAX_AGE_S = 90.0
INDEX_ROOTS = frozenset({"NDX", "NDXP", "SPX", "SPXW"})
LABELS = ("buy", "sell", "buy_tick", "sell_tick", "unsigned", "no_quote", "outside")


def tick_size(root: str, price: float) -> float:
    if root in INDEX_ROOTS:
        return 0.05 if price < 3 else 0.10
    return 0.01


def root_of(symbol: str) -> str:
    """The OCC root: the letters before the date (NDXP261207C13000000 -> NDXP)."""
    i = 0
    while i < len(symbol) and symbol[i].isalpha():
        i += 1
    return symbol[:i]


def classify(trades: Sequence[tuple[float, float, float]], quotes: Sequence[tuple[float, Optional[float], Optional[float]]],
             root: str, max_age: float = MAX_AGE_S) -> list[str]:
    """One label per trade (LABELS), trades in time order. `quotes` sorted by time. The tick test looks back over
    every earlier trade of the contract in `trades` (classified or not): pass the contract's trades from the start of
    its window, and drop the ones outside the study's window afterwards if needed."""
    qt = [q[0] for q in quotes]
    out, prev_diff, last = [], None, None
    for t, p, _ in trades:
        if last is not None and p != last:
            prev_diff = last
        i = bisect_right(qt, t) - 1
        q = quotes[i] if i >= 0 else None
        if q is None or t - q[0] > max_age or q[1] is None or q[2] is None or q[1] <= 0 and q[2] <= 0:
            out.append("no_quote")
        else:
            bid, ask = q[1], q[2]
            k = tick_size(root, p)
            mid = (bid + ask) / 2
            if p < bid - k - 1e-9 or p > ask + k + 1e-9:
                out.append("outside")
            elif p > mid + 1e-9:
                out.append("buy")
            elif p < mid - 1e-9:
                out.append("sell")
            elif prev_diff is None:
                out.append("unsigned")
            else:
                out.append("buy_tick" if p > prev_diff else "sell_tick")
        last = p
    return out


def net(trades: Sequence[tuple[float, float, float]], labels: Sequence[str]) -> float:
    """Classified customer buys - sells, in contracts."""
    return sum(s if lab in ("buy", "buy_tick") else -s for (_, _, s), lab in zip(trades, labels)
               if lab in ("buy", "buy_tick", "sell", "sell_tick"))


def counts(trades: Sequence[tuple[float, float, float]], labels: Sequence[str]) -> dict:
    """{label: contracts}"""
    out = {k: 0.0 for k in LABELS}
    for (_, _, s), lab in zip(trades, labels):
        out[lab] += s
    return out


def classified(c: dict) -> float:
    return c["buy"] + c["sell"] + c["buy_tick"] + c["sell_tick"]
