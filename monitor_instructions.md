# DEPRECATED (2026-07) — do not follow these instructions

> This file monitored the old settlement-lag bot (`weather_trader.py`), which is
> **parked and not running**. The live system is `live_dashboard.py` +
> `collector.py` on Lightsail — see `CLAUDE.md`. Kept for historical reference only.

You are monitoring a live trading bot. Below is everything you need.

## What the bot is

A Kalshi prediction-market bot at /home/chengyou1368/weather-revisit/. It exploits a settlement-lag edge on daily temperature markets: Kalshi
temperature buckets settle on the next-day NWS Climatological Report (the day's official max/min in whole °F). The official daily max is always ≥
the rounded hourly METAR max, and the official min always ≤ the observed min. So once real-time observations have already exceeded a bucket (or
hit an "X or above" threshold), that bucket's outcome is deterministically locked before the market reprices. The bot buys 1 contract per such
locked-but-still-cheap bucket and holds to settlement. Every fill is a guaranteed win — the only risk is bad data or operational failure.

## Key files:
- weather_trader.py — the trader loop. Runs --once (single tick) or continuously (default 60s interval here). --live arms real orders; without it,
DRY-RUN (logs intended trades, places nothing).
- status_server.py — Flask dashboard on http://localhost:8097 (JSON at /api/state).
- state.json — latest snapshot (overwritten each tick).
- events.jsonl — append-only event log.
- trades.json — per-ticker trade records (dedup: 1 contract per ticker ever).

It monitors 29 series across ~24 US cities (high + low temp), 4 time zones.

## How to check health (run these)

cd /home/chengyou1368/weather-revisit
ps aux | grep -E "[w]eather_trader|[s]tatus_server"        # both should be running, exactly ONE trader
tail -5 trader_monitor.out                                  # recent tick lines
python3 -c "import json,datetime as d; s=json.load(open('state.json')); \
print('mode',s['mode'],'tick',s['tick'],'updated',s['updated']); \
print('markets',len(s['monitored']),'errors',s['errors']); \
print('stations',len(s['stations']),'/29')"
curl -s -o /dev/null -w 'dashboard %{http_code}\n' http://localhost:8097/

## What is EXPECTED (healthy state)

- Each tick prints: tick N mode=DRY markets=348 locked=L fired=F bal=$X trades_total=T.
- markets ≈ 348 (29 series × ~6 buckets × 2 open days). It's fine if it drifts ±a few as days roll.
- state.json updated timestamp is within ~2 minutes of now (ticks are 60s). If it's stale, the trader has hung or died.
- stations resolved = 29 / 29, and errors = [].
- locked count is time-of-day dependent and should grow during afternoon UTC:
  - High-temp locks form ~16:00–23:00 UTC (noon–4pm across Eastern→Pacific). Expect locked to climb through this window.
  - Low-temp locks form ~07:00–15:00 UTC (overnight→dawn).
  - By late evening UTC the market has fully repriced locks to 100¢ — so a high locked with fired=0 is NORMAL; most locks sit at 100¢ with no
edge.
- fired = number of trades placed this tick. Usually 0. It only fires when a locked bucket is still buyable below 99¢ with positive net — i.e.,
the bot beat the market makers to the lag. Fires are the good event, not an error. In DRY mode a fire writes a DRY_RUN record to trades.json and
prints DRY would buy ....

## What to WATCH FOR (problems)

### Report immediately if you see any of these:

1. Stale snapshot — state.json updated older than ~3 min, or trader_monitor.out stops growing. The loop hung. Check for tick_fatal in
events.jsonl.
2. Two trader processes — there must be exactly one weather_trader.py. Duplicates corrupt state.json/trades.json (they share files). Kill the
extra by PID.
3. Non-empty errors array in state.json, or these event types in events.jsonl (grep type events.jsonl):
  - metar_error — aviationweather.gov fetch failed (API down/rate-limit). Transient is OK; persistent across many ticks → obs feed is broken, no
locks can form.
  - markets_error / balance_error — Kalshi API/auth failure. Persistent → check credentials in .env and Kalshi status.
  - reconcile_error — couldn't fetch a market to check settlement.
  - order_error / order_unfilled — only in --live. order_unfilled (FOK, liquidity vanished) is benign, retries next tick. order_error means an
order was rejected — investigate.
  - tick_fatal — the whole tick crashed. Bad.
4. markets drops to ~0 or far below 348 — Kalshi stopped returning markets, or series tickers changed. Worth flagging.
5. stations < 29 — one or more weather stations stopped reporting; those cities go dark (can't lock).
6. Dashboard not 200 or shows ● POLL STALLED — the server died or can't read state.json.
7. In --live: balance dropping toward $0 — capital exhaustion. Each fill costs ≤ ~$1; positions return $1+profit at next-day settlement. If bal
trends down without settlements catching up, flag it. (Recommended funding ~$100.)
8. A settled trade with won=false in trades.json — this should NEVER happen (the edge is supposed to be risk-free). If pnl_cents is negative on a
settled trade, that's a strategy-breaking event — flag it loudly and capture the ticker.

### Confirm the mode

Check state.json mode: "DRY-RUN" = no real orders; "LIVE" = real money. Make sure it matches what the operator intended before trusting
fired/balance behavior.

## How to report

Make a "monitor_claude_log.txt" to record every detail of your monitoring, with timestamps.

Every ~30 min (or on any anomaly): one line with mode, last tick #, snapshot age, markets count, locked count, fired/total trades, balance, and
any errors. Escalate the moment you hit any "watch for" item — especially a losing settled trade, a dead loop, or live balance exhaustion.
