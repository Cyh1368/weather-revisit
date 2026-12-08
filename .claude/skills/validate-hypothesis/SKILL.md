---
name: validate-hypothesis
description: Test any trading/model hypothesis against historical data and propose solutions. Use whenever the user states a hypothesis, hunch, or claim about why the system wins/loses, how the model behaves, or what a rule change would do — e.g. "I think we lose when X", "does the model do Y", "would gating on Z help" — and wants it verified with data rather than opinion, optionally with fixes proposed.
---

# Validate a hypothesis

Turn a stated hunch into a measured verdict, then (if the user asked) propose
solutions ranked by leverage/effort. Never argue from theory when the tick
history can answer.

## Step 1 — Restate the hypothesis as a measurable claim

Write one sentence of the form: "Metric M, computed at time T with no
look-ahead, differs between group A and group B (or exceeds threshold X)."
If the user's claim can't be phrased that way yet, decompose it into 2–3
sub-claims that can. State it back in your reply so a wrong translation gets
caught early.

Also identify the *counterfactual* the hypothesis implies (e.g. "if true, a
gate on M would have improved P&L") — that's what Step 4 tests.

## Step 2 — Map the claim to data sources

Available historical data (all under `data/history/`, synced via
`./scripts/fetch_data.sh --weather`; check file dates cover the period first):

| file | contents | gotchas |
|---|---|---|
| `forecasts_<date>.csv` | per-tick model state: `predicted_high_f`, `sigma_f`, `day_max_f`, `peak_reached`, `peak_time_utc`, per icao/series | THE source for model probs — rebuild `bin_prob` from here |
| `prices_<date>.csv` | per-tick Kalshi top-of-book per ticker: `yes_ask_c`, `yes_bid_c`, sizes, `floor_strike`/`cap_strike`, `status` | filter `status=="active"`; ticker → event via `rsplit("-",1)[0]` |
| `ensemble_history/ensemble_<date>.jsonl` | ~3-hourly Open-Meteo ensemble snapshots: per-icao hourly `curve` (°F) + `band` | only exists from 2026-06-30; snapshots have quota gaps — decide explicitly how missing = pass/block |
| `signals_<date>.csv` | collector trigger log | `p_model` is P(will lock), NOT the forecast model — never backtest edges from it |
| `metar_<date>.csv`, `temp5min_*.csv` | observations | temp5min pre-Jul-06 lost eastern stations (persist() bug); METAR is whole-°F |
| `data/market_results_cache.json` | settlement results per ticker | `backtest_lowfreq.load_results()` fetches + caches missing events from the Kalshi API |
| `auto_exit_log.jsonl`, `events.jsonl` | what the live system actually did | live behavior ≠ backtest behavior; say which one you tested |

Reuse existing machinery instead of rewriting it: `backtest_lowfreq.py`
(`load_day`, `bin_prob`, `load_results`, and the entry-loop constants —
import it, don't fork the logic, so your entries match the live leg's
definition), `replayer.py` / the `replay-day` skill for single-day visual
post-mortems, `asos_temp.ICAO_TO_LST_OFFSET` for station-local time. Never
import `peak_robustness.py` (network I/O at import).

## Step 3 — Write the measurement script

- Put it in the session scratchpad, not the repo. `sys.path.insert` the repo
  and import the modules above.
- **No look-ahead**: any per-entry feature must be computed from data
  timestamped ≤ the entry tick (e.g. "latest ensemble snapshot ≤ ts"). This is
  the #1 way these analyses silently go wrong.
- Stream CSVs row-by-row (2 GB Lightsail discipline; also just faster).
- Output a per-entry/per-event table (one row each, with the raw numbers),
  THEN the aggregate split. Eyeball the table before trusting the aggregate —
  outliers and n/a rows tell you whether the metric means what you think.
- Split by the outcome the hypothesis names (win/loss, settled bin vs bought
  bin, etc.) and report group means/medians AND counts.

## Step 4 — Test the counterfactual, not just the correlation

If the hypothesis suggests a rule change, simulate it on the same entries:
sweep the new knob over a small grid and report kept/filtered counts, winners
kept, and total P&L vs baseline for each value. A hypothesis that's "true" but
whose gate doesn't improve P&L (or kills the tail winners) is not actionable —
say so.

## Step 4b — Sweep methodology (when tuning parameters)

When the outcome is a set of tuned parameter values (not just a yes/no
verdict), use this procedure regardless of what the parameters are:

1. **Parameterize once.** Wrap the whole replay in one function
   `bt(knob1=…, knob2=…) -> metrics` whose defaults are the CURRENT live
   values. Pre-load and cache everything expensive (ticks, settlements,
   auxiliary feeds) at module level so a sweep of 50 configs costs seconds.
2. **Metrics, not a single number.** Return at least: entry count, winner
   count, winners/day, distinct win-days, total P&L, and a **fragility
   metric** — P&L with the top-K winners removed (K = however many trades
   carry most of the profit; here K=2). A config that's only profitable
   because of its luckiest trades must be visible as such.
3. **One-at-a-time sweeps** around the baseline for every knob, wide enough to
   see the metric turn DOWN on both sides. Three shapes to recognize:
   - **plateau** — flat region: good; pick its middle (or the cheap edge),
     never the endpoint of the tested range;
   - **peak** — one best cell that degrades immediately on both sides:
     overfit-prone, distrust it, prefer the nearest plateau even at lower P&L;
   - **non-monotonic / step-wise** — jumps as individual trades enter/leave
     the sample: the knob is under-determined by the data; flag it as the
     likeliest to move on the next data batch.
4. **Interaction grids.** After choosing a combined candidate, run 2-D grids
   (each pair of the changed knobs) around it. Flat grid ⇒ knobs independent;
   a ridge or corner ⇒ report the coupling and re-sweep along it.
5. **Cliff check.** For any knob moved toward looser/earlier/wider, test one
   more step in that direction. If the headline metric improves while the
   fragility metric collapses, you are standing next to a cliff — keep the
   chosen value and say so explicitly (with both numbers) in the why-comment.
6. **An inactive constraint is a finding.** If a knob's sweep is perfectly
   flat because it never binds, report it as inactive and leave it at a
   conservative value as a seatbelt — don't delete it and don't tune it.
7. **Result-stability, separately from knob-stability.** Report per-day (or
   per-unit) P&L and a leave-one-day-out jackknife. Plateaus prove the config
   isn't a knife-edge; they do NOT prove the headline P&L is the true
   expectation — quote the fragility metric as the honest central estimate.
8. **Distribution dump.** For the final config, print every position (entry
   price, cost, P&L) plus a histogram, win rate, avg/median win and loss, and
   ROI on total staked. The shape (capped losses, open right tail, two win
   modes, …) is often more informative than the total.

## Step 5 — Verdict with honesty about sample size

State: confirmed / refuted / inconclusive, the effect size, and the caveats
that actually bite here: ~25–40 positions per 11-day backtest, a handful of
tail winners carry the P&L (one filtered winner flips any conclusion),
ensemble coverage starts 2026-06-30, and most lotto entries losing is EXPECTED
(judge on ≥1 month). Distinguish three claims and grade each separately:
"the mechanism is real" (Step 3), "the fix improves the counterfactual"
(Step 4), and "the tuned values are stable" (Step 4b).

## Step 6 — Propose solutions (when asked)

Rank 2–4 options by leverage vs effort, typically in this order:

1. **Entry/exit gate** — cheapest: add a condition to the existing rule using
   data already collected. Backtest it (Step 4) before proposing.
2. **Fold into existing machinery** — e.g. add a member to the robustness
   sweep instead of a new gate; same protection, less new surface.
3. **Root-cause model fix** — biggest but slowest; check
   `docs/context/DECISIONS.md` and `recent-weather-forecast/` first, it may
   already be diagnosed with a plan.

For each: expected P&L delta from the backtest, what it costs (missed
winners, complexity), and failure modes (data gaps, quota outages). Do NOT
implement — hand off to `tune-auto-trade` (rule changes) or a normal edit +
`deploy-lightsail` once the user picks. Maintainer preference: rare big wins
over scalps; don't propose fixes that raise trade frequency.

## Step 7 — Record it

Append a dated ≤3-sentence entry to `docs/context/MEMORY.md` (finding) and, if
a decision was made, `docs/context/DECISIONS.md`. Keep the scratchpad script's
key numbers in the entry so the result survives the session.
