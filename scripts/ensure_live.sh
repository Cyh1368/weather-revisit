#!/usr/bin/env bash
# Watchdog — keeps the local weather stack alive so the dashboard is always
# real-time.  Run from cron every minute (+ @reboot).  Starts whatever is down:
#   1. sync_live.sh  — pulls the fresh snapshot.json (Kalshi pre-lock SIGNALS)
#                      from the Lightsail collector every 20 s.
#   2. live_dashboard.py on :8099 — hosts the dashboard AND runs the local
#                      real-time collectors (MADIS 5-min, hourly METAR, Kalshi
#                      quotes).  Prices/weather/forecasts are fetched here; only
#                      the contract SIGNALS come from the synced snapshot.
#
# pgrep -f works correctly from cron (the watchdog's own argv does not contain
# the target patterns).  Install with:  crontab ensure_live.cron
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(dirname "$SCRIPT_DIR")"
cd "$REPO_DIR" || exit 1
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

PYTHON="$REPO_DIR/.venv/bin/python"
[[ -x "$PYTHON" ]] || PYTHON="$(command -v python3)"
LOG_DIR="$REPO_DIR/logs"
mkdir -p "$LOG_DIR"

SYNC_PID_FILE="$LOG_DIR/sync_live.pid"
SYNC_RUNNING=0
if [[ -s "$SYNC_PID_FILE" ]]; then
  read -r SYNC_PID < "$SYNC_PID_FILE"
  kill -0 "$SYNC_PID" 2>/dev/null && SYNC_RUNNING=1
fi
if (( ! SYNC_RUNNING )); then
  nohup bash "$SCRIPT_DIR/sync_live.sh" 20 >> "$LOG_DIR/sync_live.out" 2>&1 < /dev/null &
  echo $! > "$SYNC_PID_FILE"
fi

# A stale listener is not healthy enough for the browser.  Check the JSON API
# itself so a wedged process is restarted without touching trading settings.
DASHBOARD_HEALTHY=0
if curl -fsS --max-time 5 http://127.0.0.1:8099/api/data >/dev/null 2>&1; then
  DASHBOARD_HEALTHY=1
fi
if (( ! DASHBOARD_HEALTHY )); then
  DASHBOARD_PID="$(lsof -t -iTCP:8099 -sTCP:LISTEN 2>/dev/null | head -1 || true)"
  if [[ -n "$DASHBOARD_PID" ]] && kill -0 "$DASHBOARD_PID" 2>/dev/null; then
    kill "$DASHBOARD_PID" 2>/dev/null || true
    sleep 1
  fi
  nohup "$PYTHON" "$SCRIPT_DIR/live_dashboard.py" --port 8099 --host 127.0.0.1 \
    >> "$LOG_DIR/live_dashboard.local.log" 2>&1 < /dev/null &
fi
