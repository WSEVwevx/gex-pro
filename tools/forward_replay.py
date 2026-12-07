"""Old math vs the parity-forward math on the same saved Tradier responses (notes/prompts/tradier.md step 2,
"Measure before claiming"). Read-only: it serves the saved responses back to the real Tradier provider through a
fake opener (nothing is fetched, no key is read) and runs the engine both ways on each saved pass.

    python tools/forward_replay.py --day 20261207 [--every 1] [--base <folder holding tradier_raw/>] [--json out.json]

A pass starts at each saved index quote (/markets/quotes); each call of that pass is answered with the first saved
response for the same path and parameters at or after the pass start (before the next pass), else the newest before.
Prints one line per pass and the median and largest change of zero gamma and the walls (index points), with N.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import urllib.parse
from bisect import bisect_left
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gexsys import config as gconfig, engine, levels  # noqa: E402
from gexsys.providers import tradier, tradier_raw  # noqa: E402

MARKETS = (("NQ", "NDX", "free_nq.json"), ("ES", "SPX", "free_es.json"))


def _key(path: str, params: dict) -> str:
    return path + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params))


def load(folder: Path) -> tuple[dict, list]:
    """{call key: [(time, body bytes), ...] sorted}, and the pass start times (the index quotes)."""
    calls, starts = {}, []
    for f in sorted(folder.glob("*.gz")):
        try:
            head, body = tradier_raw.read(f)
            if body is None and head.get("same_as"):
                body = tradier_raw.read(folder / head["same_as"])[1]
        except Exception:                # noqa: BLE001 - unreadable: skipped (the archive flags it)
            continue
        if body is None or head.get("status") != 200:
            continue
        t = datetime.fromisoformat(head["fetched_at"])
        calls.setdefault(_key(head["path"], head["params"]), []).append((t, body))
        if head["path"] == "/markets/quotes":
            starts.append((t, head["params"].get("symbols", "")))
    for v in calls.values():
        v.sort(key=lambda x: x[0])
    return calls, starts


class Opener:
    def __init__(self, calls: dict, start: datetime, end: datetime):
        self.calls, self.start, self.end = calls, start, end

    def __call__(self, req, timeout=None):
        u = urllib.parse.urlsplit(req.full_url)
        params = dict(urllib.parse.parse_qsl(u.query))
        hist = self.calls.get(_key(u.path.replace("/v1", "", 1), params), [])
        times = [t for t, _ in hist]
        i = bisect_left(times, self.start)
        if i < len(hist) and hist[i][0] < self.end:
            body = hist[i][1]
        elif i > 0:
            body = hist[i - 1][1]
        else:
            raise tradier.ProviderError(f"replay: no saved response for {u.path} {params}")
        return _Resp(body)


class _Resp:
    def __init__(self, body):
        self._b, self.status, self.headers = body, 200, {}

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _lv(s: dict, k: str):
    v = s.get(k)
    return v.get("price") if isinstance(v, dict) else v


def replay(base: Path, day: str, every: int = 1) -> dict:
    out = {"day": day, "markets": {}}
    cfg_dir = Path(__file__).resolve().parent.parent / "configs"
    for market, sym, cfg_name in MARKETS:
        folder = base / "tradier_raw" / sym / day
        if not folder.exists():
            continue
        calls, starts = load(folder)
        starts = [t for t, s in starts if s.split(",")[0] == sym][::every]
        cfg = engine.EngineConfig(**{**gconfig.load(cfg_dir / cfg_name).engine.__dict__, "forward_math": False})
        new_cfg = engine.EngineConfig(**{**cfg.__dict__, "forward_math": True})
        rows = []
        for i, t0 in enumerate(starts):
            t1 = starts[i + 1] if i + 1 < len(starts) else datetime.max.replace(tzinfo=timezone.utc)
            p = tradier.TradierProvider(token="replay", opener=Opener(calls, t0, t1), clock=t0.timestamp,
                                        limiter=type("L", (), {"wait": lambda self: None})())
            try:
                snap = p.fetch_snapshot(sym, cfg.max_dte, cfg.include_0dte)
            except Exception as e:       # noqa: BLE001 - a pass that can't be rebuilt is listed, not hidden
                rows.append({"t": t0.isoformat(), "error": f"{type(e).__name__}: {e}"})
                continue
            old = levels.summarize(engine.compute(snap, cfg, snap.fetched_at))
            new = levels.summarize(engine.compute(snap, new_cfg, snap.fetched_at))
            row = {"t": t0.isoformat(), "ref_old": old.get("ref_price"), "ref_new": new.get("ref_price"),
                   "ref_source": (new.get("forward") or {}).get("reference_source")}
            for k in ("zero_gamma", "call_wall", "put_wall", "abs_gamma"):
                a, b = _lv(old, k), _lv(new, k)
                row[k] = [a, b, None if a is None or b is None else b - a]
            row["net"] = [old.get("net"), new.get("net")]
            row["iv_source"] = (new.get("forward") or {}).get("iv_source")
            row["fits_failed"] = sum(1 for f in (new.get("forward") or {}).get("fits", []) if not f["ok"])
            rows.append(row)
        stats = {}
        for k in ("zero_gamma", "call_wall", "put_wall", "abs_gamma"):
            d = [abs(r[k][2]) for r in rows if "error" not in r and r[k][2] is not None]
            stats[k] = {"n": len(d), "median": statistics.median(d) if d else None, "max": max(d) if d else None,
                        "changed": sum(1 for x in d if x > 1e-9)}
        out["markets"][market] = {"passes": rows, "stats": stats,
                                  "errors": sum(1 for r in rows if "error" in r)}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--day", required=True, help="ET day folder, YYYYMMDD")
    ap.add_argument("--every", type=int, default=1, help="use every n-th pass")
    ap.add_argument("--base", default=r"\\localhost\C$\Users\justf\AppData\Local\gexsys")
    ap.add_argument("--json", help="write the full result here")
    a = ap.parse_args(argv)
    res = replay(Path(a.base), a.day, a.every)
    for m, r in res["markets"].items():
        print(f"{m}: {len(r['passes'])} passes, {r['errors']} could not be rebuilt")
        for row in r["passes"]:
            if "error" in row:
                print(f"  {row['t'][11:19]} ERROR {row['error']}")
                continue
            zg = row["zero_gamma"]
            print(f"  {row['t'][11:19]} ref {row['ref_old']:.2f} -> {row['ref_new']:.2f}  zg {zg[0]} -> {zg[1]}  "
                  f"cw {row['call_wall'][0]} -> {row['call_wall'][1]}  pw {row['put_wall'][0]} -> {row['put_wall'][1]}  "
                  f"iv {row['iv_source']} failed fits {row['fits_failed']}")
        for k, st in r["stats"].items():
            print(f"  {k}: N={st['n']} median |change| {st['median']} max {st['max']} changed in {st['changed']}")
    if a.json:
        Path(a.json).write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
