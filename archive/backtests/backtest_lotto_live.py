#!/usr/bin/env python3
"""Backtest of the CURRENT LIVE lotto-tail YES ruleset (auto-buy in live_dashboard.py,
evaluate_buy_candidates / AUTO_BUY_TAIL_* constants as of 2026-07-10). backtest_lowfreq.py
predates this ruleset (P_MIN 0.85/MAX_PRICE 0.30, UTC 18-24 window, no ensemble gate); this
script reproduces the live constants and the ensemble-in-bin gate so we can see what the
current rule actually did/would-do over the available tick history.

Reuses backtest_lowfreq.py's structure: worst-case robustness sweep over
PRED_SHIFTS x SIGMA_MULTS, bin_prob(), load_results() Kalshi settlement cache,
load_day() streaming CSV join. Streams CSVs row-by-row (2GB-box convention).
Does NOT modify backtest_lowfreq.py or live_dashboard.py.

Live ruleset reproduced here (see live_dashboard.py AUTO_BUY_TAIL_* + evaluate_buy_candidates,
and _ens_day_high):
  - P_MIN = 0.80, MAX_PRICE = 0.60, MIN_EDGE = 0.25, STAKE = $25 (reported at $25/position
    for comparability with prior strategy reviews; live currently stakes $1, see MEMORY.md).
  - Entry window: 10:00-17:59 STATION-LOCAL. Live computes this via DST-aware
    ZoneInfo(ICAO_TO_TZ[icao]) (live_dashboard.py ~line 2040); we reproduce that exact
    construction (ICAO_TO_TZ built from asos_temp.ICAO_TO_LST_OFFSET) so local_min matches
    live minute-for-minute, INCLUDING DST. (Earlier drafts of this backtest used the raw LST
    offset for the entry-window gate, which is 1h off from live during DST -- fixed here.)
  - Ensemble-in-bin gate: uses asos_temp.ICAO_TO_LST_OFFSET (fixed, NOT DST-aware) to compute
    local hours for _ens_day_high, exactly matching live_dashboard._ens_day_high (which also
    uses the fixed LST offset, not ZoneInfo, for this one calculation). No discrepancy here.
  - Missing ensemble snapshot/curve -> gate PASSES (documented live behavior / no-op-gate bug
    for pre-ensemble-history dates and any station lacking a curve). Variant B flips this.

Usage: python3 backtest_lotto_live.py
"""
import csv, glob, json, math, os, datetime
from collections import defaultdict
from zoneinfo import ZoneInfo

import asos_temp  # safe: no network I/O at import (per CLAUDE.md)

HIST = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "history")
CACHE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "market_results_cache.json")
ENS_DIR = os.path.join(HIST, "ensemble_history")

# ── live ruleset constants (live_dashboard.py, 2026-07-10) ──────────────────
P_MIN = 0.80
MAX_PRICE = 0.60
MIN_EDGE = 0.25
STAKE = 25.0
BIAS_F = 0.5
SIGMA_FLOOR = 2.0
PRED_SHIFTS = (-1.5, 0.0, 1.5)
SIGMA_MULTS = (1.0, 1.25)
LOCAL_MIN_WINDOW = (600, 1080)   # [10:00, 18:00) station-local minutes
ENS_MARGIN_DEFAULT = 1.0
FEE = lambda p, n: 0.07 * p * (1 - p) * n

UTC = datetime.timezone.utc
_OFFSET_TO_TZ = {-5: "America/New_York", -6: "America/Chicago",
                 -7: "America/Denver", -8: "America/Los_Angeles"}
ICAO_TO_TZ = {ic: ("America/Phoenix" if ic == "KPHX" else _OFFSET_TO_TZ.get(off, "UTC"))
              for ic, off in asos_temp.ICAO_TO_LST_OFFSET.items()}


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


def local_min_of(icao, ts_utc_str):
    """Station-local minutes-since-midnight, DST-aware, matching live_dashboard.py's
    local_now = now.astimezone(ZoneInfo(ICAO_TO_TZ[icao])) construction."""
    dt = datetime.datetime.fromisoformat(ts_utc_str.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    local = dt.astimezone(ZoneInfo(ICAO_TO_TZ.get(icao, "UTC")))
    return local.hour * 60 + local.minute


def load_results(events):
    try:
        cache = json.load(open(CACHE))
    except (FileNotFoundError, ValueError):
        cache = {}
    missing = sorted(ev for ev in events if not any(t.startswith(ev + "-") for t in cache))
    if missing:
        import requests
        for ev in missing:
            try:
                r = requests.get("https://api.elections.kalshi.com/trade-api/v2/markets",
                                  params={"event_ticker": ev, "limit": 100}, timeout=15)
                for m in r.json().get("markets", []):
                    if m.get("result"):
                        cache[m["ticker"]] = m["result"]
            except Exception as e:
                print(f"  [cache] {ev}: {e}")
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


# ── ensemble snapshots ───────────────────────────────────────────────────────
_ens_cache = {}   # date -> sorted list of (ts_epoch, {icao: curve})


def _load_ensemble_day(date):
    if date in _ens_cache:
        return _ens_cache[date]
    path = f"{ENS_DIR}/ensemble_{date}.jsonl"
    snaps = []
    if os.path.exists(path):
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                ts = datetime.datetime.fromisoformat(row["ts_utc"].replace("Z", "+00:00"))
                ep = ts.timestamp()
                curves = {ic: v.get("curve") for ic, v in row.get("ensemble", {}).items()
                          if v.get("curve")}
                snaps.append((ep, curves))
    snaps.sort(key=lambda x: x[0])
    _ens_cache[date] = snaps
    return snaps


def latest_snapshot_curve(date, icao, tick_ts_utc_str):
    """Latest ensemble snapshot <= tick for icao; returns curve or None."""
    dt = datetime.datetime.fromisoformat(tick_ts_utc_str.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    tick_ep = dt.timestamp()
    snaps = _load_ensemble_day(date)
    best = None
    for ep, curves in snaps:
        if ep > tick_ep:
            break
        if icao in curves:
            best = curves[icao]
    return best


def ens_day_high(curve, icao, event_date):
    """Reproduces live_dashboard._ens_day_high: max of curve values whose LOCAL time
    (fixed LST offset, NOT DST-aware -- matches live's implementation exactly) falls on
    event_date with local hour 6..23."""
    if not curve:
        return None
    off_s = asos_temp.ICAO_TO_LST_OFFSET.get(icao, 0) * 3600
    vals = []
    for t, v in curve:
        lt = datetime.datetime.fromtimestamp(t + off_s, UTC)
        if lt.strftime("%Y-%m-%d") == event_date and 6 <= lt.hour <= 23:
            vals.append(v)
    return max(vals) if vals else None


# ── strategy core ────────────────────────────────────────────────────────────
def run(dates, results, gate_mode="live", ens_margin=ENS_MARGIN_DEFAULT,
        asym_below_margin=None):
    """gate_mode: 'off' (no ensemble gate), 'live' (missing->pass), 'fail_closed'
    (missing->skip). asym_below_margin: if set, cap-only ("or below") bins use this
    margin instead of ens_margin (variant D/E)."""
    pos = defaultdict(lambda: [0.0, 0.0])   # ticker -> [contracts, cost]
    daily_pnl_positions = defaultdict(list)  # unused placeholder
    entries_by_ticker = {}

    for date in dates:
        for ts, fc, pr in load_day(date):
            for tk, row in pr.items():
                if pos[tk][1] >= STAKE - 0.5 or results.get(tk) is None:
                    continue
                f = fc.get(row["series"])
                if not f or not f["predicted_high_f"]:
                    continue
                icao = f.get("icao")
                lmin = local_min_of(icao, row["ts_utc"])
                if not (LOCAL_MIN_WINDOW[0] <= lmin < LOCAL_MIN_WINDOW[1]):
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

                if gate_mode != "off":
                    curve = latest_snapshot_curve(date, icao, row["ts_utc"]) if icao else None
                    eh = ens_day_high(curve, icao, date) if curve else None
                    if eh is None:
                        if gate_mode == "fail_closed":
                            continue
                        # gate_mode == "live": missing -> pass
                    else:
                        cap_s, flo_s = row["cap_strike"], row["floor_strike"]
                        is_cap_only = bool(cap_s) and not flo_s
                        margin = ens_margin
                        if is_cap_only and asym_below_margin is not None:
                            margin = asym_below_margin
                        if cap_s and eh > float(cap_s) - margin:
                            continue
                        if flo_s and eh < float(flo_s) + margin:
                            continue

                n = min((STAKE - pos[tk][1]) / ask, float(sz))
                pos[tk][0] += n
                pos[tk][1] += n * ask + FEE(ask, n)

    pnls = sorted(((n if results[tk] == "yes" else 0) - cost, tk)
                  for tk, (n, cost) in pos.items() if n > 0)
    return pnls


def report(label, pnls, n_dates):
    wins = [p for p, _ in pnls if p > 0]
    losses = [p for p, _ in pnls if p <= 0]
    total = sum(p for p, _ in pnls)
    daily = defaultdict(float)
    for p, tk in pnls:
        daily[tk.split("-")[1]] += p
    top2 = sorted((p for p, _ in pnls), reverse=True)[:2]
    minus_top2 = total - sum(top2)

    print(f"\n{'='*78}\n{label}\n{'='*78}")
    print(f"{n_dates} days, {len(pnls)} positions ({len(pnls)/max(1,n_dates):.1f}/day)")
    print(f"total {total:+.2f}  win% {100*len(wins)/max(1,len(pnls)):.0f}%"
          f"  avgW {(sum(wins)/max(1,len(wins))) if wins else 0:+.2f}"
          f"  avgL {(sum(losses)/max(1,len(losses))) if losses else 0:+.2f}"
          f"  minus-top-2 {minus_top2:+.2f}")
    print("per-day P&L:")
    for d in sorted(daily):
        print(f"  {d:12s} {daily[d]:+8.2f}")
    print("positions:")
    for p, tk in pnls:
        print(f"  {tk:36s} {p:+8.2f}")
    return {"label": label, "n": len(pnls), "wins": len(wins), "total": total,
            "minus_top2": minus_top2}


def main():
    dates = sorted(p.split("_")[-1][:-4] for p in glob.glob(f"{HIST}/prices_2026-*.csv"))
    print(f"Dates found: {dates}")
    events = set()
    for d in dates:
        with open(f"{HIST}/prices_{d}.csv") as fh:
            for r in csv.DictReader(fh):
                events.add(r["ticker"].rsplit("-", 1)[0])
    results = load_results(events)

    summaries = []

    # BASELINE: live ruleset exactly (gate missing -> pass, margin 1.0)
    pnls = run(dates, results, gate_mode="live", ens_margin=1.0)
    summaries.append(report("BASELINE (live ruleset, gate missing->pass, margin=1.0)",
                             pnls, len(dates)))

    # A: gate off entirely
    pnls = run(dates, results, gate_mode="off")
    summaries.append(report("VARIANT A: ensemble gate OFF entirely", pnls, len(dates)))

    # B: gate fail-closed (missing -> skip)
    pnls = run(dates, results, gate_mode="fail_closed", ens_margin=1.0)
    summaries.append(report("VARIANT B: ensemble gate fail-closed (missing->skip), margin=1.0",
                             pnls, len(dates)))

    # C: margin sweep
    for margin in (0.5, 1.0, 1.5, 2.0):
        pnls = run(dates, results, gate_mode="live", ens_margin=margin)
        summaries.append(report(f"VARIANT C: margin sweep = {margin}", pnls, len(dates)))

    # D: asymmetric below-tail margin (cap-only bins get 2.0, floor bins keep 1.0)
    pnls = run(dates, results, gate_mode="live", ens_margin=1.0, asym_below_margin=2.0)
    summaries.append(report("VARIANT D: asymmetric margin (cap-only=2.0, floor=1.0), gate missing->pass",
                             pnls, len(dates)))

    # E: B + D combined
    pnls = run(dates, results, gate_mode="fail_closed", ens_margin=1.0, asym_below_margin=2.0)
    summaries.append(report("VARIANT E: B+D (fail-closed, asymmetric margin cap-only=2.0/floor=1.0)",
                             pnls, len(dates)))

    print(f"\n{'='*78}\nSUMMARY\n{'='*78}")
    for s in summaries:
        print(f"  {s['label']:70s} n={s['n']:3d} wins={s['wins']:3d} "
              f"total={s['total']:+8.2f} minus-top-2={s['minus_top2']:+8.2f}")


if __name__ == "__main__":
    main()
