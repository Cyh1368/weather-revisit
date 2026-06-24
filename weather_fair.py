#!/usr/bin/env python3
"""Forecast-based fair value for Kalshi daily temperature markets.

Uses Open-Meteo's FREE multi-model ensemble (no API key) to build a distribution
of the day's high (or low) at each Kalshi resolution station, then computes
P(YES) for any market from its subtitle (bucket / 'X or above' / 'X or below').
"""
import re, requests, statistics

# Kalshi resolution stations -> (lat, lon, is_low_temp)
STATIONS = {
    "KXHIGHNY":   (40.7790, -73.9693, False),  # Central Park
    "KXHIGHCHI":  (41.7868, -87.7522, False),  # Chicago Midway
    "KXHIGHLAX":  (33.9416, -118.4085, False), # LAX
    "KXHIGHDEN":  (39.8467, -104.6562, False), # Denver Intl
    "KXHIGHMIA":  (25.7932, -80.2906, False),  # Miami Intl
    "KXHIGHAUS":  (30.1975, -97.6664, False),  # Austin-Bergstrom
    "KXHIGHPHIL": (39.8719, -75.2411, False),  # Philadelphia Intl
    "KXHIGHTNOLA":(29.9934, -90.2581, False),  # New Orleans MSY
    "KXLOWTBOS":  (42.3656, -71.0096, True),   # Boston Logan (LOW temp)
}
ENSEMBLE_MODELS = "gfs_seamless,ecmwf_ifs025,icon_seamless,gem_seamless"

def series_of(ticker):
    return ticker.split("-")[0]

def get_distribution(series, date_iso, tz="America/New_York"):
    """Return list of rounded integer daily high (or low) °F across all ensemble members."""
    lat, lon, is_low = STATIONS[series]
    var = "temperature_2m_min" if is_low else "temperature_2m_max"
    r = requests.get("https://ensemble-api.open-meteo.com/v1/ensemble", params={
        "latitude": lat, "longitude": lon, "daily": var,
        "temperature_unit": "fahrenheit", "models": ENSEMBLE_MODELS,
        "start_date": date_iso, "end_date": date_iso, "timezone": tz}, timeout=30)
    r.raise_for_status()
    d = r.json().get("daily", {})
    times = d.get("time", [])
    if date_iso not in times:
        return []
    di = times.index(date_iso)
    cols = [k for k in d if k.startswith(var)]
    vals = [d[k][di] for k in cols if di < len(d[k]) and d[k][di] is not None]
    return [round(v) for v in vals]   # NWS reports integer degrees

def p_yes(subtitle, dist):
    """Probability the market resolves YES, from its subtitle and the high distribution."""
    if not dist:
        return None
    n = len(dist)
    s = subtitle.replace("°", "").strip()
    m = re.match(r"(\d+)\s*or above", s)
    if m:
        thr = int(m.group(1)); return sum(1 for v in dist if v >= thr) / n
    m = re.match(r"(\d+)\s*or below", s)
    if m:
        thr = int(m.group(1)); return sum(1 for v in dist if v <= thr) / n
    m = re.match(r"(\d+)\s*to\s*(\d+)", s)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        return sum(1 for v in dist if a <= v <= b) / n
    return None

def summarize(dist):
    if not dist: return "no data"
    return (f"n={len(dist)} mean={statistics.mean(dist):.1f} "
            f"min={min(dist)} max={max(dist)} sd={statistics.pstdev(dist):.1f}")

if __name__ == "__main__":
    # validate against live NY market prices
    from kalshi_client import Kalshi
    k = Kalshi()
    series = "KXHIGHNY"; date = "2026-06-25"
    dist = get_distribution(series, date)
    print(f"{series} {date}: {summarize(dist)}\n")
    d = k.req("GET", "/markets", params={"series_ticker": series, "status": "open", "limit": 30})
    print(f"{'strike':<26}{'mkt_bid':>8}{'mkt_ask':>8}{'mkt_mid':>8}{'our_pYES':>10}{'edge':>7}")
    for m in d["markets"]:
        if date.replace("2026-", "26").replace("-", "")[:7] not in m["ticker"].replace("-",""): pass
        if "26JUN25" not in m["ticker"]: continue
        mm = k.get_market(m["ticker"])["market"]
        sub = mm.get("yes_sub_title") or mm.get("subtitle") or ""
        def c(x):
            try: return round(float(x)*100)
            except: return None
        yb, ya = c(mm.get("yes_bid_dollars")), c(mm.get("yes_ask_dollars"))
        p = p_yes(sub, dist)
        mid = (yb+ya)/2 if (yb and ya) else None
        pc = round(p*100) if p is not None else None
        edge = (pc - mid) if (pc is not None and mid is not None) else None
        print(f"{sub:<26}{str(yb):>8}{str(ya):>8}{str(mid):>8}{str(pc):>10}{('%+d'%edge) if edge is not None else '   -':>7}")
