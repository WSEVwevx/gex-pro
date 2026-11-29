"""Hard days (GEX PRO 1.0, the v1 plan's D2): frozen-clock parity runs on days that have not happened yet, with the
network blocked, through tools/parity.py.

  python tools/stress/hard_days.py --out DIR

There are no saved inputs for future days, and re-dating saved ones would put Thanksgiving's missing close on the
wrong day, so every clock gets a SYNTHETIC market built from marketcal's own calendar: VIX-family daily closes on
each trading day of the 35 days before (today's bar too during RTH, as Yahoo serves it), OCC open interest for every
expiry listed within 46 days (SPXW/NDXP/SPY/QQQ daily, SPX/NDX on the AM third Friday), index, ETF and futures
prices. Every
value comes from a fixed seed. Each clock's expected marketcal state is in the table and is checked before it runs.

Writes DIR/inputs/<tag>/ (parity's input format) and DIR/<tag>-<market>.json (parity's output). Run it twice and
`python tools/parity.py compare A B`: byte-identical is the pass (tests/test_hard_days.py)."""
from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import parity  # noqa: E402
from gexsys import marketcal  # noqa: E402

NY = marketcal.NY
# (tag, ET wall time, expected marketcal.session_state, why this clock is hard)
CLOCKS = (
    ("roll-2026-12-10-1200", "2026-12-10T12:00", "RTH", "the December roll week begins"),
    ("sun-2026-12-13-1800", "2026-12-13T18:00", "ETH", "the Sunday Globex open"),
    ("halt-2026-12-14-1730", "2026-12-14T17:30", "CLOSED", "the 17:00-18:00 ET daily halt"),
    ("quad-2026-12-18-1200", "2026-12-18T12:00", "RTH", "quad witching: the AM monthly settled at 09:30"),
    ("early-2026-12-24-1200", "2026-12-24T12:00", "RTH", "the early close (13:00), an hour before it"),
    ("early-2026-12-24-1330", "2026-12-24T13:30", "CLOSED", "after the 13:15 futures halt"),
    ("nye-2026-12-31-1830", "2026-12-31T18:30", "CLOSED", "no evening session before New Year's Day"),
    ("first-2027-01-04-1000", "2027-01-04T10:00", "RTH", "the first session of 2027"),
    ("dst-2027-03-15-1000", "2027-03-15T10:00", "RTH", "the first session after DST (Sun 14 Mar 2027)"),
)
SPOT = {"SPX": 6900.0, "NDX": 25000.0}
ETF = {"SPY": ("SPX", 0.09995), "QQQ": ("NDX", 0.02440)}      # ETF price = index x ratio
STEP = {"SPX": 25, "NDX": 100, "SPY": 1, "QQQ": 1}
ROOTS = {"SPX": ("SPX", "SPXW"), "NDX": ("NDX", "NDXP"), "SPY": ("SPY",), "QQQ": ("QQQ",)}
VOLS = {"VIX1D": 15.0, "VIX9D": 16.0, "VIX": 17.0, "VIX3M": 18.5, "VXN": 21.0}
FUT = {"ES=F": ("SPX", 1.0045), "NQ=F": ("NDX", 1.0050)}
HEADER = ("Series Search Results for {sym}\n\nProducts for this underlying symbol are traded on: \nCBOE \n\n"
          "\t\tSeries/contract\t\tStrike\t\t\tOpen Interest\t\t\t\n"
          "ProductSymbol\tyear\tMonth\tDay\tInteger\tDec\tC/P\tCall\tPut\tPosition Limit\t\n")


def sessions(start: date, end: date) -> list[date]:
    out, d = [], start
    while d <= end:
        if marketcal.is_trading_day(d):
            out.append(d)
        d += timedelta(days=1)
    return out


def last_completed(at: datetime) -> date:
    d = at.astimezone(NY).date()
    while not (marketcal.is_trading_day(d) and marketcal.rth_close_dt(d) <= at):
        d -= timedelta(days=1)
    return d


def level(rnd: random.Random, base: float, n: int, step: float) -> list[float]:
    v, out = base, []
    for _ in range(n):
        v *= 1 + rnd.gauss(0, step)
        out.append(round(v, 2))
    return out


def build(tag: str, wall: str, out: Path) -> None:
    at = datetime.fromisoformat(wall).replace(tzinfo=NY)
    rnd = random.Random(f"hard-days {tag}")
    rth = marketcal.session_state(at) == "RTH"
    today = at.date()
    last = last_completed(at)
    days = sessions(today - timedelta(days=35), last) + ([today] if rth else [])
    out.mkdir(parents=True, exist_ok=True)
    ts = [int(datetime.combine(d, time(9, 30), NY).timestamp()) for d in days]
    for name, base in VOLS.items():
        closes = level(rnd, base, len(days), 0.03)
        meta = {"symbol": "^" + name, "exchangeTimezoneName": "America/Chicago" if name == "VIX" else "America/New_York",
                "regularMarketPrice": closes[-1], "regularMarketTime": int(at.timestamp()) - 60}
        chart = {"chart": {"result": [{"meta": meta, "timestamp": ts, "indicators": {"quote": [{"close": closes}]}}]}}
        (out / f"vol_{name}.json").write_text(json.dumps(chart, separators=(",", ":")) + "\n", encoding="utf-8",
                                               newline="\n")
    prices = {"note": f"SYNTHETIC: tools/stress/hard_days.py, clock {wall} ET, seed 'hard-days {tag}'",
              "yahoo": {}, "futures": {}}
    spot = {}
    for sym, base in SPOT.items():
        path = level(rnd, base, len(days) + 1, 0.008)
        spot[sym], prev = path[-1], path[-2]
        live = int(at.timestamp()) - 60 if rth else int(marketcal.rth_close_dt(last).timestamp())
        prices["yahoo"]["^GSPC" if sym == "SPX" else "^NDX"] = {"regularMarketPrice": spot[sym],
                                                                "chartPreviousClose": prev, "regularMarketTime": live}
    for etf, (sym, ratio) in ETF.items():
        spot[etf] = round(spot[sym] * ratio, 2)
        y = prices["yahoo"]["^GSPC" if sym == "SPX" else "^NDX"]
        prices["yahoo"][etf] = dict(y, regularMarketPrice=spot[etf], chartPreviousClose=round(y["chartPreviousClose"] * ratio, 2))
    for fut, (sym, carry) in FUT.items():
        prices["futures"][fut] = {"price": round(spot[sym] * carry * 4) / 4,
                                  "time": datetime.fromtimestamp(int(at.timestamp()) - 60, timezone.utc).isoformat()}
    (out / "prices.json").write_text(parity.canonical(prices), encoding="utf-8", newline="\n")
    listed = sessions(today, today + timedelta(days=46))
    am = {marketcal.quarterly_expiry(d.year, d.month) for d in listed} | \
         {marketcal.third_friday(d.year, d.month) for d in listed}
    for sym in ROOTS:
        lines = [HEADER.format(sym=sym)]
        s, step = spot[sym], STEP[sym]
        k0, k1 = int(s * 0.94 / step) * step, int(s * 1.06 / step) * step
        for d in listed:
            for root in ROOTS[sym]:
                if root in ("SPX", "NDX") and d not in am:
                    continue
                for k in range(k0, k1 + step, step):
                    w = max(0.05, 1 - abs(k / s - 1) * 9)
                    c, p = int(rnd.uniform(0, 6000) * w), int(rnd.uniform(0, 6000) * w)
                    lines.append(f"{root:<6}\t\t{d.year}\t{d.month:02d}\t{d.day:02d}\t{k}\t000\tC P \t{c}\t{p}\t0\n")
        (out / f"occ_{sym}.txt").write_text("".join(lines), encoding="utf-8", newline="\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    worst = 0
    for tag, wall, state, why in CLOCKS:
        inputs = a.out / "inputs" / tag
        build(tag, wall, inputs)
        parity.CLOCKS = ((tag, wall, state),)
        print(f"-- {tag}: {why}")
        worst = max(worst, parity.run(inputs, a.out))
    return worst


if __name__ == "__main__":
    sys.exit(main())
