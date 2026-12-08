# Replay-input audit for intraday temperature curves

Date: 2026-11-04
Status: research finding; no trade-rule change.

## Conclusion

The six cited Nov. 4 trades can be replayed exactly from their immutable
`auto_trade_replays.jsonl` records, but the ordinary `forecasts_*.csv` archive
cannot recreate a *curve* after the fact.  It contains the daily-high point
forecast and PMF, not the plotted `line`, `band`, fitted inputs, residual state,
or weather adjustment.  Therefore a curve experiment must use the saved replay
record when one exists and must begin recording a complete curve/input snapshot
for every five-minute forecast going forward.

The appropriate near-term challenger is **not** an average of recent raw daily
curves as a replacement.  Raw curve averages confound different daily levels,
amplitudes, clouds, frontal regimes, and peak times; the local archive also has
only a few recent comparable days.  Use a shape/analog model as a *probabilistic
component*: normalize each completed station-day by level and amplitude, retain
only analogs selected using information known at the cutoff (current partial
curve, ensemble peak/spread and weather), align them on local solar/peak time,
and blend their future-path distribution with the existing pinned harmonic and
calibrated ensemble.  This is live-safe once the inputs are archived.

## What was actually available at the six decisions

Each of the listed trades has an `auto_trade_replay_snapshot` with the candidate,
the as-of time, the station's 5-minute MADIS history, hourly METAR and six-hour
maximum observations, present weather, raw ensemble payload, quotes, and
`forecast_at_trade` ([snapshot construction](../../../scripts/live_dashboard.py#L1091-L1126)).
The six replay records contain a 31-point forecast line and between 122 and 142
pre-decision five-minute observations.  Their recorded line endpoints confirm
the visual symptom: for example, at the captured trade time the line falls from
78.1 to 76.72 F in Miami, 51.8 to 49.76 F in Seattle, and 64.4 to 62.92 F in
San Francisco, despite the later observations continuing to warm.  These are
audit observations, not reconstructed forecasts.

| Ticker | replay captured (UTC) | stored forecast high (F) | stored 95% half-width (F) | stored curve endpoint change (F) |
|---|---|---:|---:|---:|
| `KXHIGHPHIL-26NOV04-B76.5` | 16:00:10 | 70.9 | 1.4 | 68.00 -> 66.86 |
| `KXHIGHTBOS-26NOV04-T77` | 16:00:11 | 74.4 | 1.4 | 70.00 -> 71.02 |
| `KXHIGHMIA-26NOV04-B85.5` | 16:58:41 | 78.8 | 4.1 | 78.10 -> 76.72 |
| `KXHIGHDEN-26NOV04-B56.5` | 18:29:49 | 51.9 | 1.7 | 50.00 -> 50.21 |
| `KXHIGHTSEA-26NOV04-B57.5` | 19:34:00 | 51.8 | 1.6 | 51.80 -> 49.76 |
| `KXHIGHTSFO-26NOV04-B69.5` | 19:57:54 | 64.4 | 1.4 | 64.40 -> 62.92 |

For the two remaining examples, Philadelphia and Boston, the same snapshots
provide the exact decision-time curve.  The candidate ledger is useful for
prospective threshold comparisons, but it does **not** itself prove an order or
preserve the detailed curve; its gate-specific role is documented in
[`AGENTS.md`](../../../AGENTS.md).

## Why the current archive is insufficient for a curve backtest

The best-effort five-minute forecast archive writes only timestamp, station,
event date, point high, interval width, peak time, model name, running maximum,
observation count, and `high_dist_json`
([fields](../../../scripts/live_dashboard.py#L432-L461)).  It deliberately records the
raw pre-Kalman harmonic forecast, which is right for an unbiased calibration
target, but omits `line`, `band`, residual AR state, fit-window timestamps and
half-widths, `wx_state`, peak configuration, ensemble issue/receipt time and
the raw model version/configuration.  Its queue is also best-effort and may drop
records under load ([queue behavior](../../../scripts/live_dashboard.py#L464-L485)).

The history viewer first uses the immutable replay curve when present; otherwise
it chooses the latest archived forecast at or before the trade time
([selection](../../../scripts/history-viz.py#L126-L147),
[replay precedence](../../../scripts/history-viz.py#L223-L252)).  That fallback is
correct for a scalar high, but it cannot reproduce the purple curve because the
CSV has no curve.  Re-running today's code from temperature readings would be a
*counterfactual model run*, not a reproduction: the forecast function includes
random Monte Carlo paths and receives optional weather/peak/measurement-width
arguments ([function contract](../../../scripts/forecast.py#L108-L145)).

## Recommended evaluation data contract

For every station forecast tick (not only candidates or orders), append an
immutable, versioned record before any order decision.  It should include:

- `asof` and source receipt timestamps; the full, deduplicated observations
  and each observation's source/measurement half-width;
- exact `line`, `band`, fitted coefficients/residual state, running maximum,
  `high_dist`, RNG seed or deterministic simulation version, and fit/feature
  configuration;
- ensemble members/curve, issue time and receipt time; weather observations and
  their timestamps; and the station-local day/peak configuration;
- an eventual source-matched settlement plus a separate observed future curve.

Keep the existing light CSV as a convenience index, but use JSONL snapshots for
the curve evaluator.  The existing trade replay schema is already a practical
template and proves the approach works for submitted orders.

At each as-of time score the *future* segment only: point RMSE/MAE at 15-,
30-, 60-, 120-minute horizons; path MAE and continuity at the join; final-high
MAE; CRPS/log score/Brier for the daily-high PMF; and 50/80/95% coverage.  Split
by station, local lead time, and weather regime.  All training and analog
selection must use days strictly before the event date; market settlement must
be source-matched rather than inferred from a later observation.  The existing
research comparator already demonstrates the correct as-of filter and
station/lead-time rolling origin design
([input filtering](../../../research/model_comparison.py#L118-L177),
[walk-forward restriction](../../../research/model_comparison.py#L383-L401)),
but currently evaluates only a final-high proxy.

## Model direction and live feasibility

The existing model has a physically meaningful phase pin and a persistence
term, but it can still make an abrupt downward join because the central future
path is the fitted harmonic plus a decaying last residual
([curve construction](../../../scripts/forecast.py#L346-L355)).  A curve challenger
should impose a continuity/derivative constraint at the last observation and
produce its forecast horizon from an ensemble of complete future paths.

Use three components, all frozen before a test date:

1. **Pinned local model:** retain the current harmonic as a baseline, not as a
   truth source.
2. **Normalized analog-path ensemble:** for a candidate station day, normalize
   historical curves by their current level and pre-cutoff scale, select nearest
   prior station-days using *only* the partial curve, forecast ensemble and
   current weather, then restore today's level and amplitude.  Align by local
   solar time or by a peak predicted by the ensemble—not the realized peak.
   Start each analog future with a taper that exactly meets the final current
   observation, avoiding a non-physical discontinuity.
3. **Calibrated ensemble-high component:** continue the station/lead-time
   calibration of the independent ensemble.  It supplies information that a
   same-station morning arc cannot identify.

Blend the simulated paths/PMFs by rolling-origin-calibrated weights; never
blend only their point highs.  Then apply the running maximum and settlement
rounding exactly as production does.  This maintains live feasibility: lookup
is bounded to a small per-station archive and simulation is the same small
Monte Carlo already used in `forecast.py`.

Do not call this model optimal until it wins the locked, source-matched,
time-ordered scorecard.  Current historical evidence favors correcting the
harmonic high with station-and-lead Kalman calibration (108 proxy cases: MAE
1.978 F versus 3.632 F for the harmonic), but that result is a final-high proxy,
not a test of intraday curve shape or a trading result
([method and limitation](HARMONIC_KALMAN_BIAS_2026-11-01.md#L59-L70),
[reported run](HARMONIC_KALMAN_BIAS_2026-11-01.md#L98-L115)).  It is therefore a
baseline component, not evidence to enable additional trading.

## Implemented path experiment and measured result

The replay-specific recommendation above is now implemented as the
`harmonic-analog-blend` live model.  It is deliberately a path blend, not a
point-high correction:

- [`temperature_shape.py`](../../../scripts/temperature_shape.py) loads only completed
  `temp5min_<date>.csv` files whose date precedes the live event date.  This is
  enforced in code, rather than relying on the caller to avoid look-ahead.
- It ranks up to seven station-local analog days by normalized shape MSE over
  the current observed path, shifts each to the latest observed temperature,
  and treats disagreement among analogs as additional forecast uncertainty.
- [`live_dashboard.py`](../../../scripts/live_dashboard.py) retains the raw harmonic
  snapshot for calibration, then uses a 75% analog / 25% harmonic path only for
  the selected live forecast and its peak-sweep PMFs.  With fewer than three
  analog days, it returns the untouched harmonic forecast.

Run the reproducible curve scorecard with:

```bash
.venv/bin/python research/retrospective_curve_evaluation.py
```

It reconstructs the **stored** entry-time line from each replay, then scores
only later 5-minute observations through the original five-hour chart horizon.
On the 27 replay curves that have such observations, mean future-path MAE is:

| Model | MAE (°F) |
|---|---:|
| Stored harmonic | 2.408 |
| Analog path alone | 1.644 |
| 75% analog / 25% harmonic hybrid | **1.572** |

The blend weight was selected before examining Nov. 4: on the 17 earlier replay
curves, MAE was 1.565°F at 75% analog, compared with 1.821°F at 50% and 1.642°F
at 100%.  On the ten Nov. 4 curves, it then scored 1.585°F, versus 2.130°F for
the stored harmonic.  This is a path-temperature score, not a settlement or
P&L claim; it is the relevant first guardrail for the curve failure described
in this report.

For the six highlighted entries, the generated CSV
`results/replays/retrospective_curve_evaluation.csv` contains the exact
case-level score and high comparison.  The hybrid reduces path MAE materially
for Philadelphia (2.74 to 0.98°F), Denver (2.71 to 0.76°F), Seattle (4.18 to
2.20°F), and San Francisco (1.36 to 0.64°F); it is neutral in Boston and only
slightly improves Miami (3.88 to 3.61°F).  That explicit failure accounting is
why the model carries analog-path dispersion into its probability distribution
instead of interpreting the smooth average as confidence.
