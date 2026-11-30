"""The OCC estimate's own track record: a separate series, on this PC only (the owner, 2026-11-30: "Yes, add the series").

Since 19 Nov 2026 the levels come from OCC open interest with one VIX-family vol per expiry (snapshots whose chain is
"occ+vix", gexsys/providers/occ.py). The main record freezes only full-chain plans, so it stopped growing; this series
grades the estimate the site actually shows, exactly as the main record grades, but kept apart:
  - its own folder (%LOCALAPPDATA%/gexsys/trackrecord-occ), never mixed with the main record or its Cboe-era grades;
  - its own endpoint, /api/trackrecord-occ; no TradingView pastes, no public copy (not mirrored, not built);
  - a plan frozen after its session's freeze window (a past morning frozen from saved pre-open snapshots, or a morning
    this PC was off) is labelled rebuilt and graded apart: never one hit rate with plans frozen live."""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

from .component import FREEZE_AFTER, NY, OPEN
from .smile_series import SmileTrackRecord

SINCE = "2026-11-19"          # the first session on the OCC estimate (Cboe's free chains stopped answering on 19 Nov)
LIVE_WINDOW = timedelta(minutes=60)     # frozen within an hour of its freeze time: live; later: rebuilt


def _default_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "gexsys" / "trackrecord-occ"


class OccTrackRecord(SmileTrackRecord):
    name = "trackrecord_occ"

    def __init__(self, *a, store_dir=None, **k):
        super().__init__(*a, store_dir=store_dir or _default_dir(), **k)

    def routes(self) -> dict:
        def get(q):
            self.tick()
            return 200, self.payload()
        return {"/api/trackrecord-occ": get}

    def _pre_open(self, d) -> dict:
        got = super()._pre_open(d) or {}
        now = self.clock()
        if now <= datetime.combine(d, OPEN, NY) + FREEZE_AFTER + LIVE_WINDOW:
            return got
        late = {"built_at": now.isoformat(), "late": True}          # inputs from before the open, frozen afterwards
        return {m: (dict(inp, rebuilt=inp.get("rebuilt") or late) if inp else inp) for m, inp in got.items()}

    def _started(self):
        firsts = [s["session"] for s in self.sessions() if s.get("plan")]
        return max(min(firsts) if firsts else SINCE, SINCE)

    def payload(self) -> dict:
        out = super().payload()
        out.update(series="occ+vix", credit=None,
                   label="estimate: OCC open interest + one VIX-family vol per expiry (no skew)")
        return out
