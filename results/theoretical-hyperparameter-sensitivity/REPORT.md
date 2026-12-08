# Conditional optimization of entry hyperparameters

## Executive result

There is no universal optimum for the 75¢ price floor, 4¢ robust-gap floor, and 90¢ maximum-cost ceiling. Under the synthetic candidate distribution used here, the optimizer changes sharply with the objective:

- **Maximize total expected daily profit:** keep all positive-edge opportunities (`min price=50¢`, `min gap=0¢`, `max cost=95¢`). A stricter gate throws away positive expected value.
- **Maximize expected profit per selected trade:** use a high gap floor and a lower price ceiling; this selects rare, high-quality trades. It is not the total-profit optimum.
- **Maximize return on deployed capital:** favor lower-priced contracts plus a high gap floor. This is a leverage/return objective, not a dollar-P&L objective.

If calibration can be negative, the robust optimum is **no trade**. Threshold tuning cannot manufacture edge. The numerical optima are conditional sensitivity results, not production recommendations.

## What is being optimized

Let `p` be all-in execution cost and `d=q-p` the claimed model gap. A candidate is selected when `L ≤ p ≤ U` and `d ≥ G`, where `L` is the price floor, `G` the robust-gap floor, and `U=1−M` the maximum cost implied by a maximum-profit floor `M`. With latent settlement probability `θ`, expected P&L per contract is `θ-p`.

The analysis evaluates: (1) expected P&L per raw candidate, a proxy for total daily P&L; (2) expected P&L per selected contract; and (3) expected P&L divided by deployed capital. Select an objective before optimizing; a high threshold can win (2) while losing badly on (1).

## Synthetic assumptions and grid

- `300,000` candidate contracts, seed `314159`; no live data or strategy code used.
- `p ~ Uniform(0.50,0.95)` and `d ~ Uniform(0,min(0.15,1-p))`, with `q=p+d`. These are illustrative, not claimed to describe production candidates.
- Grid: `L ∈ {50,55,…,80}¢`, `G ∈ {0,2,…,12}¢`, `U ∈ {80,85,90,95}¢` (maximum-profit floors 20, 15, 10, 5¢). Cost is all-in.
- Candidates are independent; correlation, capacity, integer lots, and daily risk budget are omitted.

### Calibration assumptions

| Scenario | Conditional expected edge `θ-p` | Interpretation |
|---|---|---|
| Half-calibrated gap | `0.5d` | Half the claimed gap is real on average. |
| Diminishing calibration | `d(0.8-4d)` | Larger gaps remain favorable but become less reliable. |
| Overconfident tail | `d(0.8-6d)` | Gaps above about 13.3¢ turn negative-edge. |

## Grid-search optima

`Selection` is the fraction of the synthetic candidate universe passing the gate. `Total` is expected dollars per raw candidate; multiply it by raw daily opportunities for modeled daily P&L.

| Calibration assumption | Objective | L | G | U | Selection | Total | Per selected trade | Return on capital |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Half-calibrated gap | Total expected P&L | 50¢ | 0¢ | 95¢ | 100.0% | 3.48¢ | 3.48¢ | 4.79% |
| Half-calibrated gap | P&L / selected trade | 75¢ | 12¢ | 80¢ | 2.2% | 0.15¢ | 6.75¢ | 8.71% |
| Half-calibrated gap | Return on capital | 50¢ | 12¢ | 80¢ | 13.4% | 0.90¢ | 6.75¢ | 10.38% |
| Diminishing calibration | Total expected P&L | 50¢ | 0¢ | 95¢ | 100.0% | 2.90¢ | 2.90¢ | 4.00% |
| Diminishing calibration | P&L / selected trade | 80¢ | 8¢ | 95¢ | 9.6% | 0.36¢ | 3.81¢ | 4.50% |
| Diminishing calibration | Return on capital | 50¢ | 8¢ | 80¢ | 31.2% | 1.17¢ | 3.75¢ | 5.76% |
| Overconfident tail | Total expected P&L | 50¢ | 0¢ | 95¢ | 100.0% | 1.57¢ | 1.57¢ | 2.17% |
| Overconfident tail | P&L / selected trade | 80¢ | 4¢ | 95¢ | 20.5% | 0.41¢ | 1.99¢ | 2.30% |
| Overconfident tail | Return on capital | 50¢ | 2¢ | 80¢ | 57.9% | 0.93¢ | 1.62¢ | 2.48% |

## Baseline comparison

The original gate `(L,G,U)=(75¢,4¢,90¢)` passes **23.7%** of candidates in the half-calibrated scenario, yielding **1.08¢** expected profit per raw candidate, **4.57¢** per selected trade, and **5.55%** expected return on deployed capital.

## Interpretation

1. With positive edge at every gap, broad gates maximize aggregate expected P&L; tight gates merely concentrate P&L into fewer trades.
2. With diminishing calibration, per-trade and capital-return objectives have interior gap optima. A fixed 4¢ floor is sensible only if held-out calibration supports it.
3. A minimum-gap rule cannot exclude an overconfident extreme tail. If validation finds it, add a maximum-gap rule or use a calibrated lower confidence bound on `θ-p` rather than raw `q-p`.
4. A price floor and maximum-cost ceiling are risk/capital controls unless price is predictive after conditioning on the model signal.

## Defensible empirical optimization

1. Freeze fee/rounding and choose an objective plus risk and count constraints.
2. Estimate a lower confidence bound for calibrated `θ-p` on pre-entry historical candidates.
3. Split by day/market cluster into train, validation, and untouched final test periods; tune only on validation.
4. Re-evaluate once on the final test with clustered-day uncertainty; select the simplest statistically tied setting and freeze it prospectively.

Method sources: [HYPERPARAMETER_OPTIMIZATION_RESEARCH_2026-10-29.md](../../docs/research/strategy/HYPERPARAMETER_OPTIMIZATION_RESEARCH_2026-10-29.md). Full grid: [grid_results.csv](grid_results.csv).

## Reproduction

Run `python3 research/theoretical-hyperparameter-sensitivity/simulate.py` from the repository root. It overwrites only files in this directory.
