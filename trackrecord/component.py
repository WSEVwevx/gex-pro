"""The track record component.

Same shape as every GEX PRO component (see gexpro/components.py):
  routes()                    /api/trackrecord: every graded session, summary statistics, the historical backtest
  start() / stop()            a background check every 10 minutes that freezes and grades sessions
  build_static(data, state)   trackrecord.json for the hosted site (sessions kept in $GEXPRO_TRACK_DIR,
                              else state/trackrecord; the GitHub workflow keeps that folder in a git branch;
                              the recomputable backtest is cached in state/trackrecord-cache)

Inputs from the app shell:
  pre_open(session_date) -> {market: levels or None}   the last calculation timestamped before that
                                                       session's 09:30 ET open (see gexpro/context.py)
  is_trading_day(date), session_close(date) -> datetime (ET, early closes included)

Each session is one file, sessions/YYYY-MM-DD_MARKET.json. A plan is written once, 30 minutes after
the open (every pre-open snapshot exists by then, even from 15-minute delayed data), and never changed.
It is graded when that session's final bar is available. Sessions the app could not see are kept as
"missed" from the first recorded day on, so gaps are visible rather than quietly skipped.

The record is kept forever, apart from the snapshots (which are pruned after 12 days):
  sessions/*.json   one file per session, never deleted
  pastes/*.txt      the TradingView paste as it stood at each session's 09:30 open (for backtesting), never changed
  minutes/*.json    each graded session's 1-minute futures bars (09:30-16:00), for the level reaction stats
                    (see reactions.py); saved within a few days of the close, as the free source keeps ~30 days
  history.csv       every session in one permanent table, rewritten whenever a session changes
  public copy       the hosted site commits the folder to the repository's track-record branch, so it
                    keeps growing on GitHub while this PC is off; the local app copies in every session
                    it is missing from that public record (mirror(), hourly)
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import threading
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from . import backtest, prices, reactions, weeks
from .score import grade, make_plan, summarize

log = logging.getLogger("trackrecord")


def _tmp(path: Path) -> Path:
    """A temporary file of this process and thread only (as gexsys/atomic.py; this package may not import gexsys):
    a shared "x.tmp" let two writers collide, as the NQ and ES builds did on 1 Dec."""
    return path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
NY = ZoneInfo("America/New_York")
OPEN = reactions.OPEN
FREEZE_AFTER = timedelta(minutes=30)
GIVE_UP = timedelta(days=7)          # no final bar after a week: graded as "no prices"
LOOKBACK_DAYS = 10
MINUTES_KEPT_BY_SOURCE = timedelta(days=28)    # Yahoo serves 1-minute bars for about 30 days
BACKTEST_MAX_AGE = timedelta(hours=20)
MIRROR_URL = "https://wsevwevx.github.io/gex-pro/data/trackrecord.json"      # the public record ($GEXPRO_TRACK_MIRROR)


def host_off(url: str) -> Optional[str]:
    """GEX_OFF_HOSTS, the same contract as feeds/hostswitch.py (a test checks they agree)."""
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    raw = os.environ.get("GEX_OFF_HOSTS")
    if raw is None:                    # unset: api.nasdaq.com and cboe.com are off except on GitHub's servers (as hostswitch)
        raw = "" if os.environ.get("GITHUB_ACTIONS") == "true" else "api.nasdaq.com,cboe.com"
    off = {h.strip().lower() for h in raw.split(",") if h.strip()}
    hit = bool(host) and any(host == h or host.endswith("." + h) for h in off)     # subdomains too (cdn.cboe.com)
    return f"{host} is switched off on this computer (GEX_OFF_HOSTS)" if hit else None


SAME_EVENING_SETTLE = timedelta(minutes=60)
PRE_FIX_SOURCE = "Cboe 1-minute"     # graded on the 15:59 minute bar (until 2026-11-17): its close missed the closing print
HISTORY_COLUMNS = ["session", "market", "status", "data_asof", "frozen_at", "ref", "em", "regime", "zero_gamma", "call_wall",
                   "put_wall", "abs_gamma", "bias", "target", "open", "high", "low", "close", "move_em", "close_in_band",
                   "range_in_band", "call_wall_result", "put_wall_result", "bias_right", "graded_at", "note"]


def _default_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "gexsys" / "trackrecord"


class TrackRecordComponent:
    name = "trackrecord"

    def __init__(self, pre_open: Callable[[date], dict], is_trading_day: Callable[[date], bool],
                 session_close: Callable[[date], datetime], store_dir: Optional[Path] = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc), source=prices,
                 proof_url: Optional[str] = None, missed_why: Optional[Callable[[date, str], Optional[str]]] = None,
                 defer: Optional[Callable[[date], bool]] = None, stopped: Optional[dict] = None):
        # {"after": session, "why": text}: why this record stopped growing, shown while nothing after it is graded
        self.stopped = stopped
        self.missed_why = missed_why                   # (session, market) -> a known reason a day has no plan, or None
        self.defer = defer                             # session -> True while its inputs may still arrive: wait
        self.pre_open, self.is_trading_day, self.session_close, self.clock = pre_open, is_trading_day, session_close, clock
        self.up_since = clock()                        # when this app started: a missed day says if it was down
        self.dir = Path(store_dir) if store_dir else _default_dir()
        self.cache_dir: Optional[Path] = None          # where the (recomputable) backtest is cached; default self.dir
        self.src = source
        self.proof_url = proof_url
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._daily: dict[str, tuple[datetime, dict]] = {}
        # days whose every market has its plan (or "missed") and its paste on disk: nothing left to freeze, so tick
        # skips their pre-open read (it re-read every snapshot of 11 days on each page load: 2.3 s, 8 Dec 2026)
        self._frozen: set = set()

    # ---------------------------------------------------------------- storage
    def _path(self, d: date, market: str) -> Path:
        return self.dir / "sessions" / f"{d.isoformat()}_{market}.json"

    def _paste_path(self, d: date, market: str) -> Path:
        return self.dir / "pastes" / f"{d.isoformat()}_{market}.txt"

    def _minutes_path(self, d: date, market: str) -> Path:
        return self.dir / "minutes" / f"{d.isoformat()}_{market}.json"

    def pastes(self) -> list[dict]:
        """Every saved 9:30 paste, newest first: [{"session", "market", "paste"}]."""
        out = []
        for f in sorted((self.dir / "pastes").glob("*.txt"), reverse=True):
            day, _, m = f.stem.partition("_")
            try:
                out.append({"session": day, "market": m, "paste": f.read_text(encoding="utf-8").strip()})
            except OSError:
                continue
        return out

    def pastes_payload(self) -> dict:
        """The Backtesting page: every day's 9:30 paste, and each week's as one paste (trackrecord/weeks.py)."""
        ps = self.pastes()
        return {"pastes": ps, "weeks": weeks.weeks(ps)}

    def _write(self, path: Path, obj: dict) -> None:
        self._put(path, json.dumps(obj, indent=1))

    @staticmethod
    def _put(path: Path, text: str) -> None:
        """Whole or not at all: these files are only written when missing, so a write cut off by a crash would
        otherwise stay damaged for good."""
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = _tmp(path)
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)

    @staticmethod
    def _put_new(path: Path, text: str) -> bool:
        """_put, only if path does not exist yet, even when another writer makes it at the same moment (a hard link
        fails on an existing name): the cloud pull's graded file (gexpro/cloud_capture.py, gexsys/atomic.py write_new,
        the same rule) is never replaced by a freeze. False when it already existed."""
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = _tmp(path)
        tmp.write_text(text, encoding="utf-8")
        try:
            os.link(tmp, path)
            return True
        except FileExistsError:
            return False
        except OSError:                              # no links on this file system: check, then replace
            if path.exists():
                return False
            tmp.replace(path)
            return True
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    def _read(self, path: Path) -> Optional[dict]:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _missed_why(self, d: date) -> str:
        """Why session d has no plan. Defect 17 (1 Dec): every missed day said the same, while the usual cause (the app
        not running before the open: the PC off, asleep or signed out) is known to the app itself."""
        why = "no GEX PRO calculation from before this session's open was saved"
        if os.environ.get("GITHUB_ACTIONS"):          # each hosted build starts fresh: its start time says nothing
            return why
        up = self.up_since.astimezone(NY)
        if up <= datetime.combine(d, OPEN, NY):
            return why + " (the app was running but had no usable calculation before 9:30 AM ET)"
        if up.date() == d:
            return why + f": the app started at {up.strftime('%I:%M %p').lstrip('0')} ET, after the open (before that the PC was off, asleep or signed out, or the app was closed)"
        return why + f": the app was not running that day (it started {up:%d %b} {up.strftime('%I:%M %p').lstrip('0')} ET)"

    def sessions(self) -> list[dict]:
        out = [s for s in map(self._read, sorted((self.dir / "sessions").glob("*.json"))) if s]
        return sorted(self._official_closes(out), key=lambda s: (s["session"], s["market"]), reverse=True)

    def _official_closes(self, ss: list[dict]) -> list[dict]:
        """Until 2026-11-17 a session graded the same evening took its close from the 15:59 minute bar, which misses
        the closing print (NQ up to 55 points off). Graded files are never rewritten, so each such session is
        regraded here on the official close, which the record itself holds: the next session's plan was frozen from
        Cboe's index level before that session's open, and before the open the index level is the previous official
        close (it matched Yahoo's daily close on all 34 sessions checked). The original outcome is kept in
        s["correction"]; a session whose next plan is not frozen yet keeps its recorded close until it is."""
        plans = {(s["session"], s["market"]): s["plan"] for s in ss if s.get("plan")}
        out = []
        for s in ss:
            o = s.get("outcome") or {}
            if s.get("status") == "graded" and o.get("source") == PRE_FIX_SOURCE:
                d = nxt = date.fromisoformat(s["session"])
                for _ in range(10):
                    nxt += timedelta(days=1)
                    if self.is_trading_day(nxt):
                        break
                p = plans.get((nxt.isoformat(), s["market"])) or {}
                try:
                    asof = datetime.fromisoformat(p["asof"])
                    pre_open = self.session_close(d) < asof < datetime.combine(nxt, OPEN, NY) and p.get("underlying") == s["plan"].get("underlying")
                except (KeyError, TypeError, ValueError):
                    pre_open = False
                if pre_open and abs(p["ref"] - o["close"]) >= 0.005:
                    c = p["ref"]
                    bar = {"open": o["open"], "high": max(o["high"], c), "low": min(o["low"], c), "close": c,
                           "source": "Cboe 1-minute, official close from the next pre-open"}
                    s = dict(s, outcome=grade(s["plan"], bar),
                             correction={"recorded": o["close"], "official": c, "from": f"{nxt.isoformat()} plan reference", "original": o})
            out.append(s)
        return out

    # ---------------------------------------------------------------- the permanent table
    @staticmethod
    def _wall(w) -> str:
        return "" if not w else "held" if w.get("held") else "broke" if w.get("touched") else "not reached"

    def history_rows(self) -> list[list]:
        rows = []
        for s in sorted(self.sessions(), key=lambda s: (s["session"], s["market"])):
            p, o = s.get("plan") or {}, s.get("outcome") or {}
            yn = lambda v: "" if v is None else ("yes" if v else "no")
            rows.append([s["session"], s["market"], s.get("status", ""), p.get("asof", ""), p.get("frozen_at", ""), p.get("ref", ""),
                         p.get("em", ""), p.get("regime", ""), p.get("zg", ""), p.get("cw", ""), p.get("pw", ""), p.get("ag", ""),
                         p.get("bias", ""), p.get("target", ""), o.get("open", ""), o.get("high", ""), o.get("low", ""), o.get("close", ""),
                         o.get("move_em", ""), yn(o.get("em_close")), yn(o.get("em_range")), self._wall(o.get("cw")), self._wall(o.get("pw")),
                         yn(o.get("bias_hit")), s.get("graded_at", ""),
                         s.get("why") or (f"close corrected from {s['correction']['recorded']} (3:59 PM minute bar) to the official {s['correction']['official']}"
                                          if s.get("correction") else "")])
        return rows

    def write_history(self) -> Path:
        """history.csv: every session ever recorded, oldest first (opens in Excel / Google Sheets)."""
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(HISTORY_COLUMNS)
        w.writerows(self.history_rows())
        path = self.dir / "history.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists() or path.read_text(encoding="utf-8") != buf.getvalue():
            tmp = _tmp(path)
            tmp.write_text(buf.getvalue(), encoding="utf-8")
            tmp.replace(path)
        return path

    # ---------------------------------------------------------------- copy in what the public record has
    def mirror(self, url: Optional[str] = None, fetch: Optional[Callable[[str], bytes]] = None) -> list[str]:
        """Copy sessions from the public record (the hosted site, which runs on GitHub while this PC is
        off). A session this app already graded is never replaced; a missing, missed, pending or
        no-prices one takes the public version. Returns what was copied."""
        url = url or os.environ.get("GEXPRO_TRACK_MIRROR") or MIRROR_URL
        if not url or url == "off":
            return []
        def get(u):
            why = host_off(u)
            if why:
                raise OSError(why)
            req = urllib.request.Request(u, headers={"User-Agent": "GEX PRO track record"})
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.read()
        try:
            remote = json.loads((fetch or get)(url)).get("sessions") or []
        except Exception as e:
            log.warning("track record mirror %s failed: %s", url, e)
            return []
        copied = []
        with self._lock:
            for s in remote:
                if isinstance(s, dict) and isinstance(s.get("correction"), dict):
                    s = {k: v for k, v in s.items() if k != "correction"} | {"outcome": s["correction"].get("original")}
                try:
                    d, m = date.fromisoformat(s["session"]), s["market"]
                except (KeyError, ValueError, TypeError):
                    continue
                path = self._path(d, m)
                mine = self._read(path) if path.exists() else None
                if mine and mine.get("status") == "graded":
                    continue
                if mine and s.get("status") not in ("graded", "pending"):
                    continue                                    # a public miss never replaces anything here
                if mine and mine.get("status") == s.get("status") and mine.get("plan") == s.get("plan"):
                    continue
                self._write(path, dict(s, mirrored_from=url))
                copied.append(f"{d}_{m} {s.get('status')}")
        try:
            for x in json.loads((fetch or get)(url.replace("trackrecord.json", "pastes.json"))).get("pastes") or []:
                d, m, text = date.fromisoformat(x["session"]), str(x["market"]), str(x["paste"])
                if m.isalnum() and text.startswith("GEX1;") and not self._paste_path(d, m).exists():
                    self._put(self._paste_path(d, m), text)
                    copied.append(f"{d}_{m} paste")
        except Exception as e:
            log.warning("track record pastes mirror failed: %s", e)
        if copied:
            self.write_history()
        return copied

    def _started(self) -> Optional[str]:
        firsts = [s["session"] for s in self.sessions() if s.get("plan")]
        return min(firsts) if firsts else None

    # ---------------------------------------------------------------- prices
    def _daily_bars(self, underlying: str, now: datetime, fresh_after: Optional[datetime] = None) -> dict:
        """Cached 30 minutes; refetched when the cached copy is older than fresh_after (a partial day's bar)."""
        got = self._daily.get(underlying)
        if not got or now - got[0] > timedelta(minutes=30) or (fresh_after and got[0] < fresh_after):
            got = (now, self.src.daily(underlying, since=now.astimezone(NY).date() - timedelta(days=30)))
            self._daily[underlying] = got
        return got[1]

    def session_bar(self, underlying: str, d: date, now: datetime) -> Optional[dict]:
        """The final open/high/low/close of session d, or None while it is not final yet."""
        close = self.session_close(d)
        # the daily bar is final once the closing print is in it: give the same evening an hour (the 15:59 minute bar
        # missed the closing print by up to 55 NQ points on 2026-11-17), a later day the usual 20 minutes
        settle = SAME_EVENING_SETTLE if now.astimezone(NY).date() == d else timedelta(minutes=20)
        if now < close + settle:
            return None
        return self._daily_bars(underlying, now, fresh_after=close + settle).get(d.isoformat())

    # ---------------------------------------------------------------- freezing and grading
    def tick(self) -> list[str]:
        """Freeze every plan that is due, grade every plan whose session is final. Returns what changed."""
        changed = []
        with self._lock:
            now = self.clock()
            today = now.astimezone(NY).date()
            started = self._started()
            for back in range(LOOKBACK_DAYS, -1, -1):
                d = today - timedelta(days=back)
                if d in self._frozen or not self.is_trading_day(d) or now < datetime.combine(d, OPEN, NY) + FREEZE_AFTER:
                    continue
                if self.defer and self.defer(d):         # neither frozen nor missed yet: its inputs are on their way
                    continue
                ins = self._pre_open(d) or {}
                for m, inp in ins.items():
                    if inp and inp.get("paste") and not self._paste_path(d, m).exists():
                        self._put(self._paste_path(d, m), inp["paste"])
                        changed.append(f"{d}_{m} paste")
                    p = self._path(d, m)
                    if p.exists():
                        continue
                    plan = make_plan(inp, d.isoformat(), now.isoformat()) if inp else None
                    # a new file only: the cloud pull may have put a graded one there a moment ago (never over it)
                    if plan:
                        if self._put_new(p, json.dumps({"session": d.isoformat(), "market": m, "status": "pending",
                                                           "plan": plan, "outcome": None}, indent=1)):
                            changed.append(f"{d}_{m} frozen")
                    elif started and d.isoformat() > started:
                        why = (self.missed_why(d, m) if self.missed_why else None) or self._missed_why(d)
                        if self._put_new(p, json.dumps({"session": d.isoformat(), "market": m, "status": "missed",
                                                           "plan": None, "outcome": None, "why": why}, indent=1)):
                            changed.append(f"{d}_{m} missed")
                if ins and all(self._path(d, m).exists() and (not (inp or {}).get("paste") or self._paste_path(d, m).exists())
                               for m, inp in ins.items()):
                    self._frozen.add(d)
            for s in self.sessions():
                if s.get("status") != "pending":
                    continue
                d = date.fromisoformat(s["session"])
                bar = self.session_bar(s["plan"].get("underlying") or "", d, now)
                if bar:
                    s.update(status="graded", outcome=grade(s["plan"], bar), graded_at=now.isoformat())
                elif now > self.session_close(d) + GIVE_UP:
                    s.update(status="no_prices", why="no final price bar found for this session")
                else:
                    continue
                self._write(self._path(d, s["market"]), s)
                changed.append(f"{d}_{s['market']} {s['status']}")
            if changed or not (self.dir / "history.csv").exists():
                self.write_history()
        changed += self.save_minutes()
        return changed

    # ---------------------------------------------------------------- level reactions
    def save_minutes(self) -> list[str]:
        """Save the 1-minute futures bars of every graded session that has none yet, while the free source
        still has them (it keeps about 30 days). One try per session per hour; a failure just waits."""
        now, done = self.clock(), []
        tried = getattr(self, "_minutes_tried", {})
        self._minutes_tried = tried
        for s in self.sessions():
            if s.get("status") != "graded" or s["market"] not in reactions.FUTURES:
                continue
            d = date.fromisoformat(s["session"])
            path = self._minutes_path(d, s["market"])
            key = path.name
            if path.exists() or not hasattr(self.src, "minutes") or now.timestamp() - tried.get(key, 0) < 3600:
                continue
            tried[key] = now.timestamp()
            try:
                rec = self.src.minutes(s, recent=now - datetime.combine(d, OPEN, NY) <= MINUTES_KEPT_BY_SOURCE,
                                       end=reactions.session_minutes(self.session_close(d)))
            except Exception as e:
                log.warning("1-minute bars for %s failed: %s", key, e)
                continue
            if rec and len(rec.get("bars") or []) >= 0.75 * rec.get("close_min", 390):   # a full session (early closes included); records saved before close_min existed are full 390-minute days
                self._put(path, json.dumps(rec, separators=(",", ":")))
                done.append(f"{d}_{s['market']} minutes")
        return done

    def reaction_stats(self) -> Optional[dict]:
        """The level reaction study over every saved session (cached until a session is added)."""
        files = sorted((self.dir / "minutes").glob("*.json"))
        sig = [f.name for f in files] + [f.name for f in sorted((self.dir / "pastes").glob("*.txt"))]
        if getattr(self, "_rx", None) and self._rx[0] == sig:
            return self._rx[1]
        recs, levels = [], {}
        plans = {(s["session"], s["market"]): s["plan"] for s in self.sessions() if s.get("plan")}
        for f in files:
            rec = self._read(f)
            key = (rec or {}).get("session"), (rec or {}).get("market")
            if not rec or key not in plans:
                continue
            pp = self._paste_path(date.fromisoformat(key[0]), key[1])
            recs.append(rec)
            levels[key] = reactions.session_levels(plans[key], pp.read_text(encoding="utf-8") if pp.exists() else None)
        out = reactions.summarize(reactions.observations(recs, levels)) if recs else None
        if out:                                                 # how far back each kind of level goes
            out["since"] = min(r["session"] for r in recs)
            full = [r["session"] for r in recs if self._paste_path(date.fromisoformat(r["session"]), r["market"]).exists()]
            out["full_since"] = min(full) if full else None
        self._rx = (sig, out)
        return out

    def _pre_open(self, d: date) -> dict:
        try:
            return self.pre_open(d)
        except Exception:
            log.exception("pre-open levels for %s failed", d)
            return {}

    # ---------------------------------------------------------------- backtest (rebuilt about once a day)
    def backtest(self) -> dict:
        path = (self.cache_dir or self.dir) / "backtest.json"
        cached = self._read(path)
        now = self.clock()
        if cached and "strategy_lab" not in cached and all("levels" in m for m in cached["markets"].values()) and now - datetime.fromisoformat(cached["built"]) < BACKTEST_MAX_AGE:
            return cached                                       # (an old cache that still holds the removed strategy lab is rebuilt)
        today = now.astimezone(NY).date()
        final = today.isoformat() if now >= self.session_close(today) + timedelta(minutes=20) else (today - timedelta(days=1)).isoformat()
        out = {"built": now.isoformat(), "markets": {}}
        for market, und in (("ES", "SPX"), ("NQ", "NDX")):
            try:
                bars = self.src.daily(und, since=date(1990, 1, 1))
                vol = self.src.vol_index(und)
                r = backtest.run(und, prices.VOL_INDEX[und], bars, vol, until=final) if bars and vol else None
            except Exception:
                log.exception("backtest %s failed", und)
                r = None
            if r:
                out["markets"][market] = r
        if not out["markets"] and cached:
            return cached                                       # keep the last good backtest when sources fail
        if out["markets"]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
        return out

    def payload(self) -> dict:
        ss = self.sessions()
        graded = [s for s in ss if s.get("status") == "graded"]
        markets = sorted({s["market"] for s in ss})
        bt = self.backtest()
        stats = {m: summarize([s for s in graded if s["market"] == m]) for m in markets}
        stats["ALL"] = summarize(graded)
        for m, st in stats.items():                             # what plain price levels score at the walls' distances
            st["walls_held"]["baseline"] = backtest.wall_baseline([s for s in graded if m == "ALL" or s["market"] == m], bt.get("markets") or {})
        return {"now": self.clock().isoformat(), "started": self._started(), "proof_url": self.proof_url,
                "rules": {"touch_em": 0.05, "min_sample": 20, "freeze": "levels from the last calculation timestamped before 9:30 AM ET"},
                "stats": stats, "sessions": ss, "backtest": bt, "reactions": self.reaction_stats(),
                "stopped": self._stopped(graded)}

    def _stopped(self, graded: list) -> Optional[dict]:
        """Why the record stopped, with its newest graded session, while no session after `after` is graded."""
        st = self.stopped
        if not st or any(s["session"] > st["after"] for s in graded):
            return None
        return {"why": st["why"], "through": max((s["session"] for s in graded), default=None)}

    def sources(self) -> list:
        """The Data health page's row: sessions still waiting for a final price 3 hours after the close, or
        given up on (no_prices) in the last 10 days."""
        now = self.clock()
        ss = self.sessions()
        waiting = [s for s in ss if s.get("status") == "pending"
                   and now > self.session_close(date.fromisoformat(s["session"])) + timedelta(hours=3)]
        recent = (now - timedelta(days=10)).date().isoformat()
        lost = [s for s in ss if s.get("status") == "no_prices" and s["session"] >= recent]
        graded = [s["graded_at"] for s in ss if s.get("graded_at")]
        why = ([f"{len(waiting)} session(s) past the close still waiting for a final price"] if waiting else []) + \
              ([f"{len(lost)} session(s) could not be graded: no final price was found"] if lost else [])
        # nothing graded lately because no plan was saved, not because prices failed: said, so "worked 7 days ago"
        # never reads as a working source with nothing to explain (hosted sweep, 27 Nov 2026)
        last = max((s["session"] for s in ss if s.get("graded_at")), default="")
        missed = sorted({s["session"] for s in ss if s.get("status") == "missed" and s["session"] > last})
        detail = (f"nothing to grade since {last}: {len(missed)} session(s) after it have no plan "
                  f"({missed[0]} to {missed[-1]})") if missed and last else None
        return [{"name": "Closing prices for grading", "provider": "Yahoo Finance (daily)",
                 "pages": ["Track record"], "last_ok": max(graded, default=None), "error": "; ".join(why) or None,
                 "detail": detail,
                 # sessions with no plan to grade are a gap in the record, not a working source: amber, not green
                 "note": detail}]

    # ---------------------------------------------------------------- component contract
    def routes(self) -> dict:
        def get(q):
            self.tick()
            return 200, self.payload()
        return {"/api/trackrecord": get, "/api/pastes": lambda q: (200, self.pastes_payload())}

    def start(self) -> None:
        def loop():
            last_mirror = 0.0
            while not self._stop.is_set():
                try:
                    if datetime.now(timezone.utc).timestamp() - last_mirror > 3600:
                        last_mirror = datetime.now(timezone.utc).timestamp()
                        self.mirror()
                    self.tick()
                    self.backtest()
                except Exception:
                    log.exception("track record check failed")
                self._stop.wait(600)
        self._thread = threading.Thread(target=loop, daemon=True, name="trackrecord")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def build_static(self, data: Path, state: Path) -> dict:
        self.dir = Path(os.environ.get("GEXPRO_TRACK_DIR") or state / "trackrecord")
        self.cache_dir = state / "trackrecord-cache"      # kept by the workflow's cache, not in the git branch
        repo = os.environ.get("GITHUB_REPOSITORY")
        if repo and not self.proof_url:
            self.proof_url = f"https://github.com/{repo}/commits/track-record"
        self.tick()
        data.mkdir(parents=True, exist_ok=True)
        p = self.payload()
        (data / "trackrecord.json").write_text(json.dumps(p), encoding="utf-8")
        (data / "pastes.json").write_text(json.dumps(self.pastes_payload()), encoding="utf-8")
        return {}
