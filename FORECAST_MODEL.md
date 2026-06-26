# Diurnal Temperature Forecast Model

This document describes the temperature-extrapolation model drawn on every live
chart in the Kalshi weather dashboard (`dashboard.py`, port 8099). It explains
the math, why it was chosen, how it is rendered, and its limitations.

## Goal

Each chart shows the day's observed air temperature (METAR `temp_f`) for one
station, climbing toward (or already past) the day's high that the Kalshi
markets settle on. We want to **predict the day's high with an honest confidence
interval and the time the peak is reached**, so a glance suggests where the high
is heading relative to the market's bin cutoffs.

> **Scope:** for now the model predicts only the daily **high** (not the low).

## Where it runs

The model lives in `forecast.py` (`fit_and_predict`) and is driven by the
**collector**, not the dashboard:

- `collector.py` calls `fit_and_predict` **every tick** for each station, using
  that station's accumulated METAR curve for the **current local measurement
  day** (`max` date in `_day_state`). Keying on the current local day means the
  prediction **resets cleanly to the fresh contract at each local midnight**
  rather than blending yesterday's curve into today's.
- Each prediction is **logged** to `data/forecasts_YYYY-MM-DD.csv` — one row per
  (station, change) using the same delta + heartbeat scheme as the price/signal
  logs (a row is written when the prediction changes, and at least every
  `HEARTBEAT_S`). Columns: predicted high, 95% half-width, predicted peak time,
  whether the peak has been reached, `n_obs`, model order, residual σ.
- The full result — including the plotting curve/band and `peak_time_epoch` — is
  embedded in `data/snapshot.json` under `forecasts[icao]`, so the dashboard
  reads predictions straight from the snapshot (single source of truth) and does
  **no fitting of its own**.
- The dashboard displays the numbers in a **"Predicted daily high"** table at the
  top of the page and overlays the curve/band/peak marker on each chart.

## Why not a straight line

The first iteration fit an ordinary least-squares **straight line** to the most
recent few hours. It is simple and its prediction interval widens correctly with
distance, but it is the wrong shape: temperature does **not** keep rising
forever. It follows a daily cycle — up to a mid-afternoon peak, then down to a
pre-dawn minimum. A line has no turning point, so near the peak it overshoots
badly; a parabola turns over but is unbounded and runs off to ±∞. We need a
shape that **rises, rolls over, and comes back down**, and whose turn is placed
by the data.

## The model: diurnal harmonic regression

Research on intraday temperature is consistent: the variation in hourly air
temperature is **dominated by a single 24-hour cycle** (the first harmonic).
This motivates a *harmonic regression* — a truncated Fourier series at the
known daily frequency, fit by ordinary least squares:

```
temp(t) ≈ a₀
        + a₁·cos(ω₁t) + b₁·sin(ω₁t)          # 24-hour fundamental
        + a₂·cos(ω₂t) + b₂·sin(ω₂t)          # 12-hour harmonic (optional)
```

where

- `t` is seconds since the day's first observation,
- `ω₁ = 2π / 86400` (one cycle per 24 h),
- `ω₂ = 2π / 43200` (one cycle per 12 h).

Key properties:

- **Linear in the coefficients.** Although the curve is non-linear in time, it
  is linear in `a₀, a₁, b₁, …`, so it is solved exactly by ordinary least
  squares — no iterative optimizer, no learning rate, no local minima.
- **Bounded and self-turning.** A sum of sinusoids cannot diverge; it rises to a
  crest and falls. The `cos`/`sin` pair carries an arbitrary amplitude **and
  phase**, so the data — not a hard-coded sunrise time — decides *where* the
  peak sits. This is the sense in which the forecast is driven by the
  **derivative / curvature** of the recent observations: as the latest readings
  decelerate (their slope flattens), the least-squares fit pulls the turning
  point closer.
- **The 12-hour harmonic captures asymmetry.** A pure single sinusoid is
  symmetric (equal warming and cooling rates). Real days warm faster in the
  morning than they cool in the evening; the second harmonic absorbs that skew.
  It is only added when there is enough data to support the extra two parameters
  (see below), otherwise the fundamental alone is used.

### Confidence interval

The shaded band is the standard **prediction interval** for a new observation
from a linear model. With design matrix `X` (one row `x(t)` of basis terms per
observation), coefficient fit `β = (XᵀX)⁻¹Xᵀy`, and residual variance

```
σ² = SSE / (n − p)          SSE = Σ (yᵢ − ŷᵢ)²,  p = number of basis terms,
```

the forecast at a future time `t` is `ŷ(t) = x(t)·β` with interval

```
ŷ(t) ± z · σ · √( 1 + x(t)ᵀ (XᵀX)⁻¹ x(t) )          z = 1.96  (≈95%)
```

The `1 +` term is the irreducible scatter of a single reading; the
`x(t)ᵀ(XᵀX)⁻¹x(t)` *leverage* term grows as `t` moves away from the observed
window, so **the band fans out the further ahead we project** — honest about
extrapolation uncertainty. Early in the day, with only a few hours of data, the
fit is weakly constrained and the band is deliberately wide.

## Implementation notes

All in `forecast.py`, pure Python — **no numpy** — to stay memory-light on the
2 GB box (numpy + full-CSV reads previously OOM-thrashed it).

- `_solve(A, b)` — Gauss–Jordan elimination with partial pivoting that returns
  both the solution `x` and the inverse `A⁻¹` (we need `(XᵀX)⁻¹` for the
  interval). Matrices are tiny (3×3 or 5×5).
- `fit_and_predict(temps, …)` — takes `(epoch, °F)` points for one day, builds
  the normal equations `XᵀX`, `Xᵀy`, solves, computes `σ`, then:
  - samples the central curve + 95% band from the last reading to `+HORIZON_SEC`
    (`line` / `band`, for plotting);
  - scans the fitted curve over the whole day so far **+ horizon** to find the
    **predicted high** (`max`, never below the observed max) and its **peak
    time**; the 95% half-width is evaluated at that peak.
- Fit data: **all** of the current day's observations for the station (the
  diurnal shape wants the whole curve, not just a recent window).
- `HORIZON_SEC = 5 h`, `STEP_SEC = 600 s`.
- Model order: the 12-hour harmonic (`p = 5`) is used only when there are
  `≥ 12` observations spanning `≥ 6 h`; otherwise the 24-hour fundamental alone
  (`p = 3`). A minimum of 6 points is required to forecast at all — early in the
  day (or just after a collector restart, which rebuilds state from only a 4-hour
  backfill) a station may have no prediction until enough points accumulate.

## Visualization

Rendered as inline SVG in `build_chart`:

- **Dashed blue line** — central forecast `ŷ(t)`.
- **Shaded blue band** — the 95% prediction interval.
- **Grey dashed "now" rule** — the time of the latest observation; observed data
  is to its left, forecast to its right.
- **Predicted-high dot** — an orange `● pred hi N°` marker at the predicted peak
  time and value (the day's high the market settles on). Drawn whenever the peak
  falls within the shared axis range, whether still ahead or already realised.

The same numbers appear in the **"Predicted daily high"** table at the top of the
page: observed max, predicted high, ±95%, peak time (Z), reached/rising status,
`n`, and model order.

### Shared horizontal axis

Stations report on different schedules, so their newest observation times
differ. To keep the charts comparable, **all charts share one global x-range**:

```
x_min = earliest observation across all stations
x_max = latest observation across all stations + HORIZON_SEC
```

computed once in `build_charts` and passed into every `build_chart` call. A
consequence — and the intended read — is that the **"now" rule sits at a
different horizontal position per station**: a station that reported more
recently has its "now" further to the right, and a lagging station's "now" sits
further left with a correspondingly longer visible forecast tail.

## Limitations

- **Weakly constrained early in the day.** With only a rising morning limb, the
  free-phase fit can misplace the afternoon peak. The widening band reflects
  this; treat early-day peak estimates as soft.
- **No exogenous inputs.** It is a pure time-series fit — it knows nothing about
  fronts, cloud cover, or the forecast from a numerical weather model. It
  extrapolates the *shape so far*, not the weather.
- **Fixed frequencies.** The 24 h / 12 h periods are hard-coded (known physics);
  only amplitudes and phases are fit. This is a feature (stability) but means
  the model cannot represent sub-12-hour wiggles (e.g. a passing shower).
- **Per-station independence.** Each station is fit on its own; there is no
  pooling across cities.

## Possible extensions

- Anchor the phase with each station's local solar time (sunrise/sunset) to
  sharpen early-day peak placement.
- Blend the harmonic fit with the NWS/HRRR point forecast as a prior.
- Translate the predicted high/low distribution directly into an implied
  probability for each Kalshi bin and overlay it on the cutoff lines.
