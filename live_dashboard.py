#!/usr/bin/env python3
"""
Live weather dashboard — port 8099 — MADIS HF-ASOS 5-minute source.

Replaces the old hourly-METAR data path for BOTH collection and display:

  * a background thread polls MADIS HF-ASOS (5-min) every REFRESH_SEC and keeps one
    5-minute temperature series per station (current Local-Standard-Time day);
  * that series is what the charts plot and what the diurnal forecast curve is fit
    to — so the displayed daily high matches the ASOS/CLI value Kalshi settles on
    (no more 64-vs-65);
  * because we re-poll every REFRESH_SEC (< 30 s), the data-freshness age shown
    never exceeds 30 s; a 5-minute obs is "kept" between refreshes and "updated"
    the moment a new 5-minute mark arrives.

Kalshi contracts / bin cutoffs / opportunities still come from the collector's
``data/snapshot.json`` (kept fresh by sync_live.sh); only the temperature/forecast
half is replaced.

Persistence (the "data collection"):
  data/temp5min_<LSTdate>.csv   5-minute series  (ts_utc,icao,temp5_f,day_max5_f,day_min5_f)
"""
import csv, os, json, time, datetime, threading
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

from flask import Flask, jsonify, render_template_string, request

import dashboard as dash
import forecast
import asos_temp
import fetch_madis
import fetch_metar
import kalshi_auth

app = Flask(__name__)
DATADIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
SNAPSHOT = os.path.join(DATADIR, "snapshot.json")

STATIONS = sorted(asos_temp.ICAO_TO_LST_OFFSET)
REFRESH_SEC = 20            # MADIS poll cadence (< 30 s -> displayed age < 30 s)
MADIS_HOURS = 2
METAR_REFRESH_SEC = 300     # official hourly-METAR poll cadence (changes ~hourly)
METAR_HOURS = 20            # hourly-METAR look-back (covers the LST day so far)
PRICES_REFRESH_SEC = 30     # live Kalshi market-quote poll cadence
MADIS_HW_F = 0.9            # MADIS 5-min is whole-°C: ±0.9°F measurement band
# Hourly METAR is NOT the 0.1°C it advertises.  Verified empirically (215 obs across
# 12 stations): every value sits within 0.08°F of a whole °F, while only 12% are whole
# °C — the station reports in WHOLE °F and the API re-expresses it as 0.1°C.  So the
# true resolution is 1°F → ±0.5°F band, not the ±0.09°F we assumed.  Still tighter
# than MADIS's ±0.9°F, but it no longer collapses the daily-high distribution onto a
# single value when a METAR is the running max.
METAR_HW_F = 0.5
FORECAST_START_HOUR = 6      # don't forecast/signal a new day before 6am wall-clock local
PEAK_SEARCH_END_HOUR = 19    # search the daily-high peak out to 7pm local (matches the
                             # peak-time slider's 7pm max, so a late pin is captured;
                             # dry/western stations can peak well after the 4pm default)
DEFAULT_FIT_START_HOUR = 8   # default fit-window start (local): the stable zone — drops the
                             # flat overnight plateau and clears the ~05:30-06:30 dawn-edge
                             # instability (see fit-window start-time study). User can drag earlier.
WX_MAX_AGE_S = 75 * 60       # ignore present-weather older than this (stale rain)
# Wall-clock (DST-aware) timezone per station, used ONLY for the 6am wake-up gate.
# Day BOUNDARIES still use the LST standard offset (settlement-correct); but the
# "morning ramp has begun" check follows the sun, i.e. real local time — so in summer
# Eastern stations wake at 6am EDT, not 6am EST.  Arizona (KPHX) never observes DST,
# which America/Phoenix handles automatically.
_OFFSET_TO_TZ = {-5: "America/New_York", -6: "America/Chicago",
                 -7: "America/Denver", -8: "America/Los_Angeles"}
ICAO_TO_TZ = {ic: ("America/Phoenix" if ic == "KPHX"
                   else _OFFSET_TO_TZ.get(off, "UTC"))
              for ic, off in asos_temp.ICAO_TO_LST_OFFSET.items()}
# Short symbol for chart x-axis labels, by LST offset (KPHX is Mountain).
_OFFSET_TO_TZLABEL = {-5: "ET", -6: "CT", -7: "MT", -8: "PT"}
ICAO_TO_TZLABEL = {ic: _OFFSET_TO_TZLABEL.get(off, "Z")
                   for ic, off in asos_temp.ICAO_TO_LST_OFFSET.items()}

UTC = datetime.timezone.utc

# Kalshi series we quote: HIGH (model-vs-market + opportunities) and LOW (chart bin
# edges + contracts).  Fetched live so the dashboard no longer depends on the
# collector's synced snapshot.json for prices.
_PRICE_SERIES = ([(s, False) for s in sorted(set(dash.ICAO_TO_SERIES.values()))]
                 + [(s, True) for s in sorted(set(dash.ICAO_TO_LOW_SERIES.values()))])
_MONTHS = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
           "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12}
_KALSHI = None              # lazy Kalshi client (needs .env keys)

# in-memory state, guarded by LOCK
LOCK = threading.Lock()
STATE = {
    "raw": {ic: {} for ic in STATIONS},   # ic -> {minute_epoch: temp_f}  (MADIS 5-min)
    "metar": {ic: {} for ic in STATIONS}, # ic -> {obs_epoch: temp_f}     (official hourly)
    "sixmax": {ic: {} for ic in STATIONS},# ic -> {obs_epoch: six_c}      (6-hour max, 0.1°C)
    "wx": {},                              # ic -> {wx, precip_in, visib, ts} (present weather)
    "prices": [],                          # live Kalshi price rows (snapshot-shaped)
    "last_madis": None,                    # epoch of last successful MADIS refresh
    "last_metar": None,                    # epoch of last successful METAR refresh
    "last_sixmax": None,                   # epoch of last successful 6h-max refresh
    "last_prices": None,                   # epoch of last successful Kalshi quote refresh
    "errors": [],                          # recent fetch errors
}


# ── cross-check + merge ──────────────────────────────────────────────────────
def _minute(ep):
    return int(ep // 60) * 60


# ── persistence ──────────────────────────────────────────────────────────────
def _iso(ep):
    return datetime.datetime.fromtimestamp(ep, UTC).isoformat()


def persist():
    """Write the 5-min series (with per-LST-date running extremes) for each date."""
    by_date = {}     # date -> list of rows
    with LOCK:
        for ic, slots in STATE["raw"].items():
            pts = [(ts, v) for ts, v in slots.items()]
            ext = asos_temp.daily_extremes(ic, pts)
            for ts in sorted(slots):
                v = slots[ts]
                d = asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ts, UTC))
                ed = ext.get(d, {})
                by_date.setdefault(d, []).append(
                    {"ts_utc": _iso(ts), "icao": ic, "temp5_f": round(v, 2),
                     "day_max5_f": ed.get("max_f_round"), "day_min5_f": ed.get("min_f_round")})
    for d, rows in by_date.items():
        _write(os.path.join(DATADIR, f"temp5min_{d}.csv"),
               ["ts_utc", "icao", "temp5_f", "day_max5_f", "day_min5_f"], rows)


def _write(path, cols, rows):
    rows.sort(key=lambda r: (r["ts_utc"], r["icao"]))
    tmp = path + ".tmp"
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def reload_today():
    """On startup, repopulate STATE from today's 5-min series CSVs."""
    now = datetime.datetime.now(UTC)
    dates = {asos_temp.lst_date(ic, now) for ic in STATIONS}
    for d in dates:
        path = os.path.join(DATADIR, f"temp5min_{d}.csv")
        if not os.path.exists(path):
            continue
        with open(path) as f:
            for r in csv.DictReader(f):
                try:
                    ts = _minute(datetime.datetime.fromisoformat(r["ts_utc"]).timestamp())
                    v = float(r["temp5_f"])
                except (ValueError, KeyError):
                    continue
                ic = r["icao"]
                if ic not in STATE["raw"]:
                    continue
                # only keep current-LST-day points for this station
                if asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ts, UTC)) \
                        == asos_temp.lst_date(ic, now):
                    STATE["raw"][ic][ts] = v


# ── background refresher ─────────────────────────────────────────────────────
def _prune_stale():
    """Drop any point whose LST date is no longer the station's current day.

    ``_ingest``/``refresh_*`` only ever ADD current-day points; without this a
    process running across local midnight would keep yesterday's readings forever,
    so the daily-high fit would span two days and report yesterday's afternoon peak
    as today's high.  Pruning makes the day genuinely renew at local midnight.
    Call under LOCK."""
    now = datetime.datetime.now(UTC)
    for key in ("raw", "metar", "sixmax"):
        for ic in STATIONS:
            slots = STATE[key].get(ic)
            if not slots:
                continue
            today = asos_temp.lst_date(ic, now)
            stale = [ep for ep in slots
                     if asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ep, UTC)) != today]
            for ep in stale:
                del slots[ep]


def _ingest(fetched):
    """Merge a {icao: [(epoch,f)]} MADIS fetch into STATE['raw'], keeping only
    current-LST-day points per station."""
    now = datetime.datetime.now(UTC)
    with LOCK:
        for ic in STATIONS:
            today = asos_temp.lst_date(ic, now)
            for ep, f in fetched.get(ic, []):
                if asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ep, UTC)) == today:
                    STATE["raw"][ic][_minute(ep)] = f


def _backfill_hours():
    """Hours back to the earliest station's current-LST-midnight (capped), so a
    deep fetch can fill the whole day-so-far rather than just the last MADIS_HOURS."""
    now = datetime.datetime.now(UTC)
    hrs = 0.0
    for ic in STATIONS:
        off = asos_temp.ICAO_TO_LST_OFFSET.get(ic, 0)
        d_lst = datetime.date.fromisoformat(asos_temp.lst_date(ic, now))
        mid = (datetime.datetime.combine(d_lst, datetime.time(0, 0))
               - datetime.timedelta(hours=off)).replace(tzinfo=UTC)
        hrs = max(hrs, (now - mid).total_seconds() / 3600)
    return min(25, int(hrs) + 1)


def refresh_madis(hours_back=MADIS_HOURS):
    """The data source.  The steady poll uses the short MADIS_HOURS window (cheap,
    drives the < 30 s freshness); a larger ``hours_back`` is used once at startup to
    backfill the morning so the 5-min line spans the whole LST day, not just the
    last couple of hours."""
    try:
        mad = fetch_madis.fetch_ticks(STATIONS, hours_back=hours_back)
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("madis")] \
                              + [f"madis: {e}"]
        return False
    if not mad:
        return False
    _ingest(mad)
    with LOCK:
        STATE["last_madis"] = time.time()
        STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("madis")]
    persist()
    return True


def refresh_metar():
    """Official hourly METAR — overlaid as hollow dots; polled every few minutes."""
    try:
        obs = fetch_metar.fetch_hourly(STATIONS, hours=METAR_HOURS)
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("metar")] \
                              + [f"metar: {e}"]
        return False
    if not obs:
        return False
    now = datetime.datetime.now(UTC)
    with LOCK:
        for ic in STATIONS:
            today = asos_temp.lst_date(ic, now)
            for ep, f in obs.get(ic, []):
                if asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ep, UTC)) == today:
                    STATE["metar"][ic][ep] = f
        STATE["last_metar"] = time.time()
        STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("metar")]
    # present-weather (rain/snow/TS) for the per-chart precipitation indicator
    try:
        wx = fetch_metar.fetch_wx(STATIONS)
        with LOCK:
            STATE["wx"] = wx
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("wx")] \
                              + [f"wx: {e}"]
    return True


def persist_sixmax():
    """Append-rewrite the per-LST-date 6-hour-max CSV (one row per obs that carried
    a 1xxxx group).  data/sixmax_<date>.csv  (ts_utc,icao,six_c,six_f)."""
    by_date = {}
    with LOCK:
        snap = {ic: dict(slots) for ic, slots in STATE["sixmax"].items()}
    for ic, slots in snap.items():
        for ep, c in slots.items():
            d = asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ep, UTC))
            by_date.setdefault(d, []).append(
                {"ts_utc": _iso(ep), "icao": ic, "six_c": round(c, 1),
                 "six_f": fetch_metar.c2f(c)})
    for d, rows in by_date.items():
        _write(os.path.join(DATADIR, f"sixmax_{d}.csv"),
               ["ts_utc", "icao", "six_c", "six_f"], rows)


def refresh_sixmax():
    """Fetch the METAR 6-hour-max (1xxxx) groups and keep the current-LST-day set
    per station.  These are settlement-grade continuous maxima (0.1°C) reported at
    the synoptic hours; the highest one today is a hard floor on the daily high."""
    try:
        obs = fetch_metar.fetch_6h_max(STATIONS, hours=METAR_HOURS)
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("sixmax")] \
                              + [f"sixmax: {e}"]
        return False
    if not obs:
        return False
    now = datetime.datetime.now(UTC)
    with LOCK:
        for ic in STATIONS:
            today = asos_temp.lst_date(ic, now)
            for ep, c in obs.get(ic, []):
                if asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ep, UTC)) == today:
                    STATE["sixmax"][ic][ep] = c
        STATE["last_sixmax"] = time.time()
        STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("sixmax")]
    persist_sixmax()
    return True


def reload_sixmax_today():
    """On startup, repopulate today's 6h-max from sixmax_<date>.csv."""
    now = datetime.datetime.now(UTC)
    for d in {asos_temp.lst_date(ic, now) for ic in STATIONS}:
        path = os.path.join(DATADIR, f"sixmax_{d}.csv")
        if not os.path.exists(path):
            continue
        with open(path) as f:
            for r in csv.DictReader(f):
                ic = r.get("icao")
                if ic not in STATE["sixmax"]:
                    continue
                try:
                    ep = datetime.datetime.fromisoformat(r["ts_utc"]).timestamp()
                    c = float(r["six_c"])
                except (ValueError, KeyError, TypeError):
                    continue
                if asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ep, UTC)) \
                        == asos_temp.lst_date(ic, now):
                    STATE["sixmax"][ic][ep] = c


def _dc(val, mult=100):
    """Kalshi dollar field -> cents number (matches collector's price schema)."""
    try:
        return round(float(val) * mult, 2)
    except (TypeError, ValueError):
        return ""


def _event_date(ticker):
    code = ticker.split("-")[1]                       # e.g. "26JUN27"
    return datetime.date(2000 + int(code[:2]), _MONTHS[code[2:5]], int(code[5:]))


def _price_rows_for(series, is_low, ts_str):
    """Fetch one series' open markets and map them to snapshot-shaped price rows."""
    resp = _KALSHI.req("GET", "/markets",
                       params={"series_ticker": series, "status": "open", "limit": 40})
    rows = []
    for m in resp.get("markets", []):
        ticker = m.get("ticker")
        if not ticker:
            continue
        try:
            ev = str(_event_date(ticker))
        except Exception:
            ev = ""
        cap, fl = m.get("cap_strike"), m.get("floor_strike")
        rows.append({
            "ts_utc": ts_str, "ticker": ticker, "series": series,
            "event_date": ev,
            "subtitle": m.get("yes_sub_title") or m.get("subtitle") or "",
            "cap_strike": cap if cap is not None else "",
            "floor_strike": fl if fl is not None else "",
            "is_low": int(is_low),
            "yes_bid_c": _dc(m.get("yes_bid_dollars")), "yes_ask_c": _dc(m.get("yes_ask_dollars")),
            "no_bid_c": _dc(m.get("no_bid_dollars")),   "no_ask_c": _dc(m.get("no_ask_dollars")),
            "last_price_c": _dc(m.get("last_price_dollars")),
            "volume_fp": m.get("volume") if m.get("volume") is not None else "",
            "open_interest_fp": m.get("open_interest") if m.get("open_interest") is not None else "",
            "status": m.get("status", ""), "result": m.get("result", ""),
        })
    return rows


def refresh_prices():
    """Live Kalshi quotes for all displayed series — replaces the stale snapshot."""
    global _KALSHI
    try:
        if _KALSHI is None:
            _KALSHI = kalshi_auth.Kalshi()
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("prices")] \
                              + [f"prices: auth {e}"]
        return False
    ts_str = datetime.datetime.now(UTC).isoformat()
    rows = []
    try:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for part in ex.map(lambda sl: _price_rows_for(sl[0], sl[1], ts_str), _PRICE_SERIES):
                rows.extend(part)
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("prices")] \
                              + [f"prices: {e}"]
        return False
    if not rows:
        return False
    with LOCK:
        STATE["prices"] = rows
        STATE["last_prices"] = time.time()
        STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("prices")]
    return True


def refresher_loop():
    # One deep MADIS backfill to the start of the LST day, so the 5-min line is
    # complete for stations that were not being collected earlier today; after
    # that the cheap MADIS_HOURS window keeps it fresh.
    try:
        refresh_madis(hours_back=_backfill_hours())
    except Exception as e:
        with LOCK:
            STATE["errors"] = [f"backfill: {e}"]
    last_metar = last_prices = 0
    while True:
        try:
            refresh_madis()
            if time.time() - last_metar >= METAR_REFRESH_SEC:
                if refresh_metar():
                    last_metar = time.time()
                refresh_sixmax()        # 6-hour-max groups update on the METAR cadence
            if time.time() - last_prices >= PRICES_REFRESH_SEC:
                if refresh_prices():
                    last_prices = time.time()
        except Exception as e:
            with LOCK:
                STATE["errors"] = [f"loop: {e}"]
        time.sleep(REFRESH_SEC)


# ── snapshot (Kalshi contracts / cutoffs) ────────────────────────────────────
def load_snapshot():
    try:
        with open(SNAPSHOT) as f:
            return json.load(f)
    except Exception:
        return {"prices": [], "signals": [], "cutoffs": {}}


# ── assemble the API payload ─────────────────────────────────────────────────
def build_payload(windows=None, peaks=None):
    """``windows`` maps icao -> (from_hour, to_hour) in LOCAL time (each 0-23 or None),
    restricting which observations that station's fit / Monte-Carlo / predicted high
    use — letting the user drop the stale flat overnight plateau that drags the diurnal
    fit (and can make it read 'already peaked').  It does NOT change the plotted 5-min
    line, the running max, or signals' settlement data — only what the forecast fits.
    ``peaks`` maps icao -> peak wall-clock minutes-after-midnight (e.g. 960 = 4pm local);
    overrides where the diurnal peak is pinned for that station (the 1pm-5pm slider)."""
    windows = windows or {}
    peaks = peaks or {}
    now = datetime.datetime.now(UTC)
    now_ts = now.timestamp()
    with LOCK:
        _prune_stale()                       # renew the day: drop pre-today points
        raw = {ic: dict(slots) for ic, slots in STATE["raw"].items()}
        metar_raw = {ic: dict(slots) for ic, slots in STATE["metar"].items()}
        six_raw = {ic: dict(slots) for ic, slots in STATE["sixmax"].items()}
        wx_raw = dict(STATE["wx"])
        live_prices = list(STATE["prices"])
        last_madis = STATE["last_madis"]
        last_sixmax = STATE["last_sixmax"]
        last_prices = STATE["last_prices"]
        errors = list(STATE["errors"])
    refresh_age = round(now_ts - last_madis) if last_madis else None
    prices_age = round(now_ts - last_prices) if last_prices else None

    # 6-hour-max summary: newest group per station + today's high (the hard floor on
    # the daily high, in whole °F).  six_floor_by_series feeds bin elimination.
    sixmax_table, six_floor_by_series = [], {}
    for ic in STATIONS:
        items = sorted(six_raw.get(ic, {}).items())
        if not items:
            continue
        newest_ep, _ = items[-1]
        day_six_c = max(c for _, c in items)
        six_f = fetch_metar.c2f(day_six_c)
        ser = dash.ICAO_TO_SERIES.get(ic)
        if ser:
            six_floor_by_series[ser] = six_f
        sixmax_table.append({
            "icao": ic, "city": dash.CITY.get(ic, ic),
            "six_f": six_f, "six_c": round(day_six_c, 1),
            "obs_z": datetime.datetime.fromtimestamp(newest_ep, UTC).strftime("%H:%M"),
            "age_sec": round(now_ts - newest_ep),
        })
    sixmax_table.sort(key=lambda x: x["icao"])
    six_age = round(now_ts - last_sixmax) if last_sixmax else None

    # per-station 5-min series (sorted by time)
    merged = {}
    for ic in STATIONS:
        m = sorted(raw[ic].items())
        if m:
            merged[ic] = m

    # Kalshi quotes come live from the API; fall back to the synced snapshot's
    # prices only if the live fetch hasn't succeeded yet.
    snap = load_snapshot()
    if live_prices:
        snap = {**snap, "prices": live_prices}
    date_for_cuts = now.strftime("%Y-%m-%d")
    high_map, low_map = dash.integer_cutoffs(snap, date_for_cuts)

    # shared x-range across charts
    first = [m[0][0] for m in merged.values()]
    last = [m[-1][0] for m in merged.values()]
    gx0 = min(first) if first else None
    gx1 = (max(last) + dash.HORIZON_SEC) if last else None

    charts, metar_table, fc_map, forecasts = [], [], {}, []
    tzoff_s = {}
    fit_default_lo = {}                  # per-station default left edge (8am local, epoch)
    for ic in sorted(merged):
        pts = [(datetime.datetime.fromtimestamp(ts, UTC), v) for ts, v in merged[ic]]
        obs = [(ts, v) for ts, v in merged[ic]]
        dmax = max(v for _, v in obs); dmin = min(v for _, v in obs)
        hser = dash.ICAO_TO_SERIES.get(ic); lser = dash.ICAO_TO_LOW_SERIES.get(ic)
        high_cuts = sorted(high_map.get(hser, set())) if hser else []
        low_cuts = sorted(low_map.get(lser, set())) if lser else []

        # forecast fit to the 5-min series, bounded by LST midnight so the
        # running-max Monte-Carlo (daily-high distribution) stops at the
        # contract's settlement day-end.
        fc = None
        off = asos_temp.ICAO_TO_LST_OFFSET.get(ic, 0)
        d_lst = datetime.date.fromisoformat(asos_temp.lst_date(ic, now))
        day_end_epoch = (datetime.datetime.combine(
            d_lst + datetime.timedelta(days=1), datetime.time(0, 0))
            - datetime.timedelta(hours=off)).replace(tzinfo=UTC).timestamp()
        # The diurnal daily-high fit only makes sense once the morning ramp has
        # begun: between local midnight and dawn it sees only the overnight minimum
        # and extrapolates a garbage high.  Hold off until 6am LST so no stale /
        # noisy forecast (and no signal built from it) appears overnight.  Use the
        # DST-aware wall clock (the ramp follows the sun), not the LST offset.
        local_now = now.astimezone(ZoneInfo(ICAO_TO_TZ.get(ic, "UTC")))
        tzoff_s[ic] = local_now.utcoffset().total_seconds()   # DST-aware, for bar labels
        awake = local_now.hour >= FORECAST_START_HOUR
        # Cap the daily-high peak search at 6pm local (the high is essentially always
        # in by then) so the predicted high is found at the real afternoon turnover,
        # not at the still-climbing display-horizon edge.
        peak_end_epoch = local_now.replace(
            hour=PEAK_SEARCH_END_HOUR, minute=0, second=0, microsecond=0).timestamp()
        # Fit to BOTH series: the MADIS 5-min cloud (±0.9°F) plus the precise 0.1°C
        # hourly METAR points (±0.09°F).  The precise points anchor the curve and,
        # when one is at/above the running max, give the daily-high peak a tight band.
        fit_pts = [(ts, v) for ts, v in obs]
        fit_hw = [MADIS_HW_F] * len(fit_pts)
        for ep, v in sorted(metar_raw.get(ic, {}).items()):
            fit_pts.append((ep, v)); fit_hw.append(METAR_HW_F)
        # Fit window (absolute epochs).  Default left edge = 8am local (the stable zone);
        # the user can override per station by dragging the bar.  Right edge open = now.
        # Trims the flat overnight plateau / dawn-edge that destabilise the fit.
        default_lo = local_now.replace(hour=DEFAULT_FIT_START_HOUR, minute=0,
                                       second=0, microsecond=0).timestamp()
        fit_default_lo[ic] = default_lo
        win_lo, win_hi = windows[ic] if ic in windows else (default_lo, None)
        if win_lo is not None or win_hi is not None:
            lo = win_lo if win_lo is not None else float("-inf")
            hi = win_hi if win_hi is not None else float("inf")
            kept = [(pt, hw) for pt, hw in zip(fit_pts, fit_hw) if lo <= pt[0] <= hi]
            fit_pts = [pt for pt, _ in kept]
            fit_hw = [hw for _, hw in kept]
        # Weather-aware forecast (Levers 1 & 2): cap the remaining afternoon rise and
        # widen the band when it is actively raining/foggy.  Only apply a FRESH wx
        # reading (within WX_MAX_AGE_S) — stale rain that has since stopped must not
        # keep suppressing a clearing afternoon.
        wx_now = wx_raw.get(ic)
        wx_state = None
        if wx_now and now_ts - wx_now.get("ts", 0) <= WX_MAX_AGE_S:
            t_f, td_f = wx_now.get("temp"), wx_now.get("dewp")
            spread = (t_f - td_f) if isinstance(t_f, (int, float)) \
                and isinstance(td_f, (int, float)) else None
            wx_state = fetch_metar.classify_wx(
                wx_now.get("wx"), wx_now.get("precip_in"), wx_now.get("visib"),
                spread=spread)
        # user-selected peak time (wall-clock minutes after local midnight) -> seconds
        # since LST midnight, which is what the fit's pinned basis expects.  Default
        # (not set) leaves forecast.PEAK_SEC (15:00 LST).
        local_mid = day_end_epoch - 86400.0
        if ic in peaks:
            ph = int(peaks[ic])
            peak_sec = (local_now.replace(hour=ph // 60, minute=ph % 60, second=0,
                                          microsecond=0).timestamp() - local_mid)
        else:
            peak_sec = forecast.PEAK_SEC
        r = (forecast.fit_and_predict(fit_pts, day_end_epoch=day_end_epoch,
                                      halfwidths=fit_hw, peak_end_epoch=peak_end_epoch,
                                      wx_state=wx_state, peak_sec=peak_sec)
             if awake and len(fit_pts) >= 6 else None)
        if r:
            pk = datetime.datetime.fromtimestamp(r["peak_time_epoch"], UTC)
            fc = {"series": hser or "", "line": r["line"], "band": r["band"],
                  "peak_time_epoch": r["peak_time_epoch"],
                  "predicted_high_f": r["predicted_high"],
                  "wx_adj": r.get("wx_adj")}
            fc_map[ic] = {**fc, "day_max_f": round(dmax, 1),
                          "high_ci95_f": r["high_ci95"],
                          "peak_time_utc": pk.isoformat(),
                          "peak_reached": int(r["peak_reached"]),
                          "n_obs": r["n"], "model": r["model"],
                          "high_dist": r.get("high_dist"),
                          "wx_adj": r.get("wx_adj"),
                          "event_date": d_lst.isoformat()}

        obs_age = round(now_ts - obs[-1][0])   # time since last MADIS observation
        hourly = sorted(metar_raw.get(ic, {}).items())   # official hourly METAR overlay
        charts.append({"icao": ic,
                       "svg": dash.build_chart(ic, pts, high_cuts, low_cuts, dmax, dmin,
                                               x_min=gx0, x_max=gx1, fc=fc,
                                               now_ts=now_ts, data_age_sec=obs_age,
                                               hourly_points=hourly,
                                               tz=ZoneInfo(ICAO_TO_TZ.get(ic, "UTC")),
                                               tz_label=ICAO_TO_TZLABEL.get(ic, "Z"),
                                               wx=wx_raw.get(ic))})
        last_dt = pts[-1][0]
        metar_table.append({
            "icao": ic, "city": dash.CITY.get(ic, ic),
            "temp_f": round(pts[-1][1], 1),
            "day_max_f": round(dmax, 1), "day_min_f": round(dmin, 1),
            "obs": last_dt.strftime("%H:%M"), "obs_age_sec": obs_age,
            "n_obs": len(obs),
        })

    for ic, f in fc_map.items():
        pk = f.get("peak_time_utc", "") or ""
        forecasts.append({
            "icao": ic, "city": dash.CITY.get(ic, ic), "series": f.get("series", ""),
            "kalshi_url": dash.kalshi_url(f.get("series", "")),
            "day_max_f": f.get("day_max_f"),
            "predicted_high_f": f.get("predicted_high_f"),
            "high_ci95_f": f.get("high_ci95_f"),
            "peak_z": pk[11:16] if len(pk) >= 16 else "",
            "peak_reached": f.get("peak_reached", 0),
            "n_obs": f.get("n_obs"), "model": f.get("model", ""),
        })
    forecasts.sort(key=lambda x: x["icao"])

    contracts = dash.build_contracts(snap)
    snap_fc = {ic: {"series": f["series"], "band": f["band"]} for ic, f in fc_map.items()}
    opportunities = dash.build_opportunities({"forecasts": snap_fc}, contracts, date_for_cuts)

    # Model-vs-market: each daily-high bin's model probability (running-max MC)
    # vs the Kalshi-implied probability, grouped by city.
    snap_fc_full = {ic: {"series": f.get("series", ""),
                         "event_date": f.get("event_date", ""),
                         "high_dist": f.get("high_dist"),
                         "predicted_high_f": f.get("predicted_high_f"),
                         "day_max_f": f.get("day_max_f")}
                    for ic, f in fc_map.items()}
    model_markets = dash.build_model_markets(
        {"forecasts": snap_fc_full, "prices": snap.get("prices", [])},
        floors=six_floor_by_series)

    obs_ages = [now_ts - m[-1][0] for m in merged.values()]
    return {
        "now": now.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "obs_age_sec": round(min(obs_ages)) if obs_ages else None,   # freshest obs
        "refresh_age_sec": refresh_age,                              # poll health
        "refresh_sec": REFRESH_SEC,
        "prices_age_sec": prices_age,                                # Kalshi quote age
        "n_stations": len(merged),
        "tz": {ic: asos_temp.ICAO_TO_LST_OFFSET.get(ic, 0) for ic in merged},  # LST offset, for grouping
        "tzoff_s": tzoff_s,                  # DST-aware UTC offset (s) per station, for fit-bar labels
        "gx0": gx0, "gx1": gx1, "now_ts": now_ts,   # shared chart x-range + now, for fit-bar alignment
        "fit_default_lo": fit_default_lo,            # default bar left edge (8am local) per station
        "errors": errors,
        "charts": charts, "metar": metar_table, "forecasts": forecasts,
        "contracts": contracts, "opportunities": opportunities,
        "model_markets": model_markets,
        "sixmax": sixmax_table, "six_age_sec": six_age,
        "n_contracts": len(contracts),
    }


@app.route("/api/data")
def api_data():
    # ?win=KDCA:<from_ep>-<to_ep>,...  per-station fit window in absolute unix epochs
    # (blank bound = open).  Epochs are positive so the single '-' separator is safe.
    def _ep(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return None
    windows = {}
    for part in request.args.get("win", "").split(","):
        if ":" not in part:
            continue
        ic, rng = part.split(":", 1)
        a, _, b = rng.partition("-")
        windows[ic] = (_ep(a), _ep(b))
    # ?peak=KSAT:960,...  per-station peak time as wall-clock minutes-after-midnight
    peaks = {}
    for part in request.args.get("peak", "").split(","):
        if ":" not in part:
            continue
        ic, mn = part.split(":", 1)
        try:
            peaks[ic] = max(0, min(1439, int(float(mn))))
        except (TypeError, ValueError):
            continue
    return jsonify(build_payload(windows=windows, peaks=peaks))


# ════════════════════════════════════════════════════════════════════════════
# Structured JSON APIs — the entire dashboard is reconstructable from these two.
#   GET /api/observations  — the measured data layer: every source, point,
#                            uncertainty, and the present weather.
#   GET /api/forecast      — the model layer.  The dashboard's human tweaks (the
#                            fit-window bar and the peak-time slider) are inputs here,
#                            so any what-if the sliders express is an API call.
# See API.md for full documentation.
# ════════════════════════════════════════════════════════════════════════════
MADIS_DESC = "MADIS HF-ASOS, rolling 5-minute average temperature"
METAR_DESC = "Official routine hourly METAR (whole-°F native; the 0.1°C is re-expressed)"
SIXMAX_DESC = "6-hour maximum from the METAR 1xxxx remark — settlement-grade (0.1°C)"
SIXMAX_HW_F = 0.09          # 0.1°C resolution -> ±0.05°C ≈ ±0.09°F


def _req_stations(arg):
    """?station=KDEN,KSAT  → list (default: all currently-collected stations, sorted)."""
    have = [ic for ic in STATIONS if STATE["raw"].get(ic)]
    if not arg:
        return sorted(have)
    want = [s.strip().upper() for s in arg.split(",") if s.strip()]
    return [s for s in want if s in have]


def _hhmm(s):
    """'16' / '16:00' / '16:30' → (h, m).  None for blank / 'now' / 'start' / bad."""
    s = (s or "").strip().lower()
    if not s or s in ("now", "start", "open", "all"):
        return None
    try:
        h, m = (s.split(":", 1) + ["0"])[:2] if ":" in s else (s, "0")
        return (int(h), int(m))
    except ValueError:
        return None


def _per_station_arg(raw, stations):
    """Resolve a value that is EITHER global ('16:00', applies to all requested
    stations) OR a per-station map ('KDEN=19:00,KSAT=15:30') → {icao: rawstr}."""
    raw = (raw or "").strip()
    if not raw:
        return {}
    if "=" in raw:
        out = {}
        for part in raw.split(","):
            if "=" in part:
                ic, v = part.split("=", 1)
                if ic.strip().upper() in stations:
                    out[ic.strip().upper()] = v.strip()
        return out
    return {ic: raw for ic in stations}


def _wall_epoch(local_now, hm):
    """(h, m) wall-clock today in the station's tz → unix epoch."""
    return local_now.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0).timestamp()


def _lst_context(ic, now):
    """Return (local_now, lst_date, lst_midnight_epoch, lst_offset_h)."""
    off = asos_temp.ICAO_TO_LST_OFFSET.get(ic, 0)
    local_now = now.astimezone(ZoneInfo(ICAO_TO_TZ.get(ic, "UTC")))
    d_lst = datetime.date.fromisoformat(asos_temp.lst_date(ic, now))
    lst_mid = (datetime.datetime.combine(d_lst, datetime.time(0, 0))
               - datetime.timedelta(hours=off)).replace(tzinfo=UTC).timestamp()
    return local_now, d_lst, lst_mid, off


@app.route("/api/observations")
def api_observations():
    """All measured data, per station, with sources + uncertainties + present weather."""
    now = datetime.datetime.now(UTC); now_ts = now.timestamp()
    stations = _req_stations(request.args.get("station"))
    with LOCK:
        _prune_stale()
        raw = {ic: dict(STATE["raw"].get(ic, {})) for ic in stations}
        metar = {ic: dict(STATE["metar"].get(ic, {})) for ic in stations}
        six = {ic: dict(STATE["sixmax"].get(ic, {})) for ic in stations}
        wx = {ic: STATE["wx"].get(ic) for ic in stations}
        last_madis, last_metar, last_six = STATE["last_madis"], STATE["last_metar"], STATE["last_sixmax"]
    firsts = [min(raw[ic]) for ic in stations if raw[ic]]
    lasts = [max(raw[ic]) for ic in stations if raw[ic]]
    gx0 = min(firsts) if firsts else None
    gx1 = (max(lasts) + dash.HORIZON_SEC) if lasts else None

    def series(items, hw):
        return [{"ts_utc": _iso(ep), "epoch": round(ep), "temp_f": round(v, 1)} for ep, v in items]

    out = {}
    for ic in stations:
        m5 = sorted(raw[ic].items()); mh = sorted(metar[ic].items()); sx = sorted(six[ic].items())
        local_now, d_lst, _, off = _lst_context(ic, now)
        dmax = max((v for _, v in m5), default=None)
        dmin = min((v for _, v in m5), default=None)
        w = wx.get(ic); wxblock = None
        if w is not None:
            code = w.get("wx") or ""
            t_f, td_f = w.get("temp"), w.get("dewp")
            spread = (t_f - td_f) if isinstance(t_f, (int, float)) and isinstance(td_f, (int, float)) else None
            wxblock = {
                "raw": w.get("wx"), "english": dash.decode_wx(code) or "dry/clear",
                "is_precip": dash.wx_has_precip(code),
                "precip_in_per_hr": w.get("precip_in"), "visibility_mi": w.get("visib"),
                "temp_f": t_f, "dewpoint_f": td_f, "dewpoint_depression_f": spread,
                "ts_utc": _iso(w["ts"]) if w.get("ts") else None,
                "age_sec": round(now_ts - w["ts"]) if w.get("ts") else None,
            }
        six_c = [c for _, c in sx]
        out[ic] = {
            "icao": ic, "city": dash.CITY.get(ic, ic),
            "timezone": {"lst_offset_h": off, "utc_offset_s": local_now.utcoffset().total_seconds(),
                         "label": ICAO_TO_TZLABEL.get(ic, "Z"), "local_time": local_now.strftime("%H:%M"),
                         "event_date_lst": d_lst.isoformat()},
            "current": ({"temp_f": round(m5[-1][1], 1), "ts_utc": _iso(m5[-1][0]),
                         "age_sec": round(now_ts - m5[-1][0])} if m5 else None),
            "day_max_f": round(dmax, 1) if dmax is not None else None,
            "day_min_f": round(dmin, 1) if dmin is not None else None,
            "sources": {
                "madis_5min": {"description": MADIS_DESC, "uncertainty_half_width_f": MADIS_HW_F,
                               "n": len(m5), "points": series(m5, MADIS_HW_F)},
                "metar_hourly": {"description": METAR_DESC, "uncertainty_half_width_f": METAR_HW_F,
                                 "n": len(mh), "points": series(mh, METAR_HW_F)},
                "sixmax": {"description": SIXMAX_DESC, "uncertainty_half_width_f": SIXMAX_HW_F,
                           "day_six_max_f": fetch_metar.c2f(max(six_c)) if six_c else None,
                           "n": len(sx),
                           "points": [{"ts_utc": _iso(ep), "epoch": round(ep),
                                       "six_c": round(c, 1), "six_f": fetch_metar.c2f(c)} for ep, c in sx]},
            },
            "present_weather": wxblock,
        }
    return jsonify({
        "now": now.strftime("%Y-%m-%d %H:%M:%S UTC"), "now_ts": now_ts,
        "axis": {"gx0": gx0, "gx1": gx1, "now_ts": now_ts,
                 "note": "gx0..gx1 is the shared chart x-range (earliest obs .. last obs + 5h horizon)"},
        "freshness": {"madis_age_sec": round(now_ts - last_madis) if last_madis else None,
                      "metar_age_sec": round(now_ts - last_metar) if last_metar else None,
                      "sixmax_age_sec": round(now_ts - last_six) if last_six else None},
        "n_stations": len(out), "stations": out,
    })


@app.route("/api/forecast")
def api_forecast():
    """Model predictions + uncertainty per station.  Inputs (all optional) mirror the
    dashboard's human controls:
      station   = KDEN,KSAT            (default: all)
      peak      = 16:00  | KDEN=19:00,KSAT=15:30   (peak time, wall-clock local)
      fit_from  = 08:00 | start | KDEN=06:00       (fit-window start; default 08:00 local)
      fit_to    = now | 17:00 | KDEN=18:00         (fit-window end;   default now)
      n_sims    = 2500                 (Monte-Carlo paths for the high distribution)
    """
    now = datetime.datetime.now(UTC); now_ts = now.timestamp()
    stations = _req_stations(request.args.get("station"))
    peak_arg = _per_station_arg(request.args.get("peak"), stations)
    from_arg = _per_station_arg(request.args.get("fit_from"), stations)
    to_arg = _per_station_arg(request.args.get("fit_to"), stations)
    try:
        n_sims = max(200, min(5000, int(request.args.get("n_sims", "2500"))))
    except (TypeError, ValueError):
        n_sims = 2500
    with LOCK:
        _prune_stale()
        raw = {ic: dict(STATE["raw"].get(ic, {})) for ic in stations}
        metar = {ic: dict(STATE["metar"].get(ic, {})) for ic in stations}
        wx = {ic: STATE["wx"].get(ic) for ic in stations}
        six_all = {ic: dict(STATE["sixmax"].get(ic, {})) for ic in STATIONS}
        live_prices = list(STATE["prices"])
    snap = load_snapshot()
    if live_prices:
        snap = {**snap, "prices": live_prices}
    six_floor_by_series = {}
    for ic, items in six_all.items():
        ser = dash.ICAO_TO_SERIES.get(ic)
        if ser and items:
            six_floor_by_series[ser] = fetch_metar.c2f(max(items.values()))

    fc_full, result = {}, {}
    for ic in stations:
        obs = sorted(raw[ic].items())
        local_now, d_lst, lst_mid, off = _lst_context(ic, now)
        ser = dash.ICAO_TO_SERIES.get(ic, "")
        dmax = max((v for _, v in obs), default=None)
        day_end = lst_mid + 86400.0
        peak_end = local_now.replace(hour=PEAK_SEARCH_END_HOUR, minute=0, second=0, microsecond=0).timestamp()
        # fit points (MADIS 5-min + hourly METAR, each with its measurement half-width)
        fit_pts = [(ep, v) for ep, v in obs]
        fit_hw = [MADIS_HW_F] * len(fit_pts)
        for ep, v in sorted(metar[ic].items()):
            fit_pts.append((ep, v)); fit_hw.append(METAR_HW_F)
        # fit window — defaults match the dashboard (start 08:00 local, end = now)
        if ic in from_arg:
            fhm = _hhmm(from_arg[ic]); lo = _wall_epoch(local_now, fhm) if fhm else None
        else:
            lo = local_now.replace(hour=DEFAULT_FIT_START_HOUR, minute=0, second=0, microsecond=0).timestamp()
        thm = _hhmm(to_arg[ic]) if ic in to_arg else None
        hi = _wall_epoch(local_now, thm) if thm else None
        lo_e = lo if lo is not None else float("-inf")
        hi_e = hi if hi is not None else float("inf")
        kept = [(p, h) for p, h in zip(fit_pts, fit_hw) if lo_e <= p[0] <= hi_e]
        fit_pts = [p for p, _ in kept]; fit_hw = [h for _, h in kept]
        # peak time (default 15:00 LST = forecast.PEAK_SEC)
        phm = _hhmm(peak_arg.get(ic)) if ic in peak_arg else None
        peak_sec = (_wall_epoch(local_now, phm) - lst_mid) if phm else forecast.PEAK_SEC
        # weather-aware levers (only a FRESH reading)
        w = wx.get(ic); wx_state = None
        if w and now_ts - w.get("ts", 0) <= WX_MAX_AGE_S:
            t_f, td_f = w.get("temp"), w.get("dewp")
            spread = (t_f - td_f) if isinstance(t_f, (int, float)) and isinstance(td_f, (int, float)) else None
            wx_state = fetch_metar.classify_wx(w.get("wx"), w.get("precip_in"), w.get("visib"), spread=spread)
        awake = local_now.hour >= FORECAST_START_HOUR
        inputs = {
            "peak_local": (f"{phm[0]:02d}:{phm[1]:02d}" if phm else "15:00 LST (default)"),
            "fit_from_local": (datetime.datetime.fromtimestamp(lo, ZoneInfo(ICAO_TO_TZ.get(ic, "UTC"))).strftime("%H:%M")
                               if lo else "start"),
            "fit_to_local": (datetime.datetime.fromtimestamp(hi, ZoneInfo(ICAO_TO_TZ.get(ic, "UTC"))).strftime("%H:%M")
                             if hi else "now"),
            "fit_from_ts": round(lo) if lo else None, "fit_to_ts": round(hi) if hi else None,
            "peak_lst_sec": round(peak_sec), "n_obs_in_window": len(fit_pts),
            "wx_lever_active": wx_state is not None,
        }
        base = {"icao": ic, "city": dash.CITY.get(ic, ic), "series": ser,
                "kalshi_url": dash.kalshi_url(ser), "event_date": d_lst.isoformat(),
                "timezone": {"lst_offset_h": off, "utc_offset_s": local_now.utcoffset().total_seconds(),
                             "local_time": local_now.strftime("%H:%M")},
                "obs_max_f": round(dmax, 1) if dmax is not None else None,
                "inputs": inputs}
        if not awake:
            result[ic] = {**base, "status": "no_forecast",
                          "reason": f"before {FORECAST_START_HOUR}am local (overnight fit is unstable)"}
            continue
        if len(fit_pts) < 6:
            result[ic] = {**base, "status": "no_forecast",
                          "reason": f"fewer than 6 observations in the fit window ({len(fit_pts)})"}
            continue
        r = forecast.fit_and_predict(fit_pts, day_end_epoch=day_end, halfwidths=fit_hw,
                                     peak_end_epoch=peak_end, wx_state=wx_state,
                                     peak_sec=peak_sec, n_sims=n_sims)
        if r is None:
            result[ic] = {**base, "status": "no_forecast", "reason": "fit failed (singular/insufficient)"}
            continue
        hd = r.get("high_dist") or {}
        hd_i = {int(k): v for k, v in hd.items()}
        stats = None
        if hd_i:
            mean = sum(k * v for k, v in hd_i.items())
            var = sum(v * (k - mean) ** 2 for k, v in hd_i.items())
            cum = 0.0; p10 = p90 = min(hd_i)
            for k in sorted(hd_i):
                cum += hd_i[k]
                if cum <= 0.10: p10 = k
                if cum <= 0.90: p90 = k
            stats = {"mean_f": round(mean, 2), "std_f": round(var ** 0.5, 2), "p10_f": p10, "p90_f": p90}
        pk = datetime.datetime.fromtimestamp(r["peak_time_epoch"], UTC)
        result[ic] = {
            **base, "status": "ok",
            "prediction": {
                "predicted_high_f": r["predicted_high"], "high_ci95_f": r["high_ci95"],
                "peak_time": {"ts_utc": pk.isoformat(),
                              "local": pk.astimezone(ZoneInfo(ICAO_TO_TZ.get(ic, "UTC"))).strftime("%H:%M"),
                              "reached": bool(r["peak_reached"])},
                "model": r["model"], "sigma_f": r["sigma"], "rho1": r["rho1"],
                "wx_adjustment": r.get("wx_adj"),
            },
            "curve": [{"ts_utc": _iso(t), "temp_f": v} for t, v in r["line"]],
            "band_95": [{"ts_utc": _iso(t), "lo_f": lo_, "hi_f": hi_} for t, lo_, hi_ in r["band"]],
            "high_distribution": {str(k): v for k, v in sorted(hd_i.items())},
            "high_distribution_stats": stats,
        }
        fc_full[ic] = {"series": ser, "event_date": d_lst.isoformat(), "high_dist": hd,
                       "predicted_high_f": r["predicted_high"], "day_max_f": round(dmax, 1) if dmax is not None else None}

    # attach the model-vs-market bins (model prob vs live Kalshi prob + edge), per station
    mm = dash.build_model_markets({"forecasts": fc_full, "prices": snap.get("prices", [])},
                                  floors=six_floor_by_series)
    mm_by_ic = {g["icao"]: g for g in mm}
    for ic, res in result.items():
        g = mm_by_ic.get(ic)
        if not g:
            res["market"] = None
            continue
        res["market"] = {
            "series": g["series"], "kalshi_url": g["kalshi_url"],
            "six_floor_f": g.get("six_floor_f"),
            "bins": [{"label": r_["subtitle"], "floor": r_["floor"], "cap": r_["cap"],
                      "model_p": r_["model_p"], "kalshi_p": r_["kalshi_p"], "edge": r_["misprice"],
                      "impossible": r_["impossible"], "kalshi_yes_bid_c": r_["yes_bid"],
                      "kalshi_yes_ask_c": r_["yes_ask"], "ticker": r_["ticker"], "volume": r_["volume"]}
                     for r_ in g["rows"]],
        }
    return jsonify({
        "now": now.strftime("%Y-%m-%d %H:%M:%S UTC"), "now_ts": now_ts, "n_sims": n_sims,
        "inputs_help": "peak / fit_from / fit_to are wall-clock LOCAL HH:MM; pass one value for "
                       "all stations or a per-station map like KDEN=19:00,KSAT=15:30.",
        "n_stations": len(result), "stations": result,
    })


HTML = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Weather Live (5-min)</title>
<style>
  body{font-family:monospace;background:#0d1117;color:#c9d1d9;margin:0;padding:16px}
  h1{color:#3fb950;margin:0;font-size:1.3em} h2{color:#58a6ff;margin:22px 0 6px;font-size:1.05em}
  .header{display:flex;justify-content:space-between;align-items:center}
  .dim{color:#8b949e}.yes{color:#3fb950}.no{color:#f85149}.warn{color:#d29922}
  .legend{color:#8b949e;font-size:0.8em;margin:8px 0}.legend b{font-weight:bold}
  .chart-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(440px,1fr));gap:12px}
  .chart-grid svg{width:100%;height:auto}
  table{border-collapse:collapse;width:100%;font-size:0.82em;margin-top:6px}
  th{background:#161b22;color:#58a6ff;padding:5px 9px;text-align:right;border-bottom:1px solid #30363d;white-space:nowrap}
  th.txt,td.txt{text-align:left} td{padding:4px 9px;border-bottom:1px solid #21262d;text-align:right;white-space:nowrap}
  tr:hover td{background:#161b22}
  .fresh{color:#3fb950;font-weight:bold}.stale{color:#f85149;font-weight:bold}
  #ftable td a{color:#fff;text-decoration:none}
  .mm-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(270px,1fr));gap:10px}
  .mm-card{border:1px solid #21262d;border-radius:6px;padding:6px 9px;background:#0b0f14}
  .mm-h{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:2px}
  .mm-h a{color:#fff;text-decoration:none}.mm-h a:hover{text-decoration:underline}
  table.mm-t{margin-top:2px;font-size:0.82em}
  table.mm-t th{padding:2px 6px}table.mm-t td{padding:2px 6px}
  table.mm-t tr.mm-buy td{background:#10301c;color:#3fb950;font-weight:bold}
  table.mm-t tr.mm-sell td{background:#3a1418;color:#f85149;font-weight:bold}
  #surfaced tr.mm-buy td{background:#10301c;color:#3fb950;font-weight:bold}
  #surfaced tr.mm-sell td{background:#3a1418;color:#f85149;font-weight:bold}
  #surfaced td a{color:inherit;text-decoration:underline;cursor:pointer}
  .loc-flash{outline:2px solid #58a6ff;outline-offset:3px;border-radius:4px}
  /* locations grouped by time zone; two per row, each = chart + bins table */
  .tz-head{color:#8b949e;font-size:0.85em;font-weight:bold;margin:18px 0 4px;
           border-bottom:1px solid #21262d;padding-bottom:2px}
  .loc-grid{display:flex;flex-wrap:wrap;gap:16px}
  .loc-cell{display:flex;gap:10px;flex:1 1 620px;align-items:flex-start;
            border-bottom:1px solid #161b22;padding-bottom:10px;margin-bottom:8px}
  .loc-chart{flex:0 0 440px}.loc-chart svg{width:100%;height:auto}
  .loc-mm{flex:1 1 auto;min-width:170px}
  /* per-station fit-window range bar (dual thumb over local hours 0-24) */
  .fitbar{position:relative;height:26px;width:342px;margin:1px 0 0 38px}
  .fitbar .fb-track{position:absolute;left:0;right:0;top:8px;height:4px;background:#21262d;border-radius:2px}
  .fitbar .fb-fill{position:absolute;top:8px;height:4px;background:#1f6feb;border-radius:2px}
  .fitbar .fb-now{position:absolute;top:4px;height:12px;width:1px;background:#8b949e;opacity:0.8}
  /* width/left compensate for the browser thumb inset so thumb centres span [0,100%] */
  .fitbar input[type=range]{position:absolute;left:-5px;top:2px;width:calc(100% + 10px);
    height:16px;margin:0;-webkit-appearance:none;appearance:none;background:transparent;pointer-events:none}
  .fitbar input[type=range]::-webkit-slider-thumb{-webkit-appearance:none;pointer-events:auto;
    width:10px;height:16px;border-radius:2px;background:#58a6ff;border:1px solid #0d1117;cursor:ew-resize}
  .fitbar input[type=range]::-moz-range-thumb{pointer-events:auto;width:10px;height:16px;
    border:1px solid #0d1117;border-radius:2px;background:#58a6ff;cursor:ew-resize}
  .fitbar .fb-lab{position:absolute;top:13px;left:0;width:100%;text-align:center;
    font-size:8px;color:#8b949e;font-family:monospace}
  /* per-station peak-time slider (1pm-5pm local), under the bins table */
  .peakbar{display:flex;align-items:center;gap:6px;margin:8px 0 0;
    font-size:9px;color:#8b949e;font-family:monospace}
  .peakbar input[type=range]{flex:0 0 150px;height:14px;accent-color:#bc8cff}
  .peakbar .pk-lab{color:#bc8cff;font-weight:bold}
  table.mm-t td.txt{white-space:normal}
  table.mm-t td.txt a{color:#fff;text-decoration:none}
  /* bins ruled out by the 6-hour-max floor: struck through + greyed, never flagged */
  table.mm-t tr.mm-imp td,#surfaced tr.mm-imp td{color:#484f58;text-decoration:line-through;
    background:#0b0f14;font-weight:normal}
  /* 6-hour-max strip: one compact chip per station */
  #sixmax{display:flex;flex-wrap:wrap;gap:6px 10px;margin:6px 0}
  .six-chip{border:1px solid #21262d;border-radius:4px;padding:2px 8px;background:#0b0f14;font-size:0.82em}
  .six-chip b{color:#f0883e}.six-chip .c{color:#8b949e}
  .six-chip.stale{opacity:0.5}
</style></head><body>
<div class="header">
  <h1>Weather Live <span class="dim" style="font-size:0.6em">MADIS HF-ASOS 5-min</span></h1>
  <span class="dim" id="status">loading…</span>
</div>
<p class="legend">Drag the <b>fit window</b> bar under each chart (local time) to set which
  observations that station's forecast fit, daily-high simulation &amp; predicted high
  use — independently per station.  The plotted line, running max &amp; signals are
  unaffected.  Trim the flat overnight data that can make the fit read
  &ldquo;already peaked.&rdquo;</p>

<h2>6-hour max <span class="dim" id="six-meta"></span></h2>
<p class="legend">Settlement-grade continuous maxima from the METAR <b>1xxxx</b> remark (0.1°C,
  reported at 00/06/12/18Z). Today's highest is a <b>hard floor</b> on the daily high —
  bins capped below it are impossible and are <span style="text-decoration:line-through;color:#484f58">struck out</span>
  in the model-vs-market tables below.</p>
<div id="sixmax"></div>

<h2>Predicted daily high <span class="dim" id="fcast-meta"></span></h2>
<p class="legend">MADIS HF-ASOS 5-minute series; forecast re-fit to it.
  <b>± is the 95% interval</b>; <span class="yes">✓ peaked</span> = predicted peak time passed.
  &nbsp; Tick a row to show its live chart below.
  &nbsp; <a href="#" id="selnone">deselect all</a> / <a href="#" id="selall2">select all</a></p>
<table id="ftable"><thead><tr>
  <th><input type="checkbox" id="selall" title="select / deselect all" checked></th>
  <th class="txt">City</th><th>Series</th><th>5min max °F <span class="dim">(settles)</span></th><th>Pred high °F</th>
  <th>± 95%</th><th>Peak (Z)</th><th>Status</th><th>n</th><th class="txt">Model</th>
</tr></thead><tbody></tbody></table>

<h2>Surfaced opportunities <span class="dim" id="surf-meta"></span></h2>
<p class="legend">A daily-high bin is surfaced when <b>(model &gt; 75% and edge &gt; +20 pts)</b> or
  <b>(model &lt; 25% and edge &lt; −20 pts)</b> — but never a bin priced ≥ 90% or ≤ 3% on Kalshi.
  Edge = model − market (pts). <span class="yes">green = buy YES</span>,
  <span class="no">red = buy NO</span>.</p>
<table id="surfaced"><thead><tr>
  <th class="txt">Location</th><th class="txt">Bin</th><th>Kalshi</th><th>Model</th><th>Edge</th>
</tr></thead><tbody></tbody></table>

<h2>By location — chart &amp; model vs market <span class="dim" id="mm-meta"></span></h2>
<p class="legend">Each row is one location: the 5-minute temperature chart (left) and its Kalshi
  daily-high bins (right) — <b>market-implied</b> vs our <b>model</b> probability, <b>edge</b> =
  model − market (pts), highlighted when |edge| ≥ 8 pts
  (<span class="yes">green = buy YES</span>, <span class="no">red = buy NO</span>).
  <br><b style="color:#58a6ff">━ 5-min temp</b> &nbsp; <b style="color:#58a6ff">○ hourly METAR</b> &nbsp;
  <b style="color:#d29922">┄ HIGH edge</b> &nbsp; <b style="color:#a371f7">┄ LOW edge</b> &nbsp;
  <b style="color:#3fb950">┄ reached</b> &nbsp; <b style="color:#f0883e">━ MADIS-max</b> &nbsp;
  <b style="color:#58a6ff">┄ forecast</b>+<b style="color:#58a6ff">band</b> &nbsp;
  <b style="color:#bc8cff">○ pred high</b></p>
<div id="loc-rows"></div>

<h2>Potential opportunities <span class="dim" id="opp-meta"></span></h2>
<table id="otable"><thead><tr>
  <th class="txt">City</th><th class="txt">Bin</th><th>Floor °F</th><th>Band top °F</th><th>Gap °F</th>
  <th>YES bid</th><th>YES ask</th><th>NO bid</th><th>NO ask</th><th>Last</th><th>Vol</th>
</tr></thead><tbody></tbody></table>

<h2>Latest obs (5-min) <span class="dim" id="metar-meta"></span></h2>
<table id="mtable"><thead><tr>
  <th class="txt">City</th><th>Station</th><th>Temp °F</th><th>MADIS max</th><th>Day min</th>
  <th>Obs (Z)</th><th>Age</th><th>n</th>
</tr></thead><tbody></tbody></table>

<script>
let DATA={};
const $=id=>document.getElementById(id);
// Chart-selection controls (master checkbox + text links).
$('selall').onchange=e=>{ setAllSel(e.target.checked); renderForecasts(); renderLocations(); };
$('selnone').onclick=e=>{ e.preventDefault(); setAllSel(false); renderForecasts(); renderLocations(); };
$('selall2').onclick=e=>{ e.preventDefault(); setAllSel(true); renderForecasts(); renderLocations(); };
function fmtAge(s){ if(s==null) return '?'; return s<90?s+'s':Math.round(s/60)+'m'; }
function renderStatus(){
  const o=DATA.obs_age_sec;            // time since newest MADIS observation
  const oCls=o==null?'dim':(o>900?'stale':(o<600?'fresh':'warn'));
  const poll=DATA.refresh_age_sec;
  let e=DATA.errors&&DATA.errors.length?` <span class="no">[${DATA.errors.join('; ')}]</span>`:'';
  const pa=DATA.prices_age_sec;
  const paCls=pa==null?'no':(pa>120?'warn':'dim');
  $('status').innerHTML=`newest obs <span class="${oCls}">${o==null?'?':fmtAge(o)} ago</span> `
    +`<span class="dim">(MADIS 5-min · poll ${poll==null?'?':poll}s/${DATA.refresh_sec}s)</span> &nbsp;|&nbsp; `
    +`Kalshi quotes <span class="${paCls}">${pa==null?'—':fmtAge(pa)+' ago'}</span> &nbsp;|&nbsp; `
    +`${DATA.n_stations} stns &nbsp;|&nbsp; ${DATA.now}${e}`;
}
// Chart selection: persist the DESELECTED set, so stations default to selected
// (including any that appear later).
let deselected=new Set(JSON.parse(localStorage.getItem('deselectedIcaos')||'[]'));
function isSel(icao){ return !deselected.has(icao); }
function persistSel(){ localStorage.setItem('deselectedIcaos',JSON.stringify([...deselected])); }
function setSel(icao,on){ on?deselected.delete(icao):deselected.add(icao); persistSel(); }
function setAllSel(on){
  deselected.clear();
  if(!on) (DATA.forecasts||[]).forEach(f=>deselected.add(f.icao));
  persistSel();
}
function syncSelAll(){
  const rows=DATA.forecasts||[];
  const nSel=rows.filter(f=>isSel(f.icao)).length;
  const box=$('selall');
  box.checked=nSel>0;
  box.indeterminate=nSel>0&&nSel<rows.length;
}
function renderSixmax(){
  const rows=(DATA.sixmax||[]).slice().sort((a,b)=>(a.city||'').localeCompare(b.city||''));
  if(!rows.length){
    $('sixmax').innerHTML='<span class="dim">No 6-hour-max groups yet today (next at the synoptic hour).</span>';
    $('six-meta').textContent=''; return; }
  $('sixmax').innerHTML=rows.map(s=>{
    const st=s.age_sec!=null&&s.age_sec>25200?' stale':'';   // >7h: no fresh synoptic ob
    return `<span class="six-chip${st}" title="${s.icao} · obs ${s.obs_z}Z · floor on daily high">`
      +`${s.city} <b>${s.six_f}°</b> <span class="c">(${s.six_c}C ${s.obs_z}Z)</span></span>`;
  }).join('');
  const age=DATA.six_age_sec;
  $('six-meta').textContent=`— ${rows.length} stations · refreshed ${age==null?'?':fmtAge(age)+' ago'}`;
}
// MADIS max as a quantization-aware cell: midpoint + the settled whole-°F range
// its ±0.9°F band spans (round-half-up of the edges).  e.g. 96.8 -> "96.8 (96–98)"
function maxBand(v){
  if(v==null) return '';
  const lo=Math.floor((v-0.9)+0.5), hi=Math.floor((v+0.9)+0.5);
  const rng=lo===hi?`${lo}`:`${lo}–${hi}`;
  return `${v}<span class="dim"> (${rng})</span>`;
}
function renderForecasts(){
  const rows=(DATA.forecasts||[]).slice().sort((a,b)=>(a.city||'').localeCompare(b.city||''));
  $('ftable').querySelector('tbody').innerHTML=rows.map(f=>{
    const ph=f.predicted_high_f==null?'':f.predicted_high_f.toFixed(1);
    const ci=f.high_ci95_f==null?'':'±'+f.high_ci95_f.toFixed(1);
    const st=f.peak_reached?'<span class="yes">✓ peaked</span>':'<span class="warn">→ rising</span>';
    const name=f.kalshi_url?`<a href="${f.kalshi_url}" target="_blank">${f.city||f.icao}</a>`:(f.city||f.icao);
    const ck=isSel(f.icao)?'checked':'';
    return `<tr><td><input type="checkbox" class="selbox" data-icao="${f.icao}" ${ck}></td>`
      +`<td class="txt"><b>${name}</b></td><td class="dim">${f.series||''}</td>`
      +`<td>${maxBand(f.day_max_f)}</td>`
      +`<td style="color:#f0883e"><b>${ph}</b></td><td class="dim">${ci}</td>`
      +`<td>${f.peak_z||''}${f.peak_z?'Z':''}</td><td>${st}</td>`
      +`<td class="dim">${f.n_obs??''}</td><td class="txt dim">${f.model||''}</td></tr>`;
  }).join('');
  $('ftable').querySelectorAll('.selbox').forEach(b=>b.onchange=()=>{
    setSel(b.dataset.icao,b.checked); syncSelAll(); renderLocations();
  });
  syncSelAll();
  $('fcast-meta').textContent=`— ${rows.length} stations`;
}
const MM_THRESH=0.08;
const TZNAME={'-5':'Eastern','-6':'Central','-7':'Mountain','-8':'Pacific'};
// compact bin label from strikes: both -> "80-81", cap-only -> "≤73", floor-only -> "≥82"
function binLabel(r){
  if(r.floor!=null&&r.cap!=null) return `${r.floor}-${r.cap}`;
  if(r.cap!=null) return `≤${r.cap-1}`;
  if(r.floor!=null) return `≥${r.floor+1}`;
  return r.subtitle||'';
}
// Surfaced opportunities: strong model conviction AND a big edge, ignoring bins the
// market already prices at the extremes.  Scans every location's bins (not filtered
// by the chart selection).
function renderSurfaced(){
  const out=[];
  (DATA.model_markets||[]).forEach(g=>{(g.rows||[]).forEach(r=>{
    if(r.impossible) return;                                     // 6h-max rules it out
    const kp=r.kalshi_p, mp=r.model_p, mis=r.misprice;
    if(kp==null||mp==null||mis==null) return;
    if(kp>=0.90||kp<=0.03) return;                               // skip extreme-priced bins
    if(!((mp>0.75&&mis>0.20)||(mp<0.25&&mis<-0.20))) return;     // surfacing rule
    out.push({city:g.city,icao:g.icao,bin:binLabel(r),kp,mp,mis});
  });});
  out.sort((a,b)=>Math.abs(b.mis)-Math.abs(a.mis));
  const pct=v=>(100*v).toFixed(0)+'%';
  const tb=$('surfaced').querySelector('tbody');
  if(!out.length){
    tb.innerHTML='<tr><td colspan="5" class="dim">No surfaced opportunities right now.</td></tr>';
    $('surf-meta').textContent='— 0'; return; }
  tb.innerHTML=out.map(o=>{
    const e=100*o.mis, edge=(e>0?'+':'')+e.toFixed(0), cls=o.mis>0?'mm-buy':'mm-sell';
    const name=`<a href="#loc-${o.icao}" onclick="gotoLoc('${o.icao}');return false;">${o.city}</a>`;
    return `<tr class="${cls}"><td class="txt"><b>${name}</b></td><td class="txt">${o.bin}</td>`
      +`<td>${pct(o.kp)}</td><td>${pct(o.mp)}</td><td>${edge}</td></tr>`;
  }).join('');
  $('surf-meta').textContent=`— ${out.length}`;
}
// Locations grouped by time zone (Eastern at top → Pacific at bottom), two per row;
// each cell = temperature chart (left) + its model-vs-market bins (right).
function locCell(c,mmByIcao,cityByIcao,sixByIcao,onFlag){
  const g=mmByIcao[c.icao];
  const pct=v=>v==null?'—':(100*v).toFixed(0)+'%';
  let right;
  if(g&&g.rows&&g.rows.length){
    const rows=g.rows.map(r=>{
      if(r.impossible){                                  // ruled out by the 6h-max floor
        return `<tr class="mm-imp"><td class="txt">${r.subtitle||''}</td>`
          +`<td>${pct(r.kalshi_p)}</td><td>0%</td><td>—</td></tr>`;
      }
      let edge='—',cls='';
      if(r.misprice!=null){ const e=100*r.misprice; edge=(e>0?'+':'')+e.toFixed(0);
        if(Math.abs(r.misprice)>=MM_THRESH){ cls=r.misprice>0?'mm-buy':'mm-sell'; onFlag(); } }
      return `<tr class="${cls}"><td class="txt">${r.subtitle||''}</td>`
        +`<td>${pct(r.kalshi_p)}</td><td>${pct(r.model_p)}</td><td>${edge}</td></tr>`;
    }).join('');
    const name=g.kalshi_url?`<a href="${g.kalshi_url}" target="_blank" rel="noopener">${g.city}</a>`:g.city;
    const om=g.obs_max==null?'':`MADIS-max ${g.obs_max}°`;
    const ph=g.pred_hi==null?'':` · pred ${g.pred_hi.toFixed(0)}°`;
    const sm=sixByIcao[c.icao];
    const sx=sm==null?'':` · 6hr-max ${sm}°`;
    right=`<div class="mm-h"><b>${name}</b><span class="dim">${om}${ph}${sx}</span></div>`
      +`<table class="mm-t"><thead><tr><th class="txt">Bin</th><th>Kalshi</th>`
      +`<th>Model</th><th>Edge</th></tr></thead><tbody>${rows}</tbody></table>`;
  } else {
    right=`<div class="mm-h"><b>${cityByIcao[c.icao]||c.icao}</b></div>`
      +`<p class="dim">No daily-high bins yet (needs ≥6 obs &amp; open contracts).</p>`;
  }
  return `<div class="loc-cell" id="loc-${c.icao}"><div class="loc-chart">${c.svg}`
    +fitBarHTML(c.icao)+`</div>`
    +`<div class="loc-mm">${right}${peakBarHTML(c.icao)}</div></div>`;
}
// click a surfaced-opportunity location -> select (if hidden) and scroll to its cell
function gotoLoc(icao){
  if(!isSel(icao)){ setSel(icao,true); syncSelAll(); renderForecasts(); renderLocations(); }
  const el=document.getElementById('loc-'+icao);
  if(el){ el.scrollIntoView({behavior:'smooth',block:'center'});
    el.classList.add('loc-flash'); setTimeout(()=>el.classList.remove('loc-flash'),1500); }
}
function renderLocations(){
  const charts=(DATA.charts||[]).filter(c=>isSel(c.icao));
  const mmByIcao={}; (DATA.model_markets||[]).forEach(g=>{mmByIcao[g.icao]=g;});
  const cityByIcao={}; (DATA.metar||[]).forEach(m=>{cityByIcao[m.icao]=m.city||m.icao;});
  const sixByIcao={}; (DATA.sixmax||[]).forEach(s=>{sixByIcao[s.icao]=s.six_f;});
  const tz=DATA.tz||{};
  if(!charts.length){
    $('loc-rows').innerHTML='<p class="dim">No stations selected — tick rows above.</p>';
    $('mm-meta').textContent=''; return; }
  // group by LST offset, order east (-5) -> west (-8)
  const groups={};
  charts.forEach(c=>{ const o=(tz[c.icao]==null?99:tz[c.icao]); (groups[o]=groups[o]||[]).push(c); });
  const offs=Object.keys(groups).map(Number).sort((a,b)=>b-a);
  let flagged=0; const onFlag=()=>{flagged++;};
  let html='';
  offs.forEach(o=>{
    const cells=groups[o].sort((a,b)=>(cityByIcao[a.icao]||a.icao).localeCompare(cityByIcao[b.icao]||b.icao));
    const label=TZNAME[String(o)]||(o===99?'Other':('UTC'+(o>=0?'+':'')+o));
    const utc=o===99?'':` <span class="dim">(UTC${o>=0?'+':''}${o} · ${cells.length})</span>`;
    html+=`<div class="tz-head">${label}${utc}</div><div class="loc-grid">`
      +cells.map(c=>locCell(c,mmByIcao,cityByIcao,sixByIcao,onFlag)).join('')+'</div>';
  });
  $('loc-rows').innerHTML=html;
  $('mm-meta').textContent=`— ${charts.length} locations, ${flagged} bins flagged`;
}
function renderOpps(){
  const rows=(DATA.opportunities||[]).slice().sort((a,b)=>(a.yes_ask??999)-(b.yes_ask??999));
  const fmt=v=>v==null?'':(Number.isInteger(v)?v:v.toFixed(1)),c=v=>v==null?'—':v;
  $('otable').querySelector('tbody').innerHTML=rows.length?rows.map(o=>{
    const name=o.kalshi_url?`<a href="${o.kalshi_url}" target="_blank">${o.city}</a>`:o.city;
    return `<tr><td class="txt"><b>${name}</b></td><td class="txt dim">${o.subtitle||''}</td>`
      +`<td>${fmt(o.floor_strike)}</td><td class="dim">${fmt(o.band_top_f)}</td>`
      +`<td class="yes">+${fmt(o.gap_f)}</td><td>${c(o.yes_bid)}</td>`
      +`<td style="color:#f0883e"><b>${c(o.yes_ask)}</b></td><td>${c(o.no_bid)}</td><td>${c(o.no_ask)}</td>`
      +`<td class="dim">${c(o.last)}</td><td class="dim">${o.volume==null?'':o.volume}</td></tr>`;
  }).join(''):'<tr><td colspan="11" class="dim">No opportunities.</td></tr>';
  $('opp-meta').textContent=`— ${rows.length} contracts`;
}
function renderMetar(){
  $('mtable').querySelector('tbody').innerHTML=(DATA.metar||[]).map(m=>
    `<tr><td class="txt"><b>${m.city||m.icao}</b></td><td class="txt dim">${m.icao}</td>`
    +`<td>${m.temp_f??''}</td><td class="warn">${m.day_max_f??''}</td><td style="color:#58a6ff">${m.day_min_f??''}</td>`
    +`<td class="dim">${m.obs}Z</td>`
    +`<td class="${m.obs_age_sec!=null&&m.obs_age_sec>900?'stale':'dim'}">${m.obs_age_sec==null?'':fmtAge(m.obs_age_sec)}</td>`
    +`<td class="dim">${m.n_obs??''}</td></tr>`).join('');
  $('metar-meta').textContent=`— ${(DATA.metar||[]).length} stations`;
}
// ── per-station fit-window bars, aligned to the chart's [gx0,gx1] x-range ──
// Window stored as absolute epochs: lo (null=open/start), hi (null=now/live).  Thumbs
// map linearly over [gx0,gx1] exactly like the chart's x-axis, so they line up pixel
// for pixel.  Thumbs are capped at "now" (no future data), and the default right thumb
// sits on the now line.
const winState={};
function winOf(ic){ return winState[ic]||(winState[ic]={lo:null,hi:null}); }
function gxr(){ const a=DATA.gx0,b=DATA.gx1; return (a!=null&&b!=null&&b>a)?[a,b]:null; }
function frac(ep){ const r=gxr(); return r?Math.max(0,Math.min(1,(ep-r[0])/(r[1]-r[0]))):0; }
function epAt(f){ const r=gxr(); return r?r[0]+f*(r[1]-r[0]):0; }
function hhmm(ep,ic){
  const off=(DATA.tzoff_s&&DATA.tzoff_s[ic])||0, d=new Date((ep+off)*1000);
  let h=d.getUTCHours(),m=d.getUTCMinutes(),ap=h<12?'am':'pm',h12=(h%12)||12;
  return h12+(m?':'+String(m).padStart(2,'0'):'')+ap;
}
function defLo(ic){ const m=DATA.fit_default_lo; return (m&&m[ic]!=null)?m[ic]:DATA.gx0; }
function fitBarHTML(ic){
  const r=gxr(); if(!r) return '';
  const w=winOf(ic), now=DATA.now_ts, nowF=frac(now);
  const loEp=w.lo!=null?w.lo:defLo(ic);        // default left edge = 8am local (stable zone)
  const loF=frac(loEp), hiF=w.hi!=null?frac(w.hi):nowF;
  return `<div class="fitbar" data-ic="${ic}" title="drag to set this station's fit window">`
    +`<div class="fb-track"></div>`
    +`<div class="fb-fill" style="left:${loF*100}%;width:${(hiF-loF)*100}%"></div>`
    +`<div class="fb-now" style="left:${nowF*100}%"></div>`
    +`<input type="range" class="fb-lo" min="0" max="1000" step="1" value="${Math.round(loF*1000)}">`
    +`<input type="range" class="fb-hi" min="0" max="1000" step="1" value="${Math.round(hiF*1000)}">`
    +`<div class="fb-lab">fit ${hhmm(loEp,ic)}–${w.hi!=null?hhmm(w.hi,ic):'now'}</div></div>`;
}
function winParam(){
  return Object.keys(winState).filter(ic=>{const w=winState[ic];return w.lo!=null||w.hi!=null;})
    .map(ic=>{const w=winState[ic];
      return `${ic}:${w.lo!=null?Math.round(w.lo):''}-${w.hi!=null?Math.round(w.hi):''}`;}).join(',');
}
let _dragging=false;
$('loc-rows').addEventListener('input',e=>{
  const inp=e.target; if(!inp.classList||!(inp.classList.contains('fb-lo')||inp.classList.contains('fb-hi')))return;
  const bar=inp.closest('.fitbar'); if(!bar)return; const ic=bar.dataset.ic, w=winOf(ic);
  const loEl=bar.querySelector('.fb-lo'), hiEl=bar.querySelector('.fb-hi');
  const nowV=Math.round(frac(DATA.now_ts)*1000);
  let loV=+loEl.value, hiV=+hiEl.value;
  if(loV>nowV) loV=nowV;                       // can't start in the future
  if(hiV>nowV) hiV=nowV;                        // can't include the future (cap at now)
  if(loV>hiV){ if(inp.classList.contains('fb-lo')) hiV=loV; else loV=hiV; }
  loEl.value=loV; hiEl.value=hiV;
  w.lo = epAt(loV/1000);                         // always explicit once dragged (far left = all data)
  w.hi = hiV>=nowV ? null : epAt(hiV/1000);      // at/right of now = live (open)
  const fill=bar.querySelector('.fb-fill');
  fill.style.left=(loV/10)+'%'; fill.style.width=((hiV-loV)/10)+'%';
  bar.querySelector('.fb-lab').textContent='fit '+hhmm(w.lo,ic)+'–'+(w.hi!=null?hhmm(w.hi,ic):'now');
});
$('loc-rows').addEventListener('change',e=>{
  const inp=e.target; if(inp.classList&&(inp.classList.contains('fb-lo')||inp.classList.contains('fb-hi'))) refresh();
});
$('loc-rows').addEventListener('pointerdown',e=>{ if(e.target.closest&&e.target.closest('.fitbar'))_dragging=true; });
window.addEventListener('pointerup',()=>{ _dragging=false; });

// ── per-station PEAK-TIME slider (1pm-5pm local wall clock) ──
const peakState={};                          // icao -> wall minutes; null = default 15:00 LST
function defPeakWall(ic){                     // wall-clock minutes equal to 15:00 LST
  const off=(DATA.tzoff_s&&DATA.tzoff_s[ic]!=null)?DATA.tzoff_s[ic]/3600:0; // DST UTC offset (h)
  const lst=(DATA.tz&&DATA.tz[ic]!=null)?DATA.tz[ic]:0;                     // LST offset (h)
  return Math.round((15+(off-lst))*60);       // 15:00 LST expressed in wall minutes
}
function peakOf(ic){ return peakState[ic]!=null?peakState[ic]:defPeakWall(ic); }
function fmtClock(mins){ let h=Math.floor(mins/60),m=((mins%60)+60)%60,ap=h<12?'am':'pm',h12=(h%12)||12;
  return h12+':'+String(m).padStart(2,'0')+ap; }
function peakBarHTML(ic){
  if(!DATA.tzoff_s||DATA.tzoff_s[ic]==null) return '';
  const v=peakOf(ic);
  return `<div class="peakbar" data-ic="${ic}" title="drag to set this station's diurnal peak time">`
    +`peak <input type="range" class="pk-h" min="780" max="1140" step="15" value="${v}">`
    +`<span class="pk-lab">${fmtClock(v)}</span></div>`;
}
function peakParam(){
  return Object.keys(peakState).filter(ic=>peakState[ic]!=null)
    .map(ic=>`${ic}:${peakState[ic]}`).join(',');
}
$('loc-rows').addEventListener('input',e=>{
  const inp=e.target; if(!inp.classList||!inp.classList.contains('pk-h'))return;
  const bar=inp.closest('.peakbar'); if(!bar)return;
  peakState[bar.dataset.ic]=+inp.value;
  bar.querySelector('.pk-lab').textContent=fmtClock(+inp.value);
});
$('loc-rows').addEventListener('change',e=>{
  const inp=e.target; if(inp.classList&&inp.classList.contains('pk-h')) refresh();
});
$('loc-rows').addEventListener('pointerdown',e=>{ if(e.target.closest&&e.target.closest('.peakbar'))_dragging=true; });

async function refresh(){
  try{
    const qs=[]; const w=winParam(), pk=peakParam();
    if(w) qs.push('win='+encodeURIComponent(w));
    if(pk) qs.push('peak='+encodeURIComponent(pk));
    const r=await fetch('/api/data'+(qs.length?'?'+qs.join('&'):''),{cache:'no-store'});
    DATA=await r.json();
    renderStatus();renderSixmax();renderForecasts();renderSurfaced();renderLocations();renderOpps();renderMetar();
  }catch(e){ $('status').innerHTML='<span class="stale">fetch error</span>'; }
}
refresh(); setInterval(()=>{ if(!_dragging) refresh(); },30000);
</script></body></html>"""


@app.route("/")
def index():
    return render_template_string(HTML)


def start_background():
    reload_today()
    reload_sixmax_today()               # restore today's 6h-max floors
    refresh_madis()                     # prime the data source before first request
    refresh_metar()                     # prime the official hourly-METAR overlay
    refresh_sixmax()                    # prime the 6-hour-max (settlement-grade) floors
    refresh_prices()                    # prime live Kalshi quotes
    threading.Thread(target=refresher_loop, daemon=True).start()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args()
    start_background()
    print(f"Live dashboard at http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, debug=False, threaded=True)
