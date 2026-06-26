#!/usr/bin/env python3
"""
Research: Are Kalshi weather contracts mispriced when first created?

For each weather series, fetch recent events/markets, get their earliest
candlestick prices, and compare to fair value from open-meteo ensemble.
"""
import sys, json, datetime, statistics, time
sys.path.insert(0, '/home/chengyou1368/weather-revisit')
from kalshi_auth import Kalshi
import requests

k = Kalshi()

WEATHER_SERIES = [
    "KXHIGHNY", "KXHIGHCHI", "KXHIGHLAX", "KXHIGHDEN", "KXHIGHMIA",
    "KXHIGHAUS", "KXHIGHPHIL", "KXHIGHTBOS", "KXHIGHTDC", "KXHIGHTSFO",
    "KXHIGHTMIN", "KXHIGHTSEA", "KXHIGHTLV", "KXHIGHTSATX", "KXHIGHTDAL",
    "KXHIGHTHOU", "KXHIGHTOKC", "KXHIGHTPHX", "KXHIGHTDC", "KXHIGHTATL",
    "KXHIGHTDAL", "KXHIGHTNOU", "KXLOWTNYC", "KXLOWTCHI", "KXLOWTBOS",
    "KXLOWTDC", "KXLOWTLAX", "KXLOWTMIA", "KXLOWTSFO", "KXLOWTSEA", "KXLOWTPHX",
]
# Deduplicate
WEATHER_SERIES = list(dict.fromkeys(WEATHER_SERIES))

STATIONS = {
    "KXHIGHNY":    (40.7790, -73.9693, False, "America/New_York"),
    "KXHIGHCHI":   (41.7868, -87.7522, False, "America/Chicago"),
    "KXHIGHLAX":   (33.9416, -118.4085, False, "America/Los_Angeles"),
    "KXHIGHDEN":   (39.8467, -104.6562, False, "America/Denver"),
    "KXHIGHMIA":   (25.7932, -80.2906, False, "America/New_York"),
    "KXHIGHAUS":   (30.1975, -97.6664, False, "America/Chicago"),
    "KXHIGHPHIL":  (39.8719, -75.2411, False, "America/New_York"),
    "KXHIGHTBOS":  (42.3656, -71.0096, False, "America/New_York"),
    "KXHIGHTDC":   (38.8512, -77.0402, False, "America/New_York"),
    "KXHIGHTDAL":  (32.8998, -97.0403, False, "America/Chicago"),
    "KXHIGHTHOU":  (29.6454, -95.2789, False, "America/Chicago"),
    "KXHIGHTOKC":  (35.3931, -97.6007, False, "America/Chicago"),
    "KXHIGHTPHX":  (33.4373, -112.0078, False, "America/Phoenix"),
    "KXHIGHTLV":   (36.0840, -115.1537, False, "America/Los_Angeles"),
    "KXHIGHTMIN":  (44.8848, -93.2223, False, "America/Chicago"),
    "KXHIGHTNOU":  (29.9934, -90.2581, False, "America/Chicago"),
    "KXHIGHTNOU":  (29.9934, -90.2581, False, "America/Chicago"),
    "KXHIGHTATL":  (33.6407, -84.4277, False, "America/New_York"),
    "KXHIGHTSATX": (29.5338, -98.4698, False, "America/Chicago"),
    "KXHIGHTSEA":  (47.4502, -122.3088, False, "America/Los_Angeles"),
    "KXHIGHTSFO":  (37.6213, -122.3790, False, "America/Los_Angeles"),
    "KXHIGHTNOLA": (29.9934, -90.2581, False, "America/Chicago"),
    "KXLOWTNYC":   (40.7790, -73.9693, True,  "America/New_York"),
    "KXLOWTCHI":   (41.7868, -87.7522, True,  "America/Chicago"),
    "KXLOWTBOS":   (42.3656, -71.0096, True,  "America/New_York"),
    "KXLOWTDC":    (38.8512, -77.0402, True,  "America/New_York"),
    "KXLOWTLAX":   (33.9416, -118.4085, True, "America/Los_Angeles"),
    "KXLOWTMIA":   (25.7932, -80.2906, True,  "America/New_York"),
    "KXLOWTSFO":   (37.6213, -122.3790, True, "America/Los_Angeles"),
    "KXLOWTSEA":   (47.4502, -122.3088, True, "America/Los_Angeles"),
    "KXLOWTPHX":   (33.4373, -112.0078, True, "America/Phoenix"),
}

ENSEMBLE_MODELS = "gfs_seamless,ecmwf_ifs025,icon_seamless,gem_seamless"

def get_distribution(lat, lon, is_low, date_iso, tz):
    var = "temperature_2m_min" if is_low else "temperature_2m_max"
    try:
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
        cols = [kk for kk in d if kk.startswith(var)]
        vals = [d[kk][di] for kk in cols if di < len(d[kk]) and d[kk][di] is not None]
        return [round(v) for v in vals]
    except Exception as e:
        return []

import re

def p_yes_from_subtitle(subtitle, dist):
    if not dist: return None
    n = len(dist)
    s = subtitle.replace("°", "").strip()
    m = re.match(r"(\d+)\s*or above", s, re.IGNORECASE)
    if m: thr = int(m.group(1)); return sum(1 for v in dist if v >= thr) / n
    m = re.match(r"(\d+)\s*or below", s, re.IGNORECASE)
    if m: thr = int(m.group(1)); return sum(1 for v in dist if v <= thr) / n
    m = re.match(r"(\d+)\s*to\s*(\d+)", s)
    if m: a, b = int(m.group(1)), int(m.group(2)); return sum(1 for v in dist if a <= v <= b) / n
    return None

def get_markets_for_series(series, limit=100):
    """Get settled markets for a series."""
    try:
        resp = k.req("GET", "/markets", params={
            "series_ticker": series,
            "status": "settled",
            "limit": limit
        })
        return resp.get("markets", [])
    except Exception as e:
        print(f"  Error fetching markets for {series}: {e}")
        return []

def get_candlesticks(ticker, start_ts, end_ts, period_seconds=60):
    """Get early candlestick data for a market."""
    try:
        resp = k.req("GET", f"/markets/{ticker}/candlesticks", params={
            "start_ts": start_ts,
            "end_ts": end_ts,
            "period_seconds": period_seconds
        })
        return resp.get("candlesticks", [])
    except Exception as e:
        return []

def get_market_details(ticker):
    try:
        resp = k.req("GET", f"/markets/{ticker}")
        return resp.get("market", {})
    except Exception:
        return {}

# ---- Main research ----
print("=" * 80)
print("KALSHI WEATHER CONTRACT OPENING PRICE RESEARCH")
print("=" * 80)
print()

all_results = []
series_summary = {}

for series in WEATHER_SERIES[:8]:  # Start with first 8 to keep it fast
    if series not in STATIONS:
        continue
    lat, lon, is_low, tz = STATIONS[series]
    print(f"\n{'='*60}")
    print(f"Series: {series} ({'LOW' if is_low else 'HIGH'} temp)")
    print(f"{'='*60}")

    markets = get_markets_for_series(series, limit=50)
    if not markets:
        print("  No settled markets found")
        continue

    print(f"  Found {len(markets)} settled markets")

    # Group by event/date
    # Ticker format e.g. KXHIGHNY-26JUN25-B75
    # Extract date from ticker
    date_groups = {}
    for m in markets:
        ticker = m.get("ticker", "")
        # Extract date part
        parts = ticker.split("-")
        if len(parts) >= 2:
            date_str = parts[1]  # e.g. 26JUN25
            if date_str not in date_groups:
                date_groups[date_str] = []
            date_groups[date_str].append(m)

    print(f"  Unique dates: {len(date_groups)}")

    # For each date, get opening prices and compute fair value
    date_results = []

    for date_str, day_markets in sorted(date_groups.items())[:10]:  # Last 10 days
        # Parse date: "26JUN25" -> "2026-06-26" (but wait, 25 = 2025?)
        # Actually format might be DDMONYY
        try:
            dt = datetime.datetime.strptime(date_str, "%d%b%y")
            date_iso = dt.strftime("%Y-%m-%d")
        except:
            continue

        # Find the open_time of first market to know when contract was created
        # Use the earliest close_time to infer creation
        sample = day_markets[0]
        open_time = sample.get("open_time") or sample.get("created_time", "")

        # Get earliest candle for one of the markets
        sample_ticker = sample.get("ticker", "")
        if not sample_ticker:
            continue

        # Convert open_time to unix ts
        try:
            if open_time:
                ot = datetime.datetime.fromisoformat(open_time.replace("Z", "+00:00"))
                start_ts = int(ot.timestamp())
                end_ts = start_ts + 3600  # First hour of trading
            else:
                continue
        except:
            continue

        # Get candlesticks for each contract in this day
        day_open_prices = []
        day_subtitles = []

        for mkt in day_markets:
            ticker = mkt.get("ticker", "")

            candles = get_candlesticks(ticker, start_ts, end_ts, period_seconds=3600)
            if candles:
                first = candles[0]
                # Opening yes price
                open_yes = first.get("yes", {}).get("open")
                if open_yes is not None:
                    day_open_prices.append({
                        "ticker": ticker,
                        "open_yes": open_yes,
                        "subtitle": mkt.get("yes_sub_title") or mkt.get("subtitle", ""),
                        "result": mkt.get("result", "")
                    })

        if not day_open_prices:
            continue

        # Get fair value for this date using open-meteo (only if date is in past ~14 days)
        dist = get_distribution(lat, lon, is_low, date_iso, tz)

        # Compute edge for each contract
        contracts_with_edge = []
        for cp in day_open_prices:
            subtitle = cp["subtitle"]
            p = p_yes_from_subtitle(subtitle, dist) if dist else None
            open_c = cp["open_yes"]
            fair_c = round(p * 100) if p is not None else None
            edge = (fair_c - open_c) if (fair_c is not None and open_c is not None) else None
            result = cp["result"]
            contracts_with_edge.append({
                **cp,
                "fair": fair_c,
                "edge": edge,
                "date": date_iso,
                "open_time": open_time,
            })

        date_results.append({
            "date": date_iso,
            "date_str": date_str,
            "n_contracts": len(day_markets),
            "n_with_candles": len(day_open_prices),
            "contracts": contracts_with_edge,
            "open_time": open_time,
        })

        # Print summary for this date
        edges = [c["edge"] for c in contracts_with_edge if c["edge"] is not None]
        print(f"\n  Date: {date_iso} (opened: {open_time[:16] if open_time else 'unknown'})")
        print(f"  Contracts: {len(day_markets)} total, {len(day_open_prices)} w/ candle data")
        if edges:
            print(f"  Edge (fair - open): mean={statistics.mean(edges):.1f}c, "
                  f"median={statistics.median(edges):.1f}c, "
                  f"min={min(edges):.0f}c, max={max(edges):.0f}c")

        for c in contracts_with_edge[:5]:
            e_str = f"{c['edge']:+.0f}c" if c['edge'] is not None else "  n/a"
            f_str = f"{c['fair']}c" if c['fair'] is not None else " n/a"
            print(f"    {c['subtitle']:<22} open={c['open_yes']:>3}c  fair={f_str:>4}  edge={e_str}  result={c['result']}")

        time.sleep(0.2)  # Rate limit

    series_summary[series] = date_results
    all_results.extend([c for dr in date_results for c in dr["contracts"]])

# ---- Summary ----
print("\n" + "=" * 80)
print("OVERALL SUMMARY")
print("=" * 80)

edges_all = [r["edge"] for r in all_results if r.get("edge") is not None]
if edges_all:
    pos = [e for e in edges_all if e > 0]
    neg = [e for e in edges_all if e < 0]
    print(f"Total contracts analyzed: {len(all_results)}")
    print(f"With fair value: {len(edges_all)}")
    print(f"Mean edge (fair - open): {statistics.mean(edges_all):.2f}c")
    print(f"Median edge: {statistics.median(edges_all):.2f}c")
    print(f"Contracts overpriced (edge<0): {len(neg)} ({100*len(neg)/len(edges_all):.0f}%)")
    print(f"Contracts underpriced (edge>0): {len(pos)} ({100*len(pos)/len(edges_all):.0f}%)")
    print(f"Std dev of edge: {statistics.stdev(edges_all):.2f}c")

# Save raw results
with open("/home/chengyou1368/weather-revisit/opening_price_results.json", "w") as f:
    json.dump({"all_results": all_results, "series_summary": {
        s: [{"date": dr["date"], "open_time": dr["open_time"],
             "n_contracts": dr["n_contracts"], "n_with_candles": dr["n_with_candles"],
             "contracts": dr["contracts"]} for dr in drs]
        for s, drs in series_summary.items()
    }}, f, indent=2, default=str)

print("\nResults saved to opening_price_results.json")
