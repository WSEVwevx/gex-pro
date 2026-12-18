"""GEX PRO command line.

  python -m gexpro serve --auto                       local website + background work (START.bat)
  python -m gexpro serve --config a.json --config b.json [--port 8765]
  python -m gexpro build-site [--out _site] [--state .state]   hosted copy (GitHub workflow)
  python -m gexpro archive [--state .state]                    add due days to the archive branch (GitHub workflow)
  python -m gexpro rawsave                                     save the raw morning inputs to the raw branch (GitHub workflow)
  python -m gexpro cloud-next                                  seconds to the next Tradier cloud capture, and its time
  python -m gexpro cloud-capture --out cap --pack out          one Tradier capture (the PRIVATE repo's capture.yml only)

GEX-only tools (demo, snapshot, audit, replay, sensitivity) stay in `python -m gexsys`.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from gexsys import config as cfgmod, logfmt
from gexsys.__main__ import auto_configs

from .components import default_components

FREE_CONFIGS = ["configs/free_nq.json", "configs/free_es.json"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="gexpro")
    ap.add_argument("--log-level", default="INFO")
    ap.add_argument("--env-file", default=".env")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sv = sub.add_parser("serve", help="run the local website and its background work")
    sv.add_argument("--config", action="append", help="GEX market configs (default with --auto: the free ones)")
    sv.add_argument("--auto", action="store_true", help="the free configs for NQ and ES")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8765)
    sv.add_argument("--window", action="store_true", help="stop once no app window has been open for 3 minutes (gexpro/window.py)")
    bs = sub.add_parser("build-site", help="write the website + fresh data as static files (for free hosting)")
    bs.add_argument("--config", action="append", help="default: the free configs")
    bs.add_argument("--out", default="_site")
    bs.add_argument("--state", default=".state", help="folder kept between runs (last good results, history, caches)")
    ar = sub.add_parser("archive", help="add the due trading days to the history archive branch (gexpro/archive.py)")
    ar.add_argument("--state", default=".state")
    sub.add_parser("rawsave", help="save the OCC estimate's raw inputs before the open to the raw branch (gexpro/rawsave.py)")
    bk = sub.add_parser("backup", help="zip the snapshots, track records and studies to a dated file (gexpro/about.py)")
    bk.add_argument("--out", help="folder for the zip (default: the data folder's backups)")
    rs = sub.add_parser("restore", help="put a backup back; never overwrites an existing file")
    rs.add_argument("zip")
    sub.add_parser("cloud-next", help="'<wait seconds> <slot unix seconds or ->': the public capture chain (gexpro/cloud_capture.py)")
    cc = sub.add_parser("cloud-capture", help="one Tradier capture in the private repo's job (gexpro/cloud_capture.py)")
    cc.add_argument("--out", required=True, help="folder for the capture (snapshots, raw responses, report)")
    cc.add_argument("--pack", required=True, help="folder for the tar.gz, its .sha256 and the release tag")
    a = ap.parse_args(argv)
    logfmt.basic(getattr(logging, a.log_level.upper(), logging.INFO))
    cfgmod.load_dotenv(a.env_file)

    if a.cmd == "backup":
        from .about import backup
        print(backup(Path(a.out) if a.out else None))
        return 0
    if a.cmd == "restore":
        from .about import restore
        print(restore(Path(a.zip)))
        return 0
    if a.cmd == "serve":
        from .about import setup_logs
        from .server import serve
        setup_logs()                                    # %LOCALAPPDATA%/gexsys/logs/gexpro.log, 10 MB x 5
        paths = auto_configs() if a.auto else (a.config or [])
        if not paths:
            print("serve needs --config (one or more) or --auto", file=sys.stderr)
            return 2
        serve(default_components([cfgmod.load(p) for p in paths]), a.host, a.port, window=a.window)
        return 0
    if a.cmd == "build-site":
        from .site import build
        res = build(default_components([cfgmod.load(p) for p in a.config or FREE_CONFIGS]), a.out, a.state)
        print(json.dumps(res))
        return 0 if any(calc and calc != "UNAVAILABLE" for _, calc in res.values()) else 1
    if a.cmd == "archive":
        from pathlib import Path

        from . import archive
        idx = archive.run(Path(a.state))
        print(json.dumps({k: idx[k] for k in ("wrote", "missing", "error", "markets")}))
        return 1 if idx["error"] else 0
    if a.cmd == "cloud-next":
        from datetime import datetime, timezone

        from .cloud_capture import trigger_plan
        wait, slot = trigger_plan(datetime.now(timezone.utc))
        print(wait, slot if slot is not None else "-")
        return 0
    if a.cmd == "cloud-capture":
        from datetime import datetime, timezone
        from pathlib import Path                  # (main imports Path locally below too, so it is local here)

        from .cloud_capture import at_grade, capture, grade, pack, write_ledger
        started = datetime.now(timezone.utc)
        if at_grade(started):                     # the grade's slot: no Tradier call, the day's seal and a daily bar
            res = grade(Path(a.out), started)
            Path(a.out).mkdir(parents=True, exist_ok=True)
            (Path(a.out) / "report.json").write_text(json.dumps({"started": started.isoformat(), "grade": res}), encoding="utf-8")
            tag, tgz, _ = pack(Path(a.out), Path(a.pack), started)
            (Path(a.pack) / "tag").write_text(tag, encoding="utf-8")
            print("graded:", ", ".join(res["graded"]) or "none", f"({res['why']})" if res["why"] else "")
            return 0
        rep = capture(Path(a.out), now=started)
        made = [m for m, r in rep["markets"].items() if "asof" in r]
        rep["ledger"] = write_ledger(Path(a.out), datetime.now(timezone.utc), made, started=started)
        print(f"ledger rows: {rep['ledger']['rows']}" + (f" ({rep['ledger']['why']})" if rep["ledger"]["why"] else ""))
        tag, tgz, _ = pack(Path(a.out), Path(a.pack), started)
        (Path(a.pack) / "tag").write_text(tag, encoding="utf-8")
        for m, r in rep["markets"].items():                 # statuses and counts only: never a quote or the key
            print(m, r.get("status") or "FAILED", r.get("asof", ""), f"{r.get('calls', 0)} calls", r.get("error", ""))
        print(f"{tgz.name}: {tgz.stat().st_size:,} bytes, {rep['raw_saved']} responses kept ({rep['raw_failed']} failed)")
        return 0 if any("asof" in r for r in rep["markets"].values()) else 1
    if a.cmd == "rawsave":
        from . import rawsave
        res = rawsave.run()
        print(json.dumps(res))
        return 1 if res["session"] and not res["saved"] else 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
