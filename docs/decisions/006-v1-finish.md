# 006: finishing 1.0 (changes to decision 005)

Decided: Tue 1 Dec 2026 (owner) and Wed 2 Dec 2026 (Claude, on the owner's instruction: "any questions or decisions
… I'd rather you just make that decision completely by yourself autonomously"). Each change below names who decided.

## What changed from 005
| 005 said | Now | Decided |
|---|---|---|
| Feature freeze: no new data sources in 1.0 | One exception: live option trades from a free streaming key, on this PC only, to price 0DTE and give today's vol. Nothing derived from it is published or committed | owner, 1 Dec |
| The app starts only when opened | It starts at Windows sign-in (a Startup shortcut; deleting it undoes this) | owner, 1 Dec |
| Up to ~600 calls to the IV source | Up to 2,000 a day, new work stops at 1,600; the stream makes no HTTP calls | owner, 1 Dec |
| (not covered) | The app keeps the PC and screen awake from 05:00 ET to 30 minutes after the close on trading days, and the service holds over the same window | owner, 1 Dec |

## When 1.0 ships
005's rule stands: a release candidate runs 3 live sessions with no open defect above "polish".
- `1.0.0rc2` is cut after the close on Wed 2 Dec if that day's one-day gates pass.
- Wednesday's session does not count toward the 3: it runs before rc2 exists (Claude, 2 Dec). The owner had said
  "rc2 Wed, 1.0 Fri" (1 Dec); counting sessions on rc2 gives Thu 3, Fri 4 and Mon 7 Dec, so `1.0.0` is Mon 7 Dec at
  the earliest.

## 1.0.0 ships today (owner, Wed 2 Dec 2026, evening)
The owner overrode the 3-session rule above: "release this app as version one now". 1.0.0 is rc2 plus #152-#153
(the side rail back, the paste published again, Data health). The 3-session rule is not met: 1 full live session
(2 Dec) ran on the code that became rc2. What 005's claims still lack is in docs/STATUS.md.

**The paste is published from the OCC estimate** (owner, 2 Dec: "I don't use Cboe anymore"). The hold on
estimates (rework workstreams 7-8) left TradingView on 16 Nov levels. The paste marks its provider (`prov=OCC` or
`OCCLSE`) and the estimated zero gamma (`zgs=E`); the level trim was lifted the same evening (below).

## Other decisions of 2 Dec (Claude, on the owner's instruction)
- **The level trim is lifted for the smile chain** (owner, 2 Dec evening: "get my levels back"): OCC + LSE gives
  C1-C7, P1-P7, Ab1-Ab3, the 0DTE flip and the largest -GEX again; the VIX-family fallback (one vol per expiry)
  stays trimmed. Plans in the smile series carry the full ladder from 3 Dec on; earlier plans are not regraded.
- *(Superseded, kept for the record.)* **The level trim stays.** The smile-based levels are still trimmed like the estimate. The only evidence is IV
  accuracy (study `occ_lse_accuracy` v3, n = 13), not level accuracy; lifting it needs a level study first.
- **The main track record** stays the Cboe era (10-20 Nov), closed and never regraded. From 2 Dec the OCC-estimate
  series and this PC's smile series are the records, each with its own hit rate and sample size.
- **No page cuts in 1.0.** Defects found in the sweep are fixed; any cut is proposed to the owner first.
