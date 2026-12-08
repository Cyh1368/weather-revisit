---
name: replay-day
description: Reconstruct the live dashboard exactly as it looked at any past moment, with no look-ahead, using the replayer on port 8100. Use this for any trade post-mortem or historical question — "why did we buy/sell X on <date>", "what did the model show at 3pm", "replay <date>", "review yesterday's trades", investigating an auto-buy/auto-exit decision, or validating a rule change against a past day. Also covers fetching the day's data from Lightsail first.
---

# Replay a past day

`replayer.py` rebuilds `live_dashboard.STATE` from that day's persisted CSVs
clamped to `ts <= T` and calls the real `build_payload(now=T)` — same forecast,
same Monte-Carlo high distribution, same surfaced-opportunity sweep as the live
dashboard, only the clock rolled back.

## Steps

1. Get the day's data locally (skip if `data/history/prices_<DATE>.csv` exists):

   ```bash
   ./scripts/fetch_data.sh --weather
   ```

   Expect an rsync transfer and a final list of archive days including your
   date. Failure: ssh/rsync errors mean the Lightsail box is unreachable — see
   the deploy-lightsail skill's SSH-timeout note.

2. Stage + serve:

   ```bash
   scripts/replay_day.sh 2026-06-29        # <- your date; serves :8100, Ctrl-C stops
   ```

   Expect `staged prices_... temp5min_...` lines then
   `Starting replayer for <date> at http://localhost:8100`.
   Run it in the background if you need the shell. `--no-serve` stages only.

3. Open http://localhost:8100 — a time slider + transport bar is injected at the
   top; drag to any tick. For programmatic queries, hit
   `http://localhost:8100/api/data?at=<unix-epoch>` (same JSON the live
   dashboard serves).

## For trade post-mortems, also pull the decision logs

The replay shows what the model/market looked like; the actual decisions are in
(all under `data/history/` after step 1):

- `auto_exit_log.jsonl` — every auto-buy/auto-exit evaluation, trigger, order and
  result (`buy_signal`, `exit_trigger`, `liquidate_*` events, with the `ctx`
  counterfactual snapshot at trigger time). Filter by date + ticker with grep.
- `portfolio_history/` — hourly + on-change snapshots of the Kalshi portfolio.
- Prior write-up format to follow: `TRADE_REVIEW_2026-06-29.md` in the repo root.

## Known replay gaps (expected, not bugs)

- Ensemble overlay/table is empty for days before ensemble persistence — the
  peak pin falls back to the static per-station prior.
- Present-weather (rain/fog) was not persisted on older days, so the fit runs
  as a dry day.
- Prices exist only while the collector was up; gaps in the slider are data
  gaps, not replayer bugs.

## Failure modes

- `No prices_*.csv in data/replay` — step 2 wasn't run or the date is missing
  from `data/history/`; rerun step 1 and check the printed day list.
- Port 8100 already in use — a previous replayer is running:
  `pkill -f replayer.py` and rerun.
- Multiple days staged: the replayer picks `REPLAY_DATE` from the environment
  (the script sets it), so stale files from other days in `data/replay/` are
  harmless.
