# HISTORY.md

=====

2026-10-28 21:06:36
Re-engaged auto-entry with a 10¢ live payoff bound and frozen-threshold candidate logging.
- Kept the 10¢ after-fee maximum-profit floor and one-entry-per-station/event-date cap.
- Enabled automatic entry under the persistent live-order arm.
- Added `data/auto_trade_candidates.jsonl` snapshots for otherwise-qualified candidates on every sweep.
- Frozen 5¢, 10¢, and 15¢ threshold pass/fail fields are recorded before the active 10¢ gate is applied.
- Added root `AGENTS.md` guidance and verified 13 auto-trade tests plus the full repository check.
=====

2026-10-28
Reviewed prospective auto trades and paused entry.
- Reconciled seven filled $1 surface-v3 NO orders against current executable-side marks: approximately $7.27 value on $7.00 cost at review time.
- Disabled new automatic entries pending calibration under current Weather Company settlement.
- Raised the future after-fee payoff floor from 4¢ to 10¢ and added a persistent one-entry-per-station/event-date guard.
- Existing positions and automatic exits were left untouched.
=====

2026-10-27 16:24:04
Clarified the dashboard's split auto-trade status.
- Kept automatic entry enabled.
- Kept automatic exits disabled.
- Updated the dashboard criteria status to show both settings explicitly.
- Preserved the live-order arm without submitting any order.
- Verified Python compilation and whitespace checks.
=====

2026-10-27 16:23:30
Enabled the persistent live-order arm marker without submitting any trade manually.
- Created `data/AUTO_EXIT_ARMED`, which the dashboard reads at startup to permit live orders.
- Confirmed the auto-trade code is already enabled with its fixed $1, 8-cent robust-gap, and 5-cent profit rules.
- Attempted to start the dashboard service, but the process did not remain running in the managed environment.
- Confirmed no Kalshi order endpoint was called by this task.
- Live service startup remains the handoff blocker; the arm marker will apply when the service starts.
=====

2026-10-27 16:17:58
Corrected the read-only Seattle opportunity assessment after rechecking the sweep-array indices.
- Confirmed Seattle 56–57°F NO is a surfaced opportunity under the fixed rule.
- Recomputed its default ensemble window using the 14:30 and 15:00 grid points, not later-day stress points.
- Calculated approximately 97.25% worst-case NO probability, 75¢ executable cost, 1.31¢ fee, and 20.94¢ net edge.
- Confirmed the 5¢ profit threshold and 8¢ robust-gap threshold both pass.
- Confirmed no live order is being placed because `auto_exit_armed` is false.
=====

2026-10-27 16:16:28
Read-only checked the running dashboard for Seattle surfaced opportunities and auto-trade activity.
- Found Seattle contracts in the raw sweep, but none passes the fixed 8-cent robust-gap and 5-cent profit rule.
- Confirmed the closest 56–57°F NO candidate fails the robust-gap test after the +1°F stress scenario.
- Confirmed the live API reports no Seattle positions.
- Confirmed live order placement is disarmed (`auto_exit_armed=false`).
- Found no current auto-trade ledger and only older dry-run Seattle entries in the legacy log; no live order was placed.
=====

2026-10-27 12:59:52
Wired auto-trading to the newest robust opportunity surface with fixed, slider-independent thresholds.
- Enabled the current auto-entry path at a fixed $1 stake, using the market-favored YES or NO side.
- Required an 8-cent worst-case robust gap and 5-cent maximum after-fee profit, independent of display slider values.
- Added no-entry guards for existing positions and a permanent per-ticker claim ledger across restarts and cancellations.
- Added detailed local JSONL audit records with timestamps, model probability sweeps, forecasts, ensemble checks, prices, fees, thresholds, decisions, and order results.
- Replaced the old auto-buy decision path, documented the criteria on the dashboard, and verified 11 tests, compilation, and whitespace checks.
=====

2026-10-27 10:14:19
Added a configurable minimum-profit slider to the robust opportunity filter.
- Kept the default minimum after-fee profit at 5 cents per contract.
- Added a browser-persisted range from -2 to 10 cents.
- Connected the slider to the actual maximum-profit gate used for surfaced opportunities.
- Updated the criteria text, control label, summary metadata, and location-table highlights live.
- Verified dashboard JavaScript parsing, the full unittest suite, Python compilation, and diff whitespace checks.
=====

2026-10-27 10:11:03
Fixed the live dashboard POSITIONS tab so it only renders contracts from the current station-local event date.
- Reproduced the issue with a prior-day and current-day portfolio position in the payload path.
- Confirmed the portfolio API cache was retaining all non-zero positions, including older event tickers.
- Kept the raw portfolio cache unchanged for account operations and applied the filter only to dashboard payload enrichment.
- Used the event date encoded in each ticker and the configured stations' local settlement dates to define today.
- Added and passed a regression test, the full unittest suite, Python compilation, and diff whitespace checks.
=====
[2026-10-25 08:36:10]
[Audited weather trading evidence and odds, added current-source and per-fill safety guards, and wrote a prospective validation plan.]
- [Found that current Kalshi daily-temperature events use The Weather Company after an August 2026 source change, outside the repository's July backtests.]
- [Classified the historical lotto-tail profit as an unvalidated proxy concentrated in two winners, with some forecast-after-quote joins.]
- [Traced displayed odds to an uncalibrated running-maximum simulation and a Kalshi YES midpoint rather than an executable return.]
- [Blocked the old automatic entry paths for later settlement dates and capped each YES fill at the candidate's required gross edge.]
- [Added a dashboard source alert and a report specifying source-matched snapshots, strict as-of replay, calibration, and prospective testing.]
=====

=====
[2026-10-25 08:54:31]
[Researched Weather Company settlement access and upstream data, then added event-specific source and NWS proxy reporting to the live dashboard.]
- [Confirmed the public Weather Company portal shows daily highs for free, but its terms restrict automated collection without permission.]
- [Verified that its US Daily Climate page primarily relays NWS CLI with CF6 backup, while hourly METAR observations remain intraday proxies.]
- [Compared one October 24 snapshot: 12 official and six preliminary Weather Company highs matched their NWS CLI values; one station had no Weather Company report.]
- [Updated the dashboard to read Kalshi rule source and climate ID, show NWS CLI reports and ASOS highs, and link to the Weather Company publication.]
- [Removed post-transition NWS hard-floor strikeouts, kept automatic buying blocked, and documented the access and validation limits.]
=====
=====
2026-10-26 00:14:56
Audited the October 25 Kalshi weather trades and tightened the dashboard's market-following signal.
- Reconciled the three fills from the Kalshi API: Atlanta YES near 69¢, Austin NO near 74¢, and Chicago NO at 76¢.
- Replayed decision-time local observations and ensemble snapshots without future weather inputs.
- Found that Atlanta and Austin contradicted the independent ensemble mean, while all three model signals were fragile to a one-degree shift.
- Replaced the simple midpoint-plus-gap highlight with fail-closed peak-time, ±1°F, and ensemble agreement gates.
- Verified the repository checks in the project virtual environment and parsed the added JavaScript helpers with Node.
=====
=====
2026-10-26 10:40:41
Separated the forecast regression window from the full-day running maximum used for contract probabilities.
- Confirmed that the 08:00 local fit start is a stability heuristic rather than an empirically calibrated universal cutoff.
- Measured large probability sensitivity across 06:00–10:00 starts for the three October 25 trades.
- Kept the 08:00 regression start instead of selecting a new hour from only three outcomes.
- Added full-day observations as a separate running-maximum input to the main forecast, peak sweep, and forecast API paths.
- Added and passed a regression test proving that an earlier daily maximum cannot disappear when the regression window is trimmed.
=====
=====
2026-10-26 10:55:00
Compared current low-cost hosting options for securely publishing the live dashboard.
- Recommended the existing AWS Lightsail deployment path on the $12 monthly 2 GB plan for dependable hosting.
- Identified free Tailscale Serve on an existing computer as the cheapest private-access option, with lower uptime.
- Found Hetzner cheaper in cash terms but requiring migration, separate IPv4 pricing, and region considerations.
- Rejected sleeping or ephemeral free application tiers for the always-running collector and persistent history.
- Required authentication, HTTPS, secret isolation, automatic restart, firewall restrictions, and off-server backups.
=====
=====
2026-10-26 14:36:28
Replaced the dashboard's outdated opportunity description with the current robust market-following criteria.
- Added an expanded, visible criteria panel above the opportunity table.
- Documented the local decision window, market-side rule, eight-point stress-tested gap, and ensemble agreement.
- Documented fail-closed behavior and the distinction between midpoint research signals and executable prices.
- Removed comments and empty-state wording that described the retired percentage-support controls.
- Made missing ensemble peak timing fail closed so the displayed behavior matches the written criteria.
=====
=====
2026-10-26 14:57:59
Added a user-controlled opportunity-gap slider to the live dashboard.
- Added a minimum robust gap slider ranging from minus two to ten percentage points.
- Kept eight points as the default and persisted the selected value in browser storage.
- Applied the selected value across every peak-time and plus/minus one-degree stress scenario.
- Updated the visible criteria and opportunity summary immediately when the slider moves.
- Verified Python checks, forecast tests, whitespace, and dashboard JavaScript parsing.
=====
=====
2026-10-27 00:03:13
Audited the October 26 opportunity-surface trades and tightened economic and ensemble gates.
- Reconciled Seattle NO at 95 cents, Los Angeles NO at 82 cents, and Denver YES at 97 cents against fills, weather archives, ensemble snapshots, and current market outcomes.
- Found that all three looked likely to win, but Seattle and Denver offered less than five cents of after-fee upside per contract.
- Found an 8.5-degree disagreement between Denver's model high and independent ensemble mean despite both selecting the same contract side.
- Changed the gap slider to use worst-case model probability minus executable ask and estimated taker fee, with a five-cent minimum after-fee payout.
- Added an ensemble-distance gate and verified that the revised rule retains Los Angeles while rejecting Seattle and Denver even at a minus-two-point slider setting.
=====

=====
[2026-12-07 21:08:41]
Moved repository-root Python and shell scripts into scripts/.
- Kept the shared data directory and credentials at the repository root.
- Updated the dashboard, watchdog, replay, and test commands.
- Updated research tools and archived backtest instructions to find the moved Python modules.
- Documented the entry-point changes for existing cron and PM2 configurations.
- Reproduced the known settlement-source test failure on the pre-move commit.
=====
