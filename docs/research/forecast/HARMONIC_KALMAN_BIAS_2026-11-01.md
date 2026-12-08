# Harmonic daily-high forecast with Kalman bias correction

Date: 2026-11-01  
Status: implemented in the local live dashboard; dry-run validated; not evidence for changing trade sizing or entry thresholds.

## Decision

Keep the solar-phase-pinned harmonic forecast as the structural intraday model. The live default is `FORECAST_MODEL = "harmonic"` in `live_dashboard.py`; `"harmonic-kalman-bias"` remains an experimental, selectable calibration path once sufficient recent data has accumulated. This preserves the pre-existing live forecast and trade behavior.

This is not a full state-space replacement for the temperature curve. The harmonic fit remains responsible for the within-day shape, weather adjustment, turnover logic, and running-max constraint. The Kalman layer learns a slowly changing additive error in the final daily high, widens/calibrates the daily-high probability distribution, and ramps the plotted correction from zero at the newest observation to its full value at the predicted peak.

## Question and motivating failure

The October 31 Austin entry is the motivating example. At the closest captured replay (2026-10-31 18:21:51 UTC, 13:21 CDT), the harmonic model predicted a 74.6°F high from a 73.4°F observed maximum. The archived 5-minute curve later reached 80.6°F. The selected NO contract eventually won because the final value stayed below the 81–82°F bin, but the forecast missed the remaining afternoon rise by about 6°F. A similarly placed bin would have been dangerous.

The issue is not that every city should use a different hard-coded plateau curve. A flat or asymmetric afternoon can arise from clouds, frontal timing, sea breeze, or a genuine plateau. A fixed alternative shape would trade one structural miss for another. The tested correction instead learns the realized high error from the same station and roughly the same time of day.

## Data and labels

The comparison script is `research/model_comparison.py`. It uses only files below `data/history/`:

| Input | Files | Use |
|---|---|---|
| Five-minute temperature observations | `temp5min_YYYY-MM-DD.csv` | Observations available at each as-of cutoff; running maximum; harmonic fit input. |
| Six-hour maximum observations | `sixmax_YYYY-MM-DD.csv` | Outcome proxy: maximum available `six_f` for a station-day. |
| Ensemble snapshots | `ensemble_history/*.jsonl` | Ensemble peak mean/spread for EMOS, ridge, and blend comparators. |

The label is intentionally a **settlement proxy**, not a verified contract settlement. The code uses `max(six_f)` for the station/day and falls back to the 5-minute maximum if no six-hour observations exist. This was appropriate for testing intraday temperature models, but it does not remove the known post-August-2026 Weather Company settlement-source distinction. It must not be interpreted as a direct trading-P&L backtest.

Each station-day generates as-of cases at 10:00, 12:00, and 14:00 station-local time. The script discards cases with fewer than six observations. A case contains only observations and ensemble snapshots timestamped at or before the cutoff; its label is read only after the prediction is formed.

## Models compared

1. **Running maximum:** predicts no further rise. Baseline only.
2. **Current harmonic:** `forecast.fit_and_predict`, including the solar-phase pin, weather levers, AR(1) residual behavior, and running-max Monte Carlo distribution.
3. **EMOS peak:** a calibrated normal model of ensemble peak temperature.
4. **NWP ridge high:** a small ridge regression of final high on ensemble mean/spread and current running maximum.
5. **Harmonic + Kalman bias:** harmonic high plus a local-level Kalman estimate of prior final-high residuals.
6. **Harmonic–EMOS blend:** equal-weight mixture of the harmonic and EMOS distributions.

For a station and lead bucket, define the historical residual on completed day `t` as:

```
e_t = final_high_t - harmonic_high_t
```

The bias state is a random walk. In the implementation, its process and observation variance are estimated from the available residuals:

```
x_t^- = x_(t-1)
P_t^- = P_(t-1) + q
K_t = P_t^- / (P_t^- + r)
x_t = x_t^- + K_t (e_t - x_t^-)
P_t = (1 - K_t) P_t^-
```

The live point prediction is `harmonic_high + x_t`. The live PMF is a rounded normal distribution centered on that corrected high, with standard deviation `sqrt(P_t + q + r)`, and all probability below the already observed daily maximum is transferred to that maximum. This preserves the physical fact that a final high cannot be lower than an observed high.

## Walk-forward procedure

The comparison is walk-forward, station-local, and lead-bucket-specific. For a case on date `D`, a model is fit only on cases for that station and lead bucket whose dates are before `D`. No future station-days are used. The selected report requires at least five earlier training days; this reduced the comparable sample to 108 scored cases per model.

Scores are calculated from each model's rounded-degree PMF:

- **MAE:** absolute error of the PMF mean in °F.
- **CRPS:** cumulative ranked probability score against the realized rounded high; lower is better.
- **Log score:** `-log(P(realized degree))`; lower is better.
- **Categorical Brier score:** squared-probability error over degree outcomes; lower is better.
- **80% coverage:** whether the outcome lies inside the 10th–90th percentile interval; nominal target is near 80%.
- **80% interval width:** the width of that 10th–90th percentile interval.

## Reproducible run

From the repository root:

```bash
.venv/bin/python research/model_comparison.py \
  --data-root data/history \
  --output /tmp/model_comparison_5.csv \
  --hours 10,12,14 \
  --min-train-days 5
```

Aggregate the case-level CSV:

```bash
.venv/bin/python - <<'PY'
import csv
rows = list(csv.DictReader(open('/tmp/model_comparison_5.csv')))
for model in sorted({row['model'] for row in rows}):
    group = [row for row in rows if row['model'] == model]
    mean = lambda key: sum(float(row[key]) for row in group) / len(group)
    print(model, len(group), round(mean('mae_f'), 3),
          round(mean('crps_f'), 3), round(mean('coverage_80'), 3))
PY
```

The output of that run on 2026-11-01 was:

| Model | Cases | MAE (°F) | CRPS | 80% coverage |
|---|---:|---:|---:|---:|
| Harmonic + Kalman bias | 108 | **1.978** | **1.454** | **0.843** |
| Harmonic–EMOS blend | 108 | 2.699 | 1.921 | 0.843 |
| EMOS peak | 108 | 2.564 | 1.992 | 0.769 |
| Current harmonic | 108 | 3.632 | 3.166 | 0.352 |
| NWP ridge high | 108 | 4.779 | 4.428 | 0.315 |
| Running maximum | 108 | 4.741 | 4.741 | 0.083 |

The Kalman correction reduced MAE by 1.65°F (45%) and CRPS by 1.71 (54%) relative to the current harmonic model on this retrospective proxy-label sample. Its calibrated interval coverage was near nominal while the harmonic model was severely under-covering.

## Live implementation

`forecast_calibration.py` provides the live calibration seam. It reads `forecasts_*.csv` and `sixmax_*.csv` files from `data/`, selecting one archived forecast nearest to each 10:00/12:00/14:00 local cutoff for each station-day. For the current station/time, it retains at most 30 completed prior days and requires at least five. If that evidence is unavailable, the configured Kalman mode fails safely back to the unmodified harmonic output and tags the model `+kalman-fallback`.

The live dashboard now appends one baseline-harmonic forecast snapshot per station per five-minute interval to `data/forecasts_YYYY-MM-DD.csv`. A snapshot contains the as-of timestamp, station, local settlement date, raw harmonic high, uncertainty, peak time, running maximum, observation count, and high distribution. Snapshot generation occurs after the forecast is computed and is placed on a bounded asynchronous writer queue: a full queue or write error drops the research record rather than delaying a chart, trade decision, or order. The existing `data/sixmax_YYYY-MM-DD.csv` persistence supplies the eventual proxy label. A future validation pass must still join verified Weather Company/Kalshi settlements before using calibration for trading.

The selected model is applied consistently to:

- the main dashboard payload;
- chart curve and 95% band;
- daily-high probability mass function used by model-vs-market rows;
- surfaced peak-time sweep distributions used by auto-trade gating; and
- `/api/forecast` inspection output.

The recorded model metadata includes the correction, standard deviation, number of historical days, and local lead bucket. No auto-trade payoff or robust-gap threshold was changed. Candidate snapshots continue to carry the frozen 5¢, 10¢, and 15¢ prospective threshold fields.

## Validation and limitations

Run the focused checks:

```bash
.venv/bin/python scripts/test_kalman_bias.py
.venv/bin/python scripts/test_model_comparison.py
.venv/bin/python scripts/test_forecast_probabilities.py
.venv/bin/python scripts/test_auto_trade.py
```

The new tests verify that future records cannot leak into an estimate, the correction moves the chart/point forecast/PMF together, the PMF remains normalized and respects the running maximum, and changing `FORECAST_MODEL` to `harmonic` is a true escape hatch.

Limitations remain material: the data sample is small; the label is a six-hour proxy rather than final Weather Company settlement; the 10/12/14 lead buckets are coarse; and the correction estimates a final-high bias rather than modelling every physical plateau. Treat this as a monitored calibration improvement. Re-run the comparison as more post-transition, verified settlement data accumulates before changing trade thresholds, stake sizes, or deploying to a host that can place orders.
