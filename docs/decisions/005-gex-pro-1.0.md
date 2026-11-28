# 005: GEX PRO 1.0

Decided: Sat 28 Nov 2026 (owner, market closed). The plan is the owner's 1.0 prompt (kept privately in `notes/`).

## What 1.0 means
Six claims, each with its proof. 1.0 ships when all six hold:
1. The code computes exactly what the method says: two independent derivations agree to the tolerances below.
2. We know how far the method is from the truth, where free data allows it (study `occ_lse_accuracy` v3, below).
3. Every failure ends in a named, honest state: a fault matrix with an expected outcome per fault.
4. It runs without the PC on at 09:30, and without the public website. GitHub stays as its database.
5. It looks and feels like one finished product: design tests and a clean sweep.
6. It is a real release: version, changelog, tag, About panel, user guide, and a release candidate through 3 live
   sessions.

Feature freeze: no new pages or data sources in 1.0.

## The owner's answers
- **GitHub as the database:** "we can keep the github if needed as a database". It holds the `raw`, `archive` and
  `track-record` branches, plus the few jobs that must run while the PC is off. The public website (Pages) stops
  last, after the overlap test. The exact workflow diff will be shown first.
- **Already decided:**
  - the repo stays public;
  - keep the archive;
  - keep the TradingView paste;
  - the app starts only when opened;
  - the public morning save stays (decision 004).
- **LSE calls:** up to 600 for 1.0 ("~600 calls, full").
- **coverage** (PyPI) installed as a dev tool. It is not in `requirements.txt`.
- **Error ranges:** if shown at all, behind the "?".
- **The v2 preview** (`dashboard/v2/`) is retired.

## What the data allows (checked 28 Nov, before any result)
- **No levels check against a full chain.** The plan asked for one (walls, zero gamma, ranks). It is impossible:
  - the Cboe-era snapshots on this PC keep results only, not per-contract open interest or IV;
  - OCC keeps no history.

  So levels are never compared with a full chain in 1.0, and the page keeps saying "estimate".
- **What the snapshots do keep** is Cboe's own ATM IV at three expiries. Study `occ_lse_accuracy` v3 runs the approved
  v2 comparison at the weekly and monthly expiries: 14 points, at most 14 LSE calls, the same approved pass bar.
- **No error band on each level.** A band per level cannot be checked against truth for the same reason, so 1.0 does
  not show one. It goes to the after-1.0 list, with this reason.

## Tolerances for the independent smile check (`tools/verify_smile.py`), fixed before its first run
| Quantity | Tolerance |
|---|---|
| per-contract IV from the smile | 1e-9 absolute |
| net GEX, call GEX, put GEX | 1e-6 relative |
| call wall, put wall, absolute-gamma strike, largest +GEX strike | identical strike |
| zero gamma | 0.01 index points |
| futures levels (the frozen 09:30 mapping) | 0.01 futures points |

Wall ties: equal exposure → the strike nearer the price, then the lower strike.
