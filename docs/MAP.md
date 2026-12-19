# Project map: to change X, open Y

Read this before searching. `tests/test_map.py` keeps it true: every path written here exists, every Python
module in the five packages is listed, every quoted app.js section marker is present, and every `/api/` route is
listed. Names, not line numbers: grep the name, then read with an offset.

The product is INTRAQ (called GEX PRO until 18 Dec 2026). The package `gexpro`, the data folder `gexsys` and the `GEXPRO_*`
settings keep their names (the repositories are `intraq` and `intraq-data`, were `gex-pro` and `gex-pro-data`); history files (journal, decisions, study definitions) keep the old one.

## Packages (who may import whom: `tests/test_architecture.py`)
| Package | Owns | Imports |
|---|---|---|
| `gexsys/` | options data, the GEX math, levels, mapping, the TradingView paste, Bias replay, heatmap | nothing else here |
| `feeds/` | news, posts, ticker quotes, Screener, CFTC positioning | nothing else here |
| `briefings/` | the NY AM / Asia briefs and the weekly recap | nothing else here |
| `trackrecord/` | plans frozen before 09:30, graded after the close; the expected-move backtest | nothing else here |
| `gexpro/` | the app shell: local server, hosted build, archive, studies, Data health | the four above |

## Modules
### gexsys (the GEX engine)
| File | Owns |
|---|---|
| `gexsys/__main__.py` | engine-only command line (`python -m gexsys`); the app is `python -m gexpro` |
| `gexsys/alerts.py` | service-side alerts Pine cannot see (recalc shifts, regime change, staleness) |
| `gexsys/audit.py` | live data audit, `python -m gexsys audit` |
| `gexsys/basis.py` | futures fair value from the cash index (cost of carry) |
| `gexsys/bias.py` | the daily bias: rule-based reading of positioning |
| `gexsys/component.py` | the GEX component: market workers, its routes `/api/all` `/api/levels` `/api/markets` `/api/pine` `/api/indicator` `/api/bias-history` `/api/heatmap` `/api/levels-at` (the Cockpit replay's levels at a past time, from the newest snapshot saved by then: `gexsys/session.py` `levels_at`), its Data health rows, and `build_static` (hosted `all.json`, `indicator.json`, `heatmap-{M}-{tf}.json`, `bias-history-{M}.json`, the pine paste files) |
| `gexsys/config.py` | market config loading and validation (`configs/*.json`) |
| `gexsys/engine.py` | the GEX calculation |
| `gexsys/export.py` | the TradingView payload text |
| `gexsys/extras.py` | extra levels beyond the core set |
| `gexsys/flow.py` | who bought, who sold: each option trade against the newest quote at most 90 s before it (above the mid a buy, below a sell, at the mid the tick test), pure |
| `gexsys/quant/stats.py` | Quant tab: plain-Python statistics (realized and Parkinson variance, moments, coverage, Wilson, histogram) |
| `gexsys/quant/garch.py` | Quant tab: GARCH(1,1) with Student-t errors, maximum likelihood (Nelder-Mead), no numpy |
| `gexsys/quant/history.py` | Quant tab: Tradier daily NDX/SPX/VIX history cache (this PC only; only new days fetched) |
| `gexsys/quant/desk.py` | Quant tab: the Vol desk and Distribution panels from plain inputs (`studies/quant/v6.json`) |
| `gexsys/quant/edge.py` | Quant tab: the Edge lab's system-signal rows (bias, walls, band width, pin): verdicts at the Sidak level over every registered try; the band and pin session counters (also used by `tools/band_studies.py`) |
| `gexsys/quant/options.py` | Quant tab: Options: the at-the-money smile (ours, Tradier's, LSE's trades), the straddle's Greeks, a one-day Taylor P&L and the parity gap, from the newest saved Tradier chain pass; local only |
| `gexsys/quant/regime.py` | Quant tab: Regime: a 2-state HMM (calm/stormy) on 5-minute futures returns, fitted on earlier sessions, filtered probabilities only, and the Bayes switch chance after a big print |
| `gexsys/quant/strategies.py` | Edge lab strategies: four hypothetical rules (`studies/rules/*_v1.json`) run by the Backtesting runner, their statistics (Newey-West, Deflated Sharpe, half-Kelly) and the NDX-SPX Engle-Granger test |
| `gexsys/quant/risk.py` | Quant tab: Risk: one contract's 1-day VaR and ES (historical, normal, GARCH, Cornish-Fisher where valid) and the Kupiec backtest |
| `gexsys/quant/odds.py` | Quant tab: Level odds: the frozen plan's levels as first-passage touch chances, beside the graded record's touch and hold rates |
| `gexsys/bands.py` | level bands: each level's 80% range when open interest, IV and the ETF ratio move; the background runner (docs/METHODOLOGY.md 4f) |
| `gexsys/clock.py` | the charm clock: today's chain repriced at later times in the session (time decay only; docs/METHODOLOGY.md 4e) |
| `gexsys/freshness.py` | how old each number may be before the site says it is behind, by session state (levels, candles, stock prices); the levels ledger's age limits; sent to the page as `freshness` |
| `gexsys/heatmap.py` | Heatmap data: candles + GEX history; local folders + the hosted build's columns |
| `gexsys/hosted.py` | local app only: reads the hosted build's public files (archive index, Bias replay) |
| `gexsys/indicator.py` | the Pine source as shown on the Indicator page |
| `gexsys/ladder.py` | the Live table: exposure by strike and expiry |
| `gexsys/levels.py` | level selection from a GexResult |
| `gexsys/mapping.py` | index price → futures price (frozen at 09:30 for the plan) |
| `gexsys/marketcal.py` | the only source of sessions, holidays, early closes, DST, rolls, expiry times |
| `gexsys/models.py` | the typed data model |
| `gexsys/normalize.py` | chain validation and normalisation |
| `gexsys/pipeline.py` | one cycle: fetch → normalize → GEX → levels → mapping → payload → store → alerts |
| `gexsys/pricing.py` | option prices, Greeks, the IV solver |
| `gexsys/parity.py` | Tradier step 2 math: the V5 quote filter, forward and discount per (root, expiry) from put-call parity (V6, V7), Black-76 on each expiry's own forward, gamma with respect to spot; used by the engine when `engine.forward_math` is on (on in configs/free_*.json since 7 Dec 2026; `gexsys/pipeline.py` runs it on the Tradier chain only) |
| `gexsys/providers/base.py` | provider interface, HTTP retries, rate limits |
| `gexsys/providers/common.py` | shared chain helpers: series, index/ETF pairs, rates, ETF merge |
| `gexsys/providers/csvfile.py` | CSV chain adapter (CME futures options exports) |
| `gexsys/providers/lse.py` | London Strategic Edge client: local only, keyed (`~/.lse_key`), never on GitHub |
| `gexsys/providers/lse_stream.py` | LSE's live option-trade WebSocket: one per app, the session only, newest trade per contract, saved minutes kept for good, bytes capped at 80% of 50 GiB a month; local only |
| `gexsys/providers/tradier.py` | the owner's Tradier chain: full quotes, local only (`~/.tradier_key`, `GEX_TRADIER=1`), read-only, OCC fallback; tiers: 0-7 DTE every refresh (60 s in the session), later expiries every 5 min, expirations once a day |
| `gexsys/providers/tradier_replay.py` | saved Tradier responses served back to the provider with their own Date header (no network): the loader `tools/forward_replay.py`, `tools/replay_recount.py` and the flow test share |
| `gexsys/providers/tradier_raw.py` | every Tradier response kept byte for byte, for good (`%LOCALAPPDATA%/gexsys/tradier_raw/`), durable writes, never deletes |
| `gexsys/datachecks.py` | data checks V1-V4 on the Tradier chain (OI vs OCC, complete chain, quote age by the server's clock, spot vs Yahoo) |
| `gexsys/providers/occ.py` | the chain: OCC open interest + VIX-family vol per expiry + Yahoo prices; each distinct raw file kept gzipped in `%LOCALAPPDATA%/gexsys/occ_cache/raw/<UTC day>/` (never rewritten) |
| `gexsys/providers/synthetic.py` | deterministic chains for tests and demos |
| `gexsys/publish.py` | scheduled TradingView payload publishing |
| `gexsys/replay.py` | historical replay of the calculations |
| `gexsys/service.py` | market workers: background refresh, keep-last-good, the 30-minute paste |
| `gexsys/session.py` | session context: what changed today, levels at the open, reactions |
| `gexsys/smile.py` | per-strike IV smiles from the previous session (LSE), local only |
| `gexsys/livevol.py` | today's smiles from the live stream (0DTE included), with a cross-check of LSE's IVs against the trade prices; local only |
| `gexsys/atomic.py` | whole-or-nothing file writes, one temporary file per writer (the 1 Dec ES failure) |
| `gexsys/logfmt.py` | the one log line format, stamped in UTC with its zone |
| `gexsys/storage.py` | snapshot storage, one JSON per calculation (`%LOCALAPPDATA%/gexsys/snapshots/{M}-{SOURCE}`) |
| `gexsys/timeline.py` | the Bias replay: levels minute by minute, no hindsight |

### feeds
| File | Owns |
|---|---|
| `feeds/component.py` | routes `/api/news` `/api/posts` `/api/quotes` `/api/screener` `/api/positioning`; hosted `news.json` `posts.json` `quotes.json` `screener.json` `screener-charts.json` `positioning.json` |
| `feeds/drivers.py` | Screener: the stocks that move NQ and ES |
| `feeds/forexfactory.py` | the economic calendar |
| `feeds/hostswitch.py` | `GEX_OFF_HOSTS`: keep this PC off named hosts (`install()` refuses them at name lookup for every fetch once the app serves) |
| `feeds/positioning.py` | CFTC Traders in Financial Futures |
| `feeds/quotes.py` | ticker quotes (Yahoo) |
| `feeds/truthsocial.py` | Truth Social posts (refuses GitHub; see Data health) |
| `feeds/weekinfo.py` | what the weekly recap reads |

### briefings
| File | Owns |
|---|---|
| `briefings/component.py` | route `/api/briefings`; hosted `briefings.json` |
| `briefings/compose.py` | brief text from a data snapshot |
| `briefings/morning.py` | the five-block brief (Asia 19:00 ET the evening before, NY AM before the open) |
| `briefings/schedule.py` | when each brief is due |
| `briefings/weekly.py` | the weekly recap |

### trackrecord
| File | Owns |
|---|---|
| `trackrecord/component.py` | routes `/api/trackrecord` `/api/pastes`; hosted `trackrecord.json` `pastes.json`; plans and grades on branch `track-record` |
| `trackrecord/backtest.py` | expected-move backtest from vol indexes |
| `trackrecord/prices.py` | daily bars and vol closes for grading (Yahoo) |
| `trackrecord/reactions.py` | first-touch reactions vs random strikes |
| `trackrecord/score.py` | the plan and its grade |
| `trackrecord/smile_series.py` | the smile estimate's own record, route `/api/trackrecord-smile`, local only; a plan frozen over an hour after its 10:00 freeze is rebuilt (`late`, shared with the OCC record and the look-ahead audit) |
| `trackrecord/occ_series.py` | the OCC estimate's own record: written on GitHub (`OccPublicRecord`, in the folder occ of branch `track-record`, hosted `trackrecord-occ.json` `pastes-occ.json`, from 25 Nov, backfilled from the archive); this PC's read-only copy from git (`OccMirror`, route `/api/trackrecord-occ`); late freezes are rebuilt |
| `trackrecord/tradier_series.py` | the Tradier levels' own record (fix 1, 12 Dec 2026), route `/api/trackrecord-tradier`, local only: frozen from this PC or the 9:20 AM cloud capture (live when GitHub's upload time `cloud_seal` is within the live window), waits for the cloud pull (`defer`), rebuilt/backfilled apart, paired with the OCC record (`studies/tradier_vs_occ_v1.json`) |
| `trackrecord/weeks.py` | a week of 09:30 pastes as one paste |

### gexpro (the app shell)
| File | Owns |
|---|---|
| `gexpro/__main__.py` | the command line: `serve` (START.bat; `--window` adds the idle stop), `build-site` (hosted site), `archive`, `rawsave` |
| `gexpro/components.py` | the component contract and the list of components (`default_components`) |
| `gexpro/context.py` | what components read from each other (brief snapshot, pre-open levels) |
| `gexpro/server.py` | the local website, http://127.0.0.1:8765; `/api/heartbeat` (the page, every 15 s) and the idle stop for the app window (never from 05:00 ET to 30 min after the close, nor when the next session opens within 20 h: weeknights and Sunday evening) |
| `gexpro/awake.py` | keeps the PC and its screen from idle sleep (Modern Standby) from 05:00 ET to 30 min after the close on trading days and through the night before a session (owner, 6 Dec; Windows `SetThreadExecutionState`); state in `/api/about` `awake` |
| `gexpro/about.py` | the version (`gexpro/__init__.py` `__version__`, pyproject matches), the About card (`/api/about`, `POST /api/about/open-folder`, hosted `about.json`), the data folder `%LOCALAPPDATA%\gexsys`, the rotating log, and `python -m gexpro backup` / `restore` |
| `gexpro/mathcheck.py` | the Math check card and its Data health row (local only): every recount step of `tools/check.py` (`--local --only=<step>`, 10 steps), run by the app after each cash close and by `POST /api/mathcheck/run`; `/api/mathcheck` answers the last run and the schedule (needs the `X-GEX-Action: 1` header); the last run and a history kept in `mathcheck.json` beside the snapshots |
| `gexpro/window.py` | the desktop app: `pythonw -m gexpro.window` starts the service hidden (or reuses it) and opens an Edge app window; outside the session hold (05:00 ET to 30 min after the close, or the next open within 20 h) the service stops 3 minutes after the last window closes, never mid-write. The shortcut: `python tools/make_shortcut.py` |
| `gexpro/site.py` | the hosted build: every component's files into `data/`, plus `stamp.txt` |
| `gexpro/health.py` | Data health: route `/api/sources`, hosted `sources.json` |
| `gexpro/archive.py` | the history archive (branch `archive`), route `/api/archive`, hosted `archive.json`; also adds the hosted levels ledger's finished days (`ledger/{M}-OCC/{day}.jsonl.gz`, once each) |
| `gexpro/rawsave.py` | the morning save of raw OCC/Yahoo inputs (branch `raw`) |
| `gexpro/occ_seed.py` | the OCC record's backfill from the `archive` branch (plans, 09:30 pastes, 1-minute bars from 25 Nov), what counts as the occ+vix series, and the git copy for this PC |
| `gexpro/tradier_archive.py` | the Tradier archive (local only, when Tradier is on): each night packs every complete ET day of the saved responses (verbatim tar + compact `.jsonl.xz`), checks V20, uploads to the PRIVATE repo intraq-data (release `YYYY-MM`, manifest in git), downloads back (V19); disk report V21; never deletes |
| `gexpro/cloud_capture.py` | Tradier while this PC is off: the capture times (10 min before the open, every 15 min, 20 min after the close; marketcal), the PC's `PC_ACTIVE_UNTIL` heartbeat that makes the cloud skip (its last good pass + its cadence + 3 min, never the 9:20 seal, which runs every trading day), the capture's pace (both markets at once on one limiter: 115 a minute, 90 at the seal), overnight ES every 30 minutes, 6 PM to 9 AM ET (`night_slots`, off until `OVERNIGHT_ES` is set once the 1-minute captures are proven), the Tradier record graded an hour after the close from the day's seal (`grade`; the pull keeps it where this PC has no file for the session, never over one), the levels-ledger rows each capture writes for the slots since its previous one (writer `cloud`, inside its tar.gz; the pull adds them where this PC has no row, with GitHub's upload time as `proof`), the capture run in the PRIVATE repo intraq-data (`capture.yml` there, its own `TRADIER_KEY` secret), and the PC's pull every 10 min back to the day before its last good pull (SHA-256 checked, never overwrites, snapshots marked `capture: cloud` and sealed with GitHub's upload time `cloud_seal`, raw responses copied to `%LOCALAPPDATA%/gexsys/tradier_raw_cloud/` for the tape, never re-archived); `ready(d)` for the Tradier record; Data health row with the month's Actions minutes and failed runs in a row |
| `gexpro/flow_study.py` | the dealer-sign test (`studies/positioning_v1.json`, local only, route `/api/flow`): the 11:00 AM ET pass rebuilt and checked the same day (`%LOCALAPPDATA%/gexsys/flow/pass/`), the morning's flow added once the tape is final (one file per session and market beside it), M1/M2, one test at 60 sessions; audit L12 |
| `gexpro/record_backup.py` | the Tradier record's copy in the PRIVATE repo's branch `track-record-tradier` (contents API through `Gh`); pending to graded allowed, any other change to a written file refused and shown; also the levels ledger's copy (branch `ledger`, nothing replaced) |
| `gexpro/ledger.py` | the levels ledger (14 Dec 2026): one row per market, source and paste slot (`gexsys/publish.py` `slots_between`; a ledger day is the Globex day): the newest calculation at or before the slot within its age limit, every level in index and futures points, the mapping in force, the paste frozen for that slot; `%LOCALAPPDATA%/gexsys/ledger/{M}-{SOURCE}/{day}.jsonl`, append-only (OS file lock), a row or a reason for every slot from 15 Dec, backfilled before; each paste kept as published in `ledger/pastes/{M}/{day}.jsonl` (rows can wait for the cloud pull); finished Tradier days copied as `.jsonl.gz` to the PRIVATE repo's branch `ledger`; a Data health row per source; audit L13, L14. The hosted build (writer `hosted`, the OCC estimate) writes the same rows into its state on every build; the archive step adds each finished day to the public `archive` branch and prunes the state copy after 8 days; audit L15. The readers: `view` (the shown source's last 5 ledger days, the calculation only, no slot after now) at `/api/ledger` on this PC and `data/ledger-{M}.json` on the hosted site, for the Bias page's Regime by half-hour card; recounted by `tools/verify_ledger.py` |
| `gexpro/tradier_tape.py` | Tradier's trade tape (local only, when Tradier is on): each night, one timesales tick call per contract that traded on each of the last 5 trading days (contracts from the chains saved between that day's open and the next), saved byte for byte; ticks from Cboe's overnight open (20:15 ET the evening before, `marketcal.option_trade_window`) to the end of the day; tick sizes checked against the chain's volume; each day's contracts read again once after the next open (`settles`), when its chain window is complete; quiet 08:30 ET to close + 15 |
| `gexpro/catchup.py` | the catch-up: rebuilds a morning this PC slept through from the `raw` branch (labelled `rebuilt`; LSE may correct its history, so a rebuilt day can differ from what was knowable live) |
| `gexpro/studies.py` | the Backtesting tab: route `/api/studies` (`?series=tradier` on this PC: the Tradier record, kept in `studies-tradier.json`, never built), hosted `studies.json` (main record); Edge lab "first verdict around" dates |
| `gexpro/quant.py` | the Quant tab: route `/api/quant`, a pass a minute, local app only (Tradier data); 5-minute bars kept on this PC |
| `gexpro/vixspx.py` | VIX vs S&P 500, 5 years: hosted `vix-spx.json` only (never the local app; Cboe + Yahoo, fetched on GitHub) |
| `gexpro/reaction_lab.py` | study level_reaction v2 |
| `gexpro/rules.py` | walk-forward rule tester (hypothetical trades) |
| `gexpro/splits.py` | study splits v1 |
| `gexpro/uncertainty.py` | intervals for the Backtesting rates |

`__init__.py` files hold only the package docstring.

## Website (`dashboard/`)
One page, `dashboard/index.html`; all logic in `dashboard/assets/app.js`; styles in `dashboard/assets/terminal.css`
(tokens at the top); the course text in `dashboard/assets/library.js`; offline cache `dashboard/sw.js`.
Local vs hosted: app.js `STATIC` picks `data/*.json` (hosted) or `/api/*` (local) in
`const API`, `rpUrl`, `hmUrl`, `pineUrl`. Card heights for no layout jump: `DEFAULT_H` in app.js.

| Page | View id | app.js section marker | Data |
|---|---|---|---|
| Levels | `levelsView` | `// ---------- Levels page:` | `/api/all` (gexsys) |
| Live table | `ladderView` | `// ---------- GEX live table:` | `/api/all` |
| Heatmap | `heatmapView` | `// ---------- GEX heatmap:` | `/api/heatmap` (gexsys/heatmap.py) |
| Cockpit | `cockpitView` | `// ---------- Cockpit:` | `/api/all`, `/api/heatmap?tf=1m` (shares `heatChart()` with Heatmap), `/api/news`, `/api/levels-at` (replay, local only) |
| Sandbox | `sandboxView` | `// ---------- Sandbox: the page` | none of its own: each tile is this page in embed mode (`?embed=<page>.<card>&m=NQ`, `// ---------- Sandbox: inside a tile`); the tiles' requests go through the page, one per address per 10 s (`sbxFetch`). Layouts in this browser (`intraq.sandbox.v1`); the rules in `// ---------- Sandbox: the layout rules`; every card's name is its `data-card` in index.html |
| Settings | `settingsView` | `function setUi(` | none: the look (`gex.ui`) and theme are saved in this browser |
| Screener | `screenerView` | `// ---------- screener: the stocks` | `/api/screener` (feeds) |
| Bias | `biasView` | `// ---------- Bias replay:` | `/api/bias-history` (gexsys/timeline.py) |
| Track record | `trackView` | `// ---------- Track record:` | `/api/trackrecord`, `/api/trackrecord-tradier` (local) |
| Briefings | `briefingsView` | `// ---------- Briefings page:` | `/api/briefings` |
| News | `newsView` | `// ---------- Trump posts` | `/api/news`, `/api/posts` |
| Indicator | `indicatorView` | `// ---------- Indicator page:` | `/api/indicator`, `/api/pine` |
| Library | `libraryView` | `// ---------- Library:` | `dashboard/assets/library.js` |
| Glossary | `glossaryView` | `// ---------- glossary:` | in app.js |
| Data health | `healthView` | `// ---------- data health:` | `/api/sources` (gexpro/health.py) |
| Quant | `quantView` | `// ---------- Quant desk` | `/api/quant` (gexpro/quant.py; local only), `/api/flow` (the "Who bought, who sold" card) |
| Backtesting | `backtestView` | `// ---------- Backtesting studies` | `/api/studies`, `/api/archive`, `/api/pastes` |

Shared parts: `// ---------- clock and session state`, `// ---------- ticker:`, `// ---------- explain drawer:`,
`// ---------- command line`, `// ---------- keyboard`, `// ---------- light / dark mode`,
`// ---------- loading without jumps:`, `// ---------- motion`.

## TradingView
`pine/nq_es_gex_levels.pine`: the indicator (changes need no owner OK since 7 Dec 2026, but are compiled in
TradingView's Pine Editor before anyone calls them done; `tests/test_pine_static.py` checks what it can without it). Payload format:
`gexsys/export.py`. Setup: `docs/TRADINGVIEW_SETUP.md`.

## GitHub (`.github/`, protected)
| Workflow | Runs |
|---|---|
| `.github/workflows/tests.yml` | the `tests` check on every PR and push |
| `.github/workflows/website.yml` | the hosted build: each run starts the next while futures trade (about every 3-6 min), the cron restarts the chain, hourly otherwise; `-f lane=<n>` for a fresh lane |
| `.github/workflows/watchdog.yml` | every 15 min: restarts the website build if it stalled (`tools/watchdog.py`) |
| `.github/workflows/cloud.yml` | GitHub as the database after the site stops (A4): five builds a trading day (open, freeze, midday, close, grade) picked by marketcal; pushes nothing until the repository variable `CLOUD_WRITES=1` (the overlap) |
| (morning.yml, removed 1 Dec 2026) | the morning save runs in every `cloud.yml` run instead (`gexpro rawsave`) |
| `.github/workflows/capture-trigger.yml` | dispatch only (no key, no data): waits for each Tradier capture time and starts the PRIVATE repo's `capture.yml` (`CAPTURE_DISPATCH_TOKEN`), then its own next run; hourly cron restarts the chain |
| `.github/workflows/probe.yml` | Sundays 23:00 UTC: does every source answer from GitHub (`tools/probe_sources.py`) |
| `.github/scripts/tested_commit.py` | the newest commit whose tests passed, the only one the website builds |

Branches besides `main`: `track-record` (plans, grades), `archive` (daily history), `raw` (morning save).
All append-only: never rewrite them.

## Tools
| File | Does |
|---|---|
| `tools/check.py` | every check in one run (`--quick`, `--local`); the live recount on the newest saved stream day, SKIP when there is none |
| `tools/verify_livevol.py` | independent recount of the live smile path from the stream's saved minutes (`--at HH:MM:SS`, `--every N`) |
| `tools/session_watch.py` | records a live session from the local app every 5 min (`record`), then summarises gaps, Data health changes and levels (`report`); log in `%LOCALAPPDATA%\gexsys\sessionlog` |
| `tools/tradier_archive.py` | the Tradier archive by hand: `status`, `run`, `restore SYM YYYYMMDD DEST` |
| `tools/tradier_day.py` | one session's Tradier proof from the saved files: calls per clock minute, smallest X-Ratelimit-Available, non-200s and quota violations, V1-V4 tallies, V3 at 10:00 / 12:00 / 15:30 ET, disk per day; fetches nothing |
| `tools/import_occ_raw.py` | copy OCC open-interest days from the `raw` branch into the local cache (never overwrites), for the level bands' OI draws |
| `tools/band_studies.py` | the level-band studies (band_width, pin_forecast): sessions so far, "too few (n)" until each definition's minimum |
| `tools/verify_golden.py` | the golden case recounted from docs/METHODOLOGY.md alone (no app code): writes `tests/fixtures/golden/expected.json`, which `tests/test_golden.py` holds the engine to (1e-9) |
| `tools/verify_tradier.py` | independent recount of a live Tradier pass from the saved raw responses (old math or the forward path) |
| `tools/replay_recount.py` | a saved Tradier session replayed through today's pipeline and recounted by `verify_tradier.py`, pass by pass (`check.py`'s fallback when the newest live pass predates the current rules) |
| `tools/make_shortcut.py` | the desktop shortcut and its icon (the Startup shortcut was copied from it, 1 Dec 2026) |
| `tools/forward_replay.py` | old math vs the parity-forward math on the same saved Tradier responses, per pass (read-only; nothing fetched) |
| `tools/merge_deploy.py` | merge a PR, wait for main's tests, deploy in a fresh lane, confirm |
| `tools/verify_math.py` | independent GEX re-derivation from raw OCC/Yahoo responses |
| `tools/verify_smile.py` | independent re-derivation of the smile path (occ+lse): synthetic, captured or saved bundles |
| `tools/verify_track.py` | independent track-record re-check |
| `tools/verify_quant.py` | independent recount of the Quant tab from this PC's saved Quant files (`tools/check.py` step quant) |
| `tools/verify_heatmap.py` | every Heatmap column this PC made against the snapshot it comes from, exact (`tools/check.py` step heatmap) |
| `tools/verify_ledger.py` | independent recount of every levels-ledger row this PC wrote from the snapshot it names: values, futures points, the newest usable calculation at or before the slot, the mapping frozen before 9:30 (`tools/check.py` step ledger) |
| `tools/parity.py` | engine replay at frozen clocks, network blocked |
| `tools/pricing_stress.py` | pricing vs finite differences |
| `tools/probe_sources.py` | does each source answer from here |
| `tools/probe_vix.py` | the VIX / S&P 500 history candidates, from GitHub only (in `probe.yml`) |
| `tools/backfill_bars.py` | 1-minute bars before the archive began |
| `tools/watchdog.py` | the watchdog workflow's script |
| `tools/stress/` | one stress test or study runner per file, each stating its tolerance first (`lookahead_audit.py`, `site_parity.py`, ...) |

## Configs and Claude's setup
| Path | Holds |
|---|---|
| `configs/free_nq.json`, `configs/free_es.json` | the live markets: sources, expirations, refresh, `forward_math` |
| `configs/nq_demo_synthetic.json`, `configs/es_demo_synthetic.json` | synthetic chains for tests and demos (no network) |
| `configs/es_fop_csv.json` | ES futures options from a CSV file |
| `.claude/agents/` | the `verifier` and `ui-auditor` subagents |
| `.claude/skills/` | `/check`, `backtest-study`, `new-tab` |
| `.claude/launch.json` | the local preview (`gexpro`, http://127.0.0.1:8765) |

## Tests (`tests/`)
`python -m unittest discover -s tests`. One file per feature, `test_<feature>.py`. Helpers: `tests/util.py`
(`contract`, `chain`). Fixtures: `tests/fixtures/`, `tests/data/`. Tests never touch the network: hosted fetches
raise under unittest (`gexsys/hosted.py` `offline_in_tests`).

## Studies (`studies/`)
One folder per study, with a versioned definition file (`v1.json`, ...) written before any result. The runner is in
`tools/stress/` or `gexpro/`. Process: the `backtest-study` skill. Inputs to a session must be knowable before its
09:30 (`tools/stress/lookahead_audit.py`).

## Local only (this PC, never GitHub)
- Tradier data (the owner's account, read-only, local only): `GEX_TRADIER=1` (START.bat), `~/.tradier_key`; `gexsys/providers/tradier.py`. Never in the main record, the archive or the hosted site.
- LSE data: `GEX_LSE=1` (START.bat); `gexsys/providers/lse.py`, `gexsys/providers/lse_stream.py`, `gexsys/smile.py`, `gexsys/livevol.py`, `trackrecord/smile_series.py`.
- The hosted copy fill: `gexsys/hosted.py`, and `gexsys/heatmap.py` for the Heatmap.
- `GEX_OFF_HOSTS=api.nasdaq.com`: `feeds/hostswitch.py`.

## Docs
`docs/ARCHITECTURE.md` (component contract), `docs/METHODOLOGY.md` (the math), `docs/DATA_PROVIDERS.md`,
`docs/LIMITATIONS.md`, `docs/HOSTING.md`, `docs/REALTIME_SETUP.md`, `docs/TROUBLESHOOTING.md`,
`docs/STATUS.md`, `docs/style.md` (writing style), `docs/decisions/` (decisions), `docs/JOURNAL.md` (results journal),
`docs/VISION.md`, `CHANGELOG.md` (releases). Private notes and prompts: `notes/` (gitignored, never committed).
