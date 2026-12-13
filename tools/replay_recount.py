"""The independent Tradier recount on today's code, from a saved session (owner, 13 Dec 2026: "make sure that tradier
recount passes since it hasn't passed in 5 days").

    python tools/replay_recount.py [--day 20261207] [--every 10] [--market NQ|ES|both] [--base <folder>]

Without --day: the newest day whose saved responses hold a regular-session pass (tools/check.py runs it so when the
newest live pass is older than the current rules, with --every 1000: the day's first and last pass).

tools/verify_tradier.py recounts the newest session pass the app saved. A pass saved before the last rule change was
made by older code and is never rewritten, so it is a SKIP; after 8 Dec the key was refused for three sessions, so no
pass had been recounted on the current rules. This tool makes passes with the current code from saved responses and
recounts each one:
  1. the saved responses of the day are served back to the real Tradier provider (gexsys/providers/tradier_replay.py:
     nothing is fetched, no key is read, nothing is written to the raw store), failed answers as the HTTP errors they
     were (faithful=True): a pass the live app could not make (its index chain call failed) is "no levels", not a
     mismatch, and a failed ETF call leaves the ETF out on both sides, as the live app did;
  2. each chosen pass runs through gexsys.pipeline.run_once, the app's own cycle, into a temporary snapshot store;
  3. tools/verify_tradier.py (its own math, none of the engine's) recounts that snapshot from the same raw responses,
     with its fixed tolerances. --any-age is right here: the snapshot is the current code's, whatever day it priced.
Every pass in the regular session is eligible; --every n takes every n-th, plus the day's last. Prints one line per
pass and "ALL MATCH (n passes)" when every recount matches; exit 1 on any mismatch, 2 when nothing could be checked.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gexsys import config as gconfig, marketcal, pipeline  # noqa: E402
from gexsys.providers import tradier  # noqa: E402
from gexsys.providers.tradier_replay import Opener, load  # noqa: E402
from gexsys.storage import SnapshotStore  # noqa: E402

MARKETS = {"NQ": ("NDX", "free_nq.json"), "ES": ("SPX", "free_es.json")}


class _NoWait:
    def wait(self):
        return None


def session_day(raw_root: Path, sym: str = "NDX") -> tuple:
    """(day, calls, starts) of the newest day folder with a regular-session pass that Tradier answered, or None. File
    names start with the ET time of the call, so days with no call in session hours are passed over unread."""
    folder = raw_root / sym
    days = sorted((d for d in os.listdir(folder) if d.isdigit()), reverse=True) if folder.is_dir() else []
    for d in days:
        if not any("093000" <= f[:6] <= "160000" for f in os.listdir(folder / d) if f.endswith(".gz")):
            continue
        calls, starts = load(folder / d)
        if any(s.split(",")[0] == sym and marketcal.session_state(t) == "RTH" for t, s in starts):
            return d, calls, starts
    return None


def passes(starts: list, every: int) -> list:
    """Every n-th pass start in the regular session, plus the last one."""
    rth = [t for t in starts if marketcal.session_state(t) == "RTH"]
    pick = rth[::max(1, every)]
    if rth and rth[-1] not in pick:
        pick.append(rth[-1])
    return pick


def one(market: str, raw_root: Path, calls: dict, t0: datetime, t1: datetime) -> tuple[bool | None, str]:
    """(True: ALL MATCH, False: a mismatch or a failure, None: the app made no levels from this pass, as it did live)."""
    sym, cfg_name = MARKETS[market]
    cfg = gconfig.load(ROOT / "configs" / cfg_name)
    p = tradier.TradierProvider(token="replay", opener=Opener(calls, t0, t1, faithful=True), clock=t0.timestamp,
                                limiter=_NoWait())
    p.sleep = lambda s: None                    # a retry of a failed call: no wait in a replay
    with tempfile.TemporaryDirectory(prefix="replay_recount_") as tmp:
        store = SnapshotStore(str(Path(tmp) / "snapshots"))
        try:
            pipeline.run_once(cfg, p, store=store, futures_ref=(None, None))   # no futures mapping: none is recounted
        except tradier.ProviderUnavailable as e:  # the live app met the same failed answer: it made no levels either
            return None, f"SKIP no levels: {e}"
        except Exception as e:                    # noqa: BLE001 - a pass that cannot be rebuilt is a failure, shown
            return False, f"could not rebuild: {type(e).__name__}: {e}"
        out = subprocess.run([sys.executable, str(ROOT / "tools" / "verify_tradier.py"), "--market", market,
                              "--any-age", "--base", tmp, "--raw", str(raw_root)],
                             capture_output=True, text=True, encoding="utf-8")
    text = out.stdout.strip()
    if out.returncode not in (0, 1):                       # the recount itself failed: show why, never a bare line
        text += "\ncould not recount: " + (out.stderr.strip().splitlines() or ["no output"])[-1]
    return out.returncode == 0 and "ALL MATCH" in text, text


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--day", help="ET day folder, YYYYMMDD (default: the newest with a session pass)")
    ap.add_argument("--every", type=int, default=10)
    ap.add_argument("--market", default="both", choices=("NQ", "ES", "both"))
    ap.add_argument("--base", default=r"\\localhost\C$\Users\justf\AppData\Local\gexsys")
    a = ap.parse_args(argv)
    raw_root = Path(a.base) / "tradier_raw"
    ok_n, bad, none = 0, 0, 0
    for m in (("NQ", "ES") if a.market == "both" else (a.market,)):
        sym = MARKETS[m][0]
        if a.day:
            folder = raw_root / sym / a.day
            if not folder.is_dir():
                print(f"SKIP {m}: no saved responses in {folder}")
                continue
            day, (calls, starts) = a.day, load(folder)
        else:
            found = session_day(raw_root, sym)
            if not found:
                print(f"SKIP {m}: no saved session pass in {raw_root / sym}")
                continue
            day, calls, starts = found
        all_starts = [t for t, s in starts if s.split(",")[0] == sym]
        chosen = passes(all_starts, a.every)
        print(f"{m} {day}: {len(chosen)} of {sum(marketcal.session_state(t) == 'RTH' for t in all_starts)} session passes")
        for t0 in chosen:
            i = all_starts.index(t0)
            t1 = all_starts[i + 1] if i + 1 < len(all_starts) else datetime.max.replace(tzinfo=timezone.utc)
            good, text = one(m, raw_root, calls, t0, t1)
            et = t0.astimezone(marketcal.NY).strftime("%I:%M:%S %p ET").lstrip("0")
            detail = " | ".join(l.strip() for l in text.splitlines() if l.strip().startswith(("OK", "FAIL", "SKIP", "could")))
            print(f"  {'NO PASS ' if good is None else 'MATCH   ' if good else 'MISMATCH'} {et}  {detail}")
            ok_n += good is True
            bad += good is False
            none += good is None
    also = f"; {none} with no levels, as live (a failed index chain call)" if none else ""
    if bad:
        print(f"{bad} MISMATCH(ES), {ok_n} match{also}")
        return 1
    if not ok_n:
        print("NOTHING TO CHECK" + also)
        return 2
    print(f"ALL MATCH ({ok_n} passes{also})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
