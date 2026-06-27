# 03 — Statistical, State-Space & ML Models (and the Interval Fix)

This document covers the *estimators and uncertainty machinery* — how to get a forecast **and** a
calibrated, horizon-widening variance. It fixes **Gap B** ([`01`](01-current-model-and-gaps.md)): the
mis-specified iid interval. §5 is the single most important section — it is the exact replacement
math for the current band.

> Bottom line: the current model's mean is a fine diurnal mean; its **iid prediction interval is
> provably mis-shaped** because intraday residuals are autocorrelated. The minimal fix is the AR(1)
> interval of §5; the proper endpoint is the Kalman structural model of §1, which gives the adaptive
> diurnal cycle, the persistence correction, and the horizon-widening variance for free.

## 1. State-space models / Kalman filtering (recommended core)

### 1.1 Dynamic Linear Model

```
y_t = F_t θ_t + v_t,      v_t ~ N(0, V_t)     (observation)
θ_t = G_t θ_{t−1} + w_t,  w_t ~ N(0, W_t)     (state evolution)
```

### 1.2 The Kalman recursion — emits forecast mean AND variance

Predict from posterior `(m_{t−1}, C_{t−1})`:
```
a_t = G_t m_{t−1},                 R_t = G_t C_{t−1} G_tᵀ + W_t
```
One-step forecast distribution:
```
f_t = F_t a_t,                     Q_t = F_t R_t F_tᵀ + V_t
```
Update with innovation `e_t = y_t − f_t`:
```
K_t = R_t F_tᵀ Q_t⁻¹,   m_t = a_t + K_t e_t,   C_t = (I − K_t F_t) R_t
```
`f_t` is the point forecast, `Q_t` a **calibrated predictive variance** (state uncertainty through
`F` plus observation noise). Use the **Joseph form** `C_t = (I−K_tF_t)R_t(I−K_tF_t)ᵀ + K_tV_tK_tᵀ`
to keep `C_t` positive-definite in a long-running loop.

### 1.3 The temperature state — Basic Structural Model (Harvey)

`y_t = μ_t + γ_t + ε_t` with:
- **Local linear trend** (level + slope) — the slope `β_t` lets the nowcast extrapolate the current
  warming/cooling rate, exactly what minutes-ahead forecasting needs:
  ```
  μ_t = μ_{t−1} + β_{t−1} + η_t,   β_t = β_{t−1} + ζ_t,   G = [[1,1],[0,1]]
  ```
- **Trigonometric diurnal seasonal** (`s = 24 h`), each harmonic `j` two states rotating by
  `λ_j = 2πj/s`:
  ```
  γ_{j,t+1}  =  γ_{j,t} cos λ_j + γ*_{j,t} sin λ_j + ω_{j,t}
  γ*_{j,t+1} = −γ_{j,t} sin λ_j + γ*_{j,t} cos λ_j + ω*_{j,t}
  ```
  The trigonometric form needs only **2–3 harmonics** (vs 23 dummy states), so a local-linear-trend +
  2–3 diurnal harmonics has state dimension **d ≈ 6–8**.

### 1.4 Multi-step forecast & widening intervals

```
f_t(k) = F Gᵏ m_t
Q_t(k) = F [ Gᵏ C_t (Gᵏ)ᵀ + Σ_{i=0}^{k−1} Gⁱ W (Gⁱ)ᵀ ] Fᵀ + V
```
The accumulation term makes `Q_t(k)` **strictly increasing in k** — the band widens correctly with
horizon, the property the current flat-ish band lacks. Every new observation corrects *all*
components (including the seasonal state) via `K_t e_t`; no batch re-fit, no storing past days.

### 1.5 Tuning (cheap)

- **MLE** of the 3–4 variances via the prediction-error decomposition
  `log L = −½ Σ_t [log(2π Q_t) + e_t²/Q_t]`, done offline once and hard-coded.
- **West & Harrison discount factors** to avoid specifying `W` at all: `R_t = G C_{t−1} Gᵀ / δ`,
  `δ ∈ (0,1]`. High `δ ≈ 0.99` on the slowly-drifting diurnal block, lower `δ` on the fast-adapting
  trend. One scalar per component — very robust for an embedded system.

### 1.6 Cost — the best fit for the 2 GB box

Per step `O(d³)` with `d ≈ 8`; the observation is scalar so the gain is a vector·scalar — **no matrix
inversion**. Memory `O(d²)` ≈ a few KB, **independent of series length**; consumes observations one at
a time and **never loads the daily CSV** — directly respects the `lightsail-2gb-csv-readers`
constraint. Plain nested lists, no numpy. Handles gaps naturally (skip the update, keep predicting;
the rotation advances the diurnal phase deterministically). **Bonus:** for 1-D inputs this is also the
exact `O(n)` realization of a Gaussian process (§2.5).

**Refs:** Harvey, *Forecasting, Structural Time Series Models and the Kalman Filter*; West & Harrison,
*Bayesian Forecasting and Dynamic Models*; Durbin & Koopman, *Time Series Analysis by State Space
Methods*; statsmodels statespace docs.

## 2. Gaussian process regression (best UQ; use the SDE form for runtime)

### 2.1 Posterior gives mean and band for free

```
f̄_* = K(X_*,X)[K + σ_n²I]⁻¹ y
cov(f_*) = K(X_*,X_*) − K(X_*,X)[K + σ_n²I]⁻¹ K(X,X_*)
```
95% band `= f̄_* ± 1.96·√diag(cov)`. **The variance depends only on the inputs, not on y** — it grows
automatically as you extrapolate past the last observation (Rasmussen & Williams, *GPML*, Ch. 2).

### 2.2 Kernel design for temperature

- **Smooth residual trend:** Matérn-3/2 `(1 + √3 d/ℓ)e^{−√3 d/ℓ}` or Matérn-5/2 (rougher, more
  realistic than RBF).
- **Diurnal cycle:** ExpSineSquared `σ² exp(−2 sin²(π|x−x'|/p)/ℓ²)`, `p = 24 h`.
- **Locally periodic** (lets the daily shape drift): Periodic × RBF — the scikit-learn *Mauna Loa*
  template with the period swapped 1 yr → 24 h.
- **Noise:** WhiteKernel `σ_n²I`.

### 2.3 Spectral mixture kernel (auto-discovers periodicity)

`k_SM(τ) = Σ_q w_q exp(−2π²τ²v_q) cos(2πτμ_q)` — a sum of Gaussians in the spectral domain; dense in
stationary covariances, captures diurnal + frontal cycles without hand-design (Wilson & Adams, ICML
2013).

### 2.4 Hyperparameters via marginal likelihood

`log p(y|X) = −½ yᵀK_y⁻¹y − ½ log|K_y| − (n/2)log 2π`, `K_y = K + σ_n²I`. The `−½ log|K_y|` term is an
automatic Occam penalty (reduces overfitting).

### 2.5 Cost and the low-memory route

Exact GP is `O(n³)` train / `O(n²)` memory — viable only on a small recent window (`n ≈ 200–500`) on
this box. **Best option: state-space GP** (Hartikainen & Särkkä 2010) — a temporal GP with
Matérn (exact) or periodic/RBF (approx) kernels is equivalent to a linear SDE solved by a **Kalman
filter + RTS smoother in O(n) time/memory**. This *is* §1's machinery and is the recommended way to
get GP-quality calibrated bands within the constraints. Fit hyperparameters offline, freeze, run the
filter live.

## 3. Classical time series

- **SARIMA** at seasonal period `m = 24` (hourly) or `288` (5-min) — **avoid**: implementations "run
  out of memory whenever the seasonal period is more than about 200" (Hyndman), and seasonal
  differencing at large `m` imposes no smoothness.
- **Holt-Winters / ETS** (additive seasonal) — trivially cheap, gives intervals via the innovations
  state-space form. Memory `O(m)` ring buffer (24 or 288 floats), `O(1)` update, pure Python. The
  cheapest viable upgrade if not going full Kalman.
- **Dynamic harmonic regression (DHR)** — *the current model plus an ARMA error term*:
  `y_t = a + Σ_k[α_k sin(2πkt/m) + β_k cos(2πkt/m)] + n_t`, `n_t ~ ARMA`. Fourier terms carry the
  whole seasonal shape in `2K` parameters independent of `m`. **The ARMA error is the point:** the
  harmonic terms model only the smooth periodic mean; `n_t` is serially correlated, and leaving it
  unmodeled gives intervals that are too narrow — the exact failure of the current iid fit. ARIMA
  forecast variance `Var(e_{t+h}) = σ² Σ_{j=0}^{h−1} ψ_j²` grows with `h`. (Hyndman & Athanasopoulos,
  *FPP3* §10.5.)

## 4. Machine learning — likely overkill here; if used, use it for intervals

- **Gradient boosting / RF / NN (LSTM/TCN/Transformer/TFT)** on lag + Fourier-time features.
  Point-only unless trained with **pinball loss** `L_τ(y,q) = max(τ(y−q),(τ−1)(y−q))` for quantile
  bands; intervals also via Gaussian-NLL heads, MC dropout, or deep ensembles.
- **When ML loses:** *DLinear* (Zeng et al., AAAI 2023) shows one-layer linear models beat
  Transformer LTSF "in all cases, often by a large margin"; **persistence + diurnal climatology is a
  very strong short-horizon baseline** (WeatherBench) — exactly this regime. High-capacity models
  overfit a single station-day; ML's edge needs many days/stations and appears at longer horizons.
- **Conformal prediction** — the one cheap ML idea worth adopting: distribution-free, wraps any base
  model (even persistence+climatology); see [`05 §3`](05-uncertainty-and-order-statistics.md).
- **Runtime honesty:** XGBoost/LightGBM/NNs are not pure-Python/no-numpy — train offline, export a
  tiny model for inference; MC-dropout/ensembles make real-time intervals impractical here.

## 5. The residual-autocorrelation fix — central replacement math

### 5.1 What's wrong, precisely

OLS coefficients stay unbiased under autocorrelated errors, but `σ²(XᵀX)⁻¹` is the wrong covariance.
For **positive** autocorrelation OLS **underestimates** standard errors → intervals too narrow,
coverage below nominal. And the current band ignores that the next residual is forecastable.

### 5.2 (Aside) Ridge-to-climatology for the *mean* — the minimal Gap-A fix

Keep the 24 h+12 h basis; replace OLS with a prior-mean ridge toward a climatological coefficient
vector `β₀`:
```
β̂ = (XᵀX + λI)⁻¹ (Xᵀy + λβ₀)
```
Equivalent to a Gaussian prior `β ~ N(β₀, (σ²/λ)I)`. `λ→∞` recovers pure climatology, `λ→0` the
unstable OLS; tune `λ` by cross-validation over historical mornings. This is the smallest-change,
high-impact fix for the morning-only instability — drops straight into `_solve` by adding `λ` to the
diagonal of `XᵀX` and `λβ₀` to `Xᵀy`.

### 5.3 AR(1) residual model — the interval fix

```
e_t = φ e_{t−1} + a_t,   a_t ~ WN(0, σ_a²),  |φ| < 1
Var(e_t) = γ(0) = σ_a²/(1−φ²),   ρ(k) = φ^{|k|}
```
The geometric decay `ρ(k) = φᵏ` (time-constant `τ = 1/(1−φ)`) *is* the formal statement of "a warm
anomaly persists for hours."

**k-step forecast and prediction variance** (derive and implement this):
```
E[e_{t+k} | e_t]   = φᵏ e_t                              # persistence correction → 0
Var(e_{t+k} | e_t) = σ_a² (1 − φ^{2k}) / (1 − φ²)        # narrow → climatological spread
```
Properties: `k=1` → `σ_a²` (innovation only); monotonically increasing in `k`; `k→∞` →
`σ_a²/(1−φ²) = γ(0)`.

**The replacement band** for the harmonic forecast at horizon `k`:
```
ŷ_{t+k} = μ̂^Fourier_{t+k} + φᵏ e_t  ±  1.96 · σ_a · √( (1 − φ^{2k}) / (1 − φ²) )
```
Starts narrow (you know `e_t`), is centered with the persistence correction, fans out to `γ(0)`. This
is the direct, minimal, pure-Python upgrade to the current `forecast.py` interval. General ARMA form:
`σ_a² Σ_{j=0}^{k−1} ψ_j²` with `ψ_j = φʲ` for AR(1).

> Accuracy nuance: for a *one-step* PI the right width is `σ_a`, whereas an iid band using the fitted
> residual SD `√γ(0) = σ_a/√(1−φ²)` is slightly too *wide* near-term — but it is also **mis-centered**
> (ignores `φᵏ e_t`) and wrong-shaped at multi-hour horizons. Net: the iid band is wrong-shaped and
> mis-centered; in practice nominal coverage fails.

### 5.4 Estimation & fixes (increasing cleanliness)

- **Estimate φ, σ_a** by regressing the OLS residuals `e_t` on `e_{t−1}`, then apply §5.3 — smallest
  code change.
- **GLS / Cochrane–Orcutt / Prais–Winsten** — quasi-difference `y_t − ρ y_{t−1}` to whiten errors.
- **Regression with ARIMA errors** (Hyndman *FPP3* §10.2) — joint MLE, correct SEs and widening
  intervals automatically.
- **State-space/Kalman** (§1) — casting "harmonic mean + AR(1) error" as a DLM produces the `φᵏ e_t`
  mean correction and the growing variance automatically. **This is why §1 is the recommended
  endpoint.**
- **Newey–West/HAC** — fixes coefficient SEs only; does *not* give forecast intervals (diagnostic
  use).

### 5.5 Detection

- **Durbin–Watson** `d = Σ(e_t − e_{t−1})²/Σe_t² ≈ 2(1 − ρ̂)`; `d ≪ 2` ⇒ strong positive
  autocorrelation (expect this for the residuals).
- **Ljung–Box** `Q = T(T+2) Σ_{k=1}^h ρ̂_k²/(T−k) ~ χ²_h` for higher-order structure.

## 6. Recommendation

1. **Immediate (today):** keep the OLS Fourier mean; estimate `φ, σ_a` from residuals; replace the
   iid band with the AR(1) interval (§5.3) — add the persistence correction and the
   `√((1−φ^{2k})/(1−φ²))` fan-out. A few lines of pure Python.
2. **Mean stability (this week):** ridge-to-climatology (§5.2) + solar-phase anchoring
   ([`02 §3`](02-diurnal-shape-models.md)).
3. **Proper endpoint:** a **Basic Structural Model** (local linear trend + 2–3 diurnal harmonics +
   irregular) run as a **Kalman filter** (§1) — `d ≈ 6–8`, a few KB, no numpy, never reads the CSV;
   adaptive diurnal cycle, persistence correction, and horizon-widening intervals for free, and
   simultaneously the `O(n)` state-space GP.
4. **Avoid:** SARIMA at `m = 24/288` (OOM) and on-box training of XGBoost/LSTM/TFT.

**Key citations:** DLM/Kalman — arXiv:1903.11309; statsmodels statespace docs; Harvey & Peters 1990.
GP — Rasmussen & Williams *GPML* Ch.2; Duvenaud Kernel Cookbook; Wilson & Adams 2013; Hartikainen &
Särkkä 2010 (SDE/Kalman GP). Classical — Hyndman & Athanasopoulos *FPP3* (DHR §10.5, Reg+ARIMA §10.2).
ML — Zeng et al. DLinear (AAAI 2023). Autocorrelation — Wikipedia *Autoregressive model* (k-step
variance); Cochrane–Orcutt; Hyndman "Prediction intervals too narrow."
