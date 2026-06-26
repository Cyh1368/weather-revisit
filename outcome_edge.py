#!/usr/bin/env python3
"""
Edge analysis using ACTUAL settlement outcomes vs current market prices.

Method:
  1. Pull all settled markets for each series.
  2. For each event (day), rank the buckets cold→hot (position 1=coldest, N=hottest).
  3. Record which position resolved YES.
  4. Pull current OPEN markets for the same series (just opened = opening price proxy).
  5. Rank those by strike and note the price at each position.
  6. Compare historical win-rate at each position to current price → edge.

This is purely data-driven, no weather model.
"""
import sys, json, re, statistics, time
from collections import defaultdict
sys.path.insert(0, '/home/chengyou1368/weather-revisit')
from kalshi_auth import Kalshi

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

def price_c(val):
    try: return round(float(val) * 100)
    except: return None

def get_floor_strike(m):
    """Return the numeric sort key for a market (floor_strike if present, else cap_strike - 1)."""
    fs = m.get("floor_strike")
    cs = m.get("cap_strike")
    if fs is not None: return fs
    if cs is not None: return cs - 0.5  # extreme-below sorts below everything
    return 0

# ---- STEP 1: Collect settled market outcomes ----
# position_wins[pos][n_buckets] = list of (1=win, 0=loss)
# We'll also track by HIGH vs LOW series type
position_data = defaultdict(list)  # key=(pos_from_cold, n_buckets) -> list of 1/0

print("Fetching settled markets for all series...")
settled_by_series = {}

for series in WEATHER_SERIES:
    try:
        # Fetch up to 200 settled markets
        all_markets = []
        cursor = None
        for _ in range(4):  # up to 4 pages
            params = {"series_ticker": series, "status": "settled", "limit": 100}
            if cursor:
                params["cursor"] = cursor
            resp = k.req("GET", "/markets", params=params)
            batch = resp.get("markets", [])
            all_markets.extend(batch)
            cursor = resp.get("cursor")
            if not cursor or len(batch) < 100:
                break
            time.sleep(0.1)
        settled_by_series[series] = all_markets
        print(f"  {series}: {len(all_markets)} settled markets")
        time.sleep(0.1)
    except Exception as e:
        print(f"  {series}: error {e}")

# ---- STEP 2: Group by event and rank buckets ----
print("\nGrouping by event and computing position outcomes...")

# For each event, collect all markets sorted by strike
all_events = {}  # event_ticker -> list of markets sorted cold→hot

for series, markets in settled_by_series.items():
    by_event = defaultdict(list)
    for m in markets:
        by_event[m["event_ticker"]].append(m)
    for event_ticker, ms in by_event.items():
        # Sort cold to hot by strike
        ms_sorted = sorted(ms, key=get_floor_strike)
        all_events[event_ticker] = ms_sorted

print(f"Total events: {len(all_events)}")

# Collect position-level win rates
# pos_wins[pos] = [1/0, ...] where pos is 0-indexed from coldest
pos_wins = defaultdict(list)  # pos -> outcomes
pos_n = defaultdict(list)  # (pos, n_buckets) -> outcomes

for event_ticker, ms in all_events.items():
    n = len(ms)
    if n < 3: continue  # skip incomplete events
    for pos, m in enumerate(ms):
        result = m.get("result", "")
        if result not in ("yes", "no"):
            continue
        win = 1 if result == "yes" else 0
        pos_wins[pos].append(win)
        pos_n[(pos, n)].append(win)

print("\n--- WIN RATE BY BUCKET POSITION (0=coldest, N-1=hottest) ---")
print(f"{'Pos':>4} {'Count':>6} {'WinRate':>8} {'ExpectedIfUniform':>18}")
for pos in sorted(pos_wins.keys()):
    outcomes = pos_wins[pos]
    if len(outcomes) < 10: continue
    wr = statistics.mean(outcomes)
    # Expected if uniform across 6 buckets = 16.7%
    print(f"{pos:>4} {len(outcomes):>6} {wr*100:>7.1f}% {100/6:>17.1f}%")

# ---- STEP 3: Get current open markets as opening price proxy ----
print("\n\nFetching current OPEN markets (≈ opening price)...")

open_by_series = {}
for series in WEATHER_SERIES:
    try:
        resp = k.req("GET", "/markets", params={"series_ticker": series, "status": "open", "limit": 30})
        markets = resp.get("markets", [])
        if markets:
            # Get most recent event (tomorrow's date)
            by_event = defaultdict(list)
            for m in markets:
                by_event[m["event_ticker"]].append(m)
            # Take the event with the soonest close (just opened)
            latest_event = sorted(by_event.keys())[-1]
            open_by_series[series] = sorted(by_event[latest_event], key=get_floor_strike)
        time.sleep(0.1)
    except Exception as e:
        pass

# ---- STEP 4: Compare win rate at each position to current price ----
print("\n" + "=" * 75)
print("EDGE ANALYSIS: Historical win rate vs current market price by position")
print("=" * 75)
print()
print("For each position (0=coldest/lowest bucket, 5=hottest/highest):")
print()

# Aggregate current prices by position
price_by_pos = defaultdict(list)  # pos -> list of ask prices (current market)

for series, ms in open_by_series.items():
    n = len(ms)
    for pos, m in enumerate(ms):
        ask = price_c(m.get("yes_ask_dollars"))
        bid = price_c(m.get("yes_bid_dollars"))
        if ask is not None and bid is not None:
            mid = (ask + bid) / 2
            price_by_pos[pos].append(mid)

print(f"{'Pos':>4} {'Description':22} {'HistWinRate':>11} {'TypicalAsk':>10} {'EV per $1 bet':>14} {'Verdict'}")
print("-" * 75)

verdicts = []
for pos in sorted(pos_wins.keys()):
    outcomes = pos_wins[pos]
    if len(outcomes) < 10: continue

    wr = statistics.mean(outcomes)
    prices = price_by_pos.get(pos, [])

    # Position descriptions
    desc = {
        0: "Extreme cold",
        1: "2nd coldest",
        2: "Middle-cold",
        3: "Middle-hot",
        4: "2nd hottest",
        5: "Extreme hot",
    }.get(pos, f"pos {pos}")

    if prices:
        avg_ask = statistics.mean(prices)
        # EV: if you pay avg_ask cents for something that wins wr fraction of the time
        # Gross return = wr * 100c
        # Net EV = wr * 100 - avg_ask (profit per contract bought at avg_ask)
        ev = wr * 100 - avg_ask
        ev_pct = ev / avg_ask * 100 if avg_ask > 0 else 0

        verdict = "BUY" if ev > 3 else ("SELL" if ev < -3 else "FAIR")
        print(f"{pos:>4} {desc:22} {wr*100:>10.1f}% {avg_ask:>10.1f}c {ev:>+10.1f}c ({ev_pct:+.0f}%)  {verdict}")
        verdicts.append({"pos": pos, "desc": desc, "win_rate": wr, "avg_ask": avg_ask, "ev": ev, "n": len(outcomes)})
    else:
        print(f"{pos:>4} {desc:22} {wr*100:>10.1f}% {'no price data':>10}")

# ---- STEP 5: Series-level breakdown ----
print("\n\n" + "=" * 75)
print("SERIES-LEVEL BREAKDOWN: Which series have the most extreme positions?")
print("=" * 75)
print()

# For each series, compute the win rate by position using its own settled data
series_pos_stats = {}
for series, markets in settled_by_series.items():
    by_event = defaultdict(list)
    for m in markets:
        by_event[m["event_ticker"]].append(m)

    series_pos = defaultdict(list)
    for event_ticker, ms in by_event.items():
        ms_sorted = sorted(ms, key=get_floor_strike)
        n = len(ms_sorted)
        if n < 3: continue
        for pos, m in enumerate(ms_sorted):
            result = m.get("result", "")
            if result in ("yes", "no"):
                series_pos[pos].append(1 if result == "yes" else 0)
    series_pos_stats[series] = {pos: (statistics.mean(v), len(v)) for pos, v in series_pos.items() if v}

# Print focused on positions 0 and 5 (extreme cold / extreme hot) since those are the tails
print(f"{'Series':20} {'N events':>9} {'P0 winrate':>11} {'P5 winrate':>11} {'P0 price':>9} {'P5 price':>9} {'P0 edge':>8} {'P5 edge':>8}")
print("-" * 95)

for series in WEATHER_SERIES:
    stats = series_pos_stats.get(series, {})
    if not stats: continue

    n_events = len(set(m["event_ticker"] for m in settled_by_series.get(series, [])))

    p0_wr, p0_n = stats.get(0, (None, 0))
    p5_wr, p5_n = stats.get(5, (None, 0))

    # Current prices
    open_ms = open_by_series.get(series, [])
    p0_price = None
    p5_price = None
    if open_ms:
        m0 = open_ms[0]
        m5 = open_ms[-1] if len(open_ms) >= 5 else None
        if m0:
            b, a = price_c(m0.get("yes_bid_dollars")), price_c(m0.get("yes_ask_dollars"))
            if b is not None and a is not None: p0_price = (b + a) / 2
        if m5:
            b, a = price_c(m5.get("yes_bid_dollars")), price_c(m5.get("yes_ask_dollars"))
            if b is not None and a is not None: p5_price = (b + a) / 2

    p0_edge = (p0_wr * 100 - p0_price) if (p0_wr is not None and p0_price is not None) else None
    p5_edge = (p5_wr * 100 - p5_price) if (p5_wr is not None and p5_price is not None) else None

    p0_str = f"{p0_wr*100:.0f}%" if p0_wr else " n/a"
    p5_str = f"{p5_wr*100:.0f}%" if p5_wr else " n/a"
    p0p_str = f"{p0_price:.0f}c" if p0_price else " n/a"
    p5p_str = f"{p5_price:.0f}c" if p5_price else " n/a"
    p0e_str = f"{p0_edge:+.0f}c" if p0_edge else "  n/a"
    p5e_str = f"{p5_edge:+.0f}c" if p5_edge else "  n/a"

    print(f"{series:20} {n_events:>9} {p0_str:>11} {p5_str:>11} {p0p_str:>9} {p5p_str:>9} {p0e_str:>8} {p5e_str:>8}")

# ---- STEP 6: Summary recommendation ----
print("\n\n" + "=" * 75)
print("SIMPLE RECOMMENDATION")
print("=" * 75)

# Check what the implied probabilities from today's prices sum to
print("\nSanity check — for KXHIGHNY, do today's prices sum to ~100c?")
ms = open_by_series.get("KXHIGHNY", [])
total = 0
for m in ms:
    b = price_c(m.get("yes_bid_dollars"))
    a = price_c(m.get("yes_ask_dollars"))
    if b is not None and a is not None:
        mid = (b + a) / 2
        total += mid
        print(f"  {m.get('yes_sub_title',''):<22} mid={mid:.1f}c")
print(f"  Total: {total:.1f}c  (should be ~100c)")

# Overall verdict
print("\nOverall position-level edge summary:")
for v in verdicts:
    print(f"  Position {v['pos']} ({v['desc']:18}): win={v['win_rate']*100:.1f}%  avg_ask={v['avg_ask']:.1f}c  EV={v['ev']:+.1f}c  [{v['n']} obs]  → {('BUY' if v['ev']>3 else ('SELL' if v['ev']<-3 else 'fair'))}")
