# Conventions

- **Commit messages**: `area: what changed` — e.g. `auto-exit: defang data-blind
  stop`, `positions UI: show peak-aware synth-exit regime`. See `git log`.
- **Trading constants carry a why-comment**, usually with the dated incident that
  motivated the value (example: the `MADIS_HW_F` block in `live_dashboard.py`).
  When you change one, update the comment the same way (date + reason).
- **Frontend**: inline HTML/JS inside `live_dashboard.py`'s `HTML` string. The
  auto-trade criteria panel renders from the live constants — never hard-code rule
  values into UI text.
- **Testing style**: plain-python assertion scripts, no pytest. Example:
  `test_asos_temp.py`. New tests should be runnable the same way and wired into
  `scripts/check.sh`.
- **Memory-safe file access**: byte-offset indexing / tailing, never whole-file
  reads of daily CSVs. Example: `replayer.TickFile`.
- **Import hygiene**: modules must be import-safe (no threads, no network at
  import). Guard runtime startup under `if __name__ == "__main__"`.
- **Research writeups**: top-level `*.md`, dated in the name where relevant
  (`TRADE_REVIEW_2026-06-29.md`); forecasting deep-dives in
  `recent-weather-forecast/`.
- **Error handling in fetchers/engines**: fail per-item, not globally — one
  timed-out series must not blank the sweep (see the per-series fetch in
  `live_dashboard.py`, commit `355aead`).
- **Python compatibility**: target 3.12 (Lightsail); local is 3.14.
