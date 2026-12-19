# INTRAQ: NQ / ES options gamma-exposure levels for TradingView

An analytical system that turns options chains (SPX/SPY, NDX/QQQ, or CME ES/NQ futures options)
into **modeled** gamma-exposure (GEX) levels for NQ/MNQ and ES/MES traders. It does not trade and
does not predict.

INTRAQ was called GEX PRO until 18 Dec 2026. Records from before then (the journal, the decisions, the study
definitions, saved track-record files) keep the old name, and so do the internal names: the code packages
(`gexpro`, `gexsys`), the data folder `%LOCALAPPDATA%\gexsys` and the `GEXPRO_*` settings. The GitHub repositories
were renamed the same night: `WSEVwevx/intraq` (was `gex-pro`, so the site moved to https://wsevwevx.github.io/intraq/)
and the private `WSEVwevx/intraq-data` (was `gex-pro-data`).

```
provider ─► normalize ─► GEX engine ─► levels ─► futures mapping ─► { local dashboard, Pine payload, alerts }
```

TradingView can't call external APIs, and Pine Seeds is closed to new repositories (see
[ADR-001](docs/ADR-001-architecture.md)). So:

* the **service** computes everything and serves a live local **dashboard**;
* the **Pine v6 indicator** draws the levels from a text **payload** you paste in. It maps them to
  the futures chart live and shows how fresh the data is.

## User guide (one screen)

**Open it.** It starts by itself when you sign in to Windows (a shortcut in the Startup folder), or double-click
the **INTRAQ** desktop shortcut (make it once with `python tools/make_shortcut.py`), or `START.bat`. It opens in its
own window. On trading days from 05:00 ET to 30 minutes after the close it keeps running with no window open; at
other times, closing the last window stops it about 3 minutes later. The hosted copy is at
https://wsevwevx.github.io/intraq/.

**On trading days, keep the PC plugged in and the lid open.** From 05:00 ET to 30 minutes after the close the app
keeps the PC and its screen from going to sleep, so the 09:30 plan freezes and the live data keeps flowing. It cannot
wake a PC that is already asleep or off; a morning it misses is rebuilt later from GitHub's save (the "Rebuilt" badge
below).

**Read the levels** (Levels page, NQ or ES at the top):
* the big number is the price the levels are measured from, with its time;
* the **regime**: positive gamma = hedging leans against moves; negative = moves can extend;
* **zero gamma** is the flip between the two; the **call wall** and **put wall** are the largest call and put
  positions above and below; **±1σ** is the day's expected move;
* the sentence under the price says the same in words. Every "?" opens the explanation.

**What the badge under the price means:**
* `Tradier full chain (this PC) · quotes 3:59 PM ET · OCC OI (end of day)`: the usual one on this PC since 5 Dec:
  every quoted contract from your Tradier account (read-only), with the quotes' time. If Tradier fails, the OCC
  estimate below takes over and Data health says why;
* `Estimate · OCC OI (end of day) + VIX-family vols`: open interest from the last close, one implied vol per expiry;
* `… + LSE live smile (10:42:05 AM ET)`: in session, each strike's vol from today's option trades, 0DTE included,
  with the time of the newest trade (this PC only, with an LSE key). The chip "Vol live" says the same; once the
  newest trade is 5 minutes older than the calculation it reads "Vol from HH:MM ET (stream quiet)" in amber;
* `… + LSE smile (Nov 27)`: outside the session, or before today's trades fit, each strike's vol from that
  session's smile (this PC only, with an LSE key);
* `Rebuilt 2:02 PM ET`: this PC was off that morning, so the levels were rebuilt later from GitHub's save made before
  the open, using only data from before the open.

**Copy the paste.** "Copy for TradingView" puts the levels on the clipboard for the Pine indicator
([setup](docs/TRADINGVIEW_SETUP.md)). A new paste comes every 30 minutes (and at 9:45 AM ET) from the same calculation
as the Levels page; the paste marks its provider and that the levels are an estimate, and the button says when
they are from.

**When something looks old,** open **Data health**: every source, when it last worked, and why it failed. **Math check**
there re-derives today's numbers independently. **About** shows the version, and whether GitHub has a newer one (then
`git pull` and start it again; it never updates itself).

**Your data** lives in `%LOCALAPPDATA%\gexsys`. `python -m gexpro backup` zips what is worth keeping;
`python -m gexpro restore <zip>` puts it back without overwriting anything.

Not investment advice. Levels are estimates. What it cannot do: [docs/LIMITATIONS.md](docs/LIMITATIONS.md). Changes:
[CHANGELOG.md](CHANGELOG.md).

## Everyday use (details)

**Double-click `START.bat`.** It starts the service with free data (OCC open interest for SPX + SPY options for ES,
NDX + QQQ for NQ, with implied vols from the VIX-family closes) and opens the website at http://127.0.0.1:8765. With an
LSE key on this PC, each strike gets its own vol: from today's live option trades in session, else the previous
session's smile. See [Daily use](docs/REALTIME_SETUP.md).

## Developer quick start (Windows PowerShell; macOS/Linux are the same with `python3`)

```bash
pip install -r requirements.txt
```

```bash
python -m unittest discover -s tests -t .
```

Every check at once (tests, lint, pricing, independent math, live audit, hosted data; `--quick` skips the live ones):

```bash
python tools/check.py
```

```bash
python -m gexsys demo --market NQ
```

```bash
python -m gexpro serve --config configs/nq_demo_synthetic.json --config configs/es_demo_synthetic.json
```

Then open http://127.0.0.1:8765. The demo data is **SYNTHETIC** and labeled as such everywhere.

With real data (see [DATA_PROVIDERS](docs/DATA_PROVIDERS.md)):

```bash
python -m gexsys snapshot --config configs/free_es.json
```

```bash
python -m gexpro serve --auto
```

Other commands: `replay --market NQ` (level-stability statistics over stored snapshots) and
`sensitivity --config <cfg>` (levels under every dealer-positioning model).

## TradingView

1. Add the **INTRAQ** indicator: the website's **Indicator** page always has the current code (Copy
   code, or Download .pine), with install steps. It reads `pine/nq_es_gex_levels.pine` directly, so every
   edit to the script shows up there.
2. Click **Copy for TradingView** on the website and paste into the indicator's **Levels payload**: one paste
   serves NQ and ES charts.

Details, the repainting notes and the **manual validation checklist** (the script shows no errors in
TradingView's Pine Editor but has not been tested on a chart automatically) are in
[TRADINGVIEW_SETUP](docs/TRADINGVIEW_SETUP.md).

## Configurations

| File | Market | Options source | Notes |
|---|---|---|---|
| `configs/free_nq.json` | NQ/MNQ | NDX + QQQ: OCC open interest + Yahoo VIX-family closes | **used by START.bat** and the hosted site |
| `configs/free_es.json` | ES/MES | SPX + SPY: OCC open interest + Yahoo VIX-family closes | **used by START.bat** and the hosted site |
| `configs/es_fop_csv.json` | ES/MES | ES futures options (CSV) | identity mapping; points at the hand-made sample file |
| `configs/*_demo_synthetic.json` | NQ / ES | synthetic | demo only |

Unknown or misspelled config keys are rejected. Invalid combinations are rejected too, for example
QQQ with `offset` mapping, `include_etf` on an ETF source, or SPX options for NQ.

## Conventions in one paragraph

GEX = sign × OI × Γ × multiplier × S² × 0.01: dollars of modeled dealer delta change per 1%
move. Units `usd_per_point` and `delta_per_point` are also available.

The default sign is the *conventional approximation*: dealers long calls, short puts. That is an
assumption, not observed positioning.

Zero gamma is estimated by re-pricing every contract's gamma over a ±5% price grid (sticky-strike)
and taking the sign change nearest the reference price. It is reported only if a crossing exists.

Walls are the strikes with the largest call-side and put-side gamma exposure.

Full details: [METHODOLOGY](docs/METHODOLOGY.md). Caveats: [LIMITATIONS](docs/LIMITATIONS.md).

## Website

A terminal-style workspace: a command line (type `LIVE`, `TRK`, `NQ`, `ES`, `COPY`, `LIGHT`, `HELP` and press
Enter, or press `/`), a ticker strip with both markets, a sidebar of pages (keys `1`-`9`, `0`), and an **Explain**
panel (the `?` on every module, the Explain button in the top bar, or `X`) that says in plain English
what each module shows and what to watch, with the live numbers for the current market. The screen stays
clean by default; **Notes** in the sidebar (or `D`) adds a one-line note under each number. A sun/moon button in the top
bar (or `T`, or the `LIGHT` / `DARK` commands) switches between night and light mode; the choice is saved in
your browser, and the first visit follows your system setting.

* **Market tape:** a scrolling strip across the top with real quotes for ES, NQ, SPX, NDX, Dow, Russell,
  VIX, the dollar index, the 10-year yield, gold, oil, BTC, ETH, SOL, NVDA, AAPL, MSFT and TSLA: price
  and change from the previous close (Yahoo Finance's public data; exchange prices delayed). Hover to
  pause; hover a quote for its time.
* **Heatmap:** NQ or ES futures candles (1, 5 or 15 minutes; Yahoo Finance, delayed; times in ET) drawn
  with TradingView's free Lightweight Charts library, with GEX history painted underneath: one column per
  candle, each band the net dealer gamma at that price (blue positive, orange negative, brighter = more),
  the walls where they held an hour or more, a marker at each 9:30 open, and at the right edge the latest
  GEX profile with today's C1 / C2, P1 / P2, Ab1 and 0DTE flip. Today / 2 days / All ranges, a colour
  scale, hover for the numbers. History grows as snapshots are saved (about 12 days in the app, 5 hosted).
* **Screener:** the stocks that move NQ / ES: the biggest index weights (following the NQ / ES switch) with
  today's and extended-hours moves, points contribution to the future, relative volume, a 20-day
  sparkline and the next earnings, plus what the options market prices in for each report in index
  points. Click any of the top 15 for its chart (today's 5-minute candles or 3 months of daily).
* **Live table:** a strike ladder like a trader's GEX matrix: net DEX, net GEX, net OI and net volume
  for every strike near price, in futures prices, with level chips (C1-C5, P1-P5, Ab1-Ab3, zero gamma,
  walls, expected move), the price row highlighted and a hover readout. An expiry strip on top picks
  which expirations it adds up (the nearest, every Friday, every monthly, then the rest pooled); a side
  panel shows net GEX and DEX for that pick, the key levels with distances, and put/call activity.
* **Track record:** every session's plan (the levels from the last calculation timestamped before the
  09:30 ET open, frozen once) graded after the close against the index's open, high, low and close:
  expected-move hit rate, walls held when touched, zero-gamma crosses, bias calls against a baseline,
  range by gamma regime, each with a 95% range. Missed sessions are listed. The hosted site commits every
  plan and grade to the public `track-record` branch,
  where `history.csv` holds every session ever graded (kept forever; the local app syncs its copy from it). Plus a **historical backtest** of the expected-move
  band from VIX (S&P 500, since 1990) and VXN (Nasdaq-100, since 2009): by year, by vol level, and the
  distribution of daily moves against a normal curve. Hypothetical, not trading results.
  **How price reacted at each level:** the first time price traded to each 9:30 level, whether it bounced, broke
  or stalled 5, 15 and 60 minutes later on 1-minute futures, against random strikes at the same distance on
  other days; a verdict only with 15+ touches and a difference that survives a Holm correction across the
  whole page (day-clustered t tests), so at most 5% of pages show any false verdict (`tools/stress/reaction_null.py`).
  Each graded session's 1-minute bars are kept with the track record (`trackrecord/reactions.py`).
* **Library:** a course in 26 short lessons in six chapters (options basics, dealers and the Greeks, GEX,
  volatility, the INTRAQ levels, using INTRAQ), each with key points, a worked example, diagrams, a
  link into the terminal and a quick check; search; progress saved in your browser. Every Explain panel
  links to its lesson.
* **Glossary:** 72 terms (every word on the site and the indicator), by topic or A to Z, each with where
  you see it and its lesson; Explain panels link to the terms they mention.
* **Levels:**
  - regime, price and net-GEX cards;
  - today's plan: the zones around C1 / P1 and the flip with what each means, the day's ±1σ range,
    the data releases still ahead and drivers reporting before the next open;
  - what changed today: every level move since the 6 pm ET session start, and the levels at the 9:30 open;
  - market stats: put/call OI and volume, ATM IV, nearest-expiration share, changes since the last update;
  - a level ladder with explanations;
  - a GEX-by-price chart;
  - max pain and gamma by expiration;
  - level history: every session since the track record started, with its zero gamma, walls, abs gamma and
    ±1σ band from before the open, the day's range and close, and whether each wall held, broke or was not
    reached (a chart and a table).
* **Briefings** (the local app also copies in the ones the hosted site wrote while your PC was off): a NY AM briefing at 9:00 AM ET on trading days and an Asia session briefing at 7:00 PM ET
  the evening before each trading day: both markets' regime, levels, expected range, bias and game plan, the
  relevant calendar (overnight Asia/Europe events for the Asia one) and market-moving posts. A Windows
  notification when each is written; a missed one is written late when the app starts. A **weekly recap**
  after the week's last close says how the market moved and what was behind it in under 10 sentences (index
  moves, breadth across about 500 stocks, each stock's share of the index move, sectors, earnings reactions,
  economic data, yields, oil and the dollar), with headlines from the biggest days.
* **Big trader positioning** (Bias page): the CFTC's weekly report for the ES and NQ E-minis, leveraged funds
  and asset managers, each ranked against its own last 3 years. Background only, not part of the bias score.
* **Data health:** every outside source (OCC open interest, Yahoo prices and candles, ForexFactory, Truth Social,
  slickcharts, the CFTC, plus the briefings, the track record's closing prices, on this PC LSE's option data and its
  live stream, and, on the hosted copy, the site build itself): when it last worked, and whether its last try failed or it is running late or on a backup. A red
  dot on the menu item means something failed.
* **Indicator:** the INTRAQ TradingView script, always the current version, with Copy / Download
  buttons, install steps, version and last-updated time, and the script's recent changes.
* **Backtesting** (under Insight, `BT` or the `PASTES` command): the 9:30 paste exactly as it stood at each
  past session's open (NQ, ES or both), saved permanently with the track record. Pasted in, the indicator
  draws that day's levels, marks the panel "Backtest" with the date and keeps its alerts off. **Whole weeks**
  puts a week in one paste, each day's levels drawn only across that day's session.
* **Bias:** a transparent, rule-based reading of today's positioning:
  - bias and confidence, day type (range / trend / pivot), base case and expected range;
  - a session chart with an illustrative path, ±1σ cone and key levels;
  - a factor-by-factor table showing why. A scenario, not a prediction.
* **News:** this week's economic calendar from ForexFactory's export feed (impact, forecast,
  previous; times in ET), with a header countdown to the next high- or medium-impact USD event.
  Beside it, a feed of Donald Trump's recent Truth Social posts. It comes from Truth Social's
  public API, falls back to the trumpstruth.org archive, and is checked every 5 minutes. Posts
  about market topics (tariffs, the Fed, China, oil, ...) are tagged and highlighted, and a
  "Market-related" filter shows only those.

**Hosted copy:** the same website can run for free on GitHub Pages, rebuilt about every 3 minutes in cash
hours and every 6 minutes overnight while futures trade (hourly otherwise) with the same free data, so you
can open it on any device without your PC. On a phone, "Add to Home Screen" installs it as an app
(`python -m gexpro build-site`, `.github/workflows/website.yml`). A watchdog (`watchdog.yml`) checks every
15 minutes that it is still rebuilding, restarts it when a run gets stuck, and opens a GitHub issue (which
notifies you) if it stays stale. Setup: [docs/HOSTING.md](docs/HOSTING.md).

Only one copy of the service can run at a time. If START.bat is already open, a second copy
prints "INTRAQ is ALREADY RUNNING" and exits. To pick up updates, close the old window first.

## Scheduled updates (every 30 minutes)

The service publishes a TradingView payload every 30 minutes (:00 and :30 ET), plus 09:45 ET, while the futures trade, from the
Sunday 6 pm ET open to the Friday 5 pm close (including Sunday evening, the evening reopen after a
holiday, and holiday mornings such as Thanksgiving, when the futures trade until 1 pm ET); none while they are
halted or on full closures (New Year's Day, Good Friday, Christmas). It sends a
Windows notification (and an optional Discord/webhook message), and the dashboard's **Copy** button
puts the payload on your clipboard. See [REALTIME_SETUP](docs/REALTIME_SETUP.md).

## Documentation

- [Project map: every file, page and route](docs/MAP.md) (start here)
- [Daily use: data and updates every 30 minutes](docs/REALTIME_SETUP.md)
- [Mathematical methodology](docs/METHODOLOGY.md)
- [Data providers](docs/DATA_PROVIDERS.md)
- [Data quality and limitations](docs/LIMITATIONS.md)
- [TradingView setup and validation](docs/TRADINGVIEW_SETUP.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)
- [Feature status: what works and what is unverified](docs/STATUS.md)
- [Architecture: packages, components, adding features](docs/ARCHITECTURE.md)
- [Hosting the website on GitHub Pages](docs/HOSTING.md)
- [Website style guide](docs/style.md)
- Decisions: [ADR-001 (original architecture)](docs/ADR-001-architecture.md), [docs/decisions/](docs/decisions/);
  history and study results: [docs/JOURNAL.md](docs/JOURNAL.md); goals: [docs/VISION.md](docs/VISION.md)

## Layout

Four independent packages; only the app shell joins them (a test enforces it). How to add a
feature: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Every file, page and route: [docs/MAP.md](docs/MAP.md).

```
gexpro/            app shell: website server, hosted-site build, `python -m gexpro serve` (START.bat), the app
                   window, awake (keeps the PC awake in session), context (what briefings and the track record read),
                   studies, archive, catchup (rebuilds a missed morning), health (Data health), and on this PC with
                   Tradier: tradier_archive, tradier_tape, cloud_capture (the private repo)
gexsys/            GEX only: providers/{base,common,tradier,tradier_raw,occ,lse,lse_stream,csvfile,synthetic}, pricing, parity
                   (forwards from put-call parity), engine, levels,
                   smile (previous session's smile), livevol (today's live smile), atomic (whole-file writes), extras,
                   mapping, marketcal, pipeline, storage, alerts, publish (paste every 30 min), export (Pine
                   payload), bias, indicator (script info), service (market workers), component
                   (its website endpoints), audit, replay, config, __main__ (GEX tools CLI)
feeds/             market news: forexfactory (calendar), truthsocial (posts), component
briefings/         NY AM and Asia session briefings: schedule, compose (the text), component
trackrecord/       track record and backtest: score (plan + grading rules), prices (free history), backtest, reactions,
                   occ_series and smile_series (the estimates' own records), component
dashboard/         the website (one page; reads each component's endpoints)
pine/              TradingView Pine v6 indicator (INTRAQ)
configs/           NQ / ES configurations
tests/             unit + integration tests, tests/data synthetic fixtures
tools/             check.py (all checks), verify_math.py, verify_smile.py, verify_livevol.py (independent
                   re-derivations), verify_tradier.py (the Tradier recount), merge_deploy.py, session_watch.py,
                   stress/ (stress tests, run by hand)
docs/              documentation
```

*Not investment advice. Options-positioning models are uncertain. Alerts can be delayed, missed or
duplicated.*
