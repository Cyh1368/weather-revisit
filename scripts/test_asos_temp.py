#!/usr/bin/env python3
"""
Anti-regression tests for the ASOS 5-minute-average engine.

The headline test reproduces the Seattle 2026-06-26 failure: hourly METAR sampling
saw a max of 64 F, but the true continuous max (and the Kalshi settlement) was
65 F.  We assert the rolling-5-min engine recovers 65 from minute-resolution data
while the old hourly-max method still yields 64 — i.e. the disagreement can't recur.

Run:  python3 test_asos_temp.py
"""
import datetime
import asos_temp

UTC = datetime.timezone.utc


def epoch(y, mo, d, h, mi):
    return datetime.datetime(y, mo, d, h, mi, tzinfo=UTC).timestamp()


def hourly_max_method(ticks):
    """The OLD approach: take only the top-of-hour (:53) readings and max them."""
    by_min = {}
    for ep, f in ticks:
        dt = datetime.datetime.fromtimestamp(ep, UTC)
        if dt.minute == 53:
            by_min[ep] = f
    return int(round(max(by_min.values()))) if by_min else None


def test_seattle_64_vs_65():
    """Continuous minute data peaks at 65 between hours; hourly sampling misses it."""
    ticks = []
    # Afternoon shape: :53 readings sit at 64, but a sustained ~65.x plateau occurs
    # 23:08-23:18 UTC (between the 22:53 and 23:53 METARs) — exactly the gap that
    # cost us a degree on KSEA.  Fill every minute 22:53..23:53.
    base = {53: 64.0}  # 22:53 reading
    for mi in range(53, 60):           # 22:53-22:59
        ticks.append((epoch(2026, 6, 26, 22, mi), 64.0 + (mi - 53) * 0.05))
    for mi in range(0, 60):            # 23:00-23:59
        t = 64.3
        if 8 <= mi <= 18:              # the between-hours peak
            t = 65.4
        elif mi == 53:                 # the 23:53 METAR back down to 64
            t = 64.0
        ticks.append((epoch(2026, 6, 26, 23, mi), t))

    avg5 = asos_temp.rolling_5min(ticks)
    ext = asos_temp.daily_extremes("KSEA", avg5)
    # KSEA LST date for these UTC times: 22-23Z on Jun26 = 14-15 PST = Jun26 LST.
    our_max = ext["2026-06-26"]["max_f_round"]
    old_max = hourly_max_method(ticks)

    print(f"  rolling-5min daily max = {our_max}  (expect 65)")
    print(f"  old hourly-:53   max   = {old_max}  (the 64 bug)")
    assert old_max == 64, f"expected old method 64, got {old_max}"
    assert our_max == 65, f"expected 5-min method 65, got {our_max}"


def test_min_valid_rule():
    """Fewer than 4 valid minutes in the 5-min window -> no average emitted."""
    # 3 isolated minutes, each 2 min apart -> never 4-in-a-window
    ticks = [(epoch(2026, 6, 26, 20, 0), 70.0),
             (epoch(2026, 6, 26, 20, 2), 71.0),
             (epoch(2026, 6, 26, 20, 4), 72.0)]
    assert asos_temp.rolling_5min(ticks) == [], "sparse data should emit no 5-min avg"

    # 4 consecutive minutes -> exactly one valid window at the 4th minute
    ticks = [(epoch(2026, 6, 26, 20, m), 70.0) for m in range(4)]
    out = asos_temp.rolling_5min(ticks)
    assert len(out) == 1, f"expected 1 avg, got {len(out)}"


def test_averaging_is_smoothing():
    """A 1-minute spike that doesn't persist should NOT lift the 5-min average to
    its peak — settlement uses the smoothed value, not the instantaneous tick."""
    ticks = [(epoch(2026, 6, 26, 20, m), 60.0) for m in range(10)]
    # one-minute spike to 80 at minute 5
    ticks[5] = (epoch(2026, 6, 26, 20, 5), 80.0)
    avg5 = asos_temp.rolling_5min(ticks)
    peak = max(v for _, v in avg5)
    print(f"  smoothed peak after 1-min 80° spike = {peak:.1f}  (well below 80)")
    assert peak < 65, f"5-min avg should smooth the spike, got {peak}"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"{name}:")
            fn()
            print("  PASS")
    print("\nAll tests passed.")
