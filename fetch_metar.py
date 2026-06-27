#!/usr/bin/env python3
"""
Official hourly-METAR fetcher (AviationWeather API) — the routine top-of-hour
observation the old display server plotted.

The live dashboard's main series is MADIS HF-ASOS at 5-minute cadence (the jagged
line).  This fetches the *official* routine METAR (one obs/hour, ``metarType ==
'METAR'``, SPECIs dropped) so the dashboard can also scatter the hourly points on
top — same temperature, just the coarser official cadence rounded to whole °F.

Pure stdlib (urllib) to match the rest of the live-dashboard data path.

CLI:
  python3 fetch_metar.py --icao KSEA --hours 6
"""
import argparse, datetime, json, urllib.parse, urllib.request

API = "https://aviationweather.gov/api/data/metar"


def c2f(c):
    """°C -> whole °F (matches the old collector's stored METAR temp_f)."""
    return round(c * 9 / 5 + 32)


def fetch_hourly(icaos, hours=18, timeout=20):
    """Return {icao: sorted[(epoch_s, temp_f)]} of routine hourly METARs.

    One batched request for all stations.  Only ``metarType == 'METAR'`` rows are
    kept (the official top-of-hour obs); SPECIs are dropped.  Missing/bad temps are
    skipped.  Network/parse failures raise, for the caller to log.
    """
    out = {ic: [] for ic in icaos}
    if not icaos:
        return out
    params = {"ids": ",".join(icaos), "format": "json",
              "hours": int(hours), "taf": "false"}
    url = API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "weather-dashboard/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)
    for ob in data or []:
        if ob.get("metarType") != "METAR":          # drop SPECIs; keep routine obs
            continue
        ic = ob.get("icaoId")
        t = ob.get("obsTime")
        c = ob.get("temp")
        if ic not in out or t is None or c is None:
            continue
        try:
            out[ic].append((float(t), c2f(float(c))))
        except (TypeError, ValueError):
            continue
    return {ic: sorted(set(v)) for ic, v in out.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--icao", default="KSEA")
    ap.add_argument("--hours", type=int, default=6)
    args = ap.parse_args()
    res = fetch_hourly([args.icao], args.hours)
    for ic, ticks in res.items():
        for t, f in ticks:
            hm = datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%H:%MZ")
            print(f"{ic} {hm} {f}°F")
        print(f"{ic}: {len(ticks)} hourly obs")


if __name__ == "__main__":
    main()
