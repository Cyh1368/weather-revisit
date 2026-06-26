#!/usr/bin/env python3
"""Today's pre-lock trade scan — shows both open event dates."""
import sys, datetime, collections, requests
sys.path.insert(0, '/home/chengyou1368/weather-revisit')
from kalshi_auth import Kalshi
from zoneinfo import ZoneInfo

k = Kalshi()

SERIES = {
    "KXHIGHNY":    ("KNYC", "America/New_York",    False),
    "KXHIGHCHI":   ("KMDW", "America/Chicago",     False),
    "KXHIGHLAX":   ("KLAX", "America/Los_Angeles", False),
    "KXHIGHDEN":   ("KDEN", "America/Denver",      False),
    "KXHIGHMIA":   ("KMIA", "America/New_York",    False),
    "KXHIGHAUS":   ("KAUS", "America/Chicago",     False),
    "KXHIGHPHIL":  ("KPHL", "America/New_York",    False),
    "KXHIGHTBOS":  ("KBOS", "America/New_York",    False),
    "KXHIGHTDC":   ("KDCA", "America/New_York",    False),
    "KXHIGHTDAL":  ("KDFW", "America/Chicago",     False),
    "KXHIGHTHOU":  ("KHOU", "America/Chicago",     False),
    "KXHIGHTOKC":  ("KOKC", "America/Chicago",     False),
    "KXHIGHTPHX":  ("KPHX", "America/Phoenix",     False),
    "KXHIGHTLV":   ("KLAS", "America/Los_Angeles", False),
    "KXHIGHTMIN":  ("KMSP", "America/Chicago",     False),
    "KXHIGHTNOLA": ("KMSY", "America/Chicago",     False),
    "KXHIGHTATL":  ("KATL", "America/New_York",    False),
    "KXHIGHTSATX": ("KSAT", "America/Chicago",     False),
    "KXHIGHTSEA":  ("KSEA", "America/Los_Angeles", False),
    "KXHIGHTSFO":  ("KSFO", "America/Los_Angeles", False),
    "KXLOWTNYC":   ("KNYC", "America/New_York",    True),
    "KXLOWTCHI":   ("KMDW", "America/Chicago",     True),
    "KXLOWTBOS":   ("KBOS", "America/New_York",    True),
    "KXLOWTDC":    ("KDCA", "America/New_York",    True),
    "KXLOWTLAX":   ("KLAX", "America/Los_Angeles", True),
    "KXLOWTMIA":   ("KMIA", "America/New_York",    True),
    "KXLOWTSFO":   ("KSFO", "America/Los_Angeles", True),
    "KXLOWTSEA":   ("KSEA", "America/Los_Angeles", True),
    "KXLOWTPHX":   ("KPHX", "America/Phoenix",     True),
}

AW = "https://aviationweather.gov/api/data/metar"
MONTHS_REV = {1:'JAN',2:'FEB',3:'MAR',4:'APR',5:'MAY',6:'JUN',
              7:'JUL',8:'AUG',9:'SEP',10:'OCT',11:'NOV',12:'DEC'}
MONTHS_FWD = {v: k for k, v in MONTHS_REV.items()}

def c_to_f(c): return round(c * 9/5 + 32)
def ticker_to_date(code):
    """'26JUN25' → date(2026, 6, 25)"""
    return datetime.date(2000+int(code[:2]), MONTHS_FWD[code[2:5]], int(code[5:]))

# Pre-lock model from backtest
CALIBRATED = {
    ("AM",   "≤1°"): 0.86, ("AM",   "≤2°"): 0.78, ("AM",   "≤3°"): 0.53,
    ("AM",   "≤5°"): 0.66, ("AM",   "≤8°"): 0.57, ("AM",   ">8°" ): 0.34,
    ("Noon", "≤1°"): 0.86, ("Noon", "≤2°"): 0.59, ("Noon", "≤3°"): 0.48,
    ("Noon", "≤5°"): 0.34, ("Noon", "≤8°"): 0.20, ("Noon", ">8°" ): 0.09,
    ("PM",   "≤1°"): 0.55, ("PM",   "≤2°"): 0.07, ("PM",   "≤3°"): 0.01,
    ("Eve",  "≤1°"): 0.43, ("Eve",  "≤2°"): 0.01,
}
def hour_bin(h):
    if h < 10: return "AM"
    if h < 14: return "Noon"
    if h < 18: return "PM"
    return "Eve"
def gap_bin(g):
    if g <= 1: return "≤1°"
    if g <= 2: return "≤2°"
    if g <= 3: return "≤3°"
    if g <= 5: return "≤5°"
    if g <= 8: return "≤8°"
    return ">8°"
def predict(hour, gap):
    return CALIBRATED.get((hour_bin(hour), gap_bin(gap)))

# ── Fetch METAR (48h covers both today and yesterday) ────────────────────────
print("Fetching METAR (48h)...")
metar_raw = {}
for series, (icao, tz, is_low) in SERIES.items():
    if icao in metar_raw: continue
    try:
        r = requests.get(AW, params={"ids": icao, "format": "json", "hours": 48}, timeout=15)
        r.raise_for_status()
        metar_raw[icao] = r.json()
    except Exception as e:
        metar_raw[icao] = []

def get_day_extreme_by_hour(icao, tz_name, event_date, is_low):
    """Return {hour_local: running_extreme} for a given event_date."""
    z = ZoneInfo(tz_name)
    obs = []
    for o in metar_raw.get(icao, []):
        ts = o.get("obsTime"); tc = o.get("temp")
        if ts is None or tc is None: continue
        dt = datetime.datetime.fromtimestamp(ts, tz=z)
        if dt.date() == event_date:
            obs.append((dt.hour, dt, c_to_f(tc)))
    if not obs: return {}, None, None
    obs.sort()
    running = float('inf') if is_low else float('-inf')
    snapshots = {}
    for h, dt, f in obs:
        running = min(running, f) if is_low else max(running, f)
        snapshots[h] = running
    latest_f = obs[-1][2]
    latest_age = round((datetime.datetime.now(datetime.timezone.utc) -
                        obs[-1][1].astimezone(datetime.timezone.utc)).total_seconds()/60)
    return snapshots, latest_f, latest_age

# ── Fetch all open markets ────────────────────────────────────────────────────
print("Fetching open markets...")
open_markets = {}
for series in SERIES:
    try:
        resp = k.req("GET", "/markets", params={"series_ticker": series, "status": "open", "limit": 20})
        for m in resp.get("markets", []):
            open_markets[m["ticker"]] = m
    except: pass
print(f"  {len(open_markets)} open contracts across all series\n")

now_utc = datetime.datetime.now(datetime.timezone.utc)

# ── Scan ─────────────────────────────────────────────────────────────────────
rows = []

for ticker, m in open_markets.items():
    series = m.get("series_ticker") or ticker.split("-")[0]
    if series not in SERIES: continue
    icao, tz, is_low = SERIES[series]
    z = ZoneInfo(tz)

    code = ticker.split("-")[1]
    try: event_date = ticker_to_date(code)
    except: continue

    cap = m.get("cap_strike")        # top of range or cap for "X or below"
    floor_s = m.get("floor_strike")  # bottom of range or floor for "X or above"
    subtitle = m.get("yes_sub_title") or m.get("subtitle", "")
    yes_bid = round(float(m.get("yes_bid_dollars") or 0) * 100)
    yes_ask = round(float(m.get("yes_ask_dollars") or 0) * 100)

    # Only cap contracts produce DEAD_NO pre-lock signals (for HIGH)
    # Only floor "X or above" contracts produce DEAD_NO for LOW
    if not is_low:
        if cap is None: continue
        threshold = cap
    else:
        if floor_s is None or cap is not None: continue  # "X or above" only
        threshold = floor_s

    hourly, latest_f, age_min = get_day_extreme_by_hour(icao, tz, event_date, is_low)
    if not hourly:
        continue

    current_extreme = hourly.get(max(hourly), None)
    if current_extreme is None: continue

    if not is_low:
        locked = current_extreme > threshold
        gap = 0 if locked else threshold - current_extreme
    else:
        locked = current_extreme < threshold
        gap = 0 if locked else current_extreme - threshold

    # Current local hour for signal assessment
    now_local = now_utc.astimezone(z)
    hour_now = now_local.hour

    p_now = predict(hour_now, gap) if not locked else 1.0

    # RETROACTIVE: when during the day did P first hit ≥86%?
    signal_hour = None
    signal_gap = None
    for h in sorted(hourly.keys()):
        ext_at_h = hourly[h]
        if not is_low:
            g = threshold - ext_at_h
            lk = ext_at_h > threshold
        else:
            g = ext_at_h - threshold
            lk = ext_at_h < threshold
        if lk:
            break  # fully locked, stop
        p = predict(h, g)
        if p is not None and p >= 0.86 and signal_hour is None:
            signal_hour = h
            signal_gap = g

    rows.append({
        "ticker": ticker, "series": series, "subtitle": subtitle,
        "event_date": event_date, "icao": icao, "tz": tz, "is_low": is_low,
        "threshold": threshold, "current_extreme": current_extreme,
        "latest_f": latest_f, "age_min": age_min,
        "yes_bid": yes_bid, "yes_ask": yes_ask,
        "locked": locked, "gap": gap,
        "p_now": p_now, "hour_now": hour_now,
        "signal_hour": signal_hour, "signal_gap": signal_gap,
    })

# ── Output ───────────────────────────────────────────────────────────────────
print(f"Scan time: {now_utc.strftime('%Y-%m-%d %H:%M UTC')} | Today = June 25  |  Tomorrow = June 26\n")

for event_date in sorted(set(r["event_date"] for r in rows)):
    day_rows = [r for r in rows if r["event_date"] == event_date]
    print(f"{'='*100}")
    print(f"  EVENT DATE: {event_date}  ({len(day_rows)} cap/floor contracts open)")
    print(f"{'='*100}")

    locked_rows   = [r for r in day_rows if r["locked"]]
    signal_rows   = [r for r in day_rows if not r["locked"] and r["signal_hour"] is not None]
    nosignal_rows = [r for r in day_rows if not r["locked"] and r["signal_hour"] is None]

    # ── SECTION A: Contracts that triggered a pre-lock signal today ──────────
    print(f"\n  A) PRE-LOCK SIGNAL FIRED during trading day ({len(signal_rows)} contracts)")
    print(f"  {'Ticker':<38} {'Sub':<22} {'Cap':>4} {'Signal@':>8} {'Gap':>5} {'P':>5}  "
          f"{'YES bid/ask':>11}  {'Daily max':>10}  {'Outcome'}")
    print(f"  {'-'*110}")
    for r in sorted(signal_rows, key=lambda x: (x["series"], x["threshold"])):
        outcome = "DEAD_NO ✓" if r["locked"] else f"still open (gap={r['gap']:.0f}°)"
        # What's the implied settlement?
        if r["locked"]:
            pred = "→ settles NO  (buy NO wins)"
        else:
            p = r["p_now"]
            pred = f"→ {p*100:.0f}% NO" if p else "→ ?"
        print(f"  {r['ticker']:<38} {r['subtitle']:<22} {r['threshold']:>4}°  "
              f"h={r['signal_hour']:02d}:xx  {r['signal_gap']:>4.1f}°  "
              f"{CALIBRATED.get((hour_bin(r['signal_hour']), gap_bin(r['signal_gap'])),0)*100:>4.0f}%  "
              f"{r['yes_bid']:>4}/{r['yes_ask']:>3}c  "
              f"max={r['current_extreme']:>3}°  {pred}")

    # ── SECTION B: Already locked (no signal opportunity — market priced it) ─
    print(f"\n  B) LOCKED, no early signal (gap was >2° all day) ({len(locked_rows)} contracts)")
    print(f"  {'Ticker':<38} {'Sub':<22} {'Cap':>4}  {'DayMax':>7}  {'YES bid/ask':>11}  Note")
    print(f"  {'-'*100}")
    for r in sorted(locked_rows, key=lambda x: x["series"])[:15]:
        print(f"  {r['ticker']:<38} {r['subtitle']:<22} {r['threshold']:>4}°  "
              f"max={r['current_extreme']:>3}°  {r['yes_bid']:>4}/{r['yes_ask']:>3}c  "
              f"exceeded by {r['current_extreme']-r['threshold']:.0f}° — market already priced to 0/1c")
    if len(locked_rows) > 15:
        print(f"  ... and {len(locked_rows)-15} more")

    # ── SECTION C: Still uncertain / no signal ───────────────────────────────
    if nosignal_rows and event_date == datetime.date(2026, 6, 26):
        print(f"\n  C) TOMORROW's contracts — no METAR yet for Jun 26 ({len(nosignal_rows)} contracts)")
        print(f"  (Markets opened today at 10am ET; temp recording starts tomorrow morning)")
        print(f"  {'Ticker':<38} {'Sub':<22} {'Cap':>4}  {'YES bid/ask':>11}")
        print(f"  {'-'*80}")
        for r in sorted(nosignal_rows, key=lambda x: (x["series"], x["threshold"]))[:10]:
            print(f"  {r['ticker']:<38} {r['subtitle']:<22} {r['threshold']:>4}°  "
                  f"{r['yes_bid']:>4}/{r['yes_ask']:>3}c")
        if len(nosignal_rows) > 10:
            print(f"  ... and {len(nosignal_rows)-10} more")

# ── Summary ──────────────────────────────────────────────────────────────────
today_signal = [r for r in rows if r["event_date"] == datetime.date(2026, 6, 25) and r["signal_hour"] is not None]
print(f"\n{'='*100}")
print(f"SUMMARY — June 25 pre-lock signals that would have executed today:")
print(f"{'='*100}")
if today_signal:
    total_trades = len(today_signal)
    locked_wins = sum(1 for r in today_signal if r["locked"])
    print(f"  Signals fired: {total_trades}")
    print(f"  Already confirmed locked (will settle NO): {locked_wins}/{total_trades}")
    entry_c = 84  # buy NO at up to 84c per backtest rule
    import math
    fee = 0.07 * (entry_c/100) * (1 - entry_c/100) * 100
    edge = 100 - entry_c - fee
    print(f"  Entry: buy NO at {entry_c}c  |  Fee: ~{fee:.1f}c  |  Edge if win: +{edge:.1f}c")
    print(f"  Estimated PnL if all wins: +{locked_wins * edge:.1f}c  ({locked_wins * edge / 100:.2f} USD)")
    print()
    print(f"  {'Ticker':<38} {'Sub':<22} {'Signal at':<10} {'Entry h'} {'Status'}")
    for r in sorted(today_signal, key=lambda x: x["signal_hour"]):
        status = "CONFIRMED NO ✓" if r["locked"] else f"gap={r['gap']:.0f}° still open"
        print(f"  {r['ticker']:<38} {r['subtitle']:<22} h={r['signal_hour']:02d}  "
              f"gap={r['signal_gap']:.1f}°  {status}")
else:
    print("  No signals fired today.")
