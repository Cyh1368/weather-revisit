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
cd /home/chengyou1368/weather-revisit || exit 0
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

if ! pgrep -f "sync_live.sh 20" >/dev/null; then
  setsid bash sync_live.sh 20 >> sync_live.out 2>&1 < /dev/null &
fi

if ! pgrep -f "live_dashboard.py --port 8099" >/dev/null; then
  setsid python3 live_dashboard.py --port 8099 --host 127.0.0.1 >> live_dashboard.out 2>&1 < /dev/null &
fi
