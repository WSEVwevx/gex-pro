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
  * Tiers (notes/prompts/tradier.md step 3): expiries 0-NEAR_DTE days out are fetched on every refresh (TIER_RTH_S in
    the session), later ones at most every FAR_S, the expirations list once per ET day. Measured 6 Dec 2026 from the
    raw files: a full refresh is 41 calls for NDX+QQQ and 44 for SPX+SPY (1 quote, 2 expiration lists, 38/41 chains),
    12 of them chains within 7 days; so about 38 calls a minute for both markets in the session, inside RATE_PER_MIN.
    Each expiry's quotes come from one response, so its parity forward and IVs stay internally consistent; each
    tier's as-of time is in the snapshot's warnings and in Data health. Tradier's own window is per clock minute
    (X-Ratelimit-Allowed 120, -Used, -Available, -Expiry in epoch ms at the minute's end).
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
from datetime import datetime, timedelta, timezone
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
NEAR_DTE = 7                  # tiers: expiries this many calendar days out or fewer are fetched on every refresh
FAR_S = 300                   # later expiries at most this often
TIER_RTH_S = 60               # the Tradier worker's refresh in the session (gexsys/service.py asks refresh_s)
SOURCE, LABEL = "tradier", "TRADIER"
# a dropped or refused connection, a timeout, or a gateway error (502/503/504) is tried again after these waits (13 Dec
# 2026: one connection reset right after the PC woke left QQQ and SPY out of a pass, so both markets' levels came from
# the index options alone; 7 Dec 2026: two 504s from Tradier's gateway cost QQQ in one pass and ES its levels in another)
RETRY_WAIT_S = (1.0, 3.0)
RETRY_HTTP = (502, 503, 504)
_SHARED = RateLimiter(RATE_PER_MIN, burst=5)   # NQ and ES share it: two limiters of 100 could send 200 a minute


def _fault(body: str) -> Optional[str]:
    """Tradier's faultstring from an error body, or None."""
    try:
        f = (json.loads(body) or {}).get("fault") or {}
    except (ValueError, AttributeError):
        return None
    s = f.get("faultstring") if isinstance(f, dict) else None
    return s[:120] if isinstance(s, str) and s else None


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


CLOUD_REPO = "WSEVwevx/gex-pro-data"   # the PRIVATE repo: the nightly archive and the capture while this PC is off


def cloud_capture_here() -> bool:
    """The private repo's capture job (gexpro/cloud_capture.py, its capture.yml): on GitHub, in that repository only,
    and only when the job asks for it. The owner allowed Tradier captures there while the PC is off (5 Dec 2026)."""
    return (bool(os.environ.get("GITHUB_ACTIONS")) and os.environ.get("GITHUB_REPOSITORY") == CLOUD_REPO
            and os.environ.get("GEX_TRADIER_CLOUD") == "1")


def why_not_here() -> Optional[str]:
    """Tradier data is local only: the same fences as the LSE data (GEX_NO_LSE marks the hosted build and archive).
    The one exception is the private repo's capture job (cloud_capture_here): never the public repo or the site."""
    if os.environ.get("GITHUB_ACTIONS") and not cloud_capture_here():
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


CHECK_NAMES = {"V1": "open interest vs OCC", "V2": "chain complete", "V3": "quote age", "V4": "index price vs Yahoo"}


def check_summary(sym: str, res: list[dict]) -> str:
    """One market's data checks in words (the Data health row): "NDX: 1 of 4 checks passed; failed: quote age;
    not comparable now: open interest vs OCC, index price vs Yahoo". Was "NDX checks: V1 fail, V2 pass" (12 Dec 2026)."""
    name = lambda r: CHECK_NAMES.get(r["id"], r["id"])
    ok = sum(r["status"] == "pass" for r in res)
    out = f"{sym}: {ok} of {len(res)} check{'' if len(res) == 1 else 's'} passed"
    bad = [name(r) for r in res if r["status"] == "fail"]
    nc = [name(r) for r in res if r["status"] not in ("pass", "fail")]
    return out + (f"; failed: {', '.join(bad)}" if bad else "") + (f"; not comparable now: {', '.join(nc)}" if nc else "")


class _Dropped(Exception):
    """A call that got no answer (connection dropped or refused, timeout) or a gateway error: tried again."""


class SymbolNotFound(ProviderUnavailable):
    """HTTP 400 "Invalid parameter, <symbol>: symbol not found": Tradier does not know the contract. Seen 14 Dec 2026
    for every 11 Dec 2026 expiry asked for on the Monday night after (the nightly tape, /markets/timesales)."""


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
        self.sleep = time.sleep             # between tries of a call whose connection dropped (RETRY_WAIT_S)
        self.retry_wait_s = RETRY_WAIT_S    # () for a caller that counts its own tries (gexpro/tradier_tape.py)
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
        self._exps: dict = {}               # symbol -> (ET day, expirations): the list once a day
        self._far: dict = {}                # (symbol, expiration) -> (fetched at, rows): the far tier's last batch
        self.tiers: dict = {}               # symbol -> the last fetch's tiers: as-of times, counts, quote ages
        self.ratelimit: Optional[dict] = None   # the last response's X-Ratelimit-* headers (Data health headroom)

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
        waits = self.retry_wait_s
        for attempt in range(len(waits) + 1):
            if attempt:
                self.sleep(waits[attempt - 1])
            try:
                return self._get_once(path, params, token)
            except _Dropped as e:
                if attempt == len(waits):
                    raise ProviderUnavailable(f"{e}" + (f" (tried {attempt + 1} times)" if attempt else "")) from e.__cause__

    def _get_once(self, path: str, params: dict, token: str) -> dict:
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
                # Tradier's own reason, e.g. "Access Token not approved" (8 Dec 2026: a valid key whose market-data
                # approval was withdrawn; only the owner can fix that, in the Tradier account)
                fault = _fault(body)
                raise AuthError(f"HTTP {e.code}: Tradier refused the key" + (f" ({fault})" if fault else "")) from e
            if e.code == 429 or (e.code == 400 and "quota" in body.lower()):
                raise RateLimitError("Tradier rate limit (Quota Violation)") from e
            if e.code in RETRY_HTTP:                 # the gateway, not Tradier's answer: tried again
                raise _Dropped(f"HTTP {e.code} from Tradier") from e
            if e.code == 400 and "symbol not found" in body.lower():
                raise SymbolNotFound(f"HTTP 400 from Tradier: {body.strip()[:120]}") from e
            raise ProviderUnavailable(f"HTTP {e.code} from Tradier") from e
        except OSError as e:                         # no answer at all: tried again (an HTTP error is an answer)
            raise _Dropped(f"Tradier: {e}") from e
        except ValueError as e:                      # an answer that is not JSON: not tried again
            raise ProviderUnavailable(f"Tradier: {e}") from e

    def _keep(self, path: str, params: dict, status: int, headers: dict, body: bytes) -> None:
        """Save the response (never the key: it is a header, not a parameter) and note the server's clock."""
        rl = {k.lower(): v for k, v in headers.items() if k.lower().startswith("x-ratelimit")}
        if rl:
            self.ratelimit = rl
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
        return {q.get("symbol"): quote_fields(q) for q in _list((data.get("quotes") or {}).get("quote"))}

    def history(self, symbol: str, start: str, end: str) -> list[dict]:
        """Daily bars from /markets/history, oldest first: [{"date": "YYYY-MM-DD", "open", "high", "low", "close"}].
        Shape (made-up numbers): history.day = [{"date": "2026-01-02", "open": 100.0, "high": 101.5, "low": 99.25,
        "close": 100.75, "volume": 0}, ...]; one day comes as a dict, none as "history": null.
        Rows with a missing or non-positive price are left out."""
        data = self._get("/markets/history", symbol=symbol, interval="daily", start=start, end=end)
        out = []
        for d in _list((data.get("history") or {}).get("day") if isinstance(data.get("history"), dict) else None):
            row = {"date": str(d.get("date") or "")}
            for k in ("open", "high", "low", "close"):
                row[k] = _f(d.get(k))
            if len(row["date"]) == 10 and all(row[k] and row[k] > 0 for k in ("open", "high", "low", "close")):
                out.append(row)
        return sorted(out, key=lambda x: x["date"])

    def expirations(self, symbol: str, now: Optional[datetime] = None) -> list[str]:
        """The listed expirations, fetched once per ET day (a list that came back empty is asked again)."""
        day = (now or datetime.fromtimestamp(self.clock(), timezone.utc)).astimezone(marketcal.NY).date()
        hit = self._exps.get(symbol)
        if hit and hit[0] == day:
            return hit[1]
        data = self._get("/markets/options/expirations", symbol=symbol, includeAllRoots="true")
        out = [str(d) for d in _list((data.get("expirations") or {}).get("date"))]
        if out:
            self._exps[symbol] = (day, out)
        return out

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
        """Rows (contract, bid time, the server's clock at that response) for every expiry in range: 0-NEAR_DTE days
        fetched now, later ones from their last batch while it is younger than FAR_S."""
        today = now.astimezone(marketcal.NY).date()
        out, listed = [], set()
        tier = {"near_at": None, "far_at": None, "near_n": 0, "far_n": 0, "far_fetched": 0}
        for d in self.expirations(sym, now):
            dd = datetime.strptime(d, "%Y-%m-%d").date()
            dte = (dd - today).days
            if dte < 0 or dte > max_dte or (dte == 0 and not include_0dte):
                continue
            listed.add(d)
            near = dte <= NEAR_DTE
            hit = None if near else self._far.get((sym, d))
            if hit and 0 <= (now - hit[0]).total_seconds() < FAR_S:
                at, rows = hit
            else:
                at, rows = now, self._chain_rows(sym, d, mult, now)
                if not near:
                    self._far[(sym, d)] = (now, rows)
                    tier["far_fetched"] += 1
            # a chain that arrived at or after the expiry its pass still prices has no live quote: the 3:59:57 PM ET
            # pass of 7 Dec 2026 fetched QQQ's 0DTE chain at 4:00:19 PM and priced it (docs/METHODOLOGY.md 4a).
            # Contracts already expired at the pass's own time are left to the engine, as before.
            kept = [r for r in rows if not now < r[0].expiration <= r[2]]
            tier["late"] = tier.get("late", 0) + len(rows) - len(kept)
            rows = kept
            k = "near" if near else "far"
            tier[k + "_n"] += 1
            tier[k + "_at"] = at if tier[k + "_at"] is None else min(tier[k + "_at"], at)
            out.extend(rows)
        for key in [x for x in self._far if x[0] == sym and x[1] not in listed]:
            del self._far[key]                 # expired or out of range: never served again
        self.tiers[sym] = tier
        return out

    def _chain_rows(self, sym: str, d: str, mult: float, now: datetime) -> list:
        rows = self._get("/markets/options/chains", symbol=sym, expiration=d, greeks="true")
        out = []
        for o in _list((rows.get("options") or {}).get("option")):
            c = self._contract(o, sym, mult)
            if c is not None:              # with the server's clock at that response (V3), else this PC's
                out.append((c, _ms(o.get("bid_date")), self.server_now or now))
        return out

    def tier_ages(self, rows: list, spot: float, now: datetime) -> dict:
        """Median age in seconds, now, of the near-the-money quotes in each tier: what the map is built on. V3's
        quote_age measures the feed (age at each response); this adds the far tier's time in the cache."""
        today = now.astimezone(marketcal.NY).date()
        cur = self.server_now or now
        out = {}
        for k in ("near", "far"):
            sel = [(r[0], r[1], cur) for r in rows
                   if ((r[0].expiration.astimezone(marketcal.NY).date() - today).days <= NEAR_DTE) == (k == "near")]
            a = self.quote_age(sel, spot, now)
            out[k] = None if a is None else round(a, 1)
        return out

    def refresh_s(self, now: datetime) -> Optional[int]:
        """The worker's cadence in the session while Tradier answers (the near tier every minute); None otherwise."""
        if self.last_error is None and marketcal.session_state(now) == "RTH":
            return TIER_RTH_S
        return None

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
        spot, spot_t, derived_note = index_reference(source_key, spot_q, now)
        if not spot:
            raise ProviderUnavailable(f"no Tradier price for {source_key}")
        rows = self._chain(source_key, src.multiplier, now, max_dte, include_0dte)
        if not rows:
            raise ProviderUnavailable(f"Tradier returned no {source_key} options")
        in_rth = marketcal.session_state(now) == "RTH"
        # V3: quotes are timed against the server's own clock (its Date header), not this PC's
        age = self.quote_age(rows, spot, now)
        self._age = age
        tier = self.tiers.get(source_key) or {}
        tier["age_s"] = self.tier_ages(rows, spot, now)
        rt = in_rth and age is not None and age <= FRESH_S
        qual = Quality.REALTIME if rt else Quality.DELAYED
        self.last_quality = qual.value
        contracts = [replace(r[0], quote_quality=qual) for r in rows]
        if not in_rth:
            # outside cash hours the quotes are the last session's: solve each IV at its own quote time (the bid's, at least
            # the last close), then price gamma now (engine: greeks_time). Solved at now, Sunday 6 Dec 2026 read an
            # NDX daily IV of 58.6% and a +/-633 point NQ day: Friday's prices squeezed into Monday's few hours.
            # Only SPX/SPXW trade overnight (Cboe GTH): any other root's quote time is capped at its last trading minute
            # (the close + the 15-minute index/ETF curb). Mon 7 Dec 2026 08:00 UTC Tradier restamped Friday's NDXP
            # quotes (183.9/197.6, unchanged) to 03:00 ET, and the NQ daily IV went 21.8% -> 51.3%.
            closed = marketcal.last_close(now)
            contracts = [replace(c, greeks_time=quote_clock(c.root, r[1], closed, now)) if c.greeks_time is None and c.iv is None
                         else c for c, r in zip(contracts, rows)]
        warnings = ["Tradier full quoted chain (this PC only): IV solved from each live quote; open interest is the "
                    "previous close's"]
        if derived_note:
            warnings.append(derived_note)
        elif source_key == "NDX":
            warnings.append("NDX price is Tradier's derived value (no time stamp)")
        if tier.get("far_at") and tier.get("near_at") and tier["far_at"] < tier["near_at"]:
            warnings.append(f"expiries 0-{NEAR_DTE} days out: this refresh; later expiries as of "
                            f"{marketcal.clock(tier['far_at'], seconds=True)} ET (refreshed every {FAR_S // 60} min)")
        if not rt:
            warnings.append(f"quotes not shown to be real-time: near-the-money quotes {age:.0f}s old"
                            if age is not None and in_rth else "market closed: quotes are from the last session")
        checks = self._checks(source_key, spot, spot_q.get("time"), contracts, now)
        warnings += datachecks.warnings(checks)
        listed = {c.strike for c in contracts}
        late = {source_key: tier.get("late", 0)}           # contracts whose chain came after their expiry
        etf_ratio = None
        try:
            eq = q.get(etf) or {}
            if not eq.get("price"):
                raise ProviderUnavailable(f"no Tradier price for {etf}")
            r = spot / eq["price"]
            lo, hi = ETF_RATIO[source_key]
            if not lo <= r <= hi:
                raise ProviderUnavailable(f"price ratio {r:.2f} outside {lo:g}-{hi:g}")
            ec = [replace(r[0], quote_quality=qual) for r in self._chain(etf, 100, now, max_dte, include_0dte)]
            late[etf] = (self.tiers.get(etf) or {}).get("late", 0)
            contracts += merge_etf(contracts, ec, r, source_key, src.multiplier, etf_spot=eq["price"],
                                   asof=eq.get("time") or now, etf_q=dividend_yield(etf), index_strikes=listed)
            warnings.append(f"includes {etf} options in {source_key} terms ({r:.2f} {etf} contracts = 1 {source_key} contract)")
            etf_ratio = r
        except ProviderError as e:
            warnings.append(f"tradier: {etf} options not used ({e}); levels from {source_key} only")
        for sym, n in late.items():
            if n:
                warnings.append(f"{n} {sym} contract{'s' if n != 1 else ''} left out: the chain arrived after the expiry")
        return ChainSnapshot(underlying=src.vendor_symbol, source_kind=src.kind, spot=spot,
                             spot_time=spot_t, spot_quality=qual, contracts=contracts, source=SOURCE,
                             fetched_at=now, warnings=warnings, prev_close=spot_q.get("prev"),
                             rate=risk_free_rate(), div_yield=dividend_yield(source_key), etf_ratio=etf_ratio)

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
        bits = [f"{self.calls} call{'' if self.calls == 1 else 's'} since the app started"]
        for sym, res in sorted(self.checks.items()):
            bits.append(check_summary(sym, res))
        if self.last_quality:
            bits.append({"RT": "quotes measured real-time",
                         "DL": "quote times not confirmed real-time (measured in the cash session only)"}[self.last_quality])
        tiers = {}
        for sym, t in sorted(self.tiers.items()):
            et = lambda x: marketcal.clock(x, seconds=True) if x else None
            tiers[sym] = {"near_at": et(t.get("near_at")), "far_at": et(t.get("far_at")), "near_n": t.get("near_n"),
                          "far_n": t.get("far_n"), "age_s": t.get("age_s")}
            if t.get("near_n") or t.get("far_n"):
                bits.append(f"{sym}: {t.get('near_n')} expiries 0-{NEAR_DTE} days as of {et(t.get('near_at'))} ET, "
                            f"{t.get('far_n')} later as of {et(t.get('far_at'))} ET")
        rl = self.ratelimit or {}
        if rl.get("x-ratelimit-available") and rl.get("x-ratelimit-allowed"):
            bits.append(f"rate limit: {rl['x-ratelimit-available']} of {rl['x-ratelimit-allowed']} a minute left "
                        f"at the last call")
        return {"name": "Tradier options chain (this PC only)", "provider": "Tradier brokerage API (your account, read-only)",
                "pages": ["Levels", "Live table", "Heatmap"], "fresh_h": 2,
                "last_ok": self.last_ok.isoformat() if self.last_ok else None, "error": self.last_error,
                "note": "; ".join(bits), "tiers": tiers,
                "ratelimit": {k[len("x-ratelimit-"):]: v for k, v in rl.items()} or None}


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


GTH_ROOTS = marketcal.GTH_ROOTS           # Cboe Global Trading Hours: these quotes can be new overnight
CURB = timedelta(minutes=15)               # index and broad-ETF options trade 15 minutes past the cash close


def quote_fields(q: dict) -> dict:
    """One /markets/quotes entry: {"price" (last, else the bid/ask mid), "prev", "close", "time" (trade_date)}."""
    last, bid, ask = _f(q.get("last")), _f(q.get("bid")), _f(q.get("ask"))
    price = last if last and last > 0 else (0.5 * (bid + ask) if bid and ask else None)
    return {"price": price, "prev": _f(q.get("prevclose")), "close": _f(q.get("close")), "time": _ms(q.get("trade_date"))}


def index_reference(symbol: str, spot_q: dict, now: datetime) -> tuple[Optional[float], Optional[datetime], Optional[str]]:
    """(price, its time, note) of an index quote (quote_fields) read at `now`; the levels and the Quant tab's Options
    panel use the same rule."""
    spot, spot_t, note = spot_q.get("price"), spot_q.get("time"), None
    if spot and spot_t is None and marketcal.session_state(now) != "RTH":
        # Tradier's derived NDX keeps moving outside cash hours (Sun 6 Dec 2026, 22:31 ET: 26602.68 while Friday
        # closed at 26895.39 and NQ futures implied about 26710). The levels say "reference is the last close", so
        # use it: today's close when Tradier has one, else the previous close before today's session.
        closed_today = marketcal.last_close(now).astimezone(marketcal.NY).date() == now.astimezone(marketcal.NY).date()
        ref = spot_q.get("close") if closed_today else (spot_q.get("close") or spot_q.get("prev"))
        if ref:
            note = f"{symbol} outside cash hours: the last close {ref:,.2f} (Tradier's derived value {spot:,.2f} not used)"
            spot, spot_t = ref, marketcal.last_close(now)
    if spot_t and marketcal.session_state(now) != "RTH" and spot_t > marketcal.last_close(now):
        spot_t = marketcal.last_close(now)   # an index prints nothing after its close: a later stamp (SPX read
        # Sunday 23:44 ET on 6 Dec) is not a new price, and the day range must count from the close as for NDX
    return spot, spot_t, note


def quote_clock(root: str, quoted: Optional[datetime], closed: datetime, now: datetime) -> datetime:
    """Outside cash hours: the time a two-sided quote's IV is solved at. At least the last close; later only for a
    root that trades then (GTH roots: up to now; others: up to the close + CURB), so a restamped stale quote never
    shrinks the time to expiry."""
    t = max(quoted or closed, closed)
    return min(t, now if root in GTH_ROOTS else closed + CURB, now)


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

    def refresh_s(self, now: datetime) -> Optional[int]:
        return self.primary.refresh_s(now)

    def __getattr__(self, k):          # vol_date, live_info, ... from the OCC provider for the pages that read them
        if k in ("primary", "fallback") or k.startswith("__"):
            raise AttributeError(k)
        return getattr(self.fallback, k)
