"""Record a live session from the local app, then summarise it. Evidence on disk, not in anyone's memory.

    python tools/session_watch.py record [--every 300] [--until HH:MM]   # until 30 min after today's close (ET)
    python tools/session_watch.py report [YYYY-MM-DD]                    # default: today (ET)

`record` reads the running app (http://127.0.0.1:8765) every `--every` seconds and appends one JSON line per sample
to %LOCALAPPDATA%\\gexsys\\sessionlog\\<ET date>.jsonl: the commit, `behind`, the keep-awake state, every Data health
row's status, and per market the levels (zero gamma, walls, regime, expected move, the live-smile fields) with their
as-of times. A sample the app does not answer is recorded as "down". A wall-clock jump much longer than `--every`
between samples means the PC slept or the recorder was stopped; `report` lists those gaps.

The log stays on this PC: it holds levels computed from LSE data (local only, never the repo or GitHub).
Reads only the local app: no outside host, no LSE call.
"""
from __future__ import annotations

import json
import os
import statistics
import sys
import time as _time
import urllib.request
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gexsys import marketcal  # noqa: E402
from gexsys.providers.tradier import FAR_S  # noqa: E402

NY, UTC = marketcal.NY, timezone.utc
BASE = "http://127.0.0.1:8765"
LEVEL_KEYS = ("status", "asof", "ref_price", "regime", "zero_gamma", "zero_gamma_status", "call_wall", "put_wall",
              "abs_gamma", "expected_move", "net")


def folder() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "gexsys" / "sessionlog"


def get(path: str, timeout: float = 10.0):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:      # noqa: S310 - fixed local URL
        return json.loads(r.read().decode("utf-8"))


def _scalar(v):
    if isinstance(v, dict):
        return {k: x for k, x in v.items() if isinstance(x, (str, int, float, bool)) or x is None}
    return v


def sample(fetch=get, now: datetime | None = None) -> dict:
    """One line of the log. Never raises: a failed read is recorded with its error."""
    now = now or datetime.now(UTC)
    out = {"utc": now.isoformat(timespec="seconds"), "et": now.astimezone(NY).strftime("%H:%M:%S")}
    try:
        a = fetch("/api/about")
        out["about"] = {"commit": a.get("commit"), "behind": a.get("behind"), "awake": a.get("awake")}
    except Exception as e:  # noqa: BLE001 - the app being down is the finding
        out["down"] = f"{type(e).__name__}: {e}"
        return out
    try:
        src = fetch("/api/sources")
        rows = src if isinstance(src, list) else src.get("sources", src.get("rows", []))
        out["sources"] = {r.get("name"): [r.get("status"), str(r.get("error") or r.get("detail") or r.get("reason") or "")[:160]]   # the error first: a failing row says why
                          for r in rows if isinstance(r, dict)}
        tiers = {sym: t.get("age_s") for r in rows if isinstance(r, dict) and isinstance(r.get("tiers"), dict)
                 for sym, t in r["tiers"].items() if isinstance(t, dict)}
        if tiers:                    # Tradier's near-the-money quote age per tier, seconds (notes/prompts/tradier.md step 3)
            out["tiers"] = tiers
    except Exception as e:  # noqa: BLE001
        out["sources_error"] = f"{type(e).__name__}: {e}"
    out["levels"] = {}
    for m in ("NQ", "ES"):
        try:
            d = fetch(f"/api/levels?market={m}")
            s = d.get("summary") or {}
            row = {k: _scalar(s.get(k)) for k in LEVEL_KEYS}
            row["live"] = _scalar((s.get("smile") or {}).get("live"))    # newest tick, fitted, zero_dte, gap_pts
            row["computed_at"] = d.get("computed_at")
            h = d.get("health") or {}
            row["health"] = {k: h.get(k) for k in ("status", "calc_status", "age_s", "last_error")}
            out["levels"][m] = row
        except Exception as e:  # noqa: BLE001
            out["levels"][m] = {"error": f"{type(e).__name__}: {e}"}
    return out


def end_of(d: date) -> datetime:
    return marketcal.rth_close_dt(d) + timedelta(minutes=30)


def record(every: float = 300.0, until: datetime | None = None, fetch=get, clock=None, sleep=_time.sleep) -> Path:
    clock = clock or (lambda: datetime.now(UTC))
    d = clock().astimezone(NY).date()
    until = until or (end_of(d) if marketcal.is_trading_day(d) else clock() + timedelta(hours=1))
    path = folder() / f"{d}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    print(f"recording to {path} every {every:.0f} s until {until.astimezone(NY):%H:%M} ET", flush=True)
    while clock() <= until:
        line = json.dumps(sample(fetch, clock()), separators=(",", ":"), default=str)
        with open(path, "a", encoding="utf-8") as f:                  # one line per write: a crash loses at most one
            f.write(line + "\n")
        sleep(every)
    return path


def _p(v):
    return v.get("price") if isinstance(v, dict) else v


def report(d: date, every: float = 300.0) -> str:
    path = folder() / f"{d}.jsonl"
    if not path.exists():
        return f"no session log for {d} ({path})"
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    if not rows:
        return f"{path} is empty"
    out = [f"{d}: {len(rows)} samples, {rows[0]['et']} to {rows[-1]['et']} ET ({path})"]
    gaps, prev = [], None
    for r in rows:
        t = datetime.fromisoformat(r["utc"])
        if prev and (t - prev).total_seconds() > 2.5 * every:
            gaps.append(f"{prev.astimezone(NY):%H:%M}-{t.astimezone(NY):%H:%M} ET ({(t - prev).total_seconds() / 60:.0f} min)")
        prev = t
    down = [r["et"] for r in rows if "down" in r]
    out.append(f"gaps between samples (PC asleep or recorder stopped): {', '.join(gaps) or 'none'}")
    out.append(f"app not answering: {len(down)} samples{' at ' + ', '.join(down[:12]) if down else ''}")
    commits = sorted({(r.get("about") or {}).get("commit") for r in rows if "about" in r} - {None})
    awake_off = [r["et"] for r in rows if "about" in r and not ((r["about"].get("awake") or {}).get("on"))]
    out.append(f"commits seen: {', '.join(commits) or 'none'}; keep-awake off in {len(awake_off)} samples"
               f"{' (first ' + awake_off[0] + ')' if awake_off else ''}")
    out.append("Data health changes:")
    last = {}
    for r in rows:
        for name, (status, detail) in (r.get("sources") or {}).items():
            if last.get(name) != status:
                if name in last or status not in ("ok",):
                    out.append(f"  {r['et']}  {name}: {last.get(name, '-')} -> {status}  {detail[:90]}")
                last[name] = status
    ages: dict = {}
    for r in rows:
        if marketcal.session_state(datetime.fromisoformat(r["utc"])) != "RTH":
            continue                 # quote age counts in the session only (the calendar knows early closes)
        for sym, a in (r.get("tiers") or {}).items():
            for k, v in (a or {}).items():
                if isinstance(v, (int, float)):
                    ages.setdefault((sym, k), []).append(v)
    for (sym, k), v in sorted(ages.items()):
        v = sorted(v)
        target = 120 if k == "near" else FAR_S + 120      # the far tier is refreshed every FAR_S by design
        out.append(f"{sym} {k} tier quote age: median {statistics.median(v):.0f} s, max {v[-1]:.0f} s over {len(v)} samples "
                   f"in the session (target: under {target} s)")
    for m in ("NQ", "ES"):
        lv = [(r["et"], r["levels"][m]) for r in rows if m in (r.get("levels") or {}) and "error" not in r["levels"][m]]
        if not lv:
            out.append(f"{m}: no levels read")
            continue
        zg = [_p(x["zero_gamma"]) for _, x in lv if isinstance(_p(x["zero_gamma"]), (int, float))]
        walls = {(_p(x["call_wall"]), _p(x["put_wall"])) for _, x in lv}
        regimes = sorted({str(x["regime"]) for _, x in lv})
        live = sum(1 for _, x in lv if x.get("live"))
        zdte = sum(1 for _, x in lv if (x.get("live") or {}).get("zero_dte"))
        r2 = lambda v: None if v is None else round(v, 2)
        out.append(f"{m}: {len(lv)} reads; zero gamma {r2(min(zg, default=None))} to {r2(max(zg, default=None))} "
                   f"(last {r2(zg[-1]) if zg else None}); {len(walls)} call/put wall pairs; regimes {', '.join(regimes)}; "
                   f"live smile in {live}/{len(lv)}, 0DTE in {zdte}; last as of {lv[-1][1].get('asof')}")
    return "\n".join(out)


def main(argv=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    every = float(a[a.index("--every") + 1]) if "--every" in a else 300.0
    if a[:1] == ["record"]:
        until = None
        if "--until" in a:
            today = datetime.now(NY).date()
            until = datetime.combine(today, time(*map(int, a[a.index("--until") + 1].split(":"))), NY)
        record(every, until)
        return 0
    if a[:1] == ["report"]:
        d = date.fromisoformat(a[1]) if len(a) > 1 and not a[1].startswith("--") else datetime.now(NY).date()
        print(report(d, every))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
