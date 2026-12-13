"""Saved Tradier responses served back to the real provider (no network, no key): the loader tools/forward_replay.py
and gexpro/flow_study.py share. A pass starts at each saved index quote (/markets/quotes); each call of that pass is
answered with the first saved response for the same path and parameters at or after the pass start (before the next
pass), else the newest before."""
from __future__ import annotations

import urllib.parse
from bisect import bisect_left
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import tradier, tradier_raw


def key(path: str, params: dict) -> str:
    return path + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params))


def load(folder: Path, until: Optional[str] = None) -> tuple[dict, list]:
    """{call key: [(time, body bytes), ...] sorted}, and the pass start times (the index quotes). until: "HHMMSS" ET,
    files saved later are skipped (their names start with the ET time they were fetched)."""
    calls, starts = {}, []
    for f in sorted(folder.glob("*.gz")):
        if until and f.name[:6] > until:
            break
        try:
            head, body = tradier_raw.read(f)
            if body is None and head.get("same_as"):
                body = tradier_raw.read(folder / head["same_as"])[1]
        except Exception:                # noqa: BLE001 - unreadable: skipped (the archive flags it)
            continue
        if body is None or head.get("status") != 200:
            continue
        t = datetime.fromisoformat(head["fetched_at"])
        calls.setdefault(key(head["path"], head["params"]), []).append((t, body))
        if head["path"] == "/markets/quotes":
            starts.append((t, head["params"].get("symbols", "")))
    for v in calls.values():
        v.sort(key=lambda x: x[0])
    return calls, starts


class Opener:
    def __init__(self, calls: dict, start: datetime, end: datetime):
        self.calls, self.start, self.end = calls, start, end

    def __call__(self, req, timeout=None):
        u = urllib.parse.urlsplit(req.full_url)
        params = dict(urllib.parse.parse_qsl(u.query))
        hist = self.calls.get(key(u.path.replace("/v1", "", 1), params), [])
        times = [t for t, _ in hist]
        i = bisect_left(times, self.start)
        if i < len(hist) and hist[i][0] < self.end:
            body = hist[i][1]
        elif i > 0:
            body = hist[i - 1][1]
        else:
            raise tradier.ProviderError(f"replay: no saved response for {u.path} {params}")
        return _Resp(body)


class _Resp:
    def __init__(self, body):
        self._b, self.status, self.headers = body, 200, {}

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False
