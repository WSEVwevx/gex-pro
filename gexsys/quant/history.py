"""Daily index history for the Quant tab, from Tradier's /markets/history (this PC only, read-only).

One file per symbol, <root>/quant/history-<SYM>.json = {"symbol", "days": [[date, open, high, low, close], ...],
"fetched_at"}. A day once held is never fetched again or changed: each refresh asks only for the days after the
last one held (from START on the first run). Every response also goes through the Tradier client's raw store, so it
is kept and archived with the rest. Refreshes happen outside the quiet hours (08:30 ET to the close + 15 min on a
trading day: the live map has the rate budget then) and at most once an ET day per symbol once that day's close
is in.
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from .. import atomic, marketcal

log = logging.getLogger("gexsys.quant.history")

SYMBOLS = ("NDX", "SPX", "VIX")
START = date(2019, 1, 2)


def last_complete_day(now: datetime) -> date:
    """The newest trading day whose daily bar is final: today after its close + 30 minutes, else the one before."""
    d = now.astimezone(marketcal.NY).date()
    while not marketcal.is_trading_day(d) or now < marketcal.rth_close_dt(d) + timedelta(minutes=30):
        d -= timedelta(days=1)
    return d


class DailyHistory:
    def __init__(self, root: Path, provider: Callable[[], object], quiet: Callable[[datetime], bool]):
        self.dir = Path(root) / "quant"
        self.provider = provider          # () -> a TradierProvider (made on first use)
        self.quiet = quiet
        self.error: Optional[str] = None
        self.last_ok: Optional[str] = None

    def path(self, sym: str) -> Path:
        return self.dir / f"history-{sym}.json"

    def load(self, sym: str) -> dict:
        try:
            return json.loads(self.path(sym).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"symbol": sym, "days": [], "fetched_at": None}

    def closes(self, sym: str) -> list:
        """[(date, close)] oldest first."""
        return [(d[0], d[4]) for d in self.load(sym)["days"]]

    def due(self, sym: str, now: datetime) -> Optional[tuple]:
        """(start, end) to fetch, or None when the file already holds the last complete day."""
        end = last_complete_day(now)
        days = self.load(sym)["days"]
        start = date.fromisoformat(days[-1][0]) + timedelta(days=1) if days else START
        return (start, end) if start <= end else None

    def refresh(self, now: Optional[datetime] = None) -> None:
        now = now or datetime.now(timezone.utc)
        if self.quiet(now):
            return
        for sym in SYMBOLS:
            span = self.due(sym, now)
            if not span:
                continue
            try:
                rows = self.provider().history(sym, span[0].isoformat(), span[1].isoformat())
            except Exception as e:                      # noqa: BLE001 - the Data health row says what failed
                self.error = f"{sym}: {type(e).__name__}: {e}"[:200]
                log.warning("quant history %s", self.error)
                return
            cur = self.load(sym)
            have = cur["days"][-1][0] if cur["days"] else ""
            new = [[r["date"], r["open"], r["high"], r["low"], r["close"]] for r in rows if r["date"] > have]
            cur.update(days=cur["days"] + new, fetched_at=now.isoformat())
            self.dir.mkdir(parents=True, exist_ok=True)
            atomic.write_text(self.path(sym), json.dumps(cur, separators=(",", ":")))
        self.error, self.last_ok = None, now.isoformat()

    def summary(self) -> dict:
        out = {}
        for sym in SYMBOLS:
            d = self.load(sym)["days"]
            out[sym] = {"n": len(d), "first": d[0][0] if d else None, "last": d[-1][0] if d else None}
        return out
