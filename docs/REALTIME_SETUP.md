# Daily use: data and updates every 30 minutes

## Start it

Double-click **START.bat**. It installs or updates the dependencies, starts the service, and opens
**http://127.0.0.1:8765**. Keep the black window open while you trade. Closing it stops the service.

## Data source

On this PC with a Tradier token (`~/.tradier_key`, since 5 Dec 2026), both markets use **Tradier's full quoted chain**
(read-only); the OCC estimate below runs beside it as the backup. The public site and GitHub use only the free sources:

| Market | Options used | Source |
|---|---|---|
| NQ / MNQ | NDX + QQQ options | **OCC** open interest + one implied vol per expiry from the VXN / VIX-family closes |
| ES / MES | SPX + SPY options | **OCC** open interest + one implied vol per expiry from the VIX-family closes |

* No signup, and it answers from GitHub's servers too (Cboe refused them and was removed in November 2026).
* Open interest is **end-of-day**, so the levels are an estimate. With an LSE key (`GEX_LSE=1`, this PC only)
  each strike gets its own vol: in session from today's live option trades (LSE's stream, 0DTE included), otherwise
  from the previous session's smile. See [DATA_PROVIDERS.md](DATA_PROVIDERS.md).
* **Real time:** live implied vols are free on this PC through LSE's stream; open interest stays end-of-day (OCC).
  A full real-time chain (live quotes and open interest) is not available for free. The options for paid or brokerage-account real-time data
  are in [DATA_PROVIDERS.md](DATA_PROVIDERS.md).
* Gamma is computed here from those vols (gexsys/pricing.py). If a source fails, the website shows the
  error on Data health and keeps the last good levels.
* **Futures prices on the website** use the measured basis: the median futures / index ratio of the last
  15 minutes both traded (Yahoo NQ=F / ES=F, free), the same rule the indicator uses on your chart. If those
  bars are unavailable, the cost-of-carry model stands in, F = index × e^((rate − dividend) × time to
  expiry); it drifted 4-44 NQ points from the market in Oct-Nov 2026, and the card says which one is in use.

## Updates (every 30 minutes)

**Every 30 minutes (:00 and :30 ET), plus 9:45 AM ET, while NQ / ES futures trade**: from the Sunday 6 pm ET open to the Friday 5 pm
close, Sunday evening, holiday-evening reopens and holiday mornings (Thanksgiving and the like: futures trade
until 1 pm ET) included; none during the 5-6 pm daily break, on weekends, after an early close's 1:15 pm halt,
or on New Year's Day, Good Friday and Christmas:

1. A **Windows notification** appears ("GEX PRO levels updated").
2. On the website, click **Copy for TradingView**. One paste holds NQ and ES.
3. In TradingView, open the **GEX PRO** indicator settings, click into **Levels payload**, press
   Ctrl+A, then Ctrl+V, then click OK.

Use the same paste on your ES chart. Each chart draws only its own market's levels.

Between pastes, the indicator keeps converting index prices to your **real-time** futures price,
using the live `NASDAQ:NDX` / `SP:SPX` reference. Levels are marked `[STALE]` after 90 minutes (about three missed pastes).

## Change the schedule

Edit `"publish": {"times_et": [...], "all_day": true}` in `configs/free_nq.json` and
`configs/free_es.json`, then restart START.bat. `all_day: false` keeps only the times before the
cash close (16:00 ET, or 13:00 on early-close days). To stop the Windows notifications, set
`"desktop_notify": false`; the website's Copy button still has each new paste.
