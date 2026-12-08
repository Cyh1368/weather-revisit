# Repository guide and handoff

## Purpose and current state

This repository contains several experiments around weather-market trading. The
maintained system is the Kalshi daily-high temperature dashboard and data
pipeline, not a currently enabled trading bot. `live_dashboard.py` has both
automatic entry and automatic exit disabled as of 2026-07-10. A developer must
make an explicit reviewed decision before enabling either switch or creating an
arming marker.

The active implementation remains at the repository root because its modules
import one another directly and share a root `data/` runtime directory. Moving
those files into a Python package would be a separate behavior-affecting
refactor, not cleanup. Research documentation and the self-contained hourly
NYC experiment have been grouped away from the root.

## Timeline of previous attempts

| Date | Attempt | Outcome / durable lesson |
| --- | --- | --- |
| 2026-06-24 | Kalshi settlement-lag trader (`weather_trader.py`) | Found a deterministic lock edge after observations cross a boundary, but it was rare and usually corrected within a minute. Parked; source and findings are retained. |
| 2026-06-24 | Polymarket weather settlement-lag implementation (`poly_*`) | Parallel implementation and collector were built. It is parked and documented in `archive/docs/`. |
| 2026-06-24 | Survey of other Kalshi settlement-lag markets | No comparable scalable edge was found outside weather. |
| 2026-06-25 | Cross-bucket Kalshi arbitrage (`arb_scanner.py`) | Mathematical arb exists in principle, but fees and non-atomic fills destroyed thin apparent profits. Parked. |
| 2026-06-25–27 | Collector, dashboard, forecast fair-value prototype | Naive ensemble/forecast edges were rejected: station bias and realized observations beat the model. |
| 2026-06-27–07-05 | Daily-high model-vs-market system | Built MADIS/METAR/6-hour-max ingestion, solar-anchored diurnal model, AR(1) uncertainty, Monte Carlo daily-high distribution, ensemble peak timing, replay, portfolio views, and exit machinery. |
| 2026-06-29 | Loss review | Identified continuous-max settlement and observation quantization as critical. Added measurement bands, safer peak handling, magnitude sweeps, and conservative exits. |
| 2026-06-30–07-02 | Automated NO model-edge entries and exits | Implemented and repeatedly hardened, but corrected research later showed the NO entry leg lost at every tested threshold. It was removed. |
| 2026-07-03 | Guaranteed-win NO path | Implemented a distinct model-free trade when fresh observations make a bin impossible. It is still present but globally disabled with auto-buy. |
| 2026-07-06–10 | Lotto-tail YES research and rollout | Backtests favored rare convex YES positions supported by worst-case model and ensemble gates. A gate was initially a no-op, then fixed and re-tested. Auto-trading was subsequently paused for manual trading. |
| 2026-07-07 | Hourly NYC research module | Built a dry-run nowcasting prototype for `KXTEMPNYCH`; key settlement mapping and liquidity remain unvalidated. |
| 2026-07-12 | Agent-loop harness | Added `loop/` orchestration and standing-goal machinery; it is process infrastructure, not trading logic. |

## Repository layout

| Location | Status | Contents |
| --- | --- | --- |
| Root `*.py` | Maintained daily-high system | `live_dashboard.py`, `collector.py`, `forecast.py`, fetchers, replay, auth, and tests. See `docs/context/ARCHITECTURE.md`. |
| `scripts/` | Maintained | Check, replay, and deployment entry points. |
| `docs/context/` | Maintained | Architecture, decisions, constraints, conventions, task recipes, durable memory. |
| `docs/research/forecast/` | Historical evidence, still relevant | Quantization, forecast, Monte Carlo, ensemble, and peak-timing work. |
| `docs/research/strategy/` | Historical evidence | Strategy reviews, trade review, settlement-lag and arbitrage documentation. |
| `docs/research/intraday-weather/` | Research backlog | Longer model-design dossier. |
| `research/hourly-nyc/` | Isolated experiment | Dry-run hourly NYC nowcast; no order placement. |
| `archive/` | Archive | Parked trading tools, backtests, and historical notes. |
| `results/` | Research outputs | Backtest results, replay outputs, reports, and plots. |
| `data/`, root `*.json*`, `*.out`, `logs/` | Runtime evidence, gitignored | Local/live snapshots, archives, logs, and state. Preserve unless a specifically scoped retention decision is made. |
| `loop/` | Agent-process infrastructure | Harness code is tracked; its mutable memory and work orders are intentionally ignored. |

## What is available

- A replayable daily-high pipeline: data collection, forecast, market quotes,
  payload construction, dashboard, and replay reuse the same core computation.
- Historical replay inputs under `data/replay/` and selected live archives under
  `data/` (both intentionally gitignored because they are runtime data).
- A plain-Python verification entry point: `bash scripts/check.sh`.
- Settlement-faithful five-minute aggregation tests in `test_asos_temp.py`.
- Dated post-mortems and backtests that explain the current constants and the
  known failure modes.

## What is missing or unresolved

- No dependency lockfile or version-pinned environment. The code expects at
  least Flask, Requests, and Cryptography; production uses Python 3.12 while
  local notes mention Python 3.14.
- No CI workflow, coverage target, packaging boundary, or automated deployment
  test is present.
- No current validated, enabled trading strategy. Historical backtests are short
  and concentrated in a few outcomes; auto-trading is intentionally off.
- The ASOS rolling-five-minute pipeline exists but the documented Lightsail
  collector did not yet use it.
- A documented data-loss bug can prune eastern-station observations after
  rollover; see `docs/context/MEMORY.md` before relying on historical files.
- The hourly NYC experiment still needs settlement-source validation, liquidity
  measurement, and uncertainty calibration.
- Credentials, live-host access, current deployment state, and exact runtime
  package versions cannot be reconstructed from this repository and must be
  supplied by the operator.

## Safe path for the next agent

1. Read `README.md`, then every file in `docs/context/`; treat the decision log
   and gotchas as constraints rather than suggestions.
2. Run `bash scripts/check.sh` before changing code. It compiles all tracked
   Python, imports the live modules, and runs the unit test.
3. For model or strategy work, replay a known day with `replayer.py` and read
   the relevant dated report under `docs/research/strategy/`. Do not infer
   forecast probabilities from `signals_*.csv`; the memory file explains why.
4. Keep live modules import-safe and memory-safe. Preserve the root layout
   unless undertaking an explicitly tested package migration.
5. Never create `data/AUTO_EXIT_ARMED` locally, never enable trading as part of
   cleanup, and deploy only through the documented deployment path.
6. Put new durable operational facts in `docs/context/MEMORY.md`, new decisions
   in `docs/context/DECISIONS.md`, and new research beside the related material
   in `docs/research/`.
