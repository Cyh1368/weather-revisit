# weather-revisit — Kalshi daily-temperature trading

Model-vs-market trading on Kalshi daily-high temperature markets (`KXHIGH*`).
The **live system** is `live_dashboard.py` (dashboard + data collectors + auto-buy/auto-exit
engines) fed by `collector.py` on a Lightsail box. Two older strategies (settlement-lag
`weather_trader.py`, arb `arb_scanner.py`) and everything `poly_*` are **parked — do not
modify them unless explicitly asked**. The README documents the live system's methodology
(model, robustness screens, entry/exit engines); this file is the operational map.

## Commands

```bash
bash scripts/check.sh                       # THE verification loop: syntax + imports + tests
python3 test_asos_temp.py                   # unit tests alone (plain python — no pytest here)
python3 live_dashboard.py --port 8099       # run the dashboard locally (dry-run, no orders)
python3 replayer.py                         # replay a past day at :8100 (needs data/replay/)
./fetch_data.sh --weather                   # rsync Lightsail data/ -> data/history/
bash scripts/deploy_lightsail.sh            # commit-gated deploy + pm2 restart + health check
```

Dependencies: system `python3` with `requests`, `cryptography`, `flask` (already installed;
no venv on this machine). Kalshi credentials come from `.env` (see `.env.example`).
Local Python is 3.14; the Lightsail box runs 3.12 — don't use 3.13+-only syntax.

## Architecture (two hosts)

- **Lightsail** `ubuntu@52.208.3.202` (2 GB RAM), repo at `/home/ubuntu/weather-revisit`,
  pm2: `weather-collector` (collector.py, writes `data/*_YYYY-MM-DD.csv` per tick) and
  `weather-dashboard` (live_dashboard.py on :8099). **This is the ARMED host** — the
  `data/AUTO_EXIT_ARMED` marker there makes auto-buy/auto-exit place real orders.
- **This machine (WSL)** — development + a local dry-run dashboard on :8099
  (`ensure_live.sh` watchdog + `sync_live.sh` pull the collector snapshot); replayer on :8100.

Key modules: `live_dashboard.py` (3.6k lines: constants → payload build → auto-exit/auto-buy
→ HTML/JS frontend in one string), `forecast.py` (solar-anchored diurnal fit + MC high
distribution), `asos_temp.py` (rolling-5-min settlement-faithful daily high), `dashboard.py`
(shared library + legacy hourly dashboard; live_dashboard imports it), `fetch_madis.py` /
`fetch_metar.py` / `fetch_ensemble.py` (data sources), `kalshi_auth.py` (signed API client),
`replayer.py` (rebuilds live_dashboard.STATE from CSVs, calls the same `build_payload`).

## Recurring procedures — use the skills

- **Deploying any change to the live box** → skill `deploy-lightsail`
  (wraps `scripts/deploy_lightsail.sh`; never scp files to the box).
- **Replaying / post-morteming a past day or trade** → skill `replay-day`.
- **Changing auto-buy/auto-exit rules, thresholds, or entry/exit criteria** → skill
  `tune-auto-trade` (where the constants and rule evaluators live, and the conventions).

## Gotchas (each of these has burned us)

- **2 GB box**: never make dashboard/collector code read a full daily CSV into memory —
  it OOM-thrashes and kills SSH. Stream, tail, or index by byte offset (see
  `replayer.TickFile`).
- **Arming**: live orders fire only where `data/AUTO_EXIT_ARMED` exists or
  `AUTO_EXIT_ARMED=1`. Never create the marker locally — two armed hosts double-submit
  liquidations. It is evaluated once at startup.
- **Imports must stay side-effect-free**: `live_dashboard` starts its threads only under
  `__main__` (`start_background()`); `replayer` and `scripts/check.sh` import it and rely
  on that. Exception: `peak_robustness.py` does network I/O at import — never import it.
- **Settlement ≠ our samples**: Kalshi settles on the NWS continuous max, which can exceed
  our sampled max by ~1°F, and MADIS delivers whole-°C temps (reads ~1 bin low). The
  half-width constants (`MADIS_HW_F`, `METAR_HW_F`) and synth-margin bars encode this —
  do not "simplify" them. Background: `QUANTIZATION_FINDINGS.md`.
- **Open-Meteo ensemble quota**: the fetch cadence in `fetch_ensemble.py` is tuned to stay
  under the free daily 429 quota. Don't shorten it (paid bypass: `OPEN_METEO_KEY`).
- **`data/` is gitignored runtime state** (CSVs, snapshot.json, logs, the ARMED marker).
  `data/history/` = archive synced from Lightsail; `data/replay/` = replayer input.
- **Generated `.out` files** in the repo root are process logs, not code. `*:Zone.Identifier`
  files are Windows metadata noise.

## Conventions

- Commit messages: `area: what changed` (see `git log`), e.g. `auto-exit: …`, `positions UI: …`.
- Every trading constant carries a comment saying **why**, usually with the dated incident
  that motivated it. When you change one, update the comment the same way (date + reason).
- The dashboard frontend is inline HTML/JS inside `live_dashboard.py`'s `HTML` string; the
  auto-trade criteria panel renders from the live constants — never hard-code rule values
  into UI text.
- Research writeups are top-level `*.md` (e.g. `TRADE_REVIEW_2026-06-29.md`,
  `MONTE_CARLO_HIGH_DIST.md`); `recent-weather-forecast/` is the forecasting deep-dive.
  `WEATHER.md`, `POLYMARKET_STRATEGY.md`, `monitor_instructions.md` are historical/parked.

## Definition of done

1. `bash scripts/check.sh` passes.
2. For dashboard/model changes: load http://localhost:8099 (or replay a day) and eyeball
   the affected panel.
3. Commit; deploy with the `deploy-lightsail` skill if it should go live. A change that
   only exists on this machine does not affect trading.
