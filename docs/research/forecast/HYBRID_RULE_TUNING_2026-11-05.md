# Hybrid entry-rule replay — 2026-11-05

## Why this replay was rebuilt

`data/auto_trade_candidates.jsonl` starts before the hybrid rollout. Its stored
probability arrays are therefore harmonic-era surfaces and are not valid labels
for tuning the current hybrid model. The replay below uses the immutable
trade-time snapshots in `data/auto_trade_replays.jsonl` instead:

- 28 unique attempted tickers with cached yes/no settlement results;
- the exact cutoff observations, METAR/weather state, quotes, ensemble curve,
  fit window, and analog history available at the decision time;
- the same live harmonic fit, analog-path construction, 800-path daily-high
  Monte Carlo, peak-time sweep, ±1°F magnitude stress, executable quote, fee,
  ensemble-side agreement, one-location/event cap, and $1-stake P&L logic.

No future observations are used to build a forecast. The grid search is
in-sample and small, so the numbers are evidence for a safer live default, not
an out-of-sample performance guarantee.

## Model sweep

The replay varied:

- analog weight: 0.50, 0.65, 0.75, 0.85, 1.00;
- similar completed days: 3, 5, 7;
- fit-window start: 06:00, 07:00, 08:00, 09:00, 10:00 local;
- minimum robust gap: 4–20¢;
- minimum maximum-profit-after-fee: 0–20¢;
- executable favored-side price: 75–95¢;
- optional absolute hybrid/ensemble high disagreement cap: none, 1.0–4.0°F.

For every setting, entries are evaluated chronologically. At most one contract
is selected per station/event; simultaneous alternatives are ranked by maximum
profit, matching the live loop. A $1-stake result is the one-contract P&L
divided by the executable contract cost.

## Best replay cell

| setting | replay result |
|---|---:|
| harmonic weight | 50% |
| analog weight | 50% |
| prior days | 5 |
| fit start | 08:00 local |
| robust gap floor | 4¢ |
| maximum profit floor | 0–10¢ (same selected set) |
| favored-side price floor | 75¢ |
| hybrid/ensemble high-distance cap | 2.0°F |
| entries / wins / losses | 15 / 15 / 0 |
| one-contract P&L | +2.5188 contracts |
| normalized $1-stake P&L | +$3.1223 |

The 10¢ maximum-profit floor is retained because it is on the same best-P&L
plateau and prevents near-full-cost entries whose upside is only a few cents.
The 4¢ robust-gap floor is also retained: increasing it reduced profitable
entries without improving the best cell.

For comparison, the previous live hybrid settings (75% analog, up to seven
days, 4¢ robust gap, 10¢ profit, 75¢ side price, no absolute disagreement cap)
replayed as 13 entries, 11 wins, 2 losses, and +$0.6423 normalized $1-stake
P&L. The tuned cell removes both losses while still retaining the profitable
mid-priced entries in this replay.

## Live changes

`live_dashboard.py` now uses:

```text
FORECAST_MODEL = harmonic-analog-blend
ANALOG_BLEND_WEIGHT = 0.50
ANALOG_MAX_PRIOR_DAYS = 5
ANALOG_MIN_PRIOR_DAYS = 3
AUTO_TRADE_MAX_ENSEMBLE_DISTANCE_F = 2.0
AUTO_TRADE_MIN_ROBUST_GAP_CENTS = 4
AUTO_TRADE_MIN_PROFIT_CENTS = 10
AUTO_TRADE_MIN_SIDE_PRICE_CENTS = 75
AUTO_TRADE_DOLLARS = 1.00
```

The stored harmonic path remains available and archived. The 2°F rule is an
entry reliability veto: it does not replace the hybrid forecast or remove the
ensemble side-agreement rule. Candidate snapshots continue to be recorded
before the active payoff floor; the active trade decision additionally applies
the 2°F cap.

## Reproduce

```sh
.venv/bin/python research/hybrid_threshold_rule_sweep.py
```

The sweep table is written to
`results/replays/hybrid_rule_sweep.csv`. The script also supports `--quick`
for a smoke test of the current 75%/7-day/08:00 configuration.
