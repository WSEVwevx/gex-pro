"""The public OCC estimate record's backfill (notes edge.md 0b; the owner, 4 Dec 2026: "github can grade the public
estimate if thats needed"): the sessions from 25 Nov 2026, rebuilt from the `archive` branch.

The record itself (trackrecord/occ_series.py OccPublicRecord) is written by the hosted build on GitHub. Before its first
tick it asks this module for every trading day from FIRST to the newest archived day that has no session file yet, so a
morning is never frozen from the build's own snapshots and the archive at once (two provenances). Per day and market:

  plan     from the archived {M}-open-estimate.json, the same plan_input and Bias as a live freeze
           (gexpro/context.py), labelled rebuilt {"from": "archive open-estimate", "late": true}; a snapshot outside
           the live pre-open window (after the previous close, before 09:30 ET) or not in the series gives no plan
  paste    built as context.open_paste builds it, from the same snapshot; its H (prior sessions' closing levels) from
           the archive's own snapshots of those sessions, by session.prior_levels' rule (the last one from the open to
           20 minutes after the close); which files it used is kept in plan.rebuilt.h_from
  bars     the archive's 1-minute futures bars for the cash session, for the level-reaction record

In the series ("occ+vix"): a snapshot whose chain is "occ+vix", or, before the chain key existed (25 and 27 Nov), one
with no chain, source "occ+vix" and the backup flag. Never the smile estimate (chain "occ+lse", or a "smile" field):
its vols are local only. Estimate summaries keep one call and one put level (gexsys/pipeline.py backup_trim), so this
series' pastes carry C1 and P1 only."""
from __future__ import annotations

import json
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from gexsys import bias, export, marketcal, session

from . import rules
from .context import plan_input

ROOT = Path(__file__).resolve().parents[1]
FIRST = "2026-11-25"           # the first archived OCC estimate; 23-24 Nov have no archived snapshot
SERIES = "occ+vix"
MARKETS = ("NQ", "ES")
PRIOR_KINDS = ("close-estimate", "midday-estimate", "close", "midday")      # snapshots from inside a session
FROM = "archive open-estimate"


def in_series(s: Optional[dict]) -> bool:
    if not s or s.get("smile") or s.get("chain") == "occ+lse":
        return False
    if "chain" in s:
        return s["chain"] == SERIES
    return s.get("source") == SERIES and bool(s.get("backup"))


def early_close(d: date) -> bool:
    return d in marketcal.early_closes(d.year)


class ArchiveBranch:
    """The `archive` branch as git holds it (origin/archive after a fetch); ref may be any branch-ish, for tests."""

    def __init__(self, cwd: Path = ROOT, ref: str = "origin/archive"):
        self.cwd, self.ref = cwd, ref

    def _git(self, *a: str) -> bytes:
        r = subprocess.run(["git", *a], cwd=self.cwd, capture_output=True, timeout=120)
        if r.returncode != 0:
            raise OSError(r.stderr.decode("utf-8", "replace").strip()[:300] or f"git {a[0]} failed")
        return r.stdout

    def fetch(self) -> None:
        self._git("fetch", "-q", "origin", "+refs/heads/archive:refs/remotes/origin/archive")

    def days(self) -> list[str]:
        try:
            return sorted(self._git("ls-tree", "--name-only", f"{self.ref}:days").decode().split())
        except OSError:
            return []

    def json(self, d: date, name: str) -> Optional[dict]:
        try:
            return json.loads(self._git("show", f"{self.ref}:days/{d.isoformat()}/{name}"))
        except (OSError, ValueError):
            return None


def _window_ok(s: dict, d: date) -> bool:
    """The live pre-open rule (context._before_open): after the previous trading day's close, in the 30 hours before
    09:30 ET, with a daily expected move."""
    o = marketcal.rth_open_dt(d)
    lo = max(o - timedelta(hours=30), marketcal.rth_close_dt(marketcal.previous_trading_day(d)))
    try:
        t = datetime.fromisoformat(s["asof"])
    except (KeyError, TypeError, ValueError):
        return False
    em = ((s.get("extras") or {}).get("expected_move") or {}).get("daily_points")
    return lo <= t < o and s.get("status") != "UNAVAILABLE" and bool(em)


def prior(arc, market: str, d: date, n: int = 5) -> tuple[list, list[str]]:
    """session.prior_levels' answer for d's open, from archived snapshots only: [(day, {"ZG","CW","PW"})] newest
    first, and the files used."""
    out, used, day = [], [], d
    for _ in range(16):
        if len(out) >= n:
            break
        day -= timedelta(days=1)
        if not marketcal.is_trading_day(day):
            continue
        lo, hi = marketcal.rth_open_dt(day), marketcal.rth_close_dt(day) + timedelta(minutes=20)
        best = None
        for k in PRIOR_KINDS:
            x = arc.json(day, f"{market}-{k}.json")
            if not x or x.get("status") == "UNAVAILABLE" or x.get("chain") == "occ+lse" or x.get("smile"):
                continue
            try:
                t = datetime.fromisoformat(x["asof"])
            except (KeyError, TypeError, ValueError):
                continue
            if lo <= t <= hi and (best is None or t > best[0]):
                best = (t, k, x)
        if best:
            lv = session.key_levels(best[2])
            keep = {k: lv[k] for k in ("ZG", "CW", "PW") if lv.get(k) is not None}
            if keep:
                out.append((day, keep))
                used.append(f"{day.isoformat()} {best[1]}")
    return out, used


def paste(s: dict, market: str, cfg, d: date, prior_levels: list) -> Optional[str]:
    """context.open_paste's text for snapshot s, with the given prior levels."""
    try:
        p = export.pine_payload(s, market, cfg.source, cfg.method, provider=s.get("provider", ""))
    except (KeyError, TypeError, ValueError):
        return None
    return export.add_tokens(p, {"bt": f"{d:%Y%m%d}", "H": session.history_token(prior_levels)})


def entry(arc, market: str, cfg, d: date, now: datetime) -> dict:
    """{"session", "market", "inp" (plan input or None), "why" (when None), "bars", "early_close"} for one session."""
    out = {"session": d.isoformat(), "market": market, "inp": None, "bars": None, "early_close": early_close(d)}
    s = arc.json(d, f"{market}-open-estimate.json")
    if not s:
        return dict(out, why="no OCC estimate was archived before this session's open")
    if not in_series(s):
        return dict(out, why="the archived pre-open snapshot is not the occ+vix estimate")
    if not _window_ok(s, d):
        return dict(out, why="the archived pre-open snapshot is outside the plan's pre-open window")
    open_ = marketcal.rth_open_dt(d)
    pl, used = prior(arc, market, d)
    inp = plan_input(market, s, bias.compute(s, open_ - timedelta(minutes=1)))
    inp.update(chain=SERIES, early_close=out["early_close"], paste=paste(s, market, cfg, d, pl),
               rebuilt={"from": FROM, "built_at": now.isoformat(), "late": True, "snapshot_asof": s["asof"], "h_from": used})
    raw = arc.json(d, f"{market}F-1m.json")
    bars = rules.rth_bars(raw, d) if raw and raw.get("bars") else None
    return dict(out, inp=inp, bars=bars)


def entries(configs, have: set[str], now: Optional[datetime] = None, arc=None) -> list[dict]:
    """Every session from FIRST to the newest archived day that has no file yet (`have`: "YYYY-MM-DD_M" names).
    configs: the gex market configs (each gives the paste's source and method); the configs, not the workers, so the
    backfill does not depend on this build's own refresh having run."""
    now = now or datetime.now(timezone.utc)
    if arc is None:
        arc = ArchiveBranch()
        arc.fetch()
    days = [x for x in arc.days() if x >= FIRST]
    if not days:
        return []
    cfgs = {c.market: c for c in configs}
    out, d, last = [], date.fromisoformat(FIRST), date.fromisoformat(days[-1])
    while d <= last:
        if marketcal.is_trading_day(d):
            for m in MARKETS:
                if f"{d.isoformat()}_{m}" not in have and m in cfgs:
                    out.append(entry(arc, m, cfgs[m], d, now))
        d += timedelta(days=1)
    return out


# ---------------------------------------------------------------- the local copy (read-only)
def copy_branch(dest: Path, branch: str = "track-record", prefix: str = "occ/", read=None) -> dict:
    """Copy the public record's occ/ folder from git (a fetch, then one read) into dest, this PC's read-only mirror.
    Returns {"files", "changed", "newest"}. read: reaction_lab.read_branch's stand-in, for tests."""
    from . import reaction_lab
    got = (read or reaction_lab.read_branch)(f"origin/{branch}", want=lambda f: f.startswith(prefix))
    if not got:
        raise OSError(f"no {prefix} files on {branch} (fetch failed, or the record has not been written yet)")
    changed = 0
    for f, b in got.items():
        p = dest / f[len(prefix):]
        try:
            if p.read_bytes() == b:
                continue
        except OSError:
            pass
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_bytes(b)
        tmp.replace(p)
        changed += 1
    names = [f.split("/")[-1][:10] for f in got if f.startswith(prefix + "sessions/")]
    return {"files": len(got), "changed": changed, "newest": max(names, default=None)}
