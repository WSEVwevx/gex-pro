"""London Strategic Edge (LSE Data) client: local only, keyed, rate-limited, cached on disk.

Host https://download.londonstrategicedge.com, the key in the X-API-Key header (docs: londonstrategicedge.com/docs).
Endpoints used:
  /v3/options/chain?underlying=&type=&expiry=&strike=&strike_min=&strike_max=&min_dte=&max_dte=&limit=&offset=
      -> {underlying, underlying_price, underlying_at, contracts, returned, limit, offset, greeks_as_of, rows: [...]}
      rows: ticker, symbol, pair_id, underlying, contract_type, strike, expiry, dte, last_price, last_trade_at,
      volume_today, premium_today, iv, delta, gamma, theta, vega, greeks_underlying_price, greeks_at.
      limit 1-5000 (1000 when not given). No open interest. The Greeks are computed after each session from each
      contract's last trade (greeks_at) at the underlying price of that moment (greeks_underlying_price).
  /v3/preview?market=&symbol=&data=&timeframe=  the newest ten rows, not charged as rows: {columns, rows, ...}
  /v3/export   the same parameters with from= and to=; rows charged and capped (export(), never called by the app)
  /v3/usage    the plan, the markets the key opens, what it has used

Rules (rework workstream 3, CLAUDE.md "LSE data local only"):
  - the key comes only from %USERPROFILE%/.lse_key or $LSE_KEY; it is never printed, logged, put in a URL, saved
    or carried by an exception (every error names the HTTP status and LSE's error code only)
  - the client refuses to run on GitHub's servers (GITHUB_ACTIONS) and inside the hosted build or the archive writer
    (GEX_NO_LSE, set by gexpro build-site / archive): LSE values never reach the public site, the archive or the repo
  - a limiter is always on: at most `per_minute` calls a minute and `per_day` a day (counted on disk), plus an
    optional per-process `budget`
  - 429 -> wait the seconds LSE names (Retry-After, at most 60 s), once; 401/403 -> "unavailable: key refused",
    never retried; 5xx and network errors -> 2 retries, then unavailable
  - session chains are cached on disk (%LOCALAPPDATA%/gexsys/lse, never in git) and fetched until that session's
    Greeks land, then never again; the first time a session's Greeks are seen is logged (their landing time)
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from .. import marketcal
from .base import AuthError, ProviderError, ProviderUnavailable, RateLimitError

log = logging.getLogger(__name__)
HOST = "https://download.londonstrategicedge.com"
CREDIT = "Data: London Strategic Edge"
PAGE = 5000
MAX_RETRY_AFTER = 60.0
REFETCH_S = 15 * 60          # a session whose Greeks have not landed is asked again at most every 15 minutes


class LocalOnly(ProviderError):
    """LSE data may not be fetched here (GitHub's servers, the hosted build, the archive writer)."""


class KeyMissing(AuthError):
    pass


def _when(v) -> Optional[datetime]:
    """An ISO time (a bare one is UTC) as an aware datetime, else None."""
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00").replace(" ", "T")[:32])
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def read_key() -> Optional[str]:
    """The key from $LSE_KEY, else %USERPROFILE%/.lse_key (first line), else None. Never logged."""
    k = os.environ.get("LSE_KEY", "").strip()
    if k:
        return k
    try:
        k = (Path.home() / ".lse_key").read_text(encoding="utf-8").strip().splitlines()[0].strip()
    except (OSError, IndexError):
        return None
    return k or None


def why_not_here() -> Optional[str]:
    if os.environ.get("GITHUB_ACTIONS"):
        return "LSE data is local only: not on GitHub's servers"
    if os.environ.get("GEX_NO_LSE"):
        return "LSE data is local only: not in the hosted build or the archive"
    return None


def default_cache_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "gexsys" / "lse"


def probe_filters(filters: dict) -> dict:
    """The 1-row probe asks at the money. LSE's greeks_as_of describes the rows returned, and the band's first row is
    its lowest strike: deep in the money, never traded, so no Greeks and greeks_as_of None. The app then read "LSE
    serves None" and never fetched the chain (live check 2026-11-30: SPXW 5,600 call None; 7,280 call 27 Nov 18:14 UTC).
    The band is s0 x (1 -/+ b), so its middle is the spot; the probe keeps 0.5% around it."""
    lo, hi = filters.get("strike_min"), filters.get("strike_max")
    if lo is None or hi is None:
        return filters
    mid = (lo + hi) / 2
    return dict(filters, strike_min=int(mid * 0.995), strike_max=int(mid * 1.005) + 1)


def session_of(stamp: Optional[str]) -> Optional[date]:
    """The New York session date of an LSE time ('2026-11-25 20:58:19.448381162', UTC)."""
    if not stamp:
        return None
    try:
        t = datetime.fromisoformat(str(stamp)[:26].replace(" ", "T")).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return t.astimezone(marketcal.NY).date()


_COUNT_LOCK = threading.Lock()                  # one read-add-write of the day count at a time in this process


def _atomic_write(path: Path, data: dict, tries: int = 5) -> None:
    """Write via a temporary file of this process and thread only, then replace. Windows refuses a replace while
    another thread or a reader (antivirus, OneDrive) holds the target for a moment: retry briefly. Found 1 Dec: the
    NQ and ES builds shared one ".tmp" name, and the second write failed the whole ES chain."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    for i in range(tries):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == tries - 1:
                with contextlib.suppress(OSError):
                    tmp.unlink()
                raise
            time.sleep(0.05 * (i + 1))


class Limiter:
    """At most per_minute calls in any 60 s and per_day calls a UTC day (the day count lives on disk, so restarts
    share it), and at most `budget` calls for this process when given. Over a limit: LimitReached, never a wait."""

    def __init__(self, per_minute: int = 30, per_day: int = 2000, budget: Optional[int] = None,
                 folder: Optional[Path] = None, clock: Callable[[], float] = time.time):
        self.per_minute, self.per_day, self.budget = per_minute, per_day, budget
        self.folder, self.clock = folder, clock
        self.recent: deque = deque()
        self.used = 0
        self._mem_day = 0                       # the day count in memory (without a folder, the only one)
        self._mem_date: Optional[date] = None

    def _date(self) -> date:
        return datetime.fromtimestamp(self.clock(), timezone.utc).date()

    def _day_file(self) -> Optional[Path]:
        d = datetime.fromtimestamp(self.clock(), timezone.utc).date()
        return self.folder / f"calls-{d.isoformat()}.json" if self.folder else None

    def today(self) -> int:
        f = self._day_file()
        if not f:
            return self._mem_day if self._mem_date == self._date() else 0
        try:
            return int(json.loads(f.read_text(encoding="utf-8"))["calls"])
        except (OSError, ValueError, KeyError, TypeError):
            return 0

    def take(self) -> None:
        now = self.clock()
        while self.recent and now - self.recent[0] >= 60:
            self.recent.popleft()
        if self.budget is not None and self.used >= self.budget:
            raise RateLimitError(f"unavailable: the LSE call budget of {self.budget} for this run is used up")
        if len(self.recent) >= self.per_minute:
            raise RateLimitError(f"unavailable: {self.per_minute} LSE calls in the last minute (the limit)",
                                 retry_after=60 - (now - self.recent[0]))
        with _COUNT_LOCK:
            n = max(self.today(), self._mem_day if self._mem_date == self._date() else 0)
            if n >= self.per_day:
                raise RateLimitError(f"unavailable: {self.per_day} LSE calls today (the daily limit)")
            self.recent.append(now)
            self.used += 1
            self._mem_day, self._mem_date = n + 1, self._date()
            f = self._day_file()
            if f:
                try:
                    _atomic_write(f, {"calls": n + 1})
                except OSError as e:            # the count is kept in memory; a bookkeeping file never fails a build
                    log.warning("LSE call count not saved to %s: %s", f.name, e)


class LseClient:
    def __init__(self, key: Optional[str] = None, opener: Callable = urllib.request.urlopen,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
                 cache_dir: Optional[str] = "default", per_minute: int = 30, per_day: int = 2000,
                 budget: Optional[int] = None, timeout: float = 30.0):
        self._key = key if key is not None else read_key()
        self.opener, self.clock, self.sleep, self.timeout = opener, clock, sleep, timeout
        self.cache = default_cache_dir() if cache_dir == "default" else Path(cache_dir) if cache_dir else None
        self.limiter = Limiter(per_minute, per_day, budget, self.cache, clock)
        self.last_error: Optional[str] = None
        self.last_ok: Optional[float] = None

    def __repr__(self) -> str:                      # never the key
        return f"LseClient(cache={self.cache}, key={'set' if self._key else 'missing'})"

    # ---------------------------------------------------------------- HTTP
    def _redact(self, text: str) -> str:
        return text.replace(self._key, "[key]") if self._key else text

    def _fail(self, exc: ProviderError) -> ProviderError:
        self.last_error = self._redact(str(exc))
        exc.args = (self.last_error,)
        return exc

    def get(self, path: str, **params) -> dict:
        """GET HOST+path?params as JSON. Errors carry the status and LSE's error code, never the key or headers."""
        why = why_not_here()
        if why:
            raise self._fail(LocalOnly(why))
        if not self._key:
            raise self._fail(KeyMissing("unavailable: no LSE key (set LSE_KEY or write it to %USERPROFILE%\\.lse_key)"))
        q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        url = f"{HOST}{path}" + (f"?{q}" if q else "")
        waited = False
        for attempt in range(3):
            self.limiter.take()
            req = urllib.request.Request(url, headers={"X-API-Key": self._key, "Accept": "application/json",
                                                       "User-Agent": "GEX PRO (local)"})
            err: Optional[ProviderError] = None
            try:
                with self.opener(req, timeout=self.timeout) as r:
                    body = r.read()
                data = json.loads(body.decode("utf-8")) if body else {}
                self.last_ok, self.last_error = self.clock(), None
                return data
            except urllib.error.HTTPError as e:
                code = self._code(e)
                if e.code in (401, 403):
                    raise self._fail(AuthError(f"unavailable: key refused (HTTP {e.code}{code})")) from None
                if e.code == 429:
                    wait = self._retry_after(e)
                    if not waited and wait is not None and wait <= MAX_RETRY_AFTER:
                        waited = True
                        log.warning("LSE %s: 429, waiting %.0f s as asked", path, wait)
                        self.sleep(wait)
                        continue
                    raise self._fail(RateLimitError(f"unavailable: LSE rate limit (HTTP 429{code})", retry_after=wait)) from None
                if 400 <= e.code < 500:
                    raise self._fail(ProviderError(f"LSE refused the request (HTTP {e.code}{code})")) from None
                err = ProviderUnavailable(f"unavailable: LSE server error (HTTP {e.code}{code})")
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                err = ProviderUnavailable(f"unavailable: LSE did not answer ({type(e).__name__})")
            except ValueError:
                err = ProviderUnavailable("unavailable: LSE answered something that is not JSON")
            if attempt < 2:
                self.sleep(2.0 * (attempt + 1))
        raise self._fail(err) from None

    @staticmethod
    def _code(e: urllib.error.HTTPError) -> str:
        """LSE's own error code from the body (e.g. options-timeout), as ', <code>'; nothing else of the body."""
        try:
            d = json.loads(e.read().decode("utf-8"))
        except Exception:
            return ""
        c = d.get("code") or d.get("error") if isinstance(d, dict) else None
        return f", {c}" if isinstance(c, str) and len(c) <= 60 and c.replace("-", "").replace("_", "").isalnum() else ""

    @staticmethod
    def _retry_after(e: urllib.error.HTTPError) -> Optional[float]:
        try:
            v = (e.headers or {}).get("Retry-After")
            return max(0.0, float(v)) if v is not None else None
        except (TypeError, ValueError):
            return None

    # ---------------------------------------------------------------- endpoints
    def chain(self, root: str, *, type: Optional[str] = None, expiry: Optional[str] = None,
              strike_min: Optional[float] = None, strike_max: Optional[float] = None,
              min_dte: Optional[int] = None, max_dte: Optional[int] = None, resume: Optional[dict] = None) -> dict:
        """Every page of one root's chain: {underlying, greeks_as_of, contracts, rows}. A limit reached part-way raises
        RateLimitError with `.partial` ({head, rows, offset}); passing that back as `resume` carries on from there."""
        rows, offset, head = (list(resume["rows"]), resume["offset"], dict(resume["head"])) if resume else ([], 0, {})
        while True:
            try:
                d = self.get("/v3/options/chain", underlying=root, type=type, expiry=expiry, strike_min=strike_min,
                             strike_max=strike_max, min_dte=min_dte, max_dte=max_dte, limit=PAGE, offset=offset)
            except RateLimitError as e:
                e.partial = {"head": head, "rows": rows, "offset": offset} if head else None
                raise
            if not head:
                head = {k: d.get(k) for k in ("underlying", "underlying_price", "underlying_at", "contracts", "greeks_as_of")}
            # greeks_as_of describes the rows of that page (None on a page of untraded contracts), so pages differ:
            # the head keeps the newest; _fetch_landed checks each row's own greeks_at (live check 2026-11-30)
            elif d.get("greeks_as_of") and (not head["greeks_as_of"] or d["greeks_as_of"] > head["greeks_as_of"]):
                head["greeks_as_of"] = d["greeks_as_of"]
            page = d.get("rows") or []
            rows += page
            offset += len(page)
            if not page or len(page) < PAGE or offset >= (d.get("contracts") or 0):
                break
        return dict(head, rows=rows)

    def preview(self, market: str, symbol: str, timeframe: Optional[str] = None, data: Optional[str] = None) -> dict:
        return self.get("/v3/preview", market=market, symbol=symbol, data=data, timeframe=timeframe)

    def export(self, market: str, symbol: str, timeframe: str, start: str, end: str, data: Optional[str] = None,
               fmt: str = "json") -> dict:
        """History between two dates (rows are charged; the app never calls this on a schedule)."""
        return self.get("/v3/export", market=market, symbol=symbol, data=data, timeframe=timeframe,
                        **{"from": start, "to": end, "format": fmt})

    def usage(self) -> dict:
        return self.get("/v3/usage")

    # ---------------------------------------------------------------- session cache
    def _file(self, root: str, session: date) -> Optional[Path]:
        return self.cache / "chains" / f"{root}_{session.isoformat()}.json" if self.cache else None

    def cached(self, root: str, session: date) -> Optional[dict]:
        f = self._file(root, session)
        try:
            return json.loads(f.read_text(encoding="utf-8")) if f else None
        except (OSError, ValueError):
            return None

    def session_chain(self, root: str, session: date, **filters) -> Optional[dict]:
        """The chain whose Greeks are for `session`: from disk once landed (never fetched again); otherwise one 1-row
        probe (at most every 15 minutes) reads which session LSE serves, and the whole chain (many pages) is fetched
        only when that is `session`. When LSE still serves an earlier session the cache lacks, that one is stored
        too, so newest_landed() has it. None while `session` has not landed: the caller names what it uses instead."""
        have = self.cached(root, session)
        if have and have.get("landed"):
            return have
        if have and have.get("gone"):
            return None                     # LSE already serves a later session's Greeks: this one never lands here
        if have and self.clock() - have.get("fetched_at", 0) < REFETCH_S:
            return None
        gs = session_of(self.get("/v3/options/chain", underlying=root, limit=1, **probe_filters(filters)).get("greeks_as_of"))
        if gs and gs > session:
            self._store(root, session, {"root": root, "session": session.isoformat(), "fetched_at": self.clock(),
                                        "landed": False, "gone": True, "rows": [], "note": f"the Greeks already moved on to {gs}"})
            return None
        if gs == session:
            return self._fetch_landed(root, session, filters)
        self._store(root, session, {"root": root, "session": session.isoformat(), "fetched_at": self.clock(),
                                    "landed": False, "filters": filters, "note": f"LSE serves the Greeks of {gs}"})
        if gs and not (self.cached(root, gs) or {}).get("landed"):
            self._fetch_landed(root, gs, filters)
        return None

    def _fetch_landed(self, root: str, session: date, filters: dict) -> Optional[dict]:
        # a chain longer than the per-minute limit is fetched over several refreshes: the pages so far wait on disk
        # (not *.json, so never read as a landed session) and the next attempt carries on from them
        part = self._file(root, session)
        part = part.with_suffix(".part") if part else None
        resume = None
        try:
            got = json.loads(part.read_text(encoding="utf-8")) if part and part.exists() else None
            if got and got.get("filters") == filters:
                resume = got
        except (OSError, ValueError):
            pass
        try:
            got = self.chain(root, **filters, resume=resume)
        except RateLimitError as e:
            if part and getattr(e, "partial", None) and session_of(e.partial["head"].get("greeks_as_of")) == session:
                _atomic_write(part, dict(e.partial, filters=filters))
            raise
        except ProviderError:
            if part:
                part.unlink(missing_ok=True)    # e.g. the Greeks changed day while paging: start again
            raise
        if part:
            part.unlink(missing_ok=True)
        if session_of(got.get("greeks_as_of")) != session:
            return None                     # moved on between the probe and the pages: asked again later
        # each row's Greeks come from its own last trade: a row last traded on an earlier day carries that day's IV, so
        # only the session's own rows (and untraded ones, which have no IV) are kept
        got["rows"] = [r for r in got.get("rows") or [] if not r.get("greeks_at") or session_of(r["greeks_at"]) == session]
        rec = dict(got, root=root, session=session.isoformat(), fetched_at=self.clock(), landed=True, filters=filters)
        self._store(root, session, rec)
        self._log_landing(root, session, got.get("greeks_as_of"))
        return rec

    def _store(self, root: str, session: date, rec: dict) -> None:
        f = self._file(root, session)
        if f:
            _atomic_write(f, rec)

    def _log_landing(self, root: str, session: date, greeks_as_of: Optional[str]) -> None:
        """The first time a session's Greeks were seen, per root: when the Greeks become usable before 09:30."""
        f = self.cache / "landing.json"
        try:
            seen = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            seen = {}
        k = f"{root} {session.isoformat()}"
        if k not in seen:
            seen[k] = {"first_seen": datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(),
                       "greeks_as_of": greeks_as_of}
            _atomic_write(f, seen)

    def newest_landed(self, root: str, before: Optional[date] = None) -> Optional[dict]:
        """The newest session chain on disk whose Greeks landed (before `before` when given)."""
        folder = self.cache / "chains" if self.cache else None
        if not folder or not folder.is_dir():
            return None
        best = None
        for f in folder.glob(f"{root}_*.json"):
            try:
                d = date.fromisoformat(f.stem.split("_", 1)[1])
            except ValueError:
                continue
            if (before is None or d < before) and (best is None or d > best[0]):
                rec = self.cached(root, d)
                if rec and rec.get("landed"):
                    best = (d, rec)
        return best[1] if best else None

    # ---------------------------------------------------------------- Data health
    def health_row(self, usage: Optional[dict] = None, pages: Optional[list] = None) -> dict:
        """One Data health row (gexpro/health.py): plan, calls today, last greeks_as_of, cache age, landing times."""
        landing = {}
        try:
            landing = json.loads((self.cache / "landing.json").read_text(encoding="utf-8")) if self.cache else {}
        except (OSError, ValueError):
            pass
        last = max(landing.values(), key=lambda v: v.get("greeks_as_of") or "", default={})
        plan = None
        if usage:
            plans = {v.get("plan") for v in (usage.get("history") or {}).values() if isinstance(v, dict)}
            plan = ", ".join(sorted(p for p in plans if p)) or None
        bits = [f"calls today {self.limiter.today()}/{self.limiter.per_day}"]
        if plan:
            bits.insert(0, f"plan {plan}")
        def et(v):
            t = _when(v)
            return f"{t.astimezone(marketcal.NY):%b %d %H:%M} ET" if t else "?"
        if last:
            bits.append(f"newest Greeks {et(last.get('greeks_as_of'))}, first fetched {et(last.get('first_seen'))}")
        why = why_not_here()
        # this row's client is not the chain's (gexsys/component.py builds its own), so its in-memory last_ok is empty:
        # the newest landed session's first fetch, saved on disk, is the last success that matters
        seen = _when(last.get("first_seen")) if last else None
        ok = max([t for t in (datetime.fromtimestamp(self.last_ok, timezone.utc) if self.last_ok else None, seen) if t],
                 default=None)
        return {"name": "Option IVs (LSE)", "provider": "London Strategic Edge (local only)", "pages": pages or [],
                "last_ok": ok.isoformat() if ok else None,
                "error": why or (None if self._key else "unavailable: no LSE key") or self.last_error,
                "detail": "; ".join(bits),
                "note": None if pages else "connected; no page uses it (START.bat sets GEX_LSE=1 for the OCC chain's smile)"}
