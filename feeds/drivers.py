"""NQ / ES drivers for the website's Screener: the stocks that move the two futures, and by how much.

  weights    Nasdaq-100 and S&P 500 index weights, slickcharts.com (public pages, refreshed every 12 h;
             the last good copy is kept, and feeds/index_weights.json is a dated fallback)
  prices     Yahoo Finance chart data incl. pre-market and after-hours (exchange data delayed)
  volume     today's volume vs the 3-month average (daily bars, refreshed every 12 h)
  earnings   Nasdaq.com's earnings calendar, the next 30 days (refreshed every 6 h). Where api.nasdaq.com is switched
             off (this PC, hostswitch) the dates come from the hosted site's own build, which reads Nasdaq.com on
             GitHub's servers (HOSTED): this computer never asks Nasdaq. The page says how far the calendar reaches.

Points contribution = index weight x the stock's % move x the futures price: roughly how many NQ / ES
points that stock's move is worth. An approximation (weights drift intraday, futures carry a basis).
"""
from __future__ import annotations

import html
import json
import logging
import math
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from . import hostswitch

log = logging.getLogger("feeds.drivers")
NY = ZoneInfo("America/New_York")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36",
      "Accept": "text/html,application/json"}
WEIGHTS_URL = {"NQ": "https://www.slickcharts.com/nasdaq100", "ES": "https://www.slickcharts.com/sp500"}
INTRADAY = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=1d&interval=5m&includePrePost=true"
DAILY = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=3mo&interval=1d"
EARNINGS = "https://api.nasdaq.com/api/calendar/earnings?date={d}"
HOSTED = "https://wsevwevx.github.io/gex-pro/data/screener.json"   # the hosted build's page ($GEXPRO_SCREENER_MIRROR)
EARN_DAYS = 30
FUTURES = {"NQ": "NQ=F", "ES": "ES=F"}
FALLBACK = Path(__file__).with_name("index_weights.json")
ROW = re.compile(r'<tr><td>\d+</td><td[^>]*><a href="/symbol/([^"]+)">([^<]*)</a></td><td><a[^>]*>[^<]*</a></td><td>([\d.]+)%</td>')
WHEN = {"time-pre-market": "before open", "time-after-hours": "after close"}
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def unescape(s: str) -> str:
    """Company names arrive HTML-encoded ("Eli Lilly &amp; Co.")."""
    return html.unescape(s)


def parse_weights(page: str) -> list:
    """[[symbol, company, weight %], ...] in index order."""
    return [[s, unescape(name).strip(), float(w)] for s, name, w in ROW.findall(page)]


def _ok(*v) -> bool:
    return all(isinstance(x, (int, float)) and math.isfinite(x) for x in v)


def _bars(r: dict) -> list:
    """[[unix seconds, open, high, low, close], ...] from one chart result, empty bars skipped."""
    q = ((r.get("indicators") or {}).get("quote") or [{}])[0]
    o, h, lo, c = (q.get(k) or [] for k in ("open", "high", "low", "close"))
    return [[int(t), round(o[i], 2), round(h[i], 2), round(lo[i], 2), round(c[i], 2)]
            for i, t in enumerate(r.get("timestamp") or []) if i < min(len(o), len(h), len(lo), len(c)) and _ok(o[i], h[i], lo[i], c[i])]


def parse_intraday(raw: bytes) -> Optional[dict]:
    """Last regular-session price and change, the latest pre-market / after-hours print, and the day's
    5-minute bars (pre-market and after-hours included) for the stock's chart."""
    try:
        r = json.loads(raw)["chart"]["result"][0]
        m = r["meta"]
        price, prev = float(m["regularMarketPrice"]), float(m["chartPreviousClose"])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    if not (math.isfinite(price) and math.isfinite(prev)) or price <= 0 or prev <= 0:
        return None
    reg = (m.get("currentTradingPeriod") or {}).get("regular") or {}
    t = m.get("regularMarketTime")
    t = int(t) if isinstance(t, (int, float)) and math.isfinite(t) and t > 0 else None
    out = {"price": price, "prev": prev, "pct": (price / prev - 1) * 100, "volume": m.get("regularMarketVolume"), "ext": None,
           "bars": _bars(r), "session": [reg.get("start"), reg.get("end")],
           # the price's own time; on a weekend a future's newest trade is Friday's, before the day Yahoo now reports
           # (its "previous close" is then that same price: a change of 0 that is no move; site sweep, 13 Dec 2026)
           "time": datetime.fromtimestamp(t, timezone.utc).isoformat() if t else None,
           "traded": None if t is None or not reg.get("start") else t >= reg["start"]}
    closes = ((r.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    last = next(((t, c) for t, c in zip(reversed(r.get("timestamp") or []), reversed(closes)) if c and _ok(c)), None)
    if last and reg.get("start") and reg.get("end"):
        t, c = last
        # Yahoo's periods are today's: a print before today's pre-market opened is the last session's after-hours
        # (site sweep, 14 Dec 2026: Friday 7:59 PM prints read "PRE" on Monday at 1 AM)
        pre0 = ((m.get("currentTradingPeriod") or {}).get("pre") or {}).get("start")
        session = ("after" if t >= reg["end"] or (pre0 and t < pre0) else "pre" if t < reg["start"] else None)
        if session and abs(c / price - 1) > 1e-6:
            out["ext"] = {"session": session, "price": round(c, 4), "pct": (c / price - 1) * 100,
                          "time": datetime.fromtimestamp(t, timezone.utc).isoformat()}
    return out


def parse_daily(raw: bytes) -> Optional[dict]:
    """3-month average volume (the last bar is excluded: it may be today), the last 20 closes, and the
    daily bars for the stock's chart."""
    try:
        r = json.loads(raw)["chart"]["result"][0]
        q = r["indicators"]["quote"][0]
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    vols = [v for v in (q.get("volume") or [])[:-1] if v and _ok(v)]
    closes = [round(c, 2) for c in (q.get("close") or []) if c and _ok(c)]
    return {"avg_volume": sum(vols) / len(vols) if vols else None, "spark": closes[-21:-1] if len(closes) > 1 else closes,
            "bars": _bars(r)}


def parse_earnings(raw: bytes, day: str) -> dict:
    """{symbol: {"date", "when"}} from one day of Nasdaq.com's earnings calendar."""
    try:
        rows = json.loads(raw)["data"]["rows"] or []
    except (KeyError, TypeError, ValueError):
        return {}
    return {r["symbol"]: {"date": day, "when": WHEN.get(r.get("time"), "")} for r in rows if r.get("symbol")}


class Drivers:
    def __init__(self, cache_path: Optional[Path] = None, ttl_s: float = 120.0, top: int = 15,
                 opener: Callable = urllib.request.urlopen, clock: Callable[[], float] = time.time, background: bool = False):
        self.cache_path, self.ttl_s, self.top, self.opener, self.clock = cache_path, ttl_s, top, opener, clock
        self.background = background            # the local app: past its life the page is served at once, rebuilt behind
        self._lock = threading.Lock()           # quick state (_out, _fetched, _charts, _refreshing)
        self._build_lock = threading.Lock()     # one build at a time
        self._refreshing = False
        self._slow = {"weights": None, "weights_at": 0.0, "earnings": {}, "earnings_at": 0.0, "daily": {}}
        self._prices: dict = {}
        self._out: Optional[dict] = None
        self._charts: dict = {}
        self._fetched = -1e18
        if cache_path and cache_path.exists():
            try:
                self._slow.update(json.loads(cache_path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass

    def _get(self, url: str, timeout: float = 15) -> bytes:
        hostswitch.check(url)
        with self.opener(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
            return r.read()

    def _try(self, url: str) -> Optional[bytes]:
        try:
            return self._get(url)
        except Exception as e:
            log.info("drivers: %s failed: %s", url, e)
            return None

    # ---- slow data: weights (12 h), earnings (6 h), average volume and sparkline (12 h), saved between runs
    def _refresh_slow(self, now: float, symbols_hint: list) -> None:
        S = self._slow
        if now - S["weights_at"] >= 12 * 3600 or not S["weights"]:
            got = {}
            for mkt, url in WEIGHTS_URL.items():
                raw = self._try(url)
                rows = parse_weights(raw.decode("utf-8", "replace")) if raw else []
                if len(rows) >= 50:
                    got[mkt] = rows
            if len(got) == 2:
                S["weights"] = {"asof": datetime.fromtimestamp(now, timezone.utc).isoformat(), "source": "slickcharts.com", **got}
                S["weights_at"] = now
            elif not S["weights"]:
                try:
                    S["weights"] = json.loads(FALLBACK.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    S["weights"] = None
        if now - S["earnings_at"] >= 6 * 3600 and hostswitch.why_off(EARNINGS):
            if now >= S.get("earnings_retry_at", 0):
                self._earnings_from_hosted(now)
        elif now - S["earnings_at"] >= 6 * 3600:
            today = datetime.fromtimestamp(now, NY).date()
            days = [today + timedelta(days=i) for i in range(-1, EARN_DAYS + 1)]
            days = [d for d in days if d.weekday() < 5]
            with ThreadPoolExecutor(max_workers=4) as ex:
                raws = list(ex.map(lambda d: self._try(EARNINGS.format(d=d.isoformat())), days))
            if any(raws):
                cal: dict = {}
                for d, raw in zip(days, raws):
                    for sym, e in (parse_earnings(raw, d.isoformat()) if raw else {}).items():
                        cal.setdefault(sym, e)            # earliest date first: the next report
                S.update(earnings=cal, earnings_at=now, earnings_asof=datetime.fromtimestamp(now, timezone.utc).isoformat(),
                         earnings_through=(today + timedelta(days=EARN_DAYS)).isoformat(), earnings_via=None,
                         earnings_covered=None, earnings_error=None)
            else:
                S["earnings_error"] = "Nasdaq.com did not answer"
        stale = [s for s in symbols_hint if now - (S["daily"].get(s) or {}).get("at", 0) >= 12 * 3600
                 or "bars" not in (S["daily"].get(s) or {})]            # copies cached before the charts had bars
        if stale:
            with ThreadPoolExecutor(max_workers=6) as ex:
                raws = list(ex.map(lambda s: self._try(DAILY.format(sym=urllib.parse.quote(s))), stale))
            for s, raw in zip(stale, raws):
                d = parse_daily(raw) if raw else None
                if d:
                    S["daily"][s] = dict(d, at=now)
        if self.cache_path:
            try:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                self.cache_path.write_text(json.dumps(S), encoding="utf-8")
            except OSError:
                pass

    def _earnings_from_hosted(self, now: float) -> None:
        """api.nasdaq.com is switched off here: the earnings dates of the hosted build's page, which read Nasdaq.com on
        GitHub's servers, with the time it read them and the last day its calendar covers. Its stocks are the same top
        names (same weights source); a stock it does not list stays unavailable, never "none". A copy of a copy is
        refused, and a failure keeps the last good dates (their own as-of time) and tries again in an hour."""
        S = self._slow
        url = os.environ.get("GEXPRO_SCREENER_MIRROR") or HOSTED
        try:
            d = json.loads(self._get(url))
            asof, through = d.get("earnings_asof"), d.get("earnings_through")
            if d.get("earnings_via"):
                raise ValueError("it holds a copy itself, not Nasdaq.com's own answer")
            if not (isinstance(asof, str) and isinstance(through, str) and DAY.fullmatch(through) and isinstance(d.get("stocks"), list)):
                raise ValueError("it carries no earnings calendar")
            stocks = [s for s in d["stocks"] if isinstance(s, dict) and isinstance(s.get("symbol"), str)]
            # only well-formed dates reach the page, which sorts and compares them as YYYY-MM-DD text
            cal = {s["symbol"].replace("-", "."): {"date": e["date"], "when": e.get("when") if e.get("when") in WHEN.values() else ""}
                   for s in stocks for e in [s.get("earnings")] if isinstance(e, dict) and isinstance(e.get("date"), str) and DAY.fullmatch(e["date"])}
            S.update(earnings=cal, earnings_at=now, earnings_asof=asof, earnings_through=through, earnings_via="hosted",
                     earnings_covered=sorted(s["symbol"] for s in stocks), earnings_error=None)
        except Exception as e:                      # noqa: BLE001 - any failure: unavailable, with the reason
            log.info("drivers: hosted earnings %s failed: %s", url, e)
            S["earnings_retry_at"] = now + 3600       # again in an hour; earnings_at stays the last good read
            S["earnings_error"] = f"the hosted site's copy could not be read ({e})"

    def _earnings_meta(self) -> dict:
        """How far the earnings calendar reaches, when it was read and by whom, for the page and Data health."""
        S = self._slow
        at = S.get("earnings_at") or 0
        asof = S.get("earnings_asof") or (datetime.fromtimestamp(at, timezone.utc).isoformat() if at and S.get("earnings") else None)
        through = S.get("earnings_through") or ((datetime.fromtimestamp(at, NY).date() + timedelta(days=EARN_DAYS)).isoformat()
                                                if asof else None)    # a copy saved before these fields: read at earnings_at
        off = hostswitch.why_off(EARNINGS)
        return {"earnings_asof": asof, "earnings_through": through, "earnings_via": S.get("earnings_via"),
                "earnings_source": "Nasdaq.com, read by the hosted site's build" if S.get("earnings_via") == "hosted" else "Nasdaq.com",
                "earnings_error": S.get("earnings_error") or (f"Nasdaq.com: {off}" if off and not asof else None)}

    def peek(self) -> Optional[dict]:
        """The last built page without waiting: None until the first load (about 30 s) finishes."""
        return self._out

    def weights(self) -> dict:
        """{"NQ": {yahoo symbol: weight %}, "ES": {...}}: every index member, from the last good copy."""
        self.get()                                               # loads them on first use
        with self._lock:
            W = self._slow["weights"] or {}
            return {m:{s.replace(".", "-"): w for s, _, w in W.get(m) or []} for m in ("NQ", "ES")}

    def universe(self) -> list:
        """The top `top` names by weight in each index, merged: [(yahoo symbol, name, w_nq, w_es)]."""
        W = self._slow["weights"] or {}
        nq = {s: (n, w) for s, n, w in W.get("NQ") or []}
        es = {s: (n, w) for s, n, w in W.get("ES") or []}
        pick = [s for s, _, _ in (W.get("NQ") or [])[:self.top]] + [s for s, _, _ in (W.get("ES") or [])[:self.top]]
        seen, out = set(), []
        for s in pick:
            if s in seen:
                continue
            seen.add(s)
            name = unescape((nq.get(s) or es.get(s))[0])         # also cached / bundled copies saved before decoding
            out.append((s.replace(".", "-"), name, nq.get(s, (None, 0.0))[1], es.get(s, (None, 0.0))[1]))
        return out

    def get(self, wait: bool = False) -> dict:
        """The page, rebuilt at most every ttl_s. With background=True (the local app) an old page is served at once,
        marked "refreshing", while a new one is built behind it: a cold Screener open waited 2.15 s on ~32 Yahoo calls
        (speed budget, 13 Dec 2026). Every price carries its own time, so the old page reads as what it is. wait=True,
        or background=False (the hosted build, tests), builds first."""
        now = self.clock()
        with self._lock:
            out = self._out
            if out is not None and now - self._fetched < self.ttl_s:
                return dict(out, refreshing=True) if self._refreshing else out     # a build behind has started
            if out is not None and self.background and not wait:
                if not self._refreshing:
                    self._refreshing = True
                    threading.Thread(target=self._build_behind, name="drivers-refresh", daemon=True).start()
                return dict(out, refreshing=True)
        return self._build()

    def _build_behind(self) -> None:
        try:
            self._build()
        except Exception:                           # noqa: BLE001 - the old page stays; tried again in 30 s
            log.exception("drivers: background refresh failed")
            with self._lock:                        # the build stamped its start: let a new one run soon (code review)
                self._fetched = self.clock() - self.ttl_s + 30
        finally:
            with self._lock:
                self._refreshing = False

    def _build(self) -> dict:
        with self._build_lock:
            now = self.clock()
            if self._out is not None and now - self._fetched < self.ttl_s:
                return self._out                    # built by another caller while this one waited
            self._fetched = now
            self._refresh_slow(now, [])
            uni = self.universe()
            syms = [u[0] for u in uni]
            self._refresh_slow(now, syms)
            want = syms + list(FUTURES.values())
            with ThreadPoolExecutor(max_workers=6) as ex:
                raws = list(ex.map(lambda s: self._try(INTRADAY.format(sym=urllib.parse.quote(s))), want))
            for s, raw in zip(want, raws):
                p = parse_intraday(raw) if raw else None
                if p:
                    self._prices[s] = dict(p, stale=False)
                elif s in self._prices:
                    self._prices[s]["stale"] = True
            fut = {m: self._prices.get(sym) for m, sym in FUTURES.items()}
            stocks = []
            for sym, name, w_nq, w_es in uni:
                p = self._prices.get(sym)
                if not p:
                    continue
                d = self._slow["daily"].get(sym) or {}
                e = self._slow["earnings"].get(sym.replace("-", ".")) or self._slow["earnings"].get(sym)
                covered = self._slow.get("earnings_covered")
                row = {"symbol": sym, "name": name, "price": p["price"], "pct": p["pct"], "change": p["price"] - p["prev"],
                       "ext": p["ext"], "volume": p["volume"], "avg_volume": d.get("avg_volume"),
                       "rel_volume": p["volume"] / d["avg_volume"] if p["volume"] and d.get("avg_volume") else None,
                       "w_nq": w_nq, "w_es": w_es, "spark": (d.get("spark") or []) + [round(p["price"], 2)],
                       "earnings": e, "earn_known": bool(e) or covered is None or sym in covered,
                       "earn_move": None, "stale": p["stale"], "time": p.get("time")}     # this price's own time
                for m, w in (("nq", w_nq), ("es", w_es)):
                    f = fut[m.upper()]
                    row["pts_" + m] = w / 100 * p["pct"] / 100 * f["price"] if f and w else None
                    row["ext_pts_" + m] = w / 100 * p["ext"]["pct"] / 100 * f["price"] if f and w and p["ext"] else None
                    row["earn_pts_" + m] = None        # the earnings implied move needs a stock option chain: none free
                stocks.append(row)
            totals = {}
            for m in ("NQ", "ES"):
                k, f = m.lower(), fut[m]
                rows = [r for r in stocks if r["w_" + k]]
                moved = f is not None and f.get("traded") is not False
                totals[m] = {"futures": {"price": f["price"], "time": f.get("time"),
                                         "change": f["price"] - f["prev"] if moved else None, "pct": f["pct"] if moved else None,
                                         "note": None if moved else "no trade yet in the session"} if f else None,
                             "names": len(rows), "weight": sum(r["w_" + k] for r in rows),
                             "pts": sum(r["pts_" + k] or 0 for r in rows), "ext_pts": sum(r["ext_pts_" + k] or 0 for r in rows),
                             "up": sum(r["pct"] > 0 for r in rows), "down": sum(r["pct"] < 0 for r in rows)}
            # each stock's chart, from the same downloads: today's 5-minute bars and 3 months of daily bars
            self._charts = {r["symbol"]: {"symbol": r["symbol"], "name": r["name"], "prev": self._prices[r["symbol"]]["prev"],
                                          "session": self._prices[r["symbol"]].get("session"),
                                          "intraday": self._prices[r["symbol"]].get("bars") or [],
                                          "daily": (self._slow["daily"].get(r["symbol"]) or {}).get("bars") or []} for r in stocks}
            W = self._slow["weights"] or {}
            times = [p["time"] for p in (self._prices.get(r["symbol"]) for r in stocks) if p and p.get("time")]
            self._out = {"fetched": datetime.fromtimestamp(now, timezone.utc).isoformat(),
                         "prices_asof": max(times) if times else None,     # the newest stock price's own time
                         "weights_asof": W.get("asof"), "weights_source": W.get("source"),
                         **self._earnings_meta(),
                         "source": "Weights: slickcharts.com. Prices: Yahoo Finance, delayed. Earnings: Nasdaq.com"
                                   + ((", read by the hosted site's build (this computer never asks Nasdaq.com)."
                                       if self._slow.get("earnings_via") == "hosted" else " (switched off on this computer).")
                                      if hostswitch.why_off(EARNINGS) else "."),
                         "totals": totals, "stocks": stocks}
            return self._out

    def charts(self, symbol: Optional[str] = None) -> dict:
        """Chart bars for one stock ({} if unknown), or {symbol: chart} for every stock on the page."""
        self.get()
        with self._lock:
            return dict(self._charts.get(symbol) or {}) if symbol else dict(self._charts)
