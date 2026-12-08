# Architecture

One live system, two hosts. Everything else in the repo is parked or research.

## Hosts

- **Lightsail** `ubuntu@52.208.3.202` (2 GB RAM), repo at `/home/ubuntu/weather-revisit`.
  pm2 processes: `weather-collector` (collector.py) and `weather-dashboard`
  (live_dashboard.py :8099). ARMED host: `data/AUTO_EXIT_ARMED` there makes
  auto-buy/auto-exit place real orders.
- **WSL dev box** (this machine): dry-run dashboard :8099 (`ensure_live.sh` +
  `sync_live.sh` pull the collector snapshot), replayer :8100.

## Data flow

```
fetch_madis.py / fetch_metar.py / fetch_ensemble.py   (sources)
        │
collector.py  — per-tick CSVs: data/*_YYYY-MM-DD.csv
        │
live_dashboard.py :8099
  ├─ build_payload()      model-vs-market per bin (calls forecast.py)
  ├─ auto-buy engine      disabled; latest experiment is lotto-tail YES plus guaranteed-win NO
  ├─ auto-exit engine     liquidation rules, 1-min sweep
  └─ HTML/JS frontend     one inline string at the bottom of the file
        │
kalshi_auth.py            signed Kalshi API client (creds in .env)
```

## Key modules

- `live_dashboard.py` (~3.6k lines): constants → payload build → auto-exit/auto-buy →
  frontend. Layout matters; the tune-auto-trade skill maps the constants.
- `forecast.py` — solar-anchored diurnal fit + AR(1) band + MC running-max high
  distribution; weather-aware (rain/fog caps via `fetch_metar.classify_wx`).
- `asos_temp.py` + `ingest_1min.py` — rolling-5-min settlement-faithful daily high
  (Kalshi settles on the NWS continuous max).
- `dashboard.py` — shared library + legacy hourly dashboard; live_dashboard imports it.
- `replayer.py` :8100 — rebuilds `live_dashboard.STATE` from CSVs, calls the same
  `build_payload`; `TickFile` is the byte-offset CSV indexer (memory-safe pattern).
- `peak_robustness.py` — edge-survival sweep. Does network I/O at import; never import it.

## Parked (do not modify unless asked)

`weather_trader.py`, `arb_scanner.py`, everything `poly_*`, `status_server.py`,
`nc_classic.py`, `weather_fair.py`, `opening_*`, `prelock_backtest.py`.

## Runtime state (gitignored)

`data/` — CSVs, snapshot.json, logs, ARMED marker. `data/history/` = archive synced
from Lightsail (`./scripts/fetch_data.sh --weather`); `data/replay/` = replayer input.
Root `*.out` files are process logs; `*:Zone.Identifier` is Windows noise.
