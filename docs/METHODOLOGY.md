# Mathematical methodology

All formulas are implemented in `gexsys/engine.py`, `gexsys/pricing.py` and `gexsys/levels.py`,
and tested in `tests/`.

## 1. Notation

| Symbol | Meaning | Unit |
|---|---|---|
| S | options-underlying reference price (index, ETF or futures) | points |
| K | strike | points |
| OIᵢ | open interest of contract i | contracts |
| Γᵢ | gamma: ∂Δ/∂S per one option unit, per 1.0 point | 1/point |
| Mᵢ | multiplier: notional units per point (100 shares for SPX/NDX/SPY/QQQ, $50 for ES options, $20 for NQ options) | units/contract |
| sᵢ | assumed dealer sign (+1 dealer long gamma, −1 dealer short gamma) | – |
| T | time to expiry in years, ACT/365, computed from timezone-aware datetimes | years |

## 2. Exposure per contract

```
baseᵢ = sᵢ · OIᵢ · Γᵢ · Mᵢ                     change in delta (underlying units) per 1.0-point move
GEX_delta_per_point = baseᵢ
GEX_usd_per_point   = baseᵢ · S                change in dollar delta per 1.0-point move
GEX_usd_per_1pct    = baseᵢ · S · S · 0.01     change in dollar delta per 1% move   (default)
```

Defining M as "notional units per point" lets one formula serve both equity-style and futures
options. For futures options, dollar delta = Δ · M · F, so Γ · OI · M · F is the change in dollar
delta per point, which is the same expression.

Units are never mixed. `convert_units()` converts aggregates at a single reference price.

**Hand check** (in `tests/test_engine.py`): one call with OI = 1,000, Γ = 0.002, M = 100, S = 5,000.
- delta/point = 1000 · 0.002 · 100 = 200
- $/point = 200 · 5000 = $1,000,000
- $/1% = 1,000,000 · 50 points = **$50,000,000**

## 3. Positioning assumption (the dominant source of model risk)

Public OI does not show who is long or who is short. Every sign convention is an assumption.

| Model | calls | puts | Interpretation |
|---|---|---|---|
| `conventional` (default) | +1 | −1 | Dealers long call gamma and short put gamma. This is the common public "GEX" convention. |
| `dealer_short_all` | −1 | −1 | Customers net long all options. |
| `dealer_long_all` | +1 | +1 | Customers net short all options. |
| `custom` | ±1 | ±1 | Set explicitly. |

`python -m gexsys sensitivity --config …` re-runs one chain under every model, so you can see how
much the levels depend on this choice. Labels always say "modeled".

## 4. Greeks

* Vendor Greeks are used as supplied and tagged `PROV`, with the vendor timestamp.
* When gamma is missing:
  - if IV is present, gamma comes from the model;
  - if IV is also missing and the quote has a valid bid/ask, IV is solved from the mid by bisection,
    then gamma is computed.
  - Either way the result is tagged `CALC`. Otherwise the contract is excluded and counted.
* Models:
  - **Black-Scholes-Merton** with continuous dividend yield q for SPX/NDX (European):
    `Γ = e^{-qT} φ(d1) / (S σ √T)`
  - **Black-76** for options on futures: the same formula with S = F and q = r.
  - SPY/QQQ are American. BSM gamma is used as an approximation. `crr_american` (a binomial tree)
    quantifies the error, and a test asserts it stays under 5% for near-dated ATM ETF puts. Deep ITM
    American puts and calls near ex-dividend dates can diverge more.
* T has a floor of one minute, so 0DTE gamma stays finite. Expiry reference times are set per
  product:
  - SPX/NDX standard monthlies and ES/NQ quarterly options: 09:30 ET (AM, special opening quotation).
  - Everything else: the close, which is 13:00 ET on early-close days.
* Rates and dividends: `GEX_RISK_FREE_RATE` (default 4%) and `GEX_DIV_YIELD_<SRC>` (default 0).
  These matter for IV solving and recomputed gamma, not for vendor gamma.

Validation: `tests/test_pricing.py` compares analytic gamma against central finite differences of
the price (relative error < 1e-3), checks put-call parity, the IV round trip, and the hand value
Γ(100,100,1y,σ=0.2) = φ(0.1)/20.

### 4a. ETF options in index terms

ES uses SPX and SPY options; NQ uses NDX and QQQ. With r = index price / ETF price, each ETF option
becomes an index-equivalent contract: strike K·r (exact; it is only *grouped* with the nearest listed
index strike when levels, walls and max-pain candidates are built: the nearest of every listed index strike in the
chain, the lower one on a tie, if it is within 0.75 × the median gap between listed strikes, else K·r itself to the
cent), open interest OI/r, same IV. An ETF
option without a Cboe IV gets one solved from its own bid/ask before conversion (IV is scale-invariant). BSM gamma is homogeneous of degree -1 in (S, K), so
Γ(rS, rK) = Γ(S, K)/r and

  (OI/r) · Γ(rS, rK) · 100 · (rS)² = OI · Γ(S, K) · 100 · S²

The converted contract carries exactly the ETF option's dollar gamma. Vanna and charm are degree 0, and
their exposures use OI·multiplier·S, which is also unchanged.

With the forward path on (`EngineConfig.forward_math`, `gexsys/parity.py`) the reference price is the same-day
parity forward F0, not the quoted index price the ratio was taken against. The converted ETF options are moved onto
F0 (`rebase_etf`): r becomes r·F0/S_quoted, so K and OI scale by F0/S_quoted and its inverse and each ETF option keeps
its own moneyness K/S and, by the identity above, its dollar gamma. Without this, a quoted index off the forward
shifts every ETF strike against every index strike: on 7 Dec 2026 Tradier's derived NDX read 0.16% (about 43 points)
above both F0 and Yahoo's ^NDX on all 17 passes checked, which put every QQQ strike about 40 NDX points high.

### 4a-2. Overnight: the close's options at the futures' price (`basis.futures_implied`, since 8 Dec 2026)

Outside the cash session NDX and NDXP options do not trade, so every overnight quote is the close's. The futures do
trade. While the futures trade (session state ETH) and these options do not, the Tradier forward path prices the
close's chain at the index price the futures imply:

  P = F_fut / b_close

F_fut is the newest NQ futures 1-minute close (Yahoo, about 10 minutes behind, at or before the snapshot), and b_close
is the measured futures / index basis of the last close. That is the same ratio the levels are mapped with, so the
levels' futures price is the futures' own. Each IV stays solved at the close's quotes, on its own parity forward F.
Gamma is then priced sticky-strike at P: F' = c_T·P with c_T = F / S_close unchanged. The same holds for the exposure
scale (P²), the walls, the first-expiry tags and the heat bands. Zero gamma is a sweep over prices of the same
contracts, so it does not move with P.

The levels stay held at the close in these cases:
- the futures bar is over 20 minutes old;
- the basis is unavailable;
- P is more than 5% from the close (a bad print);
- the futures are closed.

SPXW trades overnight (Cboe GTH), so ES keeps its own live parity forward and never takes this path. The reference
text names the futures price and its time; the heatmap marks these stretches "options closed: the close's chain at
the futures' price". Tests: `tests/test_overnight_move.py` recounts each gamma with its own Black-76.

### 4b. Inputs and missing IV

* Rate and dividend yield: `GEX_RISK_FREE_RATE` (default 4%) and `GEX_DIV_YIELD_<SOURCE>` (defaults
  SPX 1.3%, NDX 0.7%, SPY 1.3%, QQQ 0.6%) are used whenever gamma is recomputed.
* IV order: the vendor's IV (Tradier: ORATS' mid_iv, else smv_vol; any vendor IV is used only when
  0 < IV ≤ 500%, since chains carry 1000% placeholders); else solved from the bid/ask mid of a two-sided quote
  (bid above zero: a 0.00 bid is no market; 18 Dec 2026) at the quote's own time; else a
  borrowed IV (counted in the warnings). The borrowed IV, fixed 7 Dec 2026 so that it never depends
  on the order of the feed:
  - the smile: every basket contract's own IV (the two steps above), grouped by (root, expiration);
    where several IVs share a strike (the call and the put) they are averaged;
  - the curve used: the contract's own root and expiration if it has any IV, else the same
    expiration over every root;
  - the value: the IV at the same strike if there is one (so a deep in-the-money call takes the
    out-of-the-money put's IV at its strike, as put-call parity implies); else linear in strike
    between the nearest IVs below and above; beyond the ends, the end's IV.
  - fixed details (a recount, 7 Dec, found these unstated): "expiration" is the exact expiry time, so
    SPX (AM) and SPXW (PM) on one date are two curves; the smile takes every basket contract, open
    interest or not; the mid is solved European (BSM) by bisection on [0.01%, 500%] and refused when
    half a cent of price moves the vol more than 2 points (`gexsys/pricing.py`), which is the
    usual case for a deep in-the-money mid below intrinsic value. A refused solve borrows; it does not
    fall back to the vendor's IV, because the Tradier provider keeps ORATS' hourly IV only for a
    contract without a two-sided quote (a fresher quote beats an hour-old model). The recount of the
    ES chain at 16:10:57 UTC: net -77.10e9 against -77.12e9, zero gamma within 0.1 pt, walls exact;
    every borrowed IV was the opposite type's at the same strike.
  - minutes from expiry: the same rules, nothing special. T is floored at 60 s, so a 0DTE option's vega is tiny
    and most of its mids are refused; the refusal and the borrowed IV then decide the expiry. The NQ recount of
    7 Dec at 3:59:57 PM ET (3 s before the 0DTE expiry) was 3.3% off only because the recount had drifted from
    these rules (no refusal on its forward path: a QQQ put quoted 4.34/4.50 kept a 491% IV; nearest-strike
    borrowing; the mean, not the median, of the long expiries' rates; V6 on long fits only, which on four ES
    passes kept a same-day fit the app had refused). Fixed 8 Dec in `tools/verify_tradier.py`:
    net -6.7839e9 against -6.7839e9, the 0DTE expiry -1.472e9 against -1.472e9, reference exact.
  - on the forward path (an index expiry with a parity fit) the order is: Black-76 on (F, DF) from a mid that
    passes V5 (refused the same way); else its parity twin's (the same root, expiry and strike, the other type,
    solved from that one's own quote: put-call parity gives both one IV; added 8 Dec 2026, launch audit P1, after
    the SPX 18 Dec 8000 put, OI 371,642, took ORATS' 44.7% while its call solved at 23%); else the vendor's IV, also
    after a refused solve; else the borrowed IV (`gexsys/engine.py` `_on_forward`, counted as "parity twin"). The vendor-after-refusal step matters: on that pass 776 contracts took it,
    and borrowing instead would move the net 3%. The verifier's own recount: -6.7813e9.
  With `recompute_greeks = "always"` the vendor's own gamma
  is never used: Cboe rounds it to 4 decimals, which overstated deep in-the-money 0DTE gamma by ~40x.

### 4e. The charm clock (`gexsys/clock.py`, clock-v1, 9 Dec 2026)

Today's chain repriced at later times in the cash session. **Only time changes:** each contract keeps its IV, open
interest, positioning sign and the price it was priced at (sticky strike, as `gamma_profile`).

* **Horizons** (`clock.horizons`, from `marketcal`, so early closes work): now + 30 min, each full hour after it, the
  close - 15 min, the close - 1 min. Before the open they start from the open; from the close - 1 min, none ("the
  session is over").
* **At a horizon h:**
  * T = (expiry - h) / `YEAR_SECONDS`, floored at `pricing.MIN_T`.
  * A contract whose expiry (its own settlement time; AM-settled roots go at the open) is at or before h drops out.
  * A contract on its own forward keeps its carry rates: c_T(h) = c_T^(T_h/T), DF(h) = DF^(T_h/T).
* **Outputs per horizon:**
  * zero gamma (the engine's crossing rule);
  * the walls (the largest call / put exposure at or above / below the price);
  * each named level's strength change: CW, PW, C1-C3, P1-P3 and Ab1, as total |exposure| of the strikes within
    half a band width, `ladder.band_width`. Sign is ignored, so a percentage stays meaningful.
* **Pin candidate:** the strike with the largest |net exposure| within 0.5 sigma of the price at the close - 15 min.
* **Charm flow:** sum of sign x OI x multiplier x S x charm x 3600 / `YEAR_SECONDS`, the modeled dealers' delta change
  per hour from time passing alone. charm is `pricing.bsm_charm` (per year, time passing). The Cockpit shows its
  negative, the hedge trade (+ = dealers buy), the same sign as `charm_flow_usd_per_day` on Levels and Bias.
  * Black-76 futures options use q = r.
  * On the forward path the rates the carry implies are used: r = -ln DF / T, q = r - ln c_T / T. DF x c_T = e^(-qT) is
    then exactly the delta factor of an option on F = c_T x S.
* **Futures:** prices map with the same mapping as the other live levels.
* **Proof:** `tests/test_clock.py`.
  * At h = now every row's gamma and exposure equal the engine's, bit for bit, and zero gamma and the net equal the
    calculation's.
  * Charm matches a finite difference of delta in time (relative 1e-4) for BSM, Black-76 and the forward path.
  * At-the-money 0DTE gamma rises into expiry while off-strike gamma falls.
* **Labelled "model":** "time decay only; price, IV and open interest held". A pin candidate is not a prediction.

### 4f. Level bands (`gexsys/bands.py`, bands-v1, 11 Dec 2026)

Each level's 80% band: the 10th to 90th percentile of 400 recalculations in which the uncertain inputs move. Every
draw recomputes zero gamma, the walls, the nearest expiry's C1, C2, P1, P2, Ab1 and its 0DTE flip with the engine's
own rules. The bands are computed in the background on this PC, at most every 5 minutes per market, from the newest
calculation; the Cockpit shows them under each level and as a stripe at the chart's right edge, mapped to futures
with the result's own mapping.

* **OI.** One past day pair per draw, a whole day at once.
  * Each contract is scaled by its bucket's factor: how much the same contracts' open interest changed from one OCC
    file to the next.
  * Buckets: call or put, ln(K/S) in 0.5-sigma steps (beyond 3 sigma pooled), DTE bucket, all on the later day's
    price and sigma.
  * That is the error of using one close's open interest a session later. Listings new on the later day are left out.
  * Source: `occ_cache/raw/<yyyymmdd>/` (`tools/import_occ_raw.py` brought in 2-8 Dec from the `raw` branch).
  * Measured 2-11 Dec (7 pairs): the typical bucket changes 1-4%; 0DTE at the money grows 1.4x to 24x over its last
    session, so 0DTE-driven levels get wide bands. That is real, not noise.
* **IV, Tradier.**
  * A quoted contract: a price uniform in [bid, ask], solved on its own Black-76 forward and discount at the quote's
    time. The solve is a vectorized Newton step from the point IV, which agrees with the engine's bisection to 1e-8
    (`tests/test_bands.py`).
  * A solve the engine would refuse (QUOTE_TOL / vega > QUOTE_MAX_VOL_ERR) keeps the point IV and is counted.
  * A borrowed IV: one of the IV order's other answers, equal weights (parity twin: it or the vendor's; vendor: it or
    the neighbouring strikes'; nearest strike: either neighbour).
* **IV, OCC path.** Per expiry, one residual (Tradier IV - OCC-path IV on the same index contracts, |m| < 0.5 sigma,
  same DTE bucket). The residuals are collected whenever both chains ran within 10 minutes and saved by day in
  `bands/resid-<market>.json` (this PC only). Until one is saved, the IV group says so and is not drawn.
* **ETF ratio.** Uniform in the range of the ETF ratio seen this session (`ChainSnapshot.etf_ratio`). ETF strikes x
  factor, open interest / factor; grouping onto index strikes is kept.
* **Held fixed:** the positioning sign, the rates and the price.
* **Seeds and order.** seed = the first 8 bytes of sha256(market|asof), big-endian. Combined draws: PCG64(seed); one
  group alone: PCG64([seed, 1 + its index in (oi, iv, ratio)]). Within a draw: the day pair, the ratio, the quote
  prices, the borrowed choices, the residuals.
* **"most":** for each group, 100 draws that vary it alone; the widest p90 - p10 wins. The help shows every width.
* **Speed.** The engine's per-contract profile terms are computed once. A draw that changes only open interest
  reweights them; one that changes IVs or strikes recomputes only the changed contracts whose d1 comes within 8 of
  zero somewhere on the grid (beyond that a term is below 1.3e-14 of its peak). A full-size ES pass: about 60 s.
* **Exactness.** With every factor 1 and no IV change, a draw goes through the engine's arithmetic element for
  element and equals the point estimate bit for bit: plain loop, numpy and forward paths (`tests/test_bands.py`).
* **Saved.** Every pass is appended to `bands/<market>-<chain>/<yyyymmdd>.jsonl` (this PC only), the input of
  `studies/band_width/v1.json`. The pin candidate's study is `studies/pin_forecast/v1.json`. Both report "too few
  (n)" until 40 sessions (`tools/band_studies.py`).

### 4d. The previous session's smile (`gexsys/smile.py`, rules v1, this PC only)

For each expiry of session P (the last completed session, else the one before):

* Rows: out of the money against the forward F = S·e^((r−q)T), IV in [0.03, 3.0], last trade inside P's
  cash session, expiry after P's close. S is the row's own underlying price; T = (expiry − last trade) / 365 days.
* x = ln(K/F)/√T, so expiries of different length share one axis. Rows from P's last hour are used; the whole session
  only when the last hour cannot make a smile.
* Bins of width 0.1·σ_ref (σ_ref = the VIX-family vol at that expiry). In a bin, rows further than max(2 vol pts,
  3 MAD) from the median are cut; the bin is the mean of the rest, x and IV alike. Every row weighs 1 (rules v2,
  1 Dec 2026: LSE's volume is the download day's, 0 on a chain fetched the next day, so it is neither a filter nor
  a weight).
* Screen: a bin is compared with a Theil–Sen line through up to 3 bins on each side (itself left out); the worst one
  goes while it misses by more than max(3 vol pts, 4 × the median miss), at most a quarter of the bins.
* Fit: at least 5 bins, 2 on each side of x = 0; monotone cubic (PCHIP) through the bins, flat beyond the ends.
* Today, contract with strike K, expiry e: x from today's price and time left; IV from e's own fit, else total
  variance interpolated in time at equal x between the nearest fitted expiries, else the nearest fit. If P is the
  session before the vol date, the result is multiplied by curve_vd(T)/curve_P(T) of the VIX-family curve.
* 0DTE: no vol (left out). Fit quality per expiry (RMS miss in vol points, outliers) is in the
  snapshot's `smile` block.

Checked by the verifier with its own code on synthetic rows shaped like LSE's (3 expiries, 51 claims: bins, screen,
fit, IV and gamma), all within the tolerances fixed beforehand. Not yet checked on a live LSE session.

### 4e. Today's live smile (`gexsys/livevol.py`, this PC only, since 1 Dec 2026)

In session, LSE's WebSocket stream (`gexsys/providers/lse_stream.py`) sends every option trade with its price, the
underlying price and LSE's IV. The newest trade per contract today is kept, and each minute's changes are saved on
this PC.

* Rows: the 4d rules on today's trades, with one change: today's own expiry is kept (until 15 minutes before it
  expires). T runs from the trade to the expiry (`marketcal.option_expiry_time`: AM-settled SPX/NDX monthlies at
  09:30, the rest at the close).
* Cross-check: each row's IV is solved again from its price; a row more than 5 vol points from LSE's is dropped and
  counted.
* Fit: 4d's bins, screen and PCHIP, on the last 30 minutes' trades, the session when that is too few.
* Each contract's IV, in order: its expiry's fresh fit (a trade within 30 minutes); yesterday's shape at today's
  at-the-money level; for 0DTE, today's neighbouring fits; yesterday's surface; live fits interpolated in total
  variance; the VIX-family curve.
* The levels then come from section 5 on, unchanged, with OCC open interest. Plans graded in the track record freeze
  before 09:30 and never use live trades.

Recounted independently from the saved minutes by `tools/verify_livevol.py` (tolerances: IVs 1e-6, GEX 1e-6
relative, walls identical, zero gamma 0.01 points).

### 4c. Independent check (2026-10-23, live Cboe data)

A separate script recomputed everything from the raw Cboe responses with its own OCC parsing, expiry
times, Black-Scholes gamma, IV solver and zero-gamma search, valuing ETF options in their own prices.
Results vs the engine: net GEX within 0.006% (ES) and 0.002% (NQ); call wall, put wall and absolute-gamma
strike identical; zero gamma within 0.001 points (ES) and 1.2 points (NQ, from QQQ's 0.6% vs NDX's
0.7% dividend yield); futures mapping exact; vanna, charm and max pain identical.

## 5. Aggregation

Exposure is kept per contract and aggregated by strike (call/put/net/abs plus OI), by expiration,
and by DTE bucket (0DTE, 1DTE, 2–7D, 8–30D, 31D+). Totals: net, call, put, gross, and the sums of
positive-net and negative-net strikes.

Gamma density is net exposure per point of local strike spacing, so that strikes on different grid
widths (5-pt vs 25-pt) are comparable.

Different underlyings are never summed. One configuration means one options source.

## 6. Expiration basket

Expirations with T ≤ 0 are always excluded. On the Tradier chain, a chain whose response came at or after an
expiry that the pass still prices (T > 0 at the pass's own time) is left out too, with a warning: it holds no live
quote (the 3:59:57 PM ET pass of 7 Dec 2026 priced QQQ's 0DTE chain answered at 4:00:19 PM). By default the basket is every expiration with
DTE ≤ `max_dte` (45), including 0DTE. DTE is the time left to the expiry's own settlement in days, not a count of
calendar dates: an expiry 45 dates out stays out until 45 x 24 h remain (SPXW 1 Feb 2027 at 3:59:30 PM ET on 18 Dec 2026
was 45 days and 30 s away). `include_0dte=false` removes the same-day expiry. An explicit
`expirations: ["YYYY-MM-DD", …]` list overrides both.

## 7. Zero gamma (estimate)

The method is sticky-strike re-pricing over a price grid:

1. Grid: Pᵢ = S(1−g) + 2gS · i/(n−1) for i = 0 … n−1, with g = `grid_pct` (default 5%) and n = `grid_steps`
   (default 201).
2. At each P, every contract keeps its IV, T, OI and sign. **Gamma is recomputed** with BSM/Black-76
   at P, and the unit scale uses P. Time does not decay across the grid.
3. Net(P) = Σ sᵢ · OIᵢ · Γᵢ(P) · Mᵢ · scale(P).
4. Crossings are sign changes between adjacent grid points, located by linear interpolation; a grid point where
   Net(P) is exactly 0 is itself a crossing.
5. **Selection rule:** the crossing nearest the reference price. All crossings are exported as
   alternatives.
6. Zero gamma is **not** returned in these cases:
   - there is no crossing in range (status `NO CROSSING`);
   - contracts with IV make up less than `min_profile_coverage` (80%) of gross exposure (status
     `UNAVAILABLE`), because contracts without IV can't be re-priced.

The current sign of net GEX is never used as a zero-gamma level.

## 8. Levels

| Level | Definition | Metric shown |
|---|---|---|
| Call wall | strike with max \|Σ call exposure\| in the basket | `|call exposure|` and call OI |
| Put wall | strike with max \|Σ put exposure\| | `|put exposure|` and put OI |
| Max +GEX / Max −GEX | strike with the largest positive / most negative net | net exposure |
| Concentrations | strikes with \|net\| ≥ `min_share` of Σ\|net\|, top `top_n` | share |
| Near-price clusters | runs of adjacent significant strikes within ±`cluster_window_pct` | exposure-weighted centre |
| Expected move | S · IV_ATM · √T to the nearest expiry, plus the ATM straddle mid when quoted. ATM: the strike of the nearest expiry closest to S that has both a call and a put with an IV (its own or borrowed, section 4b), over every root in the basket (ETF strikes in index terms, so a QQQ strike × the ratio can win over an NDXP strike); IV_ATM: the mean of every IV at that strike (`gexsys/engine.py` `expected_move`) | points |
| Gamma-weighted distance | Σ\|net_k\|·\|K−S\| / Σ\|net_k\| | points |
| Near-spot concentration | gross at grouping strikes within ±1% of S, edges included / total gross | share |

Walls use the magnitude of *gamma exposure*, not raw OI, and they do not depend on the sign model.
By default (`wall_side_filter=true`) the call wall is searched at or above S and the put wall at or
below S. Without the filter, deep in-the-money calls with large OI can put the "call wall" below price.
Set `"levels": {"wall_side_filter": false}` to search all strikes.

### Additional levels (`gexsys/extras.py`)

| Level | Definition |
|---|---|
| 0DTE / next-expiration ZG, call wall, put wall | The core definitions above, recomputed on the nearest expiration only. Labeled `0DTE` when it expires today (ET), else `next MM-DD`. |
| Volume walls | Strike within ±5% of S with the most call (put) **volume** summed over the basket. Volume is today's, 15-min delayed, so it moves intraday; outside RTH it is the last session's. |
| OI walls | Strike within ±5% of S with the most raw call (put) open interest. |
| Max pain (per expiration) | argmin over that expiration's strikes K* of Σ calls OI·max(0, K*−K) + Σ puts OI·max(0, K−K*). A popular statistic, not a price target. |
| Daily expected move | anchor ± S·√V, V = implied variance of one full session from w(e) = IV_atm(e)²·T(e) (T in calendar years, as the IVs are annualized). Market closed: w of the expiration at the next session's close, with T counted from the quote time (never before the last close), since free quotes and IVs stay frozen overnight; on the OCC backup the vol curve is read at that same T. Market open: one full session of forward variance, (w(e₂) − w(e₁)) ÷ n, with e₁ < e₂ the first two session closes that have an expiration with an IV (normally today's and the next session's, n = 1) and n the sessions after e₁ through e₂ (until 13 Dec 2026, with no next-session expiration or no IV for today's, the variance from now was divided by the sessions left, which counted today's remaining hours as a whole session). Only one expiration: w(first) ÷ sessions until it. OCC backup, market closed: V = VIX1D² ÷ 252, one session whatever the calendar gap (VIX1D × VXN/VIX for NDX; study weekend_move v1, `tools/stress/weekend_move.py`); without a VIX1D close, the rule above. |
| Weekly expected move | anchor ± S·√V, V = w(this week's last expiration), never less than the daily V; during RTH today's full-session variance + w(week) − w(today). |
| Expected-move anchor | Previous session close during RTH; the last close outside RTH. The bands stay fixed for the session. |
| GEX profile | Net exposure summed into equal-width bins (≈40 bins over ±2.5% of S, width from 0.5/1/2/2.5/5/10/25/50/100/250), scaled to −99..99 of the largest bin. |
| Absolute gamma strike | argmax over strikes of Σ\|exposure\| (calls and puts together). Independent of the sign assumption. |
| Ranked tags (R: C1-C5, P1-P5, Ab1-Ab3; R0, first expiry only: C1-C7, P1-P7, Ab1-Ab3) | Strikes within 6% of the reference (R0: 3%), strongest first: C by positive net, P by negative net, Ab by total gamma. A strike within one band width (`gexsys/ladder.py` `band_width`) of a level already taken adds its exposure to that level instead of taking a rank, so a tag's value can exceed the single-strike Max ±GEX or absolute gamma strike, and Ab1 can name a different strike (`gexsys/levels.py` `ranked_levels`). |

### Second-order exposures (`extras.greek_exposures`)

These use the same positioning signs sᵢ as GEX, and only contracts with an IV. Their coverage of
gross GEX is reported.

| Quantity | Formula | Meaning |
|---|---|---|
| Vanna exposure | Σ sᵢ·OIᵢ·Mᵢ·vannaᵢ·S·0.01, with vanna = ∂Δ/∂σ = −e^(−qT)·φ(d1)·d2/σ | change in dealer dollar delta if implied vol rises 1 point |
| Charm exposure | Σ sᵢ·OIᵢ·Mᵢ·charmᵢ·S/365, with charm = ∂Δ/∂t (BSM with dividend q) | change in dealer dollar delta per calendar day of time decay |
| Hedge flow | −(vanna exposure), −(charm exposure) | dealers trade opposite their delta change to stay hedged |

Both Greeks are validated against central finite differences of delta (`tests/test_pricing.py`).
Charm is largest close to expiration, which is why its effect concentrates late in the session.

### Futures-contract translation (website and indicator panel)

Dollar figures become contracts by dividing by one contract's notional, futures price × point value:
- point value is $20 for NQ, $2 for MNQ, $50 for ES and $5 for MES;
- the indicator uses `syminfo.pointvalue` of the chart, so it adapts automatically;
- example: −$1.2B per 1% ÷ (29,900 × $20) ≈ 2,000 NQ contracts per 1% move.

Zero-gamma distance in σ is (price − zero gamma) ÷ daily expected move. Under about 0.3σ, price sits
at the flip.

### Daily bias (`gexsys/bias.py`, website Bias tab)

A transparent, rule-based reading of positioning. It is **not a forecast**: every factor, score and
reason is shown.

| Factor | Score |
|---|---|
| Gamma side | σ = (price − zero gamma) ÷ daily expected move. Above +0.3 is a range day, below −0.3 a trend day, otherwise a pivot day. Sets the day **type**, not direction. |
| Magnet | Range days: +1/−1 × min(1, distance to the absolute-gamma strike ÷ 0.5σ). Other days: half weight. |
| Charm | ±0.25 by the sign of the dealer hedge flow from time decay. A tie-breaker only: for index options this flow is a dealer buy almost every day, so at ±1 it made nearly every read Bullish (5 of 14 graded calls right, 2026-10-21 to 11-06). |
| Walls | −0.5 within 0.25σ under the call wall; +0.5 within 0.25σ over the put wall |
| Vanna | ±0.5: hedge flow if IV eases (range day) or rises (trend day) |
| 0DTE max pain | up to ±0.5 toward today's max pain if it is within 1σ |

**Reading the score:**
- Score ≥ +0.75 is bullish, ≤ −0.75 bearish, otherwise neutral.
- Confidence is from |score|: below 1.25 low, below 2 medium, otherwise high. Pivot days are always
  low.

**Base case and range by day type:**
- **Range day:** the magnet, within ±0.7σ capped by the walls.
- **Trend day:** ±0.8σ in the bias direction, range up to 1.2σ on that side.
- **Pivot day:** zero gamma, range ±0.9σ.
- **Override:** the base case always moves in the bias direction; otherwise it is price + lean ×
  min(|score|/3, 1) × 0.4σ.

**The chart:**
- An eased path from now (or the 09:30 open) to the base case.
- A ±1σ·√(elapsed/session) cone. Early closes shorten the session.

Tested in `tests/test_bias.py`.

### Considered and not added

A "volume-adjusted" 0DTE exposure (adding today's volume to stale open interest) was considered.
Practitioner sources agree that 0DTE positions are missing from OI, but no standard formula exists,
and volume cannot tell opening trades from closing ones. An invented adjustment would look precise
without being reliable, so the 0DTE levels stay OI-based and are labeled as such.

## 9. Regime

The regime is `INDETERMINATE` when either:
- \|net\| / gross < `regime_band` (5%), or
- S is within `zero_gamma_band_pct` (0.15%) of the zero-gamma estimate.

Otherwise the regime is `POSITIVE` or `NEGATIVE` by the sign of net. A modeled regime does not
guarantee any price behaviour.

## 10. Snapshot changes

`engine.diff` reports:
- the shift of zero gamma, the walls and max ± (in points);
- the change in net;
- whether the regime changed;
- the concentration shift: the total-variation distance between normalized |net|-by-strike
  distributions (0 = identical, 1 = disjoint).

## 11. Mapping to futures

See `gexsys/mapping.py`. Methods:
- `ratio`: L·F/U. This is the only method allowed for ETFs.
- `offset`: L + (F − U). Allowed only for the same index.
- `identity`: futures options on the charted contract.
- `calendar_offset`: futures options on another contract month.

Basis mapping is refused when F and U were observed more than `max_skew_s` apart. Mapped levels
round to the futures tick (0.25 for NQ/MNQ/ES/MES). Index and ETF sources are labeled **PROXY**.

## 12. Calibration and evaluation

`gexsys/replay.py` measures the calculations, not trading outcomes:
- level stability (mean and max absolute shift, share of snapshots in which a level moved);
- regime changes;
- unavailable and degraded frequency;
- latency.

Any strategy study has to be pre-registered before it runs:
- **Hypothesis:** for example, "after a zero-gamma cross in RTH, 30-minute realized range exceeds
  the median."
- **Sample split:** in-sample / out-of-sample by date.
- **Costs:** 1 tick of slippage per side plus commissions.
- **Look-ahead control:** use only snapshots whose `asof` precedes the signal bar.

### Backtesting studies (website Backtesting tab, `gexpro/studies.py`)

Each study is fixed in a definition file before any result; its SHA-256 is shown with the result, so any number can
be rerun exactly. Every input is known before the session's 09:30 ET (`tools/stress/lookahead_audit.py` L7-L9).

| Study | Definition | Question | Reports only when |
|---|---|---|---|
| Levels vs random levels (`gexpro/reaction_lab.py`) | `studies/level_reaction/v2.json` | Is price rejected at a 09:30 level more often than at a random level the same distance from the open? | a level type has 20 counted touches |
| When it works (`gexpro/splits.py`) | `studies/splits/v1.json` | Does that difference change with regime, distance from zero gamma, VIX / VXN third, event days, weekday, opex week or 0DTE share? | every group of a split has 20 sessions; Benjamini-Hochberg q = 0.10 over the tests run |
| Rule tester (`gexpro/rules.py`) | `studies/rules/fade_first_touch_v1.json`, `studies/rules/tries.json` | Does fading the first touch make money out of sample after slippage and fees? Hypothetical. | 30 out-of-sample trades in an expanding walk-forward |

Intervals (`gexpro/uncertainty.py`): 95%, 10,000 whole-session resamples, expanded percentile (BCa when the
bootstrap's bias is large), seed 20261118; the method's coverage is checked by `tools/stress/uncertainty_coverage.py`.
An interval that includes 0 reads "no proven edge yet". The tab also shows how many sessions each study still needs
at the current rate.

The rule tester replays futures 1-minute bars. From 2026-11-18 they come from the history archive (captured on the
day). For 2026-10-21 to 2026-11-17 they were downloaded on 2026-11-19 from Yahoo's 30-day 1-minute history
(`tools/backfill_bars.py`, `studies/backfill/bars/`, each file marked "backfilled" with the raw response's SHA-256).
Those bars are outcomes only: the levels still come from each session's plan frozen at 09:30, so they add no look-ahead.
Checked against the minute records captured on the day: every cash-session minute is present; highs and lows are equal
on 99.54% of minutes (15,510 of 15,582), 98.46% in the worst session; the rest differ by 0.25 to 1 point (Yahoo
revises some bars after the day). Opens were not captured on the day, so they cannot be checked this way.

The system makes no predictive claim; a study that finds nothing says so.

## 13. Quant tab (`gexpro/quant.py`, `gexsys/quant/`, definition `studies/quant/v7.json`)
Local app only: its inputs include Tradier data, which never leaves this PC. Every number names its window, unit,
sample size and time; the definition file's SHA-256 is shown under the cards.

* **Implied vs realized, one window.** Implied = a frozen pre-open plan's `em` (index points, the record's own
  method, e.g. one session at VIX1D, `em_iv / sqrt(252)`). Realized = `ref * sqrt(sum r^2)` of 5-minute futures log
  returns whose closes lie between the plan's as-of time and that session's close (consecutive closes at most 600 s
  apart; at least 80% of the window's 5-minute steps). The engine's IVs are annualized on calendar time, so
  annualized vols on a 252-session clock would differ by up to sqrt(8760 / 5796) = 1.23x: only the identical window
  is compared. Parkinson on the same bars: `sum (ln H/L)^2 / (4 ln 2)`.
* **Dealer gamma P&L (a model).** The engine's net exposure is `G = sum s * OI * M * Gamma * S^2 * 0.01`, so
  `1/2 Gamma S^2 = 50 G` and the P&L over the window is `50 G ((realized/ref)^2 - (em/ref)^2)`. It assumes one vol for
  every strike. Checked against a Black-76 repricing of a delta-hedged book, the up and down moves averaged
  (`tests/test_quant.py`).
* **GARCH(1,1), Student-t.** Daily index log returns (Tradier `/markets/history`, the last 1,000), mean fixed at the
  sample mean, `h_0` = the sample variance, `omega` estimated (no variance targeting); maximum likelihood by
  Nelder-Mead with restarts until the gradient is below 1e-3. Forecast `h_{T+1} = omega + alpha eps_T^2 + beta h_T`;
  long-run `omega / (1 - alpha - beta)`, annualized over 252 sessions.
* **VIX premium.** VIX at a close against `100 sqrt(252 mean r^2)` of the S&P 500's next 21 daily log returns, the
  last 504 completed windows (overlapping: about 24 independent). Tradier has no VXN, so NQ shows the S&P 500's.
* **Level odds.** The frozen plan's ZG, CW, PW and Ab1 as the chance of being reached before the close: first
  passage of a martingale price whose log has total standard deviation `s = em / ref` over the plan's window,
  `Phi((m - b)/s) + (S/H) Phi((-b - m)/s)` above (mirrored below), `b = ln(H/S)`, `m = -s^2/2`; in cash hours from the
  index now with `s` scaled by the square root of the share of the session left. For the nearest level above and
  below, the upper is reached first with chance `(S - L)/(U - L)`. Beside it, over graded sessions before the plan:
  touched (the level between the plan's price and the cash high/low), held (the close on the plan's side), with Wilson
  intervals, the model's mean chance and its Brier score. Checked by a seeded Monte Carlo (the discrete-step paths
  against the Broadie-Glasserman-shifted barrier, within 3 standard errors).
  The index is seen only in cash hours (overnight it shows up as the opening gap), so a path that touches a level
  overnight and returns is not graded as a touch: the model's chance runs above the record by that much, which is why
  the two are shown side by side.
* **Distribution.** 5-minute futures log returns kept on this PC, standardized by their mean and population standard
  deviation; coverage within 1/2/3 sigma with Wilson intervals; excess kurtosis `m4 / m2^2 - 3`.
* **Edge lab, system signals.** One pre-registered study per row. Below the study's minimum sample: "too few (n)".
  Otherwise "edge" only when the hit rate's Wilson interval at the Sidak level `1 - 0.95^(1/N)` clears the baseline,
  where N is every try in `studies/rules/tries.json` (the bias test is registered there as `bias_direction` v1);
  else "no edge found". Rows: the plan's bias call against 50% (minimum 30); CW and PW from the level-reaction study
  with its own verdict; band width and pin as sessions collected against their minimums (40), graded once reached.
  The ring is sessions collected against sessions needed: the minimum, or the 80%-power sample for the effect named
  (bias: 60% against 50% needs 323 at N = 9, at the verdict's Sidak level). The chance at least one result is luck
  is `1 - 0.95^N` (an upper-bound style figure: the tries are correlated).
* **Edge lab strategies (hypothetical).** Four rules, each written in `studies/rules/<name>_v1.json` before its
  first run and registered with one try (N = 14): gamma-regime reversion (positive gamma: fade a 1-sigma stretch from
  the running average price), opening-range trend (a wide first 30 minutes: trade the break to the close), variance
  premium (a call: rich implied move, range day; 50% by the model's own median) and expiry-day pin drift (the last
  hour toward the largest gamma strike). They run in the Backtesting runner on the rule tester's sessions (one trade
  a session, next-bar entries, 1 tick each way, $4 fees). A trade row's verdict needs 30 trades, a Sidak-level hit
  rate above 50% and a Deflated Sharpe above 0.95; means carry Newey-West errors; half-Kelly comes from the lower end
  of the hit-rate interval. The wall-touch rule shows its own walk-forward result. The NDX-SPX pair is an
  Engle-Granger test (one-lag ADF on the residuals, MacKinnon 2010 critical value): no pair rule while it fails.
  Look-ahead: audit L11.
* **Options (hypothetical, local only).** From the newest Tradier chain pass the app saved (no extra call): the
  nearest PM expiry (NDXP, SPXW) settling at least a day after the quotes. The forward and discount factor come from
  the levels' parity method (`gexsys/parity.fit_chain`, section 4a) over that root's expiries of the pass; each of the 11
  strikes nearest F shows its parity gap (C_mid - P_mid) - DF (F - K) against half the call's plus half the put's
  spread. The smile: our Black-76 IV from each out-of-the-money mid, Tradier's mid IV and the IV of LSE's last trade
  at or before the quotes (never a later one). One at-the-money straddle, x100: delta and gamma against the forward
  (the index quote can be stale out of hours; one more than 0.3% from F is flagged), theta over one calendar day,
  vega per vol point. The one-day Taylor P&L delta dF + gamma dF^2/2 + theta for dF = +/- F sigma sqrt(1/365) is shown
  beside a full repricing (DF held); the gap is the Taylor error. The quotes' time is the newest sized bid/ask; Tradier's
  end-of-day rows (size 0) count as the 4:15 pm option close.
* **Regime.** A 2-state Gaussian hidden Markov model (calm, stormy: ordered by variance) on 5-minute futures log
  returns. Baum-Welch in logs (log-sum-exp) on up to 20 sessions before the one shown, never that one; runs split at
  every gap, each starting from pi0; a fixed start, so no random draws. The ribbon is the filtered probability
  P(stormy_t | returns up to t), never smoothed; across a gap of k bars the filter applies A^k. After a big print
  (more than 3 calm sd), the prior of a switch is P(calm_{t-1}) a_01, written down before the print; the posterior
  is P(calm_{t-1}, stormy_t | up to t).
* **Risk (hypothetical).** One long contract held one session, close to close, from the index's last 252 daily log
  returns (the index stands in for the future; NQ $20, ES $50 a point). VaR and ES at 95% and 99%: historical (the
  type-7 quantile of the losses; ES the mean loss at or beyond it), normal (`z sd - mean`, `sd phi(z)/(1-a) - mean`),
  GARCH (the next-session sd, mean 0) and Cornish-Fisher `z + (z^2-1)S/6 + (z^3-3z)K/24 - (2z^3-5z)S^2/36` (K excess),
  shown only while it increases with z over [-4, 4]. The Kupiec test on the last 508 sessions uses, for each day, the
  VaR from the 252 returns before it only.
* **Checks.** Unit tests for every number; a seeded GARCH parameter recovery; `tools/verify_quant.py` (the
  `quant` step of `tools/check.py`) recomputes every panel from the saved files with independent code.

Changelog: v1 (12 Dec 2026) Vol desk and Distribution. v2 (12 Dec 2026) adds Level odds; v1's definitions unchanged. v3 (12 Dec 2026) adds the Edge lab's system signals. v4 (12 Dec 2026) adds Risk. v5 (12 Dec 2026) adds Regime. v6 (12 Dec 2026) adds the Edge lab strategies. v7 (12 Dec 2026) adds Options.
