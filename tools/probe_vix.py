"""Candidate sources for the hosted VIX vs S&P 500 chart: does each answer from GitHub's servers? Prints the HTTP
status, the first raw lines, row count and date range. Runs ONLY on GitHub (.github/workflows/probe.yml): the owner's
PC never requests cboe.com (any subdomain)."""
import os
import sys
import urllib.request

if os.environ.get("GITHUB_ACTIONS") != "true":
    sys.exit("probe_vix runs on GitHub only (the owner's PC never requests cboe.com)")

UA = {"User-Agent": "Mozilla/5.0 (GEX PRO)"}
CANDIDATES = [
    ("Cboe VIX history", "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"),
    ("FRED VIXCLS", "https://fred.stlouisfed.org/graph/fredgraph.csv?id=VIXCLS"),
    ("FRED SP500", "https://fred.stlouisfed.org/graph/fredgraph.csv?id=SP500"),
    ("Yahoo ^GSPC 5y", "https://query1.finance.yahoo.com/v8/finance/chart/%5EGSPC?range=5y&interval=1d"),
    ("Yahoo ^VIX 5y", "https://query1.finance.yahoo.com/v8/finance/chart/%5EVIX?range=5y&interval=1d"),
]
for name, url in CANDIDATES:
    print(f"==== {name}: {url}")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
            body = r.read().decode("utf-8", "replace")
            print("status", r.status, "type", r.headers.get("Content-Type"), "bytes", len(body))
    except Exception as e:
        print("FAILED", type(e).__name__, e)
        continue
    if body.lstrip().startswith("{"):
        import json
        d = json.loads(body)["chart"]["result"][0]
        ts, cl = d["timestamp"], d["indicators"]["quote"][0]["close"]
        from datetime import datetime, timezone
        f = lambda t: datetime.fromtimestamp(t, timezone.utc).date().isoformat()
        print("rows", len(ts), "range", f(ts[0]), "->", f(ts[-1]), "first", list(zip(map(f, ts[:3]), cl[:3])))
    else:
        lines = body.splitlines()
        print("\n".join(lines[:5]))
        print("rows", len(lines) - 1, "range", lines[1].split(",")[0], "->", lines[-1].split(",")[0], "| last", lines[-1])
