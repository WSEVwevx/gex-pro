"""When each briefing is due (US Eastern time).

  nyam : 09:00 ET on every trading day, for that day's session. Valid until the close (`session_close(d)` from
         the app shell, early closes included; 16:00 ET when none is given).
  asia : 19:00 ET on evenings whose next calendar day is a trading day (Sunday-Thursday, not before a
         holiday), for the next day's session. Globex is open again and Asia is starting (Tokyo opens at
         19:00 ET in winter, 20:00 in summer). Valid until 09:00 ET next morning, when the NY AM briefing takes over.
  weekly: 17:00 ET on the week's last trading day, once its final prices are in. Valid for a week.

A briefing missed because the app was off is written as soon as it starts, as long as its window is
still open (marked as late). `is_trading_day(date) -> bool` comes from the app shell.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Callable, Optional
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
KINDS = ("nyam", "asia", "weekly")
TITLES = {"nyam": "NY AM briefing", "asia": "Asia session briefing", "weekly": "Weekly recap"}
SLOT = {"nyam": time(9, 0), "asia": time(19, 0), "weekly": time(17, 0)}
# the regular cash session: this package may not import gexsys (tests/test_architecture.py); the app passes
# marketcal's session_close, these stand in only without it, and tests/test_one_calendar.py proves they equal
# gexsys.marketcal's on a regular day
CASH_OPEN, CASH_CLOSE = time(9, 30), time(16, 0)


def _slot_for_day(kind: str, d: date, is_trading_day: Callable,
                  session_close: Optional[Callable] = None) -> Optional[tuple[datetime, date, datetime]]:
    """(slot time, session date, window end) if `kind` has a slot on calendar day d."""
    if kind == "weekly":
        last = is_trading_day(d) and not any(is_trading_day(d + timedelta(days=i)) for i in range(1, 7 - d.weekday()))
        return (datetime.combine(d, SLOT[kind], NY), d, datetime.combine(d + timedelta(days=7), SLOT[kind], NY)) if last else None
    if kind == "nyam":
        if not is_trading_day(d):
            return None
        end = session_close(d) if session_close else datetime.combine(d, CASH_CLOSE, NY)
        return datetime.combine(d, SLOT[kind], NY), d, end
    nxt = d + timedelta(days=1)
    if not is_trading_day(nxt):
        return None
    return datetime.combine(d, SLOT[kind], NY), nxt, datetime.combine(nxt, SLOT["nyam"], NY)   # NY AM takes over


def latest(kind: str, now: datetime, is_trading_day: Callable,
           session_close: Optional[Callable] = None) -> Optional[tuple[datetime, date, datetime]]:
    """The most recent slot at or before `now` (looks back 10 days)."""
    d = now.astimezone(NY).date()
    for back in range(11):
        s = _slot_for_day(kind, d - timedelta(days=back), is_trading_day, session_close)
        if s and s[0] <= now:
            return s
    return None


def due(kind: str, now: datetime, is_trading_day: Callable,
        session_close: Optional[Callable] = None) -> Optional[tuple[datetime, date]]:
    """(slot, session) whose briefing should exist right now, or None outside every window."""
    s = latest(kind, now, is_trading_day, session_close)
    return (s[0], s[1]) if s and now < s[2] else None


def next_slot(kind: str, now: datetime, is_trading_day: Callable) -> Optional[datetime]:
    d = now.astimezone(NY).date()
    for ahead in range(11):
        s = _slot_for_day(kind, d + timedelta(days=ahead), is_trading_day)
        if s and s[0] > now:
            return s[0]
    return None


def slot_id(kind: str, slot: datetime) -> str:
    return f"{slot.astimezone(NY):%Y-%m-%d}-{kind}"
