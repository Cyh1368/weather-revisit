#!/usr/bin/env python3
"""
Weather market data collector
==============================
Runs every 15 seconds. Writes three CSVs per day:
  data/prices_YYYY-MM-DD.csv   — one row per (tick, open contract)
  data/metar_YYYY-MM-DD.csv    — one row per (tick, station) when obs changes
  data/signals_YYYY-MM-DD.csv  — one row per (tick, cap-contract) with gap + model P

Goal: accumulate real fill-price-vs-gap data so we can answer whether the
pre-lock strategy is profitable at actual market quotes.
"""
import argparse, csv, datetime, os, sys, time, threading, queue
from zoneinfo import ZoneInfo

import requests
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kalshi_auth import Kalshi

# ── Config ────────────────────────────────────────────────────────────────────
HERE   = os.path.dirname(os.path.abspath(__file__))
DATADIR = os.path.join(HERE, "data")
os.makedirs(DATADIR, exist_ok=True)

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

# All unique ICAO stations
ICAOS = list(set(v[0] for v in SERIES.values()))

NWS_TXT = "https://tgftp.nws.noaa.gov/data/observations/metar/stations/{icao}.TXT"
AW_API  = "https://aviationweather.gov/api/data/metar"

MONTHS_FWD = {'JAN':1,'FEB':2,'MAR':3,'APR':4,'MAY':5,'JUN':6,
              'JUL':7,'AUG':8,'SEP':9,'OCT':10,'NOV':11,'DEC':12}

# Pre-lock calibrated P table (from backtest)
CALIB = {
    ("AM",   "≤1"): 0.86, ("AM",   "≤2"): 0.78, ("AM",   "≤3"): 0.53,
    ("AM",   "≤5"): 0.66, ("AM",   "≤8"): 0.57, ("AM",   ">8" ): 0.34,
    ("Noon", "≤1"): 0.86, ("Noon", "≤2"): 0.59, ("Noon", "≤3"): 0.48,
    ("Noon", "≤5"): 0.34, ("Noon", "≤8"): 0.20, ("Noon", ">8" ): 0.09,
    ("PM",   "≤1"): 0.55, ("PM",   "≤2"): 0.07, ("PM",   "≤3"): 0.01,
    ("Eve",  "≤1"): 0.43, ("Eve",  "≤2"): 0.01,
}
def hbin(h): return "AM" if h<10 else ("Noon" if h<14 else ("PM" if h<18 else "Eve"))
def gbin(g):
    if g <= 1: return "≤1"
    if g <= 2: return "≤2"
    if g <= 3: return "≤3"
    if g <= 5: return "≤5"
    if g <= 8: return "≤8"
    return ">8"
def model_p(hour, gap):
    return CALIB.get((hbin(hour), gbin(gap)), "")

# ── CSV helpers ───────────────────────────────────────────────────────────────
PRICE_COLS = [
    "ts_utc", "ticker", "series", "event_date", "subtitle",
    "cap_strike", "floor_strike", "is_low",
    "yes_bid_c", "yes_ask_c", "no_bid_c", "no_ask_c",
    "yes_bid_size", "yes_ask_size",
    "volume_fp", "volume_24h_fp", "open_interest_fp",
    "last_price_c", "prev_yes_bid_c", "prev_yes_ask_c",
    "status", "result",
]
METAR_COLS = [
    "ts_utc", "icao", "obs_ts_utc",
    "temp_f",
    "day_max_f", "day_min_f", "n_obs_today",
]
SIGNAL_COLS = [
    "ts_utc", "ticker", "series", "event_date", "subtitle",
    "threshold", "is_low",
    "hour_local", "current_extreme_f",
    "gap_f",          # threshold - extreme (positive = not yet locked)
    "is_locked",      # 1 if already exceeded threshold
    "yes_bid_c", "yes_ask_c", "no_bid_c", "no_ask_c",
    "yes_bid_size", "yes_ask_size",
    "p_model",        # calibrated P(will lock) — blank if not in table
    "trade_signal",   # 1 if gap<=1 and p>=0.86
    "mins_to_close",  # minutes until market close
]

_csv_handles = {}
_csv_writers  = {}

def _get_writer(kind, date_str):
    key = (kind, date_str)
    if key not in _csv_handles:
        path = os.path.join(DATADIR, f"{kind}_{date_str}.csv")
        new = not os.path.exists(path)
        fh = open(path, "a", newline="", buffering=1)  # line-buffered
        cols = {"prices": PRICE_COLS, "metar": METAR_COLS, "signals": SIGNAL_COLS}[kind]
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        if new:
            w.writeheader()
        _csv_handles[key] = fh
        _csv_writers[key]  = w
    return _csv_writers[key]

def write_row(kind, date_str, row):
    _get_writer(kind, date_str).writerow(row)

# ── Helpers ───────────────────────────────────────────────────────────────────
def c2f(c): return round(c * 9/5 + 32)
def dc(val, mult=100):
    try: return round(float(val) * mult, 2)
    except: return ""

def ticker_event_date(ticker):
    code = ticker.split("-")[1]  # e.g. "26JUN25"
    return datetime.date(2000+int(code[:2]), MONTHS_FWD[code[2:5]], int(code[5:]))

def now_utc():
    return datetime.datetime.now(datetime.timezone.utc)

# ── METAR fetch: one station, returns parsed dict ─────────────────────────────
_metar_session = requests.Session()
_metar_session.headers["User-Agent"] = "weather-collector/1.0"

def fetch_metar_station(icao):
    """
    Returns dict with keys: obs_ts_utc, temp_f, raw_text.
    Uses NWS .TXT (zero propagation lag) as primary.
    """
    url = NWS_TXT.format(icao=icao)
    r = _metar_session.get(url, timeout=8)
    r.raise_for_status()
    lines = [l.strip() for l in r.text.strip().splitlines() if l.strip()]
    # Line 0: "YYYY/MM/DD HH:MM"
    obs_dt = datetime.datetime.strptime(lines[0], "%Y/%m/%d %H:%M").replace(
        tzinfo=datetime.timezone.utc)
    raw = lines[1] if len(lines) > 1 else ""
    # T-group e.g. T02610133 → 26.1°C
    temp_c = None
    for tok in raw.split():
        if len(tok)==9 and tok[0]=="T" and tok[1] in "01" and tok[5] in "01":
            sign = -1 if tok[1]=="1" else 1
            temp_c = sign * int(tok[2:5]) / 10.0
            break
    if temp_c is None:
        raise ValueError(f"No T-group in METAR for {icao}: {raw}")
    return {"obs_ts_utc": obs_dt.isoformat(), "temp_f": c2f(temp_c), "raw": raw}

def fetch_metar_history(icao, hours=3):
    """AviationWeather backfill for running max/min."""
    r = _metar_session.get(AW_API,
        params={"ids": icao, "format": "json", "hours": hours, "taf": "false"},
        timeout=15)
    r.raise_for_status()
    return r.json()

# ── Running day state per station ─────────────────────────────────────────────
# { icao -> { date -> {"temps": [(obs_ts, F)], "max": int, "min": int} } }
_day_state = {}
_last_obs_ts = {}   # icao -> last obs_ts_utc seen (to detect new readings)

def update_station(icao, ts_utc_str):
    """Fetch current + recent METAR, update _day_state, return list of METAR rows."""
    rows = []

    # 1) Current reading from NWS .TXT
    try:
        cur = fetch_metar_station(icao)
    except Exception as e:
        print(f"  [{icao}] NWS fetch failed: {e}", flush=True)
        return rows

    obs_ts = cur["obs_ts_utc"]
    temp_f = cur["temp_f"]

    # 2) Backfill from AviationWeather to build today's running max/min accurately
    if icao not in _day_state:
        _day_state[icao] = {}
        try:
            hist = fetch_metar_history(icao, hours=4)
            for o in hist:
                ts_epoch = o.get("obsTime"); tc = o.get("temp")
                if ts_epoch is None or tc is None: continue
                for tz_name in set(v[1] for v in SERIES.values() if v[0] == icao):
                    z = ZoneInfo(tz_name)
                    dt_l = datetime.datetime.fromtimestamp(ts_epoch, tz=z)
                    d = dt_l.date()
                    f_val = c2f(tc)
                    _day_state[icao].setdefault(d, {"temps": [], "max": f_val, "min": f_val})
                    _day_state[icao][d]["temps"].append((ts_epoch, f_val))
                    _day_state[icao][d]["max"] = max(_day_state[icao][d]["max"], f_val)
                    _day_state[icao][d]["min"] = min(_day_state[icao][d]["min"], f_val)
                    break
        except Exception as e:
            print(f"  [{icao}] AW backfill failed: {e}", flush=True)

    # 3) Inject current reading into day state (keyed by all relevant local dates)
    added_to_dates = set()
    cur_dt_utc = datetime.datetime.fromisoformat(obs_ts)
    for tz_name in set(v[1] for v in SERIES.values() if v[0] == icao):
        z = ZoneInfo(tz_name)
        dt_l = cur_dt_utc.astimezone(z)
        d = dt_l.date()
        if d not in added_to_dates:
            added_to_dates.add(d)
            _day_state[icao].setdefault(d, {"temps": [], "max": temp_f, "min": temp_f})
            ds = _day_state[icao][d]
            # Replace or add this exact obs
            ds["temps"] = [(t, f) for t, f in ds["temps"]
                           if abs(t - cur_dt_utc.timestamp()) > 30]
            ds["temps"].append((cur_dt_utc.timestamp(), temp_f))
            ds["max"] = max(f for _, f in ds["temps"])
            ds["min"] = min(f for _, f in ds["temps"])

    # 4) Only write a METAR row when the obs_ts actually changed
    if _last_obs_ts.get(icao) == obs_ts:
        return rows   # same reading as last tick — skip
    _last_obs_ts[icao] = obs_ts

    # Emit one row per relevant date (usually just today)
    for d in added_to_dates:
        ds = _day_state[icao].get(d, {})
        rows.append({
            "ts_utc":      ts_utc_str,
            "icao":        icao,
            "obs_ts_utc":  obs_ts,
            "temp_f":      temp_f,
            "day_max_f":   ds.get("max", temp_f),
            "day_min_f":   ds.get("min", temp_f),
            "n_obs_today": len(ds.get("temps", [])),
        })

    return rows

# ── Market fetch ──────────────────────────────────────────────────────────────
_kalshi = Kalshi()

def fetch_markets(series):
    """Return list of open market dicts for this series (both event dates)."""
    try:
        resp = _kalshi.req("GET", "/markets",
                           params={"series_ticker": series, "status": "open", "limit": 30})
        return resp.get("markets", [])
    except Exception as e:
        print(f"  [{series}] market fetch error: {e}", flush=True)
        return []

# ── Main tick ─────────────────────────────────────────────────────────────────
tick_n = 0

def tick():
    global tick_n
    tick_n += 1
    t0 = now_utc()
    ts_str   = t0.isoformat()
    date_str = t0.strftime("%Y-%m-%d")

    print(f"\n[{t0.strftime('%H:%M:%S')} UTC] tick {tick_n}", flush=True)

    # ── Fetch METAR in parallel ───────────────────────────────────────────────
    metar_results = {}   # icao -> list of rows
    metar_q = queue.Queue()

    def _fetch_metar(icao):
        rows = update_station(icao, ts_str)
        metar_q.put((icao, rows))

    threads = [threading.Thread(target=_fetch_metar, args=(icao,), daemon=True)
               for icao in ICAOS]
    for th in threads: th.start()
    for th in threads: th.join(timeout=12)

    while not metar_q.empty():
        icao, rows = metar_q.get()
        metar_results[icao] = rows
        for row in rows:
            write_row("metar", date_str, row)
            print(f"  METAR {icao}: {row['temp_f']}°F  "
                  f"max={row['day_max_f']}°F  min={row['day_min_f']}°F  "
                  f"obs={row['obs_ts_utc'][11:16]}Z  (new reading)", flush=True)

    # ── Fetch markets in parallel ─────────────────────────────────────────────
    market_q = queue.Queue()

    def _fetch_markets(series):
        ms = fetch_markets(series)
        market_q.put((series, ms))

    threads = [threading.Thread(target=_fetch_markets, args=(s,), daemon=True)
               for s in SERIES]
    for th in threads: th.start()
    for th in threads: th.join(timeout=12)

    all_markets = {}  # ticker -> market dict
    while not market_q.empty():
        series, ms = market_q.get()
        for m in ms:
            m["_series"] = series
            all_markets[m["ticker"]] = m

    # ── Write price rows + signal rows ────────────────────────────────────────
    n_prices = n_signals = n_trade_signals = 0

    for ticker, m in all_markets.items():
        series  = m["_series"]
        icao, tz, is_low = SERIES[series]
        z = ZoneInfo(tz)

        try:
            event_date = ticker_event_date(ticker)
        except:
            continue

        subtitle    = m.get("yes_sub_title") or m.get("subtitle", "")
        cap         = m.get("cap_strike")
        floor_s     = m.get("floor_strike")
        status      = m.get("status", "")
        result      = m.get("result", "")

        yes_bid_c   = dc(m.get("yes_bid_dollars"))
        yes_ask_c   = dc(m.get("yes_ask_dollars"))
        no_bid_c    = dc(m.get("no_bid_dollars"))
        no_ask_c    = dc(m.get("no_ask_dollars"))
        yes_bid_sz  = dc(m.get("yes_bid_size_fp"), 1)
        yes_ask_sz  = dc(m.get("yes_ask_size_fp"), 1)
        last_c      = dc(m.get("last_price_dollars"))
        prev_yb_c   = dc(m.get("previous_yes_bid_dollars"))
        prev_ya_c   = dc(m.get("previous_yes_ask_dollars"))
        volume_fp   = m.get("volume_fp", "")
        vol_24h     = m.get("volume_24h_fp", "")
        oi_fp       = m.get("open_interest_fp", "")

        # Price row
        write_row("prices", date_str, {
            "ts_utc": ts_str, "ticker": ticker, "series": series,
            "event_date": str(event_date), "subtitle": subtitle,
            "cap_strike": cap if cap is not None else "",
            "floor_strike": floor_s if floor_s is not None else "",
            "is_low": int(is_low),
            "yes_bid_c": yes_bid_c, "yes_ask_c": yes_ask_c,
            "no_bid_c": no_bid_c,   "no_ask_c":  no_ask_c,
            "yes_bid_size": yes_bid_sz, "yes_ask_size": yes_ask_sz,
            "volume_fp": volume_fp, "volume_24h_fp": vol_24h,
            "open_interest_fp": oi_fp,
            "last_price_c": last_c,
            "prev_yes_bid_c": prev_yb_c, "prev_yes_ask_c": prev_ya_c,
            "status": status, "result": result,
        })
        n_prices += 1

        # Signal row — only for cap contracts (HIGH DEAD_NO) and floor-only (LOW DEAD_NO)
        if not is_low and cap is None:
            continue   # "X or above" HIGH — not our target
        if is_low and (floor_s is None or cap is not None):
            continue   # not a bare-floor LOW contract

        threshold = cap if not is_low else floor_s

        # Get current running extreme for the event_date from METAR state
        ds = _day_state.get(icao, {}).get(event_date)
        if ds is None:
            continue

        current_extreme = ds["min"] if is_low else ds["max"]

        if not is_low:
            gap = threshold - current_extreme   # positive = not yet locked
            is_locked = current_extreme > threshold
        else:
            gap = current_extreme - threshold
            is_locked = current_extreme < threshold

        # Local hour at event date
        now_local = t0.astimezone(z)
        hour_local = now_local.hour

        # Minutes to close
        close_time_str = m.get("close_time", "")
        try:
            close_dt = datetime.datetime.fromisoformat(close_time_str.replace("Z","+00:00"))
            mins_to_close = round((close_dt - t0).total_seconds() / 60)
        except:
            mins_to_close = ""

        p = model_p(hour_local, max(gap, 0))
        trade_sig = 1 if (isinstance(p, float) and p >= 0.86 and 0 <= gap <= 1) else 0
        n_signals += 1
        if trade_sig:
            n_trade_signals += 1

        write_row("signals", date_str, {
            "ts_utc": ts_str, "ticker": ticker, "series": series,
            "event_date": str(event_date), "subtitle": subtitle,
            "threshold": threshold, "is_low": int(is_low),
            "hour_local": hour_local, "current_extreme_f": current_extreme,
            "gap_f": round(gap, 1), "is_locked": int(is_locked),
            "yes_bid_c": yes_bid_c, "yes_ask_c": yes_ask_c,
            "no_bid_c": no_bid_c,   "no_ask_c":  no_ask_c,
            "yes_bid_size": yes_bid_sz, "yes_ask_size": yes_ask_sz,
            "p_model": round(p, 3) if isinstance(p, float) else "",
            "trade_signal": trade_sig,
            "mins_to_close": mins_to_close,
        })

    elapsed = (now_utc() - t0).total_seconds()
    print(f"  → prices={n_prices}  signal_rows={n_signals}  "
          f"trade_signals={n_trade_signals}  elapsed={elapsed:.1f}s", flush=True)

# ── Run loop ──────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=15, help="seconds between ticks")
    ap.add_argument("--once",     action="store_true",  help="single tick then exit")
    args = ap.parse_args()

    print(f"collector started  interval={args.interval}s  datadir={DATADIR}", flush=True)
    print(f"tracking {len(SERIES)} series across {len(ICAOS)} stations", flush=True)

    while True:
        try:
            tick()
        except Exception as e:
            print(f"TICK ERROR: {e}", flush=True)
        if args.once:
            break
        # Sleep to align to interval boundary
        t = now_utc()
        secs = t.minute*60 + t.second + t.microsecond/1e6
        wait = args.interval - (secs % args.interval)
        if wait < 2:
            wait += args.interval
        time.sleep(wait)

if __name__ == "__main__":
    main()
