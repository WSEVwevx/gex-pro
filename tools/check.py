"""Every INTRAQ check in one run: python tools/check.py  (from the project folder; about 2 minutes)

  tests      the unit and integration tests
  lint       pyflakes (unused names, undefined names) and vulture (dead code)
  pricing    every pricing formula against finite differences and identities
  math       live levels re-derived from the raw OCC + Yahoo data with independent code
  smile      the smile path (occ+lse) re-derived with independent code: live OCC + Yahoo, LSE rows from a known smile
  audit      live data, levels and the TradingView paste end to end, NQ and ES
  track      every track-record plan and grade re-derived by hand; the backtest recounted from raw files
  tradier    the newest Tradier session pass recounted with independent code (tools/verify_tradier.py); when it is
             older than the current rules, the newest saved session replayed on today's code and recounted
             (tools/replay_recount.py, its first and last pass)
  quant      the Quant tab's panels re-derived from this PC's saved Quant files (tools/verify_quant.py)
  heatmap    every Heatmap column this PC made checked against the snapshot it comes from (tools/verify_heatmap.py)
  ledger     every levels-ledger row this PC wrote re-counted from the snapshot it names (tools/verify_ledger.py)
  site       the hosted website's data files: present, filled in, and recent

--quick skips the live checks (math, smile, audit, track, heatmap, site). Exits 1 if anything failed.
--only=a,b runs only the named steps (the app's math check runs each recount step this way: gexpro/mathcheck.py).
--local keeps every part off the hosts this computer never asks (LOCAL_OFF, added to GEX_OFF_HOSTS: feeds/hostswitch.py),
as START.bat does; the hosted site and GitHub still ask them.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))      # the project's packages, for the market calendar
from gexsys import marketcal  # noqa: E402

LOCAL_OFF = ("api.nasdaq.com", "cboe.com")          # as START.bat: this PC never asks Cboe (any subdomain)


def local_env(env: dict) -> dict:
    """env with LOCAL_OFF added to GEX_OFF_HOSTS (the parts run as child processes and inherit it)."""
    have = [h for h in env.get("GEX_OFF_HOSTS", "").split(",") if h.strip()]
    return dict(env, GEX_OFF_HOSTS=",".join(have + [h for h in LOCAL_OFF if h not in have]))

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ["gexsys", "feeds", "briefings", "trackrecord", "gexpro"]
SITE = "https://wsevwevx.github.io/intraq/data/"


def run(args: list[str], ok_text: str | None = None) -> tuple[bool, str]:
    p = subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout + p.stderr).strip()
    ok = p.returncode == 0 and (ok_text is None or ok_text in out)
    return ok, out


def futures_open(now: datetime) -> bool:
    """Futures trading now (Globex, holidays and early closes included), from the market calendar. Defect 26: this
    step had its own weekday rule, which called Thanksgiving and other holidays open."""
    return marketcal.session_state(now) in ("RTH", "ETH")


def paste_line(w: dict, now: datetime) -> tuple[bool, str]:
    """One market's TradingView paste while the futures trade: a new one within the hour. Since 2 Dec 2026 the OCC
    estimate is pasted like any calculation (gexsys/service.py _maybe_publish), so there is no hold to excuse."""
    pub = w.get("published") or {}
    at = pub.get("published_at")
    p_h = (now - datetime.fromisoformat(at)).total_seconds() / 3600 if at else 99
    good = p_h < 1
    return good, f"{'OK  ' if good else 'FAIL'} paste {w['market']}: slot {pub.get('slot_et')} ET, published {p_h:.1f} h ago"


def site() -> tuple[bool, str]:
    lines, ok = [], True

    def get(name):
        with urllib.request.urlopen(urllib.request.Request(f"{SITE}{name}?t={int(time.time())}", headers={"User-Agent": "Mozilla/5.0 (INTRAQ check)"}), timeout=30) as r:
            return json.loads(r.read())

    try:
        all_ = get("all.json")
        # the build chain runs every 3-6 min while futures trade (Sun 18:00 - Fri 17:00 ET), hourly otherwise
        open_ = futures_open(datetime.now(timezone.utc))
        built_min = (datetime.now(timezone.utc) - datetime.fromisoformat(all_["now"])).total_seconds() / 60
        good = built_min < (30 if open_ else 120)
        ok &= good
        lines.append(f"{'OK  ' if good else 'FAIL'} site rebuilt {built_min:.0f} min ago (futures {'open' if open_ else 'closed'})")
        # Pine strings hold at most 4,096 characters, and the NQ + ES paste is one string
        with urllib.request.urlopen(urllib.request.Request(f"{SITE}pine-published.txt?t={int(time.time())}", headers={"User-Agent": "Mozilla/5.0 (INTRAQ check)"}), timeout=30) as r:
            paste = r.read().decode("utf-8")
        good = 0 < len(paste) <= 3800
        ok &= good
        lines.append(f"{'OK  ' if good else 'FAIL'} TradingView paste {len(paste)} of 4,096 characters")
        for w in all_["workers"]:
            asof = datetime.fromisoformat(w["result"]["summary"]["asof"])
            age_h = (datetime.now(timezone.utc) - asof).total_seconds() / 3600
            good = age_h < 3
            ok &= good
            lines.append(f"{'OK  ' if good else 'FAIL'} levels {w['market']}: {age_h:.1f} h old")
            # the paste people copy: a new one every 30 minutes (plus 09:45) while the futures trade
            if marketcal.session_state(datetime.now(timezone.utc)) in ("RTH", "ETH"):
                good, line = paste_line(w, datetime.now(timezone.utc))
                ok &= good
                lines.append(line)
        checks = {"quotes.json": lambda d: len(d["quotes"]), "screener.json": lambda d: len(d["stocks"]),
                  "news.json": lambda d: len(d.get("events") or d.get("items") or d) if d else 0,
                  "trackrecord.json": lambda d: 1 if d else 0, "sources.json": lambda d: len(d["sources"])}
        for m in ("NQ", "ES"):
            checks[f"heatmap-{m}-5m.json"] = lambda d: len(d["candles"]) and len(d["columns"])
        for name, count in checks.items():
            n = count(get(name))
            ok &= n > 0
            lines.append(f"{'OK  ' if n > 0 else 'FAIL'} {name}: {n}")
        for r in get("sources.json")["sources"]:             # the Data health page: any source the last build saw failing
            if r["status"] in ("down", "failing"):
                ok = False
                lines.append(f"FAIL source {r['name']}: {r.get('error')}")
    except Exception as e:
        return False, f"FAIL could not read the hosted site: {e}"
    return ok, "\n".join(lines)


def livevol():
    """The live recount on the newest day the app's stream saved, one minute in 30 plus the last (notes: v1 prompt
    section 2). No saved day yet is a SKIP (None), never a pass."""
    sys.path.insert(0, str(ROOT))
    from gexsys.providers import lse
    days = sorted(p for p in (lse.default_cache_dir() / "stream").glob("????-??-??") if any(p.glob("*.json.gz")))
    if not days:
        return None, f"SKIP no saved stream minutes in {lse.default_cache_dir() / 'stream'}"
    return run(["tools/verify_livevol.py", days[-1].name, "--every", "30"], "ALL MATCH at every one")


def tradier():
    """The independent recount of the newest Tradier session pass on this PC (tools/verify_tradier.py), else of the
    newest saved session replayed on the current code (tools/replay_recount.py). No Tradier data here (GitHub, a PC
    without the key) is a SKIP, never a pass."""
    base = Path("//localhost/C$/Users/justf/AppData/Local/gexsys")
    if os.environ.get("GITHUB_ACTIONS") or not (base / "tradier_raw").is_dir():
        return None, "SKIP no Tradier responses saved on this PC"
    ok, out = run(["tools/verify_tradier.py", "--base", str(base)], "ALL MATCH")
    if not ok and "NOTHING TO CHECK" in out and "MISMATCH" not in out:      # every market skipped: a SKIP, never a pass
        # the newest live pass predates the current rules (or there is none): the newest saved session day, its first
        # and last pass, made by the current code from the saved responses and recounted (owner, 13 Dec 2026: the
        # recount had not run for 5 days, after the key was refused for 3 sessions)
        skipped = " | ".join(l for l in out.splitlines() if l.startswith("SKIP"))
        rok, rout = run(["tools/replay_recount.py", "--every", "1000", "--base", str(base)], "ALL MATCH")
        if "NOTHING TO CHECK" in rout and "MISMATCH" not in rout:
            return None, "SKIP " + skipped
        return rok, f"live pass: {skipped}\nreplayed on the current code:\n{rout}"
    return ok, out


def quant():
    """The Quant tab re-derived from this PC's saved Quant files with independent code (tools/verify_quant.py). No
    saved files (GitHub, a fresh install) is a SKIP, never a pass."""
    ok, out = run(["tools/verify_quant.py"], "ALL MATCH")
    if out.strip().splitlines()[-1:] and out.strip().splitlines()[-1].startswith("SKIP"):
        return None, out.strip().splitlines()[-1]
    return ok, out


def heatmap():
    """The Heatmap's columns against this PC's snapshots (tools/verify_heatmap.py). The app not running (GitHub, this
    PC before START.bat) is a SKIP, never a pass."""
    ok, out = run(["tools/verify_heatmap.py"], "ALL MATCH")
    if out.strip().splitlines()[-1:] and out.strip().splitlines()[-1].startswith("SKIP"):
        return None, out.strip().splitlines()[-1]
    return ok, out


def ledger():
    """The levels ledger re-counted from the snapshots its rows name (tools/verify_ledger.py), on this PC's data folder
    (the UNC path, as for tradier: this app's own folder). No ledger here (GitHub, a fresh install) is a SKIP."""
    base = Path("//localhost/C$/Users/justf/AppData/Local/gexsys")
    if os.environ.get("GITHUB_ACTIONS") or not (base / "ledger").is_dir():
        return None, "SKIP no levels ledger on this PC yet"
    return run(["tools/verify_ledger.py", "--root", str(base)], "ALL MATCH")


def main() -> int:
    sys.stdout.reconfigure(errors="replace")          # a failure message with an unusual character must still print
    quick = "--quick" in sys.argv
    if "--local" in sys.argv:
        os.environ.update(local_env(dict(os.environ)))
    steps = [("tests", lambda: run(["-m", "unittest", "discover", "-s", "tests", "-q"])),
             ("pyflakes", lambda: run(["-m", "pyflakes", *PACKAGES, "tests", "tools"])),
             ("vulture", lambda: run(["-m", "vulture", *PACKAGES, "--min-confidence", "80"])),
             ("pricing", lambda: run(["tools/pricing_stress.py"], "ALL PRICING CHECKS PASS"))]
    if not quick:
        steps += [("math", lambda: run(["tools/verify_math.py"], "ALL MATCH")),
                  ("smile", lambda: run(["tools/verify_smile.py", "synthetic"], "ALL MATCH")),
                  ("audit", lambda: run(["-m", "gexsys", "audit"], "0 failed")),
                  ("track", lambda: run(["tools/verify_track.py"], "ALL MATCH")),
                  ("livevol", livevol),
                  ("tradier", tradier),
                  ("quant", quant),
                  ("heatmap", heatmap),
                  ("ledger", ledger),
                  ("site", site)]
    only = next((a.split("=", 1)[1].split(",") for a in sys.argv if a.startswith("--only=")), None)
    if only:
        unknown = [n for n in only if n not in {name for name, _ in steps}]
        if unknown:
            print("FAILED: no such step: " + ", ".join(unknown) + (" (--quick drops the live steps)" if quick else ""))
            return 1
        steps = [s for s in steps if s[0] in only]
    failed, skipped = [], []
    for name, fn in steps:
        t = time.time()
        ok, out = fn()
        tail = "\n".join(out.splitlines()[-4 if ok else -40:])
        print(f"\n=== {name}: {'SKIP' if ok is None else 'PASS' if ok else 'FAIL'} ({time.time() - t:.0f}s)\n{tail}")
        if ok is None:
            skipped.append(name)
        elif not ok:
            failed.append(name)
        if name == "audit" and ok and "[FAIL]" in out:
            failed.append(name)
    print("\n" + ("ALL CHECKS PASS" if not failed else "FAILED: " + ", ".join(failed))
          + (f" (skipped, not passed: {', '.join(skipped)})" if skipped else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
