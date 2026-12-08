---
name: tune-auto-trade
description: Change the auto-buy / auto-exit trading rules, thresholds, margins, sweep gates, or entry/exit criteria in live_dashboard.py. Use this whenever the user asks to loosen/tighten/adjust any trading rule or constant — e.g. "raise the synth margin", "make the exit less trigger-happy", "change the magnitude sweep", "update the surfaced-opportunity criteria", "add an exit rule", or anything touching AUTO_BUY_* / AUTO_EXIT_* — even if they describe it in plain trading language without naming a constant.
---

# Tune the auto-trade rules

All auto-trading logic lives in `live_dashboard.py`. The frequent change in this
repo is exactly this task — follow the map instead of searching from scratch.

## Where things are (live_dashboard.py)

| What | Where |
|---|---|
| Every tunable constant (`AUTO_EXIT_*`, `AUTO_BUY_*`) | one block near the top, lines ~53–142 |
| Exit rules 1–8 evaluated per position | `evaluate_position_exits(payload)` (~line 744; rule list in its docstring) |
| Exit debounce / immediate classing + order firing | `auto_exit_check()` (~line 1201) |
| Entry (buy) gates per surfaced bin | `evaluate_buy_candidates(payload)` (~line 1328) |
| Buy firing + sizing | `auto_buy_check()` (~line 1460) |
| Order plumbing (book-walking FAK) | `buy_contract()`, `liquidate_position()` |
| UI "Auto-trade criteria" panel | `CRITERIA_HTML` (~line 3553) — an f-string over the live constants |

Line numbers drift; the names don't — `grep -n` for them.

## Rules of the house

1. **Every constant carries a why-comment** with the dated incident that set its
   value (read the existing block — match that style). When you change a value,
   update the comment: new value's reason + today's date. Never leave a stale
   rationale on a new number.
2. **The criteria panel must not drift.** `CRITERIA_HTML` interpolates the
   constants, so value changes propagate automatically — but if you add/remove/
   restructure a *rule*, update `CRITERIA_HTML`'s wording and the
   `evaluate_position_exits` docstring in the same commit.
3. **Dry-run vs armed**: locally everything is dry-run (evaluates + logs, places
   nothing). Real orders only fire on the Lightsail box (marker
   `data/AUTO_EXIT_ARMED`). So local testing can never place an order — and no
   change is live until deployed.
4. Past incidents that set the current bars are catalogued in
   `TRADE_REVIEW_2026-06-29.md` and in the constants' comments. Loosening a bar
   that a dated incident set deserves a sentence to the user acknowledging the
   incident.

## Procedure

1. Edit the constant(s) / rule code per the map above.
2. `bash scripts/check.sh` — must pass (the byte-compile step catches syntax
   errors deep in this 3.6k-line file that a partial read misses).
3. Start the dashboard locally, `python3 scripts/live_dashboard.py --port 8099`, open
   http://localhost:8099 and expand "Auto-trade criteria" under Current
   positions — confirm the panel shows the new values/wording. (Ctrl-C after.)
4. Optional but strong: replay a relevant past day (skill `replay-day`) and
   check the changed rule would have done the right thing on it — especially
   the incident day named in the comment you touched.
5. Commit (`auto-buy: …` / `auto-exit: …` message style, see `git log`), then
   deploy with skill `deploy-lightsail` — the change does nothing to live
   trading until deployed.
