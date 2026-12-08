# Task recipes

Each maps to a skill where one exists — prefer the skill.

## Change a trading rule / threshold / entry-exit criterion
Skill: `tune-auto-trade`. Edit constants in `live_dashboard.py` (with dated
why-comment) → `bash scripts/check.sh` → eyeball the criteria panel at
http://localhost:8099 → commit → deploy via `deploy-lightsail` skill.

## Deploy anything to the live box
Skill: `deploy-lightsail` (wraps `scripts/deploy_lightsail.sh`: commit-gated
deploy + pm2 restart + health check). Never scp files to the box.

## Post-mortem a trade / replay a past day
Skill: `replay-day`. Fetch data (`./scripts/fetch_data.sh --weather`), stage into
`data/replay/`, run `python3 scripts/replayer.py` (:8100), step to the tick in question.

## Model change (forecast.py)
Edit → `bash scripts/check.sh` → replay a known day (2026-06-29 is the canonical
hard case) and compare predicted vs settled highs → commit → deploy.

## Dashboard UI change
Edit the `HTML` string in `live_dashboard.py` → `check.sh` →
`python3 scripts/live_dashboard.py --port 8099` and eyeball the panel. Rule values must
render from constants, never hard-coded text.

## New data source / fetcher change
Follow `fetch_metar.py` shape: import-safe, per-item error handling, cadence
respectful of quotas (see GOTCHAS on Open-Meteo). Wire into `collector.py`.

## Research / backtest
Standalone script + dated writeup under `docs/research/strategy/` (see
`backtest_lowfreq.py` + `../research/strategy/STRATEGY_REVIEW_2026-07-06.md`). Reads from `data/history/`. Don't touch live
modules.

## Verify anything
`bash scripts/check.sh` — syntax + imports + unit tests. Done means: check.sh
passes, affected panel eyeballed, committed, deployed if it should be live.
