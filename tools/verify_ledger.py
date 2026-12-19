"""Independent recount of the levels ledger (gexpro/ledger.py) from the snapshot files its rows name.

    python tools/verify_ledger.py [--root <gexsys folder>] [--days N]

The ledger keeps one row per market, source and paste slot. Every row this PC wrote with a calculation is checked
against the snapshot file it names (calc.file), read here with plain json and none of the ledger's own code:
  - the row's regime, net gamma and reference price are the snapshot's own (exact: they are copied);
  - zero gamma, the walls, the max positive / negative strikes, absolute gamma, the ranked call / put / abs strikes
    and the expected move's anchor and bounds equal the snapshot's (within 0.0001 point: rows keep 4 decimals);
  - every level's futures price is index x factor + offset with the row's mapping (within 0.01: rows keep 2);
  - the calculation is timed at or before the slot, and no newer usable snapshot (not UNAVAILABLE, its own asof at or
    before the slot, within the slot's age limit) was passed over: the row holds the newest one, so no look-ahead and
    no stale pick;
  - in the cash session the mapping is the one frozen with the plan: the newest usable snapshot with a futures map
    timed before that day's 9:30 open, within 30 hours.
Tolerances were fixed before the first run (18 Dec 2026). Taken from the ledger as rules, not formulas: the age
table (ledger.age_limit) and the calendar (gexsys/marketcal). Rows without a calculation are counted, not checked.
A file the row names that is not on this PC (a cloud row whose capture was never pulled) is counted apart.
Exit 1 on any mismatch; SKIP (exit 0) when this PC has no ledger yet.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gexpro import ledger as L            # noqa: E402  the age table only (a rule), never the row building
from gexsys import marketcal               # noqa: E402

CORE = ("zero_gamma", "call_wall", "put_wall", "max_positive", "max_negative", "abs_gamma")
TOL_INDEX, TOL_FUT = 1e-4, 0.01
FROZEN_WINDOW = timedelta(hours=30)


def price(v):
    if isinstance(v, dict):
        v = v.get("price")
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def expected_levels(s: dict) -> dict:
    """{name: index price} of the levels this check recounts, read straight from the snapshot."""
    out = {k: price(s.get(k)) for k in CORE}
    for side in ("call", "put", "abs"):
        for i, x in enumerate(((s.get("ranked") or {}).get(side)) or []):
            out[f"{side}_{i + 1}"] = price(x)
    em = ((s.get("extras") or {}).get("expected_move")) or {}
    a = price(em.get("anchor"))
    if a is not None:
        out["em_anchor"] = a
        for span in ("daily", "weekly"):
            p = price(em.get(f"{span}_points"))
            if p is not None:
                out[f"em_{span}_high"], out[f"em_{span}_low"] = a + p, a - p
    return {k: v for k, v in out.items() if v is not None}


def snapshots_between(folder: Path, lo: datetime, hi: datetime) -> list[tuple[datetime, Path]]:
    """Every saved snapshot in its UTC day folder (YYYYMMDD/HHMMSS_micro.json) timed in [lo, hi] by its file name."""
    out = []
    d = lo.astimezone(timezone.utc).date()
    while d <= hi.astimezone(timezone.utc).date():
        sub = folder / d.strftime("%Y%m%d")
        if sub.is_dir():
            for f in sub.iterdir():
                if not f.name.endswith(".json") or f.name.endswith(".chain.json"):
                    continue
                try:
                    hms, us = f.stem.split("_")
                    t = datetime.strptime(sub.name + hms, "%Y%m%d%H%M%S").replace(microsecond=int(us), tzinfo=timezone.utc)
                except ValueError:
                    continue
                if lo <= t <= hi:
                    out.append((t, f))
        d += timedelta(days=1)
    return sorted(out)


def load(f: Path):
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def frozen_file(folder: Path, d: date):
    """The newest usable snapshot with a futures map timed before d's open, within FROZEN_WINDOW (relative name)."""
    o = marketcal.rth_open_dt(d)
    for _, f in reversed(snapshots_between(folder, o - FROZEN_WINDOW, o)):
        s = load(f)
        if s and datetime.fromisoformat(s["asof"]) < o and s.get("status") != "UNAVAILABLE" and \
                isinstance((s.get("futures_map") or {}).get("factor"), (int, float)):
            return f"{folder.name}/{f.parent.name}/{f.name}"
    return None


def check_row(r: dict, snaps: Path, cache: dict) -> tuple[list[str], str]:
    """(problems, outcome) for one row: outcome "checked", "empty" (no calculation) or "absent" (file not here)."""
    c = r.get("calc")
    if not c:
        return [], "empty"
    where = f"{r['market']} {r['source']} {r['slot']}"
    f = snaps / c["file"]
    s = cache.get(f) or load(f)
    if s is None:
        return [], "absent"
    cache[f] = s
    bad = []
    slot = datetime.fromisoformat(r["slot"])
    asof = datetime.fromisoformat(s["asof"])
    if asof > slot:
        bad.append(f"{where}: calculation {asof.isoformat()} is after the slot")
    for k, mine in (("regime", s.get("regime")), ("net", s.get("net")), ("ref", s.get("ref_price"))):
        if c.get(k) != mine:
            bad.append(f"{where}: {k} {c.get(k)!r} but the snapshot has {mine!r}")
    want = expected_levels(s)
    have = {x["name"]: x for x in c.get("levels") or []}
    for k, v in want.items():
        if k not in have:
            bad.append(f"{where}: {k} {v} missing from the row")
        elif abs(have[k]["index"] - v) > TOL_INDEX:
            bad.append(f"{where}: {k} {have[k]['index']} but the snapshot has {v}")
    m = r.get("map")
    for k, x in have.items():
        if m and x.get("fut") is not None and abs(x["fut"] - (x["index"] * m["factor"] + (m.get("offset") or 0.0))) > TOL_FUT:
            bad.append(f"{where}: {k} futures {x['fut']} but index x factor + offset is "
                       f"{x['index'] * m['factor'] + (m.get('offset') or 0.0):.2f}")
    # the newest usable one: none passed over between the chosen calculation and the slot
    folder = snaps / c["file"].split("/")[0]
    for t, g in snapshots_between(folder, asof + timedelta(microseconds=1), slot):
        n = cache.get(g) or load(g)
        cache[g] = n
        if not n or n.get("status") == "UNAVAILABLE":
            continue
        na = datetime.fromisoformat(n["asof"])
        if asof < na <= slot and slot - na <= L.age_limit(slot, r.get("writer") or "pc", n.get("capture")):
            bad.append(f"{where}: a newer usable calculation {na.isoformat()} was passed over")
            break
    if m and str(m.get("kind", "")).startswith("frozen"):
        d = date.fromisoformat(r["day"])
        key = (folder, d)
        if key not in cache:
            cache[key] = frozen_file(folder, d)
        if m.get("file") != cache[key]:
            bad.append(f"{where}: mapping frozen from {m.get('file')} but the newest before the open is {cache[key]}")
    return bad, "checked"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    default = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "gexsys"
    ap.add_argument("--root", type=Path, default=default, help="the gexsys data folder (default %(default)s)")
    ap.add_argument("--days", type=int, default=0, help="only the newest N day files of each folder (0: all)")
    a = ap.parse_args(argv)
    base, snaps = a.root / "ledger", a.root / "snapshots"
    if not base.is_dir():
        print(f"SKIP: no ledger at {base} yet")
        return 0
    bad, counts, cache = [], {"checked": 0, "empty": 0, "absent": 0}, {}
    for folder in sorted(p for p in base.iterdir() if p.is_dir() and "-" in p.name and p.name != "pastes"):
        files = sorted(folder.glob("*.jsonl"))
        for f in files[-a.days:] if a.days else files:
            for line in f.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue                       # a damaged line: the audit (L13) reports it
                b, how = check_row(r, snaps, cache)
                bad += b
                counts[how] += 1
            cache = {k: v for k, v in cache.items() if not isinstance(k, Path)}   # one day's snapshots at a time
    print(f"ledger rows: {counts['checked']} checked against their snapshots, {counts['empty']} without a "
          f"calculation, {counts['absent']} naming a file not on this PC")
    for x in bad[:40]:
        print("MISMATCH", x)
    print("ALL MATCH" if not bad else f"{len(bad)} MISMATCH(ES)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
