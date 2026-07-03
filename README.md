# weather-revisit — Kalshi weather settlement-lag trader

> **Status (2026-07): the strategies described in this README are PARKED.**
> The active system is the model-vs-market live dashboard — `live_dashboard.py`
> (dashboard + MADIS/METAR collectors + auto-buy/auto-exit engines, port 8099)
> with `collector.py` running on the Lightsail box and `forecast.py` as the
> model. See [`CLAUDE.md`](CLAUDE.md) for the operational map (commands,
> deployment, gotchas) and `FORECAST_MODEL.md` / `MONTE_CARLO_HIGH_DIST.md` for
> the model. Everything below documents the earlier settlement-lag and arb
> strategies, kept runnable for reference.

An automated, **deterministic-edge** trader for Kalshi daily temperature markets
(`KXHIGH<CITY>`, `KXLOWT<CITY>`), plus a live status dashboard.

It does **not** forecast the weather. It exploits a **settlement lag**: Kalshi temperature
buckets settle on the **NWS Climatological Report (Daily)** — the day's max/min in whole °F.
Because the official daily max is always ≥ the rounded hourly METAR max (it catches peaks
between obs and rounds up), once realized observations cross a bucket boundary the outcome is
**guaranteed**:

- **DEAD** — high already exceeded the bucket top ⇒ guaranteed **NO** (own NO).
- **LOCKED-YES** — an "X or above" bucket the high already hit ⇒ guaranteed **YES** (own YES).

When such a contract is still buyable below 100¢, that residual is risk-free edge. The bot
buys **one contract** per opportunity and holds to settlement. Validated: 0 dangerous
settlements in 147 city-days. See [`SETTLEMENT_LAG_STRATEGY.md`](SETTLEMENT_LAG_STRATEGY.md)
for the full research, backtest, and findings.

## Components

### Settlement-lag trader (Strategy 1 — parked)
| File | Role |
|---|---|
| `weather_trader.py` | Live trader: poll real-time METAR → find guaranteed locks → buy 1 contract when net-of-fee > 0 |
| `status_server.py` | Flask dashboard (default port 8097); JSON API + in-place DOM polling (no flicker) |
| `kalshi_auth.py` | Authenticated Kalshi PROD client (RSA-PSS request signing) |
| `weather_fair.py` | The parked forecast engine (kept for reference; not used in production) |
| `paper_logger.py` | Earlier read-only opportunity logger (superseded by the trader) |

Generated at runtime (gitignored): `events.jsonl` (forensic log), `state.json` (snapshot),
`trades.json` (trades + settlement P&L).

### Cross-bucket arbitrage scanner (Strategy 2 — parked)
| File | Role |
|---|---|
| `arb_scanner.py` | Scans all temp series every 10s for BUY_ALL / SELL_ALL arb; executes when net-after-fee > threshold |
| `arb_server.py` | Flask dashboard (default port 8098) with heatmap history and fee-adjusted P&L |

Generated at runtime (gitignored): `arb_state.json`, `arb_log.jsonl`, `arb_trades.jsonl`.

See [`ARB_SCANNER.md`](ARB_SCANNER.md) for full documentation of the arbitrage strategy, fee model, execution risks, and lessons from live testing.

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install requests cryptography flask
cp .env.example .env      # then fill in KALSHI_API_KEY + KALSHI_PRIVATE_KEY
```

## Run

```bash
# dashboard → http://localhost:8097
python3 status_server.py --port 8097

# trader: DRY-RUN by default (logs intentions, places nothing)
python3 weather_trader.py

# ARMED — places real 1-contract orders:
python3 weather_trader.py --live
#   options: --interval 30  --margin 1  --maxprice 99  --once
```

## Safety

- Default **dry-run**; `--live` required to place orders.
- **1 contract per ticker, ever** (dedup on filled trades).
- Only acts on locks with **≥1°F margin** (bad-tick guard); fill-or-kill orders (no resting risk).
- Every decision and observation is logged to `events.jsonl`.

> Expect long stretches of **zero trades** — the edge is rare and the market usually
> self-corrects within ~1 minute. That is normal.

## Deployment (pm2)

```bash
pm2 start "python3 status_server.py --port 8097" --name weather-dash --cwd $PWD --interpreter none
pm2 start "python3 weather_trader.py --live"     --name weather-trader --cwd $PWD --interpreter none
pm2 save
```
(Use the venv's python, e.g. `.venv/bin/python3`, as the command.)
