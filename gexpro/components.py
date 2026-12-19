"""The component contract, and the list of components INTRAQ runs.

A component is any object with:
  name                         short id, e.g. "gex"
  routes() -> {path: handler}  website endpoints it owns; handler(query) -> (status, body), where query
                               is urllib's parse_qs dict and body is a dict/list (sent as JSON) or a str
                               (sent as text). Two components may never claim the same path.
  start() / stop()             begin / end any background work (called by `serve`)
  build_static(data, state)    write its files for the hosted site into `data`; `state` is a folder
                               kept between hosted builds. Returns a dict of status rows (may be empty).

To add a feature: make a new package (independent of the others), give it a component with these
four parts, add it to `default_components` below, and give the website a page that reads its
endpoints (or data/*.json files on the hosted site).
"""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone
from typing import Protocol

from briefings.component import BriefingsComponent
from feeds.component import FeedsComponent
from gexsys import marketcal, publish
from gexsys.component import GexComponent
from trackrecord.component import TrackRecordComponent
from trackrecord.occ_series import OccMirror, OccPublicRecord
from trackrecord.smile_series import SmileTrackRecord
from trackrecord.tradier_series import HOLD, OCC_GRADE_URL, TradierTrackRecord, rebuilt as tradier_rebuilt

from .about import AboutComponent
from .archive import ArchiveComponent
from .catchup import CatchUpComponent
from . import occ_seed
from .context import estimates_only, pre_open, snapshot, snapshot_before_open, week_data
from .health import HealthComponent
from .quant import QuantComponent
from .mathcheck import MathCheckComponent
from .studies import StudiesComponent
from .cloud_capture import CloudCapture, when_et
from .flow_study import FlowStudy
from .ledger import Ledger
from .record_backup import RecordBackup
from .tradier_archive import TradierArchive, root as tradier_root
from .tradier_tape import TradierTape, refused
from .vixspx import VixSpxComponent


class Component(Protocol):
    name: str

    def routes(self) -> dict: ...
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def build_static(self, data, state) -> dict: ...


def default_components(gex_configs) -> list:
    """Order matters for the hosted build: the track record and the briefings read what gex just built, the
    briefings read the lead record (the brief's history and grades, brief_record: on the hosted site the OCC estimate's,
    from the folder its build points it at, so they come after it), and the Data health check runs last so it sees
    every source as this build left it."""
    gex, feeds = GexComponent(gex_configs), FeedsComponent()
    close = lambda d: datetime.combine(d, marketcal.rth_close(d), marketcal.NY)       # early closes included
    briefings = BriefingsComponent(context=lambda: snapshot(gex, feeds), is_trading_day=marketcal.is_trading_day,
                                   session_close=close,
                                   notify=publish.notify_desktop, week_data=lambda end: week_data(feeds, end),
                                   # the lead record's graded sessions: the brief's history and its grades (brief_record)
                                   record=lambda: brief_sessions(brief_record(trad, occ, track)[0], trad),
                                   record_name=lambda: brief_record(trad, occ, track)[1],
                                   # a close the main record corrected still regrades the older briefs graded on it
                                   corrections=lambda: track.sessions(),
                                   # after the open, a late NY AM brief reads only what was saved before it
                                   before_open=lambda d: snapshot_before_open(gex, feeds, d))
    track = TrackRecordComponent(pre_open=lambda d: pre_open(gex, d), is_trading_day=marketcal.is_trading_day,
                                 session_close=close,
                                 proof_url=PROOF_URL,   # the local copy mirrors the hosted record: same proof
                                 missed_why=lambda d, m: estimates_only(gex, d, m),
                                 # it grades full quoted chains from public sources only (owner, STOP 1, 14 Dec 2026)
                                 stopped={"after": "2026-11-20",          # its newest graded session
                                          "why": "Cboe blocked the free chain on 19 Nov 2026 (docs/JOURNAL.md)"})
    arc = ArchiveComponent()
    st = StudiesComponent(tradier=tradier_series_on())
    smile = [SmileTrackRecord(pre_open=lambda d: pre_open(gex, d, chain="occ+lse"), is_trading_day=marketcal.is_trading_day,
                              session_close=track.session_close)] if smile_series_on() else []
    # the OCC estimate the site shows since 19 Nov: its own record, written on GitHub by the hosted build (the owner,
    # 4 Dec 2026), backfilled from the archive first; this PC keeps a read-only copy from git (trackrecord/occ_series.py)
    occ = [OccPublicRecord(pre_open=lambda d: pre_open(gex, d, chain="occ+vix"), is_trading_day=marketcal.is_trading_day,
                           session_close=track.session_close,
                           seed=lambda have: occ_seed.entries(gex.configs, have))] if occ_public_on() else []
    occ += [OccMirror(copy=occ_seed.copy_branch)] if occ_series_on() else []
    # the catch-up starts before the track record, so a morning it rebuilds is there when the record first looks
    catch = CatchUpComponent(workers=lambda: gex.workers)
    # every Tradier response, uploaded each night to the private repo and checked (local only, when Tradier is on)
    tarc = TradierArchive(base=tradier_root(gex.configs))
    # every trade, from Tradier's timesales, each night; after a start it waits for the first cloud pull (see below)
    tape = TradierTape(base=tradier_root(gex.configs), wait=lambda: not cloud.caught_up())
    # the private repo's Tradier captures while this PC is off, pulled back here; its heartbeat keeps them quiet meanwhile
    cloud = CloudCapture(base=tradier_root(gex.configs), workers=lambda: gex.workers)
    # the Tradier levels' own record (fix 1, 12 Dec 2026): this PC or the 9:20 AM cloud capture, copied to the private repo
    trad = tradier_record(gex, cloud, track) if tradier_series_on() else []
    # the levels ledger (14 Dec 2026): one row per market, source and paste slot, kept for good; this PC only here
    led = [ledger_component(gex, cloud)] if occ_series_on() else []
    # the hosted build's OCC estimate: its rows in the build's state, finished days added to the public archive branch
    led += [Ledger(None, None, lambda: sorted((w.cfg.market, k, "primary") for k, w in dict(gex.workers).items()),
                   writer="hosted")] if occ_public_on() else []
    # who bought, who sold (fix 2, 12 Dec 2026): the dealer-sign test from the saved quotes and the nightly tape
    flowst = [FlowStudy(tradier_root(gex.configs), tradier_root(gex.configs) / "snapshots", lambda: tape.state)] \
        if tradier_series_on() else []
    # the VIX vs S&P 500 chart: the hosted site only (owner, 8 Dec 2026); the local app never has it (gexpro/vixspx.py)
    vix = [VixSpxComponent()] if os.environ.get("GITHUB_ACTIONS") == "true" else []
    quant = quant_component(gex, st.state)            # the Quant tab: local app only (it reads Tradier data, which stays here)
    # the math check: every independent recount after each cash close (owner, 18 Dec 2026: at least once a week)
    math = MathCheckComponent(base=tradier_root(gex.configs))
    return [gex, feeds, catch, track, arc, st, *smile, *occ, briefings, tarc, tape, cloud, *trad, *led, *flowst, *vix, quant, math,
            AboutComponent(), HealthComponent([gex, feeds, briefings, track, arc, st, catch, *occ, tarc, tape, cloud, *trad[:1], *led, *flowst, *vix, quant, math])]


def ledger_component(gex, cloud: CloudCapture) -> Ledger:
    """The levels ledger on this PC (gexpro/ledger.py): every worker's folder, the shown ones marked; Tradier rows wait
    for a cloud pull after their slot (a capture made while the PC was off belongs in them); finished Tradier days
    are copied to the private repo's branch ledger (never OCC + LSE: LSE stays on this PC)."""
    base = tradier_root(gex.configs)

    def keys():
        return sorted({(w.cfg.market, k, "comparison" if getattr(w, "silent", False) else "primary")
                       for k, w in dict(gex.workers).items()})

    def ready(key: str, slot: datetime) -> bool:
        last = cloud.state.get("last_ok")
        # a pull after the slot, and after this start (the first one brings in the captures made while the PC was off)
        return not key.endswith("-TRADIER") or not cloud.started or bool(last) and \
            datetime.fromisoformat(last) >= max(slot, cloud.started_at or slot)

    led = Ledger(base / "snapshots", base / "ledger", keys, ready=ready)
    if tradier_series_on():
        led.backup = RecordBackup(base / "ledger", state_path=base / "ledger_backup.json", branch="ledger",
                                  readme=LEDGER_README, select=led.closed, replace=lambda *a: False,
                                  label="Levels ledger", first="The levels ledger's copy")
    return led


LEDGER_README = ("# The levels ledger (private)\n\nWritten by this PC's INTRAQ app (gexpro/ledger.py): one row per market "
                 "and paste slot from the Tradier chain, one file per finished day, written once. Never rewrite a file.\n")


def tradier_record(gex, cloud: CloudCapture, track) -> list:
    """[the Tradier record, its copy in the private repo]. After `cloud` in the start order, so the record's first
    freeze already waits for the cloud pull (CloudCapture.ready)."""
    from trackrecord.occ_series import _public_copy_dir
    from trackrecord.tradier_series import _default_dir
    raw = tradier_root(gex.configs) / "tradier_raw"
    backup = RecordBackup(_default_dir())
    rec = TradierTrackRecord(
        pre_open=lambda d: pre_open(gex, d, chain="tradier"), is_trading_day=marketcal.is_trading_day,
        session_close=track.session_close, occ_dir=_public_copy_dir(), roll_week=marketcal.roll_week,
        readiness=lambda: tradier_readiness(cloud), backup=backup,
        missed_why=lambda d, m: tradier_missed(raw, d, m),
        defer=lambda d: tradier_defer(cloud, d))
    return [rec, backup]


def brief_record(trad: list, occ: list, track):
    """(record, its name) the briefs read: the lead record (owner, STOP 1, 14 Dec 2026), as the Track record page leads:
    this PC's Tradier record where it runs, else the OCC estimate's public record (the hosted site, or this PC's copy),
    else the main record. The main record stopped on 20 Nov 2026, so the briefs' history and their grades stood still
    with it (18 Dec 2026: "4 briefs graded" since 20 Nov, the last session graded shown as Fri Nov 20)."""
    if trad:
        return trad[0], "this PC's Tradier record"
    if occ:
        return occ[0], "the OCC estimate's record"
    return track, "the main record"


def brief_sessions(rec, trad: list) -> list:
    """The lead record's sessions for the briefs, each plan the Tradier record grades apart marked "rebuilt" by that
    record's own rule (tradier_series.rebuilt: labelled, or frozen late without a timely cloud seal)."""
    rows = rec.sessions()
    if trad and rec is trad[0]:
        rows = [dict(s, rebuilt=True) if s.get("plan") and tradier_rebuilt(s) else s for s in rows]
    return rows


def tradier_defer(cloud: CloudCapture, d: date, now: datetime | None = None) -> bool:
    """Whether the Tradier record waits before it freezes session d or calls it missed: until this app's first cloud
    pull since it started (CloudCapture.caught_up: a PC started at noon, or the next day, would else call the morning
    missed a minute before its sealed 9:20 AM capture came in), and while d's morning captures may still be coming,
    up to the open + HOLD."""
    now = now or datetime.now(timezone.utc)
    return not cloud.caught_up(now) or (not cloud.ready(d) and now < marketcal.rth_open_dt(d) + HOLD)


def tradier_missed(raw, d: date, m: str) -> str:
    why = "no Tradier calculation from before the open was saved, on this PC or by the 9:20 AM cloud capture"
    if refused(raw, d):
        why += " (Tradier refused the key that day)"
    return why + f"; the OCC estimate's grade of that day: {OCC_GRADE_URL.format(session=d.isoformat(), market=m)}"


def tradier_readiness(cloud: CloudCapture, now: datetime | None = None) -> str:
    """Where the next Tradier plan will come from, as things stand (Data health and the Track record page)."""
    now = now or datetime.now(timezone.utc)
    d = now.astimezone(marketcal.NY).date()
    while not (marketcal.is_trading_day(d) and now < marketcal.rth_open_dt(d) + timedelta(minutes=30)):
        d += timedelta(days=1)
    ok = cloud.tradier_ok_at()
    err = getattr(cloud, "tradier_error", lambda: None)()
    last = when_et(ok.isoformat()) if ok else None
    # "not working" only when a pass failed: outside the session a pass runs about hourly, so an hour-old pass is
    # normal there (12 Dec 2026: the page said "not working" most evenings and after every restart)
    pc = (f"this PC's Tradier pass is failing now ({err[:80]})" + (f"; last worked {last}" if ok else "") if err
          else f"this PC's Tradier pass works (last {marketcal.clock(ok)} ET)" if ok and now - ok < timedelta(minutes=10)
          else f"this PC's Tradier pass last worked {last}" if ok else "this PC has run no Tradier pass yet")
    runs = cloud.state.get("runs") or {}
    k = runs.get("failed_in_a_row") or 0
    cl = (f"the last {k} cloud capture{'' if k == 1 else 's'} failed" if k else
          "no cloud capture has run yet" if not runs.get("newest") else "the cloud captures are not failing")
    return (f"next plan, {d:%a}, {d:%b} {d.day}: from this PC's last Tradier calculation before 9:30 AM ET, else the 9:20 AM cloud "
            f"capture; {pc}; {cl}")


def quant_component(gex, state=None) -> QuantComponent:
    """Plans from the smile record, else the OCC record; daily history through the Tradier client (its raw store keeps
    every response, archived with the rest); quiet in the same hours as the other Tradier background work."""
    from gexsys.providers import tradier, tradier_raw
    from trackrecord.occ_series import _default_dir as occ_dir
    from trackrecord.smile_series import _default_dir as smile_dir
    from .tradier_archive import quiet_hours
    base = tradier_root(gex.configs)
    made: dict = {}

    def provider():
        why = tradier.why_not_here() or (None if tradier.enabled() else "Tradier is off (GEX_TRADIER=1 turns it on)")
        if why:
            raise RuntimeError(why)
        if "p" not in made:
            made["p"] = tradier.TradierProvider(raw=tradier_raw.RawStore(base / "tradier_raw"))
        return made["p"]
    return QuantComponent(workers=lambda: gex.workers, root=base, record_dirs=[smile_dir(), occ_dir()], tradier=provider,
                          quiet=quiet_hours, local=os.environ.get("GITHUB_ACTIONS") != "true", state=state)


PROOF_URL = "https://github.com/WSEVwevx/intraq/commits/track-record"   # every plan and grade, committed as it happens


def occ_series_on() -> bool:
    """The OCC estimate's own record runs in the local app only: never on GitHub or in the hosted build (GEX_NO_LSE is
    set there by build-site and archive), where its folder would be thrown away with the runner."""
    import os
    return not os.environ.get("GITHUB_ACTIONS") and os.environ.get("GEX_NO_LSE") != "1"


def occ_public_on() -> bool:
    """The public OCC record is written where the track-record branch is checked out: the hosted build on GitHub
    ($GEXPRO_TRACK_DIR, .github/workflows/website.yml). Never in the local app, which only copies it (OccMirror)."""
    import os
    return bool(os.environ.get("GEXPRO_TRACK_DIR"))


def tradier_series_on() -> bool:
    """The Tradier record runs where Tradier does: this PC with GEX_TRADIER=1, never on GitHub or in the hosted build
    (Tradier data stays private)."""
    from gexsys.providers import tradier
    return not os.environ.get("GITHUB_ACTIONS") and os.environ.get("GEX_NO_LSE") != "1" and tradier.enabled() \
        and tradier.why_not_here() is None


def smile_series_on() -> bool:
    """The smile estimate's own track record runs where the smile does: GEX_LSE=1 (START.bat) and never on GitHub or in
    the hosted build (gexsys/providers/lse.py why_not_here). Never part of the hosted site."""
    import os
    from gexsys.providers import lse
    return os.environ.get("GEX_LSE") == "1" and lse.why_not_here() is None
