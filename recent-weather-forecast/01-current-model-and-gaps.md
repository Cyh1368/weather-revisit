# 01 — The Current Model (`forecast.py`) and Its Gaps

This document derives the model the system runs today, then identifies — precisely — where it is
right and where it breaks. Everything in the other documents is motivated by the two structural
flaws isolated here.

## 1. What the code does

`forecast.py::fit_and_predict(temps)` takes one station's `(epoch_seconds, temp_f)` points for a
single local day and returns the predicted high, a 95% half-width, the peak time, and a plotting
curve/band. It is called **every tick** by `collector.py` per station, keyed on the current local
day so it resets cleanly at local midnight.

### 1.1 The model

A truncated Fourier series in time-of-day, **linear in its coefficients**:

```
T(t) ≈ a₀ + a₁·cos(ω₁t) + b₁·sin(ω₁t)            # 24 h fundamental   (p = 3)
            [ + a₂·cos(ω₂t) + b₂·sin(ω₂t) ]      # 12 h harmonic      (p = 5, optional)
```

with `t` = seconds since the day's first observation, `ω₁ = 2π/86400`, `ω₂ = 2π/43200`
(`forecast.py:14–15`). The 12 h term (`use2`) is added only when `n ≥ 12` and the span `≥ 6 h`
(`forecast.py:68`); otherwise the fundamental alone. Minimum 6 points to fit at all
(`forecast.py:62`).

### 1.2 Estimation — ordinary least squares via the normal equations

The code builds `XᵀX` and `Xᵀy` directly (`forecast.py:80–88`) and solves with a hand-rolled
Gauss–Jordan elimination that returns both `β` and `(XᵀX)⁻¹` (`_solve`, `forecast.py:21–39`):

```
β = (XᵀX)⁻¹ Xᵀy
```

The inverse is retained because it is needed for the interval. Residual variance
(`forecast.py:92–95`):

```
σ² = SSE / (n − p),   SSE = Σ (yᵢ − ŷᵢ)²
```

### 1.3 Prediction interval

For a future time `t`, with basis row `x(t)`, the code computes (`forecast.py:97–102`):

```
ŷ(t) = x(t)·β
se(t) = σ · √( 1 + x(t)ᵀ (XᵀX)⁻¹ x(t) )
band  = ŷ(t) ± 1.96 · se(t)
```

This is the **textbook prediction interval for a new observation from a linear model**. The `1 +`
term is the irreducible scatter of a single reading; the leverage term `x(t)ᵀ(XᵀX)⁻¹x(t)` grows as
`t` leaves the observed window, so the band fans out with extrapolation distance.

### 1.4 Reading off the daily high

It scans the fitted curve over the whole day-so-far + a 5 h horizon (`forecast.py:115–122`), takes
the max as the predicted high and the time there as the peak, evaluates the half-width at that peak,
and — importantly — **never reports a high below the observed max** (`obs_max`, `forecast.py:124–132`):
data trumps the model. The reported `high_ci95 = 1.96 · se(peak)`.

## 2. What it gets right

- **The basis is the correct physics.** Surface air temperature is dominated by the 24 h cycle; one
  or two harmonics capture ≥98% of intraday variance (see [`02`](02-diurnal-shape-models.md)). A
  sinusoid sum rises, rolls over, and comes back down — the right shape, with the turning point
  placed by data rather than hard-coded.
- **Linear-in-coefficients → exact OLS.** No iterative optimizer, no learning rate, no local
  minima. Tiny 3×3 / 5×5 systems, pure Python, memory-light — appropriate for the box.
- **The leverage term is directionally correct.** The band *does* widen with horizon, and the model
  is honest that early-day fits are weakly constrained.
- **The `max(model, observed)` floor** is a sound, simple guard that encodes a real constraint (the
  realized running max is a hard lower bound on the final high — formalized in [`05`](05-uncertainty-and-order-statistics.md)).

## 3. The two structural gaps

### Gap A — the *mean* is mis-estimated on partial-day data

Over a full 24 h of equally spaced data, the sin/cos columns are orthogonal and OLS recovers the
Fourier coefficients cleanly. Over a **morning-only arc** (say 00:00–11:00), that orthogonality is
gone: `XᵀX` is non-diagonal and ill-conditioned, the harmonics "leak" into one another, and the fit
becomes *extrapolation, not interpolation*. Consequences:

- **Amplitude bias** — typically the unobserved afternoon peak is underestimated.
- **Phase bias** — the predicted peak *time* is mistimed; with only a rising limb, the free-phase
  fit can place the afternoon peak almost anywhere, and it moves erratically tick-to-tick.
- **Collinearity inflates `Var(β)`** — the very quantity the interval depends on, so the band can be
  simultaneously mis-centered and the wrong width.

The model also has **no exogenous information**: it extrapolates the shape so far, knowing nothing
about cloud cover, fronts, or any NWP guidance — yet cloud cover is the dominant control on the
diurnal amplitude (DTR) over ~83% of land (Zhong et al. 2023). And it is **symmetric** apart from
the 12 h term: real days warm faster than they cool, so a near-symmetric fit places the peak too
early.

→ Addressed in [`02`](02-diurnal-shape-models.md) (solar-phase anchoring, asymmetric shapes) and
[`04`](04-data-fusion-nwp.md) (shrink/anchor toward an NWP or climatological prior).

### Gap B — the *interval* is the wrong distribution

The interval in §1.3 assumes the residuals `eᵢ` are **iid Gaussian**. Intraday temperature
residuals are nothing of the sort — a warm anomaly persists for hours, i.e. they are **strongly
positively autocorrelated**. Two failures result:

1. **Mis-centering at short horizons.** The conditional forecast of the next residual is not 0; it
   is `≈ φ·eₜ` (the current anomaly decays, it doesn't vanish). The model throws away this
   forecastable information.
2. **Wrong-shaped band.** With autocorrelation the correct band starts *narrow* right after the last
   reading (you know `eₜ`) and fans out to the climatological spread; the leverage term alone does
   not reproduce this, and under positive autocorrelation OLS underestimates the coefficient
   variance, so nominal-95% intervals **under-cover** in practice.

On top of the residual issue, the quantity of interest — the **daily maximum** — is an **order
statistic (a running max), not a single Gaussian draw**. A symmetric `ŷ ± 1.96·se` band around the
peak is therefore mis-shaped: the max distribution is skewed and bounded, censored from below by the
already-realized running max, and its uncertainty must **collapse to zero** the moment the running
max locks the outcome. The current code captures none of this (its only nod is the `max(model,
observed)` floor on the point estimate).

→ Addressed in [`03`](03-statistical-statespace-ml.md) (AR(1)/state-space prediction variance, exact
math) and [`05`](05-uncertainty-and-order-statistics.md) (order statistics, `P(max ≥ c)`,
calibration, uncertainty collapse).

## 4. Summary table

| Aspect | Today | Problem | Where fixed |
|---|---|---|---|
| Basis | 24 h + 12 h Fourier | none — correct physics | keep |
| Phase/amplitude | free OLS on partial day | ill-conditioned, biased peak time/value | [`02`](02-diurnal-shape-models.md), [`04`](04-data-fusion-nwp.md) |
| Exogenous info | none | ignores cloud/NWP, the main amplitude driver | [`04`](04-data-fusion-nwp.md), [`06`](06-data-sources.md) |
| Asymmetry | 12 h term only | symmetric fit places peak too early | [`02`](02-diurnal-shape-models.md) |
| Residual model | iid Gaussian | residuals strongly autocorrelated → band mis-shaped & under-covers | [`03`](03-statistical-statespace-ml.md) |
| Target distribution | symmetric Gaussian band | high is a running-max order statistic; skewed, bounded, collapses | [`05`](05-uncertainty-and-order-statistics.md) |
| Output | high ± 95% | trading needs `P(high ∈ bin)`, calibrated | [`05`](05-uncertainty-and-order-statistics.md), [`07`](07-recommended-architecture.md) |
