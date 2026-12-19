"""Gamma-exposure (GEX) calculation engine.

Conventions (see docs/METHODOLOGY.md for the full derivation)
-------------------------------------------------------------
For one contract i:

    base_i = s_i * OI_i * Gamma_i * M_i          change in underlying-equivalent delta per 1.0 point

    UNIT "delta_per_point" :  base_i
    UNIT "usd_per_point"   :  base_i * S          change in dollar delta per 1.0 point move
    UNIT "usd_per_1pct"    :  base_i * S * S * 0.01   change in dollar delta for a 1% move (default)

M_i is "notional units per point of underlying": 100 shares for SPX/NDX/SPY/QQQ
options, $50 for ES options, $20 for NQ options.  With that definition the same
formula yields dollars for equity-style and futures options alike.

s_i is the *assumed* dealer positioning sign.  Public open interest does not
reveal who is long or short; every sign convention is a modelling assumption.
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Optional

from .models import ChainSnapshot, OptionContract, OptionType, Quality, SourceKind
from . import marketcal, parity, pricing
from .providers.common import rebase_etf

try:                      # optional: the runtime is the standard library; numpy only makes the profile faster
    import numpy as _np
except ImportError:       # pragma: no cover - the hosted build has no numpy: the loop below gives the same numbers
    _np = None
NUMPY_MIN = 500           # contracts: below this the plain loop is as fast
NUMPY_CHUNK = 4096        # contracts per block: 201 x 4096 doubles per temporary, about 6.6 MB

YEAR_SECONDS = 365.0 * 24 * 3600

POSITIONING_MODELS = {
    # name: (call sign, put sign, description)
    "conventional": (1.0, -1.0, "Conventional approximation: dealers assumed long call gamma, short put gamma "
                                "(customers assumed to sell calls / buy puts). NOT observed positioning."),
    "dealer_short_all": (-1.0, -1.0, "Dealers assumed short all options (customers net long calls and puts)."),
    "dealer_long_all": (1.0, 1.0, "Dealers assumed long all options (customers net short calls and puts)."),
}

UNITS = {
    "usd_per_1pct": "USD change in dealer delta for a 1% underlying move",
    "usd_per_point": "USD change in dealer delta for a 1.0 point underlying move",
    "delta_per_point": "Underlying-equivalent units of delta change per 1.0 point move",
}


class ConfigError(ValueError):
    pass


@dataclass
class EngineConfig:
    positioning: str = "conventional"
    call_sign: Optional[float] = None       # only for positioning == "custom"
    put_sign: Optional[float] = None
    unit: str = "usd_per_1pct"
    include_0dte: bool = True
    max_dte: float = 45.0                   # calendar days
    expirations: Optional[list[str]] = None  # explicit ISO dates (YYYY-MM-DD); overrides max_dte
    grid_pct: float = 0.05                  # zero-gamma search range: spot * (1 +/- grid_pct)
    grid_steps: int = 201
    regime_band: float = 0.05               # |net|/gross below this -> INDETERMINATE
    zero_gamma_band_pct: float = 0.0015     # spot within this of zero gamma -> INDETERMINATE
    max_spot_age_s: float = 900.0
    min_profile_coverage: float = 0.8       # share of gross GEX that must be re-priceable for zero gamma
    recompute_greeks: str = "missing_only"  # missing_only | always
    max_far_share: float = 0.5              # >this share of gross from strikes >10% away -> data implausible
    forward_math: bool = False              # Tradier step 2: index options priced on each expiry's parity forward and
                                            # discount (gexsys/parity.py); the same-day forward places the levels

    def signs(self) -> tuple[float, float]:
        if self.positioning == "custom":
            if self.call_sign is None or self.put_sign is None:
                raise ConfigError("positioning='custom' requires call_sign and put_sign")
            if self.call_sign not in (-1.0, 1.0, -1, 1) or self.put_sign not in (-1.0, 1.0, -1, 1):
                raise ConfigError("custom signs must be +1 or -1")
            return float(self.call_sign), float(self.put_sign)
        if self.positioning not in POSITIONING_MODELS:
            raise ConfigError(f"unknown positioning model {self.positioning!r}; "
                              f"choose one of {sorted(POSITIONING_MODELS) + ['custom']}")
        c, p, _ = POSITIONING_MODELS[self.positioning]
        return c, p

    def validate(self) -> None:
        self.signs()
        if self.unit not in UNITS:
            raise ConfigError(f"unknown unit {self.unit!r}; choose one of {sorted(UNITS)}")
        if not 0 < self.grid_pct <= 0.5:
            raise ConfigError("grid_pct must be in (0, 0.5]")
        if self.grid_steps < 11:
            raise ConfigError("grid_steps must be >= 11")
        if self.max_dte < 0:
            raise ConfigError("max_dte must be >= 0")
        if self.recompute_greeks not in ("missing_only", "always"):
            raise ConfigError("recompute_greeks must be 'missing_only' or 'always'")
        if self.expirations:
            for e in self.expirations:
                try:
                    datetime.strptime(e, "%Y-%m-%d")
                except ValueError as ex:
                    raise ConfigError(f"invalid expiration {e!r}: expected YYYY-MM-DD") from ex


def unit_scale(unit: str, s: float) -> float:
    if unit == "delta_per_point":
        return 1.0
    if unit == "usd_per_point":
        return s
    if unit == "usd_per_1pct":
        return s * s * 0.01
    raise ConfigError(f"unknown unit {unit!r}")


def convert_units(value: float, from_unit: str, to_unit: str, s: float) -> float:
    """Convert an aggregate exposure between units at the same reference price s."""
    return value / unit_scale(from_unit, s) * unit_scale(to_unit, s)


@dataclass
class ContractExposure:
    contract: OptionContract
    t_years: float
    dte: float
    gamma: float
    gamma_quality: Quality
    iv: Optional[float]
    sign: float
    exposure: float
    carry: Optional[tuple[float, float]] = None   # (c_T = F_T / reference, DF): priced on its own forward
    iv_source: str = ""                           # forward_math: "quote" | "vendor" | "nearest strike"


@dataclass
class GexResult:
    underlying: str
    source_kind: str
    source: str
    asof: datetime
    spot: float
    spot_quality: str
    unit: str
    positioning: str
    positioning_note: str
    basket: list[str]
    rows: list[ContractExposure]
    by_strike: dict[float, dict]
    by_expiry: dict[str, dict]
    by_dte_bucket: dict[str, dict]
    totals: dict
    profile: list[tuple[float, float]]
    profile_coverage: float
    zero_gamma: Optional[float]
    zero_gamma_crossings: list[float]
    zero_gamma_status: str
    regime: str
    expected_move: Optional[dict]
    gamma_weighted_distance: Optional[float]
    near_spot_concentration: Optional[float]
    excluded: dict
    warnings: list[str] = field(default_factory=list)
    status: str = "OK"   # OK | DEGRADED | UNAVAILABLE
    forward: Optional[dict] = None   # forward_math: the reference used and each (root, expiry)'s parity fit


DTE_BUCKETS = [("0DTE", 0, 1), ("1DTE", 1, 2), ("2-7D", 2, 8), ("8-30D", 8, 31), ("31D+", 31, 10_000)]


def _bucket(dte_days: float) -> str:
    whole = math.floor(dte_days)
    for name, lo, hi in DTE_BUCKETS:
        if lo <= whole < hi:
            return name
    return "31D+"


def _is_futures(snap: ChainSnapshot) -> bool:
    return snap.source_kind == SourceKind.FUTURES


# warnings that make a result DEGRADED (the levels stand, but the inputs were not whole or not fresh)
DEGRADING = ("stale", "may be corrupt", "options not used")
MAX_IV = 5.0      # delayed chains quoted 600-700% "IVs" for deep in-the-money SPX calls that are pure intrinsic value; gamma
                  # at such a vol is invented, so they count as missing (stress test B1, 2026-11-10)


def contract_q(c: OptionContract, snap: ChainSnapshot) -> float:
    """The carry yield for this contract: futures options use the rate (Black-76); a converted ETF option keeps
    its ETF's dividend yield (stress test B1, 2026-11-10: QQQ legs valued with NDX's 0.7% instead of QQQ's 0.6%
    had their gamma 0.13% off, so the conversion did not conserve dollar gamma)."""
    if _is_futures(snap):
        return snap.rate
    return c.div_yield if c.div_yield is not None else snap.div_yield


def _contract_gamma_at(c: OptionContract, s: float, t: float, iv: float, snap: ChainSnapshot) -> float:
    return pricing.model_gamma(s, c.strike, t, snap.rate, contract_q(c, snap), iv, _is_futures(snap))


def _solve_iv(c: OptionContract, s: float, t: float, snap: ChainSnapshot) -> Optional[float]:
    """The IV of a two-sided quote's mid (bid above zero, as the Tradier provider's "two-sided"). A 0.00 bid is no
    market: a far call quoted 0.00 / 4.00 has a 2.00 mid worth nothing, and its solve put 50-90% IVs into the smile
    beside strikes where the vendor gave 25% (NQ 14 Dec 2026 9:30:40 AM ET: net GEX 1.09% off the recount)."""
    mid = c.mid
    if mid is None or not (c.bid or 0) > 0:
        return None
    q = contract_q(c, snap)
    return pricing.implied_vol(mid, s, c.strike, t, snap.rate, q, c.option_type == OptionType.CALL,
                               pricing.QUOTE_TOL, pricing.QUOTE_MAX_VOL_ERR)


def select_basket(snap: ChainSnapshot, cfg: EngineConfig, asof: datetime) -> list[datetime]:
    exps = []
    explicit = set(cfg.expirations or [])
    for e in snap.expirations():
        t = (e - asof).total_seconds()
        if t <= 0:
            continue
        dte = t / 86400.0
        is_0dte = e.date() == asof.astimezone(e.tzinfo).date()
        if explicit:
            if e.date().isoformat() in explicit:
                exps.append(e)
            continue
        if is_0dte and not cfg.include_0dte:
            continue
        if dte <= cfg.max_dte + 1e-9:
            exps.append(e)
    return exps


def compute(snap: ChainSnapshot, cfg: Optional[EngineConfig] = None, asof: Optional[datetime] = None,
            move_to: Optional[dict] = None) -> GexResult:
    """move_to: {"price", "time", "label"}, an index price implied by the futures (gexsys/basis.py futures_implied).
    Used only on the forward path while these options do not trade: each IV stays solved at the close's prices (the
    quotes are the close's), and gamma, the exposure scale, the walls and zero gamma are priced at this price
    (sticky strike, as gamma_profile). Without it the levels repeat the close all night (owner, 8 Dec 2026)."""
    cfg = cfg or EngineConfig()
    cfg.validate()
    asof = asof or snap.fetched_at
    if asof.tzinfo is None:
        raise ConfigError("asof must be timezone-aware")
    call_sign, put_sign = cfg.signs()
    pos_note = POSITIONING_MODELS.get(cfg.positioning, (0, 0, f"Custom signs: calls {call_sign:+.0f}, puts {put_sign:+.0f}"))[2]
    warnings = list(snap.warnings)
    excluded = {"zero_or_missing_oi": 0, "missing_greeks": 0, "expired_or_outside_basket": 0}

    if snap.spot is None or snap.spot <= 0 or not math.isfinite(snap.spot):
        return _unavailable(snap, cfg, asof, pos_note, "underlying reference price unavailable")
    s = snap.spot
    if snap.spot_time is not None and (asof - snap.spot_time).total_seconds() > cfg.max_spot_age_s:
        warnings.append(f"underlying price is stale ({(asof - snap.spot_time).total_seconds():.0f}s old)")
    if snap.spot_quality == Quality.SYNTHETIC and "SYNTHETIC data - not market data" not in warnings:
        warnings.append("SYNTHETIC data - not market data")

    basket = select_basket(snap, cfg, asof)
    basket_set = set(basket)
    if not basket:
        return _unavailable(snap, cfg, asof, pos_note, "no expirations in selected basket")

    fits, fwd_info = {}, None
    if cfg.forward_math and not _is_futures(snap):
        quoted = s
        # fitted over the whole configured chain even when cfg.expirations picks one expiry (the first-expiry tags,
        # gexsys/extras.py): a short expiry's discount comes from the long ones, and the reference from today's
        fit_set = basket_set if not cfg.expirations else set(select_basket(snap, replace(cfg, expirations=None), asof))
        s, fits, fwd_info = forward_terms(snap, fit_set | basket_set, s, asof)
        warnings += fwd_info.pop("warnings")
        # converted ETF options onto the reference's basis (their ratio was taken against the quoted index price)
        snap = replace(snap, contracts=rebase_etf(snap.contracts, s / quoted))
        fwd_info["etf_rebase"] = s / quoted
    at = s                                        # the price gamma is priced at; IVs are solved at s
    if move_to and fwd_info is not None and fwd_info.get("options_live") is False:
        at = float(move_to["price"])
        fwd_info.update(held_reference=s, reference=at, reference_source=move_to["label"],
                        moved_at=move_to["time"].isoformat(),
                        moved_futures=move_to.get("futures"), moved_basis=move_to.get("basis"))
    rows: list[ContractExposure] = []
    scale = unit_scale(cfg.unit, at)
    # the fallback when a contract has neither an IV nor a solvable mid (typically deep in the money, where the mid
    # sits below intrinsic value): every basket contract's own IV (the vendor's, else solved from its quote at the
    # quote's time), by (root, expiry), read by borrow_iv (docs/METHODOLOGY.md, "IV order"). Built before any
    # contract borrows, so the result never depends on the order of the feed.
    n_borrowed = 0
    usable = lambda v: v is not None and 0 < v <= MAX_IV
    own: dict[int, float] = {}
    for c in snap.contracts:
        if c.expiration not in basket_set:
            continue
        iv = c.iv if usable(c.iv) else None
        if iv is None:
            tq = (c.expiration - (c.greeks_time or asof)).total_seconds() / YEAR_SECONDS
            iv = _solve_iv(c, s, tq, snap) if tq > 0 else None
            iv = iv if usable(iv) else None
        if iv is not None:
            own[id(c)] = iv
    smile = iv_smiles((c, own[id(c)]) for c in snap.contracts if id(c) in own)
    # each fitted contract's own quote IV, solved once before any contract is priced: a contract whose solve is
    # refused takes its parity twin's (same root, expiry and strike, the other type) before the vendor's (launch
    # audit P1, 8 Dec 2026). Every basket contract quotes, open interest or not; the first of a duplicate is kept.
    quoted: dict = {}
    for c in snap.contracts:
        fit = fits.get((c.root, c.expiration)) if c.expiration in basket_set else None
        t = (c.expiration - asof).total_seconds() / YEAR_SECONDS
        if fit is not None and t > 0:
            iv = _quote_iv(c, t, fit, usable)
            if iv is not None:
                quoted.setdefault((c.root, c.expiration, c.strike, c.option_type), iv)
    for c in snap.contracts:
        if c.expiration not in basket_set:
            excluded["expired_or_outside_basket"] += 1
            continue
        if c.open_interest is None or c.open_interest <= 0:
            excluded["zero_or_missing_oi"] += 1
            continue
        t = (c.expiration - asof).total_seconds() / YEAR_SECONDS
        fit = fits.get((c.root, c.expiration))
        if fit is not None:
            row = _on_forward(c, t, fit, s, smile, usable, at, quoted)
            if row is None:
                excluded["missing_greeks"] += 1
                continue
            gamma, gq, iv, carry, src = row
            n_borrowed += src == "nearest strike"
            fwd_info["iv_source"][src] = fwd_info["iv_source"].get(src, 0) + 1
            sign = call_sign if c.option_type == OptionType.CALL else put_sign
            rows.append(ContractExposure(c, t, t * 365.0, gamma, gq, iv, sign,
                                         sign * c.open_interest * gamma * c.multiplier * scale, carry, src))
            continue
        if fwd_info is not None:
            fwd_info["old_path"] += 1
        iv = c.iv if usable(c.iv) else None      # a vendor IV above MAX_IV is a placeholder, not a vol
        gamma, gq = c.gamma, c.greeks_quality
        need = gamma is None or cfg.recompute_greeks == "always"
        if need:
            if iv is None:
                # solved at the quote's own time (the feed is delayed: greeks_time), priced at asof (above)
                iv = own.get(id(c))
            if iv is None:
                iv = borrow_iv(smile, c.root, c.expiration, c.strike)
                n_borrowed += iv is not None
            if iv is not None and iv > 0:
                gamma, gq = _contract_gamma_at(c, at, t, iv, snap), Quality.MODEL_CALC
            elif cfg.recompute_greeks == "always":
                gamma = None              # never fall back to the vendor's rounded gamma in this mode
        if gamma is None or not math.isfinite(gamma) or gamma < 0:
            excluded["missing_greeks"] += 1
            continue
        sign = call_sign if c.option_type == OptionType.CALL else put_sign
        exp_val = sign * c.open_interest * gamma * c.multiplier * scale
        rows.append(ContractExposure(c, t, t * 365.0, gamma, gq, iv, sign, exp_val))

    if not rows:
        return _unavailable(snap, cfg, asof, pos_note, "no contracts with both open interest and gamma")
    s = at                                        # everything from here (walls, zero gamma, the result) is at that price
    # Plausibility guard: real chains concentrate gamma near the money.  If most exposure sits far
    # away, the source's OI/IV near the money is missing or broken (e.g. a feed blanked overnight) - refuse.
    gross0 = sum(abs(r.exposure) for r in rows)
    far = sum(abs(r.exposure) for r in rows if abs(r.contract.strike / s - 1.0) > 0.10)
    if gross0 > 0 and far / gross0 > cfg.max_far_share:
        return _unavailable(snap, cfg, asof, pos_note,
                            f"data implausible: {far / gross0:.0%} of exposure is >10% from price "
                            "(near-the-money open interest/IV missing at this source)")

    by_strike: dict[float, dict] = {}
    by_expiry: dict[str, dict] = {}
    by_bucket: dict[str, dict] = {}
    for r in rows:
        k = r.contract.level_strike
        d = by_strike.setdefault(k, {"call": 0.0, "put": 0.0, "net": 0.0, "abs": 0.0, "call_oi": 0.0, "put_oi": 0.0})
        side = "call" if r.contract.option_type == OptionType.CALL else "put"
        d[side] += r.exposure
        d[side + "_oi"] += r.contract.open_interest
        d["net"] += r.exposure
        d["abs"] += abs(r.exposure)
        ek = r.contract.expiration.date().isoformat()
        e = by_expiry.setdefault(ek, {"call": 0.0, "put": 0.0, "net": 0.0, "abs": 0.0, "dte": round(r.dte, 3)})
        e[side] += r.exposure
        e["net"] += r.exposure
        e["abs"] += abs(r.exposure)
        b = by_bucket.setdefault(_bucket(r.dte), {"net": 0.0, "abs": 0.0})
        b["net"] += r.exposure
        b["abs"] += abs(r.exposure)
    by_strike = dict(sorted(by_strike.items()))

    nets = [v["net"] for v in by_strike.values()]
    gross = sum(abs(r.exposure) for r in rows)
    totals = {
        "net": sum(r.exposure for r in rows),
        "call": sum(r.exposure for r in rows if r.contract.option_type == OptionType.CALL),
        "put": sum(r.exposure for r in rows if r.contract.option_type == OptionType.PUT),
        "gross": gross,
        "positive_strikes_sum": sum(n for n in nets if n > 0),
        "negative_strikes_sum": sum(n for n in nets if n < 0),
        "contracts_used": len(rows),
    }
    # gamma density: net exposure per point of strike spacing (comparable across grids)
    strikes = list(by_strike)
    for i, k in enumerate(strikes):
        lo = strikes[i - 1] if i > 0 else None
        hi = strikes[i + 1] if i + 1 < len(strikes) else None
        gaps = [g for g in ((k - lo) if lo else None, (hi - k) if hi else None) if g]
        spacing = sum(gaps) / len(gaps) if gaps else 1.0
        by_strike[k]["density_per_point"] = by_strike[k]["net"] / spacing

    profile, coverage = gamma_profile(rows, snap, cfg, s)
    crossings = find_crossings(profile)
    if coverage < cfg.min_profile_coverage:
        zg, zg_status = None, f"UNAVAILABLE: only {coverage:.0%} of gross GEX has IV for re-pricing"
        warnings.append(zg_status)
    elif not crossings:
        zg, zg_status = None, f"NO CROSSING within +/-{cfg.grid_pct:.1%} of reference"
    else:
        zg = min(crossings, key=lambda x: abs(x - s))
        zg_status = "ESTIMATE" if len(crossings) == 1 else f"ESTIMATE ({len(crossings)} crossings; nearest to reference selected)"

    regime = classify_regime(totals["net"], gross, s, zg, cfg)
    em = expected_move(rows, snap, s, asof)
    gw = sum(abs(v["net"]) * abs(k - s) for k, v in by_strike.items())
    gabs = sum(abs(v["net"]) for v in by_strike.values())
    near = sum(v["abs"] for k, v in by_strike.items() if abs(k - s) <= 0.01 * s)

    status = "OK"
    if excluded["missing_greeks"] > 0:
        warnings.append(f"{excluded['missing_greeks']} contracts excluded for missing Greeks/IV")
    if n_borrowed:
        warnings.append(f"{n_borrowed} contracts without a usable IV used the nearest strike's IV (same expiration)")
    # stale prices, a damaged feed, or the ETF chain dropped because its price was wrong: say so
    if any(m in w for w in warnings for m in DEGRADING) or coverage < cfg.min_profile_coverage:
        status = "DEGRADED"

    return GexResult(
        underlying=snap.underlying, source_kind=snap.source_kind.value, source=snap.source, asof=asof,
        spot=s, spot_quality=snap.spot_quality.value, unit=cfg.unit, positioning=cfg.positioning,
        positioning_note=pos_note, basket=[e.date().isoformat() for e in basket], rows=rows,
        by_strike=by_strike, by_expiry=by_expiry, by_dte_bucket=by_bucket, totals=totals,
        profile=profile, profile_coverage=coverage, zero_gamma=zg, zero_gamma_crossings=crossings,
        zero_gamma_status=zg_status, regime=regime, expected_move=em,
        gamma_weighted_distance=(gw / gabs) if gabs else None,
        near_spot_concentration=(near / gross) if gross else None,
        excluded=excluded, warnings=warnings, status=status, forward=fwd_info,
    )


def forward_terms(snap: ChainSnapshot, basket: set, s: float, asof: datetime) -> tuple[float, dict, dict]:
    """Parity fits for the European index contracts in the basket (gexsys/parity.py), and the reference price:
    the same-day expiry's forward when it fitted (its carry to the close is under a point), else the quoted spot.
    Returns (reference, {(root, expiry): Fit usable for pricing}, info for the result)."""
    groups: dict = {}
    v5 = {"pass": 0}
    for c in snap.contracts:
        if c.expiration not in basket or c.exercise_style != "european" or c.div_yield is not None:
            continue
        why = parity.quote_check(c.root, c.bid, c.ask)
        v5[why or "pass"] = v5.get(why or "pass", 0) + 1
        if why is None:
            t = (c.expiration - asof).total_seconds() / YEAR_SECONDS
            groups.setdefault((c.root, c.expiration), (t, {}))[1].setdefault(c.strike, {})[c.option_type] = c
    legs = {}
    for key, (t, by_k) in groups.items():
        lg = [parity.Leg(k, d[OptionType.CALL].mid, d[OptionType.PUT].mid,
                         d[OptionType.CALL].ask - d[OptionType.CALL].bid, d[OptionType.PUT].ask - d[OptionType.PUT].bid)
              for k, d in by_k.items() if OptionType.CALL in d and OptionType.PUT in d]
        legs[key] = (t, lg)
    fits = parity.fit_chain(legs, s, snap.rate) if legs else {}
    usable = {k: f for k, f in fits.items() if f.forward is not None and f.ok}
    today = asof.astimezone(marketcal.NY).date()
    same_day = sorted((f for f in usable.values() if f.expiry.astimezone(marketcal.NY).date() == today), key=lambda f: f.t)
    warnings = []
    nearest = sorted(usable.values(), key=lambda f: f.t)
    state = marketcal.session_state(asof)
    # live quotes: the cash session, or Cboe's overnight session for its roots (inside the futures' hours; not weekends)
    live = state == "RTH" or bool(nearest and nearest[0].root in marketcal.GTH_ROOTS and state == "ETH")
    if not live and nearest:
        # the cash market is closed and these options do not trade now: their forward is the last session's quotes
        # (7 Dec 2026, 05:00 UTC: NDXP's read 26,859.7 against the official close 26,895.39), so the close stands
        ref, ref_src = s, f"quoted price (the market is closed and {nearest[0].root} options do not trade now)"
    elif same_day:
        ref, ref_src = same_day[0].forward, f"{same_day[0].root} {today.isoformat()} parity forward"
    elif nearest:
        # no expiry today (a weekend, a holiday): the nearest forward carried back, S = F exp(-(r - q) T), with the
        # fit's own rate and the configured dividend yield. Tradier's index "last" was 250 NDX points off on 6 Dec.
        f0 = nearest[0]
        ref = f0.forward * math.exp(-(f0.rate - snap.div_yield) * f0.t)
        ref_src = (f"{f0.root} {f0.expiry.astimezone(marketcal.NY).date().isoformat()} parity forward carried back "
                   f"{f0.t * 365:.1f} days (r {f0.rate:.2%}, q {snap.div_yield:.2%})")
    else:
        ref, ref_src = s, "quoted price (no parity forward fitted)"
    failed = [f"{k[0]} {k[1].date().isoformat()}: {f.why}" for k, f in fits.items() if k not in usable]
    if failed:
        warnings.append(f"{len(failed)} expiries without a parity fit use the old rate/dividend path: " + "; ".join(failed[:3]))
    info = {"reference": ref, "reference_source": ref_src, "options_live": live, "quoted_price": s, "v5": v5, "old_path": 0, "iv_source": {},
            "fits": [{"root": k[0], "expiry": k[1].isoformat(), "t_days": round(f.t * 365, 4), "forward": f.forward,
                      "df": f.df, "rate": f.rate, "method": f.method, "n": f.n, "resid_rms": f.resid_rms,
                      "ok": k in usable, "why": f.why, "fallback": f.fallback}
                     for k, f in sorted(fits.items(), key=lambda kv: kv[1].t)],
            "warnings": warnings}
    return ref, usable, info


def iv_smiles(pairs) -> dict:
    """{(root, expiry): [(strike, iv), ...] by strike, and (None, expiry): the same over every root}; several IVs at
    one strike (the call and the put, or two roots) are averaged."""
    acc: dict = {}
    for c, iv in pairs:
        for key in ((c.root, c.expiration), (None, c.expiration)):
            acc.setdefault(key, {}).setdefault(c.strike, []).append(iv)
    return {k: sorted((x, sum(v) / len(v)) for x, v in d.items()) for k, d in acc.items()}


def borrow_iv(smile: dict, root: str, expiration, strike: float) -> Optional[float]:
    """The fallback IV (docs/METHODOLOGY.md, "IV order"): the same root and expiry if it has any IV, else the same
    expiry over every root; linear in strike between the nearest IVs below and above, flat beyond the ends."""
    pts = smile.get((root, expiration)) or smile.get((None, expiration))
    if not pts:
        return None
    i = bisect.bisect_left(pts, (strike, -math.inf))
    if i < len(pts) and pts[i][0] == strike:
        return pts[i][1]
    if i == 0:
        return pts[0][1]
    if i == len(pts):
        return pts[-1][1]
    (k0, v0), (k1, v1) = pts[i - 1], pts[i]
    return v0 + (v1 - v0) * (strike - k0) / (k1 - k0)


def _quote_iv(c: OptionContract, t: float, fit, usable) -> Optional[float]:
    """Black-76 on the fit's (F, DF) from the mid, when the quote passes V5 and the solve is usable; else None.
    Solved at the quote's own time when the provider set one (outside cash hours: the last session's quotes,
    gexsys/providers/tradier.py quote_clock), on the same forward and the same rate; gamma is priced now. Solved
    at now, Friday's NDXP quotes squeezed into Monday's hours read a 53% daily IV (7 Dec 2026 replay, 09:00 UTC)."""
    if parity.quote_check(c.root, c.bid, c.ask) is not None:
        return None
    tq = t if c.greeks_time is None else (c.expiration - c.greeks_time).total_seconds() / YEAR_SECONDS
    tq = tq if tq > 0 else t
    iv, _why = parity.implied_vol(c.mid, fit.forward, c.strike, tq, fit.df ** (tq / t), c.option_type == OptionType.CALL)
    return iv if iv is not None and usable(iv) else None


def _on_forward(c: OptionContract, t: float, fit, ref: float, smile: dict, usable,
                at: Optional[float] = None, quoted: Optional[dict] = None) -> Optional[tuple]:
    """(gamma, quality, iv, carry, IV source) for a contract of a fitted (root, expiry), or None.
    IV: the mid on (F, DF) when the quote passes V5; else its parity twin's (the same root, expiry and strike, the
    other type, from its own quote: put-call parity gives both one IV); else the vendor's (ORATS) IV; else the
    nearest strike's. `quoted`: every fitted contract's quote IV by (root, expiry, strike, type), from compute."""
    if t <= 0:
        return None
    if quoted is None:
        quoted = {}
        iv = _quote_iv(c, t, fit, usable)
        if iv is not None:
            quoted[(c.root, c.expiration, c.strike, c.option_type)] = iv
    iv = quoted.get((c.root, c.expiration, c.strike, c.option_type))
    src = "quote" if iv is not None else ""
    if iv is None:
        other = OptionType.PUT if c.option_type == OptionType.CALL else OptionType.CALL
        iv = quoted.get((c.root, c.expiration, c.strike, other))
        src = "parity twin" if iv is not None else ""
    if iv is None:
        vendor = c.vendor_iv if c.vendor_iv is not None else c.iv
        if usable(vendor):
            iv, src = vendor, "vendor"
    if iv is None:
        iv = borrow_iv(smile, c.root, c.expiration, c.strike)
        src = "nearest strike" if iv is not None else src
    if iv is None:
        return None
    cT = fit.forward / ref
    # priced at `at` when the futures moved the reference overnight: the forward moves with it (F = cT x at), cT stays
    g = parity.spot_gamma(fit.forward if at is None or at == ref else cT * at, c.strike, t, fit.df, iv, cT)
    if not math.isfinite(g) or g < 0:
        return None
    return g, Quality.MODEL_CALC, iv, (cT, fit.df), src


def gamma_profile(rows: list[ContractExposure], snap: ChainSnapshot, cfg: EngineConfig,
                  s: float) -> tuple[list[tuple[float, float]], float]:
    """Net modeled exposure as a function of a hypothetical underlying price.

    Method: sticky-strike.  Each contract keeps its implied volatility and time
    to expiry (no decay over the grid); gamma is *recomputed* with the pricing
    model at every grid price P, and the unit scale uses P.  Open interest and
    positioning signs are held constant.
    """
    priceable = [r for r in rows if r.iv is not None and r.iv > 0]
    gross = sum(abs(r.exposure) for r in rows)
    coverage = (sum(abs(r.exposure) for r in priceable) / gross) if gross else 0.0
    lo, hi = s * (1 - cfg.grid_pct), s * (1 + cfg.grid_pct)
    n = cfg.grid_steps
    # Each contract's terms that do not depend on the grid price, computed once instead of at every grid point.
    # The arithmetic is pricing.bsm_gamma's, term for term and in the same order (Black-76: q = r), so every
    # value is bit-identical to calling it; that call was ~60% of a refresh (perf_profile, 2026-11-13).
    prep = [profile_term(r, snap) for r in priceable]
    grid = [lo + (hi - lo) * i / (n - 1) for i in range(n)]
    if _np is not None and len(prep) >= NUMPY_MIN:
        return _profile_numpy(prep, grid, cfg.unit), coverage
    return _profile_loop(prep, grid, cfg.unit), coverage


def profile_term(r: ContractExposure, snap: ChainSnapshot, iv: Optional[float] = None, strike: Optional[float] = None,
                 oi: Optional[float] = None) -> tuple:
    """One contract's grid-independent terms for the profile: (K, drift, vol sqrt T, discount, vol, sqrt T, sign x OI,
    multiplier). iv / strike / oi replace the row's own (gexsys/bands.py draws); left out, the engine's own values.
    The arithmetic is pricing.bsm_gamma's, term for term and in the same order (Black-76: q = r)."""
    c = r.contract
    t = max(r.t_years, pricing.MIN_T)
    vol = max(r.iv if iv is None else iv, pricing.MIN_VOL)
    k = c.strike if strike is None else strike
    w = r.sign * (c.open_interest if oi is None else oi)
    sq = math.sqrt(t)
    if r.carry is not None:
        # on its own forward: F = c_T * P, Gamma_P = DF * c_T * n(d1) / (P vol sqrt T) with
        # d1 = (ln(P/K) + ln c_T + vol^2 T / 2) / (vol sqrt T): the same shape, drift ln c_T, discount DF * c_T
        ct, df = r.carry
        return (k, math.log(ct) + 0.5 * vol * vol * t, vol * sq, df * ct, vol, sq, w, c.multiplier)
    q = contract_q(c, snap)
    return (k, (snap.rate - q + 0.5 * vol * vol) * t, vol * sq, math.exp(-q * t), vol, sq, w, c.multiplier)


def _profile_loop(prep: list, grid: list[float], unit: str) -> list[tuple[float, float]]:
    """The reference: one contract at a time, pricing.bsm_gamma's arithmetic term for term."""
    log, exp, root2pi = math.log, math.exp, pricing.SQRT_2PI
    out = []
    for p in grid:
        sc = unit_scale(unit, p)
        tot = 0.0
        for k, drift, vs, dq, vol, sq, w, mult in prep:
            d1 = (log(p / k) + drift) / vs
            tot += w * (dq * (exp(-0.5 * d1 * d1) / root2pi) / (p * vol * sq)) * mult * sc
        out.append((p, tot))
    return out


def _profile_numpy(prep: list, grid: list[float], unit: str) -> list[tuple[float, float]]:
    """The same sum with numpy, in blocks of contracts. Equal to _profile_loop up to rounding: the order of the
    additions differs, so the recount bound is relative to the gross (sum of |terms|), never to the net, which can
    be near zero (tests/test_profile_numpy.py: 1e-12 x gross)."""
    a = _np.array([row[:6] for row in prep], dtype=float)
    k, drift, vs, dq, vol, sq = a.T
    wm = _np.array([row[6] * row[7] for row in prep], dtype=float)
    pg = _np.array(grid, dtype=float)[:, None]
    tot = _np.zeros(len(grid))
    for i in range(0, len(prep), NUMPY_CHUNK):
        j = slice(i, i + NUMPY_CHUNK)
        d1 = (_np.log(pg / k[j]) + drift[j]) / vs[j]
        tot += (wm[j] * (dq[j] * (_np.exp(-0.5 * d1 * d1) / pricing.SQRT_2PI) / (pg * vol[j] * sq[j]))).sum(axis=1)
    return [(p, float(t) * unit_scale(unit, p)) for p, t in zip(grid, tot)]


def find_crossings(profile: list[tuple[float, float]]) -> list[float]:
    """Prices where the profile changes sign, by linear interpolation between grid points."""
    xs = []
    for (p0, v0), (p1, v1) in zip(profile, profile[1:]):
        if v0 == 0.0:
            if not xs or abs(xs[-1] - p0) > 1e-9:
                xs.append(p0)
            continue
        if v0 * v1 < 0:
            xs.append(p0 + (p1 - p0) * (-v0) / (v1 - v0))
    return xs


def classify_regime(net: float, gross: float, s: float, zg: Optional[float], cfg: EngineConfig) -> str:
    if gross <= 0:
        return "INDETERMINATE"
    if abs(net) / gross < cfg.regime_band:
        return "INDETERMINATE"
    if zg is not None and abs(s - zg) / s < cfg.zero_gamma_band_pct:
        return "INDETERMINATE"
    return "POSITIVE" if net > 0 else "NEGATIVE"


def expected_move(rows: list[ContractExposure], snap: ChainSnapshot, s: float, asof: datetime) -> Optional[dict]:
    """1-sigma move to the nearest expiry from ATM IV, plus ATM straddle mid when quoted."""
    if not rows:
        return None
    nearest = min(r.contract.expiration for r in rows)
    sub = [r for r in rows if r.contract.expiration == nearest]
    # nearest strike with both a call and a put: one side alone can carry a skewed vendor IV
    both = ({r.contract.strike for r in sub if r.contract.option_type == OptionType.CALL and r.iv}
            & {r.contract.strike for r in sub if r.contract.option_type == OptionType.PUT and r.iv})
    atm_k = min(both or {r.contract.strike for r in sub}, key=lambda k: abs(k - s))
    atm = [r for r in sub if r.contract.strike == atm_k]
    ivs = [r.iv for r in atm if r.iv]
    t = atm[0].t_years
    out = {"expiration": nearest.date().isoformat(), "atm_strike": atm_k, "t_years": t}
    if ivs:
        iv = sum(ivs) / len(ivs)
        out.update({"atm_iv": iv, "one_sigma_points": s * iv * math.sqrt(t)})
    mids = {r.contract.option_type: r.contract.mid for r in atm}
    if mids.get(OptionType.CALL) is not None and mids.get(OptionType.PUT) is not None:
        out["straddle_mid_points"] = mids[OptionType.CALL] + mids[OptionType.PUT]
    return out if len(out) > 3 else None


def _unavailable(snap, cfg, asof, pos_note, reason) -> GexResult:
    return GexResult(
        underlying=snap.underlying, source_kind=snap.source_kind.value, source=snap.source, asof=asof,
        spot=snap.spot or float("nan"), spot_quality=snap.spot_quality.value, unit=cfg.unit,
        positioning=cfg.positioning, positioning_note=pos_note, basket=[], rows=[], by_strike={},
        by_expiry={}, by_dte_bucket={}, totals={"net": None, "gross": None}, profile=[], profile_coverage=0.0,
        zero_gamma=None, zero_gamma_crossings=[], zero_gamma_status="UNAVAILABLE", regime="UNAVAILABLE",
        expected_move=None, gamma_weighted_distance=None, near_spot_concentration=None,
        excluded={}, warnings=list(snap.warnings) + [reason], status="UNAVAILABLE",
    )


def diff(prev: dict, cur: dict) -> dict:
    """Compare two level summaries (as produced by levels.summarize)."""
    out = {}
    for key in ("zero_gamma", "call_wall", "put_wall", "max_positive", "max_negative"):
        a, b = _lvl(prev, key), _lvl(cur, key)
        out[key] = None if a is None or b is None else b - a
    pn, cn = prev.get("net"), cur.get("net")
    out["net_change"] = None if pn is None or cn is None else cn - pn
    out["regime_changed"] = prev.get("regime") != cur.get("regime")
    out["prev_regime"] = prev.get("regime")
    # concentration shift: total-variation distance between normalized |net| by strike
    pa, ca = prev.get("abs_by_strike") or {}, cur.get("abs_by_strike") or {}
    sp, sc = sum(pa.values()), sum(ca.values())
    if sp > 0 and sc > 0:
        keys = set(pa) | set(ca)
        out["concentration_shift"] = 0.5 * sum(abs(pa.get(k, 0) / sp - ca.get(k, 0) / sc) for k in keys)
    else:
        out["concentration_shift"] = None
    return out


def _lvl(d: dict, key: str) -> Optional[float]:
    v = d.get(key)
    if isinstance(v, dict):
        return v.get("price")
    return v
