"""What other components read from the GEX and feeds components: the briefings snapshot and the
track record's pre-open levels.

This is the only place that knows both sides, so feature packages stay independent of each other.
Shape: see briefings/compose.py.
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone

from feeds import hostswitch, weekinfo
from gexsys import bias, export, marketcal, session
from gexsys.mapping import FUTURES, round_to_tick
from trackrecord import prices

log = logging.getLogger(__name__)


def _p(v):
    return v.get("price") if isinstance(v, dict) else v


def prev_close(w, now: datetime, factor: float, offset: float) -> dict | None:
    """The levels at the last cash close before `now`, in futures prices at TODAY's basis (so a change is a change in
    the level, not in the basis): the brief's "what changed". None when that session was not saved."""
    d = now.astimezone(marketcal.NY).date()
    for _ in range(10):
        if marketcal.is_trading_day(d):
            close = datetime.combine(d, marketcal.rth_close(d), marketcal.NY)
            if close <= now:
                s = session._session_snapshot(w.store.root / w.key, marketcal.rth_open_dt(d), close + timedelta(minutes=20))
                if not s:
                    return None
                tick = FUTURES[w.cfg.market].tick_size
                fut = lambda v: None if _p(v) is None else round_to_tick(_p(v) * factor + offset, tick)
                em = ((s.get("extras") or {}).get("expected_move") or {}).get("daily_points")
                return {"day": d.isoformat(), "zero_gamma": fut(s.get("zero_gamma")), "call_wall": fut(s.get("call_wall")),
                        "put_wall": fut(s.get("put_wall")), "regime": s.get("regime"), "em": em * factor if em else None}
        d -= timedelta(days=1)
    return None


def market_snapshot(w) -> dict | None:
    r = w.result
    if not r or r["summary"].get("status") == "UNAVAILABLE":
        return None
    s = r["summary"]
    L = r.get("mapped") or s                          # futures prices when mapped, else index prices
    X = L.get("extras") or {}
    em, near, b = X.get("expected_move") or {}, X.get("nearest") or {}, r.get("bias")
    mp = (r.get("mapped") or {}).get("mapping") or {}
    factor, offset = mp.get("factor") or 1.0, mp.get("offset") or 0.0
    return {
        "factor": factor, "offset": offset,
        "prev": prev_close(w, datetime.fromisoformat(s["asof"]), factor, offset) if s.get("asof") else None,
        "market": w.cfg.market, "price": L.get("futures_equiv_of_ref") or s.get("ref_price"),
        "asof": s.get("asof"), "quality": s.get("ref_quality"),
        "options": (s.get("options_source") or w.cfg.source) + ("+" + s["etf"] if s.get("etf") else ""),
        "regime": s.get("regime"), "net": s.get("net"),
        "zero_gamma": _p(L.get("zero_gamma")), "call_wall": _p(L.get("call_wall")),
        "put_wall": _p(L.get("put_wall")), "abs_gamma": _p(L.get("abs_gamma")),
        "nearest": {"label": near.get("label"), "zero_gamma": _p(near.get("zero_gamma")),
                    "call_wall": _p(near.get("call_wall")), "put_wall": _p(near.get("put_wall"))},
        "em": {"anchor": em.get("anchor_fut", em.get("anchor")), "daily": em.get("daily_points_fut", em.get("daily_points")),
               "weekly": em.get("weekly_points_fut", em.get("weekly_points")), "weekly_expiry": em.get("weekly_expiry")},
        "bias": {k: b.get(k) for k in ("bias", "confidence", "day_type", "target", "range", "summary")} if b else None,
        "delta": r.get("delta"),
        "backup": bool(s.get("backup")),              # an estimate from the OCC backup (gexsys/providers/occ.py)
        "chain": s.get("chain"),                       # tradier, or occ+vix / occ+lse: which estimate (the brief's data line)
    }


def saved_market(w, s: dict) -> dict:
    """market_snapshot's shape from a SAVED calculation (its summary file): the futures prices at the mapping saved with
    it, as the live result maps them. For a brief rebuilt after the open from what was saved before it."""
    fm = s.get("futures_map") or {}
    factor, offset = fm.get("factor") or 1.0, fm.get("offset") or 0.0
    tick = FUTURES[w.cfg.market].tick_size
    fut = lambda v: None if _p(v) is None else round_to_tick(_p(v) * factor + offset, tick)
    em = (s.get("extras") or {}).get("expected_move") or s.get("expected_move") or {}
    near = (s.get("extras") or {}).get("nearest") or {}
    scale = lambda x: None if x is None else x * factor
    return {
        "factor": factor, "offset": offset,
        "prev": prev_close(w, datetime.fromisoformat(s["asof"]), factor, offset),
        "market": w.cfg.market, "price": s["ref_price"] * factor + offset if s.get("ref_price") is not None else None,
        "asof": s.get("asof"), "quality": s.get("ref_quality"),
        "options": (s.get("options_source") or w.cfg.source) + ("+" + s["etf"] if s.get("etf") else ""),
        "regime": s.get("regime"), "net": s.get("net"),
        "zero_gamma": fut(s.get("zero_gamma")), "call_wall": fut(s.get("call_wall")),
        "put_wall": fut(s.get("put_wall")), "abs_gamma": fut(s.get("abs_gamma")),
        "nearest": {"label": near.get("label"), "zero_gamma": fut(near.get("zero_gamma")),
                    "call_wall": fut(near.get("call_wall")), "put_wall": fut(near.get("put_wall"))},
        "em": {"anchor": None if em.get("anchor") is None else em["anchor"] * factor + offset,
               "daily": scale(em.get("daily_points")), "weekly": scale(em.get("weekly_points")),
               "weekly_expiry": em.get("weekly_expiry")},
        "bias": None, "delta": None,
        "backup": bool(s.get("backup")), "chain": s.get("chain"),
        "capture": s.get("capture"),                   # "cloud": the private repo's capture while this PC was off
    }


def snapshot_before_open(gex, feeds, d: date, now: datetime | None = None) -> dict | None:
    """The briefing context of session d as it stood before its 9:30 ET open, from saved calculations only (each
    worker's newest usable one before the open, a full Tradier chain before an estimate): for a NY AM brief written
    after the open, when this PC slept through 9:00 AM (upgrade plan 3.4, 18 Dec 2026). None before the open, when
    the live context is still the pre-open one."""
    now = now or datetime.now(timezone.utc)
    if now < marketcal.rth_open_dt(d):
        return None
    ctx = snapshot(gex, feeds, markets=[])
    for w in gex.workers.values():
        if getattr(w, "silent", False):
            continue
        seen = sorted(_before_open(w, d), key=lambda ts: (not ts[1].get("backup"), ts[0]))
        if seen:
            ctx["markets"].append(saved_market(w, seen[-1][1]))
    return ctx


def snapshot(gex, feeds, markets: list | None = None) -> dict:
    """gex: GexComponent (its workers), feeds: FeedsComponent. markets: given (snapshot_before_open), or the live ones."""
    if markets is None:
        markets = [m for m in (market_snapshot(w) for w in gex.workers.values() if not getattr(w, "silent", False)) if m]
    # an empty list must mean "nothing scheduled", never "the calendar did not load" (verify-all 3.3, 13 Dec 2026: the
    # brief said "no high- or medium-impact events" whatever the reason)
    cal_off = None
    try:
        cal = feeds.calendar.get()
        events = cal.get("events", [])
        if not cal.get("fetched_at"):
            cal_off = "the economic calendar has not loaded yet"
    except Exception:
        log.warning("briefing context: the economic calendar could not be read", exc_info=True)
        events, cal_off = [], "the economic calendar could not be read"
    try:
        posts = feeds.posts.get().get("posts", [])
    except Exception:
        log.warning("briefing context: the posts feed could not be read", exc_info=True)
        posts = []
    return {"now": datetime.now(timezone.utc).isoformat(), "markets": markets, "events": events, "posts": posts,
            "calendar_off": cal_off}


# ---------------------------------------------------------------- the weekly recap's prices
WEEK_INDEXES = {"S&P 500": "^GSPC", "Nasdaq-100": "^NDX", "Dow": "^DJI", "Russell 2000": "^RUT", "VIX": "^VIX"}
WEEK_MARKETS = {"10-year yield": "^TNX", "dollar": "DX-Y.NYB", "oil": "CL=F"}
WEEK_SECTORS = {"Technology": "XLK", "Communication": "XLC", "Consumer Discretionary": "XLY", "Consumer Staples": "XLP", "Financials": "XLF",
                "Health Care": "XLV", "Industrials": "XLI", "Energy": "XLE", "Materials": "XLB", "Real Estate": "XLRE", "Utilities": "XLU"}


def week_data(feeds, end: date) -> dict:
    """Everything the weekly recap reads for the week ending `end` (see briefings/weekly.py). Each source may fail on its own."""
    bars = lambda table: {name: prices.yahoo_daily(sym) for name, sym in table.items()}
    try:
        w = feeds.screener.weights()
    except Exception:
        log.warning("weekly recap: index weights could not be read", exc_info=True)
        w = {}
    weights = {"S&P 500": w.get("ES") or {}, "Nasdaq-100": w.get("NQ") or {}}
    monday = end - timedelta(days=end.weekday())
    try:
        held = feeds.positioning.get().get("markets") or {}
    except Exception:
        log.warning("weekly recap: positioning could not be read", exc_info=True)
        held = {}
    return {"positioning": held, "indexes": bars(WEEK_INDEXES), "markets": bars(WEEK_MARKETS), "sectors": bars(WEEK_SECTORS), "weights": weights,
            "closes": weekinfo.closes(sorted({s for t in weights.values() for s in t})),
            "earnings": weekinfo.earnings(monday - timedelta(days=3), end), "economy": weekinfo.economy(monday, end),
            "calendars_off": hostswitch.why_off(weekinfo.EARNINGS), "headlines": weekinfo.headlines}


# ---------------------------------------------------------------- track record: the levels known before an open
PRE_OPEN_WINDOW = timedelta(hours=30)          # the plan must come from the evening before or later


def plan_input(market: str, s: dict, bias: dict | None) -> dict:
    """A stored summary (index points) in the shape the track record freezes (see trackrecord/score.py)."""
    X = s.get("extras") or {}
    em = X.get("expected_move") or {}
    return {"market": market, "underlying": s.get("underlying"), "asof": s.get("asof"), "ref": s.get("ref_price"),
            "em": em.get("daily_points"), "em_iv": em.get("daily_iv"), "regime": s.get("regime"), "net": s.get("net"),
            "zg": _p(s.get("zero_gamma")), "cw": _p(s.get("call_wall")), "pw": _p(s.get("put_wall")),
            "ag": _p(s.get("abs_gamma")), "bias": bias, **({"rebuilt": s["rebuilt"]} if s.get("rebuilt") else {})}


def open_paste(w, s: dict, d: date, open_: datetime) -> str | None:
    """The TradingView paste as it stood at d's 09:30 open, for backtesting: built from the same snapshot as the
    plan, marked bt=yyyymmdd (the indicator then labels it a backtest instead of stale and stays silent), with the
    closing levels of the sessions before it (H). No futures factor: the chart maps it live, like any paste."""
    try:
        p = export.pine_payload(s, w.cfg.market, w.cfg.source, w.cfg.method, provider=s.get("provider", ""))
    except (KeyError, TypeError, ValueError):
        return None
    prior = session.prior_levels(w.store.root / w.key, open_)
    return export.add_tokens(p, {"bt": f"{d:%Y%m%d}", "H": session.history_token(prior)})


def pre_open(gex, d: date, chain: str | None = None) -> dict:
    """{market: plan input or None} from the last saved calculation timestamped before d's 09:30 ET open.

    Reads the snapshot files every worker saves, so it works the same in the local app and in the hosted
    build, and for a session that has already started. The bias is recomputed for that open.
    chain="occ+lse": only the smile estimate's snapshots (this PC's separate series, trackrecord/smile_series.py),
    labelled with their chain and without a paste (that series grades levels, not pastes).
    chain="occ+vix": the OCC estimate's public series (trackrecord/occ_series.py OccPublicRecord): its snapshots, with
    the 09:30 paste (the owner, 4 Dec 2026), flagged on an early close.
    chain="tradier": this PC's Tradier record (trackrecord/tradier_series.py): full Tradier chains only (never the OCC
    fallback the same folder holds), from this PC or a cloud capture (with its seal), with the 09:30 paste (kept in
    that record's local folder only). Otherwise estimates are never used."""
    from .occ_seed import early_close, in_series
    LOCAL_ONLY = ("tradier",)        # the owner's Tradier chain is this PC's only: never in the public main record
    open_ = marketcal.rth_open_dt(d)
    out: dict = {}
    for w in gex.workers.values():
        m = w.cfg.market
        if out.get(m):
            continue
        best = None
        take = (in_series if chain == "occ+vix" else (lambda s: s.get("chain") == chain and not (chain == "tradier" and s.get("backup")))) if chain \
            else (lambda s: not s.get("backup") and s.get("chain") not in LOCAL_ONLY)
        for t, s in _before_open(w, d):
            if take(s) and (best is None or t > best[0]):
                best = (t, s)
        if best:
            s = best[1]
            inp = plan_input(m, s, bias.compute(s, open_ - timedelta(minutes=1)))
            if chain == "occ+vix":
                out[m] = dict(inp, chain=chain, early_close=early_close(d), paste=open_paste(w, s, d, open_))
            elif chain == "tradier":
                out[m] = dict(inp, chain=chain, paste=open_paste(w, s, d, open_),
                              frozen_from="cloud" if s.get("capture") == "cloud" else "pc",
                              **({"cloud_seal": s["cloud_seal"]} if s.get("cloud_seal") else {}))
            else:
                out[m] = dict(inp, chain=chain, paste=None) if chain else dict(inp, paste=open_paste(w, s, d, open_))
        else:
            out.setdefault(m, None)
    return out


def _before_open(w, d: date):
    """(asof, summary) of every usable calculation a worker saved in the pre-open window of session d."""
    open_ = marketcal.rth_open_dt(d)
    # the evening before or later: never the previous MORNING, whose data is a day old (30 h alone reached it)
    lo = max(open_ - PRE_OPEN_WINDOW, marketcal.rth_close_dt(marketcal.previous_trading_day(d)))
    base = w.store.root / w.key
    for day in sorted({lo.astimezone(timezone.utc).date() + timedelta(days=i) for i in range(3)}):
        for f in sorted((base / day.strftime("%Y%m%d")).glob("*.json")):
            if f.name.endswith(".chain.json"):
                continue
            try:
                s = json.loads(f.read_text(encoding="utf-8"))
                t = datetime.fromisoformat(s["asof"])
            except (OSError, ValueError, KeyError):
                continue
            if lo <= t < open_ and s.get("status") != "UNAVAILABLE" \
                    and ((s.get("extras") or {}).get("expected_move") or {}).get("daily_points"):
                yield t, s


def estimates_only(gex, d: date, market: str) -> str | None:
    """Why the main record has no plan for (d, market) when calculations were saved before the open but every one was
    an estimate (OCC open interest with modeled vols): it grades full quoted chains only (defect 37, 2 Dec). None
    when that is not the reason."""
    seen = [s for w in gex.workers.values() if w.cfg.market == market for _, s in _before_open(w, d)]
    if seen and all(s.get("backup") for s in seen):
        return ("only estimates were saved before the open (OCC open interest with modeled vols); this record grades "
                "full quoted option chains only, from public sources (the Tradier chain on this PC stays out of it by design): "
                "see the OCC and smile records")
    return None
