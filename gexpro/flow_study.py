"""Who bought, who sold: the dealer-sign test (fix 2, notes/prompts/fix-1245.md PR 4; studies/positioning_v1.json,
written before any result). Local only: it reads Tradier's saved responses (never public).

For each session whose tape is final (gexpro/tradier_tape.py), per market:
  1. the 11:00 AM ET pass: the last calculation pass that ends at or before 11:00, rebuilt from the saved responses
     through the Tradier provider and gexsys/engine.py compute; its net must equal the saved snapshot's within 1e-9
     relative, else the session is excluded and named;
  2. every trade of the pass's contracts from the open to 11:00, classified against the newest quote of the same
     contract saved at or before it, at most 90 s old (gexsys/flow.py); N_c = buys - sells;
  3. GEX_adj = GEX_OI + sum (-N_c) x gamma_c x multiplier_c x scale, and walls from the engine's own rule on each;
  4. the afternoon from the index quotes saved with each pass, 11:00 to the close (index points).
A session qualifies when >= 80% of the 0-7 DTE volume within 5% of the 11:00 spot is classified.
Measures M1 (Spearman of net GEX vs range / EM, Fisher z, adjusted - OI) and M2 (walls held, adjusted - OI): one
confirmatory test at 60 qualifying sessions (31-60 the test half), Holm at 0.05; before that descriptive, "unproven".
Results per session are written once, when the session's tape is final, to <base>/flow/<day>_<market>.json.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import random
import threading
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from gexsys import atomic, config as gconfig, engine, flow, levels, marketcal
from gexsys.models import OptionType
from gexsys.extras import compute_extras
from gexsys.normalize import normalize
from gexsys.providers import tradier, tradier_raw
from gexsys.providers.tradier_replay import Opener, load

log = logging.getLogger("gexpro.flow_study")

ROOT = Path(__file__).resolve().parents[1]
DEFINITION = ROOT / "studies" / "positioning_v1.json"
CUTOFF = dtime(11, 0)
MARKETS = (("NQ", "NDX", "free_nq.json"), ("ES", "SPX", "free_es.json"))
NEAR, NEAR_DTE, QUALIFY = 0.05, 7.0, 0.80
NET_TOL = 1e-9
MAX_PASS_AGE = timedelta(minutes=5)   # the pass ends within 5 minutes before 11:00 (and starts after the open)
EVERY_S = 10 * 60


def definition() -> tuple[dict, str]:
    raw = DEFINITION.read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()[:12]


# ---------------------------------------------------------------- reading the saved responses
def day_folders(raw_root: Path, under: str, d: date, ahead: int = 3) -> list[Path]:
    """The ET-day folders that may hold day d's responses: d's own (chains, quotes) and the next few (its tape is
    fetched after the close, settled after the next open)."""
    out = [raw_root / under / (d + timedelta(days=i)).strftime("%Y%m%d") for i in range(ahead + 1)]
    return [f for f in out if f.is_dir()]


def read_day(raw_root: Path, under: str, d: date, cutoff: datetime) -> dict:
    """{"quotes": {symbol: [(t, bid, ask)]} up to the cutoff, "ticks": {symbol: [(t, price, size)]} of d's trade
    window up to the cutoff, "index": [(t, last)] for the whole of d}. Times: epoch seconds."""
    start, _ = marketcal.option_trade_window(d)
    want = (start.strftime("%Y-%m-%d %H:%M"))
    quotes: dict = {}
    ticks: dict = {}
    index: list = []
    c = cutoff.timestamp()
    folders = day_folders(raw_root, under, d)
    for i, folder in enumerate(folders):
        for f in sorted(folder.glob("*.gz")):
            try:
                head, body = tradier_raw.read(f)
                if body is None and head.get("same_as"):
                    body = tradier_raw.read(folder / head["same_as"])[1]
            except Exception:              # noqa: BLE001 - unreadable: skipped (the archive flags it)
                continue
            if body is None or head.get("status") != 200:
                continue
            path, params = head.get("path"), head.get("params") or {}
            t = datetime.fromisoformat(head["fetched_at"]).timestamp()
            if path == "/markets/timesales":
                if params.get("start") != want:
                    continue
                data = json.loads(body)
                rows = ((data.get("series") or {}) if isinstance(data.get("series"), dict) else {}).get("data") or []
                rows = rows if isinstance(rows, list) else [rows]
                got = [(x["timestamp"] / 1000.0, float(x["price"]), float(x.get("volume") or 0)) for x in rows
                       if x.get("timestamp") is not None and x.get("price") is not None and x["timestamp"] / 1000.0 < c]
                old = ticks.get(params.get("symbol"))
                if old is None or len(got) > len(old):          # a settled refetch is complete: the longer wins
                    ticks[params.get("symbol")] = sorted(got)
                continue
            if i:                                               # chains and quotes: day d's own folder only
                continue
            if path == "/markets/options/chains" and t <= c:
                opts = ((json.loads(body).get("options") or {}) or {}).get("option") or []
                for o in opts if isinstance(opts, list) else [opts]:
                    quotes.setdefault(o["symbol"], []).append((t, o.get("bid"), o.get("ask")))
            elif path == "/markets/quotes" and params.get("symbols", "").split(",")[0] == under:
                q = ((json.loads(body).get("quotes") or {}).get("quote"))
                q = q[0] if isinstance(q, list) else q
                if q and q.get("last") is not None:
                    index.append((t, float(q["last"])))
    for v in quotes.values():
        v.sort(key=lambda x: x[0])
    index.sort()
    return {"quotes": quotes, "ticks": ticks, "index": index}


def cause(row: dict, tape_state: dict) -> Optional[str]:
    """A non-qualifying row's reason, or the cause when the tape knows it: a day with no chain (a refused key) is
    named as such, not by its symptom (no 11:00 AM pass)."""
    tape = (tape_state.get("days") or {}).get(row.get("session")) or {}
    if not row.get("qualifies") and tape.get("status") == "no chain" and tape.get("why"):
        return tape["why"]
    return row.get("why")


# ---------------------------------------------------------------- the 11:00 pass
def pass_at(folder: Path, under: str, cutoff: datetime, cfg,
            when: Callable[[datetime], Optional[datetime]] = lambda t0: None
            ) -> tuple[Optional[engine.GexResult], str, Optional[tuple]]:
    """(result, why, (start, end)): the last pass whose next pass starts at or before the cutoff (so every response
    of it was fetched before the cutoff), rebuilt through the provider and the engine, dated when(start) if given (the
    saved snapshot's as-of time: the live pass took its clock just before its first response, and a rebuild dated at
    that response, 0.8 s later, gave a net 6e-7 off, so every session would have failed the 1e-9 check; 12 Dec 2026)."""
    calls, starts = load(folder, until=cutoff.astimezone(marketcal.NY).strftime("%H%M%S"))
    st = sorted(t for t, s in starts if s.split(",")[0] == under)
    open_ = marketcal.rth_open_dt(cutoff.astimezone(marketcal.NY).date())
    ok = [(a, b) for a, b in zip(st, st[1:]) if b <= cutoff and a >= open_ and cutoff - b <= MAX_PASS_AGE]
    if not ok:
        return None, "no complete calculation pass was saved between 10:55 and 11:00 AM ET", None
    t0, t1 = ok[-1]
    at = when(t0) or t0
    p = tradier.TradierProvider(token="replay", opener=Opener(calls, t0, t1), clock=at.timestamp,
                                limiter=type("L", (), {"wait": lambda self: None})())
    try:
        snap = p.fetch_snapshot(under, cfg.max_dte, cfg.include_0dte)
    except Exception as e:                 # noqa: BLE001 - named, never hidden
        return None, f"the 11:00 AM ET pass could not be rebuilt: {type(e).__name__}", (t0, t1)
    snap = normalize(snap)                     # as gexsys/pipeline.py run_once, before the engine
    if snap.fetched_at > cutoff:
        return None, "the rebuilt pass is dated after 11:00 AM ET", (t0, t1)
    res = engine.compute(snap, cfg, snap.fetched_at)
    res.extras_em = (compute_extras(snap, cfg, res).get("expected_move") or {}).get("daily_points")   # the site's EM
    return res, "", (t0, t1)


def saved_asof(snap_root: Path, market: str, t0: datetime) -> Optional[datetime]:
    """The as-of time of the saved Tradier snapshot of the pass whose first response was saved at t0: the latest
    as-of from 30 s before t0 to 1 s after (passes in the session are about a minute apart)."""
    best = None
    for day in sorted({(t0 - timedelta(seconds=30)).astimezone(timezone.utc).date(), t0.astimezone(timezone.utc).date()}):
        folder = snap_root / f"{market}-TRADIER" / day.strftime("%Y%m%d")
        for f in sorted(folder.glob("*.json")) if folder.is_dir() else []:
            if f.name.endswith(".chain.json"):
                continue
            try:
                s = json.loads(f.read_text(encoding="utf-8"))
                a = datetime.fromisoformat(s["asof"])
            except (OSError, ValueError, KeyError):
                continue
            if s.get("chain") == "tradier" and not s.get("backup") and \
                    t0 - timedelta(seconds=30) <= a <= t0 + timedelta(seconds=1) and (best is None or a > best):
                best = a
    return best


def saved_net(snap_root: Path, market: str, asof: datetime) -> Optional[float]:
    """The saved Tradier snapshot of the same pass (same asof, within 1 s): its net."""
    folder = snap_root / f"{market}-TRADIER" / asof.astimezone(timezone.utc).strftime("%Y%m%d")
    for f in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        if f.name.endswith(".chain.json"):
            continue
        try:
            s = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if s.get("chain") == "tradier" and not s.get("backup") and s.get("asof") and \
                abs(datetime.fromisoformat(s["asof"]).timestamp() - asof.timestamp()) <= 1.0:
            return s.get("net")
    return None


def walls(by_strike: dict, spot: float, side_filter: bool = True) -> dict:
    """gexsys/levels.py's rule on {strike: {"call", "put"}}: the largest |call| (|put|) exposure strike, at or above
    (at or below) spot when side_filter. Equal to levels.summarize's walls (tests/test_flow.py checks it)."""
    out = {}
    for side, above, key in (("call", True, "call_wall"), ("put", False, "put_wall")):
        c = [(float(k), v[side]) for k, v in by_strike.items() if v[side] != 0]
        if side_filter:
            c = [(k, v) for k, v in c if (k >= spot if above else k <= spot)]
        out[key] = max(c, key=lambda kv: abs(kv[1]))[0] if c else None
    return out


def scale_ok(res: engine.GexResult) -> bool:
    """Every row's exposure is sign x OI x gamma x multiplier x the unit scale at the result's spot (1e-9 rel)."""
    s = engine.unit_scale(res.unit, res.spot)
    return all(abs(r.exposure - r.sign * r.contract.open_interest * r.gamma * r.contract.multiplier * s)
               <= 1e-9 * max(1.0, abs(r.exposure)) for r in res.rows)


# ---------------------------------------------------------------- part 1, the same day: the 11:00 pass
def capture_pass(raw_root: Path, snap_root: Path, d: date, market: str, under: str, cfg) -> dict:
    """The 11:00 AM ET pass, rebuilt by the code that made the day's snapshots (run the same day, after 11:00) and
    checked against the saved snapshot; kept per contract so the later flow step needs no engine at all."""
    out = {"session": d.isoformat(), "market": market}
    cut, close = datetime.combine(d, CUTOFF, marketcal.NY), marketcal.rth_close_dt(d)
    if close <= cut:
        return dict(out, why="an early close at or before 11:00 AM ET")
    folder = raw_root / under / d.strftime("%Y%m%d")
    if not folder.is_dir():
        return dict(out, why="no Tradier response was saved that day")
    res, why, span = pass_at(folder, under, cut, cfg, when=lambda t0: saved_asof(snap_root, market, t0))
    if res is None:
        return dict(out, why=why)
    out.update(start=span[0].isoformat(), end=span[1].isoformat(), asof=res.asof.isoformat())
    if not res.rows or res.status == "UNAVAILABLE":
        return dict(out, why="the 11:00 AM ET pass has no usable contracts")
    if not scale_ok(res):
        return dict(out, why="the engine's exposures do not follow its own unit rule at this pass")
    sv = saved_net(snap_root, market, res.asof)
    if sv is None:
        return dict(out, why="no saved snapshot of the 11:00 AM ET pass to check the rebuild against")
    if abs(res.totals["net"] - sv) > NET_TOL * max(1.0, abs(sv)):
        return dict(out, why=f"the rebuilt net {res.totals['net']:.6g} differs from the saved {sv:.6g}")
    return pass_dict(out, res, sv)


def pass_dict(out: dict, res: engine.GexResult, saved: Optional[float]) -> dict:
    """What part 2 needs from a checked pass: per contract [symbol, level strike, side, strike, dte, gamma,
    multiplier, exposure], per strike call and put exposure, and the OI-only walls from levels.summarize."""
    summ = levels.summarize(res)
    return dict(out, why=None, saved_net=saved, asof=res.asof.isoformat(), spot=res.spot, unit=res.unit, scale=engine.unit_scale(res.unit, res.spot),
                em=getattr(res, "extras_em", None), net=res.totals["net"],
                walls_oi={k: (summ.get(k) or {}).get("price") for k in ("call_wall", "put_wall")},
                by_strike={str(k): {"call": v["call"], "put": v["put"]} for k, v in res.by_strike.items()},
                rows=[[r.contract.symbol, r.contract.level_strike,
                       "call" if r.contract.option_type == OptionType.CALL else "put", r.contract.strike, r.dte,
                       r.gamma, r.contract.multiplier, r.exposure] for r in res.rows])


def adjust(p: dict, n: dict[str, float]) -> tuple[float, dict]:
    """(net, {strike: {"call", "put"}}) with today's flow: each contract's exposure + (-N_c) x gamma x multiplier x
    scale."""
    bs = {k: dict(v) for k, v in p["by_strike"].items()}
    net = p["net"]
    for sym, lk, side, _, _, gamma, mult, _ in p["rows"]:
        add = -(n.get(sym) or 0.0) * gamma * mult * p["scale"]
        if add:
            bs[str(lk)][side] += add
            net += add
    return net, bs


# ---------------------------------------------------------------- part 2, once the tape is final
def session(p: dict, data: dict, d: date) -> dict:
    """One session's flow result from its saved 11:00 pass and the day's quotes, ticks and index quotes."""
    out = {"session": p["session"], "market": p["market"], "roll_week": marketcal.roll_week(d), "qualifies": False}
    if p.get("why"):
        return dict(out, why=p["why"])
    o = marketcal.rth_open_dt(d).timestamp()
    c, close = datetime.combine(d, CUTOFF, marketcal.NY).timestamp(), marketcal.rth_close_dt(d).timestamp()
    s = p["spot"]
    tot = {k: 0.0 for k in flow.LABELS}
    near_vol = near_cls = at_mid = 0.0
    n: dict[str, float] = {}
    calls_net = puts_net = 0.0
    for sym, lk, side, _, dte, _, _, _ in p["rows"]:
        tr = data["ticks"].get(sym) or []
        if not tr:
            continue
        labels = flow.classify(tr, data["quotes"].get(sym) or [], flow.root_of(sym))
        keep = [(x, lab) for x, lab in zip(tr, labels) if o <= x[0] < c]
        if not keep:
            continue
        tt, ll = [x for x, _ in keep], [lab for _, lab in keep]
        cn = flow.counts(tt, ll)
        for k, v in cn.items():
            tot[k] += v
        n[sym] = flow.net(tt, ll)
        if side == "call":
            calls_net += n[sym]
        else:
            puts_net += n[sym]
        if dte <= NEAR_DTE and abs(lk / s - 1.0) <= NEAR:      # the index-scaled strike (QQQ, SPY: x the ratio)
            near_vol += sum(cn.values())
            near_cls += flow.classified(cn)
            at_mid += cn["buy_tick"] + cn["sell_tick"]
    net_adj, bs = adjust(p, n)
    em = p.get("em")
    cover = near_cls / near_vol if near_vol else None
    out.update(asof=p["asof"], spot=s, scale=p["scale"], em=em, counts=tot, near_volume=near_vol,
               near_classified=near_cls, near_at_mid=at_mid, coverage=cover,
               customers_net={"calls": calls_net, "puts": puts_net}, contracts_with_flow=sum(1 for v in n.values() if v),
               net_oi=p["net"], net_adj=net_adj, walls_oi=p["walls_oi"], walls_adj=walls(bs, s))
    after = [(t, x) for t, x in data["index"] if c <= t <= close]
    if len(after) < 2 or not em:
        return dict(out, why="no index quotes saved from 11:00 AM ET to the close" if len(after) < 2
                    else "the 11:00 AM ET pass has no expected move")
    hi, lo, last = max(x for _, x in after), min(x for _, x in after), after[-1][1]
    out["afternoon"] = {"high": hi, "low": lo, "close": last, "n": len(after), "range_em": (hi - lo) / em,
                        "walls_oi": wall_outcomes(out["walls_oi"], s, em, hi, lo, last),
                        "walls_adj": wall_outcomes(out["walls_adj"], s, em, hi, lo, last)}
    if cover is None or cover < QUALIFY:
        return dict(out, why=f"{0 if cover is None else 100 * cover:.0f}% of near-term volume classified "
                    f"({100 * QUALIFY:.0f}% needed)")
    return dict(out, qualifies=True, why=None)


def wall_outcomes(walls: dict, s: float, em: float, hi: float, lo: float, close: float) -> dict:
    """The track record's rule (trackrecord/score.py) from 11:00: touched within 0.05 EM, held if the close stays on
    the near side."""
    out = {}
    for k, above in (("call_wall", True), ("put_wall", False)):
        lv = walls.get(k)
        if lv is None:
            out[k] = None
            continue
        tol = 0.05 * em
        touched = hi >= lv - tol if above else lo <= lv + tol
        beyond = close > lv if above else close < lv
        out[k] = {"level": lv, "touched": touched, "held": touched and not beyond}
    return out


# ---------------------------------------------------------------- the measures
def spearman(x: list[float], y: list[float]) -> Optional[float]:
    if len(x) < 3:
        return None

    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(v):
            j = i
            while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2 + 1
            i = j + 1
        return r
    rx, ry = ranks(x), ranks(y)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    sxy = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    sxx, syy = sum((a - mx) ** 2 for a in rx), sum((b - my) ** 2 for b in ry)
    return sxy / math.sqrt(sxx * syy) if sxx and syy else None


def fisher(r: float) -> float:
    r = max(-0.999999, min(0.999999, r))
    return 0.5 * math.log((1 + r) / (1 - r))


def m1(rows: list[dict]) -> Optional[float]:
    zs = []
    for m in ("NQ", "ES"):
        ss = [r for r in rows if r["market"] == m]
        y = [r["afternoon"]["range_em"] for r in ss]
        a, b = spearman([r["net_adj"] for r in ss], y), spearman([r["net_oi"] for r in ss], y)
        if a is not None and b is not None:
            zs.append(fisher(a) - fisher(b))
    return sum(zs) / len(zs) if zs else None


def m2(rows: list[dict]) -> Optional[float]:
    def rate(key):
        xs = [w["held"] for r in rows for w in r["afternoon"][key].values() if w and w["touched"]]
        return sum(xs) / len(xs) if xs else None
    a, b = rate("walls_adj"), rate("walls_oi")
    return None if a is None or b is None else a - b


def measures(rows: list[dict], defn: dict) -> dict:
    """Descriptive below the test's session count; at it, the test half with a day bootstrap and Holm."""
    q = sorted((r for r in rows if r.get("qualifies")), key=lambda r: (r["session"], r["market"]))
    days = sorted({r["session"] for r in q})
    need = defn["test"]["sessions"]
    out = {"qualifying_days": len(days), "qualifying": len(q), "need": need, "roll_week": sum(r["roll_week"] for r in q),
           "M1": m1(q), "M2": m2(q)}
    if len(days) < need:
        return dict(out, status="unproven")
    test = set(days[need // 2:need])
    rows_t = [r for r in q if r["session"] in test]
    by_day: dict = {}
    for r in rows_t:
        by_day.setdefault(r["session"], []).append(r)
    keys = sorted(by_day)
    rng, b = random.Random(defn["bootstrap"]["seed"]), defn["bootstrap"]["B"]
    alpha = defn["test"]["alpha"]
    draws = {"M1": [], "M2": []}
    for _ in range(b):
        pick = [r for _ in keys for r in by_day[keys[rng.randrange(len(keys))]]]
        for k, f in (("M1", m1), ("M2", m2)):
            v = f(pick)
            if v is not None:
                draws[k].append(v)
    res = {}
    for k, f in (("M1", m1), ("M2", m2)):
        xs = sorted(draws[k])
        v = f(rows_t)
        if v is None or not xs:
            res[k] = {"value": v, "p": None}
            continue
        lo_q, hi_q = alpha / 4, 1 - alpha / 4                 # a 1 - alpha/2 interval
        p = min(1.0, 2 * min(sum(x <= 0 for x in xs), sum(x >= 0 for x in xs)) / len(xs))
        res[k] = {"value": v, "ci": [xs[int(lo_q * (len(xs) - 1))], xs[int(hi_q * (len(xs) - 1))]], "p": p}
    tested = sorted((m["p"], k) for k, m in res.items() if m["p"] is not None)
    still = True
    for i, (p, k) in enumerate(tested):
        ok = still and p <= alpha / (len(tested) - i)
        still = ok
        good = res[k]["value"] < 0 if k == "M1" else res[k]["value"] > 0
        res[k]["verdict"] = ("the flow helps" if good else "the flow hurts") if ok else "no difference found"
    return dict(out, status="tested", test_days=len(keys), test=res)


# ---------------------------------------------------------------- the app component
class FlowStudy:
    name = "flow_study"

    def __init__(self, base: Path, snap_root: Path, tape_state: Callable[[], dict],
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.base = Path(base)
        self.raw_root = self.base / "tradier_raw"
        self.snap_root = Path(snap_root)
        self.dir = self.base / "flow"
        self.tape_state = tape_state
        self.clock = clock
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.error: Optional[str] = None
        self.last_ok: Optional[str] = None

    def final(self, d: date) -> bool:
        """The day's tape will not change: finished and settled, or out of Tradier's tick window (nothing more can be
        fetched: 30 Nov to 4 Dec 2026 left it unsettled and showed "waiting for the tape" for good)."""
        from .tradier_tape import TradierTape
        st = (self.tape_state().get("days") or {}).get(d.isoformat()) or {}
        if st.get("status") in ("done", "missed", "no chain") and (st.get("settled") or "want" not in st):
            return True
        now = self.clock()
        return marketcal.rth_close_dt(d) + timedelta(hours=1) <= now and d not in TradierTape.window(now)

    def first(self) -> Optional[date]:
        """The first ET day with Tradier responses saved on this PC (the study has nothing before it)."""
        days = [date(int(f.name[:4]), int(f.name[4:6]), int(f.name[6:8]))
                for under in {u for _, u, _ in MARKETS} for f in ((self.raw_root / under).iterdir()
                                                                if (self.raw_root / under).is_dir() else [])
                if f.is_dir() and len(f.name) == 8 and f.name.isdigit()]
        return min(days, default=None)

    def days(self) -> list[date]:
        """Every trading day from the first with Tradier on this PC through the newest whose session is over."""
        first = self.first()
        now = self.clock()
        out, d = [], first
        while d and d <= now.astimezone(marketcal.NY).date():
            if marketcal.is_trading_day(d) and marketcal.rth_close_dt(d) <= now:
                out.append(d)
            d += timedelta(days=1)
        return out

    def pass_days(self) -> list[date]:
        """Trading days whose 11:00 AM ET pass is over (10 minutes after, so its snapshot is saved), from the first
        day with Tradier on this PC."""
        first = self.first()
        now = self.clock()
        out, d = [], first
        while d and d <= now.astimezone(marketcal.NY).date():
            if marketcal.is_trading_day(d) and datetime.combine(d, CUTOFF, marketcal.NY) + timedelta(minutes=10) <= now:
                out.append(d)
            d += timedelta(days=1)
        return out

    def run_once(self, flow_part: bool = True) -> list[str]:
        """Part 1 for each day past 11:00 without a saved pass (no network: allowed in the session); part 2 for each
        day whose tape is final and has a saved pass but no result. Each file is written once."""
        done = []
        with self._lock:
            try:
                cfgs = {m: gconfig.load(ROOT / "configs" / f).engine for m, _, f in MARKETS}
                for d in self.pass_days():
                    for m, under, _ in MARKETS:
                        f = self.dir / "pass" / f"{d.isoformat()}_{m}.json"
                        if not f.exists():
                            p = capture_pass(self.raw_root, self.snap_root, d, m, under, cfgs[m])
                            p["computed_at"] = self.clock().isoformat()
                            f.parent.mkdir(parents=True, exist_ok=True)
                            atomic.write_text(f, json.dumps(p, separators=(",", ":")))
                            done.append("pass/" + f.name)
                for d in self.days() if flow_part else []:
                    if not self.final(d):
                        continue
                    for m, under, _ in MARKETS:
                        f, pf = self.dir / f"{d.isoformat()}_{m}.json", self.dir / "pass" / f"{d.isoformat()}_{m}.json"
                        if f.exists() or not pf.exists():
                            continue
                        p = json.loads(pf.read_text(encoding="utf-8"))
                        data = read_day(self.raw_root, under, d, datetime.combine(d, CUTOFF, marketcal.NY)) \
                            if not p.get("why") else {}
                        row = dict(session(p, data, d), computed_at=self.clock().isoformat())
                        row["why"] = cause(row, self.tape_state())
                        self.dir.mkdir(parents=True, exist_ok=True)
                        atomic.write_text(f, json.dumps(row, sort_keys=True))
                        done.append(f.name)
                self.last_ok, self.error = self.clock().isoformat(), None
            except Exception as e:                 # noqa: BLE001 - shown on Data health, retried
                log.exception("flow study")
                self.error = f"{type(e).__name__}: {str(e)[:200]}"
        return done

    def rows(self) -> list[dict]:
        out = []
        for f in sorted(self.dir.glob("*.json")) if self.dir.is_dir() else []:
            try:
                out.append(json.loads(f.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return out

    def payload(self) -> dict:
        defn, h = definition()
        tape = self.tape_state()
        rows = [dict(r, why=cause(r, tape)) for r in self.rows()]        # rows written before #254 too (12 Dec 2026)
        waiting = [d.isoformat() for d in self.days() if not self.final(d)]
        newest = max((r for r in rows if r.get("qualifies")), key=lambda r: (r["session"], r["market"] == "NQ"),
                     default=None)
        return {"now": self.clock().isoformat(), "definition": DEFINITION.name, "hash": h,
                "measures": measures(rows, defn), "newest": newest,
                "sessions": [{k: r.get(k) for k in ("session", "market", "qualifies", "why", "coverage", "roll_week")}
                             for r in sorted(rows, key=lambda r: (r["session"], r["market"]), reverse=True)],
                "waiting_for_tape": waiting, "error": self.error}

    def routes(self) -> dict:
        return {"/api/flow": lambda q: (200, self.payload())}

    def busy(self) -> bool:
        return self._lock.locked()

    def start(self) -> None:
        def loop():
            while not self._stop.wait(EVERY_S if self.last_ok else 120):
                self.run_once(flow_part=not tradier_quiet(self.clock()))   # reading the tape: outside the session
        threading.Thread(target=loop, daemon=True, name="flow-study").start()

    def stop(self) -> None:
        self._stop.set()

    def build_static(self, data, state) -> dict:
        return {}                                   # Tradier-derived: never on the hosted site

    def sources(self) -> list:
        rows = self.rows()
        q = sum(1 for r in rows if r.get("qualifies"))
        return [{"name": "Who bought, who sold (flow test)", "provider": "Tradier trades and quotes saved on this PC",
                 "pages": ["Quant"], "last_ok": self.last_ok, "error": self.error,
                 "detail": f"{q} qualifying session-market(s) of {len(rows)} computed; the test needs 60 days",
                 "note": None}]


def tradier_quiet(now: datetime) -> bool:
    from gexpro.tradier_archive import quiet_hours
    return quiet_hours(now)
