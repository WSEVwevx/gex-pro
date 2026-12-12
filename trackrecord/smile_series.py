"""The smile estimate's own track record: a separate series, on this PC only (rework workstream 8).

Plans frozen from the OCC chain with the previous session's per-strike smile (snapshots whose chain is "occ+lse", see
gexsys/providers/occ.py), graded exactly as the main record, but kept apart:
  - its own folder (%LOCALAPPDATA%/gexsys/trackrecord-smile), never mixed with the main record or its Cboe-era grades;
  - no public copy: never mirrored from or to the hosted site, never built into it (the series rests on London
    Strategic Edge data, which stays on this PC);
  - its own endpoint, /api/trackrecord-smile; no TradingView pastes (the paste stays on hold: study occ_lse_accuracy
    could not check levels against a full chain).
Unlocked by the owner on 2026-11-28 after study occ_lse_accuracy v2 part A ("better", n = 10)."""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from .component import FREEZE_AFTER, NY, OPEN, TrackRecordComponent
from .score import summarize

CREDIT = "Data: London Strategic Edge"     # = gexsys.providers.lse.CREDIT (tests/test_smile_series.py); local only
SINCE = "2026-11-28"          # the owner's word; sessions before it were never planned from the smile
LIVE_WINDOW = timedelta(minutes=60)     # frozen within an hour of its freeze time: live; later: rebuilt


def late(d: date, frozen_at: Optional[str]) -> bool:
    """Frozen after session d's open + FREEZE_AFTER + LIVE_WINDOW: the PC was off that morning, so the plan was frozen
    later from snapshots saved before the open (its data is still pre-open, but it is not a live freeze)."""
    return bool(frozen_at) and datetime.fromisoformat(frozen_at) > datetime.combine(d, OPEN, NY) + FREEZE_AFTER + LIVE_WINDOW


def _default_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "gexsys" / "trackrecord-smile"


class SmileTrackRecord(TrackRecordComponent):
    name = "trackrecord_smile"

    def __init__(self, *a, store_dir=None, **k):
        super().__init__(*a, store_dir=store_dir or _default_dir(), **k)

    def routes(self) -> dict:
        def get(q):
            self.tick()
            return 200, self.payload()
        return {"/api/trackrecord-smile": get}

    def mirror(self, url=None, fetch=None) -> list[str]:
        return []                                    # no public copy exists, by design

    def build_static(self, data, state) -> dict:
        return {}                                    # never part of the hosted site

    def backtest(self) -> dict:
        return {}                                    # the historical backtest is the main record's; not repeated here

    def sources(self) -> list:
        return []                                    # same price source as the main record, which has the row

    def _started(self):
        return max(super()._started() or SINCE, SINCE)

    def _pre_open(self, d) -> dict:
        """A plan frozen after the live window is labelled rebuilt when it is frozen (the OCC record's rule since 30 Nov;
        this series lacked it until 12 Dec 2026, when 6 of its 8 graded days were frozen as late as 3:56 PM ET)."""
        got = super()._pre_open(d) or {}
        now = self.clock()
        if not late(d, now.isoformat()):
            return got
        tag = {"built_at": now.isoformat(), "late": True}          # inputs from before the open, frozen afterwards
        return {m: (dict(inp, rebuilt=inp.get("rebuilt") or tag) if inp else inp) for m, inp in got.items()}

    def payload(self) -> dict:
        ss = self.sessions()
        graded = [s for s in ss if s.get("status") == "graded"]
        # days rebuilt from GitHub's morning save (gexpro/catchup.py) are kept apart: never one hit rate with live days
        # and so are plans frozen late, read from frozen_at for the days saved before the label existed (graded files
        # are never rewritten)
        rebuilt = lambda s: bool((s.get("plan") or {}).get("rebuilt")) or \
            late(date.fromisoformat(s["session"]), (s.get("plan") or {}).get("frozen_at"))

        def by_market(rows):
            out = {m: summarize([s for s in rows if s["market"] == m]) for m in sorted({s["market"] for s in ss})}
            out["ALL"] = summarize(rows)
            return out
        return {"now": self.clock().isoformat(), "started": self._started(), "series": "occ+lse", "credit": CREDIT,
                "label": f"estimate: OCC open interest + the previous session's smile ({CREDIT})",
                "stats": by_market([s for s in graded if not rebuilt(s)]),
                "stats_rebuilt": by_market([s for s in graded if rebuilt(s)]), "sessions": ss}
