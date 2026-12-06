"""Tradier market data: a full quoted NDX / SPX chain, on this PC only (owner, 5 Dec 2026: "Yes, local only").

The owner's own Tradier brokerage account. Read-only: only GET /v1/markets/... is ever called, never an order, account
or trading endpoint. The token is read from %USERPROFILE%/.tradier_key (or $TRADIER_KEY) and never logged, printed,
committed or put in a URL. Never on GitHub's servers, in the hosted build or the archive (why_not_here): Tradier data
stays off the public site, the archive and every git branch.

Endpoints (docs.tradier.com/brokerage-api/market-data, read 5 Dec 2026; field names from a live response that day):
  GET /v1/markets/quotes?symbols=NDX,QQQ        last, bid, ask, trade_date (ms), prevclose
  GET /v1/markets/options/expirations?symbol=NDX&includeAllRoots=true
  GET /v1/markets/options/chains?symbol=NDX&expiration=YYYY-MM-DD&greeks=true
      one row per contract: symbol, root_symbol, option_type, strike, expiration_date, contract_size, bid, ask, last,
      volume, open_interest, bid_date / ask_date / trade_date (ms), greeks {delta, gamma, mid_iv, smv_vol, updated_at}

What the docs say, and what follows from it:
  * Options are real-time on a brokerage account (sandbox: 15-minute delayed). The response doesn't say which, so each
    snapshot measures it: the median age of the near-the-money quotes' bid_date at fetch time (FRESH_S).
  * Greeks and IV (ORATS) update once an hour from about 10:15 ET: older than the quotes. So a contract with a two-sided
    quote gets no IV here and the engine solves one from the live mid at the current price (configs: recompute_greeks
    "always"); ORATS' mid_iv is kept only for a contract without a usable quote. Vendor gamma is never used.
  * NDX is a Tradier-derived value (the docs: "NDX, RUT, and COMP are derived values"); its quote has no time.
  * Rate limits come back as HTTP 400 with "Quota Violation" in the body; requests are paced under RATE_PER_MIN.
  * Open interest is the OCC's from the previous close (end of day), as with every source.
QQQ / SPY options are merged in index terms exactly as the OCC chain does (providers/common.py merge_etf).
"""
from __future__ import annotations

import email.utils
import json
import os
import statistics
from dataclasses import replace
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from .. import atomic, datachecks, marketcal
from ..mapping import SOURCES
from ..models import ChainSnapshot, OptionContract, OptionType, Quality
from .base import AuthError, ProviderError, ProviderUnavailable, RateLimiter, RateLimitError
from .common import ETF_FOR, ETF_RATIO, STANDARD_ROOTS, dividend_yield, merge_etf, risk_free_rate

BASE = "https://api.tradier.com/v1"
RATE_PER_MIN = 90             # the key allows 120 a minute; one limiter for every caller: at most 95 in any 60 s
FRESH_S = 120                 # near-the-money quotes this fresh at fetch time, in the session: real-time
NEAR = 0.02                   # "near the money": strikes within 2% of the price
SOURCE, LABEL = "tradier", "TRADIER"
_SHARED = RateLimiter(RATE_PER_MIN, burst=5)   # NQ and ES share it: two limiters of 100 could send 200 a minute


def read_key() -> Optional[str]:
    """$TRADIER_KEY, else the first line of %USERPROFILE%/.tradier_key, else None. Never logged."""
    k = os.environ.get("TRADIER_KEY", "").strip()
    if k:
        return k
    try:
        k = (Path.home() / ".tradier_key").read_text(encoding="utf-8").strip().splitlines()[0].strip()
    except (OSError, IndexError):
        return None
    return k or None


def why_not_here() -> Optional[str]:
    """Tradier data is local only: the same fences as the LSE data (GEX_NO_LSE marks the hosted build and archive)."""
    if os.environ.get("GITHUB_ACTIONS"):
        return "Tradier data is local only: not on GitHub's servers"
    if os.environ.get("GEX_NO_LSE"):
        return "Tradier data is local only: not in the hosted build or the archive"
    return None


def enabled() -> bool:
    """START.bat sets GEX_TRADIER=1; a key on this PC; never on GitHub, the hosted build or the archive."""
    return os.environ.get("GEX_TRADIER") == "1" and why_not_here() is None and read_key() is not None


def _list(x) -> list:
    return [] if x is None else x if isinstance(x, list) else [x]


def _f(x) -> Optional[float]:
    try:
        v = None if x is None else float(x)
    except (TypeError, ValueError):
        return None
    return v if v is not None and v == v else None


def _ms(x) -> Optional[datetime]:
    v = _f(x)
    return datetime.fromtimestamp(v / 1000.0, tz=timezone.utc) if v and v > 0 else None


class TradierProvider:
    name = "tradier"
    label = LABEL

    def __init__(self, token: Optional[str] = None, opener: Callable = urllib.request.urlopen,
                 clock: Callable[[], float] = None, limiter: Optional[RateLimiter] = None, raw=None,
                 yahoo: Optional[Callable] = None, occ_cache: Optional[Path] = None):
        import time
        self._token = token
        self.opener = opener
        self.clock = clock or time.time
        self.limiter = limiter or _SHARED
        self.raw = raw                      # tradier_raw.RawStore: every response kept byte for byte (V17)
        self._under = None                  # the underlying being fetched: the raw folder
        self.server_now: Optional[datetime] = None   # the last response's HTTP Date (V3 times quotes by it)
        self.clock_offset_s: Optional[float] = None  # server Date minus this PC's clock at the response
        self.yahoo = yahoo                  # (symbol) -> (price, time) or None: V4's second opinion, no key sent
        self.occ_cache = Path(occ_cache) if occ_cache else None   # the OCC worker's files: V1's open interest
        self.checks: dict[str, list] = {}   # underlying -> the last fetch's V1-V4 results
        self._v1: dict[str, tuple] = {}     # underlying -> (ET day, result) once V1 was comparable that day
        self._v4: dict[str, tuple] = {}     # underlying -> (ET day, [|gap|, ...]) this session
        self._age: Optional[float] = None
        self.last_ok: Optional[datetime] = None
        self.last_error: Optional[str] = None
        self.last_quality: Optional[str] = None
        self.calls = 0

    # ---------------------------------------------------------------- HTTP (read-only market data)
    def _get(self, path: str, **params) -> dict:
        if not path.startswith("/markets/"):
            raise ProviderError("tradier: only market-data endpoints are allowed")      # never orders or accounts
        why = why_not_here()
        if why:
            raise AuthError(why)
        token = self._token or read_key()
        if not token:
            raise AuthError("no Tradier key on this PC (%USERPROFILE%\\.tradier_key)")
        self.limiter.wait()
        self.calls += 1
        req = urllib.request.Request(f"{BASE}{path}?{urllib.parse.urlencode(params)}",
                                     headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        try:
            with self.opener(req, timeout=30) as r:
                data = r.read()
                hdrs = dict(getattr(r, "headers", None) or {})
                self._keep(path, params, getattr(r, "status", 200), hdrs, data)
                return json.loads(data.decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            body = ""
            try:
                raw = e.read()
                self._keep(path, params, e.code, dict(e.headers or {}), raw)
                body = raw[:300].decode("utf-8", errors="replace")
            except Exception:
                pass
            if e.code in (401, 403):
                raise AuthError(f"HTTP {e.code}: Tradier refused the key") from e
            if e.code == 429 or (e.code == 400 and "quota" in body.lower()):
                raise RateLimitError("Tradier rate limit (Quota Violation)") from e
            raise ProviderUnavailable(f"HTTP {e.code} from Tradier") from e
        except (OSError, ValueError) as e:
            raise ProviderUnavailable(f"Tradier: {e}") from e

    def _keep(self, path: str, params: dict, status: int, headers: dict, body: bytes) -> None:
        """Save the response (never the key: it is a header, not a parameter) and note the server's clock."""
        d = headers.get("Date")
        if d:
            try:
                srv = email.utils.parsedate_to_datetime(d)
                self.server_now = srv
                self.clock_offset_s = (srv - datetime.fromtimestamp(self.clock(), timezone.utc)).total_seconds()
            except (TypeError, ValueError):
                pass
        if self.raw is not None:
            self.raw.save(self._under or "OTHER", path, dict(params), status, headers, body)

    def quotes(self, *symbols: str) -> dict[str, dict]:
        data = self._get("/markets/quotes", symbols=",".join(symbols))
        out = {}
        for q in _list((data.get("quotes") or {}).get("quote")):
            last, bid, ask = _f(q.get("last")), _f(q.get("bid")), _f(q.get("ask"))
            price = last if last and last > 0 else (0.5 * (bid + ask) if bid and ask else None)
            out[q.get("symbol")] = {"price": price, "prev": _f(q.get("prevclose")), "time": _ms(q.get("trade_date"))}
        return out

    def expirations(self, symbol: str) -> list[str]:
        data = self._get("/markets/options/expirations", symbol=symbol, includeAllRoots="true")
        return [str(d) for d in _list((data.get("expirations") or {}).get("date"))]

    # ---------------------------------------------------------------- the chain
    def _contract(self, o: dict, sym: str, mult: float) -> Optional[OptionContract]:
        try:
            root = (o.get("root_symbol") or sym).upper()
            if root not in STANDARD_ROOTS.get(sym, {sym}):
                return None
            exp = datetime.strptime(o["expiration_date"], "%Y-%m-%d").date()
            bid, ask = _f(o.get("bid")), _f(o.get("ask"))
            g = o.get("greeks") or {}
            two_sided = bid is not None and ask is not None and bid > 0 and ask >= bid
            orats = _f(g.get("mid_iv")) or _f(g.get("smv_vol"))
            gt = None
            if g.get("updated_at"):
                try:      # the docs give no zone; the 5 Dec value 21:00:03 for the 16:00 ET close says UTC
                    gt = datetime.strptime(g["updated_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                except ValueError:
                    gt = None
            return OptionContract(
                symbol=o["symbol"], root=root, underlying=sym,
                option_type=OptionType.CALL if o["option_type"] == "call" else OptionType.PUT,
                strike=float(o["strike"]), expiration=marketcal.option_expiry_time(exp, root),
                multiplier=float(o.get("contract_size") or mult),
                open_interest=_f(o.get("open_interest")), volume=_f(o.get("volume")),
                bid=bid, ask=ask, last=_f(o.get("last")), last_time=_ms(o.get("trade_date")),
                # a live two-sided quote: the engine solves the IV from its mid at the current price;
                # otherwise ORATS' hourly IV (never its gamma)
                iv=None if two_sided else (orats if orats and orats > 0 else None),
                gamma=None, delta=None, vendor_iv=orats if orats and orats > 0 else None,
                quote_quality=Quality.MISSING, oi_quality=Quality.EOD,
                greeks_quality=Quality.MISSING if two_sided or not orats else Quality.PROVIDER_CALC,
                greeks_time=None if two_sided else gt, exercise_style=SOURCES[sym].exercise if sym in SOURCES else "american",
            )
        except (KeyError, ValueError, TypeError):
            return None

    def _chain(self, sym: str, mult: float, now: datetime, max_dte: float, include_0dte: bool) -> list[OptionContract]:
        today = now.astimezone(marketcal.NY).date()
        out = []
        for d in self.expirations(sym):
            dd = datetime.strptime(d, "%Y-%m-%d").date()
            dte = (dd - today).days
            if dte < 0 or dte > max_dte or (dte == 0 and not include_0dte):
                continue
            rows = self._get("/markets/options/chains", symbol=sym, expiration=d, greeks="true")
            for o in _list((rows.get("options") or {}).get("option")):
                c = self._contract(o, sym, mult)
                if c is not None:          # with the server's clock at that response (V3), else this PC's
                    out.append((c, _ms(o.get("bid_date")), self.server_now or now))
        return out

    @staticmethod
    def quote_age(rows: list, spot: float, now: datetime) -> Optional[float]:
        """Median age in seconds of the near-the-money quotes (bid_date) when they were served: rows are
        (contract, bid time) or (contract, bid time, the server's clock at that response); `now` when it has none."""
        ages = [((r[2] if len(r) > 2 and r[2] else now) - r[1]).total_seconds() for r in rows
                if r[1] and abs(r[0].strike / spot - 1) <= NEAR]
        return statistics.median(ages) if ages else None

    def fetch_snapshot(self, source_key: str, max_dte: float = 45, include_0dte: bool = True) -> ChainSnapshot:
        if source_key not in ("NDX", "SPX"):
            raise ProviderError(f"the Tradier chain here covers NDX and SPX, not {source_key}")
        try:
            snap = self._fetch(source_key, max_dte, include_0dte)
        except ProviderError as e:
            self.last_error = str(e)
            raise
        self.last_ok, self.last_error = snap.fetched_at, None
        return snap

    def _fetch(self, source_key: str, max_dte: float, include_0dte: bool) -> ChainSnapshot:
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        self._under, self.server_now = source_key, None   # server_now: set by each response's Date
        src, etf = SOURCES[source_key], ETF_FOR[source_key]
        q = self.quotes(source_key, etf)
        spot_q = q.get(source_key) or {}
        spot = spot_q.get("price")
        if not spot:
            raise ProviderUnavailable(f"no Tradier price for {source_key}")
        rows = self._chain(source_key, src.multiplier, now, max_dte, include_0dte)
        if not rows:
            raise ProviderUnavailable(f"Tradier returned no {source_key} options")
        in_rth = marketcal.session_state(now) == "RTH"
        # V3: quotes are timed against the server's own clock (its Date header), not this PC's
        age = self.quote_age(rows, spot, now)
        self._age = age
        rt = in_rth and age is not None and age <= FRESH_S
        qual = Quality.REALTIME if rt else Quality.DELAYED
        self.last_quality = qual.value
        contracts = [replace(r[0], quote_quality=qual) for r in rows]
        warnings = ["Tradier full quoted chain (this PC only): IV solved from each live quote; open interest is the "
                    "previous close's"]
        if source_key == "NDX":
            warnings.append("NDX price is Tradier's derived value (no time stamp)")
        if not rt:
            warnings.append(f"quotes not shown to be real-time: near-the-money quotes {age:.0f}s old"
                            if age is not None and in_rth else "market closed: quotes are from the last session")
        checks = self._checks(source_key, spot, spot_q.get("time"), contracts, now)
        warnings += datachecks.warnings(checks)
        listed = {c.strike for c in contracts}
        try:
            eq = q.get(etf) or {}
            if not eq.get("price"):
                raise ProviderUnavailable(f"no Tradier price for {etf}")
            r = spot / eq["price"]
            lo, hi = ETF_RATIO[source_key]
            if not lo <= r <= hi:
                raise ProviderUnavailable(f"price ratio {r:.2f} outside {lo:g}-{hi:g}")
            ec = [replace(r[0], quote_quality=qual) for r in self._chain(etf, 100, now, max_dte, include_0dte)]
            contracts += merge_etf(contracts, ec, r, source_key, src.multiplier, etf_spot=eq["price"],
                                   asof=eq.get("time") or now, etf_q=dividend_yield(etf), index_strikes=listed)
            warnings.append(f"includes {etf} options in {source_key} terms ({r:.2f} {etf} contracts = 1 {source_key} contract)")
        except ProviderError as e:
            warnings.append(f"tradier: {etf} options not used ({e}); levels from {source_key} only")
        return ChainSnapshot(underlying=src.vendor_symbol, source_kind=src.kind, spot=spot,
                             spot_time=spot_q.get("time"), spot_quality=qual, contracts=contracts, source=SOURCE,
                             fetched_at=now, warnings=warnings, prev_close=spot_q.get("prev"),
                             rate=risk_free_rate(), div_yield=dividend_yield(source_key))

    # ---------------------------------------------------------------- data checks V1-V4 (gexsys/datachecks.py)
    def _checks(self, sym: str, spot: float, spot_t, contracts: list, now: datetime) -> list:
        today = now.astimezone(marketcal.NY).date()
        exps = [c.expiration.astimezone(marketcal.NY).date() for c in contracts]
        prev = self._sessions(sym, today, len(contracts), len(set(exps)),
                              record=marketcal.session_state(now) == "RTH")
        out = [self._v1_check(sym, contracts, now),
               datachecks.v2_complete(len(contracts), exps, prev, today, now),
               datachecks.v3_quote_age(self._age, self.clock_offset_s, now)]
        y = None
        rth = marketcal.session_state(now) == "RTH"
        if self.yahoo is not None and rth:          # V4 runs in the session only: no Yahoo request outside it
            try:
                y = self.yahoo(sym)
            except Exception:              # noqa: BLE001 - V4 then says "no Yahoo price"
                y = None
        day, gaps = self._v4.get(sym, (today, []))
        gaps = gaps if day == today else []
        v4 = datachecks.v4_spot(spot, spot_t, y[0] if y else None, y[1] if y else None, gaps, now)
        timed = y and y[0] and spot_t is not None and y[1] is not None             and abs((spot_t - y[1]).total_seconds()) <= datachecks.V4_SAME_TIME_S
        if rth and timed:                            # the session median is of time-matched gaps only
            self._v4[sym] = (today, gaps + [abs(spot / y[0] - 1)])
        out.append(v4)
        self.checks[sym] = out
        self._log_checks(sym, now, out)
        return out

    def _v1_check(self, sym: str, contracts: list, now: datetime) -> dict:
        today = now.astimezone(marketcal.NY).date()
        done = self._v1.get(sym)
        if done and done[0] == today:
            return done[1]
        f = self.occ_cache / f"occ_{sym}.txt" if self.occ_cache else None
        if not f or not f.exists():
            return datachecks.v1_open_interest({}, {}, now, None)
        from .occ import parse_series
        try:
            occ_at = datetime.fromtimestamp(f.stat().st_mtime, timezone.utc)
            if datachecks._oi_day(occ_at) != datachecks._oi_day(now):     # not comparable: no need to read the file
                return datachecks.v1_open_interest({}, {}, now, occ_at)
            occ_oi = {}
            for prod, ed, k, c_oi, p_oi in parse_series(f.read_text(encoding="utf-8")):
                occ_oi[(prod, ed, k, "C")] = c_oi
                occ_oi[(prod, ed, k, "P")] = p_oi
        except (OSError, ValueError) as e:
            return datachecks._r("V1", datachecks.NC, f"OCC file unreadable: {e}")
        mine = {(c.root, c.expiration.astimezone(marketcal.NY).date(), c.strike,
                 "C" if c.option_type == OptionType.CALL else "P"): c.open_interest
                for c in contracts if c.open_interest is not None}
        r = datachecks.v1_open_interest(mine, occ_oi, now, occ_at)
        if r["status"] != datachecks.NC:
            self._v1[sym] = (today, r)
        return r

    def _sessions(self, sym: str, today, contracts: int, expiries: int, record: bool = True) -> Optional[dict]:
        """The previous session's chain size for V2, and today's recorded (raw folder: sessions.json)."""
        if self.raw is None:
            return None
        f = self.raw.root / sym / "sessions.json"
        try:
            seen = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        except (OSError, ValueError):
            seen = {}
        prev_days = sorted(d for d in seen if d < today.isoformat())
        prev = seen[prev_days[-1]] if prev_days else None
        if record and marketcal.is_trading_day(today):   # in the session only: after the close today's expiry may go
            seen[today.isoformat()] = {"contracts": contracts, "expiries": expiries}
            try:
                atomic.write_text(f, json.dumps(seen, sort_keys=True))
            except OSError:
                pass
        return prev

    def _log_checks(self, sym: str, now: datetime, out: list) -> None:
        """Every check result, one line a fetch, kept with the raw responses (the Monday proof reads it)."""
        if self.raw is None:
            return
        try:
            f = self.raw.root / sym / f"{now.astimezone(marketcal.NY):%Y%m%d}" / "checks.jsonl"
            f.parent.mkdir(parents=True, exist_ok=True)
            with open(f, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"at": now.isoformat(), "checks": out}) + "\n")
        except OSError:
            pass

    def health_row(self) -> dict:
        bits = [f"calls since start {self.calls}"]
        for sym, res in sorted(self.checks.items()):
            bits.append(f"{sym} checks: " + ", ".join(f"{r['id']} {r['status']}" for r in res))
        if self.last_quality:
            bits.append({"RT": "quotes measured real-time", "DL": "quotes not shown to be real-time"}[self.last_quality])
        return {"name": "Tradier options chain (this PC only)", "provider": "Tradier brokerage API (your account, read-only)",
                "pages": ["Levels", "Live table", "Heatmap"], "fresh_h": 2,
                "last_ok": self.last_ok.isoformat() if self.last_ok else None, "error": self.last_error,
                "note": "; ".join(bits)}


def yahoo_price(sym: str) -> Optional[tuple]:
    """(price, time) of the index from Yahoo's chart metadata, for V4 only; no Tradier key is ever sent there."""
    from .occ import PRICE_URL, UA, YAHOO_SYM
    try:
        url = PRICE_URL.format(sym=urllib.parse.quote(YAHOO_SYM[sym]))
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=15) as r:
            m = json.loads(r.read())["chart"]["result"][0]["meta"]
        return float(m["regularMarketPrice"]), datetime.fromtimestamp(int(m["regularMarketTime"]), timezone.utc)
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None


class WithFallback:
    """Tradier first; when it fails (no key, refused, rate limit, network), the OCC estimate for that fetch.
    One worker and one snapshot folder ({M}-TRADIER); each snapshot's own `chain` says which source made it."""
    name = "tradier"
    label = LABEL

    def __init__(self, primary: TradierProvider, fallback):
        self.primary, self.fallback = primary, fallback
        self.last_label = LABEL
        self.smile_info: dict = {}

    def fetch_snapshot(self, source_key: str, max_dte: float = 45, include_0dte: bool = True) -> ChainSnapshot:
        try:
            snap = self.primary.fetch_snapshot(source_key, max_dte, include_0dte)
            self.last_label, self.smile_info = LABEL, {}
            return snap
        except ProviderError as e:
            snap = self.fallback.fetch_snapshot(source_key, max_dte, include_0dte)
            self.last_label = getattr(self.fallback, "label", "OCC")
            self.smile_info = getattr(self.fallback, "smile_info", {}) or {}
            snap.warnings.insert(0, f"Tradier unavailable ({e}): the OCC estimate is used for this calculation")
            return snap

    def __getattr__(self, k):          # vol_date, live_info, ... from the OCC provider for the pages that read them
        if k in ("primary", "fallback") or k.startswith("__"):
            raise AttributeError(k)
        return getattr(self.fallback, k)
