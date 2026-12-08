"""Nearby-airport 5-min proxies for the KNYC nowcast.

KNYC publishes no public sub-hourly data (verified: absent from MADIS HFMETAR,
IEM 1-min, Synoptic HF). KLGA/KJFK are in MADIS HFMETAR at 5-min cadence and
sit 4-12 mi away — their *trend* is a leading indicator between KNYC's hourly
:51 obs; their level needs a learned offset (logged for calibration).

Reuses the parent repo's fetch_madis (read-only import). MADIS files are
CONUS-wide hourly downloads, so results are cached CACHE_S seconds — callers
may invoke freely; the network is hit at most every 5 min (2 GB box friendly).
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts"))
import fetch_madis  # noqa: E402

PROXIES = ["KLGA", "KJFK"]
CACHE_S = 300
TREND_WINDOW_S = 30 * 60

_cache = {"ts": 0.0, "ticks": {}}


def ticks(hours_back=3):
    """{icao: [(epoch_s, temp_f), ...]} — cached; network at most every CACHE_S."""
    now = time.time()
    if now - _cache["ts"] > CACHE_S:
        try:
            _cache["ticks"] = fetch_madis.fetch_ticks(PROXIES, hours_back=hours_back)
            _cache["ts"] = now
        except Exception:
            if not _cache["ticks"]:
                raise
    return _cache["ticks"]


def summary():
    """Per proxy: latest ob, age, and 30-min trend (degF)."""
    out = []
    now = time.time()
    for ic, tk in ticks().items():
        if not tk:
            continue
        e_last, t_last = tk[-1]
        base = None
        for e, t in tk:
            if e <= e_last - TREND_WINDOW_S:
                base = t
        out.append({
            "icao": ic,
            "temp_f": round(t_last, 1),
            "age_min": round((now - e_last) / 60.0, 1),
            "trend_30m_f": None if base is None else round(t_last - base, 1),
        })
    out.sort(key=lambda x: x["icao"])
    return out


def chart_ticks(hours=4):
    """{icao: [{t_iso, temp_f}]} for dashboard scatter, newest window only."""
    import datetime as dt
    cut = time.time() - hours * 3600
    out = {}
    for ic, tk in ticks().items():
        out[ic] = [{"t_iso": dt.datetime.fromtimestamp(e, dt.timezone.utc)
                             .isoformat(timespec="minutes").replace("+00:00", "Z"),
                    "temp_f": round(t, 1)} for e, t in tk if e >= cut]
    return out


if __name__ == "__main__":
    for s in summary():
        print(s)
