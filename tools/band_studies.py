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
from datetime import datetime, time, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gexsys import marketcal  # noqa: E402

HERE = Path(__file__).resolve().parents[1]


def definition(name: str) -> tuple[dict, str]:
    raw = (HERE / "studies" / name / "v1.json").read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()[:12]


def band_sessions(root: Path) -> dict:
    """{(market, chain): [ET days with a bands pass whose calculation is before 09:30 ET]}."""
    out: dict = {}
    for folder in sorted((root / "bands").glob("*-*")) if (root / "bands").is_dir() else []:
        if not folder.is_dir():
            continue
        market, chain = folder.name.split("-", 1)
        for f in sorted(folder.glob("*.jsonl")):
            day = datetime.strptime(f.stem, "%Y%m%d").date()
            if not marketcal.is_trading_day(day):
                continue
            opened = marketcal.rth_open_dt(day)
            for line in f.read_text(encoding="utf-8").splitlines():
                try:
                    if datetime.fromisoformat(json.loads(line)["asof"]) < opened:
                        out.setdefault((market, chain), []).append(day.isoformat())
                        break
                except (ValueError, KeyError):
                    continue
    return out


def pin_sessions(root: Path) -> dict:
    """{(market, provider): [ET days with a pin candidate in a snapshot from 9:55 to 10:00 AM ET]}."""
    out: dict = {}
    snaps = root / "snapshots"
    for folder in sorted(snaps.glob("*-*")) if snaps.is_dir() else []:
        if not folder.is_dir():
            continue
        market, prov = folder.name.split("-", 1)
        days = set()
        for day_dir in sorted(folder.glob("????????")):
            for f in sorted(day_dir.glob("*.json")):
                if f.name.endswith(".chain.json"):
                    continue
                try:
                    s = json.loads(f.read_text(encoding="utf-8"))
                    t = datetime.fromisoformat(s["asof"]).astimezone(marketcal.NY)
                except (OSError, ValueError, KeyError):
                    continue
                ten = datetime.combine(t.date(), time(10, 0), marketcal.NY)
                if ten - timedelta(minutes=5) <= t <= ten and (s.get("clock") or {}).get("pin_candidate") is not None:
                    days.add(t.date().isoformat())
        if days:
            out[(market, prov)] = sorted(days)
    return out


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
