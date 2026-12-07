"""One session of Tradier, from what this PC saved: the proof notes/prompts/tradier.md asks for on a trading day
(step 1 "real-time proof", step 3 "Done": calls a minute, headroom, no quota violations, quote age).

    python tools/tradier_day.py [YYYYMMDD] [--base <folder holding tradier_raw/>] [--json out.json]

Reads only the saved files (tradier_raw/<UNDERLYING>/<ET date>/): each response's header line (fetch time, path,
status, X-Ratelimit-*) and the providers' checks.jsonl (V1-V4 per fetch). Nothing is fetched and no key is read.
  * calls per clock minute in the regular session, all underlyings and callers together (Tradier's own window is the
    clock minute and the key's budget is shared): median and max, N minutes; the smallest X-Ratelimit-Available;
  * responses that were not HTTP 200, and how many said "Quota Violation";
  * V1-V4: pass / fail / not comparable in the session, and V3's reading nearest 10:00, 12:00 and 15:30 ET;
  * the day's folder size (disk per session).
Times: files hold UTC, the report shows ET (marketcal).
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import statistics
import sys
from collections import Counter
from datetime import date, datetime, time, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gexsys import marketcal  # noqa: E402

NY = marketcal.NY
PROOF_TIMES = (time(10, 0), time(12, 0), time(15, 30))


def default_base() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "gexsys"


def header(f: Path) -> tuple[dict, bytes]:
    """The header line, and the first bytes of the body (enough to see "Quota Violation")."""
    with gzip.open(f, "rb") as g:
        h = json.loads(g.readline())
        return h, g.read(400)


def day_report(base: Path, day: date) -> dict:
    name = day.strftime("%Y%m%d")
    root = Path(base) / "tradier_raw"
    folders = sorted(p / name for p in root.iterdir() if (p / name).is_dir()) if root.exists() else []
    o, c = (marketcal.rth_open_dt(day), marketcal.rth_close_dt(day)) if marketcal.is_trading_day(day) else (None, None)
    per_min: Counter = Counter()
    paths: Counter = Counter()
    bad: Counter = Counter()
    quota, avail, files, size, unreadable = 0, [], 0, 0, 0
    checks: dict = {}
    for folder in folders:
        for f in sorted(folder.iterdir()):
            size += f.stat().st_size
            if f.name == "checks.jsonl":
                for line in f.read_text(encoding="utf-8").splitlines():
                    try:
                        rec = json.loads(line)
                        checks.setdefault(folder.parent.name, []).append(
                            (datetime.fromisoformat(rec["at"]), rec["checks"]))
                    except (ValueError, KeyError):
                        unreadable += 1
                continue
            if not f.name.endswith(".gz"):
                continue
            files += 1
            try:
                h, head_body = header(f)
                t = datetime.fromisoformat(h["fetched_at"])
            except (OSError, ValueError, KeyError, EOFError):
                unreadable += 1
                continue
            paths[h.get("path")] += 1
            if h.get("status") != 200:
                bad[h.get("status")] += 1
                if b"quota" in head_body.lower():
                    quota += 1
            if o is not None and o <= t < c:
                per_min[t.replace(second=0, microsecond=0)] += 1
                a = (h.get("ratelimit") or {}).get("X-Ratelimit-Available")
                if a is not None:
                    try:
                        avail.append(int(a))
                    except ValueError:
                        pass
    counts = sorted(per_min.values())
    out = {"day": day.isoformat(), "trading_day": o is not None, "files": files, "bytes": size,
           "unreadable": unreadable, "paths": dict(paths), "not_200": {str(k): v for k, v in bad.items()},
           "quota_violations": quota,
           "calls_per_minute": {"n_minutes": len(counts), "median": statistics.median(counts) if counts else None,
                                "max": counts[-1] if counts else None},
           "min_available": min(avail) if avail else None, "checks": {}}
    for sym, rows in sorted(checks.items()):
        rth = [(t, cs) for t, cs in rows if o is not None and o <= t < c]
        tally: dict = {}
        for _, cs in rth:
            for r in cs:
                tally.setdefault(r["id"], Counter())[r["status"]] += 1
        v3 = []
        for pt in PROOF_TIMES:
            at = datetime.combine(day, pt, NY)
            near = min(rth, key=lambda x: abs((x[0] - at).total_seconds()), default=None)
            r = next((x for x in near[1] if x["id"] == "V3"), None) if near else None
            v3.append({"at_et": pt.strftime("%H:%M"),
                       "fetch_et": near[0].astimezone(NY).strftime("%H:%M:%S") if near else None,
                       "status": r["status"] if r else None, "detail": r["detail"] if r else "no fetch saved"})
        out["checks"][sym] = {"fetches_in_session": len(rth),
                              "tally": {k: dict(v) for k, v in sorted(tally.items())}, "v3_proof": v3}
    return out


def text(r: dict) -> str:
    cpm = r["calls_per_minute"]
    lines = [f"Tradier, {r['day']} ({'trading day' if r['trading_day'] else 'no session'}): {r['files']} responses, "
             f"{r['bytes'] / 1e6:.1f} MB on disk, {r['unreadable']} unreadable",
             f"  calls a minute in the session: median {cpm['median']}, max {cpm['max']} over {cpm['n_minutes']} minutes;"
             f" smallest X-Ratelimit-Available {r['min_available']}",
             f"  not HTTP 200: {r['not_200'] or 'none'}; quota violations: {r['quota_violations']}",
             "  by path: " + ", ".join(f"{k} {v}" for k, v in sorted(r["paths"].items()))]
    for sym, c in r["checks"].items():
        lines.append(f"  {sym}: {c['fetches_in_session']} fetches in the session; "
                     + "; ".join(f"{k} " + ", ".join(f"{s} {n}" for s, n in sorted(v.items()))
                                 for k, v in c["tally"].items()))
        for p in c["v3_proof"]:
            lines.append(f"    V3 at {p['at_et']} ET (fetch {p['fetch_et']}): {p['status']} - {p['detail']}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("day", nargs="?", help="YYYYMMDD (ET); default today")
    ap.add_argument("--base", type=Path, default=default_base())
    ap.add_argument("--json", type=Path)
    a = ap.parse_args(argv)
    d = datetime.strptime(a.day, "%Y%m%d").date() if a.day else datetime.now(timezone.utc).astimezone(NY).date()
    r = day_report(a.base, d)
    print(text(r))
    if a.json:
        a.json.write_text(json.dumps(r, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
