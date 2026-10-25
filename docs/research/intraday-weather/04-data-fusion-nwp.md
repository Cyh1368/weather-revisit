# 04 — Data Fusion: Anchoring the Station to NWP & Neighbors

The current model is observation-only. This document covers how to bring in **supplementary
sources** — numerical weather model forecasts and nearby stations — to predict the *main* settlement
station's near-future temperature and daily high. The core idea (§4) is to **anchor the intraday
harmonic extrapolation to a debiased NWP prior whose weight automatically decays as the day fills
in**. Notation: Φ, φ = standard normal CDF/PDF.

## 1. Model Output Statistics (MOS)

**Idea (Glahn & Lowry 1972, *J. Appl. Meteorol.* 11:1203):** regress the *observed* station
predictand on *NWP-forecast* predictors at the same lead. Because predictors are the actual model
forecasts, the regression absorbs the model's systematic bias and simultaneously **downscales**
grid → station.

```
ŷ = b₀ + Σ b_i x_i,    y = ŷ + ε,   ε ~ N(0, σ_e²)
```
Predictors `x_i`: model 2-m T, 850/925/1000-hPa T, thickness, BL winds, RH, model Tmax, + geoclimatic
terms (elevation/normals, day-of-year harmonics). **Forward stepwise screening**; coefficients
**stratified by lead and season**. Uncertainty: residual SE `s_e` → interval
`ŷ ± z·s_e·√(1 + x₀ᵀ(XᵀX)⁻¹x₀)` and exceedance `P(Tmax > T*) = 1 − Φ((T* − ŷ)/s_e)`.

- **Perfect Prog vs MOS:** PP fits on *observed* predictors (no retraining on model change, but
  cannot correct model bias); MOS is more accurate and self-calibrating but **must be re-derived
  after every model upgrade** (its key fragility → motivates frozen-model reforecast archives).
- **NBM** (National Blend of Models) is the modern operational realization: multi-model decaying-
  average MAE weighting + bias removal + quantile mapping to the URMA analysis-of-record, outputting
  deterministic Tmax/Tmin **and probabilistic percentiles**. Pulling the nearest NBM gridpoint /
  station-text percentiles is a strong, near-zero-effort calibrated baseline (see [`06`](06-data-sources.md)).

**Low-memory:** fit offline, store `b_i, s_e` per (station, season, cycle, lead) — kilobytes;
inference is an O(k) dot product on the single nearest grid cell. Never load whole-CONUS grids.

## 2. Kalman-filter adaptive bias correction of NWP

**Idea (Homleid 1995, *Wea. Forecasting* 10:689; Delle Monache et al. 2011, *MWR* 139:3554):** the
forecast−obs bias is a slowly time-varying state, estimated recursively and subtracted from each new
forecast. Run one filter **per diurnal valid-hour slot** (Homleid used 8).

Scalar bias state (Δt = 24 h; `y_t = forecast − obs`):
```
x_t = x_{t−Δt} + η_t,   η_t ~ N(0, σ_η²)          (state: the bias)
y_t = x_t + ε_t,        ε_t ~ N(0, σ_ε²)          (observation)
K_t = (p_{t−Δt}+σ_η²)/(p_{t−Δt}+σ_η²+σ_ε²)
x̂_{t+Δt|t} = x̂_{t|t−Δt} + K_t (y_t − x̂_{t|t−Δt})
p_t = (p_{t−Δt}+σ_η²)(1 − K_t)
```
**One tuning knob — the ratio σ_η²/σ_ε²:** high → fast/jumpy correction, low → smooth/sluggish.
For single-station temperature use **~0.01–0.06** (Homleid 0.06, Roeger et al. 2003 0.01). Corrected
forecast `f̂^corr = f^raw − x̂`; predictive variance `(p_t+σ_η²)+σ_ε²`. Removes **systematic** error
only (random component untouched) and lags one cycle behind sudden regime shifts (the ANKF
analog-Kalman hybrid fixes this). **Memory:** carry `(x̂, p)` per valid-hour — ~8–24 scalar pairs per
station, O(1) per update. Ideal for continuously de-biasing a live HRRR/NBM curve as each obs lands.

## 3. Analog Ensemble (AnEn)

**Idea (Delle Monache et al. 2013, *MWR* 141:3498):** at a fixed station and lead, find past dates
whose NWP forecast most resembles today's; the **verifying observations** of those analogs form the
empirical predictive PDF. One deterministic run → bias-corrected, flow-dependent uncertainty.

Analog distance (lower = better):
```
              N_v   w_i  [  +t̃                          ]^½
‖F_t,A_t'‖ =   Σ   ────  [  Σ  (F_{i,t+j} − A_{i,t'+j})² ]
              i=1  σ_fi  [ j=−t̃                         ]
```
`N_v` predictors, `w_i` weights (=1 base), `σ_fi` = std of that predictor's past forecasts
(standardizes units), `t̃` = half-window (short-trajectory match → flow dependence). Keep the `N`
lowest-distance analogs; their obs are the ensemble → point forecast = mean/median, uncertainty =
spread/empirical quantiles, `P(Tmax > T*)` = fraction exceeding. Highly reliable (near-flat rank
histogram), cheaper at runtime than EMOS. Needs a paired (forecast, obs) archive ≥6 months (1 yr+
better), frozen model. **Memory:** store per-station predictor+obs series (tiny); distance touches
only `(2t̃+1)` steps; stream stations one at a time.

## 4. Bayesian / Kalman fusion of NWP prior with intraday obs — **the core design**

**Inverse-variance (precision-weighted) combination** of two unbiased estimates `x₁(σ₁²)`, `x₂(σ₂²)`
— identical to a Gaussian conjugate Bayesian update and the 1-D Kalman update:
```
x̂ = (x₁/σ₁² + x₂/σ₂²)/(1/σ₁² + 1/σ₂²),   1/Var(x̂) = 1/σ₁² + 1/σ₂²
```

**Application (the anchor mechanism):**
- **Prior** μ₀ = NWP (MOS/bias-corrected) daily-high forecast; σ₀² = its verified forecast-error
  variance at this lead/station. Fixed at day start.
- **Likelihood** x₂ = `T̂max` from the harmonic fit to obs up to `t_now`; variance
  `σ_y²(t_now) = σ_obs²/n(t_now) + σ_extrap²(t_now)`, where the extrapolation term → 0 as `t_now`
  passes the peak.
- **NWP weight decays through the day:**
  ```
  w_NWP(t_now) = σ_y²(t_now) / (σ₀² + σ_y²(t_now))  → 0  as obs accrue
  ```
  Morning: `σ_y² ≫ σ₀²` → `w_NWP ≈ 1` (the model anchors the estimate). Afternoon: peak observed,
  `σ_y² → 0` → posterior ≈ observed high. Automatic crossover at `σ_y² = σ₀²` (weight ½), **no ad-hoc
  tuning**. This is precisely what the current model lacks early in the day, when its free OLS fit is
  least reliable.

Posterior `N(μ_post, σ_post²)` with `σ_post² = 1/(1/σ₀² + 1/σ_y²)`, and
`P(Tmax > c) = Φ((μ_post − c)/σ_post)`.

> **Caveat:** inverse-variance weighting assumes **unbiased** inputs — debias the NWP Tmax first
> (MOS §1 or Kalman §2), else `posterior bias = w_NWP · bias`.

**Memory:** carry only `(m, P)` per station, updated sequentially as obs arrive
(`K = P/(P+R_t)`, `m ← m + K(y_t − m)`, `P ← (1−K)P`); the harmonic fit's normal-equation
accumulators are themselves fixed-size → O(1) memory per station. Refs: Bromiley TINA 2003-003
(product of Gaussians); Murphy, *Conjugate Bayesian analysis of the Gaussian*; Särkkä, *Bayesian
Filtering and Smoothing*; Wikle & Berliner 2007, *Physica D* 230:1.

## 5. Nearby / correlated stations

- **Multiple regression** `y_target = b₀ + Σ b_k x_neighbor_k + e`, residual variance
  `σ_y²(1 − R²)`; a single neighbor at ρ → `σ_y²(1 − ρ²)` (ρ=0.95 cuts residual variance to ~10%).
- **Kriging / GP** `m(s₀) = μ + k(s₀)ᵀ(K+σ_n²I)⁻¹(y−μ)`, `v(s₀) = k(s₀,s₀) − k(s₀)ᵀ(K+σ_n²I)⁻¹k(s₀)`
  — simple kriging = GP posterior mean; the nugget `σ_n²I` is measurement error; `C⁻¹` automatically
  down-weights redundant clustered neighbors.
- **Upwind lead-lag (Taylor's frozen-field hypothesis):** `y_target(t) = a₀ + a₁·x_upwind(t−τ) + e`
  with `τ ≈ d∥/U` (along-wind distance / wind speed), τ from peak cross-correlation. **An upwind
  station that already recorded its peak earlier today is the single most useful daily-high signal.**
  Valid in steady moderate-to-strong wind; fails in calm/shear/convection.
- **Network variance reduction:** `Var(mean) = (σ²/N)[1 + (N−1)r̄]`, effective independent count
  `N_eff = N/[1+(N−1)r̄] → 1/r̄`. Only stations beyond the decorrelation length add fresh information.

**Memory:** precompute `b̂` or kriging weights offline (on anomalies); inference is an O(K) linear
combination of the latest neighbor obs (+ a lag buffer for the upwind term). Refs: Cressie 1993;
Rasmussen & Williams 2006; Bretherton et al. 1999, *J. Climate* 12:1990 (effective DOF).

## 6. Ensemble NWP calibration — EMOS/NGR and BMA

When using raw ensemble members (GEFS, ECMWF ENS, Open-Meteo ensemble) the spread is usually
underdispersed and must be calibrated.

**EMOS / NGR (Gneiting et al. 2005, *MWR* 133:1098)** — single Gaussian predictive distribution:
```
y | X ~ N( a + Σ b_i X_i ,  c + d·S² ),   c,d ≥ 0,   S² = ensemble variance
```
Mean = bias-corrected ensemble mean; **variance affine in ensemble spread** (repairs
underdispersion). Fit by **minimum CRPS** using the closed form (see
[`05 §4`](05-uncertainty-and-order-statistics.md)) — analytic gradient, cheap box-constrained
optimization. Quantiles `q_τ = μ + σΦ⁻¹(τ)`. **The default** for single-station near-Gaussian
temperature (fewest parameters).

**BMA (Raftery et al. 2005, *MWR* 133:1155)** — mixture PDF
`p(y) = Σ_k w_k N(y; f̃_k, σ_k²)`, members bias-corrected, fit by EM. Use when members are distinct
sources whose weights you want, or the PDF is multimodal.

Both need a rolling window of (members, obs) per lead (~25–40 days). **Memory:** EMOS ~4 scalars
refit on a small window; maintain a fixed-length deque of recent days → bounded memory regardless of
archive size.

## 7. Recommended layered architecture (preview of [`07`](07-recommended-architecture.md))

1. **Debias the NWP** Tmax per station/lead — running Kalman (§2, ratio ~0.02–0.06) or precomputed
   MOS (§1). Cheapest drop-in: **consume NBM/LAMP station-text percentiles directly** (no GRIB).
2. **Anchor + observe (§4 — the core):** debiased NWP Tmax = Gaussian prior `N(μ₀,σ₀²)`; harmonic
   extrapolation of the partial-day curve = second estimate `N(T̂max, σ_y²(t_now))`; combine by
   inverse-variance weighting whose NWP weight decays automatically through the day.
3. **Augment with neighbors (§5):** add a regression/upwind-lagged estimate as a third
   precision-weighted source — extra variance reduction before the local peak.
4. **Calibrate the spread:** tune σ₀² and σ_y²(t) (and ensemble paths via EMOS §6) on out-of-sample
   verification; validate with PIT/coverage ([`05`](05-uncertainty-and-order-statistics.md)).
5. **Optional probabilistic upgrade:** replace the Gaussian prior with an **AnEn** (§3) or **EMOS**
   (§6) predictive PDF once a frozen-model archive exists.

Every stage carries only small scalar state — no full daily CSV reads — fitting the 2 GB box.

> Flagged caveats from the research: an "NBM v5.0 / 2026" version string could not be uniformly
> confirmed across primary NWS sources (treated as live in [`06`](06-data-sources.md), verify before
> hard-coding); Homleid 1995 equations were read via Delle Monache restatements; inverse-variance
> fusion requires debiased inputs to remain unbiased.
