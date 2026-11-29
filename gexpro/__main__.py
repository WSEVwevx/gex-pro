"""GEX PRO command line.

  python -m gexpro serve --auto                       local website + background work (START.bat)
  python -m gexpro serve --config a.json --config b.json [--port 8765]
  python -m gexpro build-site [--out _site] [--state .state]   hosted copy (GitHub workflow)
  python -m gexpro archive [--state .state]                    add due days to the archive branch (GitHub workflow)
  python -m gexpro rawsave                                     save the raw morning inputs to the raw branch (GitHub workflow)

GEX-only tools (demo, snapshot, audit, replay, sensitivity) stay in `python -m gexsys`.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from gexsys import config as cfgmod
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
    a = ap.parse_args(argv)
    logging.basicConfig(level=getattr(logging, a.log_level.upper(), logging.INFO),
                        format='{"t":"%(asctime)s","lvl":"%(levelname)s","log":"%(name)s","msg":"%(message)s"}')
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
    if a.cmd == "rawsave":
        from . import rawsave
        res = rawsave.run()
        print(json.dumps(res))
        return 1 if res["session"] and not res["saved"] else 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
