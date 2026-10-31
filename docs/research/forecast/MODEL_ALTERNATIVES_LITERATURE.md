# Alternatives to the harmonic weather model

**Research date:** 2026-10-31  
**Scope:** station-level intraday temperature observations, partial-day forecasts of the settled daily high, and probabilistic outputs for weather-market decisions.

## Executive conclusion

The current model is not obsolete. A bounded diurnal curve is a sensible inductive bias when the available observations are sparse, noisy, and only cover part of one day. The likely weakness is not the use of harmonics; it is that the model is mostly a single-station, same-day extrapolation and only loosely connected to the independent forecast information already being fetched.

The best next model to test is a **hybrid probabilistic forecast**:

1. retain the solar-phase harmonic curve as the local observation component;
2. add a calibrated NWP/ensemble daily-high component using EMOS or a small bias-corrected regression;
3. model the remaining error with a state-space/Kalman or AR residual process;
4. generate the daily-high distribution from the joint future path, including the already-observed running maximum;
5. evaluate the resulting probability mass function out of sample with proper scores and calibration diagnostics.

This is more defensible than selecting a more flexible model from in-sample fit. The target is a running maximum and a market-bin probability, not merely the next hourly temperature.

## What the repository currently does

`forecast.py::fit_and_predict` fits a solar-phase-pinned 24-hour harmonic to the current local-day observations. It uses a 12-hour term only in the free-phase fallback, carries residual persistence with an AR(1)-style forecast band, applies weather-aware rise and spread adjustments, caps implausible remaining rise, and simulates `high_dist` by taking the maximum over future paths. The collector runs it repeatedly and the dashboard compares the resulting daily-high probabilities with market bins.

That design already contains three good ideas from the forecasting literature:

- a low-dimensional seasonal component;
- serially correlated forecast errors rather than purely iid residuals;
- a full predictive distribution rather than only a point estimate.

The main gaps are that the NWP ensemble is currently treated primarily as a cross-check, the residual/state model is not estimated as a joint latent process, and the daily-high distribution is not yet demonstrated to be calibrated on a source-matched prospective archive.

## Candidate alternatives

### 1. Calibrated ensemble post-processing: EMOS/NGR

**Method.** Ensemble Model Output Statistics (EMOS), also called non-homogeneous Gaussian regression for temperature, maps the ensemble mean and spread to a local predictive distribution. A basic form is

```text
Y | ensemble ~ Normal(a0 + a1 * ensemble_mean,
                      b0 + b1 * ensemble_variance)
```

with non-negative scale parameters fitted on historical forecast–observation pairs, usually by minimizing CRPS. Gneiting et al. introduced the temperature application and minimum-CRPS estimation in 2005. A recent temperature study found that adding time-series structure to EMOS improved over ordinary EMOS and AR-EMOS at most tested stations and lead times.

**Why it fits this project.** The repository already receives a multi-model ensemble. EMOS can correct location bias, repair under-dispersion, and turn ensemble spread into a usable uncertainty estimate. It is small, interpretable, cheap to run, and naturally produces probabilities for market bins.

**Limitations.** It needs a rolling archive of forecasts issued at a known time and the matching final station settlement. It should be trained separately by station or by a carefully pooled regime; a generic global calibration can hide airport-specific biases. A Gaussian distribution for the hourly value is not itself the final daily-high distribution, so the calibrated hourly paths still need a maximum calculation or a direct high model.

**Assessment:** highest-priority alternative for the existing data flow.

Sources: [Gneiting et al. (2005), EMOS and minimum CRPS](https://journals.ametsoc.org/view/journals/mwre/133/5/mwr2904.1.xml); [Jobst, Möller & Groß (2024), time-series EMOS for temperature](https://doi.org/10.1002/qj.4844).

### 2. Bayesian Model Averaging (BMA)

**Method.** BMA creates a mixture of bias-corrected component distributions, with weights reflecting the historical skill of each ensemble member or forecast source. Unlike a single Gaussian, a mixture can preserve multiple plausible regimes—for example, a clear-sky warm solution and a cloudier capped solution.

**Why it fits this project.** The current ensemble combines independent model systems. A mixture can represent disagreement between those systems instead of collapsing it into one mean and variance. That matters for threshold markets when the predictive mass straddles a strike or is visibly bimodal.

**Limitations.** It has more parameters and can overfit a small station archive. With a modest ensemble and limited local history, EMOS or a pooled mixture is safer. BMA also does not solve the intraday path problem by itself; it calibrates the forecast distribution at a valid time.

**Assessment:** useful second comparator, especially where the ensemble is multimodal; not the first replacement for the harmonic fit.

Source: [Raftery et al. (2005), Bayesian Model Averaging for forecast ensembles](https://doi.org/10.1175/MWR2906.1). A temperature application comparing EMOS and BMA is [Díaz (2020)](https://doi.org/10.1002/met.1818).

### 3. State-space / structural time-series model with a Kalman filter

**Method.** Put the diurnal level, amplitude, possibly phase, and short-lived weather anomaly in a latent state. Each new observation updates that state and its covariance; the model then propagates both the mean and uncertainty into the remaining hours.

Conceptually:

```text
state_t = transition(state_{t-1}) + process_noise
temp_t  = seasonal(state_t) + anomaly_t + observation_noise
```

The harmonic terms can remain in the transition/design matrix. The improvement is that the curve parameters and the current anomaly are estimated recursively rather than refit as if every past residual were independent.

**Why it fits this project.** The data arrive sequentially. A Kalman model gives a principled answer to “what did the latest observation teach us?” It handles missing or irregular observations, produces forecast variance at each horizon, and can let the amplitude or level move on unusual days. It is a natural replacement for the current hand-built residual persistence and band logic.

**Limitations.** A poorly specified process model can be confidently wrong, especially during fronts or sea-breeze transitions. It still benefits from an external NWP prior for the eventual high. Pure Python implementation is feasible for the small state dimension, but the model must be validated against the current implementation before changing trading behavior.

**Assessment:** highest-priority structural upgrade if the goal is a better local, continuously updated curve.

Sources: [Möller & Groß (2016), autoregressive modification for probabilistic temperature forecasts](https://doi.org/10.1002/qj.2741); [Jobst et al. (2024), joint time-series EMOS extensions](https://doi.org/10.1002/qj.4844).

### 4. MOS / bias-corrected NWP regression and direct daily-high modeling

**Method.** Learn a station-specific relationship between archived NWP predictors and the final daily high. Predictors can include the HRRR/NBM/ECMWF or multi-model ensemble values at several lead times, cloud cover, wind, dew point, precipitation, solar radiation proxies, and the model's own spread. A simple version is regularized linear regression; a richer version is quantile regression or distributional regression.

**Why it fits this project.** The daily high is the actual target. Rather than asking a harmonic curve to infer the entire afternoon from a morning arc, a direct model can learn how morning NWP guidance and observed conditions map to the eventual maximum. It can also learn station-specific effects that a fixed 15:00 phase cannot.

**Limitations.** It requires the largest data investment: many historical forecast vintages, exact issue times, and source-matched outcomes. The model must use only predictors available at the decision time. A direct high model should be blended with, not silently replace, the observed running maximum; it cannot predict a final high below an already verified high.

**Assessment:** likely the strongest medium-term route if the repository can preserve a clean forecast-vintage archive.

Source examples: [Maini & Kumar (2003), statistical interpretation of NWP output for maximum/minimum temperature](https://journals.ametsoc.org/view/journals/wefo/18/5/1520-0434_2003_018_0938_fmamtb_2_0_co_2.xml); [Stachura et al. (2024), multimodel machine-learning post-processing review and experiment](https://doi.org/10.1002/qj.4613).

### 5. Analog / nearest-neighbor / pattern-reference ensembles

**Method.** Find historical days whose available morning observations and forecast fields resemble today's partial trajectory. Use the subsequent observed paths from those analogs as an empirical ensemble of possible afternoon evolutions and daily highs.

**Why it fits this project.** This can represent nonlinear regimes—cloud breaks, frontal passages, coastal sea breezes—without imposing a single sinusoidal shape. It gives an empirical distribution directly over the daily high and can be understandable when inspected by day.

**Limitations.** Similarity is difficult with a small archive and changing station/settlement definitions. Nearest neighbors can be unstable, and sparse analogs produce lumpy distributions. It needs careful normalization by season, station, and forecast lead. It is best used as an ensemble member or diagnostic until its reliability is proven.

**Assessment:** promising as a complementary model, especially for unusual regimes; lower priority than EMOS/state-space because of data and validation demands.

### 6. Gradient boosting, random forests, quantile regression, and neural networks

**Method.** Use lagged observations and NWP features to predict the daily high or its quantiles/distribution. Tree ensembles can model thresholds and interactions; neural networks can learn richer temporal or spatial patterns.

**Why they may help.** Cloud, wind, humidity, precipitation, and model disagreement create nonlinear effects that a harmonic curve cannot express. Recent post-processing work reports useful gains from ML methods and multimodel inputs.

**Why they are not the first move here.** The local sample is likely too small for an unconstrained neural model, and a flexible model can overfit stations, seasons, or the exact market period. A neural weather simulator such as GraphCast is a global medium-range model trained on enormous reanalysis datasets; it is not a drop-in replacement for a station-level, partial-day high model. The relevant question is whether a small calibrated postprocessor improves the already available NWP forecasts.

**Assessment:** test only after simple calibrated baselines, with rolling-origin validation and strict feature-availability checks. Prefer gradient boosting or quantile regression before deep learning.

Sources: [Stachura et al. (2024), ML-based multimodel temperature post-processing](https://doi.org/10.1002/qj.4613); [Lam et al. (2023), GraphCast](https://arxiv.org/abs/2212.12794).

## Recommended model ladder

The alternatives should be compared in this order:

| Model | Added information | Expected value | Risk | Recommendation |
|---|---|---:|---:|---|
| Current harmonic + existing residual logic | same-day station curve | strong baseline | fixed shape and hand-tuned uncertainty | keep as baseline |
| Harmonic + Kalman residual/state | sequential observations | high for intraday updates | process-model misspecification | implement first |
| Calibrated EMOS on NWP ensemble | independent forecast ensemble | high for final high and uncertainty | needs archive/calibration | implement in parallel |
| Blend of harmonic/state-space and EMOS | both sources | likely best practical candidate | blend can hide regime failures | primary production candidate after validation |
| BMA / analog ensemble | multimodality and regimes | useful in difficult days | data-hungry, unstable small samples | comparator/augmentation |
| Boosting or quantile regression | nonlinear covariates | potentially useful | leakage and overfit | later |
| Deep neural weather model | massive global training | low marginal value here | high complexity/data mismatch | do not prioritize |

The blend should be probabilistic, not an average of two point highs. For example, combine calibrated predictive distributions or use a regression on the two component forecasts and their uncertainties. Condition the resulting daily-high distribution on the observed running maximum.

## Evaluation design

Model choice should be made on the exact operational target. For every decision timestamp, archive the forecast vintage, station observations available then, full PMF or CDF for the final high, and the final source-matched settlement.

Use a time-ordered rolling-origin test. Keep the current harmonic model as the locked benchmark and compare:

- point error: MAE and RMSE for the final high;
- distribution quality: CRPS and logarithmic score;
- market-bin quality: multiclass Brier score, log loss, reliability by predicted-probability bucket;
- interval quality: 50%, 80%, and 95% coverage and average width;
- operational value: executable ask-side expected value after fees, fill rate, slippage, and drawdown.

The scoring-rule literature emphasizes that a forecast should be sharp subject to calibration, and that strictly proper scores reward honest predictive distributions. A narrow but overconfident `high_dist` is not an improvement. The daily-high PMF should also be evaluated separately by lead time, station, weather regime, and distance from the market strike.

Source: [Gneiting & Raftery (2007), strictly proper scoring rules, CRPS, and interval scores](https://doi.org/10.1198/016214506000001437).

## Concrete implementation sequence

1. **Archive inputs before changing the model.** Preserve each NWP/ensemble issue time, members, station observation receipt time, model version, and final settlement source.
2. **Build a direct EMOS baseline.** Start with station-pooled and station-local variants; fit location and scale by rolling CRPS minimization. Calibrate at the forecast lead times used by the dashboard.
3. **Replace ad hoc residual propagation with a small state-space model.** Keep the pinned harmonic as the deterministic seasonal component, and estimate level/anomaly covariance recursively.
4. **Generate a daily-high distribution from simulated calibrated paths.** Include the observed running maximum and preserve any temporal dependence needed for afternoon trajectories.
5. **Blend only after each component is scored alone.** Use a frozen, time-ordered training procedure; do not tune the blend on the final evaluation period.
6. **Promote only with a decision threshold.** A model can have better CRPS but no useful market edge, or better MAE but worse tail calibration. Require improvement on the predeclared probabilistic and executable metrics.

## Bottom line

There are better alternatives, but “better” here means better calibrated daily-high probabilities under partial-day information. The most credible path is a hybrid: keep the harmonic structure, add a calibrated ensemble/NWP forecast, and use a state-space residual model to update the local curve. BMA and analogs are valuable comparators for multimodal or regime-changing days. Tree models may earn a later place once the archive is large enough. A large neural weather model is scientifically impressive but mismatched to the repository's immediate problem and operational constraints.
