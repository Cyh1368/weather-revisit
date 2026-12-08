# Hybrid live-test review — 2026-11-06

## Finding

The one-day test does **not** show a silent divergence between the deployed
hybrid and its replay.  Both filled orders used the configured 50% analog / 50%
harmonic model, five prior days, the 08:00 local fit start, a 4¢ robust-gap
floor, a 10¢ payoff floor, a 75¢ side-price floor, and the 2°F
hybrid/ensemble-distance veto ([live constants](../../../scripts/live_dashboard.py#L50-L58),
[entry filters](../../../scripts/live_dashboard.py#L2120-L2210)).  Reconstructing the
current replay setting reproduces the stored candidate probabilities to normal
Monte-Carlo rounding.

There is, however, a material live-risk-control omission: auto-entry does not
limit the age of the **latest temperature datum**.  The loss was entered from a
15m39s-old cutoff during a rapid warm-up.  This is a genuine implementation
gap to fix, but it is not enough to establish that a different blend weight or
threshold would be profitable.

The 15/16–0 headline is also not reliable evidence of a durable edge.  The
current reproducible result in `results/replays/hybrid_rule_sweep.csv` is
**15 wins, 0 losses** (not 16–0) after searching 168,000 model/rule cells over
28 labelled historical replay contracts.  The result is in-sample, strongly
selected, and concentrated in high-priced NO contracts over five dates.  If
“16–0” refers to another run, its inputs/settings were not preserved in the
current artifact.

## What was actually traded

Only two orders filled.  The Philadelphia attempt had `contracts: 0` and
`spent_dollars: 0`, so it is not part of the live 1–1 result.

| Contract | Entry (UTC) | Side / execution | Model at entry | Final Kalshi result | Assessment |
|---|---|---|---|---|---|
| `KXHIGHTATL-26NOV05-B80.5` | 17:40:39 | NO; 1.23 contracts at 81¢ | 76.3°F hybrid, 75.3°F ensemble, worst-case P(win) 90.92% | YES | Loss |
| `KXHIGHTNOLA-26NOV05-B80.5` | 18:16:10 | NO; 1.32 contracts at 76¢ | 77.2°F hybrid, 77.5°F ensemble, worst-case P(win) 87.74% | NO | Win |
| `KXHIGHPHIL-26NOV05-B78.5` | 17:53:13 | NO; no fill | 74.5°F hybrid, 73.9°F ensemble | NO | Exclude |

Primary records are the immutable [trade replay ledger](../../../data/auto_trade_replays.jsonl),
the [decision/order ledger](../../../data/auto_trade_decisions.jsonl), and
[portfolio snapshots](../../../data/portfolio_history/portfolio_2026-11-05.jsonl).
The two final results were independently confirmed from Kalshi's market API:
[`ATL`](https://api.elections.kalshi.com/trade-api/v2/markets/KXHIGHTATL-26NOV05-B80.5)
and [`NOLA`](https://api.elections.kalshi.com/trade-api/v2/markets/KXHIGHTNOLA-26NOV05-B80.5).

## Atlanta: the decisive failure mode

The Atlanta replay (`replay_id` `7b943aa571564278b13300c3d5ffe9f2`) was
captured at `2026-11-05T17:40:39Z`, but its forecast line and final MADIS input
ended at `17:25:00Z`, temperature 75.2°F.  Thus the signal used information
that was **939 seconds / 15.65 minutes old**.  The replay record has a fresh
*retrieval* indicator (`last_madis` about 17 seconds), but that measures fetch
recency, not the timestamp of the last temperature observation.

The subsequent persisted five-minute path shows why that matters:

| Timestamp UTC | KATL observed temperature | Running daily maximum |
|---|---:|---:|
| 17:25 (model cutoff) | 75.2°F | 75.2°F |
| 17:40 | 78.8°F | 81°F by the completed station-day record |
| 18:50 | 80.6°F | 81°F |

Source: [KATL rows in `temp5min_2026-11-05.csv`](../../../data/temp5min_2026-11-05.csv).
The raw forecast archive independently records the jump from a 76.3°F
prediction/running maximum at 17:40 to a 78.8°F running maximum by 17:55 and
80.6°F by 19:05 ([forecast archive](../../../data/forecasts_2026-11-05.csv)).
So the loss is explained by a rapid unobserved rise, not by a bad fill or an
incorrect contract-side mapping.

New Orleans had the same issue in weaker form: its 18:16:10 entry used an
18:00 cutoff (16.17 minutes old), but it settled NO and won.  Therefore the
freshness defect is a risk-control finding, not proof that it alone determines
every outcome.

## Why the current code allows it

`build_payload` forms the forecast from the available MADIS and METAR data;
the forecast begins at the last usable observation
([forecast construction](../../../scripts/live_dashboard.py#L2668-L2758)).  It even
computes `obs_age` for the chart ([lines 2810–2816](../../../scripts/live_dashboard.py#L2810-L2816)).
But `evaluate_surface_auto_trades` gates local time, quotes, peak uncertainty,
probabilities, ensemble agreement, price, edge, and payoff—without accepting
or checking the last-observation timestamp
([entry evaluator](../../../scripts/live_dashboard.py#L2120-L2210)).  The candidate
and replay schemas also do not persist a clearly named `observation_age_sec`.

The historical hybrid reconstruction is cutoff-safe but has the same missing
gate: it derives its cutoff from `forecast_at_trade.line[0]` and excludes later
observations ([`_points`](../../../research/hybrid_threshold_rule_sweep.py#L66-L85)).
It does **not** qualify or sweep a cutoff-age rule.  Thus this is not an
implementation mismatch that makes the live result incomparable; it is a
shared untested exposure in both the replay and live system.

For the 15 selected historical trades, the cutoff-age median is 11.9 minutes;
11 of 15 exceed 10 minutes.  Applying a provisional 10-minute filter to that
already-selected set leaves only five winning trades.  It would have rejected
both filled Nov. 5 orders.  That is enough to justify a safety pause and a
prospective test, but far too little data to call 10 minutes an optimized
threshold.

## Model and statistical interpretation

At Atlanta entry, both the hybrid (76.3°F) and independent ensemble (75.3°F)
were approximately 4–6°F below the ultimately winning 80–81°F bin.  Requiring
agreement between them did not diversify this error: both forecasts shared a
stale, fast-changing local situation.  The present 2°F agreement veto therefore
cannot be interpreted as an independent calibration check.

Taking the logged robust P(win) values literally and treating the two fills as
independent, the probability of at least one loss was about 20.2%; the
probability of the observed ordering (Atlanta loses, New Orleans wins) was
about 8.0%.  A 1–1 day is consequently not extraordinary under the model's own
advertised risk.  More importantly, those are model probabilities rather than
validated calibrated probabilities, so they should not be used as evidence that
the loss was merely bad luck.

The replay's winner is especially vulnerable to selection optimism:

- `hybrid_threshold_rule_sweep.py` searches 5 blend weights × 3 prior-day
  caps × 5 fit starts × 8 robust gaps × 8 payoff floors × 5 price floors × 7
  distance caps = **168,000 cells**
  ([grid](../../../research/hybrid_threshold_rule_sweep.py#L33-L39),
  [enumeration](../../../research/hybrid_threshold_rule_sweep.py#L340-L352)).
- The winning live setting selects 15 historical contracts, all NO, across
  Oct. 31–Nov. 4.  The same fixed setting is 9–0 before Nov. 4 and 6–0 on Nov.
  4, but it was selected after those outcomes were known; that split is not a
  pre-registered holdout.
- The replay collection consists of attempted contracts, not an immutable
  every-sweep opportunity universe.  It supports a faithful reconstruction of
  a captured decision but not an unbiased estimate of all opportunities a new
  rule would have considered.

## Recommendation

1. Keep auto-entry paused.  Do not retune analog weight, gap, or payoff floor
   from two fills.
2. Before re-enabling, add a fail-closed latest-observation-age gate to the
   entry evaluator, and persist `forecast_cutoff_utc`,
   `observation_age_sec`, and the latest observation timestamp in every
   candidate, decision, and replay record.  Use the forecast cutoff/observation
   timestamp, not source-fetch age.
3. Treat any initial age limit (for example, 10–15 minutes) as a conservative
   operational safeguard, not a fitted performance parameter.  It must be
   evaluated prospectively.
4. Record the complete pre-payoff candidate set each sweep, as required by
   `AGENTS.md`, including the new freshness fields.  Freeze the live rule and
   run a time-ordered prospective scorecard with settlement outcomes before
   claiming a hybrid trading edge.
5. Separate forecast calibration from P&L.  For each snapshot, later score
   daily-high error, bin Brier score, and calibration by observation age and
   warming rate.  This will reveal whether the important fix is freshness,
   rate-of-rise uncertainty, or both.
