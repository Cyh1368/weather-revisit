# Auto trade retrospective rules

## Decision

Do not add `worst_win_probability <= 0.96` as a live entry rule yet. It is a useful research guardrail because the losing trades were more confident than the winning trades, but the apparent advantage is selected from a small, correlated sample and does not survive held-out day testing. Keep the current production settings unchanged while logging this rule as a frozen prospective challenger.

## Sample and labels

This analysis uses the first successful order for each unique auto-trade ticker from October 27 through October 31, 2026. It contains 25 trades across five event days: 20 exchange-finalized wins and 5 losses. A trade is a win when the held side matches the Kalshi result. P&L uses the recorded filled contracts, spent dollars, and the binary settlement payoff.

The seven November 1 trades are excluded from the primary analysis because their labels are provisional marks from current quotes, not exchange settlements. Including them as a sensitivity check changes the sample to 32 trades, 27 wins, and approximately +$0.60 total P&L, but does not make the rules independently validated.

## What winners and losers looked like at entry

| Entry feature | Winners mean | Losers mean | Interpretation |
|---|---:|---:|---|
| Side price | 83.2¢ | 84.0¢ | No useful separation |
| Maximum profit after estimated fee | 15.8¢ | 15.1¢ | No useful separation |
| Robust probability gap | 11.7¢ | 13.5¢ | Losses appeared safer, not riskier |
| Worst stressed win probability | 95.8% | 98.4% | Model confidence was higher on losses |
| Model distance below target bin | 4.1°F | 5.1°F | Losses were farther below the bin |
| Observation distance below target bin | 5.0°F | 5.6°F | Same overconfidence pattern |
| Ensemble minus fitted high | +1.8°F | +2.1°F | Weak, overlapping signal |

All five losses were NO positions. Each target bin ultimately occurred despite the model treating it as highly unlikely. Four settled at the lower boundary of the bin and one at the upper boundary. This is consistent with an under-dispersed or overconfident upper-tail model, not with a clean price or gap effect.

## Retrospectively favorable rules

These are descriptive rules discovered after seeing outcomes. They are not approved production settings.

### Worst win probability at most 96 percent

Applying `worst_win_probability <= 0.96` to the finalized sample retains 10 trades, wins all 10, and produces approximately +$2.22. It rejects all five losses, but also rejects 10 winning trades. Including the seven provisional November 1 labels gives 13/13 and approximately +$2.65.

The interpretation is not that lower confidence is inherently better. Rather, the current model appears overconfident at the extreme end. This rule is an overconfidence circuit breaker, not a calibrated probability rule.

### Entry at or after 12:50 local

Applying `local_min >= 770` retains 11 finalized trades, wins 10, and produces approximately +$1.05. It excludes the early-day losing pattern in this sample, but it also excludes many winners and has no stable causal explanation.

### Both rules together

Applying both conditions retains 7 finalized trades, wins all 7, and produces approximately +$1.68. The smaller sample and event-day concentration make this especially vulnerable to selection noise.

### Profit floors

The existing 10¢ active floor retains 23 of the 25 finalized trades, wins 19, and produces approximately +$0.34. A 15¢ floor retains 15 trades, wins 12, and produces approximately -$0.41. This does not support raising the live floor to 15¢.

## Stability check

For each event day, the best one-feature threshold was selected using the other four days and then applied to the held-out day. The resulting filtered strategy retained 12 trades, won 8, and lost approximately $2.61, compared with approximately -$0.61 for the unfiltered 25-trade sample.

This is the key reason not to deploy the 96% rule. Its in-sample result is strong, but its rule-selection process is not stable when the day is held out. The data also contain multiple correlated markets per weather day, so counting contracts as independent overstates the evidence.

## Recommended treatment

1. Keep the current 10¢ payoff floor, robust-gap gate, side-price gate, and fit unchanged.
2. Add the 96% rule to the candidate ledger as a frozen research variant; do not use it to place or suppress live orders yet.
3. Log, for every candidate, the raw and stressed probabilities, fit/ensemble distance, local time, final result, and net executable P&L.
4. Evaluate the rule on a predeclared station-day holdout with final Weather Company outcomes. Require improvement in net P&L and proper probability scores, not merely win rate.
5. Prioritize recalibrating the upper tail and uncertainty width. The observed losing-trade pattern is a model-calibration problem before it is an entry-rule problem.

## Bottom line

Given all current evidence, adding `worst_win_probability <= 0.96` is more likely to reduce exposure to the model's overconfident mistakes, but it is not yet justified as a profit-maximizing production rule. The correct current action is to log it prospectively as a challenger and leave live behavior unchanged.
