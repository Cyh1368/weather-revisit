# Decision log

Append-only. Format: date — decision — why — status.
Read this before proposing architectural or strategy changes.

- 2026-06 — **NO-only auto-buy engine** — a NO's loss mode is bounded and
  observable intraday; YES adds data-noise risk for no extra edge. Status: active.
- 2026-06 — **Treat observations as bands, not points** (`MADIS_HW_F`,
  `METAR_HW_F`, synth-margin bars) — MADIS is whole-°C, METAR whole-°F, and NWS
  settles on the continuous max (`../research/forecast/QUANTIZATION_FINDINGS.md`). Status: active.
- 2026-06 — **Per-host arm marker `data/AUTO_EXIT_ARMED`** instead of env-only —
  persistent arming across restarts; only Lightsail is armed. Status: active.
- 2026-06-26 — **Rolling-5-min ASOS pipeline** (`asos_temp.py`) to match Kalshi
  settlement — hourly sampling proven 1°F low (Seattle). Status: built; not yet in
  live `collector.py`.
- 2026-06-29 — **Post-loss hardening**: synth margin 1.5→2.5°F, +2°F magnitude
  sweep gate, peak-aware exit bars, signal-armed stops — model fired
  `peak_reached` early and under-predicted highs (`../research/strategy/TRADE_REVIEW_2026-06-29.md`).
  Status: active.
- 2026-07 — **6h-max floor by coverage window** (`sixmax`) — issuance-based floor
  leaked early-AM values. Status: active.
- 2026-07-06 — **Low-frequency lotto-tail direction**: prefer rare big wins on
  cheap "or below" tails over scalps (`backtest_lowfreq.py`,
  `../research/strategy/STRATEGY_REVIEW_2026-07-06.md`). Status: research, not live.
- 2026-07-06 — **Rationalized E/X ruleset approved but deferred** — signal-armed
  stop to replace exit rules 2/6/7/4; implement only when asked. Status: deferred.
- 2026-07-07 — **Context reorg**: lean CLAUDE.md + `docs/context/` + skills;
  historical docs (`WEATHER.md`, `POLYMARKET_STRATEGY.md`,
  `monitor_instructions.md`) moved to `archive/docs/`. Status: active.
- 2026-07-07 — **Model-edge NO leg DELETED; lotto-tail YES leg is the live
  auto-buy** — corrected 11-day backtest (entries rebuilt from
  `forecasts_`/`prices_` history; the earlier `signals_` p_model sweep was
  invalid — that column is the collector's P(will-lock), not the forecast)
  showed the NO leg lost at every min-edge threshold (−6% ROI at 0.30; worse
  looser AND tighter), trailing stops made it worse (259/264 stopped on noise),
  and no gate combination passed breakeven. Replaced with the
  `backtest_lowfreq.py` ruleset (+$1029/11d): YES-only, worst-case sweep
  P(YES) ≥ 0.85, ask ≤ 30¢, edge ≥ 0.25, 18–23 UTC, $5/market,
  hold-to-settlement (no arm/stop; data-issue catastrophic stop scoped to NO).
  Guaranteed-win NO leg unchanged. Status: active.
- 2026-07-07 — **Lotto-tail entry window: 18–23 UTC → 11:00–17:59 station-local**
  — 11-day window sweep: local windows dominate UTC (fixed UTC cut west-coast
  mornings); 11–18 local = +$1155 vs +$1029, best leave-two-winners-out (−$62),
  9 winners over 3 win-days. 09–18 local (+$1471) rejected: rests on thinnest
  early-morning obs. Status: active.

- 2026-07-07 — Lotto-tail retune for more winners (target 1–2/day): added the
  ensemble-in-bin gate (ensemble-mean daily high must sit ≥1°F inside the bought bin;
  root cause: every backtest loser was the model calling the peak early while the
  ensemble said more rise was coming, and settlement landed on the ensemble each time).
  With the gate protecting: PMIN 0.85→0.80 (flat plateau 0.75–0.85), MAX_PRICE
  0.30→0.60 (winners/pnl plateau 0.55–0.80), window start 11:00→10:00 local (09:00
  rejected — minus-top-2 collapses). Backtest: 37 pos/11d, 11 winners (1.0/day),
  6 win-days, +$1529, minus-top-2-winners +$285 (vs live baseline +$634 / −$67).
  MIN_EDGE 0.25 kept (inactive, flat 0.10–0.40). Missing ensemble = pass.

- 2026-07-10 — **Ensemble-gate no-op bug fixed; gate value confirmed on 15d backtest**
  — the 07-07 gate never ran live (payload lacked the curve; _ens_day_high always
  None → pass). Fix: build_payload computes ens_day_high per station; the gate reads
  the scalar; buy_signal logs ens_day_high/bin_floor/bin_cap for auditability. New
  `backtest_lotto_live.py` (committed, reproducible — fixes the 07-07 scratchpad-only
  sweep gap) over Jun-26..Jul-10: gated ruleset +$1680 / minus-top-2 +$149 vs gate-off
  (what prod actually ran) +$1109 / minus-top-2 −$423. Margin kept at 1.0 (flat
  0.5–1.5, degrades at 2.0); missing-ensemble=pass kept (fail-closed → 11 pos,
  minus-top-2 −$7). Status: active, pending deploy.

- 2026-10-25 — **Do not resume automatic weather buys under the July rules** —
  Kalshi's dated event rules say daily-temperature settlement moved from NWS to
  The Weather Company effective 2026-08-14. The historical strategy evidence
  ends before that source change; current source mapping and calibrated odds are
  unverified. `auto_buy_check` now fails closed for later dates even if its
  enable flag is switched on. The YES order price ceiling also preserves the
  candidate's stated minimum gross edge at every fill. Status: active pending
  source reconciliation and prospective validation (see
  `../../results/Weather trading evidence review.md`).

- 2026-10-25 — **Show event-specific TWC provenance with a public NWS proxy** —
  Kalshi's market-list API carries `rules_primary` and a CLI climate code for
  each event. The Weather Company portal says its US Daily Climate values
  relay NWS/NOAA CLI reports, with CF6 fallback. The dashboard now displays
  that rule source, a direct TWC portal link, a sampled ASOS high and dated NWS
  CLI reports. It no longer treats NWS observation floors as impossible-bin
  proofs for post-transition markets. The public TWC portal is free to view,
  but its terms restrict automated collection, so no portal poller was added.
  Status: active; source agreement needs longer prospective validation.

- 2026-10-27 — **Surface entries use ±2°F magnitude stress and a 4-point net-edge
  floor** — Seattle's auto-bought 56–57°F NO passed the former ±1°F stress with a
  claimed 97.25% worst-case win probability, but a +2°F replay placed substantial
  mass in the losing bin. Harmonic residual sigma (0.83°F Seattle vs 0.72°F Houston)
  did not cleanly separate the trades, so it is not used as a hard gate. The wider
  stress blocks Seattle while the looser price floor preserves Houston-like 4–5 point
  opportunities that remain robust. Status: active, prospective validation required.

- 2026-10-27 — **Supersede the global ±2°F surface rule after the nine-position
  replay** — restore ±1°F, require executable favored-side price ≥75¢, require
  ensemble directional agreement, use 4¢ robust-edge and remaining-profit floors,
  and treat absolute model/ensemble temperature distance as diagnostic only. This
  retained all five winners and rejected all four losers in the available Oct 24–27
  held-position sample; ±2°F unfairly suppresses bounded buckets, while the old
  absolute-distance veto wrongly rejects Denver. Small-sample result: prospective
  validation required; see `../research/strategy/SURFACE_RULE_REVIEW_2026-10-27.md`.
  Status: active.

- 2026-10-28 — **Pause surfaced auto-entry after the first prospective day and
  tighten re-enable controls** — seven $1 NO entries marked approximately +$0.27
  at review time, but one 95¢ Minneapolis loss erased the payoff from many small
  winners and the engine took two correlated contracts on the same station/day.
  Automatic entry is disabled pending TWC-regime calibration; any future re-enable
  requires at least 10¢ after-fee maximum profit and permits only one automatic
  contract per station/event date. Existing positions are unchanged. Status: active.

- 2026-10-28 — **Re-engage surfaced auto-entry with prospective threshold logging** —
  keep the 10¢ live after-fee payoff floor and one-entry-per-station/event-date cap.
  Record every candidate that passes the non-payoff gates against frozen 5¢, 10¢,
  and 15¢ thresholds in `data/auto_trade_candidates.jsonl` before applying the live
  10¢ gate. This supersedes the pause above; current TWC calibration caveats remain.
  Status: active by maintainer direction.

- 2026-11-01 — **Default the live daily-high output to harmonic plus local Kalman
  bias correction, with a one-line harmonic rollback** — a station/local-lead-time
  walk-forward comparison on the archived six-hour proxy labels reduced high MAE
  from 3.63°F to 1.98°F and improved 80% interval coverage from 35% to 84%.
  `live_dashboard.py::FORECAST_MODEL` defaults to `harmonic-kalman-bias`; set it to
  `harmonic` to restore the uncalibrated output. The calibration falls back to harmonic
  when fewer than five completed prior station-days exist. This is a model-calibration
  change only; frozen auto-trade thresholds and the Weather Company settlement caveat
  are unchanged. Details and reproduction: `../research/forecast/HARMONIC_KALMAN_BIAS_2026-11-01.md`.
  Status: active locally; deploy only after review.

- 2026-11-01 — **Restore harmonic as the live forecast and begin collecting
  calibration records asynchronously** — review showed that the Kalman result is
  concentrated in a small June–July proxy-label sample and does not yet validate
  live trading. `live_dashboard.py::FORECAST_MODEL` is therefore `harmonic` again.
  The dashboard now saves raw harmonic forecast snapshots to append-only
  `data/forecasts_YYYY-MM-DD.csv` files (one per station per five-minute interval),
  independently of trade checks and order placement. Its bounded background writer
  drops archival work rather than delaying trading. Existing `sixmax` persistence
  supplies proxy labels; verified settlement labels and a larger recent holdout are
  required before reconsidering Kalman for live use. This supersedes the default
  decision immediately above. Status: collection enabled when the live dashboard runs.
