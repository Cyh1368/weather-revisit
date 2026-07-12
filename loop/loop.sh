#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
LOOP="$PWD"
MAX_ITERS="${MAX_ITERS:-10}"
DAILY_BUDGET_USD="${DAILY_BUDGET_USD:-5}"
CHEAP="${CHEAP:-openrouter/deepseek/deepseek-v4-flash}"
WORKER="${WORKER:-sonnet}"   # coding agent: needs file tools, not a text-only model

./scripts/cost-check.sh --budget "$DAILY_BUDGET_USD" || exit 3

# PREFLIGHT: loop needs the llm triage model; skip cleanly until the key is added
# (capture first: piping into grep -q under pipefail SIGPIPEs llm and false-negatives)
MODELS="$(llm models 2>/dev/null || true)"
if ! grep -qF "$CHEAP" <<<"$MODELS"; then
  echo "quiet: triage model '$CHEAP' unavailable (add OpenRouter key: llm keys set openrouter)"
  exit 0
fi

for ((i=1; i<=MAX_ITERS; i++)); do
  # 1 TRIAGE: quiet-tick gate, ~$0.01. Regenerate FINDINGS; never append (STATE must stay bounded).
  # SKIP_TRIAGE=1 reuses the existing FINDINGS.md (re-run the pipeline without re-paying for triage).
  if [[ "${SKIP_TRIAGE:-0}" == 1 && -s memory/FINDINGS.md ]]; then
    echo "(triage skipped: reusing memory/FINDINGS.md)"
  else
    { git log --oneline -20; gh issue list --limit 20 2>/dev/null || true; \
      gh run list --limit 10 2>/dev/null || true; } \
      | llm -m "$CHEAP" -s "$(cat triage.md)" > memory/FINDINGS.md
    ./scripts/log-cost.sh triage 0.01
  fi
  grep -q "status: actionable" memory/FINDINGS.md || { echo quiet; exit 0; }

  # 2 CONDUCT: Fable, xhigh, fresh context, read-only, JSON out
  claude -p "$(cat conductor.md)
STATE: $(cat memory/STATE.md)
FINDINGS: $(cat memory/FINDINGS.md)
TRUST: $(./scripts/trust-log.sh --render)
CONTRACT: $(cat contract.md)" \
    --model claude-fable-5 --effort xhigh --allowedTools "Read" \
    --output-format json > /tmp/c.json
  ./scripts/log-cost.sh conductor 0.35

  # 2a ROUTE-TOLERANCE: never iterate on a model you didn't choose
  SERVED=$(jq -r '.modelUsage | keys[0] // "claude-fable-5"' /tmp/c.json)
  [[ "$SERVED" != *fable* ]] && { echo "- rerouted: served $SERVED" >> memory/STATE.md; exit 2; }

  # models fence their JSON even when told not to; strip fences, then insist it parses
  jq -r '.result' /tmp/c.json | sed -e '/^[[:space:]]*```/d' > work-order.json
  jq empty work-order.json 2>/dev/null || {
    echo "- FAILED: conductor emitted non-JSON (see work-order.json)" >> memory/STATE.md
    echo "conductor emitted non-JSON" >&2; exit 4; }
  SKILL=$(jq -r .skill work-order.json); ACTION=$(jq -r .action work-order.json)
  [[ "$ACTION" == stop  ]] && { echo "- stop: nothing actionable" >> memory/STATE.md; exit 0; }
  [[ "$ACTION" == queue ]] && { echo "- queued: $SKILL — $(jq -r .item work-order.json)" >> memory/STATE.md; continue; }

  # 3 EXECUTE: worker coding agent, isolated worktree (idempotent: reclaim a stale one)
  WT="$LOOP/../wt-$i"; BR="loop/$SKILL-$i"
  git worktree remove --force "$WT" 2>/dev/null || true
  git branch -D "$BR" 2>/dev/null || true
  git worktree add "$WT" -b "$BR" >/dev/null
  # check.sh imports collector.py -> Kalshi() (reads .env) and replayer.py (reads data/replay).
  # Both are gitignored, so a worktree has neither. Link, never copy.
  # Only data/replay is linked, never data/ itself: $WT/data must stay a real dir so a worker
  # cannot create data/AUTO_EXIT_ARMED in the live tree (two armed hosts double-submit orders).
  REPO="$(cd "$LOOP/.." && pwd)"
  [[ -f "$REPO/.env" ]] && ln -sf "$REPO/.env" "$WT/.env"
  mkdir -p "$WT/data"
  [[ -d "$REPO/data/replay" ]] && ln -sfn "$REPO/data/replay" "$WT/data/replay"
  ( cd "$WT" && claude -p "$(cat "$LOOP/workers/implement.md")
WORK ORDER: $(cat "$LOOP/work-order.json")" \
      --model "$WORKER" --effort medium \
      --allowedTools "Read,Edit,Write,Bash,Glob,Grep" --permission-mode acceptEdits \
    ) > memory/IMPLEMENTATION.md
  ./scripts/log-cost.sh worker 0.10

  # 4 VERIFY: fresh Fable, no tools, sees only spec + diff
  DIFF=$( cd "$WT" && git add -A >/dev/null && git diff --cached )
  if [[ -z "$DIFF" ]]; then
    ./scripts/trust-log.sh "$SKILL" fail
    echo "- FAILED: $SKILL — worker produced no diff ($WT)" >> memory/STATE.md
    continue
  fi
  V=$(claude -p "$(cat workers/verify.md)
SPEC: $(jq -r .spec work-order.json)
DIFF: $DIFF" \
    --model claude-fable-5 --effort high --allowedTools "" \
    --output-format json | jq -r .result)
  ./scripts/log-cost.sh verifier 0.40

  # 5 GATE: deterministic; then ledger; ship only at auto tier
  # the worktree's OWN guardrail, or it cd's back to the main repo and greenlights an untested diff
  if [[ "$V" == PASS* ]] && ( cd "$WT" && bash "$WT/loop/guardrails/verify.sh" ); then
    ./scripts/trust-log.sh "$SKILL" pass
    if [[ "$(./scripts/trust-log.sh --tier "$SKILL")" == auto ]]; then
      ( cd "$WT" && git commit -qm "loop: $SKILL" && gh pr create --fill || true )
      echo "- shipped: $SKILL" >> memory/STATE.md
    else
      echo "- review: $SKILL in $WT — $V" >> memory/STATE.md
    fi
  else
    ./scripts/trust-log.sh "$SKILL" fail
    echo "- FAILED: $SKILL in $WT — $V" >> memory/STATE.md
  fi
  ./scripts/cost-check.sh --budget "$DAILY_BUDGET_USD" || exit 3
done
exit 1   # iteration cap without stop: check memory/STATE.md
