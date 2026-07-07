"""Open-Meteo 15-minutely temperature forecast for Central Park.

Used only for the *shape* (deltas) of the next couple of hours, never the
absolute level — the level comes from the latest KNYC ob.
"""
import requests

LAT, LON = 40.789, -73.967
URL = "https://api.open-meteo.com/v1/forecast"


def fetch_curve(timeout=15):
    """Return list of (iso_utc_minute, temp_f) for the next ~6 hours, past 2h included."""
    r = requests.get(URL, params={
        "latitude": LAT, "longitude": LON,
        "minutely_15": "temperature_2m",
        "past_minutely_15": 8, "forecast_minutely_15": 24,
        "temperature_unit": "fahrenheit", "timezone": "UTC",
    }, timeout=timeout)
    r.raise_for_status()
    d = r.json()["minutely_15"]
    return [(t, v) for t, v in zip(d["time"], d["temperature_2m"]) if v is not None]


def value_at(curve, epoch_min):
    """Linear interpolation of the curve at epoch minutes (UTC). curve times are 'YYYY-MM-DDTHH:MM'."""
    import datetime as dt
    pts = []
    for t, v in curve:
        e = dt.datetime.strptime(t, "%Y-%m-%dT%H:%M").replace(
            tzinfo=dt.timezone.utc).timestamp() / 60.0
        pts.append((e, v))
    pts.sort()
    if not pts:
        return None
    if epoch_min <= pts[0][0]:
        return pts[0][1]
    if epoch_min >= pts[-1][0]:
        return pts[-1][1]
    for (e0, v0), (e1, v1) in zip(pts, pts[1:]):
        if e0 <= epoch_min <= e1:
            w = (epoch_min - e0) / (e1 - e0) if e1 > e0 else 0.0
            return v0 + w * (v1 - v0)
    return None


if __name__ == "__main__":
    for t, v in fetch_curve()[:12]:
        print(t, v)
