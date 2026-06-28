# Recent-Weather-Forecast: Intraday Temperature Prediction Research

Deep research into **predicting the near-future temperature (and the day's eventual high) at a
settlement weather station from intraday observations**, for the Kalshi/Polymarket weather-trading
system in this repo. The emphasis is the **mathematical modeling**: what models exist, how their
confidence intervals are built, what data feeds them, and how to turn a forecast into the
calibrated `P(daily high ∈ bin)` the contracts actually need.

## The problem, precisely

- **Target:** the integer-°F **daily maximum** air temperature at a single station (the
  *settlement source* — e.g. KNYC for Kalshi NYC), as published in the NWS Daily Climate Report.
- **Inputs available now:** that station's accumulated intraday METAR curve (a few obs/hour),
  plus optional **supplementary sources** — NWP forecasts (HRRR/NBM/LAMP/ensembles) and nearby/
  upwind stations.
- **What we must output:** a forecast of the rest of today's curve, the **daily high with a
  calibrated uncertainty band**, the **peak time**, and ultimately `P(high ≥ c)` per cutoff `c`.
- **Hard constraint:** runs on a 2 GB Lightsail box, pure Python, no numpy, never reading full
  daily CSVs (see repo memory `lightsail-2gb-csv-readers`).

## What the system does today

`forecast.py::fit_and_predict` fits a **truncated Fourier series** (24 h fundamental + optional
12 h harmonic) to the day's METAR by **ordinary least squares**, reads the daily high off the
fitted curve, and bands it with the **classic linear-model prediction interval**
`ŷ ± 1.96·σ·√(1 + xᵀ(XᵀX)⁻¹x)`. It is per-station, observation-only, no exogenous inputs.
See [`01-current-model-and-gaps.md`](01-current-model-and-gaps.md) for a full critique.

**The two structural weaknesses** (everything else follows from these):

1. **The mean is mis-estimated on partial-day data.** A free OLS fit of sin/cos columns over a
   morning-only arc is ill-conditioned — amplitude and phase are nearly unidentified, so the peak
   value and time are biased. *Fix:* anchor the phase to solar geometry and/or shrink the
   coefficients toward climatology / an NWP prior.
2. **The interval is mis-specified.** The iid prediction interval assumes independent residuals,
   but intraday temperature residuals are strongly autocorrelated, and the target is an **order
   statistic (a running maximum), not a Gaussian draw**. The band is the wrong *shape* (doesn't
   fan correctly, doesn't collapse as the peak locks) and is mis-centered. *Fix:* AR(1)/state-space
   residual variance + Monte-Carlo the running max with `M = max(running_max, future_peak)`.

## Documents

| File | Contents |
|---|---|
| [`01-current-model-and-gaps.md`](01-current-model-and-gaps.md) | The existing `forecast.py` model, derived in full, with its specific failure modes. |
| [`02-diurnal-shape-models.md`](02-diurnal-shape-models.md) | Parametric/physical curve models: harmonic regression, Parton–Logan, Cesaraccio, solar-geometry phase anchoring, the warming/cooling asymmetry, predicting the peak. |
| [`03-statistical-statespace-ml.md`](03-statistical-statespace-ml.md) | Kalman/DLM structural models, Gaussian processes, dynamic harmonic regression, ARIMA/ETS, ML; and the residual-autocorrelation fix with exact AR(1) prediction-variance math. |
| [`04-data-fusion-nwp.md`](04-data-fusion-nwp.md) | Combining the station with supplementary sources: MOS, Kalman bias-correction of NWP, Analog Ensemble, Bayesian/inverse-variance anchoring of the harmonic fit to an NWP prior, nearby/upwind stations, EMOS/BMA ensemble calibration. |
| [`05-uncertainty-and-order-statistics.md`](05-uncertainty-and-order-statistics.md) | The daily max as an order statistic, `P(max ≥ c)` with integer rounding, conformal prediction, quantile regression, proper scoring (CRPS/Brier/log/PIT), and why/how uncertainty must collapse as the peak is realized. |
| [`06-data-sources.md`](06-data-sources.md) | Concrete data-feed landscape: METAR/ASOS settlement mechanics & the °C↔°F rounding trap, observation APIs, HRRR/RTMA/RAP/RRFS, NBM & LAMP station guidance, ensembles, Open-Meteo — ranked for this box. |
| [`07-recommended-architecture.md`](07-recommended-architecture.md) | The synthesized design: a staged pipeline (solar-anchored/shrunk diurnal mean → AR(1) state-space band → NWP/neighbor anchor → Monte-Carlo running-max → calibration) with concrete, low-memory, pure-Python implementation notes and a phased rollout. |
| [`08-precipitation-and-weather-effects.md`](08-precipitation-and-weather-effects.md) | How rain/mist/cloud suppress the diurnal amplitude, why the model is currently blind to the already-fetched `wx` data, and a low-risk plan to make the forecast weather-aware via a weather-conditional remaining-rise ceiling + uncertainty inflation. **Levers 1 & 2 implemented.** |
| [`09-rain-temperature-dynamics.md`](09-rain-temperature-dynamics.md) | Qualitative physics of *how* rain moves the curve — three mechanisms on three timescales (downdraft/cold-pool, evaporative/wet-bulb, cloud-radiative) — answering "whole day vs near-term, and does it recover?" Reframes the doc-08 flat cap as a **horizon-decaying cap driven by the dewpoint-depression recovery sensor**. |

## One-paragraph executive summary

Keep the harmonic basis — it is the right physics — but **stop letting OLS estimate phase/amplitude
from a partial day**: anchor the diurnal phase to sunrise/solar-noon geometry and shrink the
coefficients toward a climatological (or NWP) prior (ridge / Bayesian update). Replace the iid
band with an **AR(1)/state-space prediction variance** that starts narrow (you know the current
anomaly), fans out with horizon, and is centered with a persistence correction `φ^k·eₜ`. Anchor
the daily-high estimate to a **debiased NWP prior** (cheapest: NBM/LAMP station text) via
inverse-variance weighting whose NWP weight automatically decays as the day fills in. Finally,
get the traded probabilities right by treating the high as a **running maximum**: Monte-Carlo the
remaining-day path with correlated residuals, take `final = max(running_max, peak)` (this makes
the uncertainty collapse to zero exactly as the peak locks), apply a ±0.5° rounding correction,
and wrap the output in an **online conformal / isotonic calibration** layer validated with
CRPS, Brier, reliability diagrams and PIT. See [`07-recommended-architecture.md`](07-recommended-architecture.md).

> Sourcing note: the topical documents carry inline citations (author, year, venue). Items the
> research flagged as single-source or paywalled-reconstruction are marked as such; load-bearing
> equations rest on at least one cleanly verified primary source.
