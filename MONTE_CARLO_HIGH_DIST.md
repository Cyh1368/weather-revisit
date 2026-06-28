# How the daily-high Monte-Carlo works

*Companion to [QUANTIZATION_FINDINGS.md](QUANTIZATION_FINDINGS.md). Explains
`forecast.fit_and_predict`'s `high_dist` — the 2500-path simulation that turns the
fitted diurnal curve into a probability over each whole-°F daily high — and
answers precisely how the uncertainty of **each data point** is (and isn't)
propagated.*

## 1. Why a simulation at all

Kalshi settles on the **binned integer maximum** of the day's temperature. That is
an *order statistic* (a max), not a Gaussian draw, and it's rounded to a whole °F
and grouped into 2°F bins. You cannot get its distribution by plugging a ±σ into a
bell curve: the max of a noisy curve is biased upward, the rounding is non-linear,
and once the real peak has passed the remaining uncertainty collapses to almost
nothing. So we simulate the rest of the day many times and **count** how often each
integer °F ends up being the day's high.

`high_dist` is that tally: `{96: 0.33, 97: 0.56, 98: 0.11}` means "across 2500
simulated finishes of the day, 33 % ended at a high of 96 °F," etc.

## 2. What the fit hands the simulation

Before any simulation runs, the harmonic OLS fit (to the **band midpoints** of the
observations — see §5) produces:

| Symbol | Meaning | Role in the sim |
|---|---|---|
| `β` | fitted curve coefficients (amplitude(s) of the pinned harmonics) | the mean curve |
| `(XᵀX)⁻¹` | coefficient covariance shape | how much the *whole curve* can shift |
| `σ` | residual std, **floored at the quantization std 0.52 °F** | scales every random term |
| `e_last` | the last residual (current anomaly vs the curve) | start of the AR(1) walk |
| `ρ₁` → `τ` | lag-1 residual autocorrelation → correlation time | how fast noise de-correlates |
| `obs_max` | running max of the observed midpoints | seed for the peak (§4) |

## 3. The 2500 runs, step by step

Each of the `N_SIMS = 2500` independent paths simulates from the last reading
`t_last` to local midnight in `SIM_STEP_SEC = 900 s` (15-min) steps:

```
for each of 2500 paths:
    # (a) draw a whole-curve realization — coefficient uncertainty
    z      ~ N(0, I_p)                         # p = 2 or 3 coefficients
    β*     = β + σ · L · z                      # L = chol((XᵀX)⁻¹);  β* ~ N(β, σ²(XᵀX)⁻¹)

    # (b) seed the running peak with the observed max's quantization band
    pk     = obs_max + Uniform(−0.9, +0.9)      # the ±0.9 °F whole-°C band

    # (c) walk the rest of the day with AR(1) residual noise
    e = e_last
    for each 15-min step to local midnight:
        m  = β* · basis(t)                       # this path's mean curve at t
        e  = ρ·e + N(0, σ√(1−ρ²))                # correlated residual innovation
        v  = m + e                               # simulated temperature
        pk = max(pk, v)                          # running max

    # (d) settle this path
    counts[ round(pk) ] += 1

high_dist = counts / 2500
```

Three independent sources of randomness drive each path, by design:

1. **Coefficient draw `β*` (step a)** — the dominant uncertainty early in the day.
   It shifts the *entire afternoon coherently*: a path that draws a higher
   amplitude is warmer at every future step, so the peak moves as a block. This is
   why the band fans correctly rather than wiggling independently minute-to-minute.
2. **AR(1) residual walk (step c)** — short-term noise around the curve that
   de-correlates over `τ`. `ρ = exp(−dt/τ)` carries the current anomaly forward and
   relaxes it; the innovation std `σ√(1−ρ²)` keeps the marginal spread at `σ`.
3. **Peak quantization seed (step b)** — the observed running max is a whole-°C
   reading, so its true value is uniform over ±0.9 °F; each path draws it fresh.

The `pk = max(...)` lock is what makes this an order statistic: as the real peak is
approached, `obs_max` already dominates the future curve, the future `v`'s rarely
beat it, and the 2500 outcomes collapse onto one or two adjacent °F — the
distribution sharpens automatically as the day resolves.

## 4. How each data point's uncertainty is taken into account

This is the crux question, and the honest answer has **two channels plus one
deliberate omission**.

**Channel A — aggregate, through `σ` (covers all ~200 points).**
Every observation is a whole-°C band of width 1 °C = 1.8 °F. Those bands are not
ignored: each point's residual `yᵢ − fitted` already contains its quantization
error, so `σ` (the residual std) *is* the empirical sum of fit error **and**
quantization. And `σ` is the master scale of the simulation — it multiplies both
the coefficient draw (step a) **and** the residual innovations (step c). So all 200
points' ±0.9 °F bands collectively widen `high_dist` through `σ`. To stop a
deceptively smooth day from claiming impossible precision, `σ` is **floored at the
quantization std** `1.8/√12 ≈ 0.52 °F`, so the simulation can never be tighter than
the feed's own resolution.

**Channel B — explicit, for the one point that usually *is* the answer.**
Once the peak has passed, the daily high is essentially the observed running max,
`obs_max`. That single number is a quantized reading, so its true value is uniform
over ±0.9 °F — and we draw that band **independently on every path** (step b).
That's what spreads Vegas's high across 96/97/98 instead of collapsing onto the
rounded 96.8 → 97.

**Deliberate omission — we do *not* redraw each of the 200 points and re-fit.**
A "fully propagate every point" scheme would, on each path, draw a true value
inside every observation's band and re-run the 200-point OLS. We don't, for four
reasons:

1. **The midpoint is already the right central input.** The error is *symmetric*
   uniform, so the expected true value of each point equals its midpoint. Redrawing
   would jitter the curve around the same center — the mean fit wouldn't move.
2. **Its variance is already carried** by the coefficient term `σ²(XᵀX)⁻¹` in
   step (a): that is exactly "how much can the curve shift given noisy points,"
   and `σ` already includes the quantization.
3. **Independence would be wrong.** Consecutive 5-min points sit on the same
   half-degree plateau and round the *same* way (Vegas held 36.0 °C for ~55 min),
   so their quantization errors are strongly correlated, not independent. Drawing
   200 independent per-point bands would *overstate* the noise and wrongly let it
   average away across the plateau.
4. **Cost.** 2500 × a 200-point refit, per station, per tick, on a 2 GB box.

So the precise statement: **each historical point's uncertainty enters in
aggregate through `σ` (which scales the whole simulation and is floored at the
quantization std); the peak point's uncertainty — the one that drives the settled
high — enters explicitly as a per-path uniform ±0.9 °F draw.** No point is treated
as exact; none is redrawn-and-refit individually, on purpose.

## 5. Why the central fit still uses midpoints

With symmetric ±0.5 °C error, the band **midpoint is the minimum-variance unbiased
input** to the regression — shifting points to a band edge (e.g. the upper bound)
would bias the curve. So the quantization changes the *spread* of `high_dist`, not
the center of the fitted curve or the point estimate `predicted_high` (which stays
the midpoint, never the upper bound).

## 6. Worked example — Las Vegas, 2026-06-27

* Observed running max (midpoints): `obs_max = 96.8 °F` (a lone 36.0 °C sample;
  the plateau around it was 35 °C = 95 °F).
* Peak already passed, so each path seeds `pk = 96.8 + U(−0.9, +0.9) ∈ [95.9, 97.7)`
  and the future curve almost never exceeds it.
* Rounding those seeds: `high_dist ≈ {96: 0.33, 97: 0.56, 98: 0.11}`.
* Aggregated into Kalshi's 2°F bins: **95–96 ≈ 33 %, 97–98 ≈ 67 %** — versus the
  old behaviour of **0 % / 100 %** on the single rounded value.
* Ground truth (manual anchor): the `1xxxx` 6-hour-max = 35.6 °C = **96 °F**, i.e.
  the 95–96 bin. The simulation no longer screams a false 97–98 "buy"; it puts real
  mass on the bin that actually settled, and the trader confirms with the 6h-max.

## 6b. Mixing in the precise hourly points

The simulation is fit to **two** series, not just the 5-minute MADIS cloud:

* MADIS 5-min — whole °C, half-width **±0.9 °F** (~200 points).
* Hourly METAR — the aviationweather `temp` field is the native **0.1 °C** T-group
  (verified: it equals the `T########` remark exactly), half-width **±0.09 °F**
  (~15–20 points). We stopped rounding it to whole °F so the precision survives.

Each point enters `fit_and_predict` tagged with its half-width. Two effects:

1. **Curve** — the precise points anchor the harmonic fit. The OLS fit still weights
   points *equally*, and that is deliberate: the residual is dominated by genuine
   sub-harmonic weather noise (σ ≈ 1.3 °F), not measurement error, so the optimal
   (inverse-variance) weights differ by only ~15 % between a MADIS and a precise
   point. Equal weighting is within a rounding error of optimal and far simpler; the
   precise points earn their keep by being *correct values* in the cloud.
2. **Peak** — the running-max seed uses the **measurement band of the
   max-achieving point**. If a precise 0.1 °C reading is the day's high, the seed
   collapses from ±0.9 °F to ±0.09 °F and `high_dist` sharpens onto it.

**Honest limitation.** This helps only when a precise reading sits *at or above* the
running max. It does **not** override a MADIS sample that quantized *upward* past the
hourly obs — e.g. Vegas's lone 36.0 °C (96.8 °F) spike still tops the precise :52
reading of 35.0 °C (95.0 °F), so the high stays spread across 96–98. Resolving that
(the true 35.6 °C) is exactly the job of the manually-applied 6-hour-max, not the
hourly points. So including the hourly points tightens the *typical* day and pins
peaks that land on the hour; it is not a substitute for the 6h-max anchor.

## 7. Limits

* The peak seed draws **one** band for the peak, treating the peak cluster as a
  single correlated value (justified by §4.3). If a future need arises for the
  order-statistic boost of several *independent* near-peak excursions, that would
  be the place to extend it.
* `high_dist` models quantization + fit/residual uncertainty. It does **not** model
  the missed-between-samples peak or the 5-min-average-vs-sample subtlety, so the
  true high distribution is slightly wider/asymmetric.
* All of it is superseded the moment the 6-hour-max covers the passed peak — that
  value is exact to 0.1 °C, and we apply it as ground truth.
</content>
