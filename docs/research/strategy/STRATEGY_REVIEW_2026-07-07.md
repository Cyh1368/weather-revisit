# Strategy review 2026-07-07 — ensemble-in-bin gate + lotto-tail retune

Follow-up to `STRATEGY_REVIEW_2026-07-06.md` (which created the lotto-tail YES
leg). This review diagnoses *why* the leg's entries win and lose, adds an
ensemble-consensus gate at the root cause, retunes every knob around it with
stability sweeps, and raises the live stake $0.50 → $1.00.

All numbers: 11-day tick replay Jun-26..Jul-06 (`backtest_lowfreq.py` entry
logic, $25/market backtest sizing, no look-ahead; ensemble snapshots joined at
"latest fetch ≤ entry tick"). Ensemble history exists only from Jun-30.

## 1. Hypothesis and diagnosis

User hypothesis: high-edge YES triggers are the model severely under-predicting
the peak early in the day vs. the ensemble; the weather then catches up with
the ensemble and we lose. **Confirmed:**

- Losers with ensemble coverage (13): model `predicted_high` averaged
  **−7.1°F vs the ensemble-mean daily high** at entry (median −7.2; 12/13
  below −2). Every loser saw the actual high rise **+5..+18°F after entry**,
  through the bin cap, landing essentially on the ensemble — every time.
- Winners were the opposite: the **ensemble itself sat ≥~2°F inside the bought
  bin** (or the bin was already locked by the observed day-max). The leg's real
  edge is NOT "model beats market" — when model and ensemble disagree, the
  ensemble wins. The edge is "market underprices bins the ensemble supports."
- Non-discriminators checked: entry hour, ask price, room-to-cap,
  `peak_reached` flag — none separate winners from losers.

Mechanism = the documented early-`peak_reached` / CI-collapse failure
(`TRADE_REVIEW_2026-06-29.md`): pred collapses onto day_max mid-morning, the
worst-case sweep still clears P_MIN, and the "edge" vs the market is actually
the model fighting the ensemble.

## 2. The new gate

`AUTO_BUY_TAIL_ENS_MARGIN_F = 1.0`: the ensemble-mean daily high (max of the
ensemble mean curve over the station's local day, 06–23h — `_ens_day_high()`;
deliberately NOT `peak_temp_mean`, which is the mean of member maxima and runs
~1°F hotter than what was backtested) must sit **inside** the bought bin by
≥1°F (≤ cap−1 / ≥ floor+1). Missing curve ⇒ pass: blocking on missing ensemble
starved entries during free-tier quota gaps (37→5 positions) and dropped the
+$846 Seattle tail. (Live entries already require an ensemble *entry* for the
peak-sweep window, so pass-on-missing only covers a present-but-curveless
snapshot.)

## 3. Retune with the gate in place (sweeps)

One-at-a-time sweeps around the operating point, then 2-D interaction grids.
Metrics: positions, winners, winners/day, win-days, total P&L, and
**minus-top-2** = P&L with the two largest winners removed (tail-dependence /
fragility measure).

| knob | old → new | sweep verdict |
|---|---|---|
| ENS_MARGIN | — → **1.0** | flat 0.5–1.5 (+$1458/+$1486/+$1485); degrades at 2.0 (kills winners). Stable, mechanism-backed |
| P_MIN | 0.85 → **0.80** | flat plateau 0.75–0.85 (same 11 winners, P&L within $40); 0.80 = plateau middle, 0.85 was the edge. 0.90 → 3 winners; 0.60 bleeds |
| MAX_PRICE | 0.30 → **0.60** | winners rise 0.30→0.60 (7→11), flat 0.55–0.80 (+$1506..+$1529). Least trustworthy knob: climb is step-wise (individual trades), was non-monotonic pre-gate. 0.60 = plateau start |
| window start | 11:00 → **10:00 local** | 10:00 beats 11:00 (+$1416 vs +$840, minus-top-2 +$172 vs +$138). **09:00 rejected**: headline +$1675 but minus-top-2 collapses to +$131 — fragile early-obs entries. One step from a cliff, on purpose; the ens gate is the guardrail |
| MIN_EDGE | **0.25** (kept) | inactive: identical 37 positions across 0.10–0.40. Seatbelt only |

Interactions: 3×3 P_MIN × ENS_MARGIN grid at the final window varies only
+$1370..+$1446, 7 winners everywhere — no hidden coupling.

## 4. Result and P&L distribution (final config, $25 sizing)

**37 positions / 11d (~3.4/day), 11 winners (30%, 1.0/day, 6 win-days),
+$1,529 on $597 staked (+256% ROI), minus-top-2 +$285.**
Old live config on the same replay: 35 positions, 5 winners (0.45/day),
+$634, minus-top-2 **−$67** (net-negative without its two best trades).

- Losses: 26, sum −$378, avg −$14.6, hard-capped at stake+fees (−$26.7 worst).
- Wins: sum +$1,908, median +$54, max +$846. Two win modes:
  cheap tails at 2–9¢ (SEA +$846, PHX +$398, BOS +$371, OKC +$81) carry the
  P&L; mid-priced 29–60¢ ensemble-backed bins (+$4..+$38 ×4, new since the
  price-cap raise) lift the win rate toward 1/day and cushion dry stretches.
- Per-day: `+345 −37 −26 +476 +12 −21 −14 +51 +848 −105`. Jackknife: drop
  Jun-29 → +$681; drop Jul-4 too → +$205. **Parameter stability good;
  estimate stability weak** — treat minus-top-2 (+$285, ~+48% ROI) as the
  honest central estimate, not +256%.

## 5. Sizing

$0.50 → **$1.00**/market/day (user, post-retune). Expected live rhythm at $1:
~3–4 entries/day, worst backtest day ≈ −$4.20, best ≈ +$34, ~30% of entries
win. Losing streaks of 3–5 days are statistically routine at a 30% win rate —
pre-registered re-evaluation at ~1 month of live data, judging the *mechanism*
(losers should be ensemble-disagreement entries the gate missed; winners should
be ensemble-backed bins), not the raw P&L.

## 6. Caveats

- 11 days; gate testable only on Jun-30+ entries; 3 trades ≈ 80% of profit.
- MAX_PRICE 0.60 changes the leg's flavor (mid-priced ensemble-backed bins now
  qualify alongside pure lottery tails) and is the likeliest knob to move on
  the next month of data.
- Backtest fills assume displayed top-of-book size accumulates to stake; live
  $1 fills are small enough that this is conservative.

Artifacts: sweep harness in the session scratchpad (`sweep_lotto.py` pattern —
method now codified in `.claude/skills/validate-hypothesis`); decision logged
in `docs/context/DECISIONS.md`; constants + gate in `live_dashboard.py`
(`AUTO_BUY_TAIL_*`, `_ens_day_high`, `evaluate_buy_candidates`).
