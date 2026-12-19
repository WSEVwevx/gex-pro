# Changelog

User-visible changes, newest first ([Keep a Changelog](https://keepachangelog.com/en/1.1.0/)). Each line names its
pull request on GitHub (WSEVwevx/intraq).

## [Unreleased]

### Added
- Sandbox: a page where you build your own screen from the cards of the other pages. Pick any card for NQ, ES or
  both, drag tiles to swap them, drag a corner to size them (or use the keyboard), and keep up to 20 named layouts
  in this browser. Three templates are always there: NQ, ES and NQ + ES side by side. Each tile is the real card
  with its live data, help, Explain and links; tiles share one request per address, so a full screen costs no
  more than one page. Layouts export and import as text. (#297)

### Changed
- The product is now called INTRAQ (it was GEX PRO): the window, the website, the indicator, the Library, the
  docs and the messages. Old records keep the old name; the internal package and folder names are unchanged. (#291)
- The GitHub repositories are renamed `intraq` and `intraq-data` (were `gex-pro` and `gex-pro-data`). The public site moved
  to https://wsevwevx.github.io/intraq/; the old address no longer answers. (#293)
- Track record: the OCC estimate's own record is now graded on GitHub and shown on the public site too. It starts on 25 Nov 2026, from the archive's
  pre-open snapshots (labelled rebuilt, counted apart from plans frozen live), keeps each session's 09:30 paste and flags early closes. Your PC keeps a copy. (#165)
- Indicator panel: "Day vs ±1σ" (how much of today's expected move the day's high and low have used, up and
  down) and, in the Data row, when the next paste comes ("next 12m"), or NEW PASTE READY once it is out. The
  paste carries the next slot from the market calendar (nx; paste format 6). (#162)
- Indicator: a "Next levels" row in the info panel (Compact and Full): the nearest level above and below price and how far. (#161)
- The Data chip says "OCC + LSE" on your own PC (the public site, which has no LSE data, keeps "OCC"). (#159)
- No yellow estimate banner: the tag under the price names the source and now also whether 0DTE is in. (#158)
- Today's plan lists the three levels nearest above and below the price, with their distance. (#158)
- News: a "Next up" card (the next high-impact US release, countdown, forecast and previous, today's priced-in
  move for NQ and ES) and the week's US releases at a glance. (#158)
- Data health checks the Heatmap's sources seconds after the first levels, not minutes later. (#158)

### Fixed
- Backtesting: a study whose track record has stopped growing says "paused since <date>" (with the reason behind
  its ?) instead of a "~date" it could never reach; the Rule tester's "Have" counts the sessions it can use. (#164)
- Indicator: alert cooldowns now hold on a live bar (they were reset between ticks, so a touch alert could
  repeat every bar); no "-$NaN" in the hover text when a paste has no net GEX. (#161)
- News: the week strip's release dots were invisible (zero size); they show now. (#160)
- After midnight the first expiry (today's) has no vols in the previous session's smile; the next expiry now stands
  in, so the plan and the paste keep C1-C7, P1-P7 and Ab before the open. (#158)
- The full ladder is back on the OCC + LSE smile chain: C1-C7, P1-P7, Ab1-Ab3, the 0DTE flip and the largest -GEX
  are in the TradingView paste and on the site again (1.0.0 still trimmed them to C1 and P1). The VIX-family fallback
  keeps only the levels that matched a full chain. (#155)
- NQ keeps its smile (and so its full ladder) in the evening: until Yahoo posts the day's VXN close, hours after
  the VIX family's, the NDX smile is moved by the VIX family's change instead of falling back to the one-vol curve.
  Data health says so. (#156)
- After a restart the app replaces the current slot's TradingView paste with its first new calculation, so an update
  never leaves the older paste on the Copy button until the next slot. (#157)

## [1.0.0] - 2026-12-02

### Changed
- The pages are back in a sidebar on the left, grouped (Market, Insight, Resources) with their icons and keys, and
  the ticker strip with both markets is back under the top bar (owner, 2 Dec 2026). (#153)
- The TradingView paste is published again: the OCC estimate (with the live smile on this PC) is pasted every 30
  minutes and at 09:45 ET like any calculation. Cboe is gone for good, so holding estimates back left the
  indicator on 16 Nov levels. The paste marks its provider and that zero gamma is an estimate. (#153)
- Data health: a row that works now is "Working" even when it has history (past days saved with gaps, past
  mornings without a GitHub save, the live stream outside the session); that history moves to the row's details.
  Real errors still show. `tools/check.py` no longer excuses an old paste. (#153)
- The zero gamma help says that today's expiring options count when the live smile is in, and how far they moved
  it on the one day measured. (#152)

## [1.0.0rc2] - 2026-12-02

### Added
- Live implied vol (this PC only): in session each strike's vol comes from today's option trades on LSE's stream,
  0DTE included. The Levels page shows "Vol live HH:MM:SS ET" and whether 0DTE is in; Data health has a stream row.
  (#133)
- Each minute's traded contracts are saved on this PC for 10 days and can be replayed; a restart in session reloads
  them. (#135, #142)
- The app keeps the PC and its screen awake from 05:00 ET to 30 minutes after the close on trading days. (#143)
- A separate track record for the OCC estimate. (#129)
- Tools: `tools/verify_livevol.py` recounts the live path independently; `tools/session_watch.py` records a session.
  (#135, #143)

### Changed
- The app keeps running from 05:00 ET to 30 minutes after the close on trading days, even with no window open; any
  stop is logged. (#140, #146)
- The morning save runs in the cloud chain, which starts its own next run; `morning.yml` is gone. (#131, #137)
- Smile rules v2: LSE's `volume_today` is no longer a filter or a weight. (#132)
- Logs are stamped in UTC. (#141)
- Local Data health keeps every row current without its page open. (#134)

### Fixed
- The Levels vol chip reads "Vol from HH:MM ET (stream quiet)" once the newest trade is 5 minutes older than the
  calculation, instead of still saying "live". (#150)
- A missed track-record day says why: the app started after the open, was not running that day, or ran without a
  usable calculation. On the main record, a day with only estimates saved says that it grades full quoted chains
  only. (#150)
- The daily expected range names its vol source and expiry behind its "?". (#150)
- `GEX_OFF_HOSTS` now keeps the app off a host for every fetch, not only the few that checked it. (#150)
- A crash inside the market worker, the live stream, keep-awake or the idle check no longer ends that thread for
  good; it is logged and retried. (#150)
- The studies and archive state files are written whole, so two requests at once cannot leave half a file. (#150)
- `tools/check.py` asks the market calendar whether futures trade (holidays included). (#150)
- On an early close (13:00) a missed NY AM briefing is no longer written after the close; the window ends at the
  session's close from the market calendar, not 16:00. (#149)
- The Live table's expiry strip keeps a week's expiry that moved to Thursday because Friday is a holiday, and marks
  the monthly that moved with it (Juneteenth, 19 Jun 2026). (#149)
- QQQ / SPY strikes now group with the nearest listed NDX / SPX strike, as documented, even one with no open
  interest. Before, only strikes with open interest counted, so a near-tie "largest +GEX" could land on another
  strike than the independent recount. (#147)
- `tools/check.py` no longer fails the site while the TradingView paste is on hold because the levels are an
  estimate. (#147)
- "ES options chain failing" from two writers sharing one temporary file. (#136, #138)
- NQ losing its smile after the close while Yahoo had not posted VXN's close. (#139)
- An old TradingView paste is labelled with its date; tabs fit a 900 px window. (#127)
- Accessibility: dialogs keep the focus; the heatmap names itself. (#122)
- A first-run crash on a clean install; the desktop shortcut finds the Desktop. (#123, #125)

### Removed
- The v2 preview. (#120)

## [1.0.0rc1] - 2026-11-29

The release candidate. 1.0.0 ships after three live sessions on this version with no open defect above "polish"
(docs/decisions/005-gex-pro-1.0.md).

### Added
- A desktop app window: `pythonw -m gexpro.window` opens GEX PRO in its own window, reuses a running copy, and stops
  the service 3 minutes after the last window closes, never mid-write. `python tools/make_shortcut.py` makes the
  desktop shortcut. START.bat still works as before. (#116)
- The morning catch-up: a morning this PC slept through is rebuilt from GitHub's save made before the open, labelled
  "rebuilt", and graded apart from live mornings. (#115)
- Math check on Data health (this PC only): one button re-derives today's levels and the smile path with code that
  shares nothing with the engine, and says "all match" or names each difference. (#117)
- About on Data health: the version and its commit, whether GitHub has a newer one, where the data lives on this PC
  (with a button to open the folder), and "Not investment advice. Levels are estimates."
- `python -m gexpro backup` and `restore`: the snapshots, both track records and the studies in one dated zip.
  A restore never overwrites a file. The local log rotates at 10 MB x 5.
- One source badge under the key price: "Estimate · OCC OI (end of day) + VIX-family vols", or "+ LSE smile (Nov 27)",
  and "Rebuilt 2:02 PM ET" on a rebuilt morning. (#118)
- On this PC only: each strike's implied vol from the previous session's smile (LSE), with its own track record.
  Study occ_lse_accuracy v3 found it closer to Cboe's closing IVs than the VIX curve (n = 13). (#99, #105, #113)
- The morning save: the OCC estimate's raw inputs are kept on GitHub before every open. (#106)
- Studies with versioned definitions and independent recounts, shown on Backtesting. (#6-#11, #76, #100-#113)
- The command bar (Ctrl+K or /), density modes, the measuring tape and the gamma field on Levels. (#49-#55)
- The history archive: daily snapshots and 1-minute bars, append-only. (#4, #5, #95)

### Changed
- The chain is OCC open interest with Yahoo's VIX-family closes (Cboe removed). Levels from it are labelled an
  estimate, and the TradingView paste stays on hold while they are. (#31, #91, #104)
- The banner names the smile when the smile made the numbers; it used to say "no skew" either way. (#118)
- The window title shows the version and the market: "GEX PRO 1.0 rc1 · NQ".
- The Meridian design: OKLCH colour tokens, 8 font sizes, a 4 px spacing scale, borderless cards, and a phone layout
  with a bottom bar and 44 px touch targets. (#32, #38-#41, #48, #60, #66, #118)
- An earlier session's reading names its day and is never shown as current. (#92, #94, #98)
- The TradingView paste every 30 minutes, plus 09:45 ET. (#23)

### Removed
- Cboe as a source (it refused automated requests from GitHub). (#91)

### Fixed
- A plan could be built from the previous morning's snapshot when this PC was off on the morning itself (the 30-hour
  window reached back a day). No published plan was affected. (#115)
- The status chip said "Data OCCLSE", an internal name. (#118)
- A newline inside a JavaScript string could blank every page; a test now checks that every script parses. (#117)
- The heatmap's blank chart, layout jumps on first load, and dozens of wording and contrast fixes from the site
  sweeps. (#12, #43-#45, #56, #59, #63, #67-#69, #73)

### Known issues
- The level colours (call wall, put wall, zero gamma), used as text, reach 3.8 to 4.4:1 contrast on raised surfaces:
  below WCAG AA's 4.5:1 for small text. They meet it on the page and cards.
- About 260 spacing values are still off the 4 px grid. A test stops the number from growing.
- The smile needs LSE's Greeks for the previous session. Without them the levels fall back to the VIX curve, and Data
  health says why.
- No real per-strike quotes: every level is an estimate from end-of-day open interest (docs/LIMITATIONS.md).
