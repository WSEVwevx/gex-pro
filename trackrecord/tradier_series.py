"""The Tradier chain's own track record: the levels this PC's site shows, graded (fix 1, notes/prompts/fix-1245.md;
notes/prompts/tradier.md step 8).

Until 12 Dec 2026 nothing graded the Tradier levels: the main record grades full public chains only (and has had none
since 20 Nov), and the OCC and smile records grade estimates. This series:
  - freezes at about 10:00 AM ET the last Tradier calculation before 9:30 AM ET (gexpro/context.py pre_open,
    chain="tradier"): this PC's own, or the private repo's 9:20 AM cloud capture when the PC was off
    (gexpro/cloud_capture.py), never the OCC fallback the same snapshot folder holds;
  - waits, through `defer`, until this PC has pulled the morning's cloud captures (at most until 10:50 AM ET), so a
    morning is neither frozen from an older snapshot nor called missed while its capture is on its way;
  - is graded exactly as the main record (trackrecord/score.py), kept apart from it, on this PC only (Tradier data
    never goes public: no mirror, nothing in the hosted build), and copied to the PRIVATE repo's branch
    track-record-tradier (gexpro/record_backup.py) so it survives this PC and its history can be audited;
  - counts a plan as live when it was frozen within the live window (as the smile and OCC records), or when its
    snapshot is a cloud capture that GitHub received by then (its `cloud_seal.uploaded_at`, GitHub's own upload
    time: proof the PC's own clock cannot give). Any other late freeze is "rebuilt" and graded apart; sessions frozen
    before this record existed are also "backfilled".
  - compares itself with the OCC estimate on the same sessions (studies/tradier_vs_occ_v1.json, written before any
    result): a paired, session-bootstrap comparison, descriptive until it has 20 pairs.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from .component import FREEZE_AFTER, NY, OPEN, TrackRecordComponent
from .score import summarize
from .smile_series import LIVE_WINDOW, late

SINCE = "2026-12-07"                    # the first session with Tradier on this PC (it came on Saturday 5 Dec)
HOLD = timedelta(minutes=80)            # the freeze waits for the cloud pull until open + 80 min, inside the live window
DEFINITION = Path(__file__).resolve().parents[1] / "studies" / "tradier_vs_occ_v1.json"
OCC_GRADE_URL = "https://github.com/WSEVwevx/gex-pro/blob/track-record/occ/sessions/{session}_{market}.json"


def _default_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "gexsys" / "trackrecord-tradier"


def sealed_in_time(d: date, seal: Optional[dict]) -> bool:
    """A cloud capture GitHub received within session d's live window (open + FREEZE_AFTER + LIVE_WINDOW)."""
    t = (seal or {}).get("uploaded_at")
    return bool(t) and datetime.fromisoformat(t) <= datetime.combine(d, OPEN, NY) + FREEZE_AFTER + LIVE_WINDOW


def rebuilt(s: dict) -> bool:
    """Graded apart: labelled so when frozen, or (for files written before a label existed) frozen late without a
    timely seal. Read from the file, never written back."""
    p = s.get("plan") or {}
    if p.get("rebuilt"):
        return True
    d = date.fromisoformat(s["session"])
    return late(d, p.get("frozen_at")) and not sealed_in_time(d, p.get("cloud_seal"))


def definition() -> tuple[dict, str]:
    raw = DEFINITION.read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()[:12]


# ---------------------------------------------------------------- the paired comparison (studies/tradier_vs_occ_v1)
def _measures(pairs: list[tuple[dict, dict]], fair: float) -> dict:
    """Each measure's Tradier - OCC difference over these pairs (outcomes), None where either side has no case."""
    def rate(xs):
        xs = [bool(x) for x in xs if x is not None]
        return sum(xs) / len(xs) if xs else None

    def walls(o):
        return [w["held"] for w in (o.get("cw"), o.get("pw")) if w and w.get("touched")]
    t_em, o_em = rate(t.get("em_close") for t, _ in pairs), rate(o.get("em_close") for _, o in pairs)
    t_w, o_w = rate(h for t, _ in pairs for h in walls(t)), rate(h for _, o in pairs for h in walls(o))
    t_b, o_b = rate(t.get("bias_hit") for t, _ in pairs), rate(o.get("bias_hit") for _, o in pairs)
    return {"em_calibration": None if t_em is None or o_em is None else abs(t_em - fair) - abs(o_em - fair),
            "walls_held": None if t_w is None or o_w is None else t_w - o_w,
            "bias_right": None if t_b is None or o_b is None else t_b - o_b,
            "_rates": {"tradier": {"em_close": t_em, "walls_held": t_w, "bias_right": t_b},
                       "occ": {"em_close": o_em, "walls_held": o_w, "bias_right": o_b}}}


def paired_stats(pairs: list[tuple[str, dict, dict]], defn: dict, roll_week: Callable[[date], bool]) -> dict:
    """pairs: (session, Tradier outcome, OCC outcome) for sessions both records graded (any market). A session-day
    bootstrap (both markets of a day drawn together) with the definition's B and seed; Holm over the measures once
    there are min_pairs pairs, descriptive below that."""
    fair, b, seed = defn["fair_coverage"], defn["bootstrap"]["B"], defn["bootstrap"]["seed"]
    need, alpha = defn["test"]["min_pairs"], defn["test"]["alpha"]
    better = {m["name"]: m["better"] for m in defn["measures"]}
    n = len(pairs)
    out = {"n": n, "days": len({p[0] for p in pairs}), "roll_week_pairs": sum(roll_week(date.fromisoformat(p[0])) for p in pairs),
           "min_pairs": need, "measures": {}}
    if not pairs:
        return dict(out, status="none")
    point = _measures([(t, o) for _, t, o in pairs], fair)
    out["rates"] = point.pop("_rates")
    by_day: dict[str, list] = {}
    for s, t, o in pairs:
        by_day.setdefault(s, []).append((t, o))
    days = sorted(by_day)
    rng = random.Random(seed)
    draws: dict[str, list[float]] = {k: [] for k in point}
    for _ in range(b):
        pick = [p for _ in days for p in by_day[days[rng.randrange(len(days))]]]
        for k, v in _measures(pick, fair).items():
            if k != "_rates" and v is not None:
                draws[k].append(v)
    for k, v in point.items():
        xs = sorted(draws[k])
        if v is None or not xs:
            out["measures"][k] = {"diff": v, "ci": None, "p": None}
            continue
        lo, hi = xs[int(0.025 * (len(xs) - 1))], xs[int(0.975 * (len(xs) - 1))]
        p = min(1.0, 2 * min(sum(x <= 0 for x in xs), sum(x >= 0 for x in xs)) / len(xs))
        out["measures"][k] = {"diff": v, "ci": [lo, hi], "p": p, "draws": len(xs)}
    if n < need:
        for k in out["measures"]:
            out["measures"][k]["verdict"] = f"too few ({n} of {need} pairs)"
        return dict(out, status="few")
    tested = sorted((m["p"], k) for k, m in out["measures"].items() if m["p"] is not None)
    still = True
    for i, (p, k) in enumerate(tested):                     # Holm: step down while each passes its own level
        ok = still and p <= alpha / (len(tested) - i)
        still = ok
        d = out["measures"][k]["diff"]
        good = d < 0 if better[k] == "lower" else d > 0
        out["measures"][k]["verdict"] = ("the real chain grades better" if good else "the estimate grades better") \
            if ok else "no difference found"
    for k, m in out["measures"].items():
        m.setdefault("verdict", "not computable")
    return dict(out, status="tested")


def when_et(iso: str) -> str:
    """"Sun 13 Dec 1:11 AM ET" from an ISO time; the input back unchanged if it is not one (12 Dec 2026: Data health
    showed the raw 2026-12-13T06:11:31.316125+00:00)."""
    try:
        t = datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(NY)
    except ValueError:
        return str(iso)
    return f"{t:%a}, {t:%b} {t.day} {t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'} ET"


class TradierTrackRecord(TrackRecordComponent):
    name = "trackrecord_tradier"

    def __init__(self, *a, store_dir=None, occ_dir: Optional[Path] = None,
                 roll_week: Optional[Callable[[date], bool]] = None, readiness: Optional[Callable[[], str]] = None,
                 backup=None, **k):
        super().__init__(*a, store_dir=store_dir or _default_dir(), **k)
        self.occ_dir = Path(occ_dir) if occ_dir else None
        self.roll_week = roll_week or (lambda d: False)
        self.readiness = readiness
        self.backup = backup
        self.created = self._created()
        self._paired: Optional[tuple] = None

    def _created(self) -> date:
        """The ET day this record first ran: sessions before it were frozen by backfill."""
        f = self.dir / "created.txt"
        try:
            return date.fromisoformat(f.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            d = self.clock().astimezone(NY).date()
            self.dir.mkdir(parents=True, exist_ok=True)
            f.write_text(d.isoformat() + "\n", encoding="utf-8")
            return d

    def routes(self) -> dict:
        def get(q):
            self.tick()
            return 200, self.payload()
        return {"/api/trackrecord-tradier": get}

    def mirror(self, url=None, fetch=None) -> list[str]:
        return []                                    # no public copy exists, by design (Tradier stays private)

    def build_static(self, data, state) -> dict:
        return {}                                    # never part of the hosted site

    def backtest(self) -> dict:
        return {}

    def _started(self):
        return max(super()._started() or SINCE, SINCE)

    def _pre_open(self, d) -> dict:
        """A plan frozen after the live window is labelled rebuilt, unless its cloud capture was sealed in time."""
        got = super()._pre_open(d) or {}
        now = self.clock()
        if not late(d, now.isoformat()):
            return got
        out = {}
        for m, inp in got.items():
            if inp and not sealed_in_time(d, inp.get("cloud_seal")):
                tag = {"built_at": now.isoformat(), "late": True, **({"backfilled": True} if d < self.created else {})}
                inp = dict(inp, rebuilt=inp.get("rebuilt") or tag)
            out[m] = inp
        return out

    # ---------------------------------------------------------------- the comparison with the OCC estimate
    def _occ_outcomes(self) -> dict:
        out = {}
        for f in sorted((self.occ_dir / "sessions").glob("*.json")) if self.occ_dir else []:
            try:
                s = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if s.get("status") == "graded" and s.get("outcome"):
                out[(s["session"], s["market"])] = s["outcome"]
        return out

    def paired(self, ss: list[dict]) -> dict:
        try:
            defn, h = definition()
        except (OSError, ValueError) as e:
            return {"status": "unavailable", "why": f"definition: {type(e).__name__}"}
        occ = self._occ_outcomes()
        both = sorted((s["session"], s["market"]) for s in ss
                      if s.get("status") == "graded" and s.get("outcome") and (s["session"], s["market"]) in occ)
        out = {(s["session"], s["market"]): s["outcome"] for s in ss if s.get("outcome")}
        pairs = [(k[0], out[k], occ[k]) for k in both]
        key = (h, json.dumps(pairs, sort_keys=True, default=str))
        if not self._paired or self._paired[0] != key:
            self._paired = (key, dict(paired_stats(pairs, defn, self.roll_week), definition=DEFINITION.name, hash=h,
                                      occ_copy=bool(self.occ_dir and (self.occ_dir / "sessions").is_dir())))
        return self._paired[1]

    def payload(self) -> dict:
        ss = self.sessions()
        graded = [s for s in ss if s.get("status") == "graded"]

        def by_market(rows):
            out = {m: summarize([s for s in rows if s["market"] == m]) for m in sorted({s["market"] for s in ss})}
            out["ALL"] = summarize(rows)
            return out
        live = [s for s in graded if not rebuilt(s)]
        plans = [s for s in ss if s.get("plan")]
        counts = {"cloud": sum(not rebuilt(s) and s["plan"].get("frozen_from") == "cloud" for s in plans),
                  "pc": sum(not rebuilt(s) and s["plan"].get("frozen_from") != "cloud" for s in plans),
                  "rebuilt": sum(rebuilt(s) for s in plans),
                  "backfilled": sum(bool((s["plan"].get("rebuilt") or {}).get("backfilled")) for s in plans),
                  "missed": sum(s.get("status") == "missed" for s in ss)}
        return {"now": self.clock().isoformat(), "started": self._started(), "series": "tradier",
                "label": "Tradier: the full quoted chain this PC's site shows",
                "stats": by_market(live), "stats_rebuilt": by_market([s for s in graded if rebuilt(s)]),
                "counts": counts, "paired": self.paired(ss),
                "readiness": self.readiness() if self.readiness else None,
                "backup": self.backup.status() if self.backup else None, "sessions": ss}

    def sources(self) -> list:
        ss = self.sessions()
        stamps = [s.get("graded_at") or (s.get("plan") or {}).get("frozen_at") for s in ss]
        b = self.backup.status() if self.backup else {}
        missed = [s["session"] for s in ss if s.get("status") == "missed"]
        detail = "; ".join(x for x in (
            self.readiness() if self.readiness else None,
            f"{len(missed)} missed session{'' if len(missed) == 1 else 's'}, newest {max(missed)}" if missed else None,
            (f"copy in the private repo: {b.get('pushed', 0)} file{'' if b.get('pushed', 0) == 1 else 's'}, "
             f"newest {when_et(b['last_ok'])}" if b.get("last_ok") else
             "copy in the private repo: not written yet") if self.backup else None) if x)
        err = "; ".join(x for x in (b.get("error"), b.get("refused") and
                                    f"{len(b['refused'])} file(s) refused by the copy (a graded file changed: check by hand)")
                        if x) or None
        return [{"name": "Tradier record (this PC)", "provider": "Tradier chains (this PC, or the private repo's cloud "
                 "capture), graded on Yahoo daily bars", "pages": ["Track record"],
                 "last_ok": max((x for x in stamps if x), default=None), "error": err, "detail": detail or None,
                 "note": None}]
