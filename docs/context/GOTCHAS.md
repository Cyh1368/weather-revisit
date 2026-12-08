# Gotchas

Each of these has caused a real incident.

- **2 GB Lightsail box**: never let dashboard/collector code read a full daily CSV
  into memory — it OOM-thrashes and kills SSH. Stream, tail, or index by byte
  offset (see `replayer.TickFile`).
- **Arming**: live orders fire only where `data/AUTO_EXIT_ARMED` exists or
  `AUTO_EXIT_ARMED=1`, evaluated once at startup. **Never create the marker
  locally** — two armed hosts double-submit liquidations.
- **Imports must stay side-effect-free**: `live_dashboard` starts threads only under
  `__main__` (`start_background()`); `replayer` and `scripts/check.sh` import it and
  rely on that. Exception: `peak_robustness.py` does network I/O at import — never
  import it.
- **Settlement ≠ our samples**: Kalshi settles on the NWS *continuous* max, which can
  exceed our sampled max by ~1°F (proven Seattle 2026-06-26). MADIS delivers
  whole-°C temps (~1 bin low); hourly METAR is whole-°F (±0.5°F). The half-width
  constants `MADIS_HW_F` / `METAR_HW_F` and synth-margin bars encode this — do not
  "simplify" them. Background: `../research/forecast/QUANTIZATION_FINDINGS.md`.
- **Open-Meteo quota**: `fetch_ensemble.py` cadence is tuned to stay under the free
  daily 429 quota. Don't shorten it (paid bypass: `OPEN_METEO_KEY`).
- **Python versions**: local 3.14, Lightsail 3.12 — no 3.13+-only syntax.
- **No pytest**: tests run as plain `python3 scripts/test_asos_temp.py`.
- **NYC is gone**: the NYC market was removed everywhere; live dashboard is
  MADIS-only (no Synoptic, no KNYC).
- **A local-only change does not affect trading** — nothing is live until deployed
  via the `deploy-lightsail` skill (never scp files to the box).
- **Known model bug** (2026-06-29 post-mortem): `forecast.py` can fire
  `peak_reached` hours early, under-predict highs, and collapse the CI; several
  exit-rule mitigations exist. See `../research/strategy/TRADE_REVIEW_2026-06-29.md`.
