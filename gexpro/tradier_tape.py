"""Tradier's own trade tape, every night (notes/prompts/tradier.md step 6, "Tradier's own full tape, nightly").

For each of the last TAPE_DAYS trading days whose session is over, every contract the app fetched that traded that
day (the largest `volume` in that ET day's saved chain responses) gets one /markets/timesales tick call. The
responses are saved byte for byte with the rest (tradier_raw/, so the nightly archive keeps them for good).
Raw sample, 6 Dec 2026 (NDXP261207P23600000, Friday 4 Dec): series.data = [{"time": "2026-12-04T14:30:17" (UTC),
"timestamp": 1796394617022 (ms), "price": 1.03, "volume": 3}, ...]; the 5 ticks' volumes sum to 21, the chain's
`volume` for that day, and the last tick's timestamp is the chain's `trade_date`: a tick's volume is its own size.
Check (part of V13): per contract, the ticks' summed volume equals the chain's volume ("failed": contracts whose call
failed; "gone": expired contracts Tradier no longer served, counted apart).
SPX/SPXW also trade in Cboe's overnight session, which opens at 20:15 ET the evening before and counts in the next
day's volume: the window starts there (marketcal.option_trade_window). With a midnight start, 4 Dec 2026 matched for
only 92.8% of contracts, all the misses SPX/SPXW and short; the wider window matched SPXW261207P07350000 exactly
(4187, checked 6 Dec). Days fetched with the midnight window (no "window" key) get their mismatched contracts again.
A day's contract list is read when its tape is first fetched (the close + 30 min) and once more after the next
session's open, when its chain window is complete: contracts first seen later are fetched then, and the chain volumes
the check compares with grow to their final value. Read only at the close, 7 Dec 2026 missed 455 traded contracts and
compared 416 with a volume taken before the curb's last trades (343 of its 434 "mismatches"); 11 Dec was marked
"no chain" for good because the app restarted at 5:14 pm ET a few seconds before its first chain was saved.
Tradier stops serving an expired contract: on Monday 14 Dec 2026 every 11 Dec expiry answered HTTP 400 "symbol not
found" (on 7 Dec, the same evening, they were served). Such a contract is recorded "gone" at once, never as a network
failure: before, every one of them took three tries and five in a row ended each run, so the 11 Dec tape moved 5
contracts every 6 minutes and the 14 Dec tape never started. After GONE_AFTER of those answers for one expiry date with
none served, its other expired contracts are recorded gone without a call. Within a day the soonest expiries go first,
so a day's own expiries are fetched the same evening, while Tradier still has them.
Runs in the app's own thread on the shared rate limiter, never from 08:30 ET to 15 minutes after the close on a
trading day; resumes where it stopped (state file). Local only, when Tradier is on. Nothing here deletes anything.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from gexsys import atomic, marketcal
from gexpro.cloud_capture import CLOUD_RAW
from gexpro.tradier_archive import quiet_hours
from gexsys.providers import tradier, tradier_raw
from gexsys.providers.base import AuthError, ProviderError, ProviderUnavailable, RateLimiter, RateLimitError

log = logging.getLogger("gexpro.tradier_tape")

TAPE_DAYS = 5                     # Tradier serves ticks for 5 trading days (checked 6 Dec 2026)
READY_AFTER = timedelta(minutes=30)   # index options quote until 16:15: a day's tape is fetched from close + 30 min
SAVE_EVERY = 200                  # calls between state saves
TRIES = 3                         # a contract that fails this often is recorded as failed
IN_A_ROW = 5                      # this many failures in a row end the run (the network, not one contract)
TAPE_RATE = 60                    # a minute, on top of the shared 90: at least 30 a minute stay for the live map
ROOTS = {"NDX", "NDXP", "SPX", "SPXW", "QQQ", "SPY"}
WINDOW = 2                        # 1 (no key): from midnight ET; 2: from Cboe's overnight open the evening before
GONE_AFTER = 3                    # "symbol not found" answers for one expired expiry date before the rest are not asked
_OCC = re.compile(r"^[A-Z]+(\d{2})(\d{2})(\d{2})[CP]")


class SymbolNotFound(ProviderUnavailable):
    """Tradier's HTTP 400 "Invalid parameter, <symbol>: symbol not found": it does not know the contract (any more)."""


class _LastAnswer:
    """The provider's raw store, noting the last answer's status and first bytes, so the tape can tell "symbol not
    found" from another HTTP 400 without changing the provider (gexsys/providers/tradier.py is one of
    tools/verify_tradier.py RULE_FILES: the code behind the levels)."""

    def __init__(self, store):
        self.store, self.last = store, None

    def save(self, underlying, path, params, status, headers, body, now=None):
        self.last = (status, bytes(body[:300]))
        return self.store.save(underlying, path, params, status, headers, body, now=now)

    def __getattr__(self, name):
        return getattr(self.store, name)


def expiry(sym: str) -> Optional[date]:
    """The expiry date in an OCC option symbol (NDXP261211C26575000 -> 2026-12-11), or None."""
    m = _OCC.match(sym)
    try:
        return date(2000 + int(m[1]), int(m[2]), int(m[3])) if m else None
    except ValueError:
        return None


def ticks(body: dict) -> list:
    d = (body.get("series") or {}).get("data") if isinstance(body.get("series"), dict) else None
    return [] if d is None else d if isinstance(d, list) else [d]


def next_session(d: date) -> date:
    x = d + timedelta(days=1)
    while not marketcal.is_trading_day(x):
        x += timedelta(days=1)
    return x


def traded(raw_root: Path, day: date) -> dict:
    """{option symbol: (underlying folder, chain volume)} for contracts with volume > 0 in the chain responses saved
    from that day's open to the next session's open: evening, night and weekend chains still carry that day's volume
    (the app first saved Tradier chains on Sunday 6 Dec, so Friday 4 Dec's volumes are in Sunday's folder). The
    largest volume seen counts."""
    start, end = marketcal.rth_open_dt(day), marketcal.rth_open_dt(next_session(day))
    folders, x = [], day
    while x <= end.date():
        folders.append(x.strftime("%Y%m%d"))
        x += timedelta(days=1)
    out: dict = {}
    for under in sorted(p for p in raw_root.iterdir() if p.is_dir()) if raw_root.exists() else []:
        for name in folders:
            folder = under / name
            for f in sorted(folder.glob("*.gz")) if folder.exists() else []:
                try:
                    head, body = tradier_raw.read(f)
                    if body is None and head.get("same_as"):
                        body = tradier_raw.read(folder / head["same_as"])[1]
                    at = datetime.fromisoformat(head["fetched_at"])
                except Exception:         # noqa: BLE001 - an unreadable file is the archive's to flag
                    continue
                if body is None or head.get("status") != 200 or not head.get("path", "").endswith("/options/chains")                         or not start <= at < end:
                    continue
                rows = ((json.loads(body).get("options") or {}).get("option")) or []
                for o in rows if isinstance(rows, list) else [rows]:
                    v = o.get("volume") or 0
                    if v > 0 and o.get("root_symbol") in ROOTS and v > out.get(o["symbol"], ("", 0))[1]:
                        out[o["symbol"]] = (under.name, v)
    return out


def refused(raw_root: Path, day: date) -> bool:
    """Whether Tradier refused the key (HTTP 401/403) on a call saved in `day`'s chain window (traded())."""
    start, end = marketcal.rth_open_dt(day), marketcal.rth_open_dt(next_session(day))
    x = start.date()
    while x <= end.date():
        for under in sorted(p for p in raw_root.iterdir() if p.is_dir()) if raw_root.exists() else []:
            for f in sorted((under / x.strftime("%Y%m%d")).glob("*.gz")):
                try:
                    head = tradier_raw.read(f)[0]
                    if head.get("status") in (401, 403) and start <= datetime.fromisoformat(head["fetched_at"]) < end:
                        return True
                except Exception:         # noqa: BLE001 - an unreadable file is the archive's to flag
                    continue
        x += timedelta(days=1)
    return False


def settles(d: date) -> datetime:
    """When day d's chain window (traded()) is complete: the next session's open."""
    return marketcal.rth_open_dt(next_session(d))


class _Both:
    """The tape's own cap first, then the shared budget every Tradier caller uses: the tape yields to the workers."""
    own = RateLimiter(TAPE_RATE)

    def wait(self) -> None:
        self.own.wait()
        tradier._SHARED.wait()


class TradierTape:
    name = "tradier_tape"

    def __init__(self, base: Path, provider: Optional[tradier.TradierProvider] = None,
                 clock: Callable[[], float] = time.time, wait: Callable[[], bool] = lambda: False):
        self.base = Path(base)
        # True until the app's first cloud pull since it started: a day the PC was off is read only once its captures'
        # chains are here (a first read after the next open settles the day's contract list for good)
        self.wait = wait
        self.raw_root = self.base / "tradier_raw"
        self.cloud_root = self.base / CLOUD_RAW      # the cloud captures' responses, for days this PC was off
        self.provider = provider
        self.clock = clock
        self.state_path = self.base / "tradier_tape.json"
        self.state = self._load()
        self.started = False
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"days": {}, "last_ok": None, "error": None}

    def _save(self) -> None:
        atomic.write_text(self.state_path, json.dumps(self.state, separators=(",", ":"), sort_keys=True))

    # ------------------------------------------------------------------------------------------- when
    quiet = staticmethod(quiet_hours)     # 08:30 ET to the close + 15 min on a trading day: no tape

    def busy(self) -> bool:
        """Keeps the app up (gexpro/server.py watch_idle) while the tape runs or a day in Tradier's window is still
        unfinished and the last run did not fail."""
        if self._lock.locked():
            return True
        if not self.started or self.state.get("error"):
            return False
        now = datetime.now(timezone.utc)
        if self.quiet(now):
            return False
        final = ("done", "missed", "no chain")
        days = [(d, self.state["days"].get(d.isoformat(), {})) for d in self.window(now)]
        return any(st.get("status") not in final or ("want" in st and not st.get("settled") and now >= settles(d))
                   for d, st in days)

    @staticmethod
    def window(now: datetime) -> list[date]:
        """The trading days Tradier still serves ticks for (the last TAPE_DAYS, today included), oldest first,
        whose session is over."""
        d = now.astimezone(marketcal.NY).date()
        days = []
        while len(days) < TAPE_DAYS:
            if marketcal.is_trading_day(d):
                days.append(d)
            d -= timedelta(days=1)
        return [x for x in reversed(days) if now >= marketcal.rth_close_dt(x) + READY_AFTER]

    # ------------------------------------------------------------------------------------------- work
    def run_once(self, now: Optional[datetime] = None, max_calls: Optional[int] = None) -> dict:
        """Fetch what is missing for every day in the window, oldest first, until done, quiet hours or max_calls."""
        now = now or datetime.fromtimestamp(self.clock(), timezone.utc)
        calls, in_a_row = 0, 0
        not_found, served = {}, set()                  # by expiry date, this run: "symbol not found" answers, any served
        with self._lock:
            try:
                in_window = {d.isoformat() for d in self.window(now)}
                for key, st in self.state["days"].items():            # out of Tradier's window and not finished
                    if key not in in_window and st.get("status") == "partial":
                        st.update(status="missed", why=f"older than Tradier's {TAPE_DAYS}-day tick window")
                # first every day's contracts that expire today or earlier (Tradier may soon stop serving them), then
                # the rest: 11 Dec's 16,700 live-expiry contracts would otherwise hold 14 Dec's own expiries for hours
                for urgent, d in [(u, x) for u in (True, False) for x in self.window(now)]:
                    key = d.isoformat()
                    st = self.state["days"].setdefault(key, {"status": "partial", "done": {}, "window": WINDOW})
                    if st.get("window") != WINDOW and st["status"] in ("done", "partial"):
                        self._requeue(st)
                    if "want" in st and not st.get("settled") and now >= settles(d) and st["status"] != "missed":
                        self._settle(st, self._traded(d))
                        if st["status"] == "no chain":
                            st["why"] = self._why_none(d)
                    if st["status"] in ("done", "missed", "no chain"):
                        continue
                    if "want" not in st:
                        st["want"] = {s: [u, v] for s, (u, v) in self._traded(d).items()}
                        st["settled"] = now >= settles(d)
                    if not st["want"]:
                        st.update(status="no chain", why=self._why_none(d))
                        continue
                    for sym, (under, vol) in sorted(st["want"].items(), key=lambda kv: (expiry(kv[0]) or date.max, kv[0])):
                        if sym in st["done"]:
                            continue
                        exp = expiry(sym)
                        today = datetime.fromtimestamp(self.clock(), timezone.utc).astimezone(marketcal.NY).date()
                        if urgent and (exp is None or exp > today):
                            continue
                        expired = exp is not None and exp < today
                        if expired and exp not in served and not_found.get(exp, 0) >= GONE_AFTER:
                            st["done"][sym] = [None, None, vol]                  # gone: Tradier no longer has it
                            st["gone"] = st.get("gone", 0) + 1
                            continue
                        if self._stop.is_set() or self.quiet(datetime.fromtimestamp(self.clock(), timezone.utc)) \
                                or (max_calls is not None and calls >= max_calls):
                            self._save()
                            return dict(self.state)
                        calls += 1
                        try:
                            st["done"][sym] = self._fetch(sym, under, d, vol)
                            in_a_row = 0
                            served.add(exp)
                        except (AuthError, RateLimitError):
                            raise
                        except SymbolNotFound as e:
                            if not expired:                                 # a live contract: an ordinary failure
                                in_a_row = self._failed(st, sym, vol, in_a_row, e)
                            else:                                           # expired and no longer served: not retried
                                st["done"][sym] = [None, None, vol]
                                st["gone"] = st.get("gone", 0) + 1
                                not_found[exp] = not_found.get(exp, 0) + 1
                                in_a_row = 0
                        except ProviderError as e:
                            in_a_row = self._failed(st, sym, vol, in_a_row, e)
                        if calls % SAVE_EVERY == 0:
                            self._save()
                    if all(sym in st["done"] for sym in st["want"]):
                        st["status"] = "done"
                        st["check"] = self._check(st)
                self.state["error"] = None
                self.state["last_ok"] = datetime.now(timezone.utc).isoformat()
            except (AuthError, RateLimitError, ProviderError, OSError) as e:
                log.warning("tradier tape: %s", e)
                self.state["error"] = f"{type(e).__name__}: {e}"[:300]
            self._save()
            return dict(self.state)

    @staticmethod
    def _failed(st: dict, sym: str, vol: float, in_a_row: int, e: Exception) -> int:
        """One failed try: TRIES of them record the contract as failed; IN_A_ROW in a row end the run."""
        fails = st.setdefault("fail", {})
        fails[sym] = fails.get(sym, 0) + 1
        if fails[sym] >= TRIES:
            st["done"][sym] = [None, None, vol]          # recorded as failed, not retried
        in_a_row += 1
        if in_a_row >= IN_A_ROW:
            raise ProviderError(f"{IN_A_ROW} tick calls failed in a row; last: {e}") from e
        return in_a_row

    def _traded(self, d: date) -> dict:
        """traded() over this PC's own chains and the cloud captures' (the larger volume of a contract counts): a day
        the PC was off still gets its tape when the PC is back within TAPE_DAYS."""
        out = traded(self.raw_root, d)
        for s, (u, v) in traded(self.cloud_root, d).items():
            if v > out.get(s, ("", 0))[1]:
                out[s] = (u, v)
        return out

    def _why_none(self, d: date) -> str:
        return ("Tradier refused the key that day, so no chain was saved" if refused(self.raw_root, d)
                else "no Tradier chain was saved on this PC that day")

    def _settle(self, st: dict, final: dict) -> None:
        """The day's chain window is complete: add the contracts first seen since, and raise each chain volume to its
        final value (a fetched contract's ticks were complete already: they are fetched after the close)."""
        for s, (u, v) in final.items():
            old = st["want"].get(s)
            if old is None or v > old[1]:
                st["want"][s] = [u, v]
                if s in st["done"] and st["done"][s][0] is not None:
                    st["done"][s][2] = v
        st["settled"] = True
        new = [s for s in st["want"] if s not in st["done"]]
        if new:
            st.pop("why", None)
            st.pop("check", None)
            st.update(status="partial", added=len(new))
        elif st["status"] == "done":
            st["check"] = self._check(st)

    @staticmethod
    def _requeue(st: dict) -> None:
        """A day fetched with the midnight window: its contracts whose ticks did not sum to the chain's volume are
        fetched again with the overnight one (the old responses stay in the raw files)."""
        redo = [s for s, x in st["done"].items() if x[0] is None or x[1] != x[2]]
        for s in redo:
            del st["done"][s]
        st.pop("fail", None)
        st.pop("check", None)
        st.pop("gone", None)
        st.update(status="partial", window=WINDOW, redone=len(redo))

    def _fetch(self, sym: str, under: str, d: date, chain_vol: float) -> list:
        """[ticks, summed volume, chain volume]."""
        p = self.provider or tradier.TradierProvider(raw=tradier_raw.RawStore(self.raw_root), limiter=_Both())
        self.provider = p
        p.retry_wait_s = ()                   # the tape counts its own tries (TRIES, IN_A_ROW): one call per try
        p._under = under                      # the raw folder: the contract's underlying
        if p.raw is not None and not isinstance(p.raw, _LastAnswer):
            p.raw = _LastAnswer(p.raw)
        start, end = marketcal.option_trade_window(d)
        try:
            body = p._get("/markets/timesales", symbol=sym, interval="tick", start=start.strftime("%Y-%m-%d %H:%M"),
                          end=end.strftime("%Y-%m-%d %H:%M"), session_filter="all")
        except ProviderUnavailable as e:
            last = p.raw.last if p.raw is not None else None
            if last and last[0] == 400 and b"symbol not found" in last[1].lower():
                raise SymbolNotFound(f"HTTP 400 from Tradier: {last[1].decode('utf-8', 'replace').strip()[:120]}") from e
            raise
        t = ticks(body)
        return [len(t), sum(x.get("volume") or 0 for x in t), chain_vol]

    @staticmethod
    def _check(st: dict) -> dict:
        got = [x for x in st["done"].values() if x[0] is not None]
        n = len(got)
        equal = sum(1 for _, v, c in got if v == c)
        return {"n": n, "failed": len(st["done"]) - n - st.get("gone", 0), "gone": st.get("gone", 0), "equal": equal, "share": round(equal / n, 4) if n else None,
                "ticks": sum(t for t, _, _ in got)}

    # ------------------------------------------------------------------------------------------- app component
    def routes(self) -> dict:
        return {}

    def start(self) -> None:
        if tradier.why_not_here() or not tradier.enabled():
            return
        self.started = True

        def loop():
            while not self._stop.wait(120):
                try:
                    self.step()
                except Exception:          # noqa: BLE001 - the loop must outlive any error
                    log.exception("tradier tape loop")
        threading.Thread(target=loop, daemon=True, name="tradier-tape").start()

    def step(self, now: Optional[datetime] = None) -> bool:
        """One turn of the loop: run_once, unless in quiet hours or waiting for the first cloud pull. True if it ran."""
        if self.quiet(now or datetime.now(timezone.utc)) or self.wait():
            return False
        self.run_once()
        return True

    def stop(self) -> None:
        self._stop.set()

    def build_static(self, data, state) -> dict:
        return {}

    def sources(self) -> list:
        if not self.started:
            return []
        days = dict(self.state.get("days", {}))
        done = sorted(k for k, v in days.items() if v.get("status") == "done")
        missed = sorted(k for k, v in days.items() if v.get("status") == "missed")
        no_chain = sorted(k for k, v in days.items() if v.get("status") == "no chain")
        part = {k: v for k, v in days.items() if v.get("status") == "partial"}
        last = days[done[-1]]["check"] if done else None
        detail = (f"{len(done)} days complete" + (f"; last {done[-1]}: {last['n']} contracts, {last['ticks']} trades, "
                                                  f"tick sizes sum to the chain's volume for {last['share']:.1%}"
                                                  if last and last["share"] is not None else "")
                  + "".join(f"; {k}: {len(v['done'])} of {len(v.get('want', {}))} fetched" for k, v in sorted(part.items()))
                  + "".join(f"; {k}: {v['gone']:,} contracts had expired and Tradier no longer serves their trades"
                            for k, v in sorted(days.items()) if v.get("gone"))
                  + (f"; no chain saved: {', '.join(k + (' (Tradier refused the key)' if 'refused' in days[k].get('why', '') else '') for k in no_chain[-5:])}" if no_chain else "")
                  + ". Every trade of every contract the app fetches, from Tradier's timesales, each night; kept for good")
        note = None
        gone = {k: v["gone"] for k, v in sorted(days.items()) if v.get("gone")}
        if gone:
            note = "trades lost: " + ", ".join(f"{k} {n:,} contracts (expired before the tape reached them)" for k, n in gone.items())
        elif missed:
            note = f"missed (older than Tradier's {TAPE_DAYS}-day window): {', '.join(missed[-5:])}"
        elif last and last["share"] is not None and last["share"] < 0.99:
            note = f"tick sizes match the chain's volume for only {last['share']:.1%} of contracts"
        return [{"name": "Tradier trade tape (nightly)", "provider": "Tradier /markets/timesales (your key, this PC only)",
                 "pages": [], "last_ok": self.state.get("last_ok"), "error": self.state.get("error"),
                 "fresh_h": 96, "detail": detail, "note": note}]
