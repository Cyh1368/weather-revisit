#!/usr/bin/env bash
# scripts/deploy_lightsail.sh — deploy committed work to the live Lightsail box.
#
# What it does, in order (fails loudly at the first problem):
#   1. refuses to run if the LOCAL tree has uncommitted tracked changes
#   2. runs scripts/check.sh (syntax + imports + tests)
#   3. pushes main to origin
#   4. on the box: refuses if the REMOTE tree is dirty (unless --force-clean,
#      which discards the remote edits — they are almost always a stale copy of
#      something already committed here; the script prints them before discarding)
#   5. git pull --ff-only on the box
#   6. pm2 restart weather-dashboard (add --collector to also restart
#      weather-collector — only needed when collector.py / forecast.py /
#      fetch_metar.py / kalshi_auth.py changed)
#   7. health check: process online after 5 s, then poll :8099 for up to 6 min
#      (live_dashboard runs its MADIS/ensemble startup seed BEFORE binding the
#      port, and a slow MADIS server stretches that to minutes), and flag fresh
#      Tracebacks in the pm2 log
#
# Usage:
#   scripts/deploy_lightsail.sh                 # dashboard only
#   scripts/deploy_lightsail.sh --collector     # dashboard + collector
#   scripts/deploy_lightsail.sh --force-clean   # discard dirty remote tree first
#
# The Lightsail host is the ARMED auto-trading host (data/AUTO_EXIT_ARMED marker
# on the box). Restarting weather-dashboard is safe — arming persists via the
# marker file — but never create that marker on any other host.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

KEY="${LIGHTSAIL_KEY:-/home/chengyou1368/polymarket-bot/keys/LightsailDefaultKey-eu-west-1.pem}"
HOST="ubuntu@52.208.3.202"
RDIR="/home/ubuntu/weather-revisit"
rssh() { ssh -i "$KEY" -o StrictHostKeyChecking=no -o ConnectTimeout=20 "$HOST" "$@"; }

RESTART_COLLECTOR=0
FORCE_CLEAN=0
for a in "$@"; do
  case "$a" in
    --collector)   RESTART_COLLECTOR=1 ;;
    --force-clean) FORCE_CLEAN=1 ;;
    *) echo "ERROR: unknown flag $a (valid: --collector --force-clean)"; exit 2 ;;
  esac
done

echo "[1/7] local tree must be clean (tracked files)"
if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
  git status --short --untracked-files=no
  echo "ERROR: commit (or stash) the changes above first — this script deploys HEAD."
  exit 1
fi

echo "[2/7] running scripts/check.sh"
bash scripts/check.sh > /dev/null
echo "      OK"

echo "[3/7] pushing main to origin"
git push origin main

echo "[4/7] checking the remote tree"
REMOTE_DIRTY="$(rssh "cd $RDIR && git status --porcelain --untracked-files=no")"
if [[ -n "$REMOTE_DIRTY" ]]; then
  echo "Remote tree is dirty:"
  echo "$REMOTE_DIRTY"
  if [[ "$FORCE_CLEAN" == 1 ]]; then
    echo "--force-clean: saving remote diff to /tmp/discarded.diff on the box, then discarding"
    rssh "cd $RDIR && git diff > /tmp/discarded.diff && git checkout -- ."
  else
    echo "ERROR: refusing to pull over remote edits. Inspect them with:"
    echo "  ssh -i $KEY $HOST 'cd $RDIR && git diff'"
    echo "If they are a stale copy of already-committed work, rerun with --force-clean."
    exit 1
  fi
fi

echo "[5/7] git pull --ff-only on the box"
rssh "cd $RDIR && git pull --ff-only"

echo "[6/7] pm2 restart"
rssh "pm2 restart weather-dashboard --update-env" > /dev/null
if [[ "$RESTART_COLLECTOR" == 1 ]]; then
  rssh "pm2 restart weather-collector --update-env" > /dev/null
fi
echo "      restarted weather-dashboard$([[ $RESTART_COLLECTOR == 1 ]] && echo ' + weather-collector')"

echo "[7/7] health check (5 s settle)"
sleep 5
STATUS="$(rssh "pm2 jlist" | python3 -c "
import json,sys
procs={p['name']:p for p in json.load(sys.stdin)}
bad=0
names=['weather-dashboard'] + (['weather-collector'] if $RESTART_COLLECTOR else [])
for n in names:
    p=procs.get(n)
    st=p['pm2_env']['status'] if p else 'MISSING'
    print(f'  {n}: {st}')
    if st!='online': bad=1
sys.exit(bad)")" || { echo "$STATUS"; echo "ERROR: a process is not online — check: pm2 logs weather-dashboard --lines 50 --nostream"; exit 1; }
echo "$STATUS"
# The dashboard seeds MADIS/ensemble state BEFORE app.run() binds :8099 — with a
# slow MADIS server that takes minutes, so poll instead of probing once.
HTTP=000
for i in $(seq 1 12); do
  HTTP="$(rssh "curl -s -o /dev/null -w '%{http_code}' --max-time 25 http://127.0.0.1:8099/ || true")"
  [[ "$HTTP" == "200" ]] && break
  echo "  :8099 not up yet (HTTP $HTTP, try $i/12 — startup seed still running); retrying in 30 s"
  sleep 30
done
if [[ "$HTTP" != "200" ]]; then
  echo "ERROR: dashboard on :8099 still HTTP $HTTP after ~6 min."
  echo "Check: ssh -i $KEY $HOST 'pm2 logs weather-dashboard --lines 50 --nostream'"
  exit 1
fi
echo "  dashboard :8099 -> HTTP 200"
TRACE="$(rssh "tail -n 40 ~/.pm2/logs/weather-dashboard-error.log 2>/dev/null | grep -c Traceback || true")"
[[ "$TRACE" != "0" ]] && echo "  NOTE: ${TRACE} Traceback line(s) in the last 40 error-log lines — usually pre-restart noise; eyeball with: pm2 logs weather-dashboard --err --lines 40 --nostream"

echo "DEPLOY OK — $(git rev-parse --short HEAD) live on Lightsail"
