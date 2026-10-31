# Retrospective model-comparison pipeline

The first implementation lives in [`research/model_comparison.py`](../../../research/model_comparison.py). It is intentionally independent of `live_dashboard.py`.

Run it with:

```bash
python3 research/model_comparison.py \
  --data-root data/history \
  --output research/results/model_comparison.csv
```

It creates fixed local-time forecast cases, applies an as-of cutoff to the 5-minute observations, selects the latest ensemble snapshot available by that cutoff, and evaluates the daily high using a walk-forward training window. The initial model set is:

- running-max baseline;
- current harmonic forecast;
- EMOS-style calibrated ensemble peak forecast;
- ridge regression directly targeting the final high from ensemble features;
- a local-level Kalman bias correction to the harmonic high;
- equal-probability blend of harmonic and EMOS.

The current outcome label is explicitly a **settlement proxy**: the maximum available six-hour report for the station-day, falling back to the maximum 5-minute observation. It must be replaced or supplemented with the verified contract settlement before using results to make claims about market performance.

The output is case-level CSV with expected value, MAE, log score, CRPS, categorical Brier score, interval coverage, and interval width. It is designed to be extended with state-space, analog, and tree-based models that implement the same `fit(history)` / `predict(case)` interface.

This is a research evaluator, not an order simulator. Market quote joins, fees, fill constraints, and settlement-source validation remain separate concerns.
