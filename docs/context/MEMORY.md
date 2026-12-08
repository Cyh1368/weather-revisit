# Repo memory

> Agents: when you learn durable facts about this repo (a fix for a recurring
> problem, a preference stated by the maintainer, a constraint discovered the
> hard way), append a date-stamped entry under 3 sentences. Never rewrite prior
> entries.

- 2026-07-07 — Maintainer prefers rare big wins over scalps (low-freq lotto-tail
  direction); don't propose high-frequency scalping strategies.
- 2026-07-07 — `scripts/check.sh` is the single verification entry point; tests
  are plain python (`python3 scripts/test_asos_temp.py`), no pytest installed.
- 2026-07-07 — The ASOS rolling-5-min pipeline exists and is tested but the live
  `collector.py` on Lightsail does not use it yet.
- 2026-07-07 — Weak-arm backtest (backtest_exit_params.py, 24 positions Jun30–Jul6):
  c=0.10 is fragile (arms early on winners, stop fires on noise; c=0.15 is worst);
  c=0.20 + gap 1.5 + stop 0.05 was best and robust (+$30 vs hold; obs-gap arm alone
  at 1.0°F nearly as good). Sample is small — 5 trades drive the differences.
- 2026-07-07 — DATA-LOSS BUG: live_dashboard.persist() rewrites temp5min_<date>.csv
  from pruned in-memory state, so after midnight rollover each day's file keeps only
  the 4 west-coast stations (last LST day to end). 07-01..05 replay data for eastern
  stations is gone; fetch/archive before ~04:00 UTC or fix persist to append/merge.
- 2026-07-07 — Kalshi hourly NYC temp = KXTEMPNYCH: settles on TWC-reported KNYC
  temp at top of hour (≈ the :51 METAR, whole-°F), trades only the final ~60 min,
  currently near-zero liquidity. Research module lives in `research/hourly-nyc/` (dry-run,
  dashboard :8110); daily system untouched.
- 2026-07-07 — KNYC (Central Park) has NO public sub-hourly feed (absent from
  MADIS HFMETAR, IEM 1-min, Synoptic HF); `research/hourly-nyc/` uses KLGA/KJFK 5-min MADIS
  proxies (trend only — level needs learned offset, logged in proxy_*.csv).
- 2026-07-07 — `signals_*.csv` `p_model` is the collector's calibrated
  P(will lock), NOT forecast.py's P(bin wins) — never backtest model-vs-market
  edges from it; rebuild model probs from `forecasts_*.csv` (bin_prob) instead.
- 2026-07-07 — Lotto-tail leg P&L shape: ~88% of entries lose the full stake;
  3 tail winners carried the +$1029 backtest. A dry week of −$5×~2/day bleed is
  EXPECTED, not a bug — judge the leg on ≥1 month, not days.
- 2026-07-07 — Lotto-tail win/loss anatomy (25 backtest entries): every loser saw the
  actual high rise +5..+18°F past entry through the bin cap, exactly to the ensemble;
  winners were days where the ensemble ALSO sat ≥~2°F inside the bought bin (or the bin
  was already locked by day_max). Ensemble-vs-bin-boundary margin at entry is the
  discriminator; a 0.5–1.5°F ensemble gate lifts the backtest +$1029→+$1166 (n=3 winners).
- 2026-07-10 — ENSEMBLE GATE WAS A NO-OP 07-07→07-10: payload ensemble entries carry
  only summary fields (no "curve"), so _ens_day_high always returned None and every
  entry took the missing-curve pass path. All 7 live entries (1W/6L, −$8.57) would have
  been BLOCKED by a working gate. Fixed by computing ens_day_high in build_payload;
  gate inputs now logged on buy_signal. Lesson: a gate that "passes on missing" fails
  silent — always log the gate's input value on every trade.
- 2026-07-10 — backtest_lotto_live.py is the reproducible backtest of the LIVE lotto
  ruleset (backtest_lowfreq.py is the stale 07-06 config). 15d Jun26–Jul10: gated
  +$1680 / minus-top-2 +$149; gate-off (what prod actually ran) minus-top-2 −$423;
  margin sweep flat 0.5–1.5, cliff at 2.0; fail-closed missing-ensemble halves P&L.
- 2026-10-26 — Oct 25 market-follow audit: ATL YES and AUS NO lost while CHI NO won.
  The two losers contradicted the independent ensemble mean, and all three signals were
  fragile to a ±1°F magnitude shift; never treat the Monte Carlo percentage as calibrated.
- 2026-10-26 — Fit-start sensitivity is material: on the Oct 25 entries, starts from
  06:00–10:00 moved bin probabilities by 41–47 points. Keep 08:00 as a regression
  heuristic, but always seed the contract running maximum from the complete local day.
- 2026-10-27 — Oct 26 surface trades were SEA NO 95¢, LAX NO 82¢, DEN YES 97¢;
  all looked likely to win but SEA/DEN offered under 5¢ after-fee upside, and DEN's
  model high disagreed with the ensemble mean by 8.5°F. Surface on executable net edge.
- 2026-10-27 — Oct 27 Seattle 56–57°F NO was auto-bought after passing ±1°F magnitude
  stress; a +2°F replay puts substantial probability in the losing bin. Fit residual
  sigma was only modestly worse than Houston (0.83°F vs 0.72°F), so curve-fit sigma is
  diagnostic rather than a defensible hard gate on this sample.
- 2026-10-27 — Nine-position Oct 24–27 replay: ensemble direction + executable
  favored-side price ≥75¢ separated all 5 winners from all 4 losers; Chicago was the
  lowest-cost retained winner at 76¢. Treat this as a prospective rule, not calibrated
  evidence—the sample is tiny and only one position was auto-placed.
- 2026-10-28 — First prospective surface-v3 day placed seven $1 NO trades; live
  mark at review was about +$0.27, with six near 99.5¢ and one Minneapolis 95¢
  entry near 0.5¢. Avoid 4–5¢ after-fee payoff entries and multiple auto contracts
  on one station/day; live entry remains paused pending TWC-regime calibration.
- 2026-10-28 — Maintainer re-engaged surface-v3 auto-entry with a 10¢ after-fee
  payoff floor and one entry per station/event date. Frozen 5¢/10¢/15¢ candidate
  snapshots are stored in `data/auto_trade_candidates.jsonl`; live order events
  remain in `data/auto_trade_decisions.jsonl`.
