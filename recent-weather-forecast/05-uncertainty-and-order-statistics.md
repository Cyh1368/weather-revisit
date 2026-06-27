# 05 — Uncertainty, Order Statistics & Calibrated Bin Probabilities

The contracts settle on a **binned integer-°F daily maximum**, so the deliverable is a calibrated
`P(daily high ∈ bin)` / `P(high ≥ c)`, not a point ± band. Two features make this different from
ordinary regression UQ:

1. The target is an **order statistic / running maximum**, not a single Gaussian draw — so its
   distribution is skewed, bounded, and **censored from below** by the realized running max.
2. The uncertainty must **collapse to zero** as the afternoon peak is approached and locked.

Notation: Φ, φ = standard normal CDF/PDF; `R_t` = running max observed up to intraday time `t`;
`M` = end-of-day max; `c` = a bin threshold.

## 1. The daily maximum as an order statistic

### 1.1 Max of correlated Gaussians — no closed form

Model the intraday path as jointly Gaussian `X = (X₁,…,X_n) ~ N(μ, Σ)` (the GP discretization). Then
`M = max_i X_i` has CDF `F_M(x) = Φ_n(x·1; μ, Σ)` — an orthant integral with **no closed form** for
general `Σ`. Compute by Monte-Carlo path simulation. The load-bearing qualitative fact is **Slepian's
inequality** (1962): more positive correlation stochastically *lowers* the max — so strong intraday
autocorrelation means the spread of `M` is far smaller than `n` independent draws would imply. **You
cannot treat minute-by-minute readings as independent samples.**

### 1.2 The running max as a hard lower bound (the key identity)

Split the day into elapsed (realized `R_t`, known constant) and remaining
(`P = max_{u>t} X(u)`). Then **exactly**:
```
M = max(R_t, P)
F_M(x) = F_P(x)·1{x ≥ R_t}      (0 below R_t; point mass F_P(R_t) at x = R_t)
```
Elementary and exact — the only hard object is `F_P`, the conditional remaining-day peak
distribution (the §1.1 process-max conditioned on the current state), evaluated by simulation. This
is the rigorous version of the `max(model, observed)` floor already in `forecast.py`.

### 1.3 Why extreme value theory (GEV/Gumbel) is the WRONG tool intraday

The GEV/Gumbel limit (block maxima of many iid draws) **does not apply** to one diurnal peak:
- **Catastrophically slow convergence** for a Gaussian parent — Gumbel error decays only as
  `O(1/ln n)` (Hall 1979).
- **Not a block max of many iid draws** — a day's trace is a few hours of highly autocorrelated
  values around *one* smooth peak.
- **Effective sample size is single-digit** — with extremal index `θ` and integrated autocorrelation
  time `τ_corr = Σ_k ρ(k)`, `n_eff ≈ T/τ_corr`; for intraday temperature this is single-digit.

→ **Model `M` directly** as a conditional GP maximum (§1.1) censored at `R_t` (§1.2), by simulation.
Reserve GEV/Gumbel/POT for the *seasonal-to-annual* block scale (annual max of daily highs), their
valid climatological use (Coles 2001).

## 2. Predicting `P(max ≥ c)` for a binned contract

### 2.1 Conditional exceedance

```
c ≤ R_t :   P(M ≥ c) = 1                       (already settled YES; bins below R_t have prob 0)
c >  R_t :   P(M ≥ c) = P(P ≥ c) = 1 − F_P(c)  (must still climb to c)
```
Bin probability `P(a ≤ M < b) = F_M(b⁻) − F_M(a⁻)`, censored at `R_t`, atom at `R_t` assigned to its
containing bin.

### 2.2 Integer rounding of settlement

The settled value is the **integer-°F** max (NWS Daily Climate Report). Treat the "high = k°F" bin as
the probability of the *rounded* max:
```
P(settled high = k) = P(k − 0.5 ≤ M < k + 0.5) = F_M(k+0.5) − F_M(k−0.5)
```
Apply this ±0.5° **continuity correction** to the continuous `F_M` before differencing — skipping it
biases bin probabilities, especially for the narrow 1° bins where the rounding boundary carries real
mass. (Kalshi ">k" excludes exactly k; "between X and Y" inclusive — see [`06`](06-data-sources.md).)

> ⚠ Do **not** reconstruct the daily high by converting whole-°C METAR back to °F — F→C→F double
> rounding causes ±1–2 °F errors. Use the proper settlement products ([`06 §1`](06-data-sources.md)).

### 2.3 Concrete computation — pure Python, no numpy, O(1) memory per draw

Monte-Carlo, accumulating counts (never storing paths):
```python
import random, math
counts = [0]*n_bins
for _ in range(N):                      # N ~ 10_000 draws
    peak = x0                           # current temperature
    e = 0.0                             # AR(1) residual; phi, sigma from the fit
    for k in range(n_remaining):        # remaining time steps to end of day
        e = phi*e + sigma*random.gauss(0, 1)
        temp = mu[k] + e                # mu[k] = diurnal-mean path for step k
        if temp > peak:
            peak = temp
    final = max(R_t, peak)              # the running-max lock
    counts[bin_of(round(final))] += 1
probs = [c/N for c in counts]
```
The AR(1) residual (`phi` ≈ hourly autocorrelation, `sigma` = innovation SD) reproduces the
correlated-Gaussian structure of §1.1 cheaply. `mu[k]` is the diurnal-mean path from the
harmonic/state-space model ([`02`](02-diurnal-shape-models.md)/[`03`](03-statistical-statespace-ml.md)),
optionally anchored to NWP ([`04`](04-data-fusion-nwp.md)). The single `max(R_t, peak)` line makes the
uncertainty collapse exactly (§5).

**Closed-form approximation** (when MC is too slow): model the remaining peak `P ~ N(m_P, s_P²)` with
`m_P, s_P` fit empirically by hours-to-go, then `P(M ≥ c) = 1 − Φ((c − m_P)/s_P)` for `c > R_t`. Faster
but the Gaussian tail understates fat-tailed forecast errors — validate against the MC version.

## 3. Calibrated prediction intervals generally

### 3.1 Split (inductive) conformal prediction

Scores `s_i = |Y_i − μ̂(X_i)|` on a calibration set; `q̂` = the `⌈(n+1)(1−α)⌉`-th smallest. Then
`C(X) = [μ̂(X) − q̂, μ̂(X) + q̂]` has, **under exchangeability only**, finite-sample coverage
`1 − α ≤ P(Y ∈ C) ≤ 1 − α + 1/(n+1)`. Distribution-free, pure-Python, `O(n log n)`. (Lei et al. 2018,
*JASA* 113:1094; Angelopoulos & Bates 2023.)

### 3.2 Time-series variants (the data is NOT exchangeable)

- **Adaptive Conformal Inference / ACI** (Gibbs & Candès 2021) — adapt the working level online:
  ```
  α_{t+1} = α_t + γ (α − err_t),   err_t = 1{Y_t ∉ Ĉ_t(α_t)}
  ```
  A miss widens the next interval, a hit shrinks it; guarantees long-run empirical coverage
  regardless of distribution shift. **Trivially implementable** (one scalar per day, `γ ≈ 0.005–0.05`)
  — the most practical real-time calibration wrapper: wrap it around the raw `P(M ≥ c)` / interval
  endpoints and let it self-correct.
- **EnbPI** (Xu & Xie 2021) — no data splitting; leave-one-out ensemble residuals over a sliding
  window; valid under stationary strongly-mixing errors. (Exact width notation: verify against paper.)

### 3.3 Quantile regression + conformal (CQR)

Pinball loss `L_τ(y,q) = max(τ(y−q),(τ−1)(y−q))` gives conditional quantiles whose **width adapts to
heteroscedasticity** (wide morning, tight near peak — exactly the §5 need). **CQR** (Romano et al.
2019) restores finite-sample coverage. **Quantile crossing** is fixed by monotone rearrangement
(`sorted()` the per-level predictions; Chernozhukov et al. 2010).

### 3.4 Why naive iid-Gaussian OLS intervals are doubly wrong (recap of [`01` Gap B](01-current-model-and-gaps.md))

- **Autocorrelated residuals → too narrow / under-cover** (effective n < n; Durbin–Watson
  `d ≈ 2(1−ρ̂)`).
- **It's an extremum** — no CLT; the relevant limit is skewed/bounded EVT, so a symmetric `ŷ ± z·σ`
  is mis-centered, mis-tailed, and can exceed the physical ceiling.

## 4. Calibration assessment & proper scoring rules

A scoring rule is **proper** if honest forecasting optimizes the expected score. Use these as both
training objectives and backtest metrics. The governing paradigm: *maximize sharpness subject to
calibration* (Gneiting et al. 2007) — so optimize a proper score, not calibration alone (climatology
is perfectly calibrated and useless).

### 4.1 CRPS — Gaussian closed form (pure Python via `math.erf`)

```
CRPS(N(μ,σ²), y) = σ·[ ω(2Φ(ω) − 1) + 2φ(ω) − 1/√π ],   ω = (y − μ)/σ
```
with `Φ(x) = ½(1 + erf(x/√2))`. For the Monte-Carlo `M`, use the empirical/kernel form on sorted
draws. (Gneiting et al. 2005; `scoringRules`, Jordan et al. 2019.)

### 4.2 Brier score (binary `P(max ≥ c)`) and its decomposition

```
BS = (1/N) Σ (p_i − o_i)²  =  REL − RES + UNC
```
REL (reliability, ↓, 0 = calibrated), RES (resolution, ↑), UNC = base-rate difficulty `ō(1−ō)`.
(Murphy 1973.) Use the Siegert (2017) bias correction with limited trading days.

### 4.3 Log score

`LogS = −log f(y)`; binary `−[o log p + (1−o) log(1−p)]`. Strictly proper, **unbounded** — brutally
punishes overconfident near-0/near-1 tail quotes (relevant when quoting extreme bins).

### 4.4 Reliability diagram, PIT, coverage — how to backtest

- **Reliability diagram:** bin forecast probabilities, plot mean forecast vs observed frequency;
  diagonal = calibrated, below = overconfident (its weighted squared gap **is** the Brier REL term).
- **PIT histogram:** `PIT = F(y)`; if calibrated, `F(Y) ~ Uniform(0,1)`. **U-shaped →
  underdispersed/overconfident** (the most likely failure mode if the order-statistic structure is
  ignored); dome → overdispersed; sloped → biased. Use a **randomized PIT** at the atom `R_t`.
- **Interval coverage:** a 90% PI should contain truth ~90% of days; report at 50% & 90%.

**Backtest caveat:** consecutive trading days are serially correlated, so PIT-uniformity and Brier
tests (which assume independence) need block/effective-sample adjustments.

## 5. Heteroscedastic uncertainty & its collapse

### 5.1 Why uncertainty MUST collapse (rigorous)

Let `F_t` = info at time `t`, `M` = daily high, `X_t = E[M|F_t]` (a martingale — drifts without bias).
By the **Law of Total Variance**, for `t < s`:
```
Var(M|F_t) = E[Var(M|F_s)|F_t] + Var(E[M|F_s]|F_t)   (both ≥ 0)
⇒ E[Var(M|F_t)] is non-increasing in t
```
Predictive variance is *released* as information accumulates, never created. The **running-max lock**
is the mechanism: `M = max(R_t, max_{u>t}T(u))`, so once `R_t` exceeds the maximum attainable over the
remaining day, `Var(M|F_t) = 0` exactly. Uncertainty is front-loaded to the pre-peak morning and
collapses through early afternoon — *before* the calendar day ends. The current symmetric band does
not reproduce this; the `max(R_t, peak)` Monte-Carlo line (§2.3) makes it exact.

### 5.2 Spread-as-a-function-of-predictor

- **EMOS / NGR:** `Y ~ N(a + b·x̄, c + d·S²)` — variance affine in ensemble spread, fit by min-CRPS
  ([`04 §6`](04-data-fusion-nwp.md)).
- **Log-linear variance:** `log σ²(x) = γ₀ + γᵀx` with `x` = (hour-of-day, hours-to-peak, lead) →
  positive σ that shrinks toward the peak.
- **Periodic σ(time)** (Benth & Šaltytė-Benth 2005): `σ²(t) = c₀ + Σ_k[a_k sin(2πkt/P) + b_k cos]` — a
  clean within-day heteroscedastic template.

### 5.3 Kalman realization

The Kalman update contracts covariance each observation (`P_t = (I − K_tH)P_t⁻ ⪯ P_t⁻`); forecast the
max by propagating the state to peak hour and taking a Gaussian/MC max — its variance falls as `P_t`
falls. Practical pure-Python recipe: low-dimensional state ([`03 §1`](03-statistical-statespace-ml.md)),
shrink `σ_remaining` empirically with hours-to-peak, and let the §2.3 `max(R_t, ·)` line enforce the
collapse exactly.

## 6. Literature: nowcasting daily max & temperature markets

- **Analog Ensemble** (Delle Monache et al. 2013) — observation-anchored, naturally heteroscedastic
  predictive distribution for 0–48 h 2-m temperature.
- **Weather derivatives** settle on *accumulated daily-average degree days* (`HDD = max(65−T,0)`,
  `CDD = max(T−65,0)`, `T = (Tmax+Tmin)/2`) — a path integral → near-Gaussian by CLT → OU/GARCH
  density modeling. **Campbell & Diebold 2005** (*JASA* 100:6): daily temp = trend + Fourier seasonal
  mean + AR(3) cycle with **conditional variance = Fourier-seasonal + GARCH** — "the seasonal
  conditional variance, not the mean, drives derivative value." **Alaton et al. 2002**: mean-reverting
  OU around a seasonal harmonic mean.
- **The cross-cutting distinction:** Kalshi/Polymarket daily-high contracts settle on a **single-day
  station maximum, binned to integers, with fat-tailed forecast error and intraday running-max
  truncation** — a one-day terminal *extremum*. This is why the **order-statistic machinery of
  §§1–2**, not the degree-day CLT models, is the right framework. Practitioner write-ups confirm the
  naive Gaussian baseline fails (2σ events occur ~10–12%, not 5%) and recommend modeling the
  *forecast-error distribution* per bucket, checked with PIT.

## 7. Recommendation

1. **Treat the high as a running max.** Monte-Carlo the remaining-day path with AR(1) residuals; take
   `final = max(R_t, peak)`; accumulate bin counts (§2.3). Pure Python, O(1)/draw. This single change
   fixes the distribution shape *and* the uncertainty collapse.
2. **Apply the ±0.5° rounding correction** to get integer-bin probabilities (§2.2).
3. **Wrap in online calibration** — ACI per traded threshold and/or per-bin isotonic/Platt
   recalibration learned from backtest (§3.2).
4. **Backtest with proper scores** — CRPS (closed form / kernel), Brier + reliability per `P(M ≥ c)`,
   log score for tail discipline, PIT/coverage — with block adjustments for serial correlation (§4).

**Confidence:** high/verbatim-from-primary — split-conformal & ACI; Gaussian CRPS; Brier
decomposition; Law-of-Total-Variance collapse; Parton–Logan; Kalshi NHIGH spec. Medium (flagged) —
EnbPI exact notation; a temperature-specific running-max-variance citation (lean on Total-Variance +
diurnal geometry); Polymarket specifics; practitioner Kalshi methodology (blogs, not peer-reviewed).
