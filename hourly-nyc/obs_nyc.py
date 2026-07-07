"""KNYC (Central Park) observations for the hourly market.

Pulls METAR+SPECI from aviationweather.gov and extracts the precise 0.1 deg C
temperature from the RMK T-group when present (the body temp is whole-degC).
Falls back to api.weather.gov latest obs.
"""
import re
import requests

AWC_URL = "https://aviationweather.gov/api/data/metar"
NWS_URL = "https://api.weather.gov/stations/KNYC/observations/latest"
UA = {"User-Agent": "hourly-nyc-research (weather-revisit)"}

T_GROUP = re.compile(r"\bT([01])(\d{3})([01])(\d{3})\b")
DAYTIME = re.compile(r"\b(\d{2})(\d{2})(\d{2})Z\b")


def c2f(c):
    return c * 9.0 / 5.0 + 32.0


def _precise_temp_c(raw, fallback):
    m = T_GROUP.search(raw or "")
    if m:
        sign = -1.0 if m.group(1) == "1" else 1.0
        return sign * int(m.group(2)) / 10.0
    return fallback


def _true_ob_time(raw, report_iso):
    """AWC's reportTime rounds :51 METARs to the top of the hour; recover the
    actual ddHHMMZ time from the raw ob (assumes same month as report_iso)."""
    import datetime as dt
    m = DAYTIME.search(raw or "")
    if not (m and report_iso):
        return report_iso
    try:
        rep = dt.datetime.fromisoformat(report_iso.replace("Z", "+00:00"))
        day, hh, mm = int(m.group(1)), int(m.group(2)), int(m.group(3))
        t = rep.replace(day=day, hour=hh, minute=mm, second=0, microsecond=0)
        if t > rep + dt.timedelta(hours=1):  # month rollover
            t -= dt.timedelta(days=t.day)
        return t.isoformat().replace("+00:00", "Z")
    except ValueError:
        return report_iso


def fetch_recent(hours=4, timeout=15):
    """Return list of obs dicts, newest first: {time_iso, temp_c, temp_f, raw, kind}."""
    r = requests.get(AWC_URL, params={
        "ids": "KNYC", "format": "json", "hours": hours}, timeout=timeout, headers=UA)
    r.raise_for_status()
    out = []
    for o in r.json():
        raw = o.get("rawOb", "")
        tc = _precise_temp_c(raw, o.get("temp"))
        if tc is None:
            continue
        out.append({
            "time_iso": _true_ob_time(raw, o.get("reportTime")),
            "temp_c": tc,
            "temp_f": round(c2f(tc), 2),
            "raw": raw,
            "kind": "SPECI" if raw.startswith("SPECI") else "METAR",
        })
    out.sort(key=lambda x: x["time_iso"] or "", reverse=True)
    return out


def latest(timeout=15):
    """Most recent precise ob; AWC first, NWS fallback. None on total failure."""
    try:
        obs = fetch_recent(timeout=timeout)
        if obs:
            return obs[0]
    except Exception:
        pass
    try:
        r = requests.get(NWS_URL, timeout=timeout, headers=UA)
        r.raise_for_status()
        p = r.json()["properties"]
        tc = p["temperature"]["value"]
        if tc is None:
            return None
        return {"time_iso": p["timestamp"], "temp_c": tc,
                "temp_f": round(c2f(tc), 2), "raw": p.get("rawMessage", ""),
                "kind": "NWS"}
    except Exception:
        return None


if __name__ == "__main__":
    for o in fetch_recent():
        print(o["time_iso"], f"{o['temp_f']:.1f}F", o["kind"], o["raw"][:70])
