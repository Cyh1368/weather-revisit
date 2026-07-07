# weather-revisit — Kalshi daily-temperature trading

Model-vs-market trading on Kalshi daily-high temperature markets (`KXHIGH*`).
The live system is `live_dashboard.py` (dashboard + collectors + auto-buy/auto-exit)
fed by `collector.py` on a Lightsail box; `forecast.py` is the model. The README
documents the methodology; `docs/context/` is the operational map.

**Every session: read `docs/context/MEMORY.md` and `docs/context/DECISIONS.md`
before starting; append to them when you learn something durable or decide
something. Read `DECISIONS.md` before proposing architectural changes.**

## Commands

```bash
bash scripts/check.sh                     # THE verification loop: syntax + imports + tests
python3 test_asos_temp.py                 # unit tests alone (plain python — no pytest)
python3 live_dashboard.py --port 8099     # dashboard locally (dry-run, no orders)
python3 replayer.py                       # replay a past day at :8100 (needs data/replay/)
./fetch_data.sh --weather                 # rsync Lightsail data/ -> data/history/
```

Deps: system `python3` with `requests`, `cryptography`, `flask` (installed; no
venv). Kalshi creds in `.env`. Target Python 3.12 (Lightsail); local is 3.14.

## Hard boundaries

- **Never create `data/AUTO_EXIT_ARMED` locally** — two armed hosts double-submit
  live orders. Only Lightsail is armed.
- Parked — do not modify unless asked: `weather_trader.py`, `arb_scanner.py`,
  everything `poly_*`.
- `data/` is gitignored runtime state. Never scp files to the Lightsail box —
  deploy only via the `deploy-lightsail` skill.
- Never import `peak_robustness.py` (network I/O at import).

## Conventions (enforced)

Commit format `area: what changed`. Trading constants carry a dated why-comment.
Frontend rule text renders from live constants, never hard-coded. Details:
`docs/context/CONVENTIONS.md`.

## Pointer index

- Architecture, hosts, data flow → `docs/context/ARCHITECTURE.md`
- Footguns (2 GB box, quantization, quotas, arming) → `docs/context/GOTCHAS.md`
- Task recipes → `docs/context/TASKS.md`
- Decision log → `docs/context/DECISIONS.md` · Memory → `docs/context/MEMORY.md`
- Skill `deploy-lightsail` — any change that should go live
- Skill `replay-day` — post-mortem / replay a past day or trade
- Skill `tune-auto-trade` — change trading rules, thresholds, entry/exit criteria

## Definition of done

1. `bash scripts/check.sh` passes.
2. Dashboard/model changes: eyeball the affected panel at :8099 (or replay a day).
3. Commit; deploy via `deploy-lightsail` if it should go live. A local-only
   change does not affect trading.
