"""The GEX component: the market workers and everything the website asks them for.

Same shape as every INTRAQ component (see gexpro/components.py):
  routes()                    /health, /api/markets, /api/all, /api/levels, /api/pine, /api/pine/all,
                              /api/indicator (the TradingView script, read from disk on every request),
  start() / stop()            one background refresh thread per market
                              /api/heatmap?market=NQ&tf=5m (candles + GEX history for the heatmap page)
                              /api/bias-history?market=NQ (the session's levels minute by minute, for the Bias replay)
  build_static(data, state)   all.json, pine-*.txt, indicator.json, heatmap-{NQ,ES}-{1m,5m,15m}.json and
                              bias-history-{NQ,ES}.json for the hosted site

Endpoints, by example:
  /api/levels?key=NQ-OCC                     one worker's latest result (market=NQ picks the first NQ worker)
  /api/pine?key=NQ-OCC[&which=published]     one worker's Pine payload (text)
  /api/pine/all[?which=published&market=NQ]  payloads joined with "|": one paste for every chart
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional

from . import atomic, freshness, heatmap, hosted, marketcal, session, timeline
from .config import MarketConfig
from .export import combine
from .heatmap import RANGE, HeatmapCache, build as build_heatmap
from .indicator import info as indicator_info
from .models import to_jsonable
from .service import MarketWorker, NotifyGate, primary

log = logging.getLogger("gexsys.component")


def _write(path: Path, text: str) -> None:
    atomic.write_text(path, text)


def _prune(root: Path, keep_days: int) -> None:
    """Drop snapshot day folders older than keep_days so the hosted site's cached state stays small."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).strftime("%Y%m%d")
    for day in root.glob("*/????????"):
        if day.is_dir() and day.name.isdigit() and day.name < cutoff:
            shutil.rmtree(day, ignore_errors=True)


def _calendar(now: datetime) -> dict:
    """This year's and next year's market holidays and 13:00 closes, for the page's session clock."""
    y = now.astimezone(marketcal.NY).year
    days = lambda fn: sorted(d.isoformat() for yr in (y, y + 1) for d in fn(yr))
    hol = [d for yr in (y, y + 1) for d in marketcal.nyse_holidays(yr)]
    return {"holidays": days(marketcal.nyse_holidays), "early_closes": days(marketcal.early_closes),
            # holidays when the futures still trade until 13:00, and evenings with no session (before New Year's Day...)
            "globex_mornings": sorted(d.isoformat() for d in hol if marketcal.globex_morning(d)),
            "no_evening": sorted((d - timedelta(days=1)).isoformat() for d in hol if not marketcal.globex_morning(d)),
            # the cash sessions around now and every change of the futures session from 4 days back (a replay over a weekend
            # judges a snapshot's age by the state at its minute: the Cockpit) to 9 days ahead, in UTC:
            # the page reads open, close and state from here and never assumes a time
            "sessions": [{"date": d.isoformat(), "open": _utc(marketcal.rth_open_dt(d)), "close": _utc(marketcal.rth_close_dt(d)),
                          "early": d in marketcal.early_closes(d.year), "roll_week": marketcal.roll_week(d)}
                         for d in marketcal.sessions_ahead(now.astimezone(marketcal.NY).date(), 8)],
            # the 10 cash sessions before today: the page names the session a reading belongs to (the last one that
            # opened at or before it) and flags a reading from before the current or most recent session
            "past_sessions": [{"date": d.isoformat(), "open": _utc(marketcal.rth_open_dt(d)), "close": _utc(marketcal.rth_close_dt(d))}
                              for d in _sessions_before(now.astimezone(marketcal.NY).date(), 10)],
            "states": [[_utc(t), s] for t, s in marketcal.state_changes(now - timedelta(days=4), now + timedelta(days=9))]}


def _sessions_before(d, n: int) -> list:
    out = []
    for _ in range(n):
        d = marketcal.previous_trading_day(d)
        out.append(d)
    return out[::-1]


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


_BANDS_STARTED = False


def _with_bands(w) -> Optional[dict]:
    """The worker's result with the newest bands for its chain, their prices in futures with the result's own mapping
    (the one its levels use); a copy, so the saved result is never touched."""
    r = w.result
    s = (r or {}).get("summary") or {}
    if not r or not s.get("chain"):
        return r
    from . import bands
    b = bands.latest(w.cfg.market, s["chain"])
    if not b:
        return r
    m = (r.get("mapped") or {}).get("mapping") or {}
    f, o = m.get("factor"), m.get("offset") or 0.0
    if b.get("status") == "ok" and f:
        fut = lambda p: round((p * f + o) * 4) / 4
        lv = {k: dict(v, **{q: fut(v[q]) for q in ("point", "p10", "p25", "p50", "p75", "p90")},
                      width_by_group={g: x * f for g, x in v["width_by_group"].items()}) for k, v in b["levels"].items()}
        b = dict(b, levels=lv, units="futures", mapping={"factor": f, "offset": o})
    return dict(r, bands=b)


def _all(workers: Iterable[MarketWorker], **extra) -> dict:
    now = datetime.now(timezone.utc)
    return to_jsonable(dict(now=now.isoformat(), calendar=_calendar(now), freshness=freshness.page(), **extra, workers=[
        {"key": w.key, "market": w.cfg.market, "provider": w.label, "source": w.cfg.source,
         "description": w.cfg.description, "health": w.health(), "published": w.published, "result": _with_bands(w)}
        for w in workers]))


def _last_saved(w) -> Optional[str]:
    """When the worker's own source last gave a usable chain, from its saved history (a fresh process, such as each
    hosted build, has no memory of it)."""
    try:
        s = w.store.latest(w.key, usable=True)
    except (AttributeError, OSError):
        return None
    return s.get("asof") if s else None


class GexComponent:
    name = "gex"

    def __init__(self, configs: Iterable[MarketConfig] = (), gate: Optional[NotifyGate] = None):
        self.configs = list(configs)
        self.gate = gate or NotifyGate()
        self.workers: dict[str, MarketWorker] = {}
        self.heat = HeatmapCache()
        self._bars: dict = {}                  # market -> (fetched, 1-minute candles) for the Bias replay, 60 s

    @classmethod
    def from_workers(cls, workers: dict[str, MarketWorker]) -> "GexComponent":
        c = cls()
        c.workers = dict(workers)
        return c

    # ---------------------------------------------------------------- lifecycle
    def busy(self) -> bool:
        """A refresh is running (it may be writing a snapshot): the window's idle stop waits for it."""
        return any(getattr(w, "stepping", False) for w in self.workers.values())

    HEAT_FIRST_S, HEAT_EVERY_S = 15, 1800      # owner, 3 Dec 2026: Data health green on open, not after minutes

    def start(self) -> None:
        if not self.workers:
            for c in self.configs:
                w = MarketWorker(c, self.gate)
                if w.key in self.workers:
                    raise ValueError(f"duplicate worker {w.key} in configs")
                self.workers[w.key] = w
                shadow = self._beside_tradier(w)
                if shadow is not None and shadow.key not in self.workers:
                    self.workers[shadow.key] = shadow
        for w in self.workers.values():
            w.start()
        store = next((w.store for w in self.workers.values() if getattr(w, "store", None)), None)
        if store is not None and not _BANDS_STARTED:      # the level bands' background pass (gexsys/bands.py)
            from . import bands
            globals()["_BANDS_STARTED"] = True
            bands.Runner(store.root.parent).start()
        # the Heatmap's sources (futures candles, the hosted copy) are fetched when the page opens; keep their Data
        # health rows current without it, as the hosted build does every run: 2 minutes after start, then every 30
        self._heat_stop = threading.Event()
        threading.Thread(target=self._keep_heat, name="heatmap-refresh", daemon=True).start()

    @staticmethod
    def _beside_tradier(w: MarketWorker) -> Optional[MarketWorker]:
        """With Tradier on, the OCC provider runs only when Tradier fails, so the LSE live stream, the smile record and
        the local OCC estimate would go silent. A second, silent worker keeps them alive in their own folder
        ({M}-OCCLSE, or {M}-OCC without an LSE key). It makes no Tradier request (notes/prompts/tradier.md step 1)."""
        from .config import make_provider
        from .providers import tradier
        if not isinstance(getattr(w.provider, "primary", None), tradier.TradierProvider):
            return None
        return MarketWorker(w.cfg, w.gate, provider=make_provider(w.cfg, tradier_on=False), silent=True)

    def _keep_heat(self) -> None:
        wait, checked, full_at = self.HEAT_FIRST_S, set(), 0.0
        while not self._heat_stop.wait(wait):
            # each market is checked seconds after its first levels, then all of them every 30 minutes
            full = bool(full_at) and time.time() - full_at >= self.HEAT_EVERY_S - 1
            for w in primary(list(self.workers.values())):
                if getattr(w, "result", None) and (full or w.key not in checked):
                    checked.add(w.key)
                    try:
                        self.heat.get(w, "5m")
                    except Exception:                     # noqa: BLE001 - the row shows the failure
                        log.exception("heatmap refresh %s failed", w.key)
            done = checked >= {w.key for w in primary(self.workers.values())}
            if done and (full or not full_at):
                full_at = time.time()
            wait = self.HEAT_EVERY_S if done else self.HEAT_FIRST_S

    def stop(self) -> None:
        if getattr(self, "_heat_stop", None):
            self._heat_stop.set()
        for w in self.workers.values():
            w.stop()

    # ---------------------------------------------------------------- website endpoints
    def routes(self) -> dict:
        return {"/health": self._health, "/api/markets": self._markets, "/api/all": lambda q: (200, _all(primary(self.workers.values()))),
                "/api/pine/all": self._pine_all, "/api/levels": self._levels, "/api/pine": self._pine,
                "/api/indicator": lambda q: (200, indicator_info()), "/api/heatmap": self._heatmap,
                "/api/bias-history": self._bias_history, "/api/levels-at": self._levels_at}

    def _levels_at(self, q):
        """The Cockpit's replay: the levels of the newest snapshot saved at or before t (unix s), local only."""
        w = self._worker(q)
        try:
            t = datetime.fromtimestamp(float((q.get("t") or [""])[0]), timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError):
            return 400, {"error": "t must be unix seconds"}
        if not w:
            return 404, {"error": "unknown market"}
        got = session.levels_at(w.store.root / w.key, t)
        if got is None:
            return 200, {"t": t.timestamp(), "unavailable": "no snapshot was saved in the 30 hours before this time"}
        return 200, dict(got, t=t.timestamp())

    def _bias_history(self, q):
        w = self._worker(q)
        if not w:
            return 404, {"error": "unknown market"}
        m = w.cfg.market
        got = self._bars.get(m)
        if not got or time.time() - got[0] > 60:
            try:
                got = self._bars[m] = (time.time(), heatmap.fetch_candles(m, "1m"))
            except Exception as e:                     # no price line; snapshots saved with their mapping still replay
                log.warning("bias replay candles %s: %s", m, e)
                got = got or (0.0, [])
        tl = timeline.build(w.store.root / w.key, m, w.cfg.method, got[1])
        return 200, hosted.fuller_bias(tl, hosted.SHARED.json(f"bias-history-{m}.json"))   # local route only

    def _heatmap(self, q):
        w = self._worker(q)
        tf = (q.get("tf") or ["5m"])[0]
        if not w or tf not in RANGE:
            return 404, {"error": "unknown market or timeframe"}
        return 200, self.heat.get(w, tf)

    def sources(self) -> list:
        """One row per outside source for the Data health page (see gexpro/health.py)."""
        rows = []
        for w in self.workers.values():
            h = w.health()
            ok = datetime.fromtimestamp(w.last_success, timezone.utc).isoformat() if w.last_success else None
            calc = h.get("calc_status")
            summ = ((getattr(w, "result", None) or {}).get("summary") or {})
            est = bool(summ.get("backup"))
            vxn = " + VXN" if w.cfg.source == "NDX" else ""
            sm = summ.get("smile") or {}
            lse_on = summ.get("chain") == "occ+lse"
            # the OCCLSE worker on the VIX-family curve for now: say why the smile was not used (its own warning)
            why_not = next((x.split(": ", 1)[1] for x in summ.get("warnings") or [] if x.startswith("smile unavailable")), None)
            lv = sm.get("live")
            detail = (f"each strike's vol from today's live trades (newest {marketcal.clock(datetime.fromisoformat(lv['newest']), seconds=True)} ET, {lv['contracts']} "
                      f"contracts, {lv['fitted']} expiries fitted, LSE vs own IV median gap {lv['gap_pts']} vol pts): every "
                      f"level, 0DTE {'in' if lv['zero_dte'] else 'left out (too few trades yet)'}"
                      if lse_on and lv else
                      f"each strike's vol from the {sm.get('session', '')} session's smile "
                      f"({sum(len(v) for v in (sm.get('fits') or {}).values())} expiries fitted): every level, "
                      f"0DTE left out" + (f"; {(sm.get('proxy') or {}).get(w.cfg.source)}" if (sm.get("proxy") or {}).get(w.cfg.source) else "")
                      if lse_on else
                      "one implied vol per expiry (no skew): walls, zero gamma, C1 and P1 only, no 0DTE flip" if est else None)
            if why_not and not lse_on:
                detail = f"{detail}; the smile was not used: {why_not}" if detail else f"the smile was not used: {why_not}"
            from . import bands as _bands               # the level bands on this chain (gexsys/bands.py): draws, time, what is off
            bd = _bands.latest(w.cfg.market, summ.get("chain") or "")
            if bd:
                off = [f"{g} ({v['why']})" for g, v in (bd.get("groups") or {}).items() if not v.get("on")]
                bnote = (f"bands: {bd['draws']} draws in {bd['seconds']} s, as of {marketcal.clock(datetime.fromisoformat(bd['asof']))} ET"
                         + (f"; not drawn: {', '.join(off)}" if off else "") if bd.get("status") == "ok" else f"bands: {bd.get('reason')}")
                detail = f"{detail}; {bnote}" if detail else bnote
            ck = summ.get("clock") or {}                # the charm clock on this chain (gexsys/clock.py): its state and time
            if ck:
                from . import clock as _clk
                sec = _clk.TIMING.get(summ.get("underlying"))
                note = (f"charm clock: {len(ck.get('horizons') or [])} times to the close"
                        + (f", {sec:.1f} s" if sec is not None else "") if ck.get("status") == "ok" else f"charm clock: {ck.get('reason')}")
                detail = f"{detail}; {note}" if detail else note
            silent = getattr(w, "silent", False)    # the OCC + LSE worker beside Tradier: a comparison, never shown
            rows.append({"name": f"{w.cfg.market} options chain" + (" (OCC estimate, comparison only)" if silent else ""),
                         "provider": (f"Tradier full quoted chain (this PC only, read-only) + Yahoo prices ({w.cfg.source})"
                                      if summ.get("chain") == "tradier" or (not summ and heatmap.tradier_only(w)) else
                                      f"OCC open interest + today's live smile ({sm.get('credit', '')} stream) + Yahoo prices "
                                      f"({w.cfg.source})" if lse_on and lv else
                                      f"OCC open interest + the previous session's smile ({sm.get('credit', '')}) + Yahoo prices "
                                      f"({w.cfg.source})" if lse_on else
                                      f"OCC open interest + VIX-family closes{vxn} (Yahoo) + Yahoo prices ({w.cfg.source})"),
                         "pages": ["Levels", "Live table", "Heatmap", "Bias", "TradingView paste"],
                         "last_ok": ok or _last_saved(w),
                         "error": w.last_error if w.failures else None, "fresh_h": 2,
                         "note": "first refresh in progress" if not ok and not w.failures
                         else on_backup(w, summ) or (f"the last calculation was {calc}" if calc and calc != "OK" else None),
                         "detail": detail})
            if silent:                              # it publishes no paste and maps nothing the pages show
                continue
            # the paste (every 30 min, plus 09:45): late when it is more than an hour old (two missed slots) while the futures trade
            pub = w.published or {}
            trading = marketcal.session_state(datetime.now(timezone.utc)) in ("RTH", "ETH")
            rows.append({"name": f"{w.cfg.market} TradingView paste", "provider": "INTRAQ (every 30 min and 9:45 AM ET, from the options chain)",
                         "pages": ["Copy for TradingView", "Indicator"], "last_ok": pub.get("published_at"),
                         "error": None, "fresh_h": 1 if trading else None,
                         "note": None,
                         "detail": "; ".join(x for x in (f"the paste on the site is the {marketcal.slot_text(pub['slot_et'])} ET one" if pub.get("slot_et") else None,
                                                        paste_source(pub.get("payload"))) if x) or None})
            # the website's index -> futures conversion: the measured NQ=F / ^NDX basis, or the carry model when
            # Yahoo's minute bars fail (that model sat ~20 NQ / 6 ES points below the market, stress test C1)
            mapping = ((getattr(w, "result", None) or {}).get("mapped") or {}).get("mapping") or {}
            mode = mapping.get("futures_ref_mode") or ""
            if mode:
                measured = mode.startswith("measured")
                # worked = when the futures price behind it was read (a fresh process has no last_success: the row
                # read "not checked yet" beside a measured time in its own detail, 27 Nov 2026)
                rows.append({"name": f"{w.cfg.market} futures basis", "provider": "Yahoo Finance 1-minute bars",
                             "pages": ["Levels", "Heatmap", "Bias"], "last_ok": mapping.get("futures_time") or ok, "error": None, "detail": mode,
                             "note": None if measured else "fell back to the carry model: website levels may sit "
                             "about 20 NQ / 6 ES points off (the TradingView chart maps live and is unaffected)"})
        for m in dict.fromkeys(w.cfg.market for w in self.workers.values()):
            s = self.heat.status.get(m) or {}
            rows.append({"name": f"{m} futures candles", "provider": "Yahoo Finance", "pages": ["Heatmap"],
                         "last_ok": s.get("ok"), "error": s.get("error"), "fresh_h": 2,
                         "note": None if s else "checked seconds after the first levels"})
            if not os.environ.get("GITHUB_ACTIONS"):
                # the local heatmap's fill for when this PC was off (beside Tradier too, labelled: since 8 Dec 2026)
                h = getattr(self.heat, "hosted_status", {}).get(m) or {}
                rows.append({"name": f"{m} heatmap history (hosted copy)", "provider": "INTRAQ hosted site", "pages": ["Heatmap"],
                             "last_ok": h.get("ok"), "error": h.get("error"), "fresh_h": 24,
                             "note": None if h else "checked seconds after the first levels"})
        if not os.environ.get("GITHUB_ACTIONS"):
            rows.append(hosted.SHARED.health_row())
        rows += self._lse_rows()
        rows += self._tradier_rows()
        return rows

    def _tradier_rows(self) -> list:
        """The Tradier chain's row, on this computer only (local-only data): one, from the first worker that uses it."""
        from .providers import tradier
        if tradier.why_not_here():
            return []
        for w in self.workers.values():
            p = getattr(getattr(w, "provider", None), "primary", None)
            if isinstance(p, tradier.TradierProvider):
                return [p.health_row()]
        return []

    def _lse_rows(self) -> list:
        """The LSE client's row, on this computer only: never in the hosted build or on GitHub's servers (local-only
        licence), and only when a key is set. It makes no request: calls today and the Greeks' landing come from disk."""
        from .providers import lse
        if lse.why_not_here() or not lse.read_key():
            return []
        if getattr(self, "_lse", None) is None:
            self._lse = lse.LseClient()
        used = os.environ.get("GEX_LSE") == "1"           # START.bat: the OCC chain takes its smile from it
        rows = [self._lse.health_row(pages=["Levels", "Live table", "Heatmap"] if used else [])]
        if used:                                          # the live stream (gexsys/providers/lse_stream.py)
            from .providers import lse_stream
            rows.append(lse_stream.shared().health_row())
        return rows

    def _worker(self, q) -> Optional[MarketWorker]:
        if q.get("key"):
            return self.workers.get(q["key"][0].upper())
        m = (q.get("market") or [""])[0].upper()
        return next((w for w in primary(self.workers.values()) if not m or w.cfg.market == m), None)

    def _health(self, q):
        hs = [w.health() for w in self.workers.values()]
        ok = any(h["status"] in ("ok", "degraded") for h in hs)
        return (200 if ok else 503), {"ok": ok, "workers": hs}

    def _markets(self, q):
        return 200, [{"key": k, "market": w.cfg.market, "source": w.cfg.source, "provider": w.label,
                      "description": w.cfg.description} for k, w in self.workers.items() if not getattr(w, "silent", False)]

    def _pine_all(self, q):
        m = (q.get("market") or [""])[0].upper()
        ws = [w for w in primary(self.workers.values()) if not m or w.cfg.market == m]
        if (q.get("which") or ["latest"])[0] == "published":
            return 200, combine([w.published["payload"] for w in ws if w.published])
        return 200, combine([w.result["pine"] for w in ws if w.result])

    def _levels(self, q):
        w = self._worker(q)
        if not w:
            return 404, {"error": "unknown key/market"}
        if not w.result:
            return 503, {"error": "no successful calculation yet", "health": w.health()}
        return 200, dict(w.result, health=w.health(), published=w.published)

    def _pine(self, q):
        w = self._worker(q)
        if not w:
            return 404, {"error": "unknown key/market"}
        if (q.get("which") or ["latest"])[0] == "published":
            if not w.published:
                return 404, {"error": "nothing published yet", "health": w.health()}
            return 200, w.published["payload"]
        if not w.result:
            return 503, {"error": "no successful calculation yet", "health": w.health()}
        return 200, w.result["pine"]

    # ---------------------------------------------------------------- hosted site
    def build_static(self, data: Path, state: Path, keep_days: int = 7) -> dict:
        """One refresh of every market (like START.bat), written as files. `state` keeps the last good
        result, the scheduled payload and recent history between runs."""
        snaps = state / "snapshots"
        workers = []
        for c in self.configs:
            c = replace(c, storage=dict(c.storage, root=str(snaps)), publish=replace(c.publish, desktop_notify=False))
            w = MarketWorker(c)
            w.notify_desktop = lambda *a, **k: False
            w.step()
            workers.append(w)
        _prune(snaps, keep_days)
        self.workers = {w.key: w for w in workers}          # so the app can read this build's results
        _write(data / "all.json", json.dumps(_all(workers, static=True)))
        _write(data / "indicator.json", json.dumps(indicator_info()))
        for w in workers:
            bars: list = []
            for tf in RANGE:
                try:
                    candles = heatmap.fetch_candles(w.cfg.market, tf)
                    hm = build_heatmap(w, tf, candles=candles)
                    self.heat.note(w.cfg.market)
                    if tf == "1m":
                        bars = candles                        # the replay's price: the same bars, untrimmed
                except Exception as e:                        # candles unavailable: the GEX history alone
                    log.warning("heatmap %s %s: %s", w.key, tf, e)
                    self.heat.note(w.cfg.market, f"{type(e).__name__}: {e}")
                    hm = build_heatmap(w, tf, candles=[])
                _write(data / f"heatmap-{w.cfg.market}-{tf}.json", json.dumps(hm, separators=(",", ":")))
            tl = timeline.build(w.store.root / w.key, w.cfg.market, w.cfg.method, bars)
            _write(data / f"bias-history-{w.cfg.market}.json", json.dumps(tl, separators=(",", ":")))
        for which, pick in (("latest", lambda w: w.result and w.result.get("pine")),
                            ("published", lambda w: w.published and w.published.get("payload"))):
            _write(data / f"pine-{which}.txt", combine([p for p in map(pick, workers) if p]))
            for m in sorted({w.cfg.market for w in workers}):
                _write(data / f"pine-{which}-{m}.txt",
                       combine([p for p in map(pick, [w for w in workers if w.cfg.market == m]) if p]))
        return {w.key: (w.health()["status"], (w.result or {}).get("summary", {}).get("status")) for w in workers}


def paste_source(payload: Optional[str]) -> Optional[str]:
    """Which chain made a published paste, read from the paste itself (its prov= token), not from the worker now:
    on 7 Dec 2026 the row said "from the OCC estimate" while the 11:30 paste on the site was prov=TRADIER, because
    Tradier had failed after it was published and the worker had fallen back."""
    m = re.search(r"(?:^|;)prov=([A-Z]+)", payload or "")
    if not m:
        return None
    prov = m.group(1)
    return ("from the Tradier chain (this PC)" if prov == "TRADIER" else
            "from the OCC estimate (the paste marks it)" if prov.startswith("OCC") else f"from {prov}")


def on_backup(worker, summ: dict) -> Optional[str]:
    """The Tradier worker running on its OCC backup: the row is amber (works, on a backup), not green. On 7 Dec 2026
    Tradier reset NQ's connections for six minutes and the row stayed green with the OCC provider named."""
    if not heatmap.tradier_only(worker) or not summ or summ.get("chain") == "tradier":
        return None
    return "on the backup: the Tradier chain did not answer, so this is the OCC estimate until it does"
