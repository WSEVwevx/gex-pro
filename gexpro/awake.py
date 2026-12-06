"""Keep this PC awake while a trading day needs the app (Windows only; a no-op elsewhere).

Found 1 Dec 2026 in Windows' own System log (Kernel-Power 42 / Power-Troubleshooter 1): the PC slept from 04:10 to
13:28 ET on 30 Nov and from 01:37 to 11:58 ET on 1 Dec, so neither morning's plan froze and the stream never ran.
This laptop sleeps after 5 hours idle on mains power and 5 minutes on battery.

From the start of the morning save's window (gexpro/rawsave.py WINDOW: 05:00 ET on a normal day) to 30 minutes after
the close (gexpro/server.py HOLD_AFTER), on trading days only (gexsys/marketcal.py), the service asks Windows not to
idle-sleep: SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED). The display flag is
needed: this PC uses Modern Standby (powercfg /a: "S0 Low Power Idle"), where the screen turning off for idle is what
starts standby, so the screen stays on through the window. The request
belongs to the thread that made it, so one thread holds it for the life of the service and clears it outside the
window; Windows drops it when the process ends. It cannot wake a PC that is already asleep, and closing the lid or
choosing Sleep still sleeps: the morning catch-up (gexpro/catchup.py) then rebuilds the plan from GitHub's save.

Since 6 Dec 2026 (the owner: "You can keep my computer on as long as you want") it is also on through the night
before a session, the same hold as the app's idle stop (gexpro/server.py stay_up: the next open within 20 hours,
so weeknights and Sunday evening, never Friday night or Saturday): the night jobs (Tradier archive and tape) finish
and the app is running at 05:00 ET. The screen stays on with it (Modern Standby, above).
"""
from __future__ import annotations

import logging
import sys
import threading
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from gexsys import marketcal

from . import rawsave

log = logging.getLogger(__name__)

ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002
AFTER = timedelta(minutes=30)          # as gexpro/server.py HOLD_AFTER: grading and the stream's last minutes
EVERY = 60.0                           # seconds between checks of the window


def window(d) -> Optional[tuple[datetime, datetime]]:
    """(start, end) of the keep-awake window on ET date d, or None on a non-trading day."""
    if not marketcal.is_trading_day(d):
        return None
    return marketcal.rth_open_dt(d) - rawsave.WINDOW, marketcal.rth_close_dt(d) + AFTER


def in_session(now: datetime) -> bool:
    """The trading day's own window: the morning save to 30 minutes after the close."""
    w = window(now.astimezone(marketcal.NY).date())
    return w is not None and w[0] <= now <= w[1]


def wanted(now: Optional[datetime] = None) -> bool:
    """The session window, or the night before a session (gexpro/server.py stay_up)."""
    now = now or datetime.now(timezone.utc)
    if in_session(now):
        return True
    from .server import stay_up          # lazy: server imports nothing from here, but keep the import graph flat
    return stay_up(now)


def _windows_set(on: bool) -> bool:
    """True when Windows accepted the request (the call returns the previous state, 0 on failure)."""
    if sys.platform != "win32":
        return False
    import ctypes
    flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED if on else 0)
    return bool(ctypes.windll.kernel32.SetThreadExecutionState(flags))


class KeepAwake:
    """One thread for the life of the service; `status()` feeds /api/about."""

    def __init__(self, setter: Callable[[bool], bool] = _windows_set, clock: Callable[[], datetime] = None,
                 every: float = EVERY):
        self.setter, self.every = setter, every
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.on, self.since, self.error = False, None, None
        self._stop = threading.Event()

    def check(self) -> None:
        want = wanted(self.clock())
        if want == self.on and self.since is not None:
            return
        try:
            ok = self.setter(want)
        except Exception as e:                       # never stops the service
            ok, self.error = False, f"{type(e).__name__}: {e}"
        if want and not ok:
            self.error = self.error or ("not Windows" if sys.platform != "win32" else "Windows refused the request")
            log.warning("could not keep the PC awake for the session: %s", self.error)
            self.on, self.since = False, self.clock()
            return
        self.on, self.since, self.error = want, self.clock(), None
        log.warning(("keeping the PC awake until 30 min after the close" if in_session(self.clock())
                     else "keeping the PC awake through the night before the session") if want
                    else "outside the session window: the PC may sleep again")   # WARNING: visible in the log

    def status(self) -> dict:
        return {"on": self.on, "since": self.since.isoformat() if self.since else None, "error": self.error}

    def start(self) -> threading.Thread:
        def loop():
            while not self._stop.is_set():
                try:
                    self.check()
                except Exception:                        # the thread must outlive a bug: the PC would sleep in session
                    log.exception("keep-awake check failed")
                self._stop.wait(self.every)
            if self.on:
                self.setter(False)
        t = threading.Thread(target=loop, daemon=True, name="keep-awake")
        t.start()
        return t

    def stop(self) -> None:
        self._stop.set()


CURRENT: Optional[KeepAwake] = None


def start() -> KeepAwake:
    global CURRENT
    CURRENT = KeepAwake()
    CURRENT.start()
    return CURRENT


def status() -> Optional[dict]:
    return CURRENT.status() if CURRENT else None
