"""The Tradier archive by hand (gexpro/tradier_archive.py; the app runs the same thing each night).

  python tools/tradier_archive.py status              days verified, waiting, disk free (V21)
  python tools/tradier_archive.py run                 pack, upload, verify every complete day now (any hour)
  python tools/tradier_archive.py restore NDX 20261207 DEST
                                                      download a day's verbatim tar(s), check the SHA-256, unpack

The app's real data folder: Claude-run processes see a redirected %LOCALAPPDATA% (MSIX), so pass
--base \\\\localhost\\C$\\Users\\<you>\\AppData\\Local\\gexsys when run from there.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gexpro.tradier_archive import TradierArchive  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", help="the folder holding tradier_raw/ (default %%LOCALAPPDATA%%/gexsys)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("run")
    r = sub.add_parser("restore")
    r.add_argument("sym")
    r.add_argument("day")
    r.add_argument("dest")
    a = ap.parse_args(argv)
    arc = TradierArchive(base=Path(a.base) if a.base else None)
    if a.cmd == "status":
        arc.started = True                 # show the row even though the app's thread isn't running here
        print(json.dumps(arc.sources(), indent=1))
        return 0
    if a.cmd == "run":
        st = arc.run_once()
        print(json.dumps({k: st.get(k) for k in ("last_ok", "error", "free_gb")}, indent=1))
        return 1 if st.get("error") else 0
    files = arc.restore(a.sym.upper(), a.day, Path(a.dest))
    print(f"{len(files)} files restored to {a.dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
