"""The Quant tab's component (notes/prompts/quant.md): gathers the inputs, runs gexsys/quant/ in its own thread once a
minute, and serves /api/quant?market=NQ. Local app only: its inputs include Tradier data, which never leaves this PC,
so the hosted build writes nothing and the page there says "computed on this PC only".

Inputs, per market:
  bars      5-minute futures candles from the Heatmap's Yahoo endpoint (gexsys/heatmap.fetch_candles), fetched every
            BARS_EVERY_S and merged into <root>/quant/bars-<M>.json, which keeps every bar ever seen (a bar is never
            changed once its 5 minutes are over), so the sample grows day by day
  sessions  frozen pre-open plans and their grades: the smile record's session files, else the OCC record's
  history   Tradier daily NDX / SPX / VIX (gexsys/quant/history.py), refitted with GARCH once per new close
  studies   the Backtesting tab's saved result (<state>/studies.json; never recomputed here) and the band and pin
            studies' session counts (<state>/bands, <state>/snapshots; counted in their own thread every COUNT_EVERY_S)
  index     the live index price and its time, from the market's worker; in cash hours its range is sampled each
            pass and kept in <root>/quant/seen-<M>.json (Level odds: which levels the session has touched)
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from gexsys import atomic, heatmap, marketcal
from gexsys.quant import desk, edge, garch, odds, options, regime, risk, strategies
from gexsys.quant.history import DailyHistory
from gexsys.service import primary

log = logging.getLogger("gexpro.quant")

DEF_PATH = Path(__file__).resolve().parent.parent / "studies" / "quant" / "v7.json"
EVERY_S = 60
BARS_EVERY_S = 300
INDEX = {"NQ": "NDX", "ES": "SPX"}
VERSION = "quant-v7"
COUNT_EVERY_S = 6 * 3600


def def_hash() -> Optional[str]:
    try:
        return hashlib.sha256(DEF_PATH.read_bytes()).hexdigest()
    except OSError:
        return None


def definition() -> dict:
    try:
        return json.loads(DEF_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def merge_bars(old: list, new: list, now_ts: float) -> list:
    """Every bar by its open time; a bar still forming is not kept, and a bar already kept is never replaced. Yahoo's
    futures bars run about 10 minutes behind the clock, so the newest bar of a fetch may still be forming even when
    its 5 minutes are over: it is never kept (the next fetch brings it once a newer one follows it)."""
    have = {b[0]: b for b in old}
    for b in new[:-1]:
        if b[0] not in have and b[0] + 300 <= now_ts:
            have[b[0]] = b
    return [have[k] for k in sorted(have)]


def read_sessions(dirs, market: str) -> tuple[list, Optional[str]]:
    """The first record folder that has session files for this market: (sessions oldest first, folder name)."""
    for d in dirs:
        folder = Path(d) / "sessions"
        files = sorted(folder.glob(f"*_{market}.json")) if folder.is_dir() else []
        out = []
        for f in files:
            try:
                out.append(json.loads(f.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        out = [s for s in out if s.get("plan")]
        if out:
            return sorted(out, key=lambda s: s.get("session") or ""), Path(d).name
    return [], None


class QuantComponent:
    name = "quant"

    def __init__(self, workers: Callable[[], dict], root: Path, record_dirs: list, tradier: Callable[[], object],
                 quiet: Callable[[datetime], bool], local: bool, fetch: Callable = heatmap.fetch_candles,
                 state: Optional[Path] = None, lse_dir: Optional[Path] = None):
        self.workers = workers
        self.root = Path(root)
        self.record_dirs = list(record_dirs)
        self.local = local
        self.fetch = fetch
        self.history = DailyHistory(self.root, tradier, quiet)
        self.state = Path(state) if state else None      # the app's data folder: studies.json, bands/, snapshots/
        self.counts: dict = {"bands": {}, "pins": {}, "at": None, "error": None}
        self._count_started = -1e18
        self.out: dict = {}
        self.fits: dict = {}                 # symbol -> fit (with the last date it used)
        self.bars_status: dict = {}          # market -> {"ok", "error", "n"}
        self._bars_at: dict = {}
        self._pair: dict = {}                # the NDX-SPX test, keyed by the newest common date
        self._regime_fits: dict = {}         # market -> the HMM fit and its training data's key (one fit a session)
        self.lse_dir = Path(lse_dir) if lse_dir else None      # the LSE stream's saved minutes (default: its own folder)
        self._options: dict = {}             # index -> {"sig": newest saved file, "res": the panel}
        self.options_status: dict = {"ok": None, "error": None, "detail": None}
        self.studies_cached: Optional[dict] = None         # the last studies.json read (its strategy rows and time)
        self.pass_status = {"ok": None, "error": None, "seconds": None}
        self._lock = threading.Lock()
        self._stop = threading.Event()

    # ------------------------------------------------------------------ inputs
    def bars_path(self, market: str) -> Path:
        return self.root / "quant" / f"bars-{market}.json"

    def bars(self, market: str, now: datetime) -> list:
        p = self.bars_path(market)
        try:
            held = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            held = []
        if time.monotonic() - self._bars_at.get(market, -1e9) >= BARS_EVERY_S:
            self._bars_at[market] = time.monotonic()
            st = self.bars_status.setdefault(market, {"ok": None, "error": None})
            try:
                held = merge_bars(held, self.fetch(market, "5m"), now.timestamp())
                p.parent.mkdir(parents=True, exist_ok=True)
                atomic.write_text(p, json.dumps(held, separators=(",", ":")))
                st.update(ok=now.isoformat(), error=None)
            except Exception as e:                     # noqa: BLE001 - kept bars still serve; the row says why
                st["error"] = f"{type(e).__name__}: {e}"[:200]
            st["n"] = len(held)
        return held

    def fit(self, sym: str) -> Optional[dict]:
        closes = self.history.closes(sym)
        if len(closes) < 2:
            return None
        last = closes[-1][0]
        got = self.fits.get(sym)
        if got and got.get("asof") == last:
            return got
        use = closes[-(desk.GARCH_N + 1):]
        r = [math.log(b[1] / a[1]) for a, b in zip(use, use[1:])]
        f = garch.fit(r)
        f.update(symbol=sym, asof=last, close=closes[-1][1])
        self.fits[sym] = f
        return f

    def seen(self, market: str, index_now: Optional[dict], now: datetime) -> Optional[dict]:
        """The index's range sampled in today's cash session so far (a sample per pass), kept on disk so a restart
        keeps it. A price older than odds.STALE_S is not a sample."""
        p = self.root / "quant" / f"seen-{market}.json"
        try:
            held = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            held = None
        today = now.astimezone(marketcal.NY).date()
        price, at = (index_now or {}).get("price"), (index_now or {}).get("asof")
        age = odds.age_s(at, now)
        if not (price and age is not None and age <= odds.STALE_S and marketcal.session_state(now) == "RTH"):
            return held
        if not held or held.get("session") != today.isoformat():
            held = {"session": today.isoformat(), "low": price, "high": price, "since": at, "n": 0}
        held.update(low=min(held["low"], price), high=max(held["high"], price), last=at, n=held.get("n", 0) + 1)
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic.write_text(p, json.dumps(held))
        return held

    def recount(self) -> None:
        """The band and pin studies' sessions (slow: every snapshot is read), in their own thread."""
        try:
            b, p = edge.band_sessions(self.state), edge.pin_sessions(self.state)
            self.counts.update(bands=b, pins=p, at=datetime.now(timezone.utc).isoformat(), error=None)
        except Exception as e:                         # noqa: BLE001 - the rows say why
            self.counts["error"] = f"{type(e).__name__}: {e}"[:200]

    def studies(self) -> Optional[dict]:
        if not self.state:
            return None
        if time.monotonic() - self._count_started >= COUNT_EVERY_S:
            self._count_started = time.monotonic()
            threading.Thread(target=self.recount, daemon=True, name="quant-counts").start()
        for name in ("studies-tradier.json", "studies.json"):      # the growing Tradier series first (fix 5), local
            try:
                return json.loads((self.state / name).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
        return None

    def pair(self) -> Optional[dict]:
        """The NDX-SPX Engle-Granger test on the Tradier daily closes, recomputed only when a new close arrives."""
        a, b = self.history.closes("NDX"), self.history.closes("SPX")
        if not a or not b:
            return None
        key = (a[-1][0], b[-1][0], len(a), len(b))
        if self._pair.get("key") != key:
            try:
                res = strategies.engle_granger(a, b)
            except (ValueError, ZeroDivisionError) as e:
                res = {"status": "unavailable", "why": f"the test failed: {type(e).__name__}: {e}"[:200]}
            self._pair = {"key": key, "res": res}
        return self._pair["res"]

    def options(self, market: str) -> dict:
        """The Options panel from the newest Tradier chain pass the app saved, with LSE's trades before its quotes;
        recomputed only when a newer file is saved. Local only: both sources stay on this PC."""
        from gexsys.providers import lse, lse_stream
        from gexsys.providers.common import risk_free_rate
        u = INDEX[market]
        raw = self.root / "tradier_raw"
        try:
            days = sorted((p for p in (raw / u).glob("2*") if p.is_dir()), reverse=True)
            sig = (days[0].name, max((f.name for f in days[0].glob("*.gz")), default="")) if days else None
            if sig and self._options.get(u, {}).get("sig") == sig:
                return self._options[u]["res"]
            c = options.newest_chain(raw, u) if sig else None
            if not c:
                res = {"status": "unavailable", "why": f"no saved Tradier {u} option chain on this PC yet"}
            else:
                res = options.panel(c["chains"], c["expiration"], c["spot"], c["spot_at"], u, risk_free_rate(),
                                    fetched_at=datetime.fromisoformat(c["fetched_at"]))
                if res["status"] == "ok":
                    t0 = datetime.fromisoformat(res["quotes_at"])
                    day = t0.astimezone(marketcal.NY).date().isoformat()
                    ticks = lse_stream.replay(self.lse_dir or lse.default_cache_dir(), day, until=t0)
                    res = options.panel(c["chains"], c["expiration"], c["spot"], c["spot_at"], u, risk_free_rate(), ticks,
                                        fetched_at=datetime.fromisoformat(c["fetched_at"]))
                    res["lse"]["day"] = day
                    res["lse"]["contracts"] = len(ticks)
                res["chain_saved_at"], res["spot_note"] = c["fetched_at"], c.get("spot_note")
            self.options_status.update(ok=datetime.now(timezone.utc).isoformat() if res["status"] == "ok" else self.options_status["ok"],
                                       error=None if res["status"] == "ok" else res.get("why"))
        except (OSError, ValueError, KeyError, ZeroDivisionError) as e:
            res, sig = {"status": "unavailable", "why": f"the options panel failed: {type(e).__name__}: {e}"[:200]}, None
            self.options_status["error"] = res["why"]
        self._options[u] = {"sig": sig, "res": res}             # a newer saved file starts it again
        return res

    def edge_lab(self, market: str, sessions: list) -> dict:
        from gexpro import rules                        # the trial registry's count (studies/rules/tries.json)
        d = definition().get("edge")
        if not d:
            return {"status": "unavailable", "why": "no Edge lab definition"}
        self.studies_cached = self.studies()
        out = edge.system_signals(market, sessions, self.studies_cached, self.counts["bands"], self.counts["pins"], d,
                                  rules.tries())
        out["strategies"] = edge.strategy_rows(self.studies_cached, market, self.pair())
        out["studies_at"] = (self.studies_cached or {}).get("computed_at")
        out["studies_series"] = ((self.studies_cached or {}).get("series") or {}).get("name")
        for r in out["rows"]:
            if r["key"] in ("band_width", "pin"):
                r["counted_at"] = self.counts["at"]
                if self.counts["error"] or not self.counts["at"]:
                    r.update(status="unavailable", verdict="unavailable",
                             why=self.counts["error"] or "not counted yet (a thread counts them after the start)")
        return out

    # ------------------------------------------------------------------ the pass
    def compute(self, market: str, w, now: datetime) -> dict:
        bars = self.bars(market, now)
        sessions, record = read_sessions(self.record_dirs, market)
        s = ((getattr(w, "result", None) or {}).get("summary") or {}) if w else {}
        index_now = {"price": s.get("ref_price"), "asof": s.get("ref_time") or s.get("asof")} if s.get("ref_price") else None
        sym = INDEX[market]
        f = self.fit(sym)
        vol = desk.vol_desk(sessions, bars, now, index_now, f, f.get("close") if f else None,
                            self.history.closes("VIX"), self.history.closes("SPX"))
        return {"status": "ok", "market": market, "version": VERSION, "def_sha256": def_hash(),
                "asof": now.isoformat(), "record": record, "index": sym, "vol": vol,
                "dist": desk.distribution(bars, sessions, now, index_now),
                "odds": odds.level_odds(sessions, now, index_now, self.seen(market, index_now, now)),
                "edge": self.edge_lab(market, sessions),
                "risk": risk.risk(self.history.closes(sym), market, f),
                "regime": regime.regime(bars, self._regime_fits.setdefault(market, {})),
                "options": self.options(market),
                "history": self.history.summary()}

    def tick(self, now: Optional[datetime] = None) -> None:
        now = now or datetime.now(timezone.utc)
        t0 = time.process_time()
        try:
            self.history.refresh(now)
        except Exception as e:                         # noqa: BLE001
            self.history.error = f"{type(e).__name__}: {e}"[:200]
        try:
            for w in primary(list(self.workers().values())):
                m = w.cfg.market
                if m in INDEX:
                    got = self.compute(m, w, now)
                    with self._lock:
                        self.out[m] = got
            self.pass_status.update(ok=now.isoformat(), error=None)
        except Exception as e:                         # noqa: BLE001 - the next pass retries; the row says why
            log.exception("quant pass failed")
            self.pass_status["error"] = f"{type(e).__name__}: {e}"[:200]
        self.pass_status["seconds"] = round(time.process_time() - t0, 3)

    # ------------------------------------------------------------------ component
    def routes(self) -> dict:
        return {"/api/quant": self._get}

    def _get(self, q):
        m = ((q.get("market") or ["NQ"])[0] or "NQ").upper()
        if not self.local:
            return 200, {"status": "unavailable", "why": "computed on this PC only"}
        with self._lock:
            got = self.out.get(m)
        if not got:
            return 200, {"status": "unavailable", "market": m, "why": "the first pass has not run yet (once a minute)"}
        return 200, got

    def start(self) -> None:
        if not self.local:
            return

        def loop():
            while not self._stop.wait(5 if not self.out else EVERY_S):
                try:
                    self.tick()
                except Exception:                      # noqa: BLE001 - the loop must outlive any error
                    log.exception("quant loop")
        threading.Thread(target=loop, daemon=True, name="quant").start()

    def stop(self) -> None:
        self._stop.set()

    def build_static(self, data, state) -> dict:
        return {}                                      # Tradier data never leaves this PC: no hosted file

    def sources(self) -> list:
        if not self.local:
            return []
        h = self.history.summary()
        hist = "; ".join(f"{k} {v['n']} days to {v['last']}" for k, v in h.items() if v["n"]) or "nothing yet"
        rows = [{"name": "Quant: daily index history", "provider": "Tradier /markets/history (your key, this PC only)",
                 "pages": ["quant"], "last_ok": self.history.last_ok, "error": self.history.error, "fresh_h": 96,
                 "detail": hist + ". Fetched after each close, only the days not held yet; GARCH and the variance "
                                  "premium use it"}]
        for m, st in sorted(self.bars_status.items()):
            rows.append({"name": f"Quant: {m} 5-minute bars", "provider": "Yahoo Finance (delayed), kept on this PC",
                         "pages": ["quant"], "last_ok": st.get("ok"), "error": st.get("error"), "fresh_h": 1,
                         "detail": f"{st.get('n', 0)} bars kept; every 5 minutes, merged, never rewritten"})
        got = {u: v["res"] for u, v in self._options.items()}
        et = lambda s: (lambda t: f"{t:%b} {t.day} {marketcal.clock(t)} ET")(datetime.fromisoformat(s).astimezone(marketcal.NY)) if s else "-"
        det = "; ".join(f"{u} chain saved {et(r.get('chain_saved_at'))}, quotes {et(r['quotes_at'])}, "
                        f"LSE trades on {r['lse']['matched']} of {r['lse']['of']} strikes" if r.get("status") == "ok"
                        else f"{u}: {r.get('why')}" for u, r in sorted(got.items())) or "not run yet"
        rows.append({"name": "Quant: options panel", "provider": "saved Tradier chain passes + LSE stream minutes (this PC only)",
                     "pages": ["quant"], "last_ok": self.options_status["ok"], "error": self.options_status["error"],
                     "fresh_h": 96, "detail": det + ". Read from what the app already saved: no extra call"})
        rows.append({"name": "Quant: calculation pass", "provider": "this PC", "pages": ["quant"],
                     "last_ok": self.pass_status["ok"], "error": self.pass_status["error"], "fresh_h": 0.1,
                     "detail": f"once a minute; last pass {self.pass_status['seconds']} s of CPU"})
        return rows
