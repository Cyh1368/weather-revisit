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
            # aviationweather's ``temp`` (and the T-group it mirrors) is advertised
            # as 0.1°C, but US ASOS reports WHOLE °F underneath: empirically every
            # value lands within 0.08°F of an integer °F (only 12% are whole °C).  So
            # the real resolution is 1°F (±0.5°F band, see METAR_HW_F) — finer than
            # MADIS's whole-°C but NOT the 0.1°C it claims.  Keep the 0.1°F here so the
            # back-converted value stays faithful; the band is applied downstream.
            out[ic].append((float(t), round(float(c) * 9 / 5 + 32, 1)))
        except (TypeError, ValueError):
            continue
    return {ic: sorted(set(v)) for ic, v in out.items()}


def parse_6h_max_c(raw):
    """6-hour maximum temperature (°C, 0.1° resolution) from a raw METAR's
    ``1xxxx`` remark group, or None if absent.

    The group is ``1`` + sign digit (0=+, 1=−) + 3 digits of tenths-°C.  It is
    emitted only in the synoptic-hour METARs (00/06/12/18Z) and reports the max
    over the preceding 6 hours — the settlement-grade continuous maximum that the
    instantaneous T-group and the whole-°C MADIS series both miss.
    """
    for tok in (raw or "").split():
        if len(tok) == 5 and tok[0] == "1" and tok[1] in "01" and tok[2:].isdigit():
            return (-1 if tok[1] == "1" else 1) * int(tok[2:]) / 10.0
    return None


def fetch_6h_max(icaos, hours=20, timeout=20):
    """Return {icao: sorted[(epoch_s, six_c)]} of 6-hour max temps (°C).

    One batched request; parses the ``1xxxx`` remark from each obs's ``rawOb``.
    Only obs that actually carry the group (the synoptic-hour reports) appear.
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
        ic = ob.get("icaoId")
        t = ob.get("obsTime")
        if ic not in out or t is None:
            continue
        c = parse_6h_max_c(ob.get("rawOb", ""))
        if c is None:
            continue
        try:
            out[ic].append((float(t), c))
        except (TypeError, ValueError):
            continue
    return {ic: sorted(set(v)) for ic, v in out.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--icao", default="KSEA")
    ap.add_argument("--hours", type=int, default=6)
    ap.add_argument("--sixmax", action="store_true", help="show 6-hour max groups instead")
    args = ap.parse_args()
    if args.sixmax:
        res = fetch_6h_max([args.icao], max(args.hours, 14))
        for ic, ticks in res.items():
            for t, c in ticks:
                hm = datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%H:%MZ")
                print(f"{ic} {hm} 6h-max {c:.1f}°C = {c2f(c)}°F")
            print(f"{ic}: {len(ticks)} 6h-max groups")
        return
    res = fetch_hourly([args.icao], args.hours)
    for ic, ticks in res.items():
        for t, f in ticks:
            hm = datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%H:%MZ")
            print(f"{ic} {hm} {f}°F")
        print(f"{ic}: {len(ticks)} hourly obs")


if __name__ == "__main__":
    main()
