# goal: make tick works completely

status: satisfied
last-pass: 2026-07-12
predicate: cd /home/chengyou1368/weather-revisit && bash -n loop/loop.sh && grep -q 'bash "$WT/loop/guardrails/verify.sh"' loop/loop.sh && [ ! -e memory ] && bash loop/guardrails/verify.sh >/dev/null 2>&1 && [ "$(wc -l < loop/memory/STATE.md)" -lt 200 ]

## what this guards

`make tick` must run all five stages — triage → conduct → execute → verify →
gate — and reach a real outcome (quiet, stop, queued, review, or shipped)
without an infrastructure error. A live tick takes minutes and spends money, so
it cannot itself be a predicate under verify-goals.sh's 60s cap. Each clause
below is instead a regression guard on a bug that actually broke a tick on
2026-07-12, and together they are what a complete tick depends on:

1. `bash -n loop/loop.sh` — the harness parses.
2. the gate runs the WORKTREE's guardrail. It used to run `$LOOP/guardrails/
   verify.sh`, which cd'd back to the main repo root: check.sh passed against
   `main` and never tested the worker's diff. A broken worktree would ship.
3. no stray `./memory/` at the repo root — verify-goals.sh used to resolve its
   ledger CWD-relative and would silently scatter goal history there.
4. `loop/guardrails/verify.sh` is green (byte-compile + live imports + tests).
5. STATE.md stays bounded — triage used to APPEND its full findings list every
   tick, growing STATE without limit until the conductor could only ever pick
   "clean up STATE".

Verified by hand on 2026-07-12: a full tick ran all five stages, the worker
fixed loop/verify-goals.sh, the verifier PASSed it, the gate's check.sh went
green inside the worktree, and the trust ledger (watch tier, 1 run) correctly
withheld auto-ship and queued it for human review.
