"""Candidate News and Briefings sources (upgrade plan, Phase 4): does each answer from GitHub's servers, free and
without a key? Prints the HTTP status, the content type, the size and the first raw lines of each answer, so the
report can show a real sample. Runs ONLY on GitHub (.github/workflows/probe.yml): research, nothing is kept.
A source that needs a key, an account or a contact address is not listed (SEC EDGAR asks for a contact: the owner's
call first)."""
import json
import os
import sys
import urllib.request
from datetime import date, timedelta

if os.environ.get("GITHUB_ACTIONS") != "true":
    sys.exit("probe_news runs on GitHub only")

UA = {"User-Agent": "Mozilla/5.0 (GEX PRO source probe)", "Accept": "*/*"}
today = date.today()
ago = (today - timedelta(days=14)).isoformat()
Y = "https://query1.finance.yahoo.com/v8/finance/chart/{}?range=5d&interval=1d"
CANDIDATES = [
    ("ForexFactory week (in use)", "https://nfs.faireconomy.media/ff_calendar_thisweek.json"),
    ("TreasuryDirect upcoming auctions", "https://www.treasurydirect.gov/TA_WS/securities/upcoming?format=json"),
    ("TreasuryDirect auction results", "https://www.treasurydirect.gov/TA_WS/securities/auctioned?format=json&days=7"),
    ("Fed press releases (RSS)", "https://www.federalreserve.gov/feeds/press_all.xml"),
    ("Fed speeches (RSS)", "https://www.federalreserve.gov/feeds/speeches.xml"),
    ("Fed FOMC calendar page", "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"),
    ("NY Fed reverse repo, last two weeks", "https://markets.newyorkfed.org/api/rp/reverserepo/all/results/lastTwoWeeks.json"),
    ("Treasury TGA (Daily Treasury Statement)",
     "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/dts/operating_cash_balance"
     f"?filter=record_date:gte:{ago}&sort=-record_date&page[size]=6"),
    ("FRED Fed balance sheet WALCL (CSV)", "https://fred.stlouisfed.org/graph/fredgraph.csv?id=WALCL"),
    ("FRED reverse repo RRPONTSYD (CSV)", "https://fred.stlouisfed.org/graph/fredgraph.csv?id=RRPONTSYD"),
    ("Yahoo ^VIX9D", Y.format("%5EVIX9D")),
    ("Yahoo ^VIX", Y.format("%5EVIX")),
    ("Yahoo ^VIX3M", Y.format("%5EVIX3M")),
    ("Yahoo ^VVIX", Y.format("%5EVVIX")),
]


def show(body: str, ctype: str) -> None:
    s = body.lstrip()
    if s.startswith("{") or s.startswith("["):
        try:
            d = json.loads(s)
        except ValueError:
            print(s[:600])
            return
        if isinstance(d, dict) and "chart" in d:                  # Yahoo: the last closes with their dates
            r = d["chart"]["result"][0]
            print("closes", list(zip(r.get("timestamp", [])[-3:], r["indicators"]["quote"][0]["close"][-3:])),
                  "meta", {k: r["meta"].get(k) for k in ("symbol", "regularMarketPrice", "regularMarketTime")})
            return
        rows = d if isinstance(d, list) else d.get("data") or d.get("repo", {}).get("operations") or d
        n = len(rows) if isinstance(rows, list) else "-"
        print("rows", n)
        print(json.dumps(rows[:2] if isinstance(rows, list) else rows, default=str)[:900])
        return
    print("\n".join(s.splitlines()[:8])[:900])


for name, url in CANDIDATES:
    print(f"==== {name}: {url}")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
            body = r.read().decode("utf-8", "replace")
            print("status", r.status, "type", r.headers.get("Content-Type"), "bytes", len(body))
    except Exception as e:
        print("FAILED", type(e).__name__, e)
        continue
    show(body, r.headers.get("Content-Type") or "")
