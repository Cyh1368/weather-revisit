#!/usr/bin/env bash
# scripts/replay_day.sh — stage one past day's data into data/replay/ and start
# the replayer (http://localhost:8100), which re-runs the REAL dashboard code
# (live_dashboard.build_payload) with the clock rolled back. No look-ahead.
#
# Usage:
#   scripts/replay_day.sh 2026-06-29             # stage + serve on :8100
#   scripts/replay_day.sh 2026-06-29 --no-serve  # stage only
#
# Source files come from data/history/ (the Lightsail archive). If the day is
# missing there, run ./fetch_data.sh --weather first.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

DATE="${1:?usage: scripts/replay_day.sh YYYY-MM-DD [--no-serve]}"
[[ "$DATE" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || { echo "ERROR: '$DATE' is not YYYY-MM-DD"; exit 2; }
SRC=data/history
DST=data/replay
mkdir -p "$DST"

# prices_ is REQUIRED (the replayer discovers the date from it and reads quotes
# from it); temp5min_ is the temperature series (charts/forecast are empty
# without it); the rest enrich the replay but are optional.
missing_required=0
for f in prices temp5min metar sixmax forecasts; do
  src="$SRC/${f}_${DATE}.csv"
  if [[ -f "$src" ]]; then
    cp -f "$src" "$DST/"
    echo "staged $(basename "$src") ($(du -h "$src" | cut -f1))"
  else
    case "$f" in
      prices|temp5min)
        echo "MISSING (required): $src — run ./fetch_data.sh --weather and retry"
        missing_required=1 ;;
      *) echo "missing (optional): $src — replay proceeds without it" ;;
    esac
  fi
done
[[ "$missing_required" == 1 ]] && exit 1

if [[ "${2:-}" == "--no-serve" ]]; then
  echo "Staged. Serve with: REPLAY_DATE=$DATE python3 replayer.py   (-> http://localhost:8100)"
else
  echo "Starting replayer for $DATE at http://localhost:8100 (Ctrl-C to stop)"
  REPLAY_DATE="$DATE" exec python3 replayer.py
fi
