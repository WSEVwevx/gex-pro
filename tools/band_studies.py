"""The level-band studies (studies/band_width/v1.json, studies/pin_forecast/v1.json): how many sessions each has.

Each study reports 'too few (n)' with no test until it reaches its definition's min_n; the graded statistics are
built and run (with the verifier) once a study has that many sessions. One line per study and chain.

    python tools/band_studies.py [--root <gexsys data folder>]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gexsys.quant.edge import band_sessions, pin_sessions  # noqa: E402  (the Quant tab counts the same way)

HERE = Path(__file__).resolve().parents[1]


def definition(name: str) -> tuple[dict, str]:
    raw = (HERE / "studies" / name / "v1.json").read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()[:12]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=str(Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "gexsys"))
    a = ap.parse_args(argv)
    root = Path(a.root)
    for name, found in (("band_width", band_sessions(root)), ("pin_forecast", pin_sessions(root))):
        d, h = definition(name)
        if not found:
            print(f"{name} v1 ({h}): too few (0) - no sessions yet; minimum {d['statistics']['min_n']}")
        for (m, c), days in sorted(found.items()):
            n = len(days)
            verdict = f"too few ({n})" if n < d["statistics"]["min_n"] else f"{n} sessions: ready to grade"
            print(f"{name} v1 ({h}) {m} {c}: {verdict}; minimum {d['statistics']['min_n']}; through {days[-1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
