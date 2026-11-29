"""The math check on the Data health page (local only): re-derives today's numbers with code that shares nothing with
the engine, on request.

  tools/verify_math.py                the OCC + VIX-family levels, from the raw OCC and Yahoo answers
  tools/verify_smile.py synthetic     the smile path, with LSE rows drawn from a known smile (no LSE call)

Each runs in its own process, one after the other, with the same environment as the app. Both fetch OCC and Yahoo once
(never Cboe or Nasdaq: GEX_OFF_HOSTS). The result is their exit code (= the number of differences) and their last
lines; nothing is kept after the app stops.

Starting a run needs the header X-GEX-Action: 1. A page on another site cannot send it without a CORS preflight, which
this server never answers, so only GEX PRO's own page can start one."""
from __future__ import annotations

import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
CHECKS = (("Levels (OCC + VIX curve)", ["tools/verify_math.py"]),
          ("Smile path (synthetic LSE rows)", ["tools/verify_smile.py", "synthetic"]))
TIMEOUT = 600.0
TAIL = 40                                      # output lines kept per check


def summary_line(out: str) -> str:
    for line in reversed(out.strip().splitlines()):
        s = line.strip()
        if s.startswith("ALL MATCH") or s.endswith("DIFFERENCES") or s.endswith("DIFFERENCE"):
            return s
    return ""


class MathCheckComponent:
    name = "mathcheck"

    def __init__(self, run: Optional[Callable] = None, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self._run = run or self._subprocess
        self.clock = clock
        self._lock = threading.Lock()
        self.state: dict = {"running": False, "started": None, "finished": None, "seconds": None, "checks": []}

    @staticmethod
    def _subprocess(args: list[str]) -> tuple[int, str]:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            r = subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, timeout=TIMEOUT,
                               creationflags=flags)
        except subprocess.TimeoutExpired:
            return -1, f"stopped after {TIMEOUT:.0f} s"
        return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")

    def run_all(self) -> None:
        t0 = time.monotonic()
        checks = []
        for label, args in CHECKS:
            try:
                code, out = self._run(args)
            except Exception as e:                       # a check that cannot start is a result, not a crash
                code, out = -1, f"{type(e).__name__}: {e}"
            line = summary_line(out)
            verdict = ("all match" if code == 0 and line.startswith("ALL MATCH")
                       else f"{code} differences" if code > 0 else "did not finish")
            checks.append({"name": label, "command": "python " + " ".join(args), "exit": code, "verdict": verdict,
                           "summary": line, "tail": out.strip().splitlines()[-TAIL:]})
        self.state.update(finished=self.clock().isoformat(), checks=checks, seconds=round(time.monotonic() - t0, 1))

    def start_run(self) -> bool:
        """False when a run is already going."""
        if not self._lock.acquire(blocking=False):
            return False
        self.state.update(running=True, started=self.clock().isoformat())
        threading.Thread(target=self._guarded, daemon=True, name="mathcheck").start()
        return True

    def _guarded(self) -> None:
        try:
            self.run_all()
        finally:                                      # the one place a run ends: never a later run's lock
            self.state["running"] = False
            self._lock.release()

    # ---------------------------------------------------------------- component contract
    def routes(self) -> dict:
        return {"/api/mathcheck": lambda q: (200, self.state)}

    def actions(self) -> dict:
        """Routes that change something: the server asks for the X-GEX-Action header (module docstring)."""
        return {"/api/mathcheck/run": lambda q: (202 if self.start_run() else 409, self.state)}

    def busy(self) -> bool:
        return False                                 # reads only: the window's idle stop need not wait

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def build_static(self, data, state) -> dict:
        return {}                                    # local only: the hosted site never runs it

    def sources(self) -> list:
        return []
