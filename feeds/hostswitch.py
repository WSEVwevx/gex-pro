"""One switch per outside host: GEX_OFF_HOSTS="api.nasdaq.com,other.host" keeps this computer off those hosts.

START.bat sets it for the local app; the hosted build (GitHub's servers) leaves it empty. A switched-off source reads
"unavailable: <host> is switched off on this computer" on the website and in Data health, never as a failure to retry.
"""
from __future__ import annotations

import os
import urllib.parse
from typing import Optional


# switched off when GEX_OFF_HOSTS is not set at all, except on GitHub's servers: a tool run by hand on this PC
# without START.bat asked api.nasdaq.com (8 Dec 2026, tools/stress/feed_fuzz.py). Set to "" to switch nothing off.
# cboe.com (with every subdomain): the owner's PC never asks Cboe; the hosted VIX chart fetches it on GitHub only.
DEFAULT_OFF = "api.nasdaq.com,cboe.com"


def matches(host: str, off: set) -> bool:
    """host is switched off: listed itself, or a subdomain of a listed host (cdn.cboe.com under cboe.com)."""
    return bool(host) and any(host == h or host.endswith("." + h) for h in off)


def off_hosts() -> set:
    raw = os.environ.get("GEX_OFF_HOSTS")
    if raw is None:
        raw = "" if os.environ.get("GITHUB_ACTIONS") == "true" else DEFAULT_OFF
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def why_off(url: str) -> Optional[str]:
    """The reason url may not be requested from here, or None."""
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return f"{host} is switched off on this computer (GEX_OFF_HOSTS)" if matches(host, off_hosts()) else None


class HostOff(RuntimeError):
    pass


def check(url: str) -> None:
    why = why_off(url)
    if why:
        raise HostOff(why)


def install() -> bool:
    """Refuse every host in GEX_OFF_HOSTS at name lookup, for the whole process: every fetcher, the stream included,
    without each one checking (2 Dec sandbox, defect 34: only 7 modules called check(), Yahoo and others did not).
    The env var is read at each lookup. Returns False when already installed."""
    import socket
    if getattr(socket.getaddrinfo, "hostswitch", False):
        return False
    real = socket.getaddrinfo

    def guarded(host, *a, **k):
        h = (host.decode() if isinstance(host, bytes) else str(host or "")).lower()
        if matches(h.rstrip("."), off_hosts()):
            raise OSError(f"{h} is switched off on this computer (GEX_OFF_HOSTS)")
        return real(host, *a, **k)
    guarded.hostswitch = True
    socket.getaddrinfo = guarded
    return True
