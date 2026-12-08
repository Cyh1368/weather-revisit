# Auto-entry threshold replay

Date: 2026-11-05

## Correction

The candidate snapshots used by the original grid were generated with the
pre-hybrid `harmonic-2a` forecast. They therefore cannot validate the selected
thresholds for the current hybrid model. The threshold maximum below is kept as
an archive audit, not as hybrid evidence. The live trader has been returned to
the previously validated hybrid baseline while hybrid-era snapshots accumulate.

## Result

The **invalidated candidate-era rule** was:

- minimum worst-case robust edge: **5¢** after executable cost and fee;
- minimum maximum post-fee profit: **10¢** per contract;
- minimum executable favored-side price: **75¢**;
- absolute fitted-high versus independent ensemble-high difference: **at most 1°F**;
- retain the existing station-local time, ensemble-side agreement, peak-time sweep,
  ±1°F magnitude stress, one-location/event cap, and duplicate-position/claim guards.

The 1°F level-agreement rule was the substantive new predicate. Same-side agreement
can still be false confidence when the two models are several degrees apart; the
level cap requires them to agree on both direction and magnitude.

## Replay methodology

The sweep reads `data/auto_trade_candidates.jsonl`, as required by the repository
research contract, and joins outcomes from `data/market_results_cache.json`. It
replays candidates chronologically, applies the one-entry-per-location/event cap,
and computes normalized one-contract P&L:

```text
win  = 1 - executable_cost - fee
loss = -(executable_cost + fee)
```

The reported normalized P&L is per contract. The script also reports the equivalent
P&L for the current $1 market stake (fractional contracts are supported by the
order path). The candidate ledger contains snapshots after the existing 4¢ robust-gap and 75¢
side-price gates, so this archive cannot evaluate thresholds below those floors.
Candidate snapshots are not proof that an order was submitted. For that reason,
the sweep also reports an executed-claim cohort from
`data/auto_trade_decisions.jsonl`.

## Grid results

| Cohort and rule | Entries | Wins | Losses | P&L / contract | P&L at $1 stake | P&L excluding top 2 winners |
|---|---:|---:|---:|---:|---:|---:|
| Candidate snapshots, current 4¢ / 10¢ / 75¢, no level cap | 39 | 33 | 6 | +$0.490 | +$0.646 | not comparable to final selection |
| Candidate snapshots, **5¢ / 10¢ / 75¢ / 1°F** | 16 | 16 | 0 | **+$2.364** | **+$2.852** | **+$1.929** |
| Executed claims, current 4¢ / 10¢ / 75¢, no level cap | 44 | 38 | 6 | +$1.416 | — | — |
| Executed claims, best claim-cohort cell: 5¢ / 0¢ / 75¢ / 3°F | 26 | 24 | 2 | +$2.243 | +$2.751 | +$1.779 |

The candidate-snapshot maximum is not a live recommendation because those
probability arrays were harmonic-era arrays. A separate reconstruction of 28
hybrid replay curves found that a hybrid/ensemble level difference of at most 1°F
accepted 10/10 winning directional cases, but it does not contain the full
hybrid robust-probability sweep needed to retune the complete entry rule.

## Hyperparameter intuition

- **5¢ robust edge:** the model must retain a buffer after the ±1°F stress and
  executable fee; a 4¢ edge was too close to model error and fee drag.
- **10¢ maximum profit:** avoid trades whose upside is too small to compensate for
  a wrong bin; the candidate sweep showed the 10¢ floor on the winning plateau.
- **75¢ side price:** avoid low-confidence favored sides and preserve enough payout
  to make a correct trade worthwhile.
- **1°F fitted/ensemble agreement:** independent forecast level disagreement is a
  direct warning for the fatal over/under-shoot cases; direction-only agreement is
  insufficient.

The strict reliability/precipitation/analog-dispersion gates discussed previously
are not part of the live rule. This archive is small, correlated, and includes mixed
settlement-source regimes, so the result is a tuned historical rule rather than
validated out-of-sample performance.

Reproduce with:

```sh
.venv/bin/python research/threshold_rule_sweep.py
```

Outputs are written to `results/replays/threshold_rule_sweep_candidates.csv` and
`results/replays/threshold_rule_sweep_claims.csv`.

## Superseding hybrid-era replay

The complete hybrid reconstruction is now in
`HYBRID_RULE_TUNING_2026-11-05.md` and
`research/hybrid_threshold_rule_sweep.py`. It supersedes the invalidated table
above for live configuration: 50% analog weight, five prior days, the 08:00 fit
window, a 4¢ robust-gap floor, a 10¢ payoff floor, a 75¢ favored-side floor, and
a 2°F hybrid/ensemble disagreement cap.
