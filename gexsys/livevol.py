"""Today's implied-vol smiles from LSE's live trade stream (local only; gexsys/providers/lse_stream.py feeds it).

The stream sends one message per option trade, with LSE's IV computed at that trade (iv) and the index price of that
moment (underlying_price). gexsys/providers/lse_stream.py keeps the newest trade per contract; this module turns those
rows into one smile per expiry with gexsys/smile.py's rules v2, so today's levels use today's vol, 0DTE included.

The math (notes/prompts/v1-finish.md section 2, approved by the owner on 2026-12-01):
  1. One row per contract, its newest trade today: K, E = marketcal.option_expiry_time(expiry, root), type, price p,
     S = underlying_price, trade time t, LSE's iv.
  2. Kept: open <= t <= now; 0.03 <= iv <= 3.0; out of the money at its own trade against F = S e^((r-q)T), with
     T = (E - t) / 365 days; E - t >= 15 minutes (near expiry an IV is ill-conditioned). These are smile.points'
     rules, except that TODAY's expiry is kept (smile.points drops an expiry at or before the session's close: that
     is right for yesterday's chain, wrong for today's).
  3. Cross-check: our own IV from p and S (pricing.implied_vol, prices in cents) against LSE's. A row more than 5 vol
     points away is dropped and counted; the median gap is reported (over 1 vol point is a defect to explain).
     QQQ and SPY are American: their OTM options are priced as European here, which is within the tolerance for
     the short-dated out-of-the-money rows kept.
  4. Per expiry: smile.bins, smile.screen and the PCHIP fit (smile.fit), on the trades of the last 30 minutes
     (LIVE_WINDOW), widened to the session when those are too few.
  5. A contract's IV now (t0, spot S0): x0 = ln(K / F0) / sqrt(T0);
       - its expiry's own fit when that fit has a trade in the last 30 minutes (STALE);
       - else, for a later expiry with yesterday's fit and today's at-the-money trades (|x| <= one bin, >= 3 rows,
         last 30 minutes): yesterday's shape at today's level, fit_P(x0) * a_E, a_E = IV_today(x=0) / fit_P(0);
       - else, for today's own expiry: smile.surface_iv over today's fresh fits (total variance linear in time);
       - else yesterday's surface (its own level rule), and when there is none, today's fits interpolated.
Pure functions: no network, no files, no clock. tests/test_livevol.py checks it.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from functools import lru_cache
from typing import Callable, Optional

from . import marketcal, pricing
from . import smile as SM

ROOT_UNDERLYING = {"NDXP": "NDX", "NDX": "NDX", "SPXW": "SPX", "SPX": "SPX", "QQQ": "QQQ", "SPY": "SPY"}
EUROPEAN = {"NDXP", "NDX", "SPXW", "SPX"}
LIVE_WINDOW = timedelta(minutes=30)
STALE = timedelta(minutes=30)
MIN_LEFT = timedelta(minutes=15)
GAP_DROP = 0.05                       # 5 vol points
ATM_MIN_ROWS = 3

_SYM = re.compile(r"^([A-Z]+)(\d{6})([CP])(\d{8})$")


def parse_symbol(sym: str) -> Optional[tuple[str, date, str, float]]:
    """'SPXW261201C07410000' -> ('SPXW', 2026-12-01, 'C', 7410.0); None when it is not an OSI symbol (no spaces)."""
    m = _SYM.match(str(sym or "").strip())
    if not m:
        return None
    try:
        d = datetime.strptime(m.group(2), "%y%m%d").date()
    except ValueError:
        return None
    return m.group(1), d, m.group(3), int(m.group(4)) / 1000.0


def rows_of(ticks: dict, roots) -> dict[datetime, list[dict]]:
    """{expiry time: [smile-format rows]} from {symbol: newest tick} for the given roots."""
    out: dict = {}
    for sym, tk in ticks.items():
        p = parse_symbol(sym)
        if not p or p[0] not in roots:
            continue
        root, ed, typ, k = p
        out.setdefault(marketcal.option_expiry_time(ed, root), []).append({
            "symbol": sym, "root": root, "strike": k, "contract_type": typ, "iv": tk.get("iv"),
            "greeks_underlying_price": tk.get("underlying_price"), "last_trade_at": tk.get("ts"),
            "price": tk.get("price")})
    return out


@lru_cache(maxsize=200_000)
def _own_iv(price: float, s: float, k: float, t: float, r: float, q: float, call: bool) -> Optional[float]:
    return pricing.implied_vol(price, s, k, t, r, q, call, price_tol=0.005, max_vol_err=0.02)


def cross_check(row: dict, expiry: datetime, r: float, q: float) -> Optional[float]:
    """LSE's iv minus our own from the trade price (vol, not points); None when the price does not set a vol."""
    try:
        price, s, k, iv = (float(row.get(n)) for n in ("price", "greeks_underlying_price", "strike", "iv"))
    except (TypeError, ValueError):
        return None
    tt = SM.stamp(row.get("last_trade_at"))
    if not tt or not all(map(math.isfinite, (price, s, k, iv))):
        return None
    t = (expiry - tt).total_seconds() / SM.YEAR_S
    if t <= 0:
        return None
    own = _own_iv(price, s, k, t, r, q, SM.kind(row) == "C")
    return None if own is None else iv - own


@dataclass
class LiveSmile:
    """One underlying's smiles of today, from the stream (module docstring)."""
    fits: dict                                # expiry -> smile.Fit
    newest: dict                              # expiry -> the newest kept trade (UTC)
    atm: dict                                 # expiry -> (IV at x = 0 today, rows, newest of them)
    r: float
    q: float
    rows: int = 0                             # rows kept after the cross-check
    contracts: int = 0                        # contracts with a trade today
    dropped_gap: int = 0                      # rows dropped by the cross-check
    checked: int = 0                          # rows the cross-check could price
    gap_median_pts: Optional[float] = None    # median |LSE iv - ours| in vol points
    newest_tick: Optional[datetime] = None
    why: dict = field(default_factory=dict)   # expiry -> why it has no fit

    def iv(self, expiry: datetime, k: float, s0: float, now: datetime, base: Optional[SM.Surface] = None) -> Optional[float]:
        t0 = (expiry - now).total_seconds() / SM.YEAR_S
        if t0 <= 0 or k <= 0 or s0 <= 0:
            return None
        x0 = SM.moneyness(k, s0, t0, self.r, self.q)
        fresh = now - STALE
        own = self.fits.get(expiry)
        if own is not None and self.newest.get(expiry, now - 2 * STALE) >= fresh:
            return own.iv(x0)
        a = self.atm.get(expiry)
        old = base.fits.get(expiry) if base else None
        if old is not None and a and a[2] >= fresh and old.iv(0.0) > 0:
            return old.iv(x0) * a[0] / old.iv(0.0)
        live = [((e - now).total_seconds() / SM.YEAR_S, f) for e, f in self.fits.items()
                if e > now and self.newest.get(e, now - 2 * STALE) >= fresh]
        if expiry.astimezone(marketcal.NY).date() == now.astimezone(marketcal.NY).date():
            return SM.surface_iv(live, t0, x0) if live else None
        if base is not None:
            return base.iv(expiry, k, s0, now)
        return SM.surface_iv(live, t0, x0) if live else None

    def info(self) -> dict:
        # smile.Fit names its recent window "last hour"; here that window is LIVE_WINDOW (30 minutes)
        return {"fits": [dict(f.info(), newest=self.newest[e].isoformat(),
                              window="last 30 min" if f.window == "last hour" else f.window)
                         for e, f in sorted(self.fits.items())],
                "rows": self.rows, "contracts": self.contracts, "dropped_by_cross_check": self.dropped_gap,
                "cross_checked": self.checked, "median_gap_pts": self.gap_median_pts,
                "newest_tick": self.newest_tick.isoformat() if self.newest_tick else None}


def build(ticks: dict, roots, now: datetime, r: float, q: float, sigma_ref: Callable[[datetime], float]) -> LiveSmile:
    """Today's smiles for the given roots (one underlying) from {symbol: newest tick}; sigma_ref(expiry) is the bin
    scale (the VIX-family curve at that expiry, as smile.fit)."""
    day = now.astimezone(marketcal.NY).date()
    o = marketcal.rth_open_dt(day)
    late_from = now - LIVE_WINDOW
    fits, newest, atm, why = {}, {}, {}, {}
    kept_n = dropped = 0
    gaps, contracts, top = [], 0, None
    for exp, rows in rows_of(ticks, roots).items():
        good = []
        for row in rows:
            tt = SM.stamp(row.get("last_trade_at"))
            if tt is None or not (o <= tt <= now):
                continue
            contracts += 1
            top = tt if top is None or tt > top else top
            if exp - tt < MIN_LEFT:
                continue
            g = cross_check(row, exp, r, q)
            if g is not None:
                gaps.append(abs(g))
                if abs(g) > GAP_DROP:
                    dropped += 1
                    continue
            good.append(row)
        # smile.points with today's own expiry kept: its "session close" is now (an expiry after now passes), and the
        # late flag is re-set to the last 30 minutes from each point's own trade time (E - T)
        pts = [replace(p, late=exp - timedelta(seconds=p.t * SM.YEAR_S) >= late_from - timedelta(microseconds=1))
               for p in SM.points(good, exp, o, now, r, q)]
        if not pts:
            continue
        kept_n += len(pts)
        ref = sigma_ref(exp)
        f, w = SM.fit(exp, pts, ref)
        stamps = [exp - timedelta(seconds=p.t * SM.YEAR_S) for p in pts]
        if f:
            fits[exp] = f
            use = [s for p, s in zip(pts, stamps) if p.late] if f.window == "last hour" else stamps
            newest[exp] = max(use)
        else:
            why[exp] = w
        near = sorted((p.iv, s) for p, s in zip(pts, stamps) if abs(p.x) <= SM.BIN_SD * ref and s >= late_from)
        if len(near) >= ATM_MIN_ROWS:
            ivs = [v for v, _ in near]
            atm[exp] = (SM._median(ivs), len(near), max(s for _, s in near))
    gaps.sort()
    return LiveSmile(fits, newest, atm, r, q, rows=kept_n, contracts=contracts, dropped_gap=dropped, checked=len(gaps),
                     gap_median_pts=round(100 * SM._median(gaps), 3) if gaps else None, newest_tick=top, why=why)
