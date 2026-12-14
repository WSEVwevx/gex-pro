"""One end-to-end calculation cycle: fetch -> normalize -> GEX -> levels ->
mapping -> diff -> Pine payload -> store -> alerts."""
from __future__ import annotations

import dataclasses
import logging
from datetime import datetime, timezone
from typing import Optional

from . import clock as clk
from . import engine as eng
from .alerts import AlertEngine
from .config import MarketConfig
from .export import pine_payload
from .ladder import build_ladder, heat_profile
from .bias import compute as compute_bias
from .extras import compute_extras
from .levels import summarize
from .mapping import FUTURES, SOURCES, MappingContext, MappingError, map_summary
from .marketcal import last_close, session_state
import time as _time
from .models import Quality
from .normalize import normalize
from .storage import SnapshotStore

log = logging.getLogger(__name__)


def _carry(cfg: MarketConfig, s, st, note: str = "") -> Optional[tuple]:
    from .basis import carry_fair_value
    fv = carry_fair_value(cfg.market, cfg.source, s, st, cfg.futures_ref.get("rate"), cfg.futures_ref.get("div_yield"))
    if not fv:
        return None
    fp, code, r, q = fv
    return fp, st, f"carry-model fair value for {code} (r {r:.2%}, dividend {q:.2%}){note}; market price differs by a few points", s, st


def _futures_ref(cfg: MarketConfig, snap, override: Optional[tuple], provider=None) -> tuple:
    """(futures price, futures time, mode, source price, source time) used for the basis."""
    s, st = snap.spot, snap.spot_time
    if override:
        return override[0], override[1], "manual", s, st
    mode = cfg.futures_ref.get("mode", "none")
    # Tradier's NDX is a derived value with no quote time: the basis is then looked up at the snapshot's fetch time
    # (the 15-minute futures / index median up to then, so the last close's outside cash hours). Without it NQ had
    # no futures mapping at all on the Tradier path (fac=0 in the paste, 7 Dec 2026). The shown "as of" is unchanged.
    if mode in ("observed", "carry") and st is None and s:
        st = snap.fetched_at
    if mode == "manual" and cfg.futures_ref.get("price"):
        t = cfg.futures_ref.get("time")
        return float(cfg.futures_ref["price"]), datetime.fromisoformat(t) if t else st, "manual", s, st
    if mode == "synthetic_basis" and s:
        return s * float(cfg.futures_ref.get("factor", 1.0105)), st, "synthetic", s, st
    if mode == "observed" and s and st:
        from .basis import observed_basis
        ob = observed_basis(cfg.source, st)
        if ob:
            return s * ob[0], st, ob[2], s, st
        c = _carry(cfg, s, st, " - measured basis unavailable")
        if c:
            return c
    if mode == "carry" and s and st:
        c = _carry(cfg, s, st)
        if c:
            return c
    return None, None, "none", s, st


def backup_trim(summary: dict, note: str = "OCC open interest + VIX-family vols: an estimate (one vol per expiry, no skew)") -> None:
    """The OCC chain (no per-strike vols): keep only the levels that matched the full chain's in the 2026-11-19 comparison
    (all-expiry zero gamma, walls, absolute-gamma and largest +GEX strikes; the first-expiry C1 and P1, within 0.06
    expected moves) and drop the rest (0DTE flip, the lower ranks, Ab1, largest -GEX: 0.2 to 1.5 expected moves off)."""
    summary["max_negative"] = None
    n = (summary.get("extras") or {}).get("nearest")
    if n:
        n["zero_gamma"] = n["call_wall"] = n["put_wall"] = None
        for key in ("ranked", "ranked_etf"):
            if n.get(key):
                n[key] = {"call": n[key].get("call", [])[:1], "put": n[key].get("put", [])[:1], "abs": []}
    if summary.get("ranked"):
        summary["ranked"] = {side: v[:1] for side, v in summary["ranked"].items()}
    summary["backup"] = note


def _saved_map(m: dict) -> dict:
    """The mapping as it was shown, with its inputs (launch audit P3, 8 Dec 2026): the factor alone could not be
    re-checked, because the futures price and the options price it came from were not kept."""
    keep = ("factor", "offset", "method", "futures_ref", "futures_time", "source_ref", "source_time", "futures_ref_mode")
    return {k: m.get(k) for k in keep}


def _forward_overnight(fwd: Optional[dict], asof: datetime) -> bool:
    """True when the reference is a parity forward from options trading outside the cash session (Cboe's GTH)."""
    import re
    from . import marketcal
    # "SPXW 2026-12-14 parity forward", never "quoted price (no parity forward fitted)"
    return bool(fwd and fwd.get("options_live") and re.match(r"\S+ \d{4}-\d{2}-\d{2} parity forward", fwd.get("reference_source") or "")
                and marketcal.session_state(asof) != "RTH")


def run_pipeline(cfg: MarketConfig, provider, store: Optional[SnapshotStore] = None,
             alerts: Optional[AlertEngine] = None, futures_ref: Optional[tuple] = None) -> dict:
    src = SOURCES[cfg.source]
    snap = provider.fetch_snapshot(cfg.source, cfg.engine.max_dte, cfg.engine.include_0dte)
    snap = normalize(snap)
    ecfg = cfg.engine
    if src.kind.value != "FUT" and session_state(snap.fetched_at) != "RTH":
        # cash index / ETF is not trading: its last close is the correct reference, not "stale" - but anything
        # older than that close is (a flat 4-day allowance let a Tuesday-evening chain stamped Sunday pass)
        since_close = (snap.fetched_at - last_close(snap.fetched_at)).total_seconds()
        ecfg = dataclasses.replace(cfg.engine, max_spot_age_s=since_close + cfg.engine.max_spot_age_s)
        snap.warnings.append("cash market closed - reference is the last close; levels from last session's data")
    if ecfg.forward_math and snap.source != "tradier":
        # the parity forward needs live two-sided quotes: only the Tradier chain has them (OCC has none; LSE's are
        # trades), so every other chain keeps the quoted price and the old rate/dividend path (docs/METHODOLOGY.md 4a)
        ecfg = dataclasses.replace(ecfg, forward_math=False)
    move_to = None
    if ecfg.forward_math and snap.source == "tradier" and session_state(snap.fetched_at) == "ETH":
        # the options are the close's but the futures trade: price their gamma where the futures are (the engine
        # applies it only while these options do not trade; SPXW trades overnight and keeps its own forward)
        from .basis import futures_implied
        move_to = futures_implied(cfg.source, snap.spot, snap.fetched_at)
    held_why = move_to.pop("why", None) if move_to else None
    move_to = move_to or None
    res = eng.compute(snap, ecfg, asof=snap.fetched_at, move_to=move_to)
    summary = summarize(res, cfg.levels)
    if held_why and res.forward and res.forward.get("options_live") is False:
        # held at the close, and why: in the log and with the levels (the 8 Dec 1:16 AM CT pass held without a word);
        # only where these options are not trading (SPXW trades overnight: ES is never "held")
        log.warning("%s levels held at the close: %s", cfg.market, held_why)
        summary["warnings"].append(f"levels held at the close: {held_why}")
    summary["extras"] = compute_extras(snap, ecfg, res)
    summary["heat"] = heat_profile(res)                    # net GEX by price band, for the heatmap history
    summary["clock"] = _clock(res, snap, ecfg, summary)    # the charm clock: today's chain at later times (model)
    from . import bands
    bands.offer(cfg.market, res, snap, ecfg, summary)      # the level bands: computed in the background (local app)
    if snap.source == "occ+vix":
        backup_trim(summary)
    elif snap.source == "occ+lse":
        # the full ladder (C1-C7, P1-P7, Ab1-Ab3, the 0DTE flip, the largest -GEX): each strike has its own vol here,
        # unlike the VIX-family curve that the trim was set for (owner, 2 Dec 2026: "get my levels back"). Still an
        # estimate: the note marks it, and the paste says prov=OCCLSE and zgs=E. The smile's fit report stays local.
        info = getattr(provider, "smile_info", None) or None
        live = (info or {}).get("live")
        summary["backup"] = ("OCC open interest + today's live per-strike smile (LSE trades): an estimate"
                             + ("" if live["zero_dte"] else " (no 0DTE smile yet)") if live else
                             "OCC open interest + the previous session's per-strike smile: an estimate (0DTE left out)")
        summary["smile"] = info
    summary["chain"] = snap.source
    summary["market"] = cfg.market
    summary["options_source"] = cfg.source
    summary["tv_ref_symbol"] = src.tv_symbol
    summary["ref_time"] = snap.spot_time.isoformat() if snap.spot_time else None
    if res.forward and res.forward.get("moved_at"):
        summary["ref_time"] = res.forward["moved_at"]          # the futures bar the reference came from
    elif _forward_overnight(res.forward, snap.fetched_at):
        # Cboe's overnight session: the reference is the option quotes' own parity forward, so it has their time, not
        # the index's Friday close (site sweep, 14 Dec 2026: "Dec 11, 4:00 PM ET" over a Monday 1:31 AM price)
        summary["ref_time"] = snap.fetched_at.isoformat()

    summary["etf"] = next((c.root for c in snap.contracts if c.group_strike is not None), None)
    summary["provider"] = getattr(provider, "last_label", None) or getattr(provider, "label", getattr(provider, "name", "?").upper())
    mapped, map_note = None, ""
    fprice, ftime, fmode, sprice, stime = _futures_ref(cfg, snap, futures_ref, provider)
    method = cfg.method
    try:
        ctx = MappingContext(cfg.market, cfg.source, method, fprice, ftime, sprice, stime,
                             max_skew_s=float(cfg.mapping.get("max_skew_s", 60)),
                             calendar_spread=cfg.mapping.get("calendar_spread"))
        if method in ("ratio", "offset") and fprice is None:
            map_note = "no futures reference in service; mapping is done live in TradingView"
        elif res.status != "UNAVAILABLE":
            mapped = map_summary(summary, ctx)
            mapped["mapping"]["futures_ref_mode"] = fmode
            # futures-space equivalent of the options reference price (for distances on the website)
            mapped["futures_equiv_of_ref"] = ctx.map_price(res.spot or snap.spot)   # the engine's reference (forward path: F0)
            mapped["clock"] = _clock_mapped(summary.get("clock"), ctx.map_price)
    except MappingError as e:
        map_note = f"mapping refused: {e}"
        summary["warnings"].append(map_note)
    summary["mapping_note"] = map_note

    store_key = f"{cfg.market}-{summary['provider']}"   # each source has its own history
    # compare with the last USABLE result: one blanked refresh must not make the next good one look like
    # every level "appeared" and the regime changed from UNAVAILABLE (stress test F1)
    prev = store.latest(store_key, usable=True) if store else None
    if prev and prev.get("seeded"):           # history restored from the state-seed branch: levels only, not a full result
        prev = None
    delta = eng.diff(prev, summary) if prev else None
    gq = "SYN" if snap.spot_quality == Quality.SYNTHETIC else _greeks_label(res)
    factor = mapped["mapping"]["factor"] if mapped else None
    offset = mapped["mapping"]["offset"] if mapped else 0.0
    payload = pine_payload(summary, cfg.market, cfg.source, method, factor=factor, offset=offset,
                           greeks_quality=gq, delta=delta,
                           provider=summary["provider"]) if res.status != "UNAVAILABLE" else ""
    if store:
        # the saved copy keeps the mapping it was shown with, so a replay maps each snapshot as it was (gexsys/timeline.py)
        store.save(store_key, dict(summary, futures_map=_saved_map(mapped["mapping"])) if mapped else summary, raw=snap)
    # compare like with like: the stored previous summary is in index points, so is `summary`
    # (comparing it with the futures-mapped levels reported the basis as a several-hundred-tick "shift")
    # an outage is reported by the stale check, not as level alerts
    fired = alerts.evaluate(cfg.market, prev, summary, FUTURES[cfg.market].tick_size) if alerts and res.status != "UNAVAILABLE" else []
    return {
        "summary": summary, "mapped": mapped, "delta": delta, "pine": payload, "alerts": fired,
        "bias": compute_bias(mapped or summary, datetime.now(timezone.utc)),
        "profile": [{"price": p, "net": v} for p, v in res.profile],
        "by_strike": [{"strike": k, "call": v["call"], "put": v["put"], "net": v["net"]}
                      for k, v in res.by_strike.items()],
        "ladder": build_ladder(res, snap) if res.status != "UNAVAILABLE" else None,
        "computed_at": datetime.now(timezone.utc).isoformat(),
    }


def _clock(res, snap, ecfg, summary: dict) -> dict:
    """The charm clock for this calculation (gexsys/clock.py), timed; a failure is reported, never raised."""
    if res.status == "UNAVAILABLE":
        return {"status": "unavailable", "reason": "no calculation", "version": clk.VERSION}
    t0 = _time.perf_counter()
    try:
        em = (summary.get("extras") or {}).get("expected_move") or {}
        out = clk.clock(res, snap, ecfg, levels=clk.levels_of(summary), sigma=em.get("daily_points"))
    except Exception as e:                               # the levels must not fail because the clock did
        log.exception("charm clock failed")
        out = {"status": "unavailable", "reason": f"clock failed: {type(e).__name__}", "version": clk.VERSION}
    clk.TIMING[summary.get("underlying") or "?"] = round(_time.perf_counter() - t0, 3)   # for Data health, not the result
    return out


def _clock_mapped(c: Optional[dict], to_fut) -> Optional[dict]:
    """The clock's prices in futures, with the same mapping as the other live levels; percentages and flow unchanged."""
    if not c or c.get("status") != "ok":
        return c
    m = lambda x: None if x is None else to_fut(x)
    hs = [dict(h, zero_gamma=m(h["zero_gamma"]), call_wall=m(h["call_wall"]), put_wall=m(h["put_wall"])) for h in c["horizons"]]
    return dict(c, horizons=hs, pin_candidate=m(c.get("pin_candidate")), ref_price=m(c.get("ref_price")),
                levels_at={k: m(v) for k, v in (c.get("levels_at") or {}).items()})


def _greeks_label(res) -> str:
    qs = {r.gamma_quality for r in res.rows}
    if qs == {Quality.PROVIDER_CALC}:
        return "PROV"
    if qs == {Quality.MODEL_CALC}:
        return "CALC"
    return "MIX" if qs else "NA"
