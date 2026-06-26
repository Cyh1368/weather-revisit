#!/usr/bin/env python3
"""
Pre-lock forecasting: backtest  (corrected)
============================================
The bug in v1: we only built rows from events where the final temp DID exceed the cap
(all DEAD_NO outcomes) → trivially 100% win rate, zero negative class.

Fix: for every (event, cap) pair — whether the cap was exceeded or not — build
hourly rows.  A row at hour H, gap G has outcome=1 iff the final temp eventually
exceeded the cap.  This gives a genuine binary classification problem.

Dataset:
  - All settled HIGH-temp markets → expiration_value (final temp), caps for each bucket
  - METAR history → hourly current_max on that date
  - Row: (hour_local, gap=cap−current_max, will_exceed_cap)

Model: purely empirical — P(will_exceed | gap, hour) from training bins.
Backtest: time-split 60/40 (chronological), buy NO when P > breakeven price.
Anti-overfitting checks: calibration plot, ROI sensitivity to threshold.
"""
import sys, json, datetime, time, statistics, collections
sys.path.insert(0, '/home/chengyou1368/weather-revisit')
from kalshi_auth import Kalshi
import requests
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
}
# Focus on HIGH temp only for clarity; LOW temp has a mirror-image logic

MONTHS = {v: i for i, v in enumerate(
    ['JAN','FEB','MAR','APR','MAY','JUN','JUL','AUG','SEP','OCT','NOV','DEC'], 1)}

def c_to_f(c): return round(c * 9 / 5 + 32)

# ── Step 1: Settled markets → (event_date, station, all_caps, final_temp) ────
print("=== Step 1: Fetching settled markets ===")

events = {}   # event_ticker → {date, icao, tz, final_temp, caps: set}
station_dates = collections.defaultdict(set)

for series, (icao, tz, is_low) in SERIES.items():
    try:
        resp = k.req("GET", "/markets", params={
            "series_ticker": series, "status": "settled", "limit": 100})
        markets = resp.get("markets", [])
    except Exception as e:
        print(f"  {series}: error {e}"); continue

    by_event = collections.defaultdict(list)
    for m in markets:
        by_event[m["event_ticker"]].append(m)

    for event_ticker, ms in by_event.items():
        code = event_ticker.split("-")[1]
        try:
            yy = 2000 + int(code[:2])
            mo = MONTHS[code[2:5]]
            dd = int(code[5:])
            event_date = datetime.date(yy, mo, dd)
        except:
            continue

        # Final temperature from any market in this event
        final_temp = None
        for m in ms:
            try:
                ev = m.get("expiration_value")
                if ev is not None:
                    final_temp = float(ev); break
            except: pass
        if final_temp is None:
            continue

        # Collect all CAPS (top of each range bucket) — these are the thresholds we trade against
        caps = set()
        for m in ms:
            cap = m.get("cap_strike")
            if cap is not None:
                caps.add(cap)

        if not caps:
            continue

        events[event_ticker] = {
            "date": event_date, "icao": icao, "tz": tz,
            "final_temp": final_temp, "caps": caps, "series": series
        }
        station_dates[icao].add(str(event_date))

    time.sleep(0.05)

print(f"  Events with caps: {len(events)}")
print(f"  Station-date pairs to fetch: {sum(len(v) for v in station_dates.values())}")

# ── Step 2: METAR history per station ────────────────────────────────────────
print("\n=== Step 2: Fetching METAR (720h) per station ===")
AW = "https://aviationweather.gov/api/data/metar"
metar_cache = {}

for icao in station_dates:
    try:
        r = requests.get(AW, params={"ids": icao, "format": "json", "hours": 720}, timeout=30)
        r.raise_for_status()
        metar_cache[icao] = r.json()
        print(f"  {icao}: {len(metar_cache[icao])} obs")
        time.sleep(0.1)
    except Exception as e:
        print(f"  {icao}: ERROR {e}")

# Pre-index METAR by (icao, date) → sorted [(dt_local, F)]
metar_by_station_date = collections.defaultdict(list)
for icao, obs_list in metar_cache.items():
    for o in obs_list:
        ts = o.get("obsTime"); temp_c = o.get("temp")
        if ts is None or temp_c is None: continue
        metar_by_station_date[(icao, None)].append((ts, temp_c))  # raw, will sort later

def get_hourly_maxima(icao, date, tz_name):
    """Return {hour_local: running_max_F_up_to_end_of_that_hour}."""
    z = ZoneInfo(tz_name)
    key = (icao, date)
    if key not in metar_by_station_date:
        # build from cache
        for o in metar_cache.get(icao, []):
            ts = o.get("obsTime"); temp_c = o.get("temp")
            if ts is None or temp_c is None: continue
            dt_local = datetime.datetime.fromtimestamp(ts, tz=z)
            d = dt_local.date()
            metar_by_station_date[(icao, d)].append((dt_local, c_to_f(temp_c)))
    obs = metar_by_station_date.get((icao, date), [])
    if not obs: return {}
    obs_sorted = sorted(obs)
    running_max = float('-inf')
    snapshots = {}
    for dt_local, f in obs_sorted:
        running_max = max(running_max, f)
        snapshots[dt_local.hour] = running_max
    return snapshots

# Rebuild the index properly
metar_by_station_date.clear()
for icao, obs_list in metar_cache.items():
    for o in obs_list:
        ts = o.get("obsTime"); temp_c = o.get("temp")
        if ts is None or temp_c is None: continue
        for tz_name in set(v[1] for v in SERIES.values() if v[0] == icao):
            z = ZoneInfo(tz_name)
            dt_local = datetime.datetime.fromtimestamp(ts, tz=z)
            metar_by_station_date[(icao, dt_local.date())].append((dt_local, c_to_f(temp_c)))

# ── Step 3: Build feature rows (BOTH positive and negative examples) ──────────
print("\n=== Step 3: Building feature rows (all class outcomes) ===")

feature_rows = []

for event_ticker, ev in events.items():
    icao = ev["icao"]; tz = ev["tz"]
    date = ev["date"]; final_temp = ev["final_temp"]

    hourly = {}
    z = ZoneInfo(tz)
    obs_for_day = sorted(metar_by_station_date.get((icao, date), []))
    if len(obs_for_day) < 3:
        continue

    running_max = float('-inf')
    for dt_local, f in obs_for_day:
        running_max = max(running_max, f)
        hourly[dt_local.hour] = running_max

    for cap in ev["caps"]:
        # outcome: will the final temp exceed this cap? (= will this bucket resolve NO?)
        outcome = 1 if final_temp > cap else 0

        for hour in range(6, 22):
            if hour not in hourly:
                continue
            current_max = hourly[hour]

            if current_max > cap:
                # Already locked at this hour — market knows, skip (not a pre-lock signal)
                break  # all subsequent hours also locked

            gap = cap - current_max   # degrees remaining to threshold (always > 0 here)

            feature_rows.append({
                "series": ev["series"],
                "icao": icao,
                "date": date,
                "hour": hour,
                "gap": gap,
                "cap": cap,
                "current_max": current_max,
                "final_temp": final_temp,
                "outcome": outcome,   # 1 = cap exceeded at end of day, 0 = not exceeded
            })

print(f"  Total feature rows: {len(feature_rows)}")
pos = sum(1 for r in feature_rows if r["outcome"] == 1)
neg = sum(1 for r in feature_rows if r["outcome"] == 0)
print(f"  Positive (will lock): {pos} ({100*pos/len(feature_rows):.0f}%)")
print(f"  Negative (won't lock): {neg} ({100*neg/len(feature_rows):.0f}%)")

# ── Step 4: Time-split 60/40 ─────────────────────────────────────────────────
print("\n=== Step 4: Train/test split (chronological 60/40) ===")
all_dates = sorted(set(r["date"] for r in feature_rows))
split_idx = int(len(all_dates) * 0.60)
train_cutoff = all_dates[split_idx]
train = [r for r in feature_rows if r["date"] < train_cutoff]
test  = [r for r in feature_rows if r["date"] >= train_cutoff]
print(f"  Train: {len(train)} rows  (up to {train_cutoff})")
print(f"  Test:  {len(test)} rows   (from {train_cutoff})")

# ── Step 5: Calibrated empirical model ───────────────────────────────────────
print("\n=== Step 5: Empirical P(will_lock | gap, hour) — train set ===")

def gap_bin(g):
    if g <= 1:  return "≤1°"
    if g <= 2:  return "≤2°"
    if g <= 3:  return "≤3°"
    if g <= 5:  return "≤5°"
    if g <= 8:  return "≤8°"
    return ">8°"

def hour_bin(h):
    if h < 10:  return "AM"    # 6-9am
    if h < 14:  return "Noon"  # 10am-1pm
    if h < 18:  return "PM"    # 2-5pm
    return "Eve"               # 6pm+

lookup = collections.defaultdict(lambda: collections.defaultdict(list))
for r in train:
    lookup[hour_bin(r["hour"])][gap_bin(r["gap"])].append(r["outcome"])

print(f"\n  P(will_lock) — rows show gap, columns show time of day")
print(f"  {'Gap':>6} | {'AM(6-9)':>13} {'Noon(10-1)':>13} {'PM(2-5)':>13} {'Eve(6+)':>13}")
print(f"  {'-'*57}")
calibrated = {}
for gb in ["≤1°","≤2°","≤3°","≤5°","≤8°",">8°"]:
    cells = []
    for hb in ["AM","Noon","PM","Eve"]:
        outcomes = lookup[hb].get(gb, [])
        if len(outcomes) >= 5:
            p = statistics.mean(outcomes)
            calibrated[(hb, gb)] = p
            cells.append(f"{p*100:>4.0f}% n={len(outcomes):>3}")
        else:
            cells.append(f"{'n/a':>13}")
    print(f"  {gb:>6} | {'  '.join(c for c in cells)}")

def predict(hour, gap):
    hb = hour_bin(hour); gb = gap_bin(gap)
    if (hb, gb) in calibrated:
        return calibrated[(hb, gb)]
    # Fallback: same gap, wider time bucket
    for fb in ["AM","Noon","PM","Eve"]:
        if (fb, gb) in calibrated:
            return calibrated[(fb, gb)]
    return None

# ── Step 6: Backtest ──────────────────────────────────────────────────────────
print("\n\n=== Step 6: Backtest on test set ===")
print("Entry assumption: to buy NO at probability P, we pay (100-P*100+buffer)c")
print("i.e. we require model_P > entry_price to have positive EV.\n")

FEE_RATE = 0.07

def kalshi_fee(p_cents):
    p = p_cents / 100.0
    return FEE_RATE * p * (1 - p) * 100

# For each (series, date, cap): take the FIRST hour the signal fires
# (realistic: we enter as soon as our model fires, not at end of day)
def run_backtest(conf_thresh, max_no_price):
    """Buy NO at max_no_price when P(lock) > conf_thresh.
    One trade per (series, date, cap) at the earliest qualifying hour."""
    seen = {}
    trades = []
    for r in sorted(test, key=lambda x: (x["series"], x["date"], x["cap"], x["hour"])):
        key = (r["series"], str(r["date"]), r["cap"])
        if key in seen:
            continue
        p = predict(r["hour"], r["gap"])
        if p is None or p < conf_thresh:
            continue
        seen[key] = True
        f = kalshi_fee(max_no_price)
        pnl = (100 - max_no_price - f) if r["outcome"] == 1 else (-max_no_price - f)
        trades.append({**r, "p": p, "pnl": pnl, "won": r["outcome"] == 1,
                       "entry_c": max_no_price})
    return trades

print(f"{'Thresh':>8} {'Entry NO':>9} {'Trades':>7} {'Win%':>7} {'Avg PnL':>9} "
      f"{'Total PnL':>11} {'ROI%':>7} {'Verdict'}")
print("-" * 72)

scenarios = [
    (0.70, 65), (0.75, 70), (0.80, 75), (0.85, 80),
    (0.88, 83), (0.90, 85), (0.92, 87), (0.95, 90),
]
best = None
for conf_thresh, entry_c in scenarios:
    trades = run_backtest(conf_thresh, entry_c)
    if not trades:
        print(f"{conf_thresh:>8.0%} {entry_c:>8}c {'0':>7}")
        continue
    win_rate = sum(1 for t in trades if t["won"]) / len(trades)
    total_pnl = sum(t["pnl"] for t in trades)
    avg_pnl = statistics.mean(t["pnl"] for t in trades)
    roi = total_pnl / (entry_c * len(trades)) * 100
    verdict = "✓ PROFIT" if total_pnl > 0 else "✗ LOSS"
    print(f"{conf_thresh:>8.0%} {entry_c:>8}c {len(trades):>7} {win_rate*100:>6.1f}% "
          f"{avg_pnl:>+8.1f}c {total_pnl:>+10.1f}c {roi:>+6.1f}%  {verdict}")
    if best is None or total_pnl > best[0]:
        best = (total_pnl, conf_thresh, entry_c, trades)

# ── Step 7: Calibration ──────────────────────────────────────────────────────
print("\n\n=== Step 7: Calibration on test set ===")
print("(Does model P actually match observed win rate? Tests for overfitting.)")

# All test predictions regardless of threshold
all_preds = []
for r in test:
    p = predict(r["hour"], r["gap"])
    if p is not None:
        all_preds.append((p, r["outcome"]))

bins = collections.defaultdict(list)
for p, out in all_preds:
    b = round(p * 20) / 20  # 5% bins
    bins[b].append(out)

print(f"\n  {'Pred P':>8} {'Obs win%':>9} {'N':>5}  {'Calibrated?'}")
print(f"  {'-'*40}")
errors = []
for b in sorted(bins):
    outs = bins[b]; n = len(outs)
    if n < 3: continue
    obs = statistics.mean(outs)
    diff = abs(obs - b)
    errors.append(diff)
    flag = "✓" if diff < 0.08 else f"✗ off {diff*100:+.0f}pp"
    print(f"  {b:>8.0%} {obs*100:>8.1f}% {n:>5}  {flag}")

if errors:
    print(f"\n  Mean calibration error: {statistics.mean(errors)*100:.1f}pp "
          f"({'good' if statistics.mean(errors) < 0.08 else 'needs improvement'})")

# ── Step 8: Best strategy breakdown ──────────────────────────────────────────
if best:
    total_pnl, conf_thresh, entry_c, trades = best
    print(f"\n\n=== Step 8: Best strategy — {conf_thresh:.0%} threshold, NO at {entry_c}c ===")
    wins = [t for t in trades if t["won"]]
    losses = [t for t in trades if not t["won"]]
    print(f"  Trades: {len(trades)}, Wins: {len(wins)}, Losses: {len(losses)}")
    print(f"  Win rate: {len(wins)/len(trades)*100:.1f}%  "
          f"Breakeven at this entry: {entry_c:.0f}% ({entry_c}c)")
    print(f"  Total PnL: {total_pnl:+.1f}c  ({total_pnl/100:.2f} USD equivalent per contract set)")

    print(f"\n  Win rate by hour-of-day signal:")
    by_h = collections.defaultdict(list)
    for t in trades: by_h[t["hour"]].append(t["won"])
    for h in sorted(by_h):
        ws = by_h[h]; n = len(ws); wr = statistics.mean(ws)
        print(f"    Hour {h:2d}: {n:4d} trades, {wr*100:5.1f}% win rate")

    print(f"\n  Win rate by gap to threshold:")
    by_g = collections.defaultdict(list)
    for t in trades: by_g[gap_bin(t["gap"])].append(t["won"])
    for gb in ["≤1°","≤2°","≤3°","≤5°","≤8°",">8°"]:
        if gb in by_g:
            ws = by_g[gb]; wr = statistics.mean(ws)
            print(f"    Gap {gb}: {len(ws):4d} trades, {wr*100:5.1f}% win rate")

    if losses:
        print(f"\n  Loss examples (gap was close but final temp didn't reach cap):")
        for t in losses[:5]:
            print(f"    {t['series']:18} {str(t['date'])} h={t['hour']} "
                  f"gap={t['gap']:.1f}° current={t['current_max']}° "
                  f"cap={t['cap']}° final={t['final_temp']}°")

# ── Step 9: Implementation rule ──────────────────────────────────────────────
print("\n\n" + "="*70)
print("IMPLEMENTATION RULES FOR weather_trader.py")
print("="*70)

# Derive concrete rules from calibrated table
print("\nFrom calibrated P table (train data), BUY NO signal conditions:")
print("(These are conditions where observed win rate > breakeven for a given entry price)")
print()
for (hb, gb), p in sorted(calibrated.items(), key=lambda x: -x[1]):
    n = len(lookup[hb].get(gb, []))
    if n < 10: continue
    if p >= 0.85:
        # What's the max entry price where we still have positive EV?
        # EV = p*100 - entry - fee(entry) > 0  →  entry < p*100 / (1 + fee_rate ~0.02)
        max_entry = int(p * 100 - 2)  # rough: leave 2c for fee
        print(f"  [{hb:4s}, gap {gb}] P={p*100:.0f}% (n={n:3d}) → buy NO up to {max_entry}c")
