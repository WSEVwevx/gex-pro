"""Independent re-derivation of the smile path (source occ+lse): LSE rows -> smile -> each contract's IV -> GEX -> levels.

Shares NOTHING with gexsys's math. It reuses tools/verify_math.py (itself independent of gexsys) for OCC parsing, the
calendar, the VIX-family curve, BSM gamma and the ETF handling, and adds its own smile, written from the rules in the
gexsys/smile.py docstring (rules v2: no volume test, every row weighs 1), not from its code: row filter, time-scaled moneyness, bins with the MAD trim,
the Theil-Sen bad-bin screen, PCHIP (Fritsch-Carlson, scipy's end rule), the term rule, 0DTE left out.

Both sides read the same bytes: the OCC and Yahoo answers through a stub opener, the LSE rows through a stub client,
at one frozen clock. Tolerances (docs/decisions/005-gex-pro-1.0.md, fixed before the first run) are below.

  python tools/verify_smile.py synthetic [--seed N] [--noise V]   live OCC + Yahoo (fetched once), LSE rows from a
                                                     known smile (noise 0.002 and 0.02 both run by default)
  python tools/verify_smile.py capture                live OCC + Yahoo + the LSE chains landed on this PC -> a bundle
  python tools/verify_smile.py bundle <folder>        re-run a saved bundle

Bundles hold LSE data, so they live only in %LOCALAPPDATA%/gexsys/verify_smile/ (LSE licence: never in the repo).
Exit code = the number of differences."""
import json
import math
import os
import random
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import verify_math as VM  # noqa: E402

NY, UTC, YEAR = VM.NY, timezone.utc, VM.YEAR
ROOTS = {"NDX": ("NDX", "NDXP"), "SPX": ("SPX", "SPXW"), "QQQ": ("QQQ",), "SPY": ("SPY",)}
PAIR = {"SPX": "SPY", "NDX": "QQQ"}
TOL = {"iv": 1e-9, "gex_rel": 1e-6, "zg": 0.01, "fut": 0.01}      # decision 005; strikes must be identical
# the smile's rules v1 (gexsys/smile.py docstring), restated
IV_LO, IV_HI, LAST_H = 0.03, 3.0, timedelta(minutes=60)
BIN, TRIM_FLOOR, TRIM_K = 0.10, 0.02, 3.0
REACH, SCREEN_FLOOR, SCREEN_K, SCREEN_SHARE = 3, 0.03, 4.0, 0.25
MIN_BINS, MIN_SIDE = 5, 2


def store() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "gexsys" / "verify_smile"


# ------------------------------------------------------------------ small pieces
def utc(s):
    """LSE's naive UTC stamp, nanoseconds cut to microseconds (never rounded)."""
    if not s:
        return None
    s = str(s).replace("T", " ").rstrip("Z")
    head, _, frac = s.partition(".")
    try:
        t = datetime.strptime(head, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        return None
    return t + timedelta(microseconds=int((frac + "000000")[:6])) if frac else t


def wmedian(vals, wts):
    """The lowest value whose cumulative weight reaches half the total."""
    pairs = sorted(zip(vals, wts))
    half, acc = sum(wts) / 2.0, 0.0
    for v, w in pairs:
        acc += w
        if acc >= half:
            return v
    return pairs[-1][0]


def median(v):
    s = sorted(v)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def session_bounds(d):
    return datetime.combine(d, time(9, 30), NY), VM.close_at(d)


# ------------------------------------------------------------------ the smile
def rows_to_points(rows, E, P, r, q, last_hour):
    """[(x, iv, volume)] for one expiry E from session P's rows (the docstring's 'Rows kept' and 'Coordinates')."""
    o, c = session_bounds(P)
    out = []
    for row in rows:
        try:
            k, iv = float(row["strike"]), float(row["iv"])
            s, vol = float(row["greeks_underlying_price"]), 1.0           # rules v2: volume_today is not read
        except (KeyError, TypeError, ValueError):
            continue
        t = utc(row.get("last_trade_at"))
        cp = str(row.get("contract_type") or "").lower()
        if t is None or cp not in ("call", "put") or not (IV_LO <= iv <= IV_HI) or s <= 0 or k <= 0:
            continue
        if not (o <= t <= c) or E <= c or (last_hour and t < c - LAST_H):
            continue
        T = (E - t).total_seconds() / YEAR
        F = s * math.exp((r - q) * T)
        if (cp == "put" and not k < F) or (cp == "call" and not k >= F):
            continue
        out.append((math.log(k / F) / math.sqrt(T), iv, vol))
    return out


def binned(pts, sigma_ref):
    width = BIN * sigma_ref
    groups = {}
    for p in pts:
        groups.setdefault(math.floor(p[0] / width), []).append(p)
    out = []
    for g in groups.values():
        med = wmedian([p[1] for p in g], [p[2] for p in g])
        mad = wmedian([abs(p[1] - med) for p in g], [p[2] for p in g])
        keep = [p for p in g if abs(p[1] - med) <= max(TRIM_FLOOR, TRIM_K * mad)]
        w = sum(p[2] for p in keep)
        if keep and w > 0:
            out.append((sum(p[0] * p[2] for p in keep) / w, sum(p[1] * p[2] for p in keep) / w, w))
    return sorted(out)


def theil_sen(nb):
    slopes = [(b[1] - a[1]) / (b[0] - a[0]) for i, a in enumerate(nb) for b in nb[i + 1:] if b[0] != a[0]]
    m = median(slopes) if slopes else 0.0
    return m, median([p[1] - m * p[0] for p in nb])


def screened(b):
    b = list(b)
    most, dropped = int(len(b) * SCREEN_SHARE), 0
    while len(b) >= MIN_BINS and dropped < most:
        miss = []
        for i, p in enumerate(b):
            nb = [b[j] for j in range(max(0, i - REACH), min(len(b), i + REACH + 1)) if j != i]
            m, c = theil_sen(nb)
            miss.append(p[1] - (c + m * p[0]))
        mad = sorted(abs(x) for x in miss)[len(miss) // 2]
        worst = max(range(len(b)), key=lambda i: (abs(miss[i]), -i))
        if abs(miss[worst]) <= max(SCREEN_FLOOR, SCREEN_K * mad):
            break
        b.pop(worst)
        dropped += 1
    return b


def full(b):
    return len(b) >= MIN_BINS and sum(p[0] < 0 for p in b) >= MIN_SIDE and sum(p[0] > 0 for p in b) >= MIN_SIDE


class Pchip:
    """Monotone cubic Hermite through (x, y), Fritsch-Carlson interior slopes, scipy's one-sided end rule; flat outside."""

    def __init__(self, xs, ys):
        self.x, self.y = list(xs), list(ys)
        n = len(xs)
        h = [xs[i + 1] - xs[i] for i in range(n - 1)]
        dl = [(ys[i + 1] - ys[i]) / h[i] for i in range(n - 1)]
        if n == 2:
            self.d = [dl[0], dl[0]]
            return
        d = [0.0] * n
        for k in range(1, n - 1):
            if dl[k - 1] * dl[k] > 0:
                w1, w2 = 2 * h[k] + h[k - 1], h[k] + 2 * h[k - 1]
                d[k] = (w1 + w2) / (w1 / dl[k - 1] + w2 / dl[k])
        d[0] = self._end(h[0], h[1], dl[0], dl[1])
        d[-1] = self._end(h[-1], h[-2], dl[-1], dl[-2])
        self.d = d

    @staticmethod
    def _end(h0, h1, m0, m1):
        d = ((2 * h0 + h1) * m0 - h0 * m1) / (h0 + h1)
        sg = lambda v: (v > 0) - (v < 0)
        if sg(d) != sg(m0):
            return 0.0
        if sg(m0) != sg(m1) and abs(d) > abs(3 * m0):
            return 3 * m0
        return d

    def __call__(self, x):
        xs, ys = self.x, self.y
        if x <= xs[0]:
            return ys[0]
        if x >= xs[-1]:
            return ys[-1]
        i = max(j for j in range(len(xs) - 1) if xs[j] <= x)
        h = xs[i + 1] - xs[i]
        t = (x - xs[i]) / h
        h00, h10, h01, h11 = 2 * t ** 3 - 3 * t ** 2 + 1, t ** 3 - 2 * t ** 2 + t, -2 * t ** 3 + 3 * t ** 2, t ** 3 - t ** 2
        return h00 * ys[i] + h10 * h * self.d[i] + h01 * ys[i + 1] + h11 * h * self.d[i + 1]


def fit_expiry(rows, E, P, r, q, sigma_ref):
    """A Pchip for expiry E, or None (too few bins in the last hour and in the whole session)."""
    for last_hour in (True, False):
        b = screened(binned(rows_to_points(rows, E, P, r, q, last_hour), sigma_ref))
        if full(b):
            return Pchip([p[0] for p in b], [p[1] for p in b])
    return None


class Smile:
    """One underlying's fitted expiries; IV for any listed contract by the term rule (P is the vol date: level 1)."""

    def __init__(self, fits, r, q):
        self.fits, self.r, self.q = fits, r, q

    def iv(self, E, k, s0, now):
        T0 = (E - now).total_seconds() / YEAR
        if T0 <= 0:
            return None
        x0 = math.log(k / (s0 * math.exp((self.r - self.q) * T0))) / math.sqrt(T0)
        if E in self.fits:
            return self.fits[E](x0)
        before = [e for e in self.fits if e < E]
        after = [e for e in self.fits if e > E]
        if before and after:
            a, b = max(before), min(after)
            Ta, Tb = ((a - now).total_seconds() / YEAR), ((b - now).total_seconds() / YEAR)
            wa, wb = self.fits[a](x0) ** 2 * Ta, self.fits[b](x0) ** 2 * Tb
            return math.sqrt((wa + (wb - wa) * (T0 - Ta) / (Tb - Ta)) / T0)
        return self.fits[max(before) if before else min(after)](x0)


def smiles(lse_rows, P, now, ivf):
    """{underlying: Smile} from the rows of each underlying's roots, grouped by their expiry time."""
    out = {}
    for und, roots in ROOTS.items():
        groups = {}
        for root in roots:
            for row in lse_rows.get(root) or []:
                try:
                    E = VM.expiry(root, date.fromisoformat(str(row.get("expiry"))[:10]))
                except ValueError:
                    continue
                groups.setdefault(E, []).append(row)
        q = VM.Q[und]
        idx = und if und in PAIR else next(i for i, e in PAIR.items() if e == und)
        fits = {}
        for E, rows in groups.items():
            ref = ivf[idx]((E - now).total_seconds() / 86400)
            f = fit_expiry(rows, E, P, VM.R, q, ref)
            if f:
                fits[E] = f
        if fits:
            out[und] = Smile(fits, VM.R, q)
    return out


# ------------------------------------------------------------------ GEX from the contracts
def legs(raw, sym, now, iv_of):
    today = now.astimezone(NY).date()
    out, strikes = [], set()
    for root, d, k, coi, poi in VM.occ_rows(raw["occ_" + sym]):
        if root not in VM.STANDARD[sym] or not 0 <= (d - today).days <= VM.MAX_DTE:
            continue
        E = VM.expiry(root, d)
        if E <= now:
            continue
        strikes.add(k)
        if (E - now).total_seconds() / 86400 > VM.MAX_DTE + 1e-9:  # max_dte from now, to the second (engine rule)
            continue
        iv = None if d == today else iv_of(E, k)
        for cp, oi in (("C", coi), ("P", poi)):
            if oi > 0 and iv:
                out.append({"root": root, "d": d, "cp": cp, "k": k, "t": (E - now).total_seconds() / YEAR, "oi": oi, "iv": iv})
    return out, sorted(strikes)


def nearest_tie(strikes, s):
    """Equal exposure: the strike nearer the price, then the lower strike (decision 005)."""
    return min(strikes, key=lambda k: (abs(k - s), k))


def aggregate(raw, idx, etf, now, sm):
    S = json.loads(raw[VM.YSYM[idx]])["chart"]["result"][0]["meta"]["regularMarketPrice"]
    Se = json.loads(raw[VM.YSYM[etf]])["chart"]["result"][0]["meta"]["regularMarketPrice"]
    s_idx = sm[idx]
    s_etf = sm.get(etf, s_idx)
    li, istrikes = legs(raw, idx, now, lambda E, k: s_idx.iv(E, k, S, now))
    le, _ = legs(raw, etf, now, lambda E, k: s_etf.iv(E, k, Se, now))
    gaps = sorted(b - a for a, b in zip(istrikes, istrikes[1:]))
    tol, ratio = 0.75 * gaps[len(gaps) // 2], S / Se
    L = [(r["k"], r["cp"], r["oi"], S, r["k"], VM.Q[idx], r["t"], r["iv"]) for r in li]
    lo, hi = {"SPX": (9.5, 10.5), "NDX": (38.0, 45.0)}[idx]
    if lo <= ratio <= hi:
        L += [(VM.snap_to(r["k"] * ratio, istrikes, tol), r["cp"], r["oi"], Se, r["k"], VM.Q[etf], r["t"], r["iv"]) for r in le]

    def dollar(leg, move=1.0):
        _, cp, oi, s, k, q, t, iv = leg
        s = s * move
        return (1 if cp == "C" else -1) * oi * VM.gamma(s, k, t, q, iv) * 100 * s * s * 0.01

    by = {}
    for leg in L:
        v = dollar(leg)
        b = by.setdefault(leg[0], {"call": 0.0, "put": 0.0, "abs": 0.0})
        b["call" if leg[1] == "C" else "put"] += v
        b["abs"] += abs(v)

    def best(keys, val):
        keys = list(keys)
        if not keys:
            return None
        top = max(val(k) for k in keys)
        return nearest_tie([k for k in keys if val(k) == top], S)
    cw = best((k for k in by if k >= S and by[k]["call"]), lambda k: abs(by[k]["call"]))
    pw = best((k for k in by if k <= S and by[k]["put"]), lambda k: abs(by[k]["put"]))
    ag = best(by, lambda k: by[k]["abs"])
    mp = best(by, lambda k: by[k]["call"] + by[k]["put"])
    grid = [(1 - 0.05) + 0.10 * i / 200 for i in range(201)]
    prof = [(S * m, sum(dollar(leg, m) for leg in L)) for m in grid]
    xs = [p0 + (p1 - p0) * (-v0) / (v1 - v0) for (p0, v0), (p1, v1) in zip(prof, prof[1:]) if v0 * v1 < 0]
    return {"spot": S, "legs": len(L), "net": sum(b["call"] + b["put"] for b in by.values()),
            "call_total": sum(b["call"] for b in by.values()), "put_total": sum(b["put"] for b in by.values()),
            "cw": cw, "pw": pw, "ag": ag, "mp": mp, "zg": min(xs, key=lambda x: abs(x - S)) if xs else None,
            "fitted": {u: len(s.fits) for u, s in sm.items()}, "iv_of": (s_idx, S, s_etf, Se)}


# ------------------------------------------------------------------ synthetic LSE rows (a known smile)
def true_iv(x, base):
    """The planted smile: put skew, a little curvature, bounded."""
    return min(1.5, max(0.05, base * (1 - 0.10 * x + 0.035 * x * x)))


def synthetic_rows(raw, P, now, ivf, seed, noise=0.002):
    """LSE-shaped rows for every listed contract within 12% of the price, 1-46 days out: mostly last-hour trades,
    some earlier, a few before the open (filtered), planted stale prints, and thin expiries (every 6th) so the term
    rule is exercised. `noise` (vol, per row) above ~0.01 makes the MAD trim and the screen's MAD limit, not their
    floors, decide."""
    rnd = random.Random(seed)
    o, c = session_bounds(P)
    out = {}
    for und, roots in ROOTS.items():
        s = json.loads(raw[VM.YSYM[und]])["chart"]["result"][0]["meta"]["regularMarketPrice"]
        idx = und if und in PAIR else next(i for i, e in PAIR.items() if e == und)
        exps = sorted({d for root, d, *_ in VM.occ_rows(raw["occ_" + und]) if root in roots and 1 <= (d - P).days <= 46})
        thin = set(exps[3::6])
        for root, d, k, *_ in VM.occ_rows(raw["occ_" + und]):
            if root not in roots or d not in exps or abs(k / s - 1) > 0.12:
                continue
            if d in thin and rnd.random() > 0.08:
                continue
            E = VM.expiry(root, d)
            base = ivf[idx](max((E - now).total_seconds() / 86400, 0.5))
            for cp in ("call", "put"):
                u = rnd.random()
                t = (c - timedelta(seconds=rnd.uniform(0, 3500)) if u < 0.7 else
                     o + timedelta(seconds=rnd.uniform(0, (c - o).total_seconds() - 3700)) if u < 0.95 else
                     o - timedelta(minutes=rnd.uniform(1, 60)))
                px = s * (1 + rnd.gauss(0, 0.0008))
                T = (E - t).total_seconds() / YEAR
                if T <= 0:
                    continue
                x = math.log(k / (px * math.exp((VM.R - VM.Q[und]) * T))) / math.sqrt(T)
                iv = true_iv(x, base) + rnd.gauss(0, noise) + (0.12 if rnd.random() < 0.02 else 0.0)
                out.setdefault(root, []).append({
                    "contract_type": cp, "strike": k, "expiry": d.isoformat(), "iv": round(iv, 7),
                    "greeks_underlying_price": round(px, 2), "volume_today": 0 if rnd.random() < 0.1 else rnd.randint(1, 60),
                    "last_trade_at": t.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S.") + f"{rnd.randint(0, 999999999):09d}"})
    return out


# ------------------------------------------------------------------ the engine, on the same bytes
class StubLse:
    """The engine's LSE client: session P's rows per root, nothing else, never the network."""

    def __init__(self, rows, P):
        self.rows, self.P = rows, P

    def session_chain(self, root, session, **filters):
        return {"rows": self.rows[root], "landed": True} if session == self.P and self.rows.get(root) else None

    def cached(self, root, session):
        return self.session_chain(root, session)


def engine(raw, lse_rows, P, now, cfg_path, idx):
    from gexsys import config as cfgmod
    from gexsys.pipeline import run_once
    from gexsys.providers.occ import OccProvider
    mk = lambda: OccProvider(cache_dir=None, opener=VM.opener_for(raw), clock=lambda: now.timestamp(), lse=StubLse(lse_rows, P))
    snap = mk().fetch_snapshot(idx, 45, True)
    return run_once(cfgmod.load(cfg_path), mk()), snap


def ivfs(raw, now):
    sessions = sorted(VM.bars(raw["^GSPC_1mo"]))
    out = {}
    for idx in ("SPX", "NDX"):
        out[idx], vd = VM.vols(raw, idx, sessions, now)
    return out, vd


def compare(raw, lse_rows, P, now):
    ivf, vd = ivfs(raw, now)
    if vd != P:
        raise SystemExit(f"the LSE session {P} is not the vol date {vd}: the level rule a(T) is not covered by this tool yet")
    sm = smiles(lse_rows, P, now, ivf)
    bad = 0
    for cfg, idx, etf in (("configs/free_es.json", "SPX", "SPY"), ("configs/free_nq.json", "NDX", "QQQ")):
        res, snap = engine(raw, lse_rows, P, now, cfg, idx)
        s = res["summary"]
        print(f"\n{idx}+{etf}  engine source {snap.source}  smile session {P}  asof {now:%Y-%m-%d %H:%M:%S}Z")
        if idx not in sm:
            print("  no independent smile for the index: nothing to compare")
            bad += snap.source == "occ+lse"
            continue
        ind = aggregate(raw, idx, etf, now, sm)
        s_idx, S, _, _ = ind["iv_of"]
        worst, n = 0.0, 0
        for c in snap.contracts:
            if c.root not in ROOTS[idx] or c.iv is None:
                continue
            mine = s_idx.iv(c.expiration, c.strike, S, now)
            worst, n = max(worst, abs(c.iv - mine) if mine else float("inf")), n + 1
        print(f"  fitted expiries (independent): {ind['fitted']}   legs {ind['legs']}")
        p = lambda x: (x or {}).get("price") if isinstance(x, dict) else x
        rel = lambda a, b: abs(a - b) / max(abs(b), 1e-300)
        checks = [
            ("contract IVs", f"{n} compared", f"max |diff| {worst:.1e}", "<= 1e-9", worst <= TOL["iv"] and n > 0),
            ("net GEX $/1%", s["net"], ind["net"], "rel", rel(s["net"], ind["net"]) <= TOL["gex_rel"]),
            ("call GEX", s["call_total"], ind["call_total"], "rel", rel(s["call_total"], ind["call_total"]) <= TOL["gex_rel"]),
            ("put GEX", s["put_total"], ind["put_total"], "rel", rel(s["put_total"], ind["put_total"]) <= TOL["gex_rel"]),
            ("call wall", p(s["call_wall"]), ind["cw"], "same", p(s["call_wall"]) == ind["cw"]),
            ("put wall", p(s["put_wall"]), ind["pw"], "same", p(s["put_wall"]) == ind["pw"]),
            ("abs gamma strike", p(s["abs_gamma"]), ind["ag"], "same", p(s["abs_gamma"]) == ind["ag"]),
            ("largest +GEX", p(s["max_positive"]), ind["mp"], "same", p(s["max_positive"]) == ind["mp"]),
            ("zero gamma", p(s["zero_gamma"]), ind["zg"], "pts",
             (p(s["zero_gamma"]) is None and ind["zg"] is None) or
             (None not in (p(s["zero_gamma"]), ind["zg"]) and abs(p(s["zero_gamma"]) - ind["zg"]) <= TOL["zg"])),
        ]
        for name, a, b, how, ok in checks:
            bad += not ok
            print(f"  {'OK  ' if ok else 'DIFF'} {name:17s} engine {a!s:>24}   independent {b!s:>24}   ({how})")
        m = res.get("mapped")
        fac = ((m or {}).get("mapping") or {}).get("factor")
        if fac and p(s["zero_gamma"]) is not None and ind["zg"] is not None:
            mine = round(ind["zg"] * fac / 0.25) * 0.25
            ok = abs(p(m["zero_gamma"]) - mine) <= TOL["fut"]
            bad += not ok
            print(f"  {'OK  ' if ok else 'DIFF'} futures ZG        engine {p(m['zero_gamma'])!s:>24}   independent {mine!s:>24}"
                  f"   (x {fac:.6f}, tick 0.25)")
    print("\nALL MATCH" if not bad else f"\n{bad} DIFFERENCES")
    return bad


def main():
    args = sys.argv[1:]
    cmd = args[0] if args else "synthetic"
    if cmd == "bundle":
        f = Path(args[1])
        b = json.loads((f / "bundle.json").read_text(encoding="utf-8"))
        raw = {k: v.encode("latin-1") for k, v in b["raw"].items()}
        return compare(raw, b["lse"], date.fromisoformat(b["P"]), datetime.fromisoformat(b["now"]))
    raw = VM.fetch_all()
    now = datetime.now(UTC).replace(microsecond=0)
    ivf, vd = ivfs(raw, now)
    if cmd == "synthetic":
        seed = int(args[args.index("--seed") + 1]) if "--seed" in args else 20261128
        noises = [float(args[args.index("--noise") + 1])] if "--noise" in args else [0.002, 0.02]
        bad = 0
        for nz in noises:
            print()
            print(f"=== synthetic LSE rows, seed {seed}, noise {nz}, session {vd}")
            bad += compare(raw, synthetic_rows(raw, vd, now, ivf, seed, nz), vd, now)
        return bad
    if cmd == "capture":
        cache = Path(os.environ["LOCALAPPDATA"]) / "gexsys" / "lse" / "chains"
        lse_rows = {}
        for root in sum(ROOTS.values(), ()):
            f = cache / f"{root}_{vd.isoformat()}.json"
            d = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
            if d.get("landed"):
                lse_rows[root] = d.get("rows") or []
        missing = [r for r in sum(ROOTS.values(), ()) if r not in lse_rows]
        if missing:
            print(f"not landed for {vd}: {', '.join(missing)} (nothing saved; try after LSE serves that session)")
            return 1
        out = store() / f"{vd.isoformat()}_{now:%H%M%S}"
        out.mkdir(parents=True, exist_ok=True)
        (out / "bundle.json").write_text(json.dumps({"P": vd.isoformat(), "now": now.isoformat(), "lse": lse_rows,
                                                     "raw": {k: v.decode("latin-1") for k, v in raw.items()}}), encoding="utf-8")
        print(f"saved {out}")
        return compare(raw, lse_rows, vd, now)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
