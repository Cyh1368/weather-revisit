# Archive

- `legacy/` contains the parked Kalshi settlement-lag and arbitrage tools,
  the Polymarket experiments, and their companion utilities.
- `backtests/` contains historical daily-high backtests and one-off analysis scripts.
- `docs/` and `notes/` contain historical instructions and working notes.

Run historical backtests from the repository root with the project virtualenv
and the repository root on the import path. For example:

```sh
PYTHONPATH=scripts .venv/bin/python archive/backtests/backtest_lotto_live.py
```

Historical inputs live under `data/` and research outputs live under `results/`.
