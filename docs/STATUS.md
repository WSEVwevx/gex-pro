# Feature status

## INTRAQ 1.0: the six claims (docs/decisions/005-gex-pro-1.0.md), as of 29 Nov 2026

Version now: **1.0.0** (2 Dec 2026). The owner released it that evening without the 3 live sessions on rc2 that 005
asked for (docs/decisions/006-v1-finish.md, "1.0.0 ships today"); claims 4 and 5 stay partial, as the table says.

| Claim | Proof | n | State |
|---|---|---|---|
| 1. The code computes what the method says | `tools/verify_math.py` and `tools/verify_smile.py` (independent re-derivations); `tests/test_gex_invariants.py`; the Math check button | both ALL MATCH on 29 Nov (live OCC + Yahoo, synthetic smile rows) | **Holds** for the levels and the synthetic smile path. The real-chain smile capture (`verify_smile.py capture`) runs from Mon 30 Nov |
| 2. We know how far the method is from the truth | study `occ_lse_accuracy` v3 (docs/JOURNAL.md 28 Nov) | 13 | **Holds** at the money: the smile beats the VIX curve (median -1.88 vol points, 95% CI -3.54 to -1.02). Levels cannot be checked against a full chain (no history), so they stay "estimate" |
| 3. Every failure ends in a named state | `tests/test_lse_faults.py`, `tests/test_hard_days.py`, mutation score (docs/JOURNAL.md 29 Nov) | 16 faults, 8 hard days, 111 of 111 non-equivalent mutants | **Holds** |
| 4. It runs without the PC on at 09:30 and without the public site | `gexpro/catchup.py` + `tests/test_catchup.py` | 0 live mornings | **Partial**: tested on a local git fixture. The `raw` branch gets its first save before Mon 30 Nov's open. Running without the public site needs the workflow change the owner approves |
| 5. One finished product | design tests (`tests/test_design_tokens.py`, `tests/test_type_scale.py`), the 29 Nov overflow sweep | 13 pages x 2 markets x 2 themes x 4 widths | **Partial**: the level colours miss WCAG AA on raised surfaces; about 260 spacing values are off the grid; the full L1 sweep, L4 and L5 are open |
| 6. A real release | version, CHANGELOG.md, About card, README user guide, tag `v1.0.0` | 1 full live session (2 Dec, on the code that became rc2) | **Holds by the owner's decision** (2 Dec): 1.0.0 released without the 3 sessions on rc2 |

## Since 2 Dec (as of 8 Dec 2026)

| Area | Feature | Status |
|---|---|---|
| Website | Cockpit tab (start page): regime, σ to zero gamma, regime line, σ strip, field ladder with first touches, chart shared with Heatmap (`heatChart()`), plan | **Live on this PC, 9 Dec**; gauges, ribbon/replay, what-changed feed and Focus / Mission-control modes come in PR 2 |
| Website | Sandbox tab: your own screen from any card of the other pages, for NQ, ES or both; drag, size, 20 saved layouts, templates NQ, ES and NQ + ES; tiles share one request per address (PR 297) | Tests (layout rules, shared requests, tile guards, 88 card names); checked in the browser on this PC, 19 Dec, market closed: 1920, 1366, 900, dark and light, the four looks, every card offered here in a tile for NQ and ES, and the hosted build with the public site's data. Not checked in a live session |
| Data | Tradier full chain on this PC (read-only token, owner 5 Dec), OCC estimate as the backup | **Working, 2 sessions** (4 and 7 Dec). Refused on 8 Dec (the owner's API access is paused until 9 Dec); the backup ran all session and said so |
| Data | Tradier capture in the private repo while the PC is off (`gexpro/cloud_capture.py`, PR 200) | One manual run (7 Dec). The scheduled start failed until PR 213; first scheduled test 9 Dec, 8:20 AM CT |
| Math | Parity forward per expiry (METHODOLOGY 4a); overnight, NQ's held chain priced at the futures' price (4a-2, PR 208) | Working: tests with independent recounts; live overnight on 7-8 Dec |
| Math | A refused quote takes its parity twin's IV before the vendor's (4b, PR 216) | Working: 152 saved passes replayed (no wall moved; net median 0.8% NQ, 1.4% ES); engine = recount on every 7 Dec session pass |
| Proof | Mapping inputs and the move's futures/basis saved per snapshot; raw OCC/VIX files kept per day (PR 215) | Working: tests. First kept files after 8 Dec evening |
| Site | Heatmap: VWAP with a toggle (PR 206); held and moved stretches labelled | Working: seen at 1920 and 900 px, dark and light |

## Since 29 Nov (as of 2 Dec 2026, after the first full live session)

| Area | Feature | Status |
|---|---|---|
| Data | Today's live smile from LSE's trade stream, 0DTE included (this PC only, `gexsys/livevol.py`, `gexsys/providers/lse_stream.py`) | **Working, 1 session**: the app's own stream ran the whole 2 Dec session (connected 09:25, disconnected 16:05, ~1.3 GiB); 0DTE in from the first live smile; `tools/verify_livevol.py` ALL MATCH at 14 minutes through the day and at 10:00, 12:00 and 15:30 (up to 21,943 contracts, 0DTE included). 2 more sessions to prove |
| Service | Session hold: the service stays up from 05:00 ET (35 min before the open until 1 Dec night) to 30 min after the close with no window open (#140) | Working, 1 session: 2 Dec, 96 samples 08:34-16:29 ET, no gap; 4 minutes with no window, still serving and streaming |
| Service | Keep-awake: the PC and screen are kept from idle sleep from 05:00 ET to close+30 on trading days (#143) | Working, 1 session: on in every 2 Dec sample |
| Data | Morning save in the self-starting cloud chain (#131, #137), replacing `morning.yml` | Working in tests and in the chain's runs; no morning saved by it yet (first: 2 Dec) |
| Data | One temporary file per writer (`gexsys/atomic.py`, #136, #138) | Working: tests; ended the "ES options chain failing" errors of 1 Dec |
| Testing | `tools/session_watch.py` (records a session), `tools/check.py` runs the live recount (SKIP, not PASS, with no saved day) | Working: tests |

Claim 4 (above): the cloud chain now makes the morning save; the catch-up has 0 live mornings so far. Claim 6: version
1.0.0 (2 Dec, the owner's release; rc2 lists #120-#150, 1.0.0 adds #152-#153).

## Earlier rows


Each row carries the date it was checked; older rows describe sources since removed (see DATA_PROVIDERS.md).

Legend: **Working**: implemented, with automated tests passing in this build. **Partial**:
implemented, with a known gap. **Unverified**: implemented but never run against the real external
system. **Awaiting credentials**: needs your provider account. **Simulated**: test or demo only.

| Area | Feature | Status |
|---|---|---|
| Speed | Refresh profile 2026-11-13 (tools/stress/perf_profile.py: frozen-clock replay over a 12-day store, median of 5) | Warm RTH refresh NQ 4.46 -> 1.46 s, ES 6.31 -> 1.84 s; hourly-stats refresh 7.7/9.2 -> 1.8/2.2 s; download 25/40 -> 3.7/5.8 MB (gzip). Outputs byte-identical; guarded by tests/test_performance.py |
| Stress | Quant stress test 2026-11-10 (tools/stress/: 18 scripts, each states its tolerance before running): Greeks, IV solver, independent GEX recompute, zero-gamma stability, ETF merge, chart mapping, roll/expiry, Pine parity, expected-move calibration, bias, reaction-study null, look-ahead, feed fuzzing, calendar 2026-2027, service stress, hosted/local parity | **21 defects fixed** with regression tests. Still failing as specified: chart mapping vs a 4% carry model (the model, not the chart, is off); bias not shown to beat a coin (no graded calls since the fix); band calibration unproven (28 sessions) |
| Math | BSM / Black-76 gamma, delta, price; IV solver; CRR American check | Working (finite-difference and hand-checked) |
| Math | GEX in 3 units with conversion; 4 positioning models | Working |
| Math | Aggregation by strike, side, expiry, DTE bucket; density; totals | Working |
| Math | Zero gamma via sticky-strike profile; multiple and no crossings; coverage guard | Working |
| Levels | Call/put wall, ±GEX max, concentrations, clusters, regime, expected move, gamma-weighted distance | Working |
| Levels | Snapshot diff (level shifts, regime change, concentration shift) | Working |
| Data | Normalization (dupes, OCC validation, bad fields, stale quotes) | Working |
| Data | HTTP retry, backoff, Retry-After, rate limiter, auth classification | Working (tested with simulated responses) |
| Data | SPY merged into SPX (ES) and QQQ into NDX (NQ): exact strikes x ratio (grouped at index strikes for levels), OI and volume / ratio | **Working with live data** (2026-10-23): dollar gamma identical before and after conversion; audit 18/18 for NQ and ES |
| Math | Full audit 2026-10-23: pricing formulas vs finite differences and identities over 840 strike/time/vol/rate/dividend combinations; expected move moved to implied total variance (the old IV·√(1/252) overstated it 1.2-1.4x); calendar, roll, carry, payload parsing as Pine does it, and 61 website number/control checks | **All pass** |
| Math | Independent recomputation from raw Cboe data (own BSM, IV solver, OCC parsing, zero-gamma search) | **Matches** (2026-10-23): net GEX within 0.006% / 0.002%, walls and abs-gamma identical, ZG within 0.001 / 1.2 pts; fixed: Cboe's rounded gamma no longer used for options without IV; rate/dividend now applied |
| Pine | Panel header shows the folded-in ETF (`etf=` payload token, e.g. CBOE SPX+SPY); header text updated | Static tests pass; Pine Editor shows no errors (2026-11-10); not yet tested on a chart: see the checklist in TRADINGVIEW_SETUP.md |
| Data | Tradier, Schwab, Databento adapters | **Removed** 2026-10-23 (free data only) |
| Data | Cboe free delayed feed (SPX, NDX, SPY, QQQ) | **Removed** 2026-11 (refused GitHub's servers with HTTP 403) |
| Data | OCC open interest + the previous session's per-strike smile from London Strategic Edge (this PC only, `gexsys/smile.py`) | **Partial**: study occ_lse_accuracy v2 part A (2026-11-28) found it **better** than the VIX curve at the money on one-day expiries (n = 10, verifier PASS); levels never checked against a full chain (no historical OI). Not yet run live. Plan, paste and grades held pending the owner's word |
| Data | Schwab Trader API | **Removed** 2026-10-23 (API access denied) |
| Math | Vanna and charm exposure, absolute gamma strike, hedge size in contracts, zero-gamma distance in σ | Working: vanna/charm validated by finite differences; live numbers hand-checked |
| Testing | `python -m gexsys audit`: live end-to-end checks (data, vendor Greeks vs independent recalculation, levels, accounting, payload) | Working: 36/36 checks passed on live Cboe NQ and ES data (2026-10-21) |
| Testing | Pine static checks (define-before-use, built-in shadowing, unused inputs, brackets, panel size, payload keys) | Working: runs with the unit tests; not a substitute for TradingView's compiler |
| Bias | Rule-based daily bias (factors, day type, range, base case) + session chart with cone and path | Working: scenario tests; checked live on NQ/ES. Charm made a tie-breaker 2026-11-09 (it had made every graded call Bullish, 5 of 14 right); intraday momentum tested over 2 years and rejected. Not a validated signal |
| Bias replay | Slider under the Bias chart: the session's levels as the site had them at each minute, with futures price (gexsys/timeline.py) | Working: no-hindsight, gap, size and live-equivalence tests (tests/test_bias_replay.py); live chart byte-identical to before; F2 parity on the new files. Snapshots saved before 2026-11-14 have no saved mapping: estimated from the futures bar and labelled |
| Alerts | Level-shift alerts compare like with like (index points) | Fixed 2026-10-21: before, the futures basis showed up as false ~600-tick "shifts" |
| News | ForexFactory calendar via the faireconomy.media weekly export: 30-min cache, disk copy, last copy kept on failure | Working: checked live 2026-10-21; the feed has no "actual" values |
| Trump posts | Truth Social public API, with the trumpstruth.org RSS as fallback: 5-min cache, disk copy, market-topic tags | Working: checked live 2026-10-21 in a browser (text, ReTruths, quotes, thumbnails) |
| Hosted website | `build-site` writes static files; GitHub Actions rebuilds about every 3 min in cash hours, 6 min overnight while futures trade, hourly when closed, and deploys to Pages; a watchdog restarts it when a run gets stuck; state cached between runs | Working: live at https://wsevwevx.github.io/intraq/ (repo WSEVwevx/intraq). First GitHub run 2026-10-23: NQ and ES OK, calendar loaded. Truth Social blocks GitHub's servers, so the hosted feed uses the trumpstruth.org archive |
| Briefings | NY AM (09:00 ET, trading days) and Asia (19:00 ET, evenings before trading days), catch-up when the app starts late, Windows notification, 40 kept, local copy filled hourly from the public site | Working: 7 tests; a live Asia briefing written 2026-10-22 and checked on the page |
| NY AM brief | Five blocks of computed facts (regime and its graded history, the three nearest levels, change since the previous close, today's releases, yesterday graded); frozen when written, scored after the close against a guessing baseline (briefings/morning.py) | Working: exact-text, empty-case, no-hindsight, calendar and hand-graded tests (tests/test_morning_brief.py); F2 parity; fits two phone screens (1,591 of 1,624 px on a two-release morning). History figures appear only from 20 graded sessions; the score starts empty and fills after each close |
| Indicator look | One visual system (the website's colours; three weights; solid = strike, dashed = estimate, dotted = earlier), labels on plates, three views (Minimal / Standard / Full), far levels in edge markers | Compiled in TradingView's Pine Editor 2026-11-15 (no errors, no warnings in the console); seen on an NQ1! 1-minute chart in Standard and Minimal. Not seen on a chart: Full view, edge markers, side-by-side tags, a light chart, backtest pastes. Colours pinned to the site's tokens by tests/test_pine_static.py |
| Single instance | Exclusive port bind (SO_EXCLUSIVEADDRUSE); a second START.bat exits with "ALREADY RUNNING" | Working: tested (unit test plus a manual second start) |
| Website | Market tape: 18 real quotes (Yahoo chart data, 60 s cache locally, each site build hosted), scrolling, pause on hover, stale marking | Working: 2 tests; checked live 2026-10-24 against the reference screenshot's prices |
| Website | Heatmap: Lightweight Charts candles (Yahoo) with GEX history underneath (per-snapshot `heat` profile, gexsys/heatmap.py), level step lines, hover readout, 1m/5m/15m | Working: 3 tests; checked on NQ and ES in both themes 2026-10-24 |
| Website | Live table (GEX ladder): net DEX / GEX / OI / volume by strike and expiration (gexsys/ladder.py), expiry strip, level chips, side panel | Working: 2 tests; checked live on NQ and ES 2026-10-23 (expiration totals equal net GEX) |
| Website | Market stats strip, gamma by expiration, News tab with impact/currency filters and countdown | Working: checked in a browser against live data |
| Data | Website futures prices from the measured basis (15-minute median NQ=F/NDX, ES=F/SPX ratio), carry model as fallback | Working: 3 tests; the carry model alone was 4-44 NQ points off over 20 sessions (stress test C1) |
| Data | Plausibility guard (exposure far from price, so the source is refused) | Working: caught a broken feed live |
| Website | START.bat; regime/price/net cards; level ladder with a short explanation per level and group filters; GEX-by-price chart with hover and table view; max pain table; Copy for TradingView | Working: checked in a browser against live Cboe data (2026-10-21, overnight) |
| Levels | 0DTE/next-expiration ZG and walls, volume walls, OI walls, max pain per expiration, daily/weekly expected-move bands, GEX profile bins | Working (unit tests with hand-checked values; live Cboe check 2026-10-21) |
| Service | Keeps the last good result when a refresh is unusable (free feeds can blank out overnight); restores it after a restart | Working (tested) |
| Pine | New level groups, on-chart GEX profile, cut-off paste detection, info panel (Minimal/Compact/Full, hideable) | Pine Editor shows no errors (2026-11-10); not yet tested on a chart: see the checklist in TRADINGVIEW_SETUP.md |
| Pine | Level tags with strength bars and hover analysis (ranked C1-C7 / P1-P7 / Ab1-Ab3 from the first expiry or all expiries, confluence count, gamma zones, regime, data age); paste tokens `R`, `R0` | Static tests pass; Pine Editor shows no errors (2026-11-10); not yet tested on a chart: see the checklist in TRADINGVIEW_SETUP.md |
| Data | CSV adapter (ES/NQ futures options, any vendor export) | Working (sample file is hand-made) |
| Data | Synthetic provider | Simulated: labeled SYNTHETIC everywhere |
| Data | Paid feeds (Databento, IBKR, Polygon/Massive) | Not built: free data only. Use CSV or add a `Provider` subclass |
| Mapping | ratio / offset / identity / calendar_offset with skew and cross-index guards, tick rounding | Working |
| Calendar | NYSE holidays and early closes, Globex sessions, DST, roll schedule, expiry times | Working (rules-based; ad-hoc closures are manual) |
| Service | Background refresh workers, session-aware cadence, recovery backoff, `/health`, `/api/levels`, `/api/pine` | Working (synthetic) |
| Service | Snapshot storage (derived only by default) | Working |
| Alerts | Service alerts: regime change, level shift, appear/vanish, stale, unavailable; cooldown; webhook | Working (webhook POST not exercised against a real endpoint) |
| Publish | Scheduled publish slots (ET, holidays, early closes, DST), Windows toast, json/discord webhook, `/api/pine?which=published` | Working (toast fires without error, but on-screen display not confirmed; webhook tested with stubs) |
| Dashboard | Copy-to-clipboard of the scheduled payload | Working (not yet clicked in a browser) |
| Dashboard | Local web dashboard | Working: checked visually against the synthetic service in a browser |
| Pine | v6 indicator: payload parser, live/snapshot mapping, levels, dashboard, alerts, safety blocks | Pine Editor shows no errors (2026-11-10); not yet tested on a chart: see the checklist in TRADINGVIEW_SETUP.md |
| Replay | Stability metrics, sensitivity across models | Working (stored summaries / synthetic) |
| Replay | Strategy evaluation | Not built: methodology only (METHODOLOGY.md §12) |
| Math | Overnight expected move: outside RTH the variance now runs from the quote time (the close), not from the current time. The free quotes and IVs stay frozen overnight, so the band used to shrink all night (NQ 2026-10-22: ~507 at the close to 425 by 23:08) | Fixed 2026-10-23, with a test. Plans frozen before the fix keep the narrower band they showed |
| Track record | Plans frozen from the last snapshot before 09:30 ET, graded after the close (expected move, walls, zero gamma, bias, regime range, magnet) with Wilson 95% ranges; missed sessions kept; hosted copy committed to the `track-record` branch | Working: 12 tests; seeded 2026-10-23 from the snapshots saved 2026-10-21 to 10-23 (4 graded, marked "rebuilt"). The workflow's branch push has not run on GitHub yet |
| Backtest | Expected-move band from VIX (SPX, 1990-) and VXN (NDX, 2009-), same IV x sqrt(days/365) convention | Working: checked live 2026-10-23 (SPX 9,264 sessions, close inside 78%; NDX 4,303, 75%). A proxy: 30-day vol index, not INTRAQ's same-day IV |
| Track record | Level reactions: first touch of each 9:30 level on 1-minute futures, bounce / break / stall at 5, 15, 60 min vs random strikes at the same distance, day-clustered t tests with a Holm correction across the page; 1-minute bars saved per session | Working: 10 tests with known answers; null test on 1,000 random-walk runs: 4.9% of pages show any false verdict (was 52% with per-test ranges); a planted 13-point edge is found on 35% / 66% / 98% of pages after 30 / 60 / 120 sessions; 14 sessions so far (2026-10-21 to 11-06), no level type with enough touches for a verdict yet |
| Backtesting | Every 9:30 paste, and whole weeks in one paste (token W: each day's levels drawn on its own session only) | Working: tests for the week paste; Pine side checked in the editor, not yet on a chart |
| Hosted website | Watchdog (every 15 min): restarts a stuck site in a fresh concurrency lane, opens / closes a GitHub issue | Working: tested live 2026-11-10 (simulated stale site: recovery run started; simulated outage: issue opened, then closed by the next real check) |
| Calendar | Holiday futures sessions: Globex until 13:00 ET on most cash holidays (Thanksgiving, MLK, ...), none before New Year's Day / Good Friday | Working: dry run of the Thanksgiving and Christmas 2026 weeks against publish, track record, bias and briefing schedules |
