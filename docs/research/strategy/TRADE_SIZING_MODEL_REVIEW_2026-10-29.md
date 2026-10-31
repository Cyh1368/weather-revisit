# Trade-sizing model review

**Question.** Given selected binary-event contracts with executable prices
`p_i ∈ [0.75, 0.90]` and model probabilities `q_i`, should each opportunity
receive one contract or the same cash amount?

## Bottom line

Do not choose either rule on the stated simulation alone.  The supplied
`v_i ∈ [p_i, q_i]` is a *mean/probability* assumption, but a contract held to
settlement has a binary payoff.  Simulate the binary settlement and use a
calibrated, out-of-sample estimate of its probability.  Subject to a
portfolio-risk cap and integer-lot rounding, **equal notional** is the more
coherent default: it gives every eligible contract the same cash exposure.
Equal quantity gives the higher-priced eligible contracts mechanically more
dollars of exposure; it is not neutral on capital deployed.

## Correct random variable and P&L

For a favored-side contract held to settlement, let `Y_i ~ Bernoulli(θ_i)`,
where `θ_i` is the unknown true probability of settlement at $1.  Kalshi
describes event contracts as settling at $1 if the outcome occurs and $0
otherwise [Kalshi, *Working with Event Contracts*](https://news.kalshi.com/p/what-are-event-contracts).
If `f_i` is the **per-contract opening fee actually charged**, then settlement
profit for `n_i` contracts is

`Π_i = n_i [Y_i − p_i − f_i]`, and `E[Π_i | θ_i] = n_i[θ_i − p_i − f_i]`.

Thus the economically relevant edge is `θ_i − p_i − f_i`, rather than simply
`q_i − p_i`.  A 4¢ gate must be checked against the executable price and the
fee for the proposed quantity, including fee rounding.  The current standard
taker schedule is quantity- and price-dependent; the published formula is
`ceil(0.07 C P (1-P))` dollars for an order, so dividing a rounded order fee by
`C` can differ materially for one-contract orders [Kalshi fee schedule](https://kalshi.com/docs/kalshi-fee-schedule.pdf).
The report simulation should therefore calculate the fee at the *order* level,
not assume a smooth per-contract fee.

If positions are closed before settlement, replace `Y_i` with the exit price
and include both executed-side fees and slippage.  Kalshi reports P&L with fees
as subtracting opening and closing fees [Kalshi, *Trading History*](https://help.kalshi.com/en/articles/13823848-trading-history).

## What is reasonable in the proposed structure

- Drawing `p_i` in the permitted interval is a reasonable synthetic
  *stress-test* input, but it is not a distributional model of live selected
  opportunities.  Use the empirical joint distribution of executable quotes,
  fee, model probability, time-to-settlement, and selection gates when enough
  candidate snapshots exist.
- Treating `q_i` as an estimate is appropriate only after calibration.  It is
  not an upper bound on `θ_i`; a model can be overconfident, so `θ_i > q_i` and
  `θ_i < p_i` remain possible.  A bounded interval `[p_i,q_i]` hard-codes
  favorable calibration and makes pessimistic results too benign.
- A Uniform distribution for `θ_i` on `[p_i,q_i]` is useful only as an explicit
  sensitivity scenario.  It asserts that every degree of calibration error in
  that interval is equally likely; it is not implied by the gates.
- Independent `Y_i` is usually optimistic for a weather portfolio.  Contracts
  sharing station, day, forecast source, or model error can settle together.
  Simulate a common-shock/correlated-Bernoulli scenario or historical
  day/block bootstrap, and cap aggregate exposure by correlated cluster.
- The simulation must respect opportunity selection.  Generating `q_i` after
  looking at `p_i` and then conditioning on gates can make the measured edge
  an artifact of the generator.  In an empirical extension, fit/calibrate on
  earlier data and evaluate only subsequently selected opportunities.  This
  theoretical report intentionally uses no strategy data.

## Recommended scenario family

Let `θ_i` denote the data-generating settlement probability, then draw
`Y_i | θ_i ~ Bernoulli(θ_i)`.

| Scenario | Probability used for `θ_i` | Interpretation |
|---|---:|---|
| Pessimistic | `max(0, p_i + f_i − 0.01)` | one-cent negative expected P&L after entry fee; a genuine adverse-calibration stress |
| Breakeven | `p_i + f_i` | zero expected settlement P&L before any exit cost |
| Uniform optimistic bound | Uniform(`p_i + f_i`, `q_i`) | retain the user's favorable interval as a labelled sensitivity only |
| Calibrated base | `g(q_i, features_i)` | out-of-sample reliability map (e.g. bins/isotonic/Beta-binomial), clipped to `[0,1]` |
| Overconfidence stress | `logit^{-1}(logit(q_i) − δ)` | shift calibrated odds downward; vary `δ` |
| Correlated base | calibrated marginal `θ_i` plus day/station common shock | tests drawdowns, not merely expected P&L |

For the Uniform scenario, use `max(p_i + f_i, lower)` as its lower endpoint;
otherwise it can describe a positive *gross* gap but a negative net trade.

## Sizing comparison

With total intended cash `B` spread over `N` contemporaneous opportunities:

- **Equal quantity:** `n_i = n`.  Dollar cost is `n(p_i+f_i)`, so a 90¢
  contract consumes about 20% more capital than a 75¢ contract (before the
  small fee difference).  It equalizes binary payoff units but not cash
  exposure; the higher-priced contract receives more capital.
- **Equal notional:** choose `n_i ≈ (B/N)/(p_i+f_i)` and round conservatively
  to integer contracts.  It equalizes deployed cash and makes cross-price
  comparisons of return on capital meaningful, but the 90¢ contract has fewer
  contracts and less dollar payoff variance per dollar deployed.

Neither is optimal when estimated net edges differ.  A practical production
rule is: allocate a fixed small notional per *independent risk cluster*, split
within the cluster by conservative calibrated net edge, apply a daily/cluster
loss limit, and round down.  If the strategy cannot yet estimate calibration
and dependence from held-out history, one contract per opportunity is a safer
operational pilot because it strictly limits dollar loss, but it should be
viewed as a risk cap—not evidence that equal quantity is economically superior.

## Required reporting metrics

For every scenario and `N=2,…,10`, report the distribution of (1) average
settlement P&L per contract, (2) total P&L, (3) return on cash including fees,
and (4) worst 1% day/day-cluster loss.  Plot equal-quantity and equal-notional
side by side with identical simulated price/probability draws and common
random numbers.  State the exact `p` and `q` generators, fee schedule date,
rounding convention, correlation parameter, random seed, and whether outcomes
or only latent probabilities were simulated.
