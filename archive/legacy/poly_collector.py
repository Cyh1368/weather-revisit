#!/usr/bin/env python3
"""
Polymarket weather market data collector
==========================================
Runs every 15 seconds. Writes three CSVs per day:
  data/poly_prices_YYYY-MM-DD.csv   — one row per (tick, open market)
  data/poly_metar_YYYY-MM-DD.csv    — one row per (tick, station) when obs changes
  data/poly_signals_YYYY-MM-DD.csv  — one row per (tick, threshold market) with gap + prices

Settlement source: Wunderground daily history (ICAO embedded in resolutionSource URL).
Temperature data:  AviationWeather API (same ICAO, real-time METAR).

Units: US cities use °F; international use °C — each row records units explicitly.
"""
import argparse, csv, datetime, json, os, queue, re, sys, threading, time
from zoneinfo import ZoneInfo

import requests

HERE    = os.path.dirname(os.path.abspath(__file__))
DATADIR = os.path.join(HERE, "data")
os.makedirs(DATADIR, exist_ok=True)

GAMMA = "https://gamma-api.polymarket.com"
CLOB  = "https://clob.polymarket.com"
AW    = "https://aviationweather.gov/api/data/metar"
NWS   = "https://tgftp.nws.noaa.gov/data/observations/metar/stations/{icao}.TXT"

# ICAO -> (IANA tz, use_fahrenheit)
# Wunderground uses these same stations for settlement.
STATION_META = {
    # US (°F)
    "KLGA": ("America/New_York",    True),
    "KORD": ("America/Chicago",     True),
    "KLAX": ("America/Los_Angeles", True),
    "KMIA": ("America/New_York",    True),
    "KSFO": ("America/Los_Angeles", True),
    "KDFW": ("America/Chicago",     True),
    "KHOU": ("America/Chicago",     True),
    "KPHX": ("America/Phoenix",     True),
    "KDEN": ("America/Denver",      True),
    "KLAS": ("America/Los_Angeles", True),
    "KSEA": ("America/Los_Angeles", True),
    "KATL": ("America/New_York",    True),
    "KMSP": ("America/Chicago",     True),
    "KBOS": ("America/New_York",    True),
    "KDCA": ("America/New_York",    True),
    "KSAT": ("America/Chicago",     True),
    "KOKC": ("America/Chicago",     True),
    "KMSY": ("America/Chicago",     True),
    "KPHL": ("America/New_York",    True),
    "KAUS": ("America/Chicago",     True),
    # International (°C)
    "RKSI": ("Asia/Seoul",          False),
    "NZWN": ("Pacific/Auckland",    False),
    "LEMD": ("Europe/Madrid",       False),
    "EGLC": ("Europe/London",       False),
    "LFPB": ("Europe/Paris",        False),
    "WMKK": ("Asia/Kuala_Lumpur",   False),
    "SBGR": ("America/Sao_Paulo",   False),
    "MMMX": ("America/Mexico_City", False),
    "RJTT": ("Asia/Tokyo",          False),
    "ZGGG": ("Asia/Shanghai",       False),
    "RCSS": ("Asia/Taipei",         False),
    "EDDM": ("Europe/Berlin",       False),
    "WSSS": ("Asia/Singapore",      False),
    "ZBAA": ("Asia/Shanghai",       False),
    "ZUUU": ("Asia/Shanghai",       False),
    "ZGSZ": ("Asia/Shanghai",       False),
    "EHAM": ("Europe/Amsterdam",    False),
    "ZUCK": ("Asia/Shanghai",       False),
    "VHHH": ("Asia/Hong_Kong",      False),
    "EFHK": ("Europe/Helsinki",     False),
    "ZSPD": ("Asia/Shanghai",       False),
    "ZSSS": ("Asia/Shanghai",       False),
    "CYYZ": ("America/Toronto",     False),  # Toronto (°C)
    # Additional stations found in live markets
    "KBKF": ("America/Denver",      True),   # Denver (Buckley)
    "KDAL": ("America/Chicago",     True),   # Dallas Love Field
    "LTAC": ("Europe/Istanbul",     False),  # Ankara
    "RKPK": ("Asia/Seoul",          False),  # Gimhae (Busan)
    "RPLL": ("Asia/Manila",         False),  # Manila
    "SAEZ": ("America/Argentina/Buenos_Aires", False),  # Buenos Aires
    "ZHHH": ("Asia/Shanghai",       False),  # Wuhan
    "ZSQD": ("Asia/Shanghai",       False),  # Qingdao
}

# ── CSV schemas ───────────────────────────────────────────────────────────────
PRICE_COLS = [
    "ts_utc", "condition_id", "event_title", "event_date", "question",
    "icao", "unit",
    "threshold", "bucket_type",       # "ge"=or_higher / "le"=or_below / "rng"
    "rng_lo", "rng_hi",
    "is_highest",                      # 1=daily HIGH market, 0=daily LOW
    "yes_price",                       # outcomePrices[0] (gamma mid)
    "no_price",                        # outcomePrices[1]
    "clob_yes_bid", "clob_yes_ask",    # top of CLOB book
    "clob_no_bid",  "clob_no_ask",
    "last_trade_price",
    "volume", "volume_24h",
    "active", "closed",
]
METAR_COLS = [
    "ts_utc", "icao", "obs_ts_utc",
    "temp_c", "temp_f",
    "day_max_c", "day_max_f",
    "day_min_c", "day_min_f",
    "n_obs_today",
]
SIGNAL_COLS = [
    "ts_utc", "condition_id", "event_title", "event_date", "question",
    "icao", "unit",
    "threshold", "bucket_type", "is_highest",
    "hour_local", "current_extreme",   # in same unit as market
    "gap",                             # threshold - extreme (+ = not yet locked)
    "is_locked",
    "yes_price", "no_price",
    "clob_yes_bid", "clob_yes_ask",
    "clob_no_bid",  "clob_no_ask",
    "mins_to_close",
]

_writers = {}

def _get_writer(kind, date_str):
    key = (kind, date_str)
    if key not in _writers:
        path = os.path.join(DATADIR, f"poly_{kind}_{date_str}.csv")
        new  = not os.path.exists(path)
        fh   = open(path, "a", newline="", buffering=1)
        cols = {"prices": PRICE_COLS, "metar": METAR_COLS, "signals": SIGNAL_COLS}[kind]
        w    = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        if new: w.writeheader()
        _writers[key] = w
    return _writers[key]

def write_row(kind, date_str, row):
    _get_writer(kind, date_str).writerow(row)

def now_utc():
    return datetime.datetime.now(datetime.timezone.utc)

# ── Helpers ───────────────────────────────────────────────────────────────────
def c2f(c):   return round(c * 9/5 + 32, 1)
def f2c(f):   return round((f - 32) * 5/9, 1)

def parse_icao(resolution_source, description=""):
    """Extract ICAO code from Wunderground URL or description."""
    u = re.search(r"wunderground\.com/\S+?/([A-Z]{3,4})\b", resolution_source or "")
    if u: return u.group(1)
    # fallback: look in description
    u = re.search(r"wunderground\.com/\S+?/([A-Z]{3,4})\b", description or "")
    if u: return u.group(1)
    return None

def parse_question(q):
    """
    Parse bucket type and threshold from a Polymarket question.
    Returns (is_highest, bucket_type, lo, hi, threshold) where:
      bucket_type: 'ge' = or_higher, 'le' = or_below, 'rng' = A-B range
      threshold:  the critical value (hi for 'le'/'rng', lo for 'ge')
    """
    is_highest = bool(re.search(r'\bhighest\b', q, re.I))

    # "be 90°F or higher" / "be 15°C or higher"
    m = re.search(r'be (\d+(?:\.\d+)?)[°\s]*(F|C|°F|°C)?\s*or higher', q, re.I)
    if m:
        val = float(m.group(1))
        return (is_highest, "ge", val, None, val)

    # "be 71°F or below"
    m = re.search(r'be (\d+(?:\.\d+)?)[°\s]*(F|C|°F|°C)?\s*or below', q, re.I)
    if m:
        val = float(m.group(1))
        return (is_highest, "le", None, val, val)

    # "be between 86-87°F" or "between 86 and 87"
    m = re.search(r'between (\d+(?:\.\d+)?)\s*(?:-|and)\s*(\d+(?:\.\d+)?)', q, re.I)
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        return (is_highest, "rng", lo, hi, hi)

    return (is_highest, None, None, None, None)

def parse_event_date(title):
    """'Highest temperature in NYC on June 25?' → date"""
    m = re.search(r'on (\w+)\s+(\d+)', title)
    if not m: return None
    month_str, day_str = m.group(1), m.group(2)
    months = {"January":1,"February":2,"March":3,"April":4,"May":5,"June":6,
              "July":7,"August":8,"September":9,"October":10,"November":11,"December":12,
              "Jan":1,"Feb":2,"Mar":3,"Apr":4,"May":5,"Jun":6,
              "Jul":7,"Aug":8,"Sep":9,"Oct":10,"Nov":11,"Dec":12}
    mo = months.get(month_str)
    if not mo: return None
    yr = now_utc().year
    d = datetime.date(yr, mo, int(day_str))
    # If the date is more than 60 days in the past, it's next year
    today = now_utc().date()
    if (today - d).days > 60:
        d = datetime.date(yr + 1, mo, int(day_str))
    return d

# ── Market discovery ──────────────────────────────────────────────────────────
_sess = requests.Session()
_sess.headers["User-Agent"] = "poly-weather-collector/1.0"

def discover_markets():
    """
    Search Gamma API for all open daily temperature events.
    Returns list of dicts with all parsed fields.
    """
    seen = set()
    results = []

    for query in ("Highest temperature", "Lowest temperature"):
        try:
            r = _sess.get(f"{GAMMA}/public-search",
                          params={"q": query, "limit_per_type": 60}, timeout=20)
            r.raise_for_status()
            events = r.json().get("events", [])
        except Exception as e:
            print(f"  [discover] search '{query}' failed: {e}", flush=True)
            continue

        for evt in events:
            title = evt.get("title", "")
            if "temperature in" not in title.lower():
                continue
            evt_date = parse_event_date(title)

            for m in evt.get("markets", []):
                cid = m.get("conditionId") or m.get("id", "")
                if cid in seen or m.get("closed") or not m.get("active", True):
                    continue
                seen.add(cid)

                q  = m.get("question", "")
                is_highest, btype, lo, hi, threshold = parse_question(q)
                if btype is None:
                    continue

                icao = parse_icao(m.get("resolutionSource",""), m.get("description",""))
                if icao is None:
                    continue

                _, use_f = STATION_META.get(icao, ("UTC", True))

                clob_ids = m.get("clobTokenIds", "[]")
                if isinstance(clob_ids, str):
                    clob_ids = json.loads(clob_ids)

                op = m.get("outcomePrices", '["0","1"]')
                if isinstance(op, str): op = json.loads(op)
                yes_price = float(op[0]) if op else 0.0
                no_price  = float(op[1]) if len(op) > 1 else 1.0 - yes_price

                end_date = m.get("endDateIso") or m.get("endDate","")

                results.append({
                    "condition_id":   cid,
                    "event_title":    title,
                    "event_date":     evt_date,
                    "question":       q,
                    "icao":           icao,
                    "unit":           "F" if use_f else "C",
                    "is_highest":     int(is_highest),
                    "bucket_type":    btype,
                    "rng_lo":         lo,
                    "rng_hi":         hi,
                    "threshold":      threshold,
                    "clob_ids":       clob_ids,
                    "yes_price":      yes_price,
                    "no_price":       no_price,
                    "last_trade":     float(m.get("lastTradePrice") or 0),
                    "volume":         m.get("volumeClob") or m.get("volume",""),
                    "volume_24h":     m.get("volume24hrClob") or m.get("volume24hr",""),
                    "active":         int(bool(m.get("active"))),
                    "closed":         int(bool(m.get("closed"))),
                    "end_date_str":   end_date,
                })
    return results

def fetch_clob_book(token_id):
    """Fetch top bid/ask from CLOB for a YES token. Returns (bid, ask) in [0,1]."""
    try:
        r = _sess.get(f"{CLOB}/book", params={"token_id": token_id}, timeout=6)
        data = r.json()
        bids = data.get("bids", [])
        asks = data.get("asks", [])
        top_bid = float(bids[0]["price"]) if bids else None
        top_ask = float(asks[0]["price"]) if asks else None
        return top_bid, top_ask
    except:
        return None, None

# ── METAR (same logic as collector.py) ───────────────────────────────────────
_day_state  = {}   # icao -> { date -> {temps, max_c, min_c} }
_last_obs   = {}   # icao -> last obs_ts_utc

def fetch_metar_nws(icao):
    """NWS .TXT — zero-lag. Returns (obs_dt_utc, temp_c, raw_line)."""
    r = _sess.get(NWS.format(icao=icao), timeout=8)
    r.raise_for_status()
    lines = [l.strip() for l in r.text.strip().splitlines() if l.strip()]
    obs_dt = datetime.datetime.strptime(lines[0], "%Y/%m/%d %H:%M").replace(
        tzinfo=datetime.timezone.utc)
    raw = lines[1] if len(lines) > 1 else ""
    # T-group e.g. T02611028 -> 26.1°C / -2.8°C
    for tok in raw.split():
        if len(tok) == 9 and tok[0] == "T" and tok[1] in "01" and tok[5] in "01":
            sign = -1 if tok[1] == "1" else 1
            temp_c = sign * int(tok[2:5]) / 10.0
            return obs_dt, temp_c, raw
    raise ValueError(f"No T-group for {icao}: {raw}")

def fetch_metar_aw_history(icao, hours=4):
    r = _sess.get(AW, params={"ids": icao, "format": "json",
                               "hours": hours, "taf": "false"}, timeout=15)
    r.raise_for_status()
    return r.json()

def update_station(icao, ts_utc_str):
    """Fetch + update day state. Returns list of METAR rows (only on new obs)."""
    rows = []

    try:
        obs_dt, temp_c, _ = fetch_metar_nws(icao)
    except:
        # NWS .TXT doesn't exist for international stations; fall back to AW
        try:
            hist = fetch_metar_aw_history(icao, hours=1)
            if not hist: return rows
            latest = max(hist, key=lambda o: o.get("obsTime", 0))
            tc = latest.get("temp")
            if tc is None: return rows
            ts_ep = latest.get("obsTime", 0)
            obs_dt = datetime.datetime.fromtimestamp(ts_ep, tz=datetime.timezone.utc)
            temp_c = float(tc)
        except Exception as e:
            print(f"  [{icao}] metar failed: {e}", flush=True)
            return rows

    obs_ts = obs_dt.isoformat()
    if _last_obs.get(icao) == obs_ts:
        return rows   # same reading, skip
    _last_obs[icao] = obs_ts

    # Backfill once on first visit
    if icao not in _day_state:
        _day_state[icao] = {}
        try:
            hist = fetch_metar_aw_history(icao, hours=4)
            tz_name = STATION_META.get(icao, ("UTC", True))[0]
            z = ZoneInfo(tz_name)
            for o in hist:
                ts_ep = o.get("obsTime"); tc = o.get("temp")
                if ts_ep is None or tc is None: continue
                dt_l = datetime.datetime.fromtimestamp(ts_ep, tz=z)
                d = dt_l.date()
                fc = float(tc)
                ds = _day_state[icao].setdefault(d, {"temps": [], "max_c": fc, "min_c": fc})
                ds["temps"].append((ts_ep, fc))
                ds["max_c"] = max(ds["max_c"], fc)
                ds["min_c"] = min(ds["min_c"], fc)
        except:
            pass

    # Inject current reading
    tz_name = STATION_META.get(icao, ("UTC", True))[0]
    z = ZoneInfo(tz_name)
    dt_l = obs_dt.astimezone(z)
    d = dt_l.date()
    ds = _day_state[icao].setdefault(d, {"temps": [], "max_c": temp_c, "min_c": temp_c})
    # Replace same-second obs, then append
    ds["temps"] = [(t, f) for t, f in ds["temps"]
                   if abs(t - obs_dt.timestamp()) > 30]
    ds["temps"].append((obs_dt.timestamp(), temp_c))
    ds["max_c"] = max(f for _, f in ds["temps"])
    ds["min_c"] = min(f for _, f in ds["temps"])

    rows.append({
        "ts_utc":    ts_utc_str,
        "icao":      icao,
        "obs_ts_utc": obs_ts,
        "temp_c":    round(temp_c, 1),
        "temp_f":    c2f(temp_c),
        "day_max_c": round(ds["max_c"], 1),
        "day_max_f": c2f(ds["max_c"]),
        "day_min_c": round(ds["min_c"], 1),
        "day_min_f": c2f(ds["min_c"]),
        "n_obs_today": len(ds["temps"]),
    })
    return rows

# ── Main tick ─────────────────────────────────────────────────────────────────
_markets_cache   = []
_cache_refreshed = 0
CACHE_TTL        = 300   # re-discover markets every 5 min

tick_n = 0

def tick():
    global tick_n, _markets_cache, _cache_refreshed
    tick_n += 1
    t0     = now_utc()
    ts_str = t0.isoformat()
    date_str = t0.strftime("%Y-%m-%d")

    print(f"\n[{t0.strftime('%H:%M:%S')} UTC] tick {tick_n}", flush=True)

    # ── Refresh market list every 5 min ──────────────────────────────────────
    if time.time() - _cache_refreshed > CACHE_TTL or not _markets_cache:
        print("  refreshing market list...", flush=True)
        _markets_cache   = discover_markets()
        _cache_refreshed = time.time()
        print(f"  {len(_markets_cache)} markets loaded", flush=True)

    markets = _markets_cache

    # ── Identify unique ICAOs needed ─────────────────────────────────────────
    icaos_needed = list(set(m["icao"] for m in markets))

    # ── Fetch METAR in parallel ───────────────────────────────────────────────
    metar_q = queue.Queue()
    def _fetch(icao):
        metar_q.put((icao, update_station(icao, ts_str)))

    threads = [threading.Thread(target=_fetch, args=(i,), daemon=True)
               for i in icaos_needed]
    for th in threads: th.start()
    for th in threads: th.join(timeout=12)

    metar_results = {}
    while not metar_q.empty():
        icao, rows = metar_q.get()
        metar_results[icao] = rows
        for row in rows:
            write_row("metar", date_str, row)
            print(f"  METAR {icao}: {row['temp_c']}°C/{row['temp_f']}°F  "
                  f"max={row['day_max_c']}°C  min={row['day_min_c']}°C  "
                  f"obs={row['obs_ts_utc'][11:16]}Z", flush=True)

    # ── Fetch CLOB prices in parallel ────────────────────────────────────────
    clob_q = queue.Queue()
    def _fetch_clob(m):
        ids = m.get("clob_ids", [])
        yes_bid, yes_ask = fetch_clob_book(ids[0]) if ids else (None, None)
        no_bid,  no_ask  = fetch_clob_book(ids[1]) if len(ids) > 1 else (None, None)
        clob_q.put((m["condition_id"], yes_bid, yes_ask, no_bid, no_ask))

    threads = [threading.Thread(target=_fetch_clob, args=(m,), daemon=True)
               for m in markets]
    for th in threads: th.start()
    for th in threads: th.join(timeout=12)

    clob_prices = {}
    while not clob_q.empty():
        cid, yb, ya, nb, na = clob_q.get()
        clob_prices[cid] = (yb, ya, nb, na)

    # ── Write price + signal rows ─────────────────────────────────────────────
    n_prices = n_signals = n_trade_signals = 0

    for m in markets:
        cid      = m["condition_id"]
        icao     = m["icao"]
        use_f    = m["unit"] == "F"
        tz_name  = STATION_META.get(icao, ("UTC", True))[0]
        z        = ZoneInfo(tz_name)
        evt_date = m["event_date"]

        yb, ya, nb, na = clob_prices.get(cid, (None, None, None, None))

        def fmt(v): return round(v, 4) if v is not None else ""

        # Price row
        write_row("prices", date_str, {
            "ts_utc":          ts_str,
            "condition_id":    cid,
            "event_title":     m["event_title"],
            "event_date":      str(evt_date) if evt_date else "",
            "question":        m["question"],
            "icao":            icao,
            "unit":            m["unit"],
            "threshold":       m["threshold"],
            "bucket_type":     m["bucket_type"],
            "rng_lo":          m["rng_lo"] if m["rng_lo"] is not None else "",
            "rng_hi":          m["rng_hi"] if m["rng_hi"] is not None else "",
            "is_highest":      m["is_highest"],
            "yes_price":       round(m["yes_price"], 4),
            "no_price":        round(m["no_price"], 4),
            "clob_yes_bid":    fmt(yb),
            "clob_yes_ask":    fmt(ya),
            "clob_no_bid":     fmt(nb),
            "clob_no_ask":     fmt(na),
            "last_trade_price": round(m["last_trade"], 4),
            "volume":          m["volume"],
            "volume_24h":      m["volume_24h"],
            "active":          m["active"],
            "closed":          m["closed"],
        })
        n_prices += 1

        # Signal rows — only for "ge" (or_higher) and "le" (or_below) threshold contracts
        if m["bucket_type"] not in ("ge", "le"):
            continue
        if evt_date is None:
            continue

        ds = _day_state.get(icao, {}).get(evt_date)
        if ds is None:
            continue

        max_c = ds["max_c"]
        min_c = ds["min_c"]

        # Convert extreme to market unit
        if use_f:
            current_extreme = c2f(max_c) if m["is_highest"] else c2f(min_c)
        else:
            current_extreme = max_c if m["is_highest"] else min_c

        threshold = m["threshold"]
        btype     = m["bucket_type"]

        if btype == "ge":
            # "X or higher" HIGH: locks when extreme >= X
            is_locked = (current_extreme >= threshold)
            gap = threshold - current_extreme  # positive = not yet locked
        else:
            # "X or below" HIGH: locks when extreme <= X (i.e. never going above X)
            # or LOW "X or below": locks when extreme <= X
            is_locked = (current_extreme <= threshold)
            gap = current_extreme - threshold  # positive = not yet locked

        now_local  = t0.astimezone(z)
        hour_local = now_local.hour

        try:
            close_dt   = datetime.datetime.fromisoformat(
                m["end_date_str"].replace("Z", "+00:00"))
            mins_close = round((close_dt - t0).total_seconds() / 60)
        except:
            mins_close = ""

        trade_sig = 1 if (not is_locked and 0 <= gap <= 1) else 0
        n_signals += 1
        if trade_sig: n_trade_signals += 1

        write_row("signals", date_str, {
            "ts_utc":          ts_str,
            "condition_id":    cid,
            "event_title":     m["event_title"],
            "event_date":      str(evt_date),
            "question":        m["question"],
            "icao":            icao,
            "unit":            m["unit"],
            "threshold":       threshold,
            "bucket_type":     btype,
            "is_highest":      m["is_highest"],
            "hour_local":      hour_local,
            "current_extreme": round(current_extreme, 1),
            "gap":             round(gap, 1),
            "is_locked":       int(is_locked),
            "yes_price":       round(m["yes_price"], 4),
            "no_price":        round(m["no_price"], 4),
            "clob_yes_bid":    fmt(yb),
            "clob_yes_ask":    fmt(ya),
            "clob_no_bid":     fmt(nb),
            "clob_no_ask":     fmt(na),
            "mins_to_close":   mins_close,
        })

    elapsed = (now_utc() - t0).total_seconds()
    print(f"  → prices={n_prices}  signal_rows={n_signals}  "
          f"trade_signals={n_trade_signals}  elapsed={elapsed:.1f}s", flush=True)

# ── Run loop ──────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=15)
    ap.add_argument("--once",     action="store_true")
    args = ap.parse_args()

    print(f"poly_collector started  interval={args.interval}s  datadir={DATADIR}", flush=True)

    while True:
        try:
            tick()
        except Exception as e:
            print(f"TICK ERROR: {e}", flush=True)
        if args.once:
            break
        t = now_utc()
        secs = t.minute * 60 + t.second + t.microsecond / 1e6
        wait = args.interval - (secs % args.interval)
        if wait < 2: wait += args.interval
        time.sleep(wait)

if __name__ == "__main__":
    main()
