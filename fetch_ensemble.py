#!/usr/bin/env python3
"""Multi-model weather-ensemble overlay for the live dashboard.

We don't trust the ensembles' ABSOLUTE numbers to match the official ASOS that
Kalshi settles on (they're model 2 m grid temps, biased vs. the sensor), but
their *shape* — the diurnal curve and the peak timing — is a useful independent
cross-check on our own solar-anchored fit.  This module pulls Open-Meteo's FREE
multi-model ensemble (no API key) for each station and returns, per ICAO:

  * ``curve``  : [[epoch_s, mean_temp_f], ...]      ensemble-mean diurnal curve
  * ``band``   : [[epoch_s, lo_f, hi_f], ...]       member min/max envelope
  * peak stats : mean / sd of each member's daily-high temp and its clock time,
                 computed over the station's CURRENT local calendar day.

All times are UTC epoch seconds (timeformat=unixtime), so they drop straight
onto the dashboard chart's shared x-axis with no tz juggling.
"""
import datetime
import os
import requests

try:
    from zoneinfo import ZoneInfo
except ImportError:                       # py<3.9 fallback (not expected here)
    ZoneInfo = None

# Four INDEPENDENT global ensemble systems → the widest cross-source spread.
MODELS = "gfs_seamless,icon_seamless,ecmwf_ifs025,gem_global"

# Open-Meteo endpoint.  The free (no-key) tier shares a daily request quota that 19
# stations × a frequent poll can exhaust (HTTP 429 "Daily API request limit exceeded").
# Set OPEN_METEO_KEY to a paid API key to switch to the commercial endpoint, which carries
# the much higher plan-based limit — no other code change needed.
API_KEY = os.environ.get("OPEN_METEO_KEY", "").strip()
ENDPOINT = ("https://customer-ensemble-api.open-meteo.com/v1/ensemble" if API_KEY
            else "https://ensemble-api.open-meteo.com/v1/ensemble")

# ICAO -> (lat, lon).  Airport sensor sites, matching the Kalshi settlement station.
GEO = {
    "KSEA": (47.45, -122.30), "KSFO": (37.62, -122.40), "KLAS": (36.08, -115.20),
    "KLAX": (33.94, -118.40), "KDEN": (39.86, -104.70), "KPHX": (33.43, -112.00),
    "KMSP": (44.88, -93.20),  "KMDW": (41.79, -87.80),  "KOKC": (35.39, -97.60),
    "KDFW": (32.90, -97.00),  "KAUS": (30.19, -97.70),  "KSAT": (29.53, -98.50),
    "KHOU": (29.65, -95.30),  "KMSY": (29.99, -90.30),  "KBOS": (42.36, -71.00),
    "KPHL": (39.87, -75.20),  "KDCA": (38.85, -77.00),  "KATL": (33.64, -84.40),
    "KMIA": (25.79, -80.30),
}


def _c_keys(hourly):
    """Every per-member temperature series key in the ensemble response."""
    return [k for k in hourly if k.startswith("temperature_2m")]


def fetch_station(ic, tzname, now=None, timeout=60):
    """Fetch + summarise one station.  Returns a dict (see module docstring) or
    None on failure / no data.  ``tzname`` is an IANA zone used to pick the
    station's current local calendar day for peak detection."""
    if ic not in GEO:
        return None
    lat, lon = GEO[ic]
    params = {
        "latitude": lat, "longitude": lon, "hourly": "temperature_2m",
        "models": MODELS, "forecast_days": 2, "timeformat": "unixtime",
        "temperature_unit": "fahrenheit", "timezone": "GMT",
    }
    if API_KEY:
        params["apikey"] = API_KEY
    r = requests.get(ENDPOINT, params=params, timeout=timeout)
    r.raise_for_status()
    h = r.json().get("hourly", {})
    times = h.get("time") or []
    members = _c_keys(h)
    if not times or not members:
        return None

    now = now or datetime.datetime.now(datetime.timezone.utc)
    tz = ZoneInfo(tzname) if (ZoneInfo and tzname) else datetime.timezone.utc
    today_local = now.astimezone(tz).date()

    # mean curve + member envelope at every timestamp (whole forecast horizon)
    curve, band = [], []
    # per-member daily peak (temp + clock-time) over the current local day
    peak_temp, peak_hr = [], []
    series = [h[k] for k in members]
    # init per-member running peak
    best_t = [None] * len(series)
    best_h = [None] * len(series)
    for i, ep in enumerate(times):
        col = [s[i] for s in series if s[i] is not None]
        if col:
            mean = sum(col) / len(col)
            curve.append([ep, round(mean, 2)])
            band.append([ep, round(min(col), 2), round(max(col), 2)])
        # peak search limited to the station's current local calendar day
        ldate = datetime.datetime.fromtimestamp(ep, tz).date()
        if ldate != today_local:
            continue
        loc_hr = datetime.datetime.fromtimestamp(ep, tz)
        hr = loc_hr.hour + loc_hr.minute / 60.0
        for m, s in enumerate(series):
            v = s[i]
            if v is None:
                continue
            if best_t[m] is None or v > best_t[m]:
                best_t[m] = v
                best_h[m] = hr
    for t, hh in zip(best_t, best_h):
        if t is not None:
            peak_temp.append(t)
            peak_hr.append(hh)
    if not peak_temp:
        return None

    n = len(peak_temp)
    mt = sum(peak_temp) / n
    mh = sum(peak_hr) / n
    sdt = (sum((x - mt) ** 2 for x in peak_temp) / n) ** 0.5
    sdh = (sum((x - mh) ** 2 for x in peak_hr) / n) ** 0.5

    return {
        "icao": ic, "n": n,
        "curve": curve, "band": band,
        "peak_temp_mean": round(mt, 1), "peak_temp_sd": round(sdt, 1),
        "peak_temp_min": round(min(peak_temp), 1),
        "peak_temp_max": round(max(peak_temp), 1),
        "peak_hr_mean": round(mh, 3),          # local clock hours (decimal)
        "peak_hr_sd_min": round(sdh * 60, 0),  # sd in minutes
    }


def fetch_all(stations, tz_by_ic, now=None):
    """Fetch every station sequentially (Open-Meteo is rate-limited; 19 small
    calls).  Returns {ic: summary}.  Stations that error are simply omitted."""
    out = {}
    for ic in stations:
        try:
            d = fetch_station(ic, tz_by_ic.get(ic), now=now)
        except Exception:
            d = None
        if d:
            out[ic] = d
    return out


if __name__ == "__main__":
    import json
    tzs = {ic: "America/Chicago" for ic in GEO}     # rough, CLI smoke test only
    res = fetch_all(sorted(GEO), tzs)
    for ic in sorted(res):
        d = res[ic]
        print(f"{ic} n={d['n']:3d} peak {d['peak_temp_mean']:.1f}±{d['peak_temp_sd']:.1f}°F "
              f"@ {int(d['peak_hr_mean']):02d}:{int(d['peak_hr_mean']%1*60):02d} "
              f"±{d['peak_hr_sd_min']:.0f}m")
