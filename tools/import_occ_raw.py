"""Copy OCC open-interest files from the `raw` branch into the local cache, for the level bands' OI draws.

The app keeps each day's OCC files under %LOCALAPPDATA%/gexsys/occ_cache/raw/<yyyymmdd>/ only since 9 Dec 2026; the
`raw` branch (days/<yyyy-mm-dd>/<hhmmss>Z/occ_<ROOT>.txt) has earlier days. For each day and index root, the day's
last capture is written as occ_<ROOT>-raw.txt.gz, only where that day has no file for the root yet: nothing is ever
overwritten (CLAUDE.md: archive files are never rewritten).

    python tools/import_occ_raw.py [--root <gexsys data folder>] [--dry-run]
"""
from __future__ import annotations

import argparse
import gzip
import os
import subprocess
from pathlib import Path

ROOTS = ("NDX", "SPX")


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True, encoding="utf-8").stdout


def plan(listing: list[str]) -> dict:
    """{(yyyymmdd, root): path on the branch} from `git ls-tree -r --name-only origin/raw days/`: each day's last capture."""
    best: dict = {}
    for p in listing:
        parts = p.split("/")
        if len(parts) != 4 or parts[0] != "days" or not parts[3].startswith("occ_") or not parts[3].endswith(".txt"):
            continue
        root = parts[3][4:-4]
        if root not in ROOTS:
            continue
        key = (parts[1].replace("-", ""), root)
        if key not in best or parts[2] > best[key].split("/")[2]:
            best[key] = p
    return best


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=str(Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "gexsys"))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    git("fetch", "-q", "origin", "raw")
    todo = plan(git("ls-tree", "-r", "--name-only", "origin/raw", "days/").splitlines())
    raw = Path(a.root) / "occ_cache" / "raw"
    added = 0
    for (day, root), path in sorted(todo.items()):
        d = raw / day
        if any(d.glob(f"occ_{root}-*.txt.gz")):
            continue
        print(f"{day} {root} <- {path}")
        if not a.dry_run:
            d.mkdir(parents=True, exist_ok=True)
            (d / f"occ_{root}-raw.txt.gz").write_bytes(gzip.compress(git("show", f"origin/raw:{path}").encode("utf-8")))
        added += 1
    print(f"{added} file(s) {'to add' if a.dry_run else 'added'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
