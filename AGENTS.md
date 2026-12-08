This repository is about trading the Kalshi weather market. Currently, the goal is to develop a trading strategy that earns consistent profit on the Kalshi daily highest temperature market.

## Auto-trade candidate research

When reviewing auto-entry candidates or threshold performance, read
`data/auto_trade_candidates.jsonl`. The dashboard appends one
`auto_trade_candidate_snapshot` per sweep for every candidate that passes the
time, quote, model-stress, ensemble-direction, 75¢ side-price, and 4¢ robust-gap
gates before the active payoff floor is applied.

Each snapshot contains the complete entry inputs plus
`profit_threshold_pass` for the frozen 5¢, 10¢, and 15¢ after-fee maximum-profit
thresholds, `active_min_profit_cents`, and `active_trade_eligible`. Keep these
thresholds frozen for prospective comparison. Live claims, skips, and order
results remain in `data/auto_trade_decisions.jsonl`; candidate snapshots do not
prove that an order was submitted.

## Live dashboard startup

To run the dashboard, start it from the repository root with the project
virtualenv and bind it to loopback:

```sh
.venv/bin/python -u scripts/live_dashboard.py --host 127.0.0.1 --port 8099
```

Wait for the startup line `Running on http://127.0.0.1:8099` before reporting it
as ready, then verify that `http://127.0.0.1:8099/` returns HTTP 200. If startup
ends with `Operation not permitted` while binding the port, rerun the same
command with the environment's permission to bind a local listening port.
