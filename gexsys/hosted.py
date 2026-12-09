"""The hosted copy's public data files, read by the local app for what only the hosted build makes or keeps.

The owner wants the local app to have everything the hosted site has (2026-11-28). Some of it is made only by the
hosted build, which runs on GitHub every few minutes whether this PC is on or not:
  - data/archive.json            the history archive's index (the archive step runs only on GitHub)
  - data/bias-history-{M}.json   the Bias replay of the last session, when this PC saw less of it
  - data/heatmap-{M}-{tf}.json   (read by gexsys/heatmap.py for the times this PC was off)
These files are public and never hold LSE data. Each is cached TTL_S; a failed refresh keeps the last good copy, and
the failure shows on Data health (one row, `health_row`). Never used by the hosted build itself.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Callable, Optional

log = logging.getLogger("gexsys.hosted")
ROOT = "https://wsevwevx.github.io/gex-pro/data/"
TTL_S = 600


def host_off(url: str) -> Optional[str]:
    """GEX_OFF_HOSTS, the same contract as feeds/hostswitch.py (packages never import each other; a test checks the two
    agree): the reason this computer may not ask url's host, or None. The site-off test sets wsevwevx.github.io."""
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    raw = os.environ.get("GEX_OFF_HOSTS")
    if raw is None:                    # unset: api.nasdaq.com and cboe.com are off except on GitHub's servers (as hostswitch)
        raw = "" if os.environ.get("GITHUB_ACTIONS") == "true" else "api.nasdaq.com,cboe.com"
    off = {h.strip().lower() for h in raw.split(",") if h.strip()}
    hit = bool(host) and any(host == h or host.endswith("." + h) for h in off)     # subdomains too (cdn.cboe.com)
    return f"{host} is switched off on this computer (GEX_OFF_HOSTS)" if hit else None


def offline_in_tests() -> None:
    """Tests never touch the network: under unittest the hosted copy reads as unavailable (a test injects `get`)."""
    if "unittest" in sys.modules:
        raise OSError("tests never touch the network")


def _get(url: str) -> bytes:
    offline_in_tests()
    why = host_off(url)
    if why:
        raise OSError(why)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (GEX PRO)"})
    with urllib.request.urlopen(req, timeout=8) as r:          # a page request waits on this
        return r.read()


class HostedCopy:
    def __init__(self, get: Callable[[str], bytes] = _get, clock: Callable[[], float] = time.time):
        self.get, self.clock = get, clock
        self._lock = threading.Lock()
        self._files: dict = {}             # name -> (fetched at, parsed JSON or None)
        self.status: dict = {"ok": None, "error": None, "files": {}}

    def json(self, name: str) -> Optional[dict]:
        """The hosted data/<name> as a dict, or None when it was never readable."""
        with self._lock:
            got = self._files.get(name)
        if got and self.clock() - got[0] < TTL_S:
            return got[1]
        try:
            d = json.loads(self.get(ROOT + name))
            if not isinstance(d, dict):
                raise ValueError("not a JSON object")
            err = None
        except Exception as e:
            log.info("hosted copy %s: %s", name, e)
            d, err = (got[1] if got else None), f"{name}: {type(e).__name__}: {e}"[:200]
        with self._lock:
            self._files[name] = (self.clock(), d)
            self.status["files"][name] = err
            if err:
                self.status["error"] = err
            else:
                self.status["ok"] = datetime.fromtimestamp(self.clock(), timezone.utc).isoformat()
                if not any(self.status["files"].values()):
                    self.status["error"] = None
        return d

    def health_row(self) -> dict:
        s = self.status
        return {"name": "Hosted copy (archive, Bias history)", "provider": "GEX PRO hosted site", "pages": ["Backtesting", "Bias"],
                "last_ok": s["ok"], "error": s["error"], "fresh_h": 24,
                "note": None if s["files"] else "checked the first time a page needs it"}


def fuller_bias(local: dict, hosted: Optional[dict]) -> dict:
    """The local Bias replay, or the hosted one for the same session when the hosted build saw more of it (this PC
    was off or started late). The page says which (`via`)."""
    try:
        same = hosted and hosted.get("market") == local.get("market") and hosted["session"]["open"] == local["session"]["open"]
    except (KeyError, TypeError):
        same = False
    if same and len(hosted.get("seen") or []) > len(local.get("seen") or []):
        return dict(hosted, via="hosted build")
    return local


SHARED = HostedCopy()
