# 02 — Parametric & Physical Diurnal-Shape Models

How to model the *shape* of the day's temperature curve so the daily high and its timing fall out
correctly — especially from partial-day (morning-only) data. These are the models that fix **Gap A**
([`01`](01-current-model-and-gaps.md)): the mis-estimated mean.

## 1. Harmonic / Fourier regression (what we already use)

### 1.1 Why the 24 h cycle dominates

The diurnal temperature cycle is the forced response of near-surface air to a quasi-sinusoidal
solar radiative forcing of period 24 h. Higher harmonics appear because (i) the forcing is
**rectified** — insolation is zero all night, injecting energy at integer-multiple frequencies —
and (ii) the surface energy balance is **nonlinear** (longwave loss ∝ T⁴, stability-dependent
turbulent fluxes). The 1st harmonic's phase encodes the well-known facts that Tmax lags solar noon
and Tmin sits near sunrise.

### 1.2 The model and its coefficients

```
T(t) = a₀ + Σ_{k=1..K} [ a_k cos(kωt) + b_k sin(kωt) ]
     = a₀ + Σ_{k=1..K} A_k cos(kωt − φ_k),   ω = 2π/24h
```
with amplitude `A_k = √(a_k² + b_k²)`, phase `φ_k = atan2(b_k, a_k)`, and the time of the k-th
harmonic's max at `(24/2πk)·φ_k`. Variance partitions exactly across harmonics (Parseval):
`R²_k ≈ A_k² / Σ_j A_j²`.

### 1.3 How many harmonics

- **K=1** captures the bulk but is symmetric → mistimes the peak, misses day/night asymmetry.
- **K=2 (24 h + 12 h)** — the standard working model; **typically ≥98%** of diurnal temperature
  variance. The 12 h term is precisely what makes the curve asymmetric (slow night cooling vs fast
  morning warming). *This is exactly the system's current `p=5` model.*
- **K=3 (adds 8 h)** — marginal refinement only.

So the truncation order is well-justified; the problem is the *estimator on partial data*, not the
basis.

### 1.4 Why OLS struggles on a partial day (the crux)

The clean closed-form Fourier coefficients require summing over a **full period**. Over a morning
window the columns are not orthogonal, `XᵀX` is ill-conditioned, and:

- **Loss of orthogonality** → amplitude/phase trade off, biased & jumpy peak estimates.
- **Aliasing** → unresolved 12 h/8 h energy folds onto the estimated 24 h amplitude/phase.
- **Gibbs ringing / structural mismatch** → a finite sinusoid sum overshoots near the sharp
  post-sunrise ramp and represents the asymmetric real curve only approximately.

**Literature remedies:** constrain the fit with *climatological* harmonics ("A Harmonic Approach for
Calculating Daily Temperature Normals…", *J. Atmos. Oceanic Technol.* 30(7), 2013); low-order joint
diurnal×seasonal modeling (Vinnikov et al. 2004, *GRL* 31, L06205); or inject a model-derived
diurnal shape as a prior. → operationalized as **ridge-to-climatology** in [`03 §5.2`](03-statistical-statespace-ml.md)
and **anchor-to-NWP** in [`04`](04-data-fusion-nwp.md).

**Key refs:** Wilks, *Statistical Methods in the Atmospheric Sciences* (4e), Ch. 9 (harmonic analysis
math); Dai & Trenberth 2004, *J. Climate* 17:930 (1st/2nd harmonic amplitude/phase maps); Vinnikov
et al. 2004, *GRL* (uneven/arbitrary sampling).

## 2. The Parton–Logan "shape" family (sine-day / decay-night)

These are **two-piece, solar-anchored reconstruction** models driven by daily Tmax/Tmin: a truncated
sine through the day + a decay at night. They impose a physically correct asymmetric shape.

### 2.1 Parton & Logan (1981), *Agric. Meteorol.* 23:205–216

Daytime (from time of minimum ≈ sunrise to sunset):
```
T(m) = (Tmax − Tmin)·sin[ π·m / (Y + 2a) ] + Tmin
```
- `m` = hours after the minimum; `Y` = daylength (from latitude + day-of-year);
- `a` = **lag (h) of Tmax after solar noon** → peak at `m = Y/2 + a`.

Nighttime (sunset to next sunrise):
```
T(n) = Tmin + (Tsunset − Tmin)·exp[ −b·n / Z ]
```
- `Tsunset` = the daytime curve at sunset, `n` = hours after sunset, `Z = 24 − Y` = night length,
  `b` = decay coefficient; `c` = lag of Tmin after sunrise.

Original fitted values (150 cm air, Colorado prairie): **a = 1.86 h, b = 2.20, c = −0.17 h**.
> ⚠ The letter↔meaning mapping is **not standardized** across software (APSIM/weaana use a=1.5,
> b=4, c=1). Always verify which lag each symbol denotes against the equation form before coding.

A common recalibration is **Wann, Yen & Gold (1985)** (5 NC sites).

### 2.2 Goudriaan & van Laar (1994)

Same two-piece architecture but timing **offsets are fixed constants** (Tmin at sunrise, Tmax ≈ 1.5 h
before sunset) rather than site-fitted — portable without local calibration, fewer free parameters.

### 2.3 Cesaraccio et al. (2001), *Int. J. Biometeorol.* 45:161–169

Three intervals: sine up to a max assumed at `Ho − 4 h`, sine down to sunset, then a **square-root
decay** at night (`T = To + b√(H − Ho)`) that drops steeply then flattens toward dawn — better
pre-dawn accuracy. *Caveat:* needs the **next day's minimum** → intrinsically a hindcast.

### 2.4 Parameter estimation

Parton–Logan `a,b,c` are fit by least squares to multi-year *hourly* data (and are sensor-height
dependent); Goudriaan–van Laar fixes them a priori.

### 2.5 The hard limitation for live forecasting

**Every model in this family is anchored on Tmax AND Tmin** — the daytime amplitude is literally
`(Tmax − Tmin)`. With Tmax unobserved, the amplitude is undefined and the afternoon limb cannot be
drawn; morning observations do not constrain Tmax within these models. **So you cannot use them to
*infer* Tmax from a morning trajectory.** Their correct role: impose a physically plausible,
asymmetric diurnal *shape* once Tmax/Tmin are known or **forecast** (feed in an NWP/climatology Tmax,
turning reconstruction into forecast-conditioned shape). For inferring Tmax from the morning, use the
regression/state-space/analog machinery in [`03`](03-statistical-statespace-ml.md) and
[`04`](04-data-fusion-nwp.md).

## 3. Solar-geometry phase anchoring (the single highest-leverage fix)

Don't let OLS estimate the phase on a morning arc — **pin it astronomically**.

### 3.1 The geometry chain (latitude φ, day-of-year n; solar time)

```
δ  = 23.45°·sin[360°·(284 + n)/365]              # declination (Cooper 1969)
cos H0 = −tan φ · tan δ                           # sunrise/sunset hour angle
hR = 12 − H0/15,  hS = 12 + H0/15                 # sunrise / sunset (15°/h)
DL = (2/15)·arccos(−tan φ tan δ)                  # daylength (hours)
```
Solar noon = 12:00 (symmetry axis). For clock time add the equation of time + longitude/timezone
correction; for a refraction-corrected sunrise use altitude −0.833° instead of 0°. Refs: Cooper
1969, *Solar Energy* 12(3):333; Iqbal 1983, *An Introduction to Solar Radiation*.

### 3.2 Why the peak lags noon — the physics

The 1-D heat-conduction (damped thermal-wave) solution for sinusoidal surface forcing,
`T(z,t) = T_avg + A₀·e^(−z/D)·sin(ωt − z/D)` with `D = √(2κ/ω)`, has a **phase lag growing with
depth** and faster damping of higher frequencies. Physically, net surface energy balance stays
positive for hours after the noon insolation peak (incoming shortwave still exceeds outgoing
longwave + turbulent loss), so air keeps warming until ~mid-afternoon; the minimum is reached near
dawn after cumulative nocturnal cooling.

### 3.3 Why anchoring helps a morning-only fit

In the Parton–Logan form the peak occurs at **solar noon + a**, independent of clock conventions. So
the rising limb is pinned at sunrise (`hR` from geometry) and its half-sine width is `DL + 2a`. With
only morning data you fit Tmin and a single amplitude scalar, and **geometry fixes the timing of the
not-yet-observed afternoon peak** at `hR + (DL + 2a)/2`. A clock-time free-phase Fourier fit lacks
this constraint and mistimes the peak as daylength changes seasonally. **This is the single
highest-impact change to the current model.** Ref: Ephrath, Goudriaan & Marani 1996, *Agric. Systems*
51(4):377 — finds plain sine-exponential insufficient; fit improves materially when you add an
explicit Tmax-lag parameter.

## 4. Predicting the daily maximum specifically

### 4.1 Timing of the peak

Tmax lags solar noon by **~1–3+ h**, typically **2–5 PM local**, shifting by regime (humid/tropical
earlier ~1–3 PM; arid/temperate later ~3–5 PM; clearer/drier surfaces extend the surplus later).
Tmin sits **around dawn**, not midnight.

### 4.2 Asymmetry — warm fast, cool slow

The curve is **left-skewed**: fast morning rise (strong, time-concentrated solar forcing + efficient
convective mixing), slow evening/overnight fall (weak quasi-steady longwave loss under a stable
nocturnal layer). Quantitatively, **Wang 2014** (*Sci. Rep.* 4:4637) shows the midpoint estimator
`(Tmax+Tmin)/2` sits **+0.71 °C above** the true hourly-integrated mean in cold seasons (≈0 in warm)
— a symmetric fit distorts amplitude and mistimes the peak. This is exactly why Parton–Logan uses
sine-up / decay-down.

### 4.3 Amplitude controls (what an exogenous feature should carry)

**Cloud cover is the dominant control on diurnal amplitude (DTR)**, explaining DTR variation over
~83.5% of land (**Zhong et al. 2023**, *Nat. Commun.* 14:7189): clear skies → larger amplitude,
higher and later-peaking Tmax. A bulk predictor like 1000–850 mb thickness regresses on Tmax with
**r ≈ 0.97**, **but regression skill degrades at the hot tail** — extreme-max days are systematically
under-predicted (NWS Ohio Valley study, *Weather and Forecasting* 12(4):799, 1997). Relevant if the
trading edge is on hot-day settlement: add an explicit upper-tail/quantile treatment (see
[`05`](05-uncertainty-and-order-statistics.md)).

## 5. Completing the curve from partial observations

This is the directly actionable problem: *given obs up to time t today, predict the rest and its
max.* Ordered by effort (full math in [`03`](03-statistical-statespace-ml.md)/[`04`](04-data-fusion-nwp.md)):

1. **(A) Astronomical phase + single-amplitude shape** — cheapest, highest impact. Use the
   Parton–Logan/Cesaraccio daytime form with the peak fixed at solar-noon + α (α ≈ 2–2.6 h), and fit
   only the level (Tmin) and one amplitude scalar from the morning. 4–5 free coefficients → 1–2.
2. **(B) Ridge / Tikhonov shrinkage toward climatology** — minimal code change to the current model:
   `β̂ = (XᵀX + λI)⁻¹(Xᵀy + λβ₀)` with β₀ = climatological harmonic coefficients for this
   site/date. → [`03 §5.2`](03-statistical-statespace-ml.md).
3. **(C) Dynamic harmonic regression / Kalman** — coefficients as slowly varying states; sequential
   intraday updates with growing predictive variance. → [`03 §1`](03-statistical-statespace-ml.md).
4. **(D) Gaussian process, (locally-)periodic kernel** — nonparametric Bayesian; honest variance for
   free. → [`03 §2`](03-statistical-statespace-ml.md).
5. **(E) Functional data analysis** — Jiao, Aue & Ombao (2019/2023, *JASA* 118:541) explicitly
   predict the unobserved segment of a partially observed curve using historical complete days;
   provably beats history-only.
6. **(F) Analog method** — find historical days whose *morning* matches today's, ensemble their
   *known* afternoons → naturally probabilistic. → [`04 §3`](04-data-fusion-nwp.md).

## 6. Recommendations for upgrading the harmonic model

1. **Anchor phase astronomically** (§3) — compute sunrise/solar-noon/daylength from lat+DOY (already
   available per station), fix the diurnal peak at solar-noon + α. Stop estimating φ on morning data;
   this is the dominant error source.
2. **OLS → ridge toward climatology** (§5-B) — smallest code change, large stability gain on
   partial-day fits.
3. **Keep/lean on the asymmetry** — the 12 h term already supplies most of the skew; recognize a
   symmetric fit places the peak too early (Wang 2014).
4. **Add a cloud/humidity covariate** to the amplitude estimate (Zhong 2023) — the main residual
   after a bulk fit.
5. **Watch the hot tail** — harmonic/regression methods under-predict extreme maxima; treat with a
   quantile/EVT correction where the edge lives.
