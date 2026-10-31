# Agent guidance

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
