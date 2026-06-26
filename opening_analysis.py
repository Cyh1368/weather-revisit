#!/usr/bin/env python3
"""
Kalshi weather contract opening price research.

Since the Kalshi API doesn't expose historical candlestick/trade price data for
settled markets, we do three things:
  1. Structure analysis: when are contracts created, how many per location/day.
  2. Live fair-value audit: for currently-open markets (just created ~yesterday),
     compare market prices to ensemble fair value → proxy for opening-day mispricing.
  3. Outcome bias check: on settled markets, look at the distribution of
     resolution outcomes vs what market prices implied.
"""
import sys, json, datetime, statistics, re, time
sys.path.insert(0, '/home/chengyou1368/weather-revisit')
from kalshi_auth import Kalshi
import requests

k = Kalshi()

WEATHER_SERIES = [
    "KXHIGHNY", "KXHIGHCHI", "KXHIGHLAX", "KXHIGHDEN", "KXHIGHMIA",
    "KXHIGHAUS", "KXHIGHPHIL", "KXHIGHTBOS", "KXHIGHTDC", "KXHIGHTSFO",
    "KXHIGHTMIN", "KXHIGHTSEA", "KXHIGHTLV", "KXHIGHTDAL",
    "KXHIGHTHOU", "KXHIGHTOKC", "KXHIGHTPHX", "KXHIGHTATL",
    "KXHIGHTSATX", "KXHIGHTNOLA",
    "KXLOWTNYC", "KXLOWTCHI", "KXLOWTBOS",
    "KXLOWTDC", "KXLOWTLAX", "KXLOWTMIA", "KXLOWTSFO", "KXLOWTSEA", "KXLOWTPHX",
]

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
    "KXHIGHTNOLA": (29.9934, -90.2581, False, "America/Chicago"),
    "KXHIGHTATL":  (33.6407, -84.4277, False, "America/New_York"),
    "KXHIGHTSATX": (29.5338, -98.4698, False, "America/Chicago"),
    "KXHIGHTSEA":  (47.4502, -122.3088, False, "America/Los_Angeles"),
    "KXHIGHTSFO":  (37.6213, -122.3790, False, "America/Los_Angeles"),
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
        if date_iso not in times: return []
        di = times.index(date_iso)
        cols = [kk for kk in d if kk.startswith(var)]
        vals = [d[kk][di] for kk in cols if di < len(d[kk]) and d[kk][di] is not None]
        return [round(v) for v in vals]
    except Exception as e:
        return []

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

def price_c(val):
    """Convert dollars string to cents int."""
    try: return round(float(val) * 100)
    except: return None

# ============================================================
print("=" * 75)
print("PART 1: STRUCTURAL ANALYSIS — When are contracts created?")
print("=" * 75)

# Use KXHIGHNY as a sample to understand timing
sample_resp = k.req("GET", "/markets", params={"series_ticker": "KXHIGHNY", "status": "settled", "limit": 100})
sample_markets = sample_resp.get("markets", [])

# Group by event date
from collections import defaultdict
by_event = defaultdict(list)
for m in sample_markets:
    by_event[m["event_ticker"]].append(m)

print(f"\nKXHIGHNY: {len(sample_markets)} settled markets across {len(by_event)} events")
print(f"\nTiming for last 5 events:")
print(f"{'Event':25} {'Created':22} {'Open':22} {'Close':22} {'#Contracts'}")
print("-" * 105)

creation_lags = []  # lag from created to event day
open_lags = []      # lag from open_time to event day
contracts_per_event = []

for event_ticker in sorted(by_event.keys())[-5:]:
    ms = by_event[event_ticker]
    m0 = ms[0]
    created = m0.get("created_time", "")
    open_t  = m0.get("open_time", "")
    close_t = m0.get("close_time", "")

    # The event date is embedded in the ticker: KXHIGHNY-26JUN24
    date_part = event_ticker.split("-")[1]  # e.g. "26JUN24"
    try:
        event_dt = datetime.datetime.strptime(date_part, "%d%b%y").replace(tzinfo=datetime.timezone.utc)
    except: continue

    if created:
        ct = datetime.datetime.fromisoformat(created.replace("Z", "+00:00"))
        lag_h = (event_dt - ct.replace(hour=0, minute=0, second=0, microsecond=0)).total_seconds() / 3600
        creation_lags.append(lag_h)

    if open_t:
        ot = datetime.datetime.fromisoformat(open_t.replace("Z", "+00:00"))
        lag_h2 = (event_dt - ot).total_seconds() / 3600
        open_lags.append(lag_h2)

    contracts_per_event.append(len(ms))

    print(f"{event_ticker:25} {created[:19]:22} {open_t[:19]:22} {close_t[:19]:22} {len(ms)}")

print(f"\nAcross all {len(by_event)} events:")
if creation_lags:
    print(f"  Avg hours from contract CREATION to event day: {statistics.mean(creation_lags):.1f}h")
if open_lags:
    print(f"  Avg hours from trading OPEN to event day:      {statistics.mean(open_lags):.1f}h")
if contracts_per_event:
    print(f"  Contracts per event: mean={statistics.mean(contracts_per_event):.1f} "
          f"min={min(contracts_per_event)} max={max(contracts_per_event)}")

# Count across all series
print(f"\nContracts per event across all weather series:")
all_series_counts = {}
for series in WEATHER_SERIES[:12]:
    try:
        resp = k.req("GET", "/markets", params={"series_ticker": series, "status": "settled", "limit": 50})
        ms = resp.get("markets", [])
        be = defaultdict(list)
        for m in ms:
            be[m["event_ticker"]].append(m)
        counts = [len(v) for v in be.values()]
        if counts:
            all_series_counts[series] = counts
            print(f"  {series:20} events={len(be):3}  contracts/event: mean={statistics.mean(counts):.1f}  [{min(counts)}-{max(counts)}]")
        time.sleep(0.1)
    except Exception as e:
        print(f"  {series:20} error: {e}")

# ============================================================
print("\n\n" + "=" * 75)
print("PART 2: LIVE FAIR-VALUE AUDIT — Currently open markets (≈ opening day)")
print("=" * 75)
print("(Markets open ~1 day before event, so current price ≈ opening price)")
print()

today = datetime.date.today()
tomorrow = today + datetime.timedelta(days=1)

all_edges = []
by_type = {"bucket": [], "extreme_above": [], "extreme_below": []}

for series in WEATHER_SERIES:
    if series not in STATIONS:
        continue
    lat, lon, is_low, tz = STATIONS[series]

    try:
        resp = k.req("GET", "/markets", params={"series_ticker": series, "status": "open", "limit": 50})
        markets = resp.get("markets", [])
    except:
        continue

    if not markets:
        continue

    # Find markets for tomorrow (the fresh ones opened today)
    tmr_str = tomorrow.strftime("%d%b%y").upper()
    fresh = [m for m in markets if tmr_str in m.get("event_ticker", "").upper()]

    if not fresh:
        # fallback: try today
        tod_str = today.strftime("%d%b%y").upper()
        fresh = [m for m in markets if tod_str in m.get("event_ticker", "").upper()]

    if not fresh:
        continue

    # Get distribution for the event date
    event_ticker = fresh[0]["event_ticker"]
    date_part = event_ticker.split("-")[1]
    try:
        event_dt = datetime.datetime.strptime(date_part, "%d%b%y")
        date_iso = event_dt.strftime("%Y-%m-%d")
    except:
        continue

    dist = get_distribution(lat, lon, is_low, date_iso, tz)
    if not dist:
        continue

    series_label = f"{series} {'(LOW)' if is_low else '(HIGH)'}"
    print(f"\n{series_label} — event {date_iso} — ensemble n={len(dist)} mean={statistics.mean(dist):.1f}°F")
    print(f"  {'Subtitle':<22} {'Bid':>5} {'Ask':>5} {'Mid':>5} {'Fair':>5} {'Edge':>6} {'Type'}")
    print(f"  {'-'*22} {'-'*5} {'-'*5} {'-'*5} {'-'*5} {'-'*6} {'-'*10}")

    for m in sorted(fresh, key=lambda x: x.get("floor_strike", x.get("cap_strike", 0)) or 0):
        subtitle = m.get("yes_sub_title") or m.get("subtitle", "")
        bid_c = price_c(m.get("yes_bid_dollars"))
        ask_c = price_c(m.get("yes_ask_dollars"))

        if bid_c is None or ask_c is None:
            continue

        mid = (bid_c + ask_c) / 2
        p = p_yes_from_subtitle(subtitle, dist)
        fair = round(p * 100) if p is not None else None
        edge = (fair - mid) if fair is not None else None

        # Classify contract type
        s = subtitle.replace("°", "").strip()
        if re.match(r"\d+\s*or above", s, re.IGNORECASE): ctype = "extreme_above"
        elif re.match(r"\d+\s*or below", s, re.IGNORECASE): ctype = "extreme_below"
        else: ctype = "bucket"

        if edge is not None:
            all_edges.append({"series": series, "date": date_iso, "subtitle": subtitle,
                               "bid": bid_c, "ask": ask_c, "mid": mid, "fair": fair,
                               "edge": edge, "type": ctype})
            by_type[ctype].append(edge)

        e_str = f"{edge:+.0f}c" if edge is not None else "  n/a"
        f_str = f"{fair}c" if fair is not None else " n/a"
        print(f"  {subtitle:<22} {str(bid_c):>5} {str(ask_c):>5} {mid:>5.1f} {f_str:>5} {e_str:>6}  {ctype}")

    time.sleep(0.3)

# ============================================================
print("\n\n" + "=" * 75)
print("PART 3: SETTLEMENT OUTCOME BIAS — Are certain buckets systematically wrong?")
print("=" * 75)

# For settled markets, look at what prices were at settlement vs result
# We'll use previous_yes_bid/ask as a proxy for end-of-day pre-settlement price
settled_analysis = []
for series in WEATHER_SERIES[:10]:
    try:
        resp = k.req("GET", "/markets", params={"series_ticker": series, "status": "settled", "limit": 100})
        for m in resp.get("markets", []):
            result = m.get("result", "")
            last_price = price_c(m.get("last_price_dollars"))
            subtitle = m.get("yes_sub_title") or m.get("subtitle", "")
            if result and last_price is not None:
                s = subtitle.replace("°", "").strip()
                if re.match(r"\d+\s*or above", s, re.IGNORECASE): ctype = "extreme_above"
                elif re.match(r"\d+\s*or below", s, re.IGNORECASE): ctype = "extreme_below"
                else: ctype = "bucket"
                settled_analysis.append({
                    "series": series,
                    "subtitle": subtitle,
                    "result": result,
                    "last_price": last_price,
                    "ctype": ctype
                })
        time.sleep(0.1)
    except: pass

print(f"\nAnalyzing {len(settled_analysis)} settled contracts")

# Group by type and look at average last price when YES vs NO
for ctype in ["bucket", "extreme_above", "extreme_below"]:
    rows = [r for r in settled_analysis if r["ctype"] == ctype]
    yes_rows = [r for r in rows if r["result"] == "yes"]
    no_rows  = [r for r in rows if r["result"] == "no"]

    if not rows: continue

    print(f"\n  {ctype.upper()} ({len(rows)} contracts, {len(yes_rows)} YES, {len(no_rows)} NO):")

    if yes_rows:
        yes_prices = [r["last_price"] for r in yes_rows]
        print(f"    YES outcomes: avg last_price = {statistics.mean(yes_prices):.1f}c (expected ~95c)")
    if no_rows:
        no_prices = [r["last_price"] for r in no_rows]
        print(f"    NO outcomes:  avg last_price = {statistics.mean(no_prices):.1f}c (expected ~5c)")

    # Expected last price of a YES-settling market if you bought early at X
    # Look at NO-resolving markets: was the last price low (market agreed it was NO)
    # or high (market was surprised)?
    no_high = [r for r in no_rows if r["last_price"] and r["last_price"] > 20]
    yes_low  = [r for r in yes_rows if r["last_price"] and r["last_price"] < 80]
    if no_high or yes_low:
        print(f"    Surprising outcomes: {len(no_high)} resolved NO but last_price>20c, "
              f"{len(yes_low)} resolved YES but last_price<80c")

# ============================================================
print("\n\n" + "=" * 75)
print("PART 4: LIVE AUDIT SUMMARY")
print("=" * 75)

if all_edges:
    edges = [r["edge"] for r in all_edges]
    print(f"\nTotal live contracts with fair value computed: {len(all_edges)}")
    print(f"Mean edge (fair − mid): {statistics.mean(edges):+.2f}c")
    print(f"Median edge:            {statistics.median(edges):+.2f}c")

    pos = [e for e in edges if e > 5]
    neg = [e for e in edges if e < -5]
    neut = [e for e in edges if -5 <= e <= 5]
    print(f"Significantly underpriced (edge > +5c): {len(pos)} ({100*len(pos)/len(edges):.0f}%)")
    print(f"Fairly priced (|edge| ≤ 5c):            {len(neut)} ({100*len(neut)/len(edges):.0f}%)")
    print(f"Significantly overpriced (edge < -5c):  {len(neg)} ({100*len(neg)/len(edges):.0f}%)")

    print("\nBy contract type:")
    for ctype, type_edges in by_type.items():
        if type_edges:
            print(f"  {ctype:20} n={len(type_edges):3}  mean={statistics.mean(type_edges):+.1f}c  "
                  f"median={statistics.median(type_edges):+.1f}c")

    # Show biggest mispricings
    print("\nTop 10 most underpriced contracts (best buy opportunities):")
    top = sorted(all_edges, key=lambda x: x["edge"], reverse=True)[:10]
    for r in top:
        print(f"  {r['series']:20} {r['subtitle']:22} mid={r['mid']:.0f}c  fair={r['fair']}c  edge={r['edge']:+.0f}c")

    print("\nTop 10 most overpriced contracts (best short opportunities):")
    bot = sorted(all_edges, key=lambda x: x["edge"])[:10]
    for r in bot:
        print(f"  {r['series']:20} {r['subtitle']:22} mid={r['mid']:.0f}c  fair={r['fair']}c  edge={r['edge']:+.0f}c")

# Save
with open("/home/chengyou1368/weather-revisit/opening_analysis_results.json", "w") as f:
    json.dump({"live_edges": all_edges, "settled": settled_analysis}, f, indent=2, default=str)
print("\nResults saved to opening_analysis_results.json")
