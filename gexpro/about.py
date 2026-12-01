"""About GEX PRO (1.0 R1 to R3): the version, where its data lives on this PC, the logs, and the backup.

  python -m gexpro backup [--out DIR]     zips the snapshots, both track records and the studies to a dated file
  python -m gexpro restore FILE.zip       puts them back; a file that already exists is never overwritten (graded
                                          track-record files stay as they are), so a restore only fills gaps

Everything lives in one folder, %LOCALAPPDATA%\\gexsys (data_dir()). The local log rotates at 10 MB x 5.
The About card on Data health shows the version and its commit, whether this folder is behind GitHub's main (the app
never updates itself: `git pull`, then start it again), the data folder with a button to open it, and the line
"Not investment advice. Levels are estimates." The hosted site gets the version and commit only."""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import subprocess
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from gexsys.logfmt import UtcFormatter

from . import __version__

ROOT = Path(__file__).resolve().parents[1]
BACKED_UP = ("snapshots", "trackrecord", "trackrecord-smile", "studies", "studies.json")
LOG_BYTES, LOG_KEEP = 10 * 1024 * 1024, 5
DISCLAIMER = "Not investment advice. Levels are estimates."


def data_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "gexsys"


def label(version: str = __version__) -> str:
    """1.0.0rc1 -> "1.0 rc1", 1.0.0 -> "1.0", 1.2.3 -> "1.2.3": what the window title shows."""
    core, _, pre = version.partition("rc")
    nums = core.rstrip(".").split(".")
    short = ".".join(nums[:2]) if nums[2:] == ["0"] else ".".join(nums)
    return f"{short} rc{pre}" if pre else short


def setup_logs(folder: Optional[Path] = None, level: int = logging.WARNING) -> Path:
    """The local app's log: <data>/logs/gexpro.log, 10 MB x 5, the same JSON lines as the console."""
    folder = folder or data_dir() / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "gexpro.log"
    h = logging.handlers.RotatingFileHandler(path, maxBytes=LOG_BYTES, backupCount=LOG_KEEP, encoding="utf-8")
    h.setLevel(level)
    h.setFormatter(UtcFormatter())                 # UTC with its zone (the PC may not run on ET)
    logging.getLogger().addHandler(h)
    return path


def backup(out: Optional[Path] = None, src: Optional[Path] = None, now: Optional[datetime] = None) -> Path:
    src = src or data_dir()
    out = out or src / "backups"
    out.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M%SZ")
    path = out / f"gexpro-backup-{stamp}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name in BACKED_UP:
            p = src / name
            if p.is_file():
                z.write(p, name)
            elif p.is_dir():
                for f in sorted(p.rglob("*")):
                    if f.is_file():
                        z.write(f, f.relative_to(src).as_posix())
    return path


def restore(zip_path: Path, dest: Optional[Path] = None) -> dict:
    """{"restored": n, "kept": n}: only names under BACKED_UP, never outside dest, never over an existing file."""
    dest = (dest or data_dir()).resolve()
    done = {"restored": 0, "kept": 0}
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            name = info.filename
            target = (dest / name).resolve()
            if name.split("/")[0] not in BACKED_UP or dest not in target.parents:
                raise ValueError(f"not a GEX PRO backup entry: {name}")
            if target.exists():
                done["kept"] += 1
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(info))
            done["restored"] += 1
    return done


def git(*a: str) -> str:
    r = subprocess.run(["git", *a], cwd=ROOT, capture_output=True, timeout=60)
    return r.stdout.decode("utf-8", "replace").strip() if r.returncode == 0 else ""


class AboutComponent:
    name = "about"
    FETCH_EVERY = 3600.0

    def __init__(self, git_fn=git, opener=None):
        self.git, self.opener = git_fn, opener or (lambda p: os.startfile(p))      # noqa: S606 (Windows only)
        self._fetched = 0.0
        self._lock = threading.Lock()
        self.commit = self.git("rev-parse", "--short", "HEAD") or None

    def behind(self) -> Optional[int]:
        """Commits on GitHub's main that this folder does not have (None when unknown). Fetches at most hourly."""
        if time.monotonic() - self._fetched > self.FETCH_EVERY and self._lock.acquire(blocking=False):
            def fetch():
                try:
                    self.git("fetch", "-q", "origin", "main")
                finally:
                    self._fetched = time.monotonic()
                    self._lock.release()
            threading.Thread(target=fetch, daemon=True, name="about-fetch").start()
        n = self.git("rev-list", "--count", "HEAD..origin/main")
        return int(n) if n.isdigit() else None

    def payload(self, local: bool) -> dict:
        out = {"version": __version__, "label": label(), "commit": self.commit, "disclaimer": DISCLAIMER}
        if local:
            from . import awake
            out.update(data_dir=str(data_dir()), behind=self.behind(), backed_up=list(BACKED_UP),
                       logs=str(data_dir() / "logs"), awake=awake.status())
        return out

    def routes(self) -> dict:
        return {"/api/about": lambda q: (200, self.payload(local=True))}

    def actions(self) -> dict:
        def open_folder(q):
            data_dir().mkdir(parents=True, exist_ok=True)
            self.opener(str(data_dir()))
            return 200, {"opened": True}
        return {"/api/about/open-folder": open_folder}

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def build_static(self, data: Path, state: Path) -> dict:
        data.mkdir(parents=True, exist_ok=True)
        (data / "about.json").write_text(json.dumps(self.payload(local=False)), encoding="utf-8")
        return {}

    def sources(self) -> list:
        return []
