# 07 — Recommended Architecture

The synthesized design: how to evolve `forecast.py` from a free-OLS Fourier fit with iid bands into a
calibrated, NWP-anchored, running-max probabilistic model — staying pure-Python, no-numpy, O(1)-memory
per station, never reading full daily CSVs. Presented as a **staged pipeline** plus a **phased rollout**
so each step ships independently and is verifiable on the existing backtest/replayer
(`replayer.py` port 8100, per repo memory `data-fetch-and-replayer`).

## 1. The target pipeline

```
                 ┌─────────────────────────────────────────────────────────────┐
   intraday      │  (1) DIURNAL MEAN PATH  μ(t)                                 │
   METAR  ─────► │      solar-anchored harmonic, ridge-shrunk to climatology   │
   (this station)│      → mean curve for the rest of today                     │
                 └───────────────┬─────────────────────────────────────────────┘
                                 │ μ(t), residual φ, σ_a
   NWP prior ────► (2) ANCHOR    ▼     inverse-variance blend, weight decays through day
   (NBM/LAMP Tmax) ──► μ₀,σ₀² ─► T̂max  ←── (3) NEIGHBORS  (upwind-lagged regression, optional)
                                 │
                                 ▼
                 ┌─────────────────────────────────────────────────────────────┐
   running max ─►│  (4) RUNNING-MAX MONTE CARLO                                 │
   R_t           │      simulate remaining path = μ(t)+AR(1) residual;          │
                 │      final = max(R_t, peak); accumulate bin counts;          │
                 │      ±0.5° rounding → P(high = k) for every integer bin      │
                 └───────────────┬─────────────────────────────────────────────┘
                                 ▼
                 (5) CALIBRATION: online ACI / isotonic per bin → traded P(high ∈ bin)
                                 ▼
                 (6) VERIFY: CRPS, Brier+reliability, log score, PIT/coverage (block-adjusted)
```

Each stage maps to one research document: (1)→[`02`](02-diurnal-shape-models.md), residual model
→[`03`](03-statistical-statespace-ml.md), (2)/(3)→[`04`](04-data-fusion-nwp.md),
(4)/(5)/(6)→[`05`](05-uncertainty-and-order-statistics.md), feeds →[`06`](06-data-sources.md).

## 2. Stage details & pure-Python notes

### Stage 1 — diurnal mean path μ(t)

Keep the harmonic basis but make two changes:

- **Solar-phase anchoring.** Compute sunrise/solar-noon/daylength from each station's lat/lon + DOY
  ([`02 §3`](02-diurnal-shape-models.md)). Either (a) keep the Fourier basis but add the solar terms,
  or (b) fix the peak time at solar-noon + α (α ≈ 2–2.6 h) and fit only level + amplitude. This kills
  the dominant morning error (mistimed/over-free phase).
- **Ridge-to-climatology** ([`03 §5.2`](03-statistical-statespace-ml.md)). Drop-in to `_solve`: add
  `λ` to the diagonal of `XtX` and `λ·β₀` to `Xty`, where `β₀` = climatological harmonic coefficients
  for this site/month (precompute offline from `data/history/`). Tune `λ` on past mornings via the
  replayer. `λ→∞` = pure climatology (stable, dumb), `λ→0` = today's OLS (sharp, unstable).

This is a small diff to the existing `fit_and_predict`. The **state-space (Kalman BSM)** of
[`03 §1`](03-statistical-statespace-ml.md) is the eventual upgrade if you want the diurnal cycle to
adapt online and the variance to fall out for free — but it is not required for the first wins.

### Stage 1b — the residual model (the interval fix)

Estimate `φ, σ_a` by regressing OLS residuals on their lag ([`03 §5.3`](03-statistical-statespace-ml.md)).
Replace the current `se = σ·√(1 + xᵀ(XᵀX)⁻¹x)` band with the AR(1) prediction interval centered with
a persistence correction:
```
ŷ_{t+k} = μ(t+k) + φᵏ·e_t   ±   1.96·σ_a·√((1 − φ^{2k})/(1 − φ²))
```
A few lines, pure Python, no new dependencies. This alone fixes coverage of the near-future point
forecast.

### Stage 2 — anchor to NWP (the data-fusion core)

Pull the debiased NWP daily-high prior `N(μ₀, σ₀²)` from **NBM NBP percentiles** and/or **LAMP**
station text ([`06`](06-data-sources.md)) — tiny ASCII, hourly, no GRIB. Get `σ₀²` from the percentile
spread (e.g. `(P90−P10)/2.563`) or verified error variance. Blend with the harmonic `T̂max`:
```
σ_y²(t_now) = σ_obs²/n + σ_extrap²(t_now)          # → 0 as the peak is observed
w_NWP       = σ_y²/(σ₀² + σ_y²)                    # → 0 through the day
μ_post = w_NWP·μ₀ + (1−w_NWP)·T̂max
σ_post² = 1/(1/σ₀² + 1/σ_y²)
```
Morning → NWP anchors; afternoon → observed peak dominates; automatic crossover, no tuning. **Debias
the NWP first** (Kalman bias filter, [`04 §2`](04-data-fusion-nwp.md), ratio ~0.02–0.06) or use
already-calibrated NBM — inverse-variance weighting assumes unbiased inputs.

### Stage 3 — neighbors (optional, later)

Add an **upwind-lagged** neighbor regression as a third precision-weighted estimate
([`04 §5`](04-data-fusion-nwp.md)). Highest value before the local peak, when an upwind station has
already recorded today's peak. Precompute weights offline; inference is an O(K) dot product on the
latest neighbor obs.

### Stage 4 — running-max Monte Carlo (the probability engine)

This is what produces the traded numbers. Replace "symmetric band around the predicted high" with
([`05 §2.3`](05-uncertainty-and-order-statistics.md)):
```python
import random
counts = [0]*n_bins
for _ in range(N):                      # N ≈ 10_000
    peak, e = x0, 0.0
    for k in range(n_remaining):
        e = phi*e + sigma*random.gauss(0, 1)
        t = mu[k] + e                   # mu[k] = μ_post path for remaining step k
        if t > peak: peak = t
    final = max(R_t, peak)              # running-max lock → uncertainty collapses exactly
    counts[bin_of(round(final))] += 1   # round() = ±0.5° settlement rounding
probs = [c/N for c in counts]
```
O(1) memory per draw, ~10⁴ draws × tens of steps = trivial per tick. The `max(R_t, peak)` line gives
the order-statistic distribution, the rounding correction, and the variance collapse — all three —
for free. Closed-form `P(M≥c)=1−Φ((c−m_P)/s_P)` available as a fast approximation, validated against
MC.

### Stage 5 — calibration

Wrap raw `probs` in **online ACI** per traded threshold (one scalar update/day,
[`05 §3.2`](05-uncertainty-and-order-statistics.md)) and/or per-bin isotonic/Platt recalibration
learned from the backtest. Cheap insurance that the traded probabilities match realized frequencies
under regime drift.

### Stage 6 — verification

Backtest with proper scores ([`05 §4`](05-uncertainty-and-order-statistics.md)): CRPS (Gaussian
closed form via `math.erf`, or empirical on MC draws), Brier + reliability diagram per `P(high ≥ c)`,
log score for tail discipline, PIT/coverage — **with block adjustments** for day-to-day serial
correlation. Run it through `replayer.py` with no look-ahead.

## 3. Phased rollout

| Phase | Change | Effort | Payoff | Docs |
|---|---|---|---|---|
| **P0** | AR(1) residual band + persistence correction (Stage 1b) | ~hours | fixes near-future interval coverage immediately | [`03 §5`](03-statistical-statespace-ml.md) |
| **P1** | Solar-phase anchoring + ridge-to-climatology (Stage 1) | ~1 day | fixes biased/jumpy morning peak estimates | [`02 §3,§5`](02-diurnal-shape-models.md) |
| **P2** | Running-max Monte Carlo → `P(high = k)` per bin (Stage 4) | ~1 day | produces the *correct* traded distribution + collapse | [`05 §2`](05-uncertainty-and-order-statistics.md) |
| **P3** | Ingest NBM/LAMP station text; anchor T̂max to NWP prior (Stages 2, 6) | ~2–3 days | exogenous skill, esp. early-day; calibration harness | [`04 §4`](04-data-fusion-nwp.md), [`06`](06-data-sources.md) |
| **P4** | Online calibration (ACI/isotonic) + full proper-score backtest (Stages 5–6) | ~2 days | honest, market-calibrated probabilities | [`05 §3–4`](05-uncertainty-and-order-statistics.md) |
| **P5** *(opt)* | Kalman BSM replacing OLS fit; upwind-neighbor term | ~1 week | adaptive cycle, variance for free, spatial signal | [`03 §1`](03-statistical-statespace-ml.md), [`04 §5`](04-data-fusion-nwp.md) |

**P0–P2 are the high-leverage core** and require no new data feeds — they fix the mean, the interval,
and the distribution shape using only data already collected. P3+ add exogenous skill.

## 4. Memory & runtime budget (2 GB box)

Every stage is designed against the `lightsail-2gb-csv-readers` constraint:
- Stage 1/1b: same tiny normal-equations as today + a few extra scalars (φ, σ_a, β₀, solar params).
- Stage 2/3: a few scalars per station (μ₀, σ₀², neighbor weights, bias state) — NBM/LAMP are small
  ASCII pulls, **not** GRIB.
- Stage 4: O(bins) counts + O(1) per draw — no path storage.
- Stage 5: one scalar per threshold.
- **No full daily CSV reads anywhere.** Any HRRR comes via Open-Meteo JSON, never raw GRIB on-box.

## 5. What to keep from the current model

- The harmonic basis (correct physics).
- The exact OLS via Gauss–Jordan returning `(XᵀX)⁻¹` (now reused for ridge + leverage).
- The `max(observed, model)` floor — generalized into the `max(R_t, peak)` Monte-Carlo lock.
- The delta-logged snapshot/CSV scheme and per-local-day reset keyed on the contract date.

## 6. The one-sentence version

Keep the harmonic mean but **anchor its phase to the sun and shrink it toward climatology/NWP**,
**replace the iid band with an AR(1)/state-space variance**, and **compute the traded probabilities by
Monte-Carlo-ing the running maximum** (`final = max(running_max, peak)`) with a ±0.5° rounding
correction and an online calibration wrapper — verified with CRPS/Brier/PIT on the replayer.
