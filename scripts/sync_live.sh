#!/usr/bin/env bash
# Keep the local data/ dir in sync with the live Lightsail collector so the
# locally-hosted dashboard reflects near-live state.  Pulls the snapshot + the
# small per-tick weather files every INTERVAL seconds (skips the huge poly_* and
# full prices/signals logs — the dashboard reads snapshot.json + metar only).
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
KEY=/home/chengyou1368/polymarket-bot/keys/LightsailDefaultKey-eu-west-1.pem
HOST=ubuntu@52.208.3.202
REMOTE=/home/ubuntu/weather-revisit/data/
INTERVAL="${1:-25}"

while true; do
  rsync -a -e "ssh -i $KEY -o StrictHostKeyChecking=no -o ConnectTimeout=15" \
    --include 'snapshot.json' \
    --include 'metar_*.csv' --include 'forecasts_*.csv' \
    --exclude 'poly_*' --exclude 'prices_*' --exclude 'signals_*' --exclude '*' \
    "$HOST:$REMOTE" ./data/ \
    && echo "[sync $(date -u +%H:%M:%S)] snapshot ts=$(python3 -c 'import json;print(json.load(open("data/snapshot.json"))["ts_utc"][11:19])' 2>/dev/null)"
  sleep "$INTERVAL"
done
