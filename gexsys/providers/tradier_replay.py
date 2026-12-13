"""Saved Tradier responses served back to the real provider (no network, no key): the loader tools/forward_replay.py
and gexpro/flow_study.py share. A pass starts at each saved index quote (/markets/quotes); each call of that pass is
answered with the first saved response for the same path and parameters at or after the pass start (before the next
pass), else the newest before, with that response's own Date header: the provider times quotes and drops a chain that
arrived after its expiry by it (13 Dec 2026: without it a replay of the 7 Dec 3:59:57 PM ET NQ pass priced QQQ's 0DTE
chain answered at 4:00:19 PM, which the live app had left out)."""
from __future__ import annotations

import io
import urllib.error
import urllib.parse
from bisect import bisect_left
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import tradier, tradier_raw


def key(path: str, params: dict) -> str:
    return path + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params))


def load(folder: Path, until: Optional[str] = None) -> tuple[dict, list]:
    """{call key: [(time, body bytes, Date header or None, HTTP status), ...] sorted}, and the pass start times (the
    index quotes answered 200). until: "HHMMSS" ET, files saved later are skipped (their names start with the ET time
    they were fetched). Failed answers (a 504 from Tradier's gateway on 7 Dec 2026) are kept: Opener(faithful=True)
    serves them as the HTTP errors they were."""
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
        if body is None:
            continue
        t = datetime.fromisoformat(head["fetched_at"])
        calls.setdefault(key(head["path"], head["params"]), []).append((t, body, head.get("date"), head.get("status")))
        if head["path"] == "/markets/quotes" and head.get("status") == 200:
            starts.append((t, head["params"].get("symbols", "")))
    for v in calls.values():
        v.sort(key=lambda x: x[0])
    return calls, starts


class Opener:
    """Serves a pass's saved answers. Default: each call gets the first good answer saved in [start, end), else the
    newest good one before (failed answers are passed over). faithful=True (tools/replay_recount.py): the answers saved
    in the window in the order they came, a failed one raised as the HTTP error it was, so the replay meets what the
    live app met; with none in the window, the newest good one before, as the app's far tier does."""
    def __init__(self, calls: dict, start: datetime, end: datetime, faithful: bool = False):
        self.calls, self.start, self.end, self.faithful, self.seen = calls, start, end, faithful, {}

    def __call__(self, req, timeout=None):
        u = urllib.parse.urlsplit(req.full_url)
        params = dict(urllib.parse.parse_qsl(u.query))
        k = key(u.path.replace("/v1", "", 1), params)
        hist = self.calls.get(k, [])
        good = [x for x in hist if len(x) < 4 or x[3] in (None, 200)]
        window = [x for x in (hist if self.faithful else good) if self.start <= x[0] < self.end]
        if window:
            n = self.seen[k] = self.seen.get(k, -1) + 1
            hit = window[min(n, len(window) - 1)] if self.faithful else window[0]
        else:
            before = good[:bisect_left([x[0] for x in good], self.start)]
            if not before:
                raise tradier.ProviderError(f"replay: no saved response for {u.path} {params}")
            hit = before[-1]
        headers = {"Date": hit[2]} if len(hit) > 2 and hit[2] else {}
        if len(hit) > 3 and hit[3] not in (None, 200):
            raise urllib.error.HTTPError(req.full_url, hit[3], "replayed answer", headers, io.BytesIO(hit[1]))
        return _Resp(hit[1], headers)


class _Resp:
    def __init__(self, body, headers=None):
        self._b, self.status, self.headers = body, 200, headers or {}

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False
