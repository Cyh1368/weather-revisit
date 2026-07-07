"""Research collector: log KNYC obs + KXTEMPNYCH market prices + model output
every POLL_S seconds to data/hourly_YYYY-MM-DD.csv (UTC date, append-only —
no rewrite-from-memory, per the persist() data-loss lesson in the main repo).

Run locally for research. Not deployed to Lightsail.
"""
import csv
import datetime as dt
import os
import time

import obs_nyc
import om_nyc
import kalshi_hourly
import model_hourly
import proxy_nyc

# 2026-07-07: 60s — official KNYC source is one METAR/hour (+SPECIs), so 60s
# keeps us far fresher than settlement input while staying tiny vs AWC/Kalshi quotas.
POLL_S = 60
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

FIELDS = ["ts_utc", "event", "close_time", "ob_time", "ob_temp_f", "ob_kind",
          "t_hat_f", "sigma_f", "horizon_min", "ticker", "floor_strike",
          "yes_bid", "yes_ask", "no_bid", "no_ask", "volume", "model_p_yes"]


def append_rows(rows):
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, "hourly_%s.csv" % dt.datetime.now(dt.timezone.utc).date())
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerows(rows)


def tick():
    ne = kalshi_hourly.next_event()
    ob = obs_nyc.latest()
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    if ne is None or ob is None:
        return 0
    et, close, mkts = ne
    nc = model_hourly.nowcast(close, ob=ob)
    rows = []
    for m in mkts:
        p = (model_hourly.p_above(nc["t_hat_f"], nc["sigma_f"], m["floor_strike"])
             if (nc and m["floor_strike"] is not None) else None)
        rows.append({
            "ts_utc": now, "event": et, "close_time": close,
            "ob_time": ob["time_iso"], "ob_temp_f": ob["temp_f"], "ob_kind": ob["kind"],
            "t_hat_f": round(nc["t_hat_f"], 2) if nc else None,
            "sigma_f": round(nc["sigma_f"], 2) if nc else None,
            "horizon_min": nc["horizon_min"] if nc else None,
            "ticker": m["ticker"], "floor_strike": m["floor_strike"],
            "yes_bid": m["yes_bid"], "yes_ask": m["yes_ask"],
            "no_bid": m["no_bid"], "no_ask": m["no_ask"],
            "volume": m["volume"],
            "model_p_yes": round(p, 4) if p is not None else None,
        })
    append_rows(rows)
    return len(rows)


PROXY_FIELDS = ["ts_utc", "icao", "epoch_s", "temp_f"]
_last_proxy_epoch = {}


def tick_proxies():
    """Append new KLGA/KJFK 5-min ticks to proxy_YYYY-MM-DD.csv (for the
    KNYC-offset calibration). proxy_nyc caches, so calling every POLL_S is
    fine — network is hit at most every 5 min."""
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    rows = []
    for ic, tk in proxy_nyc.ticks().items():
        last = _last_proxy_epoch.get(ic, 0)
        for e, t in tk:
            if e > last:
                rows.append({"ts_utc": now, "icao": ic, "epoch_s": int(e),
                             "temp_f": round(t, 2)})
                _last_proxy_epoch[ic] = e
    if not rows:
        return 0
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, "proxy_%s.csv" % dt.datetime.now(dt.timezone.utc).date())
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=PROXY_FIELDS)
        if new:
            w.writeheader()
        w.writerows(rows)
    return len(rows)


def main():
    print("hourly-nyc collector: poll every %ds -> %s" % (POLL_S, DATA_DIR))
    while True:
        try:
            n = tick()
            print(dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "logged", n, "rows")
        except Exception as e:
            print("tick error:", e)
        try:
            np = tick_proxies()
            if np:
                print("  proxies: logged", np, "new ticks")
        except Exception as e:
            print("proxy tick error:", e)
        time.sleep(POLL_S)


if __name__ == "__main__":
    main()
