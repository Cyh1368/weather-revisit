## acts alone

- fix lint/syntax/import errors in scripts/check.sh output
- label or triage issues in docs/context/
- backtest refinements to forecast.py model parameters

## never dispatch as work

- anything under loop/memory/ — it is gitignored, so a worker can produce no
  tracked diff and the gate must fail it. loop.sh maintains STATE.md itself;
  triage regenerates FINDINGS.md. Never make it a work order.

## queues for me

- auth, payments, Kalshi account settings; any skill below "auto" tier
- any diff > 400 lines
- changes to live_dashboard.py, collector.py, or forecast.py entry/exit logic
- new trading rules or threshold changes
- standing goal violations

## wakes me up

- verify fails twice on the same item
- safeguard router swapped models mid-run
- daily budget breached
- anything requests a secret or Lightsail access
- a standing goal is VIOLATED
- backtest edge < minimum profitability threshold
