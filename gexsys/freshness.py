"""How old a number may be before the site says it is behind, by the futures session state (marketcal.session_state:
RTH, ETH, CLOSED, HOLIDAY). Minutes. One table for the site and the levels ledger (gexpro/ledger.py).

The levels. This PC refreshes every minute in the cash session with Tradier (gexsys/providers/tradier.py TIER_RTH_S),
every 5 minutes with OCC + LSE, every 30 minutes overnight and hourly while the futures are shut (configs/free_*.json
"refresh"; the publisher also wakes the worker at each paste slot). The hosted build runs every 3-6 minutes while the
futures trade, later when GitHub is slow. LEVELS allows one missed refresh and a little; the page's own mark in the
cash session is tighter with Tradier (PAGE_RTH_TRADIER: two missed passes), as it was before this table (12 Dec 2026).

The 1-minute futures candles (Yahoo, delayed): a bar normally arrives 10-15 minutes after it closes; none while the
futures are shut. The Screener's stock prices (Yahoo): limited in the cash session only; outside it a price is the
close or a labelled pre-market / after-hours trade, and its time is shown.
"""
from __future__ import annotations

from datetime import timedelta

STATES = ("RTH", "ETH", "CLOSED", "HOLIDAY")
LEVELS = {"pc": {"RTH": 6, "ETH": 35, "CLOSED": 65, "HOLIDAY": 65},
          "hosted": {"RTH": 15, "ETH": 35, "CLOSED": 65, "HOLIDAY": 65},
          # the private repo's Tradier captures (gexpro/cloud_capture.py): every 15 minutes in the session; the 9:30
          # row takes the 9:20 seal (the state before 9:30 is the overnight one)
          "cloud": {"RTH": 16, "ETH": 35, "CLOSED": 65, "HOLIDAY": 65}}
PAGE_RTH_TRADIER = 3
CANDLES = {"RTH": 20, "ETH": 30}
STOCKS = {"RTH": 20}


def levels_age(writer: str) -> dict:
    """LEVELS[writer] as timedeltas, for the ledger."""
    return {s: timedelta(minutes=m) for s, m in LEVELS[writer].items()}


def page() -> dict:
    """What the page reads (data.freshness): minutes by state; a state left out has no limit."""
    return {"levels": LEVELS, "levels_rth_tradier": PAGE_RTH_TRADIER, "candles": CANDLES, "stocks": STOCKS}
