"""Independent re-derivation of the live path (gexsys/livevol.py via OccProvider._live): the stream's saved trades ->
today's smiles -> each contract's IV (0DTE included) -> GEX -> levels. Gate 2 of notes/prompts/v1-finish.md.

Shares NOTHING with gexsys's math. It reuses tools/verify_math.py (OCC parsing, the calendar, the VIX-family curve,
BSM gamma, the raw fetch) and tools/verify_smile.py (bins with the MAD trim, the Theil-Sen screen, PCHIP, the GEX
aggregation), both independent of gexsys, and adds its own, written from the rules in the gexsys/livevol.py docstring:
the OSI symbol parse, the kept rows (today's expiry kept; 15 minutes before expiry; the last 30 minutes, else the
session), its own BSM price and IV solver for the cross-check (the same refusal rule: a cent of price must pin the vol
within 0.02), and the freshness rule (a fit counts while it has a trade in the last 30 minutes).

Both sides read the same input: the trades replayed from the saved minutes (gexsys.providers.lse_stream.replay; the
only gexsys code used here, a file reader), and the OCC and Yahoo answers fetched once, through a stub opener, at one
frozen clock. Yesterday's smile is not given to either side, so the a_E rule (yesterday's shape at today's level) is
not covered here; tests/test_livevol.py covers it.

  python tools/verify_livevol.py <YYYY-MM-DD> [--at HH:MM[:SS]] the saved minutes of that day (ET), as of --at
                                                              (default: the last saved minute)
  python tools/verify_livevol.py <YYYY-MM-DD> --every N        every Nth saved minute of the day, and the last;
                                                              OCC and Yahoo fetched once for all of them

Tolerances, fixed before the first run (notes/prompts/v1-finish.md §2): IVs 1e-6 absolute, net/call/put GEX 1e-6
relative, walls and the largest strikes identical, zero gamma within 0.01 points. Exit code = the number of differences.
LSE data: the minutes stay in %LOCALAPPDATA%; nothing is written by this tool."""
import math
import re
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import verify_math as VM  # noqa: E402
import verify_smile as VS  # noqa: E402

NY, UTC, YEAR = VM.NY, timezone.utc, VM.YEAR
TOL = {"iv": 1e-6, "gex_rel": 1e-6, "zg": 0.01}
WINDOW, STALE, LEFT, GAP = timedelta(minutes=30), timedelta(minutes=30), timedelta(minutes=15), 0.05
UND = {"NDXP": "NDX", "NDX": "NDX", "SPXW": "SPX", "SPX": "SPX", "QQQ": "QQQ", "SPY": "SPY"}
SYM = re.compile(r"^([A-Z]+)(\d\d)(\d\d)(\d\d)([CP])(\d{8})$")


# ------------------------------------------------------------------ own BSM and solver (the cross-check)
def ncdf(x):
    return 0.5 * math.erfc(-x / math.sqrt(2))


def price(s, k, t, q, v, call):
    d1 = (math.log(s / k) + (VM.R - q + v * v / 2) * t) / (v * math.sqrt(t))
    d2 = d1 - v * math.sqrt(t)
    if call:
        return s * math.exp(-q * t) * ncdf(d1) - k * math.exp(-VM.R * t) * ncdf(d2)
    return k * math.exp(-VM.R * t) * ncdf(-d2) - s * math.exp(-q * t) * ncdf(-d1)


def solve(p, s, k, t, q, call):
    """The vol for price p, or None: outside the bounds, no time value, or a cent of price does not pin it to 0.02."""
    lo, hi = 1e-4, 5.0
    top = s * math.exp(-q * t) if call else k * math.exp(-VM.R * t)
    intrinsic = max(0.0, (s * math.exp(-q * t) - k * math.exp(-VM.R * t)) * (1 if call else -1))
    if not (p > 0 and p < top and p - intrinsic > 1e-12 * max(top, 1.0)):
        return None
    if not (price(s, k, t, q, lo, call) <= p <= price(s, k, t, q, hi, call)):
        return None
    v = 0.3
    for _ in range(300):                                  # Newton, kept inside a shrinking bracket
        f = price(s, k, t, q, v, call) - p
        if f > 0:
            hi = v
        else:
            lo = v
        d1 = (math.log(s / k) + (VM.R - q + v * v / 2) * t) / (v * math.sqrt(t))
        vega = s * math.exp(-q * t) * math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi) * math.sqrt(t)
        nv = v - f / vega if vega > 0 else None
        nv = nv if nv is not None and lo < nv < hi else (lo + hi) / 2
        if abs(nv - v) < 1e-14:
            v = nv
            break
        v = nv
    d1 = (math.log(s / k) + (VM.R - q + v * v / 2) * t) / (v * math.sqrt(t))
    vega = s * math.exp(-q * t) * math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi) * math.sqrt(t)
    return v if vega > 0 and 0.005 / vega <= 0.02 else None


# ------------------------------------------------------------------ today's smiles
def stamp(v):
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def groups(ticks):
    """{underlying: {expiry: [(root, cp, K, tick)]}} from the OSI symbols."""
    out = {}
    for sym, tk in ticks.items():
        m = SYM.match(sym)
        if not m or m.group(1) not in UND:
            continue
        root = m.group(1)
        try:
            d = date(2000 + int(m.group(2)), int(m.group(3)), int(m.group(4)))
        except ValueError:
            continue
        out.setdefault(UND[root], {}).setdefault(VM.expiry(root, d), []).append((root, m.group(5), int(m.group(6)) / 1000, tk))
    return out


class Live:
    """One underlying's smiles of today and when each was last traded (the docstring's step 5, no yesterday)."""

    def __init__(self, fits, newest, q):
        self.fits, self.newest, self.q = fits, newest, q

    def iv(self, E, k, s0, now):
        T0 = (E - now).total_seconds() / YEAR
        if T0 <= 0:
            return None
        x0 = math.log(k / (s0 * math.exp((VM.R - self.q) * T0))) / math.sqrt(T0)
        fresh = {e: f for e, f in self.fits.items() if e > now and self.newest[e] >= now - STALE}
        if E in fresh:
            return fresh[E](x0)
        if not fresh:
            return None
        return VS.Smile(fresh, VM.R, self.q).iv(E, k, s0, now)


def live_smiles(ticks, now, ivf):
    """({underlying: Live}, {underlying: (rows kept, dropped by the cross-check)})."""
    o = datetime.combine(now.astimezone(NY).date(), time(9, 30), NY)
    out, stats = {}, {}
    for und, by_e in groups(ticks).items():
        q = VM.Q[und]
        idx = und if und in VS.PAIR else next(i for i, e in VS.PAIR.items() if e == und)
        fits, newest, kept, dropped = {}, {}, 0, 0
        for E, rows in by_e.items():
            pts = []                                      # (x, iv, 1.0, trade time)
            for root, cp, k, tk in rows:
                t = stamp(tk.get("ts"))
                try:
                    iv, s, p = float(tk["iv"]), float(tk["underlying_price"]), float(tk["price"])
                except (KeyError, TypeError, ValueError):
                    iv = s = p = None
                if t is None or iv is None or not all(map(math.isfinite, (iv, s, p))):
                    continue
                if not (o <= t <= now) or E <= now or E - t < LEFT or not (VS.IV_LO <= iv <= VS.IV_HI) or s <= 0 or k <= 0:
                    continue
                T = (E - t).total_seconds() / YEAR
                own = solve(p, s, k, T, q, cp == "C") if p > 0 else None
                if own is not None and abs(iv - own) > GAP:
                    dropped += 1
                    continue
                F = s * math.exp((VM.R - q) * T)
                if (cp == "P") != (k < F):
                    continue
                pts.append((math.log(k / F) / math.sqrt(T), iv, 1.0, t))
            kept += len(pts)
            ref = ivf[idx]((E - now).total_seconds() / 86400)
            for use in ([p for p in pts if p[3] >= now - WINDOW], pts):
                b = VS.screened(VS.binned([p[:3] for p in use], ref))
                if VS.full(b):
                    fits[E] = VS.Pchip([x for x, _, _ in b], [v for _, v, _ in b])
                    newest[E] = max(p[3] for p in use)
                    break
        stats[und] = (kept, dropped)
        if fits:
            out[und] = Live(fits, newest, q)
    return out, stats


# ------------------------------------------------------------------ GEX with today's expiry kept
def legs_0dte(raw, sym, now, iv_of):
    """verify_smile.legs with today's expiry kept (the live path gives it an IV)."""
    today = now.astimezone(NY).date()
    out, strikes = [], set()
    for root, d, k, coi, poi in VM.occ_rows(raw["occ_" + sym]):
        if root not in VM.STANDARD[sym] or not 0 <= (d - today).days <= VM.MAX_DTE:
            continue
        E = VM.expiry(root, d)
        if E <= now:
            continue
        strikes.add(k)
        # the basket is max_dte days from NOW, to the second (engine.select_basket's written rule): at 15:44 a 16:00
        # expiry 45 calendar days out is 45.011 days away and left out. Calendar days agree with it only after the
        # close, which is when verify_math / verify_smile have been run (found 1 Dec on the live recount)
        if (E - now).total_seconds() / 86400 > VM.MAX_DTE + 1e-9:
            continue
        iv = iv_of(E, k)
        for cp, oi in (("C", coi), ("P", poi)):
            if oi > 0 and iv:
                out.append({"root": root, "d": d, "cp": cp, "k": k, "t": (E - now).total_seconds() / YEAR, "oi": oi, "iv": iv})
    return out, sorted(strikes)


class Curve:
    """The fallback for a later expiry no live fit reaches (no yesterday's smile): the VIX-family curve."""

    def __init__(self, live, f):
        self.live, self.f, self.fits = live, f, getattr(live, "fits", {})

    def iv(self, E, k, s0, now):
        v = self.live.iv(E, k, s0, now) if self.live else None
        if v is None and E.astimezone(NY).date() != now.astimezone(NY).date():
            v = self.f((E - now).total_seconds() / 86400)
        return v


class FakeStream:
    def __init__(self, ticks, at):
        self.ticks, self.at = ticks, at

    def start(self):
        return self

    def latest(self):
        return dict(self.ticks), {"live": True, "reason": None, "newest": self.at, "connected_since": self.at,
                                  "per_minute": 0, "contracts": len(self.ticks), "down_since": None, "month_gib": 0}

    def window(self, now):
        d = now.astimezone(NY).date()
        return datetime.combine(d, time(9, 25), NY), VM.close_at(d) + timedelta(minutes=5)


class NoLse:
    def session_chain(self, root, session, **f):
        return None

    def cached(self, root, session):
        return None


def engine(raw, ticks, now, cfg_path, idx):
    from gexsys import config as cfgmod
    from gexsys.pipeline import run_once
    from gexsys.providers.occ import OccProvider
    mk = lambda: OccProvider(cache_dir=None, opener=VM.opener_for(raw), clock=lambda: now.timestamp(), lse=NoLse(),
                             stream=FakeStream(ticks, now))
    return run_once(cfgmod.load(cfg_path), mk()), mk().fetch_snapshot(idx, 45, True)


def compare(raw, ticks, now):
    sessions = sorted(VM.bars(raw["^GSPC_1mo"]))
    ivf = {idx: VM.vols(raw, idx, sessions, now)[0] for idx in ("SPX", "NDX")}
    live, stats = live_smiles(ticks, now, ivf)
    bad = 0
    real_legs = VS.legs
    VS.legs = legs_0dte
    try:
        for cfg, idx, etf in (("configs/free_es.json", "SPX", "SPY"), ("configs/free_nq.json", "NDX", "QQQ")):
            res, snap = engine(raw, ticks, now, cfg, idx)
            s = res["summary"]
            print(f"\n{idx}+{etf}  engine source {snap.source}  as of {now:%Y-%m-%d %H:%M:%S}Z  "
                  f"rows kept / dropped by the cross-check: {stats.get(idx)} {stats.get(etf)}")
            if idx not in live:
                ok = not (s.get("smile") or {}).get("live")
                bad += not ok
                print(f"  {'OK  ' if ok else 'DIFF'} no independent live smile for {idx}; the engine "
                      f"{'did not use one either' if ok else 'did'}")
                continue
            sm = {idx: Curve(live.get(idx), ivf[idx]), etf: Curve(live.get(etf) or live[idx], ivf[idx])}
            ind = VS.aggregate(raw, idx, etf, now, sm)
            s_idx, S, s_etf, Se = ind["iv_of"]
            worst, n, zero = 0.0, 0, 0
            eworst, en, eworst_at = 0.0, 0, None
            for c in snap.contracts:
                if c.iv is None:
                    continue
                if c.root in VS.ROOTS[idx]:
                    mine = s_idx.iv(c.expiration, c.strike, S, now)
                    worst, n = max(worst, abs(c.iv - mine) if mine else float("inf")), n + 1
                    zero += c.expiration.astimezone(NY).date() == now.astimezone(NY).date()
                elif c.root in VS.ROOTS[etf]:                # converted to index strikes: the ETF's own is K / (S / Se)
                    mine = s_etf.iv(c.expiration, c.strike / (S / Se), Se, now)
                    d = abs(c.iv - mine) if mine else float("inf")
                    if d > eworst:
                        eworst, eworst_at = d, (c.expiration.isoformat()[:16], round(c.strike / (S / Se), 2), c.iv, mine)
                    en += 1
            p = lambda x: (x or {}).get("price") if isinstance(x, dict) else x
            rel = lambda a, b: abs(a - b) / max(abs(b), 1e-300)
            checks = [
                ("contract IVs", f"{n} ({zero} 0DTE)", f"max |diff| {worst:.1e}", "<= 1e-6", worst <= TOL["iv"] and n > 0),
                (f"{etf} contract IVs", f"{en}", f"max |diff| {eworst:.1e}", "<= 1e-6", eworst <= TOL["iv"] and en > 0),
                ("fitted expiries", len((snap and live[idx].fits) or {}), ind["fitted"], "info", True),
                ("net GEX $/1%", s["net"], ind["net"], "rel", rel(s["net"], ind["net"]) <= TOL["gex_rel"]),
                ("call GEX", s["call_total"], ind["call_total"], "rel", rel(s["call_total"], ind["call_total"]) <= TOL["gex_rel"]),
                ("put GEX", s["put_total"], ind["put_total"], "rel", rel(s["put_total"], ind["put_total"]) <= TOL["gex_rel"]),
                ("call wall", p(s["call_wall"]), ind["cw"], "same", p(s["call_wall"]) == ind["cw"]),
                ("put wall", p(s["put_wall"]), ind["pw"], "same", p(s["put_wall"]) == ind["pw"]),
                ("abs gamma strike", p(s["abs_gamma"]), ind["ag"], "same", p(s["abs_gamma"]) == ind["ag"]),
                ("zero gamma", p(s["zero_gamma"]), ind["zg"], "pts",
                 (p(s["zero_gamma"]) is None and ind["zg"] is None) or
                 (None not in (p(s["zero_gamma"]), ind["zg"]) and abs(p(s["zero_gamma"]) - ind["zg"]) <= TOL["zg"])),
            ]
            if eworst > TOL["iv"]:
                print(f"  worst {etf} contract (expiry, own strike, engine IV, independent IV): {eworst_at}")
            for name, a, b, how, ok in checks:
                bad += not ok
                print(f"  {'OK  ' if ok else 'DIFF'} {name:17s} engine {a!s:>24}   independent {b!s:>24}   ({how})")
    finally:
        VS.legs = real_legs
    print("\nALL MATCH" if not bad else f"\n{bad} DIFFERENCES")
    return bad


def main():
    args = sys.argv[1:]
    if not args or not re.match(r"\d{4}-\d\d-\d\d$", args[0]):
        print(__doc__)
        return 2
    from gexsys.providers import lse, lse_stream
    day = date.fromisoformat(args[0])
    folder = lse.default_cache_dir() / "stream" / f"{day}"
    files = sorted(folder.glob("*.json.gz"))
    if not files:
        print(f"no saved minutes in {folder}")
        return 1
    if "--every" in args:
        n = int(args[args.index("--every") + 1])
        picks = files[::n] + ([files[-1]] if (len(files) - 1) % n else [])
        raw, bad_at, empty = VM.fetch_all(), [], 0
        for f in picks:
            now = datetime.combine(day, datetime.strptime(f.name[:6], "%H%M%S").time(), NY).astimezone(UTC)
            ticks = lse_stream.replay(lse.default_cache_dir(), day, now)
            if not ticks:
                empty += 1
                continue
            print(f"\n===== {now.astimezone(NY):%H:%M:%S} ET: {len(ticks)} contracts replayed")
            if compare(raw, ticks, now):
                bad_at.append(f"{now.astimezone(NY):%H:%M:%S}")
        checked = len(picks) - empty
        print(f"\n{checked} of {len(files)} saved minutes checked (one in {n}, plus the last; {empty} with no trades yet); "
              + ("ALL MATCH at every one" if checked and not bad_at else
                 f"differences at {', '.join(bad_at)}" if bad_at else "nothing to compare (not a pass)"))
        return len(bad_at) if checked else 1
    if "--at" in args:
        hms = [int(v) for v in args[args.index("--at") + 1].split(":")]
        now = datetime.combine(day, time(*hms), NY).astimezone(UTC)
    else:
        now = datetime.combine(day, datetime.strptime(files[-1].name[:6], "%H%M%S").time(), NY).astimezone(UTC)
    ticks = lse_stream.replay(lse.default_cache_dir(), day, now)
    if not ticks:
        print(f"no trades saved by {now.astimezone(NY):%H:%M:%S} ET in {folder}: nothing to compare (not a pass)")
        return 1
    print(f"{len(ticks)} contracts replayed from {folder} as of {now.astimezone(NY):%H:%M:%S} ET; OCC and Yahoo fetched now")
    return compare(VM.fetch_all(), ticks, now)


if __name__ == "__main__":
    sys.exit(main())
