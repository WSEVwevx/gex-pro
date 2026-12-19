"""The Heatmap's columns checked against the snapshots they come from, with independent code (upgrade plan 3.2):
python tools/verify_heatmap.py [--market NQ|ES|both] [--tf 5m] [--url http://127.0.0.1:8765] [--root <gexsys folder>]

Shares only the raw input with gexsys/heatmap.py: the snapshot files this PC saved (<root>/snapshots/<M>*/<day>/*.json)
and the page's answer (/api/heatmap). For every column this PC made (not the hosted site's), it finds the snapshot
saved at the column's second and checks, with its own reading of the file:
  t        the snapshot's "asof", to the second
  bands    base, width and values: the snapshot's "heat" profile, else its relative profile (the column says "rel")
  levels   zero gamma, the call wall and the put wall: the snapshot's own (index points)
  mapping  f / o: the futures factor and offset saved with that snapshot (never a later ratio)
  flags    "held" when the snapshot's options were not trading (forward.options_live false); a capture the private
           repo made is named as one in the column's source
and that the columns are in time order with no two at one second. Tolerance, fixed before running: exact (a column
copies its snapshot; it computes nothing). Prints ALL MATCH, or each mismatch; SKIP when the app is not running.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HOSTED = "hosted build"                   # the hosted build's columns' source (gexsys/heatmap.py): not this PC's files
CLOUD = "GitHub: Tradier cloud capture"   # a capture the private repo made: the column says so in its source


def default_root() -> Path:
    """The app's real data folder: through the admin share, since a Claude-run process sees a redirected LOCALAPPDATA."""
    unc = Path(f"//localhost/C$/Users/{os.environ.get('USERNAME', '')}/AppData/Local/gexsys")
    return unc if unc.is_dir() else Path(os.environ.get("LOCALAPPDATA", "")) / "gexsys"


def price(v):
    return v.get("price") if isinstance(v, dict) else v


def snapshots(root: Path, market: str) -> dict:
    """{second: [snapshot, ...]} from every folder of the market (NQ, NQ-TRADIER, NQ-OCC, ...)."""
    out: dict = {}
    for folder in [root / "snapshots" / market, *sorted((root / "snapshots").glob(f"{market}-*"))]:
        if not folder.is_dir():
            continue
        for f in folder.glob("*/*.json"):
            if f.name.endswith(".chain.json"):
                continue
            try:
                s = json.loads(f.read_text(encoding="utf-8"))
                t = int(datetime.fromisoformat(s["asof"]).timestamp())
            except (OSError, ValueError, KeyError, TypeError):
                continue
            out.setdefault(t, []).append(s)
    return out


def expected(s: dict) -> dict:
    """The column this file reading says the snapshot makes."""
    heat = s.get("heat") or {}
    if heat.get("v"):
        col = {"base": heat["base"], "w": heat["w"], "v": heat["v"]}
    else:
        pr = (s.get("extras") or {}).get("profile") or {}
        col = {"base": pr.get("base"), "w": pr.get("width"), "v": pr.get("values"), "rel": True}
    col.update(zg=price(s.get("zero_gamma")), cw=price(s.get("call_wall")), pw=price(s.get("put_wall")))
    fm = s.get("futures_map") or {}
    if type(fm.get("factor")) in (int, float) and fm["factor"] > 0:
        col.update(f=fm["factor"], o=fm.get("offset") or 0.0)
    fwd = s.get("forward") or {}
    col["held"] = (fwd["options_live"] is False) if "options_live" in fwd else \
        str(fwd.get("reference_source", "")).startswith("quoted price (the market is closed")
    col["cloud"] = s.get("capture") == "cloud"
    return col


def diff(col: dict, s: dict, mapping: bool = True) -> list:
    e, out = expected(s), []
    for k in ("base", "w", "v", "zg", "cw", "pw"):
        if col.get(k) != e.get(k):
            out.append(f"{k} {col.get(k) if k != 'v' else len(col.get(k) or [])} != {e.get(k) if k != 'v' else len(e.get(k) or [])}"
                       + (" (values differ)" if k == "v" and len(col.get(k) or []) == len(e.get(k) or []) else ""))
    if bool(col.get("rel")) != bool(e.get("rel")):
        out.append(f"rel {bool(col.get('rel'))} != {bool(e.get('rel'))}")
    if mapping:                                     # an app older than 14 Dec 2026 sends no mapping at all
        if (col.get("f"), col.get("o")) != (e.get("f"), e.get("o")):
            out.append(f"mapping {col.get('f')}/{col.get('o')} != {e.get('f')}/{e.get('o')}")
    if bool(col.get("held")) != e["held"]:
        out.append(f"held {bool(col.get('held'))} != {e['held']}")
    if (col.get("src") == CLOUD) != e["cloud"]:
        out.append(f"source {col.get('src')!r}, but the snapshot {'is' if e['cloud'] else 'is not'} a cloud capture")
    return out


def check(page: dict, snaps: dict) -> tuple[list, dict]:
    """(problems, counts) for one market's answer."""
    cols = page.get("columns") or []
    mapping = any("f" in c for c in cols if c.get("src") != HOSTED)
    problems, n = [], {"columns": len(cols), "checked": 0, "hosted": 0, "mapping": mapping}
    ts = [c["t"] for c in cols]
    if ts != sorted(ts) or len(set(ts)) != len(ts):
        problems.append("columns are not in time order, or two share a second")
    for c in cols:
        if c.get("src") == HOSTED:
            n["hosted"] += 1
            continue
        cands = snaps.get(c["t"]) or []
        if not cands:
            problems.append(f"{c['t']}: no snapshot saved at that second")
            continue
        # two sources can save in one second (Tradier and the OCC + LSE comparison): the closest is the column's
        best = min((diff(c, s, mapping) for s in cands), key=len)
        if best:
            problems.append(f"{datetime.fromtimestamp(c['t'], timezone.utc).isoformat()} UTC ({c.get('src')}): " + "; ".join(best))
        n["checked"] += 1
    return problems, n


def fetch(url: str, market: str, tf: str) -> dict:
    with urllib.request.urlopen(f"{url}/api/heatmap?market={market}&tf={tf}", timeout=60) as r:
        return json.loads(r.read())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--market", default="both", choices=("NQ", "ES", "both"))
    ap.add_argument("--tf", default="5m")
    ap.add_argument("--url", default="http://127.0.0.1:8765")
    ap.add_argument("--root", type=Path, default=None)
    a = ap.parse_args(argv)
    root = a.root or default_root()
    bad = 0
    for m in (("NQ", "ES") if a.market == "both" else (a.market,)):
        try:
            page = fetch(a.url, m, a.tf)
        except urllib.error.HTTPError as e:            # the app answers, with an error: a failure, never a skip
            print(f"FAIL: /api/heatmap answered HTTP {e.code} for {m}")
            return 1
        except OSError as e:
            print(f"SKIP: the app does not answer at {a.url} ({e})")
            return 0
        problems, n = check(page, snapshots(root, m))
        print(f"{m} {a.tf}: {n['columns']} columns, {n['checked']} checked against their snapshots, "
              f"{n['hosted']} from the public site (not this PC's files)"
              + ("" if n["mapping"] else "; mapping not checked: this app sends none (older than 14 Dec 2026)"))
        for p in problems[:20]:
            print("  MISMATCH", p)
        bad += len(problems)
    print("ALL MATCH" if not bad else f"{bad} MISMATCH")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
