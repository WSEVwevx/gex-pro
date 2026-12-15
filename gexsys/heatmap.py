"""The heatmap page's data: futures candles plus the GEX history drawn underneath them.

  candles   NQ / ES futures from Yahoo Finance's public chart data (about 10 minutes delayed)
  columns   one per saved snapshot: net GEX by price band ($M per 1%), from the snapshot's "heat"
            profile; older snapshots without it fall back to the relative profile (marked rel)
  levels    zero gamma and the call / put walls at each snapshot, as step lines

Snapshot prices are index points. Each column carries the futures mapping saved with its snapshot (f, o): the page
draws its levels (the walls, zero gamma, the hover's numbers, the Cockpit's replay) with it, never a later ratio
(14 Dec 2026: with the newest factor a 9:41 AM zero gamma sat 11.25 NQ points from where it was). The heat image's
bands (25-40 points wide) are drawn with the file's newest factor; the difference stays under one band.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from . import marketcal

log = logging.getLogger("gexsys.heatmap")
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval={tf}&range={rng}"
SYMBOL = {"NQ": "NQ%3DF", "ES": "ES%3DF"}
RANGE = {"1m": "5d", "5m": "5d", "15m": "10d"}     # 1m: a full 2-session view even on Mondays
MAX_COLUMNS = 700
HOSTED = "https://wsevwevx.github.io/gex-pro/data/heatmap-{market}-{tf}.json"   # the public copy (no LSE data)
HOSTED_TTL_S = 600
SAME_S = 60            # two sources within a minute: the same moment, the source in use wins
GAP_S = 600            # a backup column fills in only where Tradier saved nothing within 10 minutes
# outside the cash session a hosted column fills in only where this PC saved nothing within 65 minutes: longer than its
# cadence there (30 min overnight, an hour when closed; configs/free_*.json "refresh"). With 10 minutes the hosted OCC
# estimate slipped in between two overnight Tradier passes and the chart jumped 290 NQ points and back (14 Dec 2026,
# 2:11 AM ET). In the cash session this PC saves every 5 minutes, so GAP_S stays the rule there.
HOSTED_GAP_S = 3900
# the tooltip's name for each source folder on this PC ({M}-{label}), and for the hosted build's columns
SOURCE_LABEL = {"OCCLSE": "this PC: OCC + previous session's smile", "OCC": "this PC: OCC estimate",
                "CBOE": "this PC: full delayed chain", "TRADIER": "this PC: Tradier full chain"}
HOSTED_LABEL = "hosted build"
CLOUD_LABEL = "GitHub: Tradier cloud capture"   # captured in the private repo while this PC was off (gexpro/cloud_capture.py)


def label(c: dict, folder_label: str) -> str:
    """A column's source: the cloud's own name for a cloud capture, else its folder's."""
    return CLOUD_LABEL if c.pop("cloud", False) else folder_label


def tradier_only(worker) -> bool:
    """The Tradier chain is in use: the heatmap shows its snapshots only. The OCC estimates (the comparison worker
    beside it, older folders, the hosted build) are a different, weaker model and never mix into its columns."""
    return str(getattr(worker, "key", "")).endswith("-TRADIER")


def parse_candles(raw: bytes) -> list:
    """[[unix seconds, open, high, low, close, volume], ...] without empty bars (volume 0 where Yahoo has none:
    the chart's VWAP then leaves those bars out of its sums)."""
    r = json.loads(raw)["chart"]["result"][0]
    q = r["indicators"]["quote"][0]
    vol = q.get("volume") or []
    out = []
    for i, t in enumerate(r.get("timestamp") or []):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None not in (o, h, l, c) and min(o, h, l, c) > 0:
            v = vol[i] if i < len(vol) and vol[i] and vol[i] > 0 else 0
            out.append([int(t), round(o, 2), round(h, 2), round(l, 2), round(c, 2), int(v)])
    return clean_candles(out)


def clean_candles(bars: list) -> list:
    """Fix bad prints: Yahoo sometimes sends a bar that OPENS at a stale price far from the market, and that
    stale open is also its high or low (e.g. 2026-10-30 15:00 ET, NQ open = high = 29562 with the market at
    28240). A bar's open counts as bad when it is more than 10 typical bar ranges AND 1% of price away from
    its own close, the previous close and the next open; it is set to the previous close, and the high or low
    it made is cut back to the bar's real prices. Real spikes open near the previous close and stay as they
    are, wicks and all (the 2025-04-07 headline spike, for example)."""
    if len(bars) < 3:
        return bars
    ranges = sorted(b[2] - b[3] for b in bars)
    typical = ranges[len(ranges) // 2] or min((r for r in ranges if r > 0), default=0)
    for i, b in enumerate(bars):
        t, o, h, low, c = b[:5]
        ref = [c] + ([bars[i - 1][4]] if i else []) + ([bars[i + 1][1]] if i + 1 < len(bars) else [])
        limit = max(10 * typical, 0.01 * c)
        if min(ref) - limit <= o <= max(ref) + limit:
            continue
        new_o = bars[i - 1][4] if i else c
        new_h = h if h < o else max(new_o, c)          # the high was the stale open: the bar's real top is unknown
        new_l = low if low > o else min(new_o, c)
        bars[i] = [t, new_o, max(new_h, new_o, c), min(new_l, new_o, c), c, *b[5:]]
        log.info("candle %s: bad open %s replaced by the previous close %s", t, o, new_o)
    return bars


def fetch_candles(market: str, tf: str) -> list:
    req = urllib.request.Request(YAHOO.format(sym=SYMBOL[market], tf=tf, rng=RANGE[tf]), headers={"User-Agent": "Mozilla/5.0 (GEX PRO)"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return parse_candles(r.read())


def _p(v):
    return v.get("price") if isinstance(v, dict) else v


def held(s: dict) -> bool:
    """The options behind this snapshot were not trading (NDX/NDXP outside the cash session; SPXW trades overnight):
    its levels are the last session's, held from the close. Older snapshots say so only in the reference's text."""
    fwd = s.get("forward") or {}
    if "options_live" in fwd:
        return fwd["options_live"] is False
    return str(fwd.get("reference_source", "")).startswith("quoted price (the market is closed")


def columns_from(folder: Path, since: datetime, provider: Optional[str] = None) -> list:
    """Every saved snapshot after `since` in a worker's snapshot folder, oldest first (with `provider`: only the
    snapshots that provider made, e.g. not the fallback's when Tradier failed)."""
    cols = []
    for day in sorted(folder.glob("????????")):
        if not day.is_dir() or day.name < since.strftime("%Y%m%d"):
            continue
        for f in sorted(day.glob("*.json")):
            if f.name.endswith(".chain.json"):
                continue
            try:
                s = json.loads(f.read_text(encoding="utf-8"))
                t = datetime.fromisoformat(s["asof"])
            except (OSError, ValueError, KeyError):
                continue
            if t < since or s.get("status") == "UNAVAILABLE" or (provider and s.get("provider") != provider):
                continue
            heat = s.get("heat")
            if heat and heat.get("v"):
                col = {"t": int(t.timestamp()), "base": heat["base"], "w": heat["w"], "v": heat["v"]}
            else:
                pr = (s.get("extras") or {}).get("profile")
                if not pr:
                    continue
                col = {"t": int(t.timestamp()), "base": pr["base"], "w": pr["width"], "v": pr["values"], "rel": True}
            col.update(zg=_p(s.get("zero_gamma")), cw=_p(s.get("call_wall")), pw=_p(s.get("put_wall")))
            fm = s.get("futures_map") or {}
            if isinstance(fm.get("factor"), (int, float)) and not isinstance(fm["factor"], bool) and fm["factor"] > 0:
                col.update(f=fm["factor"], o=fm.get("offset") or 0.0)      # this snapshot's own mapping
            if s.get("capture") == "cloud":
                col["cloud"] = True
            if held(s):
                col["held"] = True
                if (s.get("forward") or {}).get("held_reference") is not None:
                    col["moved"] = True        # the close's options priced at the futures' price (engine move_to)
            cols.append(col)
    cols.sort(key=lambda c: c["t"])
    if len(cols) > MAX_COLUMNS:                        # keep the shape, drop density
        step = len(cols) / MAX_COLUMNS
        cols = [cols[int(i * step)] for i in range(MAX_COLUMNS)] + [cols[-1]]
    return cols


def market_columns(root: Path, market: str, key: str, since: datetime) -> list:
    """The local app's columns: every snapshot folder of the market on this PC ({M} and {M}-*: one per data source,
    e.g. NQ-CBOE until Nov 19, NQ-OCC, NQ-OCCLSE), merged by time, each with its source ("src"). Where another
    source saved within SAME_S of a snapshot of the source in use now (`key`), the one in use wins."""
    folders = [f for f in sorted(root.glob(f"{market}-*")) + [root / market] if f.is_dir()]
    mine, other = [], []
    for f in folders:
        for c in columns_from(f, since):
            c["src"] = label(c, SOURCE_LABEL.get(f.name.split("-", 1)[1] if "-" in f.name else "", "this PC"))
            (mine if f.name == key else other).append(c)
    ts = sorted(c["t"] for c in mine)
    cols = mine + [c for c in other if not _near(ts, c["t"], SAME_S)]
    cols.sort(key=lambda c: c["t"])
    return _thin(cols)


def _near(sorted_ts: list, t: int, within: int) -> bool:
    import bisect
    i = bisect.bisect_left(sorted_ts, t - within)
    return i < len(sorted_ts) and sorted_ts[i] <= t + within


def _thin(cols: list) -> list:
    if len(cols) > MAX_COLUMNS:                        # keep the shape, drop density
        step = len(cols) / MAX_COLUMNS
        cols = [cols[int(i * step)] for i in range(MAX_COLUMNS)] + [cols[-1]]
    return cols


def _get_hosted(url: str) -> bytes:
    from .hosted import host_off, offline_in_tests
    offline_in_tests()
    why = host_off(url)
    if why:
        raise OSError(why)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (GEX PRO)"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


def hosted_columns(market: str, tf: str, get=_get_hosted) -> list:
    """The hosted build's columns (its public heatmap file: OCC / Cboe-era snapshots, never LSE data)."""
    d = json.loads(get(HOSTED.format(market=market, tf=tf)))
    if d.get("market") != market:
        raise ValueError(f"the hosted file is for {d.get('market')!r}, not {market}")
    return [c for c in d.get("columns") or [] if isinstance(c, dict) and {"t", "base", "w", "v"} <= set(c)]


def _hosted_gap(t: int) -> int:
    """How far from this PC's columns a hosted one must be (seconds), by the session at its time."""
    rth = marketcal.session_state(datetime.fromtimestamp(t, timezone.utc)) == "RTH"
    return GAP_S if rth else HOSTED_GAP_S


def fill_from_hosted(cols: list, hosted: list, since: datetime) -> list:
    """`cols` plus the hosted columns for the times this PC saved nothing (no local column within GAP_S in the cash
    session, HOSTED_GAP_S outside it): the PC was off, the hosted build kept going. Hosted columns are marked
    src="hosted"."""
    ts = sorted(c["t"] for c in cols)
    lo = int(since.timestamp())
    add = [dict(c, src=HOSTED_LABEL) for c in hosted if c["t"] >= lo and not _near(ts, c["t"], _hosted_gap(c["t"]))]
    return _thin(sorted(cols + add, key=lambda c: c["t"]))


def fill_from_backup(cols: list, root: Path, market: str, key: str, since: datetime) -> list:
    """`cols` (the Tradier columns) plus, where Tradier saved nothing within GAP_S, the columns this PC's other sources
    saved ({M}-OCCLSE first, then the rest), marked backup=True with their source. The fallback saves under its own
    folder, so when Tradier refused all of 8 Dec 2026 the page showed the whole session as "no saved GEX"."""
    ts = sorted(c["t"] for c in cols)
    others = [f for f in sorted(root.glob(f"{market}-*")) if f.is_dir() and f.name != key]
    others.sort(key=lambda f: f.name != f"{market}-OCCLSE")          # the live-smile estimate wins a tie
    add, seen = [], []
    for f in others:
        for c in columns_from(f, since):
            if _near(ts, c["t"], GAP_S) or any(abs(c["t"] - t) <= SAME_S for t in seen):
                continue
            src = SOURCE_LABEL.get(f.name.split("-", 1)[1], "this PC")
            add.append(dict(c, src=f"{label(c, src)} (Tradier had nothing then)", backup=True))
            seen.append(c["t"])
    return _thin(sorted(cols + add, key=lambda c: c["t"]))


def build(worker, tf: str = "5m", candles: Optional[list] = None, hosted: Optional[list] = None,
          hosted_error: Optional[str] = None) -> dict:
    """The page's payload for one worker (one market) and one candle timeframe.

    hosted=None: the hosted build itself (its own state folder only, as before). With a list (the local app): every
    source folder on this PC, plus the hosted columns for the times this PC was off."""
    market = worker.cfg.market
    candles = candles if candles is not None else fetch_candles(market, tf)
    r = worker.result or {}
    m = (r.get("mapped") or {}).get("mapping") or {}
    since = datetime.fromtimestamp(candles[0][0], timezone.utc) - timedelta(hours=1) if candles else datetime.now(timezone.utc) - timedelta(days=5)
    local = hosted is not None or hosted_error is not None
    if local and tradier_only(worker):
        cols = columns_from(worker.store.root / worker.key, since, provider="TRADIER")
        for c in cols:
            c["src"] = label(c, SOURCE_LABEL["TRADIER"])
        # where Tradier saved nothing for GAP_S (it refused, e.g. all of 8 Dec 2026), the backup's snapshots from the
        # same folder fill in, labelled: the page showed a whole session as "no saved GEX" while the backup ran
        cols = fill_from_backup(cols, worker.store.root, market, worker.key, since)
        # and where this PC saved nothing at all (asleep: 8 Dec 2026, 5:51 am to 12:30 pm CT), GitHub's hosted estimate
        cols = fill_from_hosted(cols, hosted or [], since)
    elif local:
        cols = fill_from_hosted(market_columns(worker.store.root, market, worker.key, since), hosted or [], since)
    else:
        cols = columns_from(worker.store.root / worker.key, since)
    if cols and candles:
        # candles from before the saved GEX history would sit on an empty background: start an hour before the
        # first snapshot, but always keep at least the last two days of price action
        cut = min(cols[0]["t"] - 3600, candles[-1][0] - 2 * 86400)
        candles = [c for c in candles if c[0] >= cut]
    out = {"market": market, "tf": tf, "factor": m.get("factor") or 1.0, "offset": m.get("offset") or 0.0,
           "built": datetime.now(timezone.utc).isoformat(), "candles": candles, "columns": cols,
           "unit": "$M of dealer gamma per 1% move", "source": "candles: Yahoo Finance (delayed); GEX: saved snapshots (OCC open interest + VIX-family vols, an estimate)"}
    if local:
        n_h = sum(1 for c in cols if c.get("src") == HOSTED_LABEL)
        out["counts"] = {"local": len(cols) - n_h, "hosted": n_h, "hosted_error": hosted_error}
        n_b = sum(1 for c in cols if c.get("backup"))
        out["source"] = ("candles: Yahoo Finance (delayed); GEX: Tradier full-chain snapshots saved on this PC"
                         + (", and this PC's OCC estimate where Tradier had nothing" if n_b else "")
                         + (", and the hosted build's OCC estimate where this PC saved nothing" if n_h else "")
                         if tradier_only(worker) else
                         "candles: Yahoo Finance (delayed); GEX: snapshots saved on this PC"
                         + (", and the hosted build's for the times this PC was off" if n_h else "")
                         + (f" (hosted copy unavailable: {hosted_error})" if hosted_error else ""))
    return out


class HeatmapCache:
    """Cached per (market, timeframe) for the local app: 60 s, the last good copy kept if Yahoo fails."""

    def __init__(self, ttl_s: float = 60.0, get_hosted=_get_hosted):
        self.ttl_s = ttl_s
        self._lock = threading.Lock()
        self._data: dict = {}
        self._hosted: dict = {}           # (market, tf) -> (fetched at, columns or None, error or None)
        self.get_hosted = get_hosted
        self.hosted_status: dict = {}     # market -> {"ok", "error"}: the hosted copy's Data health row (local only)
        self.status: dict = {}            # market -> {"ok": last good fetch (ISO), "error": last failure or None}

    def note(self, market: str, error: Optional[str] = None) -> None:
        s = self.status.setdefault(market, {"ok": None, "error": None})
        if error:
            s["error"] = error
        else:
            s.update(ok=datetime.now(timezone.utc).isoformat(), error=None)

    def hosted(self, market: str, tf: str) -> tuple:
        """(columns, None) from the hosted copy, cached HOSTED_TTL_S; on a failure the last good copy, else
        ([], why). Never raises: the local heatmap works without it."""
        k = (market, tf)
        with self._lock:
            h = self._hosted.get(k)
        if h and time.time() - h[0] < HOSTED_TTL_S:
            return h[1] or [], h[2]
        try:
            cols, err = hosted_columns(market, tf, self.get_hosted), None
        except Exception as e:
            log.info("hosted heatmap %s %s: %s", market, tf, e)
            cols, err = (h[1] if h and h[1] else None), f"{type(e).__name__}: {e}"[:160]
        with self._lock:
            self._hosted[k] = (time.time(), cols, err)
        hs = self.hosted_status.setdefault(market, {"ok": None, "error": None})
        if err:
            hs["error"] = err
        else:
            hs.update(ok=datetime.now(timezone.utc).isoformat(), error=None)
        return cols or [], err

    def get(self, worker, tf: str) -> dict:
        key = (worker.key, tf)
        with self._lock:
            got = self._data.get(key)
            if got and time.time() - got[0] < self.ttl_s:
                return got[1]
        hc, herr = self.hosted(worker.cfg.market, tf)
        try:
            out = build(worker, tf, hosted=hc, hosted_error=herr)
            self.note(worker.cfg.market)
        except Exception as e:
            log.warning("heatmap %s %s failed: %s", worker.key, tf, e)
            self.note(worker.cfg.market, f"{type(e).__name__}: {e}")
            if got:
                return got[1]
            out = build(worker, tf, candles=[], hosted=hc, hosted_error=herr)
        with self._lock:
            self._data[key] = (time.time(), out)
        return out
