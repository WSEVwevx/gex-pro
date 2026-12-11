"""Level confidence bands: how far each level moves when the uncertain inputs move (owner, 9 Dec 2026).

One pass = N_DRAWS draws of the chain; each draw recomputes zero gamma, the walls, the nearest expiry's ranked levels
(C1, C2, P1, P2, Ab1) and its 0DTE flip with the engine's own rules. A level's band is the 10th-90th percentile of its
draws (numpy's default linear interpolation). What is drawn, and from what data:

* oi    - open interest. One past day pair per draw, a whole day at once: every contract in a bucket (call/put,
          moneyness ln(K/S) in 0.5 sigma steps, DTE bucket) is scaled by how much the same contracts' open interest
          changed over that day in the OCC files (pair_factors: the error of using one close's open interest a
          session later). A bucket with no contract on both days gets factor 1, counted.
* iv    - implied vol. Tradier, from a quote: a price uniform in [bid, ask], solved on the contract's own Black-76
          forward and discount (vectorized Newton from the point IV; a solve that does not pin the vol, by the
          engine's own rule QUOTE_TOL / vega <= QUOTE_MAX_VOL_ERR, keeps the point IV and is counted). Tradier,
          borrowed: one of the fallbacks the engine's IV order allowed, equal weights. OCC path: per expiry, one
          residual (Tradier IV - OCC-path IV at the money, same DTE bucket) from the saved residuals.
* ratio - the ETF -> index ratio, uniform in the range seen this session: ETF strikes x factor, open interest / factor.

Held fixed: the positioning sign, the rates and the price. Draw order (the verifier regenerates it): the combined
draws use PCG64(seed); the draws that vary one group alone use PCG64([seed, 1 + GROUPS.index(group)]). Within a draw:
the day pair, then the ratio, then the quote prices (row order), then the borrowed choices (row order), then the
per-expiry residuals (expiry order). seed = first 8 bytes of sha256(f"{market}|{asof}"), big-endian.

Exactness: with every factor 1 and no IV change the profile goes through the engine's arithmetic element for element
(engine.profile_term, the same chunks), so the draw equals the point estimate bit for bit (tests/test_bands.py).
docs/METHODOLOGY.md 4f.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import math
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

try:
    import numpy as np
except ImportError:                                    # the bands need numpy; the rest of the app does not
    np = None

from . import engine as eng, marketcal, pricing
from .levels import RANK0_N, RANK0_WINDOW, ranked_levels
from .models import OptionType

log = logging.getLogger(__name__)

VERSION = "bands-v1"
N_DRAWS = 400
N_GROUP = 100                     # draws that vary one group alone: its width, for "most"
GROUPS = ("oi", "iv", "ratio")
LEVELS = ("ZG", "CW", "PW", "C1", "C2", "P1", "P2", "Ab1", "flip")
PCTS = (10, 25, 50, 75, 90)
M_STEP, M_CAP = 0.5, 6            # moneyness buckets of 0.5 sigma; beyond 3 sigma pooled
OI_DAYS = 60                      # the most recent day pairs used
HELD = "the positioning sign, the rates and the price"
D1_DEAD = 8.0                     # a contract whose d1 stays beyond this on the whole grid keeps its gamma terms
INTERVAL_S = 300                  # one pass per market every 5 minutes, in the background (owner, 9 Dec 2026)


def seed_of(market: str, asof: str) -> int:
    return int.from_bytes(hashlib.sha256(f"{market}|{asof}".encode()).digest()[:8], "big")


def m_bucket(k: float, s: float, sigma_pts: float) -> int:
    """Moneyness ln(K/S) in steps of 0.5 x the day's sigma (as a fraction of S); |m| beyond 3 sigma pooled."""
    m = math.log(k / s) / (sigma_pts / s)
    return max(-M_CAP, min(M_CAP - 1, math.floor(m / M_STEP)))


def oi_key(is_call: bool, k: float, s: float, sigma_pts: float, dte_days: float) -> str:
    return f"{'C' if is_call else 'P'}|{m_bucket(k, s, sigma_pts)}|{eng._bucket(dte_days)}"


# ----------------------------------------------------------------------------------------------------- the inputs

def day_series(rows) -> dict:
    """{(product, expiry, strike, is_call): open interest} from parsed OCC rows [(product, expiry, strike, call OI, put
    OI)]; zero open interest left out."""
    out = {}
    for prod, exp, k, coi, poi in rows:
        for is_call, oi in ((True, coi), (False, poi)):
            if oi > 0 and k > 0:
                out[(prod, exp, k, is_call)] = oi
    return out


def pair_factors(a: dict, b: dict, day: date, s: float, sigma_pts: float) -> tuple[dict, int]:
    """How much the same contracts' open interest changed from day a to day b, by their bucket on day b (its price,
    sigma and DTE): sum of OI on b / sum of OI on a, over the contracts listed with open interest on both days. That
    is the error of using one close's open interest a session later. Buckets on b with no such contract: factor 1,
    counted. Contracts new on b (no OI on a) cannot be told apart from noise and are left out."""
    num: dict[str, float] = {}
    den: dict[str, float] = {}
    seen = set()
    for key, ob in b.items():
        prod, exp, k, is_call = key
        dte = (exp - day).days
        if dte < 0:
            continue
        bk = oi_key(is_call, k, s, sigma_pts, dte)
        seen.add(bk)
        oa = a.get(key)
        if oa:
            num[bk] = num.get(bk, 0.0) + ob
            den[bk] = den.get(bk, 0.0) + oa
    out = {bk: num[bk] / den[bk] for bk in den}
    return out, len(seen - set(out))


def _day_price(snaps: Path, market: str, day: str) -> Optional[tuple[float, float]]:
    """(index price, the day's 1-sigma move in index points) from the first saved snapshot of that day folder."""
    for kind in ("OCCLSE", "TRADIER", "OCC"):
        folder = snaps / f"{market}-{kind}" / day
        for f in sorted(folder.glob("*.json")) if folder.is_dir() else []:
            if f.name.endswith(".chain.json"):
                continue
            try:
                s = json.loads(f.read_text(encoding="utf-8"))
                em = (s.get("extras") or {}).get("expected_move") or {}
                if s.get("ref_price") and em.get("daily_points"):
                    return float(s["ref_price"]), float(em["daily_points"])
            except (OSError, ValueError, TypeError):
                continue
    return None


def oi_history(occ_raw: Path, snaps: Path, market: str, root: str, before: date) -> dict:
    """The day pairs for the oi draws: each day's newest OCC file for the index root (occ_cache/raw/<yyyymmdd>/),
    bucketed at that day's own price and sigma (its first saved snapshot). Only days up to `before`."""
    from .providers.occ import parse_series
    days = []
    for d in sorted(occ_raw.glob("????????")) if occ_raw.is_dir() else []:
        try:
            day = datetime.strptime(d.name, "%Y%m%d").date()
        except ValueError:
            continue
        if day > before:
            continue
        files = sorted(d.glob(f"occ_{root}-*.txt.gz"), key=lambda f: f.stat().st_mtime)
        px = _day_price(snaps, market, d.name)
        if not files or px is None:
            continue
        try:
            text = gzip.decompress(files[-1].read_bytes()).decode("utf-8", "replace")
        except OSError:
            continue
        ser = day_series(parse_series(text))
        if ser:
            days.append((day, ser, px))
    days = days[-(OI_DAYS + 1):]
    pairs = []
    for (d0, a, _), (d1, b, px) in zip(days, days[1:]):
        f, empty = pair_factors(a, b, d1, *px)
        pairs.append({"from": d0.isoformat(), "to": d1.isoformat(), "factors": f, "empty": empty})
    return {"pairs": pairs, "days": [d.isoformat() for d, _, _ in days]}


def residuals(trad, occ, sigma_pts: float) -> dict:
    """Tradier IV - OCC-path IV on the same index contracts (root, expiry, strike, type), at the money (|m| < 0.5
    sigma), by DTE bucket. trad / occ: GexResult of the same market and time."""
    occ_iv = {(r.contract.root, r.contract.expiration, r.contract.strike, r.contract.option_type): r.iv
              for r in occ.rows if r.iv and r.contract.div_yield is None}
    out: dict[str, list] = {}
    s = trad.spot
    for r in trad.rows:
        c = r.contract
        o = occ_iv.get((c.root, c.expiration, c.strike, c.option_type))
        if not r.iv or not o or c.div_yield is not None or m_bucket(c.strike, s, sigma_pts) not in (-1, 0):
            continue
        out.setdefault(eng._bucket(r.dte), []).append(r.iv - o)
    return out


# ------------------------------------------------------------------------------------------------- the machinery

class Prep:
    """One calculation's rows as arrays, and the engine's per-contract profile terms on its grid (computed once)."""

    def __init__(self, res, snap, cfg, summary: dict):
        self.res, self.snap, self.cfg = res, snap, cfg
        self.s = s = res.spot
        self.rows = rows = res.rows
        self.scale = eng.unit_scale(cfg.unit, s)
        lo, hi, n = s * (1 - cfg.grid_pct), s * (1 + cfg.grid_pct), cfg.grid_steps
        self.grid = [lo + (hi - lo) * i / (n - 1) for i in range(n)]
        self.e0 = np.array([r.exposure for r in rows], dtype=float)
        self.e0_list = [r.exposure for r in rows]
        self.oi0 = np.array([r.contract.open_interest for r in rows], dtype=float)
        self.sign = np.array([r.sign for r in rows], dtype=float)
        self.mult = np.array([r.contract.multiplier for r in rows], dtype=float)
        self.ls = np.array([r.contract.level_strike for r in rows], dtype=float)
        self.call = np.array([r.contract.option_type == OptionType.CALL for r in rows])
        self.etf = np.array([r.contract.div_yield is not None for r in rows])
        self.pr = np.array([i for i, r in enumerate(rows) if r.iv is not None and r.iv > 0], dtype=int)
        terms = [eng.profile_term(rows[i], snap) for i in self.pr]
        a = np.array([t[:6] for t in terms], dtype=float).reshape(-1, 6)
        self.k, self.drift, self.vs, self.dq, self.vol, self.sq = (a[:, j].copy() for j in range(6))
        self.tt = np.array([max(rows[i].t_years, pricing.MIN_T) for i in self.pr], dtype=float)
        fwd = [rows[i].carry for i in self.pr]
        self.fwd = np.array([c is not None for c in fwd])
        self.lnct = np.array([math.log(c[0]) if c else 0.0 for c in fwd], dtype=float)
        self.rq = np.array([0.0 if c else snap.rate - eng.contract_q(rows[i].contract, snap) for i, c in zip(self.pr, fwd)],
                           dtype=float)
        self.pg = np.array(self.grid, dtype=float)[:, None]
        self.lnpg = np.log(self.pg)
        self.numpy = len(self.pr) >= eng.NUMPY_MIN
        self.H = self._h(np.arange(len(self.pr))) if self.numpy else None
        self.lpg = np.log(np.array([self.grid[0], self.grid[-1]]))
        self.live0 = self._live(self.k, self.drift, self.vs)
        # the nearest expiry (the ladder's C1 / P1 / Ab1 and the 0DTE flip): its rows, as engine.compute alone on it
        exp0 = ((summary.get("extras") or {}).get("nearest") or {}).get("expiration")
        self.sub = np.array([r.contract.expiration.date().isoformat() == exp0 for r in rows]) if exp0 else np.zeros(len(rows), bool)
        sub_pr = self.sub[self.pr]
        self.sub_pr = np.nonzero(sub_pr)[0]
        self.Hsub = np.ascontiguousarray(self.H[:, self.sub_pr]) if self.numpy and len(self.sub_pr) >= eng.NUMPY_MIN else None
        cov = lambda m: (sum(abs(r.exposure) for r, x in zip(rows, m) if x and r.iv and r.iv > 0) /
                         (sum(abs(r.exposure) for r, x in zip(rows, m) if x) or 1.0))
        self.zg_ok = cov([True] * len(rows)) >= cfg.min_profile_coverage
        self.flip_ok = bool(self.sub.any()) and cov(self.sub) >= cfg.min_profile_coverage

    def _h(self, idx, k=None, vol=None):
        """The engine's per-contract gamma term on the grid, (grid, contracts), _profile_numpy's arithmetic."""
        if vol is None:                                  # the engine's own terms and arithmetic: bit for bit
            drift, vs, vol = self.drift[idx], self.vs[idx], self.vol[idx]
            k = self.k[idx] if k is None else k
            d1 = (np.log(self.pg / k) + drift) / vs
            return self.dq[idx] * (np.exp(-0.5 * d1 * d1) / pricing.SQRT_2PI) / (self.pg * vol * self.sq[idx])
        # a drawn input: the same quantity, fewer operations (ln P - ln K; the constant factor once per contract)
        vs = vol * self.sq[idx]
        d1 = (self.lnpg - np.log(self.k[idx] if k is None else k) + self._drift(idx, vol)) / vs
        return np.exp(-0.5 * d1 * d1) * (self.dq[idx] / (pricing.SQRT_2PI * vs)) / self.pg

    def _live(self, k, drift, vs):
        """Contracts whose gamma term can matter on the grid: d1 within +-D1_DEAD somewhere on it (d1 is monotonic in
        the price, so its two ends decide). Beyond that the term is below n(8) / n(0) = 1.3e-14 of its peak."""
        a = (self.lpg[0] - np.log(k) + drift) / vs
        b = (self.lpg[1] - np.log(k) + drift) / vs
        return (np.sign(a) != np.sign(b)) | (np.minimum(np.abs(a), np.abs(b)) <= D1_DEAD)

    def _drift(self, idx, vol):
        t = self.tt[idx]
        return np.where(self.fwd[idx], self.lnct[idx] + 0.5 * vol * vol * t, (self.rq[idx] + 0.5 * vol * vol) * t)

    def profile(self, w, cols=None, H=None, k=None, vol=None):
        """Net profile for weights w (sign x OI per priceable contract, in self.pr order), as engine.gamma_profile."""
        cols = np.arange(len(self.pr)) if cols is None else cols
        if len(cols) < eng.NUMPY_MIN:                    # the engine's plain loop, on the engine's own tuples
            kk = self.k[cols] if k is None else k[cols]
            vv = self.vol[cols] if vol is None else vol[cols]
            dr = self.drift[cols] if vol is None else self._drift(cols, vv)
            vs = self.vs[cols] if vol is None else vv * self.sq[cols]
            prep = [(float(a), float(b), float(c), float(d), float(e), float(f), float(g), float(h)) for a, b, c, d, e, f, g, h in
                    zip(kk, dr, vs, self.dq[cols], vv, self.sq[cols], w[cols], self.mult[self.pr][cols])]
            return eng._profile_loop(prep, self.grid, self.cfg.unit)
        wm = w[cols] * self.mult[self.pr][cols]
        tot = np.zeros(len(self.grid))
        for i in range(0, len(cols), eng.NUMPY_CHUNK):
            j = slice(i, i + eng.NUMPY_CHUNK)
            tot += (wm[j] * H[:, j]).sum(axis=1)
        return [(p, float(t) * eng.unit_scale(self.cfg.unit, p)) for p, t in zip(self.grid, tot)]


def _nearest_crossing(profile, s):
    xs = eng.find_crossings(profile)
    return min(xs, key=lambda x: abs(x - s)) if xs else None


def _levels(P: Prep, e, prof_all, prof_sub) -> dict:
    """Every level from one draw's exposures at the price (e, all rows) and its two profiles."""
    s = P.s
    out = {"ZG": _nearest_crossing(prof_all, s) if P.zg_ok else None,
           "flip": _nearest_crossing(prof_sub, s) if P.flip_ok and prof_sub is not None else None,
           "net": sum(e.tolist())}
    u, inv = np.unique(P.ls, return_inverse=True)
    call = np.bincount(inv, weights=np.where(P.call, e, 0.0), minlength=len(u))
    put = np.bincount(inv, weights=np.where(P.call, 0.0, e), minlength=len(u))
    for name, side, above in (("CW", call, True), ("PW", put, False)):
        m = (side != 0) & ((u >= s) if above else (u <= s))
        out[name] = float(u[m][np.argmax(np.abs(side[m]))]) if m.any() else None
    if P.sub.any():
        es = np.where(P.sub, e, 0.0)
        net = np.bincount(inv, weights=es, minlength=len(u))
        ab = np.bincount(inv, weights=np.abs(es), minlength=len(u))
        have = np.bincount(inv, weights=P.sub.astype(float), minlength=len(u)) > 0
        bs = {float(k): {"net": float(a), "abs": float(b)} for k, a, b, h in zip(u, net, ab, have) if h}
        rk = ranked_levels(bs, s, RANK0_WINDOW, RANK0_N)
        for side, code, n in (("call", "C", 2), ("put", "P", 2), ("abs", "Ab", 1)):
            for i in range(n):
                xs = rk.get(side) or []
                out[f"{code}{i + 1}"] = xs[i]["price"] if i < len(xs) else None
    return out


class Draws:
    """What each group can draw at this pass, and why a group is off."""

    def __init__(self, P: Prep, oi_hist: Optional[dict], ratio_range: Optional[tuple], resid: Optional[dict],
                 sigma_pts: Optional[float]):
        self.P = P
        rows = P.rows
        self.why: dict[str, Optional[str]] = {}
        self.info: dict[str, dict] = {g: {} for g in GROUPS}
        # oi: one factor array per day pair
        pairs = (oi_hist or {}).get("pairs") or []
        if not sigma_pts or sigma_pts <= 0:
            self.why["oi"] = "no sigma for the moneyness buckets"
        elif not pairs:
            self.why["oi"] = "no OCC open-interest history on this PC"
        else:
            keys = [oi_key(r.contract.option_type == OptionType.CALL, r.contract.strike, P.s, sigma_pts, r.dte) for r in rows]
            self.oi_f = np.array([[p["factors"].get(k, 1.0) for k in keys] for p in pairs], dtype=float)
            self.info["oi"] = {"pairs": len(pairs), "from": pairs[0]["from"], "to": pairs[-1]["to"],
                               "empty_buckets": sum(p["empty"] for p in pairs)}
        # ratio
        r0 = P.snap.etf_ratio
        if not P.etf.any():
            self.why["ratio"] = "no ETF options in this chain"
        elif not r0 or not ratio_range or not ratio_range[1] > ratio_range[0]:
            self.why["ratio"] = "one ETF ratio seen this session so far"
        else:
            self.rlo, self.rhi, self.r0 = ratio_range[0], ratio_range[1], r0
            self.info["ratio"] = {"lo": ratio_range[0], "hi": ratio_range[1], "now": r0}
        # iv
        self._iv_setup(rows, resid)
        for g in GROUPS:
            self.why.setdefault(g, None)

    def _iv_setup(self, rows, resid):
        P = self.P
        pos = {int(i): j for j, i in enumerate(P.pr)}            # row index -> place among the priceable
        self.q_idx, self.b_idx, self.b_alts, self.e_groups = [], [], [], []
        if P.fwd.any():
            fits = {(f["root"], f["expiry"]): f for f in (P.res.forward or {}).get("fits") or []}
            qF, qK, qT, qD, qC, qB, qA, qV = [], [], [], [], [], [], [], []
            by_side: dict = {}
            for i, r in enumerate(rows):
                if i in pos and r.carry is not None:
                    c = r.contract
                    by_side.setdefault((c.root, c.expiration, c.option_type), []).append((c.strike, r.iv))
            for v in by_side.values():
                v.sort()
            usable = lambda v: v is not None and 0 < v <= eng.MAX_IV
            for i, r in enumerate(rows):
                if i not in pos or r.carry is None:
                    continue
                c, src = r.contract, r.iv_source
                if src == "quote":
                    fit = fits.get((c.root, c.expiration.isoformat()))
                    t = r.t_years
                    tq = t if c.greeks_time is None else (c.expiration - c.greeks_time).total_seconds() / eng.YEAR_SECONDS
                    tq = tq if tq > 0 else t
                    if fit and c.bid is not None and c.ask is not None and c.ask >= c.bid and t > 0:
                        self.q_idx.append(pos[i])
                        qF.append(fit["forward"]); qK.append(c.strike); qT.append(max(tq, pricing.MIN_T))
                        qD.append(fit["df"] ** (tq / t)); qC.append(c.option_type == OptionType.CALL)
                        qB.append(c.bid); qA.append(c.ask); qV.append(r.iv)
                    continue
                # borrowed: the IV order's other answers for this contract (docs/METHODOLOGY.md, "IV order")
                side = by_side.get((c.root, c.expiration, c.option_type)) or []
                ks = [k for k, _ in side]
                j = ks.index(c.strike) if c.strike in ks else None
                nb = [side[x][1] for x in ((j - 1, j + 1) if j is not None else ()) if 0 <= x < len(side)]
                vendor = c.vendor_iv if c.vendor_iv is not None else c.iv
                alts = {"parity twin": [r.iv] + ([vendor] if usable(vendor) else []),
                        "vendor": [r.iv] + nb, "nearest strike": nb or [r.iv]}.get(src, [r.iv])
                alts = sorted({float(a) for a in alts if usable(a)})
                if len(alts) > 1:
                    self.b_idx.append(pos[i]); self.b_alts.append(alts)
            if self.q_idx:
                self.qF, self.qK, self.qT, self.qD = (np.array(x, dtype=float) for x in (qF, qK, qT, qD))
                self.qC, self.qB, self.qA, self.qV = np.array(qC), np.array(qB, float), np.array(qA, float), np.array(qV, float)
            self.q_idx, self.b_idx = np.array(self.q_idx, int), np.array(self.b_idx, int)
            self.b_n = np.array([len(a) for a in self.b_alts], int)
            self.info["iv"] = {"kind": "Tradier quotes (bid/ask) and the IV order's fallbacks", "quoted": int(len(self.q_idx)),
                               "borrowed": int(len(self.b_idx)), "held": int(len(P.pr) - len(self.q_idx) - len(self.b_idx))}
            if not len(self.q_idx) and not len(self.b_idx):
                self.why["iv"] = "no quotes or fallbacks to draw from"
            return
        # the OCC path: one residual per expiry from the Tradier comparison
        days = (resid or {}).get("days") or {}
        pool: dict[str, list] = {}
        for d in days.values():
            for b, xs in d.items():
                pool.setdefault(b, []).extend(xs)
        exps = sorted({rows[i].contract.expiration for i in P.pr})
        for e in exps:
            cols = np.array([j for j, i in enumerate(P.pr) if rows[i].contract.expiration == e], int)
            b = eng._bucket(rows[P.pr[cols[0]]].dte)
            if pool.get(b):
                self.e_groups.append((cols, np.array(pool[b], float)))
        self.info["iv"] = {"kind": "Tradier - OCC residuals at the money, per expiry", "sessions": len(days),
                           "expiries": len(self.e_groups), "of": len(exps)}
        if not self.e_groups:
            self.why["iv"] = "no Tradier-vs-OCC residuals saved yet"

    def on(self, g: str) -> bool:
        return self.why[g] is None

    def draw(self, rng, groups) -> tuple:
        """(OI factor per row or None, ratio factor or None, IV per priceable contract or None, IVs refused)."""
        P = self.P
        f = self.oi_f[rng.integers(len(self.oi_f))] if "oi" in groups and self.on("oi") else None
        kf = rng.uniform(self.rlo, self.rhi) / self.r0 if "ratio" in groups and self.on("ratio") else None
        vol, refused = None, 0
        if "iv" in groups and self.on("iv"):
            vol = P.vol.copy()
            if P.fwd.any():
                if len(self.q_idx):
                    u = rng.uniform(self.qB, self.qA)
                    v, ok = solve_iv(u, self.qF, self.qK, self.qT, self.qD, self.qC, self.qV)
                    vol[self.q_idx] = np.where(ok, v, self.qV)
                    refused = int((~ok).sum())
                if len(self.b_idx):
                    pick = rng.integers(0, self.b_n)
                    vol[self.b_idx] = [a[p] for a, p in zip(self.b_alts, pick)]
            else:
                for cols, pool in self.e_groups:
                    vol[cols] = np.maximum(vol[cols] + pool[rng.integers(len(pool))], pricing.MIN_VOL)
        return f, kf, vol, refused


_ERFC = None


def _ncdf(x):
    global _ERFC
    if _ERFC is None:
        _ERFC = np.frompyfunc(math.erfc, 1, 1)
    return 0.5 * _ERFC(-x / math.sqrt(2.0)).astype(float)


def black76(f, k, t, df, vol, is_call):
    sq = np.sqrt(t)
    d1 = (np.log(f / k) + 0.5 * vol * vol * t) / (vol * sq)
    d2 = d1 - vol * sq
    call = df * (f * _ncdf(d1) - k * _ncdf(d2))
    return np.where(is_call, call, call - df * (f - k)), d1


def solve_iv(u, f, k, t, df, is_call, v0, iters: int = 8):
    """Vectorized Black-76 IV for prices u: Newton from v0 (the point IV, which solves the mid). ok is False where
    the price does not pin the vol (the engine's rule: QUOTE_TOL / vega > QUOTE_MAX_VOL_ERR) or the solve did not
    converge (to 1e-9 x the price); those keep v0. Put prices by parity, exact on (F, DF)."""
    v = v0.copy()
    with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
        return _newton(u, f, k, t, df, is_call, v, iters)


def _newton(u, f, k, t, df, is_call, v, iters):
    for _ in range(iters):
        p, d1 = black76(f, k, t, df, v, is_call)
        vega = df * f * np.exp(-0.5 * d1 * d1) / pricing.SQRT_2PI * np.sqrt(t)
        step = np.where(vega > 0, (p - u) / np.where(vega > 0, vega, 1.0), 0.0)
        v = np.clip(v - step, pricing.MIN_VOL, eng.MAX_IV)
    p, d1 = black76(f, k, t, df, v, is_call)
    vega = df * f * np.exp(-0.5 * d1 * d1) / pricing.SQRT_2PI * np.sqrt(t)
    ok = (np.abs(p - u) <= 1e-9 * np.maximum(u, 1.0)) & (vega > 0)
    ok &= pricing.QUOTE_TOL / np.where(vega > 0, vega, 1e-300) <= pricing.QUOTE_MAX_VOL_ERR
    return v, ok


def run_draw(P: Prep, f, kf, vol) -> dict:
    """One draw's levels. f: OI factor per row (None = 1); kf: ETF ratio factor (None = 1); vol: IV per priceable
    contract (None = the point IVs)."""
    n = len(P.rows)
    oi = P.oi0 if f is None else P.oi0 * f
    k = None
    if kf is not None:
        oi = np.where(P.etf, oi / kf, oi)
        k = np.where(P.etf[P.pr], P.k * kf, P.k)
    w = P.sign[P.pr] * oi[P.pr]
    mask = np.zeros(len(P.pr), bool)
    if vol is not None:
        mask |= vol != P.vol
    if k is not None:
        mask |= P.etf[P.pr]
    if mask.any():
        kk = P.k if k is None else k
        vv = P.vol if vol is None else vol
        mask &= P.live0 | P._live(kk, P._drift(np.arange(len(P.pr)), vv), vv * P.sq)
    changed = np.nonzero(mask)[0]
    exact = f is None and kf is None and vol is None
    if not len(changed):
        H = P.H
        e = P.e0 if f is None else P.e0 * f
        if kf is not None:
            e = np.where(P.etf, e / kf, e)
    else:
        kk = P.k if k is None else k
        vv = P.vol if vol is None else vol
        H = None
        if P.numpy:
            H = P.H.copy()
            H[:, changed] = P._h(changed, kk[changed], vv[changed])
        e = P.e0 * (1.0 if f is None else f)
        if kf is not None:
            e = np.where(P.etf, e / kf, e)
        # the changed contracts' exposure at the price, from the same terms (gamma at P = S)
        t = P._drift(changed, vv[changed])
        vs = vv[changed] * P.sq[changed]
        d1 = (np.log(P.s / kk[changed]) + t) / vs
        g = P.dq[changed] * (np.exp(-0.5 * d1 * d1) / pricing.SQRT_2PI) / (P.s * vv[changed] * P.sq[changed])
        rows_c = P.pr[changed]
        e = e.copy()
        e[rows_c] = w[changed] * g * P.mult[rows_c] * P.scale
    kk = P.k if k is None else k
    vv = None if vol is None else vol
    prof_all = P.profile(w, None, H, k, vv)
    prof_sub = None
    if P.flip_ok:
        Hs = None
        if H is not None and (len(P.sub_pr) >= eng.NUMPY_MIN or not exact):   # the engine's loop only where it is exact
            Hs = P.Hsub if H is P.H and P.Hsub is not None else np.ascontiguousarray(H[:, P.sub_pr])
        prof_sub = _sub_profile(P, w, Hs, k, vv)
    assert len(e) == n
    return _levels(P, e, prof_all, prof_sub)


def _sub_profile(P: Prep, w, Hs, k, vol):
    """The nearest expiry's profile: its contracts alone, chunked from its first, as engine.compute on it alone."""
    cols = P.sub_pr
    if Hs is None:
        return P.profile(w, cols, None, k, vol)
    wm = w[cols] * P.mult[P.pr][cols]
    tot = np.zeros(len(P.grid))
    for i in range(0, len(cols), eng.NUMPY_CHUNK):
        j = slice(i, i + eng.NUMPY_CHUNK)
        tot += (wm[j] * Hs[:, j]).sum(axis=1)
    return [(p, float(t) * eng.unit_scale(P.cfg.unit, p)) for p, t in zip(P.grid, tot)]


def _band(xs: list) -> Optional[dict]:
    v = [x for x in xs if x is not None]
    if not v:
        return None
    q = np.percentile(np.array(v, float), PCTS)
    return {**{f"p{p}": float(x) for p, x in zip(PCTS, q)}, "n": len(v)}


def compute(res, snap, cfg, summary: dict, market: str, *, oi_hist=None, ratio_range=None, resid=None,
            n_draws: int = N_DRAWS, n_group: int = N_GROUP) -> dict:
    """The bands for one calculation (index prices). See the module note."""
    from .session import key_levels
    t0 = time.perf_counter()
    base = {"version": VERSION, "asof": res.asof.isoformat(), "market": market, "chain": snap.source, "held": HELD,
            "label": "model: how far each level moves when open interest, IV and the ETF ratio move"}
    if np is None:
        return {**base, "status": "unavailable", "reason": "numpy is not installed"}
    if res.status == "UNAVAILABLE" or not res.rows:
        return {**base, "status": "unavailable", "reason": "no calculation"}
    em = (summary.get("extras") or {}).get("expected_move") or {}
    sigma = em.get("daily_points")
    P = Prep(res, snap, cfg, summary)
    D = Draws(P, oi_hist, ratio_range, resid, sigma)
    on = [g for g in GROUPS if D.on(g)]
    groups = {g: {"on": D.on(g), "why": D.why[g], **D.info[g]} for g in GROUPS}
    if not on:
        return {**base, "status": "unavailable", "reason": "no input could be drawn: " +
                "; ".join(f"{g}: {D.why[g]}" for g in GROUPS), "groups": groups}
    seed = seed_of(market, base["asof"])
    point = key_levels(summary)
    out_lv: dict[str, dict] = {}

    def batch(rng, gs, n):
        got: dict[str, list] = {k: [] for k in LEVELS}
        refused = 0
        for _ in range(n):
            f, kf, vol, rf = D.draw(rng, gs)
            refused += rf
            lv = run_draw(P, f, kf, vol)
            for k in LEVELS:
                got[k].append(lv.get(k))
        return got, refused

    allv, refused = batch(np.random.Generator(np.random.PCG64(seed)), set(on), n_draws)
    widths: dict[str, dict] = {}
    for g in on:
        gv, _ = batch(np.random.Generator(np.random.PCG64([seed, 1 + GROUPS.index(g)])), {g}, n_group)
        for k in LEVELS:
            b = _band(gv[k])
            widths.setdefault(k, {})[g] = None if b is None else b["p90"] - b["p10"]
    for k in LEVELS:
        if point.get(k) is None:
            continue
        b = _band(allv[k])
        if b is None:
            continue
        w = {g: x for g, x in widths.get(k, {}).items() if x is not None}
        most = max(w, key=w.get) if w and max(w.values()) > 0 else None
        out_lv[k] = {"point": point[k], **b, "width_by_group": w, "most": most}
        if k in ("ZG", "flip"):
            out_lv[k]["no_crossing"] = sum(x is None for x in allv[k]) / n_draws
    if "iv" in groups and groups["iv"]["on"]:
        groups["iv"]["refused_share"] = refused / max(1, n_draws * max(1, len(getattr(D, "q_idx", []))))
    return {**base, "status": "ok", "ref_price": P.s, "draws": n_draws, "draws_per_group": n_group, "seed": seed,
            "groups": groups, "levels": out_lv, "seconds": round(time.perf_counter() - t0, 2)}


# ------------------------------------------------------------------------------------------- the background runner
# The pipeline hands each calculation over (offer: references only, no work); one thread computes a market's bands at
# most every INTERVAL_S from the newest inputs. Local app only: the hosted build never starts the runner.

_LOCK = threading.Lock()
_INPUTS: dict = {}                # (market, chain) -> the newest calculation's inputs
_RATIOS: dict = {}                # (market, chain) -> (ET date, [ETF ratios seen that day])
_OUT: dict = {}                   # (market, chain) -> the newest bands
ROOTS = {"NQ": "NDX", "ES": "SPX"}
RESID_MAX_AGE_S = 600             # the OCC-path calculation compared with a Tradier one: at most 10 minutes apart
RESID_DAYS = 60


def _now() -> datetime:
    return datetime.now(timezone.utc)


def offer(market: str, res, snap, cfg, summary: dict) -> None:
    key = (market, snap.source)
    with _LOCK:
        _INPUTS[key] = {"res": res, "snap": snap, "cfg": cfg, "summary": summary}
        if snap.etf_ratio:
            d = snap.fetched_at.astimezone(marketcal.NY).date()
            seen = _RATIOS.get(key)
            xs = seen[1] if seen and seen[0] == d else []
            _RATIOS[key] = (d, (xs + [snap.etf_ratio])[-5000:])


def latest(market: str, chain: str) -> Optional[dict]:
    with _LOCK:
        return _OUT.get((market, chain))


def ratio_range(key) -> Optional[tuple]:
    with _LOCK:
        seen = _RATIOS.get(key)
    return (min(seen[1]), max(seen[1])) if seen and len(seen[1]) > 1 else None


class Runner:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.done: dict = {}                     # key -> (asof done, monotonic time)
        self._oi: dict = {}                      # market -> (day folders, before, history)

    def start(self) -> None:
        if np is None:                                 # no numpy (the hosted build): no bands, said on Data health
            log.info("level bands off: numpy is not installed")
            return
        def loop():
            while True:
                try:
                    self.tick()
                except Exception:                # a failed pass must not end the thread; the next one retries
                    log.exception("bands pass failed")
                time.sleep(15)
        threading.Thread(target=loop, daemon=True, name="bands").start()

    def tick(self) -> None:
        with _LOCK:
            items = list(_INPUTS.items())
        fresh = {k[0] for k, v in items if k[1] == "tradier" and v["res"].status != "UNAVAILABLE"
                 and (_now() - v["res"].asof).total_seconds() <= RESID_MAX_AGE_S}
        for key, inp in items:
            if key[1] != "tradier" and key[0] in fresh:
                continue                         # the OCC path is the shown chain only while Tradier is down
            asof = inp["res"].asof
            last = self.done.get(key)
            if last and (last[0] == asof or time.monotonic() - last[1] < INTERVAL_S):
                continue
            self.done[key] = (asof, time.monotonic())
            self.run(key, inp)

    def oi_hist(self, market: str, before: date) -> dict:
        raw = self.root / "occ_cache" / "raw"
        days = tuple(sorted(p.name for p in raw.glob("????????"))) if raw.is_dir() else ()
        got = self._oi.get(market)
        if not got or got[0] != days or got[1] != before:
            got = (days, before, oi_history(raw, self.root / "snapshots", market, ROOTS[market], before))
            self._oi[market] = got
        return got[2]

    def resid_path(self, market: str) -> Path:
        return self.root / "bands" / f"resid-{market}.json"       # Tradier-derived: this PC only

    def load_resid(self, market: str) -> dict:
        try:
            return json.loads(self.resid_path(market).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save_resid(self, market: str, day: str, by_bucket: dict) -> None:
        from .atomic import write_text
        d = self.load_resid(market)
        days = d.get("days") or {}
        days[day] = by_bucket                                     # the day's newest comparison
        days = dict(sorted(days.items())[-RESID_DAYS:])
        p = self.resid_path(market)
        p.parent.mkdir(parents=True, exist_ok=True)
        write_text(p, json.dumps({"version": VERSION, "days": days}))

    def log_path(self, market: str, chain: str, day: date) -> Path:
        """Every pass, one JSON line, by ET day: the band study's input (studies/band_width/v1.json). This PC only."""
        return self.root / "bands" / f"{market}-{chain.replace('+', '')}" / f"{day:%Y%m%d}.jsonl"

    def append_log(self, market: str, chain: str, out: dict) -> None:
        if out.get("status") != "ok":
            return
        p = self.log_path(market, chain, datetime.fromisoformat(out["asof"]).astimezone(marketcal.NY).date())
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8") as f:            # append only: a pass, once written, is never changed
                f.write(json.dumps(out, separators=(",", ":")) + "\n")
        except OSError as e:
            log.warning("could not save the bands pass: %s", e)

    def run(self, key, inp) -> None:
        market, chain = key
        res, snap, cfg, summary = inp["res"], inp["snap"], inp["cfg"], inp["summary"]
        day = res.asof.astimezone(marketcal.NY).date()
        sigma = ((summary.get("extras") or {}).get("expected_move") or {}).get("daily_points")
        if chain == "tradier" and sigma:
            with _LOCK:
                occ = _INPUTS.get((market, "occ+lse"))
            if occ and abs((occ["res"].asof - res.asof).total_seconds()) <= RESID_MAX_AGE_S:
                by = residuals(res, occ["res"], sigma)
                if by:
                    self.save_resid(market, day.isoformat(), by)
        out = compute(res, snap, cfg, summary, market, oi_hist=self.oi_hist(market, day), ratio_range=ratio_range(key),
                      resid=None if chain == "tradier" else self.load_resid(market))
        with _LOCK:
            _OUT[key] = out
        self.append_log(market, chain, out)
        log.info("bands %s %s: %s in %s s", market, chain, out.get("status"), out.get("seconds"))
