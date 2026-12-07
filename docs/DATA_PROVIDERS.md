# Data providers

Everything on the hosted site runs on **free** data with no account, key or payment. Option levels are an
estimate: end-of-day open interest from OCC, with implied vols that are not per-strike quotes.

| Market | Options used | Hosted site and this PC | This PC only, with a London Strategic Edge key |
|---|---|---|---|
| ES / MES | **SPX + SPY** | OCC open interest + one vol per expiry from the VIX-family closes | the same OI + each strike's vol from today's live option trades in session (LSE stream, 0DTE included), else from the previous session's smile |
| NQ / MNQ | **NDX + QQQ** | the same, scaled by VXN / VIX | the same |

On this PC with a Tradier token, both markets run on Tradier's full quoted chain instead (next section).

## Tradier full quoted chain (`gexsys/providers/tradier.py`, this PC only, since 5 Dec 2026)

On this PC, with the owner's Tradier brokerage token (`%USERPROFILE%\.tradier_key`), the levels come from Tradier's full
quoted chain; the OCC estimate above runs beside it as a comparison and the backup. Read-only `GET /v1/markets/...`
calls only; never an order or account endpoint; the token is never logged, printed, committed or put in a URL.
Tradier data never reaches the public site, the archive or git (raw responses go only to the private repo
`gex-pro-data`, `gexpro/tradier_archive.py`).

| Endpoint | Used for | How often |
|---|---|---|
| `/markets/quotes?symbols=NDX,QQQ` (SPX,SPY) | index and ETF price, `prevclose`, `close` | every refresh |
| `/markets/options/expirations?includeAllRoots=true` | the expiry list (SPX + SPXW, NDX + NDXP) | once per ET day |
| `/markets/options/chains?greeks=true` | bid, ask, `bid_date`, volume, open interest, ORATS `mid_iv` | 0-7 days: every refresh; later: every 5 min |
| `/markets/timesales` (`gexpro/tradier_tape.py`) | every trade of every contract fetched | nightly, after the session |

**Timing.** In the session a refresh runs every 60 s (about 41 calls for NDX+QQQ and 44 for SPX+SPY; 90 a minute
allowed of Tradier's 120). Outside it, every 30 minutes.

**What each number is built from.**
- IV: solved from each contract's live bid/ask mid. ORATS' `mid_iv` (hourly) is used only without a two-sided quote. Else the borrowed IV (METHODOLOGY, "IV order").
- Outside cash hours, a quote's IV is solved at its own quote time, then gamma is priced now. Only SPX/SPXW trade overnight (Cboe GTH); every other root's quote time is capped at the close + 15 minutes.
- Open interest: the OCC's from the previous close (end of day), as with every source.
- NDX: Tradier's own derived value. Its quote has no time, and it keeps moving after the close, so outside cash hours the last close is used.

**Checks, every refresh** (raw folder `checks.jsonl`, tallied by `tools/tradier_day.py`):

| ID | Check | 7 Dec 2026, first session |
|---|---|---|
| V1 | Tradier open interest = OCC's, same contracts, same as-of date | pass: 100.0% of 11,636 NDX and 14,534 SPX contracts equal |
| V2 | the chain is complete against the previous session | not comparable yet (needs two sessions) |
| V3 | near-the-money quote age by the server's clock ≤ 120 s | pass: median 1 s (NDX and SPX) |
| V4 | Tradier's index against Yahoo and the same-day parity forward F0 | 7 Dec, 17 RTH passes: Tradier's NDX sat above Yahoo's ^NDX 1-minute bar every time (median +43 pts, +28.5 to +63.9; +0.16%), while F0 sat inside the bar; SPX: Tradier, F0 and Yahoo within the bar (median +0.55). So the forward path uses F0 (PR 192) |
| V17-V20 | every response kept byte for byte; uploaded nightly, downloaded back and rebuilt | pass (Data health, "Tradier archive") |

**What we learned the hard way.**
- 6 Dec: off hours, Tradier's derived NDX kept moving (26,602.68 against the 26,895.39 close).
- 7 Dec, 08:00 UTC: Tradier restamped Friday's NDXP quotes to Monday 03:00 ET with unchanged prices. Solved at that time, the NQ daily IV read 51.3% instead of 21.8% (PR 186).
- Measured 7 Dec in the session: Tradier calls per minute median 44, the highest 82 over 2 minutes, never fewer than 109 of 120 left.

**Streaming (measured 7 Dec 2026, 17:05-17:07 UTC; not built).** One `POST /v1/markets/events/session` call (a market-data
session, no REST budget after it), then `wss://ws.tradier.com/v1/markets/events` with `filter: quote, trade`. A 120 s sample
of SPX, NDX and the 40 0DTE SPXW/NDXP contracts nearest the money:
- 8,835 quotes and 2,298 trades. Each contract's quote updated every 0.49 s (median over 41 symbols); option quotes
  arrived 1.04 s after their bid/ask time (median; 90% within 1.34 s, the most 6.3 s); SPX 0.24 s.
- **NDX is not streamed** (no message in 120 s): it is a derived value, and REST is the only source of it. Under the
  forward path the reference is the parity forward F0 anyway.
- Against REST: the near tier's quotes are 4 s old at the fetch (median, session_watch), but levels are recomputed
  every 60 s, so the refresh, not the quote age, bounds freshness. Open interest is fixed for the day, and IVs move
  slowly within a minute, so a streamed chain would change the levels very little.
- **Decision:** not built for the levels. The stream's real use is the trades: every print with price and size,
  live, which the nightly tape (timesales) only gives the next morning. A live flow panel (volume by strike,
  trade vs bid/ask) is the case for building it. Not started: it needs its own study first.

## OCC chain (`gexsys/providers/occ.py`)

| | |
|---|---|
| Open interest | `marketdata.theocc.com/series-search?symbolType=U&symbol={NDX,SPX,QQQ,SPY}`: end of day, all exchanges |
| Vols | Yahoo daily closes of ^VIX1D, ^VIX9D, ^VIX, ^VIX3M (SPX curve) and ^VXN (NDX scale); no skew |
| Prices | Yahoo chart meta for ^NDX, ^GSPC, QQQ, SPY |
| Source label | `occ+vix`, snapshots under `NQ-OCC` / `ES-OCC` |
| Cost | free, no key, no signup; proven from GitHub's servers by the Source probe |

## Previous session's smile (`gexsys/smile.py`, this PC only)

With `GEX_LSE=1` (START.bat sets it) and a key in `%USERPROFILE%\.lse_key` or `LSE_KEY`, each contract instead gets
an implied vol read off the previous session's per-strike smile, fitted from London Strategic Edge's option rows
(roots NDX + NDXP, SPX + SPXW, QQQ, SPY; strikes within 25% of the price; 1 to 46 days). The method is in
METHODOLOGY section 4d. Source label `occ+lse`, snapshots under `NQ-OCCLSE` / `ES-OCCLSE`; the chain's Data health row
and the site's footnote name the credit ("Data: London Strategic Edge").

* Never on GitHub, the hosted build, the archive branch or the repo: `gexsys/config.py` gives the provider no LSE
  client when `GITHUB_ACTIONS` or `GEX_NO_LSE` is set, and tests use synthetic rows only.
* One session's chain is fetched once, after a 1-row probe shows its Greeks have landed, and kept in
  `%LOCALAPPDATA%\gexsys\lse\chains`. When nothing usable has landed for two sessions, or LSE refuses, the VIX-family
  curve is used and the snapshot's warnings say why.
* 0DTE contracts get no vol from it (the engine leaves them out): yesterday's smile is not today's one-day smile.
* The main track record and the TradingView paste stay off this source. Plans from it are frozen before the open
  and graded in their own series (`%LOCALAPPDATA%\gexsys\trackrecord-smile`).

## Today's live smile (`gexsys/livevol.py`, `gexsys/providers/lse_stream.py`, this PC only, since 1 Dec 2026)

In session the same key opens LSE's WebSocket (`wss://data-ws.londonstrategicedge.com`, one connection per key, 16
symbols, 50 GiB a month on the free plan). The app subscribes to the option trades of NDXP, NDX, QQQ, SPXW, SPX and
SPY from 5 minutes before the open to 5 minutes after the close. Each trade carries its price, the underlying price
and LSE's IV.

* Each strike's vol comes from today's trades, 0DTE included (METHODOLOGY section 4e). When the stream is down or a
  fit is stale, the previous session's smile is used, then the VIX-family curve.
* Each minute's changed contracts are saved, gzipped, in `%LOCALAPPDATA%\gexsys\lse\stream\<date>` for 10 days;
  a restart in session reloads them, and `tools/verify_livevol.py` recounts any saved minute independently.
* The stream makes no HTTP calls. Its bytes are counted per month and it stops at 80% of the quota.
* Like the rest of LSE's data it never leaves this PC: no hosted build, archive, repo or GitHub run.
* Graded plans never use it: they freeze from snapshots taken before 09:30.

## Why SPY and QQQ are included

A lot of the S&P and Nasdaq-100 options positioning sits in the ETFs, not only the indexes. QQQ in
particular is much larger than NDX options, so NDX alone missed most of the Nasdaq hedging flows. On
2026-10-23, adding QQQ moved NQ's net gamma from -$1.7B to -$10.0B per 1% move, and adding SPY moved
ES from -$56B to -$69B.

How an ETF option joins the index chain (`provider.include_etf`, on in both free configs):

* ratio r = index price / ETF price, from the same price snapshot (about 10 for SPY, 41 for QQQ);
* strike × r, kept exact for the math and grouped with the nearest listed index strike (within 0.75 of
  the usual strike spacing) for levels, walls and max pain;
* open interest and volume ÷ r, so 10 SPY contracts count as 1 SPX contract;
* the ETF's own IV is kept; gamma is recomputed at the index price.

Because option gamma scales as 1/r when price and strike both scale by r, the converted contract has
**exactly** the ETF option's own dollar gamma (checked on live data and in
`tests/test_free_sources.py`). Walls, max pain and put/call ratios are then all in index-contract
units. If the ETF chain fails to load, the levels come from the index alone, with a warning.

## Free sources considered (2026-10-23)

| Source | Why not used |
|---|---|
| CME's website (futures-options OI, settlements, quotes) | blocks scripts, and CME's terms forbid scraping |
| Yahoo Finance | removed: SPX open interest missing near the money, all OI blanked overnight |
| tastytrade API (free brokerage account) | needs an account; real-time status and futures-options OI for API users not confirmed |
| Paid feeds (Databento, ThetaData, Massive, IBKR data) | not free. Tradier, Schwab and Databento adapters were built earlier and removed |
| Cboe delayed quotes | refused GitHub's servers (HTTP 403); removed from the project in November 2026 |

## CSV adapter (any other source)

Required columns: `root,type,strike,expiration,multiplier,open_interest`.
Optional columns: `symbol, expiration_time (ISO with offset), bid, ask, last, quote_time, iv, gamma, delta, volume, underlying_price, underlying_time`.
Multipliers: 50 for ES options, 20 for NQ, 5 and 2 for the micros. Timestamps need a timezone offset.
`tests/data/es_fop_sample.csv` is **hand-made test data**, not market data.

## Licensing

* `storage.store_raw` defaults to `false`, so only derived numbers are written to disk.
* London Strategic Edge values stay on this PC (see above) and are shown with their credit.

## Other free feeds (not used for option levels)

| Source | Used for | Where |
|---|---|---|
| Yahoo Finance | index, sector and stock closes for the weekly recap; Screener prices | `feeds/weekinfo.py`, `feeds/drivers.py`, `trackrecord/prices.py` |
| Nasdaq.com calendars | past earnings with the surprise, economic data with actual vs consensus | `feeds/weekinfo.py` |
| Google News RSS | headlines from the week's biggest days, shown with their source | `feeds/weekinfo.py` |
| CFTC Traders in Financial Futures | weekly E-mini positioning (Tuesday's data, published Friday) | `feeds/positioning.py` |

Each one is optional: if a source fails, its sentence or card is left out and the rest still works.
