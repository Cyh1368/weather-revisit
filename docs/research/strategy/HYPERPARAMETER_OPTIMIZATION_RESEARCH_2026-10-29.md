# Theoretical basis for optimizing trade-selection hyperparameters

## Conclusion

There is no universal optimal triplet `(minimum price, minimum robust gap,
maximum cost)` from the stated gates alone.  A threshold is a decision rule,
and its optimum is conditional on: (1) the joint distribution of candidate
price, model score, fee, and time; (2) the conditional settlement probability
after selection; (3) dependence among selected positions; and (4) the chosen
objective (P&L per trade, daily P&L, return on deployed cash, drawdown, or
log-growth).  A synthetic optimization can illustrate those conditional
answers, but cannot select production hyperparameters.

## What must be estimated

For a candidate with all-in cost `c` and features `x`, estimate the
out-of-sample conditional probability

`theta(c, x) = P(Y=1 | c, x, selected by the rule)`.

Its per-contract expected settlement P&L is `theta(c,x)-c`; with a raw quote,
replace `c` by quote plus the actually rounded order fee.  The robust-gap
threshold should apply to a calibrated net edge, not merely `q-c`.

The need for calibration is substantive rather than cosmetic.  Gneiting and
Raftery define calibration as statistical consistency between probabilistic
forecasts and realized outcomes, and show why strictly proper scores provide
honest forecast evaluation [Gneiting & Raftery (2007)](https://sites.stat.washington.edu/people/raftery/Research/PDF/Gneiting2007jasa.pdf).
Guo et al. give a concrete empirical example that nominal model confidence can
be poorly calibrated and document post-hoc calibration methods
[Guo et al. (2017)](https://proceedings.mlr.press/v70/guo17a.html).

## Objective changes the answer

Let `A_h` be candidates passing hyperparameter vector `h`, and let `n_i(h)` be
the risk-capped size.

| Target | Quantity to optimize on an untouched evaluation set | Typical threshold consequence |
|---|---|---|
| Profit per selected contract | `sum_{i in A_h}(Y_i-c_i) / sum 1` | Higher gap floors often win by admitting fewer, stronger signals. |
| Expected daily P&L | `sum_{i in A_h} n_i(theta_i-c_i)` | If every added candidate has positive net edge and no binding capital/risk constraint, accepting it increases expected P&L; a high floor is not optimal for this objective. |
| Return on cash | `sum n_i(Y_i-c_i) / sum n_i c_i` | Often favors lower costs for a fixed edge, but only after calibration. |
| Drawdown / tail loss | an out-of-sample lower quantile or expected shortfall of day P&L | Favors fewer trades, smaller correlated clusters, and possibly a higher gap floor. |
| Log growth | held-out average `log(W + sum n_i(Y_i-c_i))` | Requires an explicit bankroll and strong safeguards against estimation error. |

Kelly's original analysis concerns maximum exponential capital growth under
specified odds and probabilities; it does not turn an uncalibrated confidence
threshold into an optimal trade rule [Kelly (1956)](https://onlinelibrary.wiley.com/doi/abs/10.1002/j.1538-7305.1956.tb03809.x).

## Why in-sample threshold searches are misleading

Searching a large grid and reporting its best in-sample cell selects noise as
well as signal.  The holdout-sample literature describes data-inspired model
modification as exaggerating apparent fit, which is the same issue in a
threshold sweep [On the Use of Holdout Samples for Model Selection](https://www.aeaweb.org/articles?id=10.1257%2Faer.102.3.477&page=162).
Choose the threshold grid and objective on training/validation periods, freeze
the selected setting, and measure it once on a chronologically later test
period.  For small samples, report uncertainty intervals and prefer broad,
stable plateaus over a single sharply best cell.

## Defensible theoretical workflow

1. Define all-in cost and a daily risk/correlation cap before optimizing.
2. Use chronological training data to fit a calibration map from candidate
   features to `theta`; keep a validation block for choosing thresholds.
3. Grid-search lower cost bound, minimum calibrated edge, and maximum cost
   subject to minimum sample/count and tail-risk constraints.
4. Select a robust Pareto point (e.g., highest validation expected P&L within a
   permitted loss quantile), not merely the largest observed mean.
5. Freeze it for a final later test block; re-estimate only on a preset cadence.

Without those inputs, claims such as “75¢, 4¢, and 90¢ are optimal” are
assumption-specific simulation outputs rather than evidence about a strategy.
