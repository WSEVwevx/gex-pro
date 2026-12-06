"""Every Tradier response kept byte for byte, for good (the owner, 6 Dec 2026: "make sure this data never gets deleted";
notes/prompts/tradier.md "Keep every byte", layer 1, check V17).

One gzip file per response in %LOCALAPPDATA%/gexsys/tradier_raw/<UNDERLYING>/<ET date>/<HHMMSS_ffffff>_<n>.gz:
  line 1   a JSON header: fetched_at (UTC), path, params (never the key), HTTP status, the server's Date header,
           the X-Ratelimit-* headers, the body's SHA-256 and length; "same_as" when the body is identical to the
           previous response for the same path and parameters (then no body follows: quiet night passes cost little)
  line 2-  the body exactly as Tradier sent it (failed responses too)
Written durably (fsync before the rename), so a power loss never leaves a cut-off file under its final name.
This module never deletes anything. Local only: the folder is outside the repo and never in git.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .. import atomic, marketcal

log = logging.getLogger(__name__)


def _key(path: str, params: dict) -> str:
    return path + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params))


class RawStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._lock = threading.Lock()
        self._last: dict[str, tuple[str, str]] = {}     # call -> (sha256, file name) of its last saved body
        self._n = 0
        self.saved = 0
        self.failed = 0
        self.bytes = 0
        self.last_error: Optional[str] = None

    def save(self, underlying: str, path: str, params: dict, status: int, headers: dict, body: bytes,
             now: Optional[datetime] = None) -> Optional[Path]:
        """Keep one response. Never raises: a failed save is counted (V17) and the calculation goes on."""
        now = now or datetime.now(timezone.utc)
        try:
            sha = hashlib.sha256(body).hexdigest()
            call = _key(path, params)
            with self._lock:
                self._n += 1
                n = self._n
                prev = self._last.get(call)
            folder = self.root / (underlying or "OTHER").upper() / f"{now.astimezone(marketcal.NY):%Y%m%d}"
            name = f"{now.astimezone(marketcal.NY):%H%M%S_%f}_{n}.gz"
            same = prev is not None and prev[0] == sha and (folder / prev[1]).exists()
            head = {"fetched_at": now.isoformat(), "path": path, "params": params, "status": status,
                    "date": headers.get("Date"),
                    "ratelimit": {k: v for k, v in headers.items() if k.lower().startswith("x-ratelimit")},
                    "sha256": sha, "length": len(body)}
            if same:
                head["same_as"] = prev[1]
            data = gzip.compress(json.dumps(head, separators=(",", ":")).encode("utf-8") + b"\n" + (b"" if same else body))
            atomic.write_bytes(folder / name, data, durable=True)
            with self._lock:
                if not same:
                    self._last[call] = (sha, name)
                self.saved += 1
                self.bytes += len(data)
            return folder / name
        except Exception as e:       # noqa: BLE001 - never break a fetch over the archive; V17 shows the miss
            with self._lock:
                self.failed += 1
                self.last_error = f"{type(e).__name__}: {e}"
            log.warning("tradier raw: response not saved (%s)", e)
            return None


def read(path: Path) -> tuple[dict, Optional[bytes]]:
    """(header, body) of a saved response; body None when it is a "same_as" reference (read that file instead)."""
    raw = gzip.decompress(Path(path).read_bytes())
    head, _, body = raw.partition(b"\n")
    h = json.loads(head)
    if h.get("same_as"):
        return h, None
    if hashlib.sha256(body).hexdigest() != h["sha256"]:
        raise ValueError(f"{path}: body does not match its SHA-256")
    return h, body
