# Theoretical position sizing for selected binary contracts

## Answer

For a literal **$1 budget with whole contracts**, the two choices are identical in this price band: `floor($1/p_i)=1` for every `p_i ∈ [0.75,0.90]`. There are not different numbers of contracts to buy. If fractional contracts are allowed, or if the fixed notional is large enough that rounding differs, use **equal notional** as the neutral default. One-contract sizing makes a 90¢ contract consume 20% more capital than a 75¢ contract; equal notional gives every selected opportunity the same cash loss limit. Neither is an edge-optimal rule: sizing should ultimately depend on calibrated net edge and correlation, with a portfolio loss cap.

The simulation supports that choice as a risk-normalization convention, but it cannot establish that the strategy has positive edge. Every favorable scenario below assumes, by construction, that the latent settlement probability is at least the all-in price.

## Model audit

The original structure needs one important correction. A binary contract's settlement value is not a continuous draw `v_i ∈ [p_i,q_i]`: it settles at $0 or $1. Interpret `v_i` as a latent settlement probability `θ_i`, then draw `Y_i | θ_i ~ Bernoulli(θ_i)`. For `n_i` shares purchased at all-in cost `p_i`, settlement P&L is `Π_i = n_i(Y_i-p_i)` and expected P&L is `n_i(θ_i-p_i)`.

This report defines `p_i` as **all-in executable cost**, so that the stated 4¢ robust-gap and 10¢ maximum-profit gates already include estimated taker fees. If the supplied `p_i` is a displayed quote instead, replace it everywhere by an order-level, rounded cost `(order cost + fee)/contracts`; without a fee schedule and rounding rule, the numerical model is under-specified.

The bound `θ_i ∈ [p_i,q_i]` is not a consequence of the gates; it is a favorable calibration assumption. In reality a model can be overconfident (`θ_i < p_i`) or underestimate an event (`θ_i > q_i`). Results below therefore describe sensitivity conditional on that assumption, not a backtest or evidence of profitability. Independence is also favorable for weather-like portfolios; common forecast/station errors would widen portfolio-tail losses.

## Synthetic experiment

- Random seed: `20261029`; portfolios per N: `100,000`; N: 2 through 10.
- For every contract: `p ~ Uniform(0.75, 0.90)` and `q | p ~ Uniform(p+0.04, 1)`. Thus every generated trade passes the stated price/gap constraints. This is a transparent stress-test generator, not an empirical distribution.
- For each scenario, draw settlement independently conditional on `θ`. The same price/gap draws and uniform outcome marks are reused across scenarios within each portfolio to make their comparison paired.
- Equal quantity: one contract per opportunity. Equal-notional comparison: $1 per opportunity and fractional contracts `n_i=1/p_i`. The continuous comparison isolates the allocation principle. With integer-only contracts, $1 gives `floor(1/p_i)=1` throughout this price interval, so it is exactly the equal-quantity rule; integer rounding, margin constraints, exits, and fees beyond the all-in price convention are excluded from the plotted comparison.

### Latent-probability scenarios

| Scenario | `θ_i` | Meaning |
|---|---|---|
| Pessimistic (market value) | `p_i` | No expected edge; every fee-inclusive trade is breakeven before fees already embedded in price. |
| Skeptical | `p_i+(q_i-p_i)Z`, `Z~Beta(1,3)` | Only one quarter of the quoted gap on average. |
| Uniform within bound | `Uniform(p_i,q_i)` | The user's proposed favorable interval, treated solely as a sensitivity case. |
| Optimistic (model bound) | `q_i` | The model is exactly right at its upper bound. |

## Distribution plots

Each panel is a histogram-density line for average **realized settlement profit per contract**. The equal-notional panel is the fractional-contract idealization and its P&L is divided by fractional shares, so the plotted unit remains dollars per contract. With whole contracts and a $1 budget, that panel would exactly equal the one-contract panel. Axes are identical within a figure.

### N = 2

![Distribution plot for N=2](plots/profit_per_contract_n2.svg)

### N = 3

![Distribution plot for N=3](plots/profit_per_contract_n3.svg)

### N = 4

![Distribution plot for N=4](plots/profit_per_contract_n4.svg)

### N = 5

![Distribution plot for N=5](plots/profit_per_contract_n5.svg)

### N = 6

![Distribution plot for N=6](plots/profit_per_contract_n6.svg)

### N = 7

![Distribution plot for N=7](plots/profit_per_contract_n7.svg)

### N = 8

![Distribution plot for N=8](plots/profit_per_contract_n8.svg)

### N = 9

![Distribution plot for N=9](plots/profit_per_contract_n9.svg)

### N = 10

![Distribution plot for N=10](plots/profit_per_contract_n10.svg)

## Numerical summary

Amounts below are per contract. `P(loss)` is the probability the portfolio's average settlement P&L is negative. The mean is nearly unchanged by N and independent-portfolio distributions generally concentrate as N grows. Because this payoff is asymmetric and discrete, `P(loss)` and a particular quantile need not move monotonically at every small integer N. Correlated settlements would materially reduce diversification.

| N | Sizing | Scenario | Mean | 5th pct. | Median | 95th pct. | P(loss) |
|---:|---|---|---:|---:|---:|---:|---:|
| 2 | Equal quantity | Pessimistic (market value) | 0.01¢ | -36.79¢ | 15.21¢ | 21.91¢ | 31.9% |
| 2 | Equal quantity | Skeptical (Beta(1,3)) | 2.72¢ | -35.91¢ | 15.70¢ | 22.04¢ | 27.3% |
| 2 | Equal quantity | Uniform within bound | 5.44¢ | -35.07¢ | 16.12¢ | 22.15¢ | 22.7% |
| 2 | Equal quantity | Optimistic (model bound) | 10.78¢ | -32.93¢ | 16.78¢ | 22.37¢ | 13.0% |
| 2 | Equal $1 notional (fractional) | Pessimistic (market value) | 0.01¢ | -37.45¢ | 15.31¢ | 21.95¢ | 31.9% |
| 2 | Equal $1 notional (fractional) | Skeptical (Beta(1,3)) | 2.73¢ | -36.78¢ | 15.82¢ | 22.08¢ | 27.3% |
| 2 | Equal $1 notional (fractional) | Uniform within bound | 5.47¢ | -36.15¢ | 16.26¢ | 22.19¢ | 22.7% |
| 2 | Equal $1 notional (fractional) | Optimistic (model bound) | 10.83¢ | -33.98¢ | 16.96¢ | 22.40¢ | 13.0% |
| 3 | Equal quantity | Pessimistic (market value) | -0.11¢ | -47.87¢ | 14.08¢ | 20.69¢ | 44.1% |
| 3 | Equal quantity | Skeptical (Beta(1,3)) | 2.59¢ | -46.06¢ | 15.00¢ | 20.85¢ | 38.4% |
| 3 | Equal quantity | Uniform within bound | 5.34¢ | -20.04¢ | 15.67¢ | 21.02¢ | 32.3% |
| 3 | Equal quantity | Optimistic (model bound) | 10.77¢ | -17.46¢ | 16.61¢ | 21.31¢ | 18.8% |
| 3 | Equal $1 notional (fractional) | Pessimistic (market value) | -0.11¢ | -47.93¢ | 14.18¢ | 20.80¢ | 44.1% |
| 3 | Equal $1 notional (fractional) | Skeptical (Beta(1,3)) | 2.61¢ | -45.56¢ | 15.14¢ | 20.96¢ | 38.4% |
| 3 | Equal $1 notional (fractional) | Uniform within bound | 5.38¢ | -20.86¢ | 15.84¢ | 21.12¢ | 32.3% |
| 3 | Equal $1 notional (fractional) | Optimistic (model bound) | 10.85¢ | -18.13¢ | 16.79¢ | 21.41¢ | 18.8% |
| 4 | Equal quantity | Pessimistic (market value) | -0.02¢ | -33.58¢ | -4.50¢ | 20.01¢ | 53.7% |
| 4 | Equal quantity | Skeptical (Beta(1,3)) | 2.65¢ | -32.64¢ | 13.75¢ | 20.21¢ | 47.3% |
| 4 | Equal quantity | Uniform within bound | 5.37¢ | -31.29¢ | 15.15¢ | 20.39¢ | 40.3% |
| 4 | Equal quantity | Optimistic (model bound) | 10.75¢ | -9.86¢ | 16.48¢ | 20.73¢ | 24.4% |
| 4 | Equal $1 notional (fractional) | Pessimistic (market value) | -0.02¢ | -34.18¢ | -4.22¢ | 20.17¢ | 53.7% |
| 4 | Equal $1 notional (fractional) | Skeptical (Beta(1,3)) | 2.67¢ | -33.02¢ | 13.85¢ | 20.36¢ | 47.3% |
| 4 | Equal $1 notional (fractional) | Uniform within bound | 5.41¢ | -31.36¢ | 15.32¢ | 20.54¢ | 40.3% |
| 4 | Equal $1 notional (fractional) | Optimistic (model bound) | 10.84¢ | -10.40¢ | 16.67¢ | 20.86¢ | 24.4% |
| 5 | Equal quantity | Pessimistic (market value) | 0.03¢ | -25.25¢ | -1.38¢ | 19.49¢ | 57.6% |
| 5 | Equal quantity | Skeptical (Beta(1,3)) | 2.73¢ | -23.94¢ | -0.24¢ | 19.71¢ | 50.9% |
| 5 | Equal quantity | Uniform within bound | 5.45¢ | -22.79¢ | 14.15¢ | 19.91¢ | 43.5% |
| 5 | Equal quantity | Optimistic (model bound) | 10.81¢ | -5.62¢ | 16.33¢ | 20.28¢ | 26.3% |
| 5 | Equal $1 notional (fractional) | Pessimistic (market value) | 0.03¢ | -25.97¢ | -1.29¢ | 19.68¢ | 56.8% |
| 5 | Equal $1 notional (fractional) | Skeptical (Beta(1,3)) | 2.76¢ | -24.44¢ | -0.03¢ | 19.89¢ | 50.1% |
| 5 | Equal $1 notional (fractional) | Uniform within bound | 5.50¢ | -23.17¢ | 14.27¢ | 20.08¢ | 42.7% |
| 5 | Equal $1 notional (fractional) | Optimistic (model bound) | 10.91¢ | -6.16¢ | 16.52¢ | 20.44¢ | 25.8% |
| 6 | Equal quantity | Pessimistic (market value) | -0.01¢ | -31.35¢ | 1.00¢ | 19.06¢ | 41.4% |
| 6 | Equal quantity | Skeptical (Beta(1,3)) | 2.71¢ | -18.93¢ | 1.83¢ | 19.31¢ | 34.6% |
| 6 | Equal quantity | Uniform within bound | 5.39¢ | -17.17¢ | 3.14¢ | 19.54¢ | 27.6% |
| 6 | Equal quantity | Optimistic (model bound) | 10.76¢ | -13.22¢ | 16.11¢ | 19.94¢ | 14.0% |
| 6 | Equal $1 notional (fractional) | Pessimistic (market value) | -0.00¢ | -31.44¢ | 1.01¢ | 19.26¢ | 42.2% |
| 6 | Equal $1 notional (fractional) | Skeptical (Beta(1,3)) | 2.73¢ | -19.58¢ | 1.91¢ | 19.50¢ | 35.4% |
| 6 | Equal $1 notional (fractional) | Uniform within bound | 5.43¢ | -17.65¢ | 3.34¢ | 19.72¢ | 28.4% |
| 6 | Equal $1 notional (fractional) | Optimistic (model bound) | 10.86¢ | -13.14¢ | 16.31¢ | 20.11¢ | 14.8% |
| 7 | Equal quantity | Pessimistic (market value) | -0.03¢ | -25.74¢ | 2.66¢ | 18.70¢ | 36.2% |
| 7 | Equal quantity | Skeptical (Beta(1,3)) | 2.65¢ | -24.41¢ | 3.44¢ | 19.00¢ | 28.8% |
| 7 | Equal quantity | Uniform within bound | 5.33¢ | -13.64¢ | 4.37¢ | 19.27¢ | 21.3% |
| 7 | Equal quantity | Optimistic (model bound) | 10.72¢ | -10.31¢ | 15.89¢ | 19.71¢ | 8.2% |
| 7 | Equal $1 notional (fractional) | Pessimistic (market value) | -0.03¢ | -26.09¢ | 2.62¢ | 18.90¢ | 36.7% |
| 7 | Equal $1 notional (fractional) | Skeptical (Beta(1,3)) | 2.68¢ | -24.47¢ | 3.48¢ | 19.20¢ | 29.3% |
| 7 | Equal $1 notional (fractional) | Uniform within bound | 5.38¢ | -14.23¢ | 4.49¢ | 19.47¢ | 21.8% |
| 7 | Equal $1 notional (fractional) | Optimistic (model bound) | 10.82¢ | -10.43¢ | 16.08¢ | 19.89¢ | 8.7% |
| 8 | Equal quantity | Pessimistic (market value) | -0.06¢ | -21.56¢ | 3.67¢ | 18.40¢ | 42.4% |
| 8 | Equal quantity | Skeptical (Beta(1,3)) | 2.65¢ | -20.25¢ | 4.65¢ | 18.73¢ | 33.9% |
| 8 | Equal quantity | Uniform within bound | 5.38¢ | -18.49¢ | 5.52¢ | 19.04¢ | 25.2% |
| 8 | Equal quantity | Optimistic (model bound) | 10.76¢ | -7.48¢ | 15.63¢ | 19.51¢ | 9.8% |
| 8 | Equal $1 notional (fractional) | Pessimistic (market value) | -0.06¢ | -22.05¢ | 3.60¢ | 18.61¢ | 42.5% |
| 8 | Equal $1 notional (fractional) | Skeptical (Beta(1,3)) | 2.68¢ | -20.53¢ | 4.66¢ | 18.93¢ | 33.9% |
| 8 | Equal $1 notional (fractional) | Uniform within bound | 5.43¢ | -18.52¢ | 5.60¢ | 19.24¢ | 25.3% |
| 8 | Equal $1 notional (fractional) | Optimistic (model bound) | 10.86¢ | -7.66¢ | 15.82¢ | 19.70¢ | 9.8% |
| 9 | Equal quantity | Pessimistic (market value) | -0.00¢ | -25.14¢ | 3.92¢ | 18.09¢ | 48.4% |
| 9 | Equal quantity | Skeptical (Beta(1,3)) | 2.67¢ | -16.99¢ | 5.52¢ | 18.47¢ | 39.4% |
| 9 | Equal quantity | Uniform within bound | 5.33¢ | -15.61¢ | 6.42¢ | 18.77¢ | 30.2% |
| 9 | Equal quantity | Optimistic (model bound) | 10.72¢ | -5.25¢ | 15.17¢ | 19.31¢ | 12.1% |
| 9 | Equal $1 notional (fractional) | Pessimistic (market value) | 0.00¢ | -25.12¢ | 3.76¢ | 18.30¢ | 48.3% |
| 9 | Equal $1 notional (fractional) | Skeptical (Beta(1,3)) | 2.70¢ | -17.38¢ | 5.52¢ | 18.68¢ | 39.3% |
| 9 | Equal $1 notional (fractional) | Uniform within bound | 5.38¢ | -15.73¢ | 6.47¢ | 18.98¢ | 30.2% |
| 9 | Equal $1 notional (fractional) | Optimistic (model bound) | 10.82¢ | -5.46¢ | 15.34¢ | 19.50¢ | 12.1% |
| 10 | Equal quantity | Pessimistic (market value) | 0.02¢ | -22.20¢ | -1.04¢ | 17.83¢ | 53.4% |
| 10 | Equal quantity | Skeptical (Beta(1,3)) | 2.71¢ | -15.05¢ | 6.01¢ | 18.26¢ | 43.8% |
| 10 | Equal quantity | Uniform within bound | 5.41¢ | -13.05¢ | 7.15¢ | 18.63¢ | 33.5% |
| 10 | Equal quantity | Optimistic (model bound) | 10.76¢ | -3.43¢ | 10.83¢ | 19.18¢ | 13.7% |
| 10 | Equal $1 notional (fractional) | Pessimistic (market value) | 0.02¢ | -22.35¢ | -0.91¢ | 18.06¢ | 53.0% |
| 10 | Equal $1 notional (fractional) | Skeptical (Beta(1,3)) | 2.74¢ | -15.67¢ | 5.97¢ | 18.47¢ | 43.4% |
| 10 | Equal $1 notional (fractional) | Uniform within bound | 5.47¢ | -13.31¢ | 7.20¢ | 18.83¢ | 33.2% |
| 10 | Equal $1 notional (fractional) | Optimistic (model bound) | 10.87¢ | -3.64¢ | 11.05¢ | 19.38¢ | 13.6% |

The machine-readable source for this table is [summary.csv](summary.csv).

## What the simulation says—and does not say

- With `θ=p`, expected P&L is zero, and the distribution is still highly asymmetric: frequent small gains versus occasional large losses. A 4¢ claimed model gap does not by itself change this; calibration determines whether it is real.
- Moving from the skeptical to uniform and optimistic scenarios shifts expected P&L upward because it assumes progressively more of the model gap is real. It is an assumption-driven result.
- Equal notional is not automatically higher-return. It changes the price weighting slightly: cheaper contracts receive more shares but the same dollars. Its purpose is comparable dollars at risk, not superior expected P&L. With the literal $1/whole-contract implementation, it is identical to one contract here.
- For an edge-aware extension, estimate `θ_i` out of sample, calculate `e_i=θ_i-p_i`, group correlated contracts, then cap/scale allocations by a conservative fraction of a correlation-aware Kelly or risk-budget solution. Do not use the raw `q_i-p_i` as an edge without calibration.

## Reproduction

Run `python3 research/theoretical-position-sizing/simulate.py` from the repository root. It overwrites only the plots, CSV, and report in this directory, using no external packages or live data.
