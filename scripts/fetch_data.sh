#!/usr/bin/env bash
#
# fetch_data.sh — pull the live weather-collector data off the Lightsail box into
# a stable local archive so the replayer always finds every historical day in one
# place.  Safe to run repeatedly: rsync only transfers new/changed bytes, and the
# daily files are date-stamped (prices_YYYY-MM-DD.csv, …) so days accumulate
# rather than overwrite.
#
# Usage:
#   ./scripts/fetch_data.sh            # sync everything (all daily CSVs + snapshot)
#   ./scripts/fetch_data.sh --weather  # Kalshi weather only (skip the huge poly_* files)
#
# Archive location (the "same location" every fetch writes to):
#   <repo>/data/history/
#
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ARCHIVE="$REPO_DIR/data/history"

# ── Lightsail connection (see the lightsail-ssh skill) ───────────────────────
KEY="/home/chengyou1368/polymarket-bot/keys/LightsailDefaultKey-eu-west-1.pem"
HOST="ubuntu@52.208.3.202"
REMOTE_DIR="/home/ubuntu/weather-revisit/data/"

chmod 600 "$KEY" 2>/dev/null || true
mkdir -p "$ARCHIVE"

# By default grab everything; --weather skips the large Polymarket logs.
EXCLUDES=()
if [[ "${1:-}" == "--weather" ]]; then
    EXCLUDES=(--exclude 'poly_*')
fi

echo "Fetching $REMOTE_DIR -> $ARCHIVE"
rsync -avh --progress \
    -e "ssh -i $KEY -o StrictHostKeyChecking=no -o ConnectTimeout=20" \
    "${EXCLUDES[@]}" \
    "$HOST:$REMOTE_DIR" "$ARCHIVE/"

echo
echo "Archive now holds these measurement days:"
ls "$ARCHIVE" | grep -oE '[0-9]{4}-[0-9]{2}-[0-9]{2}' | sort -u | sed 's/^/  /'
echo "Done."
