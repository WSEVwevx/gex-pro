"""GEX market workers: background refresh, keep-last-good, and the TradingView paste every 30 minutes.

One worker per config, keyed "<MARKET>-<PROVIDER>" (e.g. NQ-OCC, ES-OCC). The website endpoints that
read them are in gexsys/component.py; the web server itself is the app shell's (gexpro/server.py).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from . import atomic, marketcal, publish, session
from .export import add_tokens
from .alerts import AlertEngine
from .config import MarketConfig, make_provider
from .models import to_jsonable
from .pipeline import run_once
from .providers.base import AuthError
from .storage import SnapshotStore

log = logging.getLogger("gexsys.service")


class NotifyGate:
    """Ensures one desktop notification per publish slot across all workers."""

    def __init__(self):
        self._lock = threading.Lock()
        self._done: set = set()

    def first(self, slot: datetime) -> bool:
        with self._lock:
            if slot in self._done:
                return False
            self._done.add(slot)
            return True


def _futures_candles(market: str) -> list:
    from .heatmap import fetch_candles            # Yahoo 5-minute futures candles, last 5 days
    return fetch_candles(market, "5m")


def _fv(payload: str) -> str:
    """The paste's format version (the fv token; none before version 2)."""
    return next((kv[3:] for kv in payload.split(";") if kv.startswith("fv=")), "1")


def holds_latest(summary: dict, now: datetime) -> bool:
    """True when the shown result already has the newest data the free feed can give: the cash market is shut
    (the delayed quotes stay frozen at the close until the next open) and its quotes are from after the last
    close. A failed retry then changes nothing for the trader, e.g. a source refusing a request in the daily break."""
    try:
        ref = datetime.fromisoformat(summary["ref_time"])
    except (KeyError, TypeError, ValueError):
        return False
    return marketcal.session_state(now) != "RTH" and ref >= marketcal.last_close(now)


AUTH_RETRY_S = 900
# the provider keys used before the OCC chain became the only one (2026-11-28): their last result and paste carry
# over once, so a restart (or a hosted run with an older state cache) keeps them
RETIRED_LABELS = ("CBOE",)


def primary(workers) -> list:
    """The workers that show levels, send alerts and publish: every worker but the silent ones (the OCC + LSE worker
    that runs beside Tradier, notes/prompts/tradier.md step 1). Pages, briefs, the paste and alerts read these."""
    return [w for w in workers if not getattr(w, "silent", False)]


class MarketWorker(threading.Thread):
    def __init__(self, cfg: MarketConfig, gate: Optional[NotifyGate] = None, provider=None, silent: bool = False):
        self.cfg = cfg
        self.provider = provider if provider is not None else make_provider(cfg)
        # silent: computes and saves its snapshots (its own folder) but never alerts, publishes or notifies; it keeps
        # the OCC + LSE estimate, the live stream and the smile record alive while Tradier shows the levels
        self.silent = silent
        self.label = getattr(self.provider, "label", cfg.provider.get("name", "?").upper())
        self.key = f"{cfg.market}-{self.label}"
        super().__init__(daemon=True, name=f"worker-{self.key}")
        self.store = SnapshotStore(cfg.storage.get("root", "data/snapshots"), cfg.storage.get("store_raw", False))
        self.alerts = AlertEngine(cfg.alerts)
        self.gate = gate or NotifyGate()
        self.result: Optional[dict] = None
        self.last_success: Optional[float] = None
        self.last_error: Optional[str] = None
        self.failures = 0
        self.next_run = 0.0
        self._pruned_at = 0.0
        self.candles_fn = None if getattr(self.provider, "name", "") == "synthetic" else _futures_candles   # reaction stats
        self.published: Optional[dict] = None
        self.published_slot: Optional[datetime] = None
        # the first fresh calculation after a start replaces the current slot's paste on this PC: a restart after an
        # update must not leave the older code's paste on the Copy button until the next slot (2 Dec 2026: NQ kept a
        # trimmed 19:00 paste for half an hour). Only the app's running worker (run()), not a hosted build's one step.
        self._republish = False
        self.notify_desktop = publish.notify_desktop
        self.send_webhook = publish.send_webhook
        self._stop = threading.Event()
        root = Path(os.path.expandvars(cfg.storage.get("root", "data/snapshots")))
        self._good_path = root / f"last_good_{self.key}.json"
        self._pub_path = root / f"published_{self.key}.json"
        self._adopt_retired(root)
        self._restore_last_good()
        self._restore_published()

    def _adopt_retired(self, root: Path) -> None:
        """Copy the last result and paste saved under a retired key (NQ-CBOE) to this key, once; the old files stay."""
        for new in (self._good_path, self._pub_path):
            if new.exists():
                continue
            for label in RETIRED_LABELS:
                old = root / new.name.replace(self.key, f"{self.cfg.market}-{label}")
                if old != new and old.exists():
                    try:
                        atomic.write_bytes(new, old.read_bytes())
                    except OSError as e:
                        log.warning("could not carry over %s: %s", old.name, e)
                    break

    def _restore_published(self) -> None:
        """Keep the last scheduled payload across restarts (and across hosted-site runs, which start fresh)."""
        try:
            p = json.loads(self._pub_path.read_text(encoding="utf-8"))
            slot = datetime.strptime(p["slot_et"], "%Y-%m-%d %H:%M").replace(tzinfo=marketcal.NY)
            if not isinstance(p.get("payload"), str):
                return
        except (OSError, ValueError, KeyError, TypeError, AttributeError):    # damaged file: start without it
            return
        self.published, self.published_slot = p, slot

    def _save_published(self) -> None:
        try:
            atomic.write_text(self._pub_path, json.dumps(to_jsonable(self.published)))   # a crash keeps the last payload
        except OSError as e:
            log.warning("could not save published payload for %s: %s", self.key, e)

    def _restore_last_good(self) -> None:
        """Start with the last usable result from a previous run (clearly marked), not an empty page."""
        try:
            r = json.loads(self._good_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(r, dict) or not isinstance(r.get("summary"), dict):    # damaged (stress test F1): start fresh
            return
        r["summary"].setdefault("warnings", []).append("restored from the previous run - waiting for a fresh refresh")
        self.result = r
        self.last_error = "showing the last good result from a previous run"

    def _save_last_good(self, r: dict) -> None:
        try:
            atomic.write_text(self._good_path, json.dumps(to_jsonable(r)))
        except OSError as e:
            log.warning("could not save last good result for %s: %s", self.key, e)

    def _accept(self, r: dict) -> bool:
        """Use a new result unless it is UNAVAILABLE while a usable one exists (free feeds blank out
        overnight).  The kept result's own timestamp shows its age; last_error explains why."""
        new_bad = r["summary"].get("status") == "UNAVAILABLE"
        have_good = self.result is not None and self.result["summary"].get("status") != "UNAVAILABLE"
        if new_bad and have_good:
            why = (r["summary"].get("warnings") or ["unusable data"])[-1]
            kept = self.result["summary"].get("asof", "")[:16].replace("T", " ")
            self.last_error = f"latest data unusable ({why}); keeping the result from {kept} UTC"
            return False
        self.result = r
        if not new_bad:
            self._save_last_good(r)
        return True

    def _add_session(self, r: dict, now: datetime) -> None:
        """The day's level changes, the open's levels and the reaction stats, on the result and in the paste."""
        if r["summary"].get("status") == "UNAVAILABLE":
            return
        folder = self.store.root / self.key
        since = session.session_start(now)
        snaps = session.summaries_since(folder, since)
        m = (r.get("mapped") or {}).get("mapping") or {}
        f, o = m.get("factor") or 1.0, m.get("offset") or 0.0
        # past levels keep the mapping saved with their own snapshot (the open's: frozen at the open), not the latest
        # ratio, so they don't drift as the basis moves; without a saved one (or no mapping now), the current one
        own = lambda fm: (fm["factor"], fm.get("offset") or 0.0) if m.get("factor") and fm and fm.get("factor") else (f, o)
        fut = lambda p, fo=(f, o): None if p is None else round((p * fo[0] + fo[1]) * 4) / 4
        opened = session.open_levels(snaps, now)
        stats = self._stats(folder, now, f, o)
        chg = [{k: v for k, v in c.items() if k != "map"} | ({} if c["what"] == "regime" else
               {"frm": fut(c["frm"], own(c["map"])), "to": fut(c["to"], own(c["map"]))}) for c in session.changes(snaps)]
        op = own(opened["map"]) if opened else None
        r["session"] = {"changes": chg, "since": since.isoformat(),
                        "open": {k: (fut(v, op) if isinstance(v, (int, float)) else v) for k, v in opened.items() if k != "map"} if opened else None,
                        "stats": stats,
                        "levels": {k: (fut(v) if isinstance(v, (int, float)) else v) for k, v in session.key_levels(r["summary"]).items()}}
        if r.get("pine"):
            r["pine"] = add_tokens(r["pine"], {"O": session.open_token(opened) if opened else "", "S": session.stats_token(stats),
                                               "H": session.history_token(session.prior_levels(folder, now)),
                                               "nx": publish.next_token(now, self.cfg.publish)})

    def _stats(self, folder: Path, now: datetime, f: float, o: float) -> dict:
        """Reaction stats, recomputed at most hourly (cached beside the snapshots, so hosted builds share it)."""
        cache = self.store.root / f"stats-{self.key}.json"
        try:
            c = json.loads(cache.read_text(encoding="utf-8"))
            if time.time() - c["at"] < 3600:
                return c["stats"]
        except (OSError, ValueError, KeyError):
            pass
        if not self.candles_fn:
            return {}
        try:
            candles = self.candles_fn(self.cfg.market)
        except Exception as e:
            log.info("reaction stats: no candles for %s: %s", self.key, e)
            return {}
        stats = session.reaction_stats(session.summaries_since(folder, now - timedelta(days=12)), candles, f, o)
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps({"at": time.time(), "stats": stats}), encoding="utf-8")
        except OSError:
            pass
        return stats

    def run(self) -> None:
        self._republish = not os.environ.get("GITHUB_ACTIONS")
        while not self._stop.is_set():
            try:
                self.step()
            except Exception:      # a bug outside step's own guard must not end the worker: the levels would freeze
                log.exception("worker %s step failed; retrying in 60 s", self.key)
                self.next_run = time.time() + 60
            self._stop.wait(max(1.0, self.next_run - time.time()))

    def _maybe_publish(self, now: datetime) -> None:
        slot = publish.due(self.published_slot, now, self.cfg.publish)
        if slot is None and self.published and self.result and self.result.get("pine")                 and _fv(self.result["pine"]) != _fv(self.published["payload"]):
            slot = self.published_slot        # a new paste format (an update): republish now, not at the next slot
        if slot is None and getattr(self, "_republish", False) and self.published and self.result and self.result.get("pine")                 and self.published_slot == publish.latest_slot(now, self.cfg.publish):
            slot = self.published_slot        # the first calculation since this start: the current slot, now
        if slot is None or not self.result or not self.result.get("pine"):
            return
        # an OCC estimate is pasted like any calculation (owner, 2 Dec 2026: Cboe is gone for good, so every level is
        # an estimate); the paste says so itself (prov=OCC / OCCLSE, zgs=E) and the indicator shows the provider
        s = self.result["mapped"] or self.result["summary"]
        zg = (s.get("zero_gamma") or {}).get("price")
        info = {"slot_et": slot.strftime("%Y-%m-%d %H:%M"), "published_at": now.isoformat(),
                "regime": s.get("regime"), "zero_gamma": zg, "status": s.get("status"), "provider": self.label,
                "space": "futures" if self.result["mapped"] else "options-underlying"}
        self.published = dict(info, payload=self.result["pine"])
        self._republish = False
        self.published_slot = slot
        self._save_published()
        log.info("published %s payload for slot %s", self.key, info["slot_et"])
        pc = self.cfg.publish
        if pc.desktop_notify and self.gate.first(slot):
            self.notify_desktop(f"GEX PRO levels updated ({marketcal.clock(slot)} ET)",
                                "Open http://127.0.0.1:8765, click 'Copy for TradingView', "
                                "paste into the indicator's Levels payload.")
        url = os.environ.get("GEX_PUBLISH_WEBHOOK_URL") or os.environ.get("GEX_ALERT_WEBHOOK_URL")
        if url and pc.webhook_format != "none":
            self.send_webhook(url, publish.webhook_body(pc.webhook_format, self.key, self.result["pine"], info))

    def step(self, now: Optional[datetime] = None) -> None:
        self.stepping = True                      # the window's idle stop waits for a refresh mid-write (gexpro/server.py)
        try:
            self._step(now)
        finally:
            self.stepping = False

    def _step(self, now: Optional[datetime] = None) -> None:
        now = now or datetime.now(timezone.utc)
        try:
            r = run_once(self.cfg, self.provider, self.store, None if self.silent else self.alerts)
            self._add_session(r, now)
            if time.time() - self._pruned_at > 6 * 3600:      # keep the local snapshot folder small
                self._pruned_at = time.time()
                self.store.prune(self.key)
            if self._accept(r):
                self.last_success, self.last_error, self.failures = time.time(), None, 0
            interval = marketcal.refresh_interval(now, self.cfg.refresh)
            fast = getattr(self.provider, "refresh_s", None)      # Tradier's near tier: every minute in the session
            fast = fast(now) if callable(fast) else None
            if fast:
                interval = min(interval, fast)
            if not self.silent:
                self._maybe_publish(now)
        except AuthError as e:
            # refused (bad key, or a free source blocking us): back off 15 min, the same request, nothing changed;
            # an hour could miss a lifted block until well after the open
            self.last_error, interval = f"REFUSED: {e}", AUTH_RETRY_S
            self.failures += 1
        except Exception as e:     # keep serving last good result; mark it stale via age
            log.exception("refresh failed for %s", self.key)
            self.failures += 1
            self.last_error = f"{type(e).__name__}: {e}"
            interval = min(900, 30 * 2 ** min(self.failures, 5))   # connection recovery backoff
        if self.silent:
            self.next_run = time.time() + interval
            return
        self.alerts.stale_check(self.key, self.last_success)
        nxt = publish.next_slot(now, self.cfg.publish)
        if nxt is not None:     # wake up for the next publish time even if the cadence is slower
            interval = min(interval, max(5.0, (nxt - now).total_seconds()))
        self.next_run = time.time() + interval

    def health(self) -> dict:
        age = None if self.last_success is None else time.time() - self.last_success
        status = "starting" if self.last_success is None and not self.last_error else (
            "down" if self.last_success is None else (
                "stale" if age > self.cfg.alerts.stale_after_s else ("degraded" if self.last_error else "ok")))
        summ = (self.result or {}).get("summary") or {}
        nxt = publish.next_slot(datetime.now(timezone.utc), self.cfg.publish)
        return {"key": self.key, "market": self.cfg.market, "source": self.cfg.source, "provider": self.label,
                "status": status, "calc_status": summ.get("status"), "age_s": age, "last_error": self.last_error,
                "holds_latest": holds_latest(summ, datetime.now(timezone.utc)),
                "consecutive_failures": self.failures,
                "session": marketcal.session_state(datetime.now(timezone.utc)),
                "next_run_in_s": max(0.0, self.next_run - time.time()),
                "published_slot_et": self.published["slot_et"] if self.published else None,
                "next_publish_et": nxt.strftime("%Y-%m-%d %H:%M") if nxt else None}

    def stop(self) -> None:
        self._stop.set()
