"""The Tradier record's copy in the PRIVATE repo (fix 1, notes/prompts/fix-1245.md): branch track-record-tradier of
WSEVwevx/gex-pro-data, written through GitHub's contents API (`gh api`, through tradier_archive.Gh, which refuses any
other repo). The record is Tradier-derived, so it never goes to the public repo.

Why a branch: the record then survives this PC, and its git history lets tools/stress/lookahead_audit.py check that no
graded file changed after grading (S2), as it does for the public record.

What may change once copied: a session file only from "pending" to "graded" or "no_prices" with the same plan, and
history.csv (a table derived from the session files). Pastes, 1-minute records and finished session files are
written once; a later local change to one is refused, kept as is on GitHub, and shown on Data health. A run every
10 minutes in the app; failures are kept and retried, never dropped.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from gexsys import atomic

from .tradier_archive import Gh, REPO

log = logging.getLogger(__name__)

BRANCH = "track-record-tradier"
EVERY_S = 10 * 60
KINDS = ("sessions/", "pastes/", "minutes/")
README = ("# The Tradier track record (private)\n\nWritten by this PC's GEX PRO app (gexpro/record_backup.py): plans "
          "frozen before 9:30 AM ET from Tradier chains, graded after the close. Never rewrite a graded file.\n")


def blob_sha(b: bytes) -> str:
    """Git's blob id of these bytes (the contents API reports it as `sha`)."""
    return hashlib.sha1(b"blob %d\0" % len(b) + b).hexdigest()


def _plan_key(b: bytes) -> tuple[Optional[str], Optional[str]]:
    try:
        s = json.loads(b)
    except ValueError:
        return None, None
    return s.get("status"), hashlib.sha256(json.dumps(s.get("plan"), sort_keys=True).encode()).hexdigest()


def may_replace(path: str, old: bytes, new: bytes) -> bool:
    if path == "history.csv":
        return True
    if path.startswith("sessions/"):
        (s0, p0), (s1, p1) = _plan_key(old), _plan_key(new)
        return s0 == "pending" and s1 in ("pending", "graded", "no_prices") and p0 == p1
    return False


def record_file(rel: str) -> bool:
    return rel == "history.csv" or rel.startswith(KINDS)


class RecordBackup:
    """Also the levels ledger's copy (gexpro/ledger.py): another branch, its own files, nothing ever replaced."""
    name = "record_backup"

    def __init__(self, folder: Path, gh: Optional[Gh] = None, clock: Callable[[], float] = time.time,
                 state_path: Optional[Path] = None, branch: str = BRANCH, readme: str = README,
                 select: Callable[[str], bool] = record_file,
                 replace: Optional[Callable[[str, bytes, bytes], bool]] = None,
                 label: str = "Tradier record", first: str = "The Tradier track record's copy"):
        self.folder = Path(folder)
        self.gh = gh or Gh()
        self.clock = clock
        self.branch_name, self.readme, self.select, self.label, self.first = branch, readme, select, label, first
        self.replace = replace or may_replace
        self.state_path = state_path or self.folder.parent / "record_backup.json"
        self.state = self._load()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.started = False

    def _load(self) -> dict:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"pushed": {}, "refused": {}, "branch": False, "last_ok": None, "error": None}

    def _save(self) -> None:
        atomic.write_text(self.state_path, json.dumps(self.state, indent=1, sort_keys=True))

    def _api(self, method: str, path: str, body: Optional[dict] = None) -> dict:
        args = ["api", "-X", method, f"repos/{REPO}/{path}"]
        if body is None:
            return json.loads(self.gh.run(args) or "{}")
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "body.json"
            f.write_text(json.dumps(body), encoding="utf-8")
            return json.loads(self.gh.run(args + ["--input", str(f)]) or "{}")

    def _ensure_branch(self) -> None:
        if self.state.get("branch"):
            return
        try:
            self._api("GET", f"git/ref/heads/{self.branch_name}")
        except RuntimeError as e:
            if "404" not in str(e) and "not found" not in str(e).lower():
                raise
            tree = self._api("POST", "git/trees", {"tree": [{"path": "README.md", "mode": "100644", "type": "blob",
                                                              "content": self.readme}]})
            commit = self._api("POST", "git/commits", {"message": self.first, "tree": tree["sha"], "parents": []})
            self._api("POST", "git/refs", {"ref": f"refs/heads/{self.branch_name}", "sha": commit["sha"]})
        self.state["branch"] = True

    def _remote(self, path: str) -> Optional[tuple[str, bytes]]:
        try:
            r = self._api("GET", f"contents/{path}?ref={self.branch_name}")
        except RuntimeError as e:
            if "404" in str(e) or "not found" in str(e).lower():
                return None
            raise
        return r["sha"], base64.b64decode(r.get("content") or "")

    def files(self) -> list[tuple[str, bytes]]:
        out = []
        for f in sorted(self.folder.rglob("*")) if self.folder.is_dir() else []:
            rel = f.relative_to(self.folder).as_posix()
            if f.is_file() and self.select(rel):
                out.append((rel, f.read_bytes()))
        return out

    def run_once(self) -> dict:
        """Copy every new or allowed-changed file. Returns {"pushed": n, "refused": n}."""
        got = {"pushed": 0, "refused": 0}
        with self._lock:
            try:
                self._ensure_branch()
                for path, b in self.files():
                    sha = blob_sha(b)
                    prev = self.state["pushed"].get(path)
                    if prev and prev["blob"] == sha:
                        continue
                    if path in self.state["refused"] and self.state["refused"][path] == sha:
                        continue
                    remote = self._remote(path) if not prev else (prev["blob"], None)
                    if remote and remote[0] == sha:                 # already there (a lost state file): note it
                        self.state["pushed"][path] = {"blob": sha}
                        continue
                    if remote:
                        old = remote[1] if remote[1] is not None else self._remote(path)[1]
                        if not self.replace(path, old, b):
                            self.state["refused"][path] = sha
                            log.warning("record copy: %s changed after it was final; the copy keeps the old file", path)
                            got["refused"] += 1
                            continue
                    body = {"message": f"{self.label}: {path}", "branch": self.branch_name,
                            "content": base64.b64encode(b).decode(), **({"sha": remote[0]} if remote else {})}
                    r = self._api("PUT", f"contents/{path}", body)
                    self.state["pushed"][path] = {"blob": (r.get("content") or {}).get("sha") or sha}
                    got["pushed"] += 1
                self.state.update(last_ok=datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(), error=None)
            except (RuntimeError, OSError, ValueError, KeyError) as e:
                self.state["error"] = f"{type(e).__name__}: {str(e)[:200]}"
            self._save()
        return got

    def status(self) -> dict:
        st = self.state
        return {"branch": self.branch_name, "repo": REPO, "pushed": len(st.get("pushed") or {}), "refused": sorted(st.get("refused") or {}),
                "last_ok": st.get("last_ok"), "error": st.get("error")}

    # ------------------------------------------------------------------ app component
    def routes(self) -> dict:
        return {}

    def busy(self) -> bool:
        return False

    def start(self) -> None:
        self.started = True

        def loop():
            while not self._stop.wait(EVERY_S if self.state.get("last_ok") else 60):
                try:
                    self.run_once()
                except Exception:              # noqa: BLE001 - the loop must outlive any error
                    log.exception("record copy")
        threading.Thread(target=loop, daemon=True, name="record-backup").start()

    def stop(self) -> None:
        self._stop.set()

    def build_static(self, data, state) -> dict:
        return {}

    def sources(self) -> list:
        return []                             # shown on the Tradier record's own row
