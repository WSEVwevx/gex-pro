"""VIX vs S&P 500, the last five years: data/vix-spx.json on the HOSTED SITE ONLY (owner, 8 Dec 2026).

Built on GitHub's servers by the hosted build; the local app never has this component, never fetches these sources
and never shows the card (gexpro/components.py adds it only when GITHUB_ACTIONS is "true"; the owner's PC never
requests cboe.com, feeds/hostswitch.py).

Sources (proved from GitHub with tools/probe_vix.py, run 48223723761, 8 Dec 2026):
  VIX      Cboe's daily history CSV (DATE,OPEN,HIGH,LOW,CLOSE; MM/DD/YYYY), backup Yahoo ^VIX daily
  S&P 500  Yahoo ^GSPC daily (no backup: unavailable if it fails)

Math (fixed before any result, docs in the card's help):
  window      the five years up to the newest date both series have: start = that date, five years earlier
              (29 Feb -> 28 Feb); trading days expected in it from gexsys.marketcal
  join        only the dates both series have; the dates only one has are counted and dropped
  vix stats   min, max (each with its date) and median of the joined VIX closes; today's percentile = the share of
              joined closes at or below the newest one, x100
  corr        Pearson correlation of the S&P 500's daily % change (c_t / c_t-1 - 1) with the VIX's daily point change
              (v_t - v_t-1), over consecutive joined dates; n = joined - 1
"""
from __future__ import annotations

import csv
import io
import json
import logging
import math
import os
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from gexsys import marketcal

log = logging.getLogger("gexpro.vixspx")
ET = ZoneInfo("America/New_York")
CBOE_VIX = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{s}?range=5y&interval=1d"
UA = {"User-Agent": "Mozilla/5.0 (GEX PRO)"}
YEARS = 5


def on_github() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"


def _get(url: str) -> bytes:
    if not on_github():                                   # belt and braces: the component is never built off GitHub
        raise OSError("the VIX vs S&P 500 chart is fetched on GitHub's servers only")
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return r.read()


def parse_cboe(raw: bytes) -> dict:
    """{date: close} from Cboe's CSV."""
    out = {}
    for row in csv.DictReader(io.StringIO(raw.decode("utf-8", "replace"))):
        try:
            d = datetime.strptime(row["DATE"].strip(), "%m/%d/%Y").date()
            c = float(row["CLOSE"])
        except (KeyError, ValueError, TypeError):
            continue
        if c > 0:
            out[d] = c
    if not out:
        raise ValueError("Cboe's VIX file had no rows")
    return out


def parse_yahoo(raw: bytes) -> dict:
    """{date (ET): close} from Yahoo's daily chart JSON (empty closes left out)."""
    r = json.loads(raw)["chart"]["result"][0]
    closes = r["indicators"]["quote"][0]["close"]
    out = {}
    for t, c in zip(r.get("timestamp") or [], closes):
        if c is not None and c > 0:
            out[datetime.fromtimestamp(t, timezone.utc).astimezone(ET).date()] = float(c)
    if not out:
        raise ValueError("Yahoo returned no closes")
    return out


def years_before(d: date, n: int) -> date:
    try:
        return d.replace(year=d.year - n)
    except ValueError:                                    # 29 Feb
        return d.replace(year=d.year - n, day=28)


def compute(vix: dict, spx: dict) -> dict:
    """The card's numbers from {date: close} series. Raises ValueError when the series do not overlap."""
    both = sorted(set(vix) & set(spx))
    if len(both) < 2:
        raise ValueError("the VIX and S&P 500 series share fewer than two dates")
    end = both[-1]
    start = years_before(end, YEARS)
    days = [d for d in both if d > start]
    in_v = {d for d in vix if start < d <= end}
    in_s = {d for d in spx if start < d <= end}
    v = [vix[d] for d in days]
    s = [spx[d] for d in days]
    order = sorted(range(len(v)), key=lambda i: v[i])
    m = len(v)
    median = v[order[m // 2]] if m % 2 else (v[order[m // 2 - 1]] + v[order[m // 2]]) / 2
    imin, imax = min(range(m), key=lambda i: (v[i], i)), max(range(m), key=lambda i: (v[i], -i))
    x = [s[i] / s[i - 1] - 1 for i in range(1, m)]
    y = [v[i] - v[i - 1] for i in range(1, m)]
    mx, my = sum(x) / len(x), sum(y) / len(y)
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y))
    sxx, syy = sum((a - mx) ** 2 for a in x), sum((b - my) ** 2 for b in y)
    corr = sxy / math.sqrt(sxx * syy) if sxx > 0 and syy > 0 else None
    expected, d = 0, start
    while d < end:
        d += timedelta(days=1)
        expected += marketcal.is_trading_day(d)
    return {
        "window": {"start": days[0].isoformat(), "end": end.isoformat(), "trading_days": expected},
        "n": m, "dropped": {"vix_only": len(in_v - in_s), "spx_only": len(in_s - in_v)},
        "series": [[dd.isoformat(), round(spx[dd], 2), round(vix[dd], 2)] for dd in days],
        "stats": {"vix_last": v[-1], "vix_last_date": days[-1].isoformat(),
                  "vix_pct": round(100 * sum(1 for a in v if a <= v[-1]) / m, 1),
                  "vix_min": v[imin], "vix_min_date": days[imin].isoformat(),
                  "vix_max": v[imax], "vix_max_date": days[imax].isoformat(),
                  "vix_median": round(median, 2),
                  "spx_last": s[-1], "spx_change_pct": round(100 * (s[-1] / s[0] - 1), 1),
                  "corr": None if corr is None else round(corr, 3), "corr_n": len(x)},
    }


def payload(get: Callable[[str], bytes] = _get, now: Optional[datetime] = None) -> dict:
    """The data file. A source that fails makes the card say "unavailable" and why; nothing older is shown."""
    now = now or datetime.now(timezone.utc)
    status = {}
    vix, vix_src = None, None
    try:
        vix, vix_src = parse_cboe(get(CBOE_VIX)), "Cboe (VIX daily history)"
        status["vix"] = {"ok": now.isoformat(), "error": None, "provider": vix_src}
    except Exception as e:                                # noqa: BLE001 - any failure falls to the backup
        err = f"Cboe: {type(e).__name__}: {e}"
        try:
            vix, vix_src = parse_yahoo(get(YAHOO.format(s="%5EVIX"))), "Yahoo Finance ^VIX (backup: Cboe failed)"
            status["vix"] = {"ok": now.isoformat(), "error": err, "provider": vix_src}
        except Exception as e2:                           # noqa: BLE001
            status["vix"] = {"ok": None, "error": f"{err}; Yahoo ^VIX: {type(e2).__name__}: {e2}", "provider": "Cboe, Yahoo ^VIX"}
    spx = None
    try:
        spx = parse_yahoo(get(YAHOO.format(s="%5EGSPC")))
        status["spx"] = {"ok": now.isoformat(), "error": None, "provider": "Yahoo Finance ^GSPC"}
    except Exception as e:                                # noqa: BLE001
        status["spx"] = {"ok": None, "error": f"Yahoo ^GSPC: {type(e).__name__}: {e}", "provider": "Yahoo Finance ^GSPC"}
    out = {"built": now.isoformat(), "status": status,
           "sources": {"vix": vix_src, "spx": "Yahoo Finance ^GSPC (daily close)"}}
    if vix is None or spx is None:
        out["unavailable"] = "; ".join(s["error"] for s in status.values() if s["error"] and not s["ok"])
        return out
    try:
        out.update(compute(vix, spx))
        out["asof"] = {"vix": max(vix).isoformat(), "spx": max(spx).isoformat()}
    except ValueError as e:
        out["unavailable"] = str(e)
    return out


class VixSpxComponent:
    """Hosted build only: no routes, one data file, one Data health row per source."""
    name = "vixspx"

    def __init__(self, get: Callable[[str], bytes] = _get) -> None:
        self.get = get
        self.last: Optional[dict] = None

    def routes(self) -> dict:
        return {}

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def build_static(self, data: Path, state: Path) -> dict:
        self.last = payload(self.get)
        data.mkdir(parents=True, exist_ok=True)
        (data / "vix-spx.json").write_text(json.dumps(self.last, separators=(",", ":")), encoding="utf-8")
        return {"vixspx": "unavailable" if self.last.get("unavailable") else "ok"}

    def sources(self) -> list:
        st = (self.last or {}).get("status") or {}
        rows = []
        for key, name in (("vix", "VIX daily history"), ("spx", "S&P 500 daily history")):
            s = st.get(key) or {}
            rows.append({"name": name, "provider": s.get("provider") or ("Cboe, backup Yahoo ^VIX" if key == "vix" else "Yahoo Finance ^GSPC"),
                         "pages": ["Backtesting"], "last_ok": s.get("ok"), "error": s.get("error"), "fresh_h": 30,
                         "note": None if s else "fetched by the hosted build"})
        return rows
