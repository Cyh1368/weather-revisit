#!/usr/bin/env python3
"""Backtest for the low-frequency "lotto-tail" strategy (see
docs/research/strategy/STRATEGY_REVIEW_2026-07-06.md).

Replays data/history/{forecasts,prices}_*.csv tick-by-tick (10-min buckets, no
look-ahead), buys YES on markets where the model's WORST-CASE probability
(sweeping predicted_high ±1.5°F and sigma ×1.25) stays >= P_MIN while the ask
is <= MAX_PRICE, accumulating displayed top-of-book size up to STAKE dollars
per market, and holds to settlement. No exits, no NO-side scalping.

Settlement results come from the public Kalshi API, cached in
data/market_results_cache.json. Streams CSVs row-by-row (2 GB box safe).

Usage: python3 backtest_lowfreq.py
"""
import csv, glob, json, math, os
from collections import defaultdict

HIST = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "history")
CACHE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "market_results_cache.json")

# Strategy constants (2026-07-06 sweep over Jun-26..Jul-06 tick history; see
# docs/research/strategy/STRATEGY_REVIEW_2026-07-06.md for the full grid and the per-knob sensitivity)
P_MIN = 0.85        # worst-case model prob after robustness sweep
MAX_PRICE = 0.30    # only lottery-priced entries -> big convex payoffs
MIN_EDGE = 0.25     # worst-case prob minus ask
STAKE = 25.0        # max $ accumulated per market per day
BIAS_F = 0.5        # settlement max ~ sampled max + bias (docs/research/forecast/QUANTIZATION_FINDINGS.md)
HOURS = range(18, 24)   # UTC entry window: pre-18h entries doubled the losing bleed
SIGMA_FLOOR = 2.0   # forecast sigma_f collapses too early (2026-06-29 post-mortem);
                    # floor it so "confident" tails need a real margin, not a tight CI
PRED_SHIFTS = (-1.5, 0.0, 1.5)
SIGMA_MULTS = (1.0, 1.25)
FEE = lambda p, n: 0.07 * p * (1 - p) * n   # Kalshi taker fee approx


def ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bin_prob(pred, sigma, day_max, floor_s, cap_s):
    """P(final high in (floor, cap]) with final = max(day_max, N(pred, sigma))."""
    sigma = max(sigma, 0.3)
    lo = float(floor_s) if floor_s else -1e9
    hi = float(cap_s) if cap_s else 1e9
    p = ncdf((day_max - pred) / sigma) if lo < day_max <= hi else 0.0
    a = max(lo, day_max)
    if hi > a:
        p += ncdf((hi - pred) / sigma) - ncdf((a - pred) / sigma)
    return min(max(p, 0.0), 1.0)


def load_results(events):
    try:
        cache = json.load(open(CACHE))
    except (FileNotFoundError, ValueError):
        cache = {}
    missing = sorted(ev for ev in events if not any(t.startswith(ev + "-") for t in cache))
    if missing:
        import requests
        for ev in missing:
            r = requests.get("https://api.elections.kalshi.com/trade-api/v2/markets",
                             params={"event_ticker": ev, "limit": 100}, timeout=15)
            for m in r.json().get("markets", []):
                if m.get("result"):
                    cache[m["ticker"]] = m["result"]
        json.dump(cache, open(CACHE, "w"))
    return cache


def load_day(date):
    """Yield (ts_bucket, forecasts{series->row}, prices{ticker->row}) per 10-min tick."""
    fmap, pmap = defaultdict(dict), defaultdict(dict)
    fpath = f"{HIST}/forecasts_{date}.csv"
    if not os.path.exists(fpath):
        return
    with open(fpath) as fh:
        for r in csv.DictReader(fh):
            if r["event_date"] == date:
                fmap[r["ts_utc"][:15]][r["series"]] = r
    with open(f"{HIST}/prices_{date}.csv") as fh:
        for r in csv.DictReader(fh):
            if r["event_date"] == date and r["status"] == "active":
                pmap[r["ts_utc"][:15]][r["ticker"]] = r
    for ts in sorted(set(fmap) & set(pmap)):
        yield ts, fmap[ts], pmap[ts]


def main():
    dates = sorted(p.split("_")[-1][:-4] for p in glob.glob(f"{HIST}/prices_2026-*.csv"))
    events = set()
    for d in dates:
        with open(f"{HIST}/prices_{d}.csv") as fh:
            for r in csv.DictReader(fh):
                events.add(r["ticker"].rsplit("-", 1)[0])
    results = load_results(events)

    pos = defaultdict(lambda: [0.0, 0.0])   # ticker -> [contracts, cost]
    for date in dates:
        for ts, fc, pr in load_day(date):
            if int(ts[11:13]) not in HOURS:
                continue
            for tk, row in pr.items():
                if pos[tk][1] >= STAKE - 0.5 or results.get(tk) is None:
                    continue
                f = fc.get(row["series"])
                if not f or not f["predicted_high_f"]:
                    continue
                ask, sz = row["yes_ask_c"], row["yes_ask_size"]
                if not ask or not sz:
                    continue
                ask = float(ask) / 100
                if not 0.01 < ask <= MAX_PRICE:
                    continue
                pred = float(f["predicted_high_f"])
                sig = max(SIGMA_FLOOR, float(f["sigma_f"] or 2.5))
                dm = float(f["day_max_f"] or -99) + BIAS_F
                wp = min(bin_prob(pred + d, sig * m, dm, row["floor_strike"], row["cap_strike"])
                         for d in PRED_SHIFTS for m in SIGMA_MULTS)
                if wp < P_MIN or wp - ask < MIN_EDGE:
                    continue
                n = min((STAKE - pos[tk][1]) / ask, float(sz))
                pos[tk][0] += n
                pos[tk][1] += n * ask + FEE(ask, n)

    pnls = sorted(((n if results[tk] == "yes" else 0) - cost, tk)
                  for tk, (n, cost) in pos.items() if n > 0)
    wins = [p for p, _ in pnls if p > 0]
    losses = [p for p, _ in pnls if p <= 0]
    daily = defaultdict(float)
    for p, tk in pnls:
        daily[tk.split("-")[1]] += p
    print(f"{len(dates)} days, {len(pnls)} positions ({len(pnls)/max(1,len(dates)):.1f}/day)")
    print(f"total {sum(p for p, _ in pnls):+.2f}  win% {100*len(wins)/max(1,len(pnls)):.0f}"
          f"  avgW {sum(wins)/max(1,len(wins)):+.2f}  avgL {sum(losses)/max(1,len(losses)):+.2f}")
    for p, tk in pnls:
        print(f"  {tk:36s} {p:+8.2f}")


if __name__ == "__main__":
    main()
