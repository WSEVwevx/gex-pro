"""Whole-or-nothing file writes, safe when two threads or processes write at once (defect 20, notes 1 Dec 2026).

Every writer gets its own temporary file (process id and thread id in the name), then replaces the target. A fixed
"name.tmp" is shared by two writers of the same file, and also by "x.json" and "x.txt" when the suffix is replaced: on
1 Dec the NQ and ES builds collided on the LSE call counter's ".tmp" and Windows failed the whole ES chain. Windows
also refuses a replace for a moment while another reader (antivirus, OneDrive, a second thread) holds the target, so
the replace is retried briefly. Errors are raised as OSError, as before, for each caller to handle as it already did.
"""
from __future__ import annotations

import contextlib
import gzip
import os
import threading
import time
from pathlib import Path


def _tmp(path: Path) -> Path:
    return path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")


def _replace(tmp: Path, path: Path, tries: int = 5) -> None:
    for i in range(tries):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == tries - 1:
                with contextlib.suppress(OSError):
                    tmp.unlink()
                raise
            time.sleep(0.05 * (i + 1))


def write_bytes(path: Path, data: bytes, durable: bool = False) -> None:
    """durable: flush to the disk before the replace, so a power loss can't leave a cut-off file under the final name
    (this PC has logged unexpected shutdowns; the Tradier archive must never hold a truncated response)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp(path)
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            if durable:
                f.flush()
                os.fsync(f.fileno())
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    _replace(tmp, path)


def write_text(path: Path, text: str) -> None:
    write_bytes(path, text.encode("utf-8"))


def write_new(path: Path, text: str) -> bool:
    """Whole or not at all, and only if path does not exist yet, even when another writer makes it at the same moment
    (a hard link fails on an existing name; the Tradier record's freeze and the cloud pull's graded file, 18 Dec 2026).
    False when it already existed. Where links are not supported, an exists() check and a replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp(path)
    tmp.write_text(text, encoding="utf-8")
    try:
        os.link(tmp, path)
        return True
    except FileExistsError:
        return False
    except OSError:
        if path.exists():
            return False
        _replace(tmp, path)
        return True
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def write_gzip_text(path: Path, text: str) -> None:
    """A .gz file that is either whole or absent: a reader never meets a cut-off archive."""
    write_bytes(path, gzip.compress(text.encode("utf-8")))
