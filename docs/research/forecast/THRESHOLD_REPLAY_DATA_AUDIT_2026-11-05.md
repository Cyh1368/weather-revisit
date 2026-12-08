# Threshold-replay data audit

## Data provenance

The repository has three distinct ledgers and they must not be conflated:

- `data/auto_trade_candidates.jsonl` contains one
  `auto_trade_candidate_snapshot` per sweep after the time, quote, model-stress,
  ensemble-direction, 75¢ side-price, and 4¢ robust-gap gates, but before the
  active payoff floor. It contains the frozen `profit_threshold_pass` fields
  for 5¢, 10¢, and 15¢ maximum-profit thresholds. A candidate snapshot does not
  prove an order was submitted.
- `data/auto_trade_decisions.jsonl` contains claims, order results, skips, and
  sweeps. A claim/order result is evidence of an attempted submission; a
  candidate snapshot alone is not.
- `data/market_results_cache.json` maps tickers to cached `yes`/`no` labels. It
  is the settlement/outcome source used by the historical backtest helpers, but
  the cache does not itself carry a settlement-source or verification flag.
  Post-2026-08-14 daily-temperature markets use The Weather Company, while
  much of the older strategy research was based on NWS-era markets. Results
  across that boundary must be reported separately or explicitly marked as a
  source-regime mix.

## Recommended threshold-sweep contract

For every unique ticker, select the first cutoff-time candidate or replay
snapshot and freeze all fields that were visible then: side, executable quote,
fee, model probabilities, stress probabilities, ensemble direction, station
and event date, and the claimed stake. Join the final cached outcome only by
ticker. Never select a later candidate snapshot after the outcome became known.

For a threshold vector `h`, replay the exact order of predicates used by
`evaluate_surface_auto_trades` and vary only the intended hyperparameters. The
per-contract realized P&L is:

```text
win:  1 - executable_cost - fee
loss: -executable_cost - fee
```

For a fixed stake, multiply both terms by the stake. Report total P&L, number
of entries, win rate, average P&L per entry, and the worst daily P&L. A high
profit total from a single large winner is not equivalent to a robust rule;
also report results with the top one or two winners removed.

## Caveats for interpreting a grid maximum

The current archive is small and candidate snapshots are highly correlated:
the same ticker can appear every minute, and one station/event cap means later
rows would not all have been executable. Deduplicate by ticker and enforce the
one-entry-per-location/event rule in the replay. Keep 5¢/10¢/15¢ as frozen
prospective comparison thresholds even if a different threshold wins an
in-sample sweep.

The maximum of a broad in-sample grid is an empirical description of this
archive, not a validated production optimum. Prefer a broad plateau over one
sharp cell, and keep any final rule's intuitive explanation separate from the
numerical threshold choice. Re-run the selected rule on a later, untouched
event-date block before treating it as live evidence.
