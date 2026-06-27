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

from flask import Flask, jsonify, render_template_string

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
    "prices": [],                          # live Kalshi price rows (snapshot-shaped)
    "last_madis": None,                    # epoch of last successful MADIS refresh
    "last_metar": None,                    # epoch of last successful METAR refresh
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
    return True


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
def build_payload():
    now = datetime.datetime.now(UTC)
    now_ts = now.timestamp()
    with LOCK:
        raw = {ic: dict(slots) for ic, slots in STATE["raw"].items()}
        metar_raw = {ic: dict(slots) for ic, slots in STATE["metar"].items()}
        live_prices = list(STATE["prices"])
        last_madis = STATE["last_madis"]
        last_prices = STATE["last_prices"]
        errors = list(STATE["errors"])
    refresh_age = round(now_ts - last_madis) if last_madis else None
    prices_age = round(now_ts - last_prices) if last_prices else None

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
        r = (forecast.fit_and_predict([(ts, v) for ts, v in obs],
                                      day_end_epoch=day_end_epoch)
             if len(obs) >= 6 else None)
        if r:
            pk = datetime.datetime.fromtimestamp(r["peak_time_epoch"], UTC)
            fc = {"series": hser or "", "line": r["line"], "band": r["band"],
                  "peak_time_epoch": r["peak_time_epoch"],
                  "predicted_high_f": r["predicted_high"]}
            fc_map[ic] = {**fc, "day_max_f": round(dmax, 1),
                          "high_ci95_f": r["high_ci95"],
                          "peak_time_utc": pk.isoformat(),
                          "peak_reached": int(r["peak_reached"]),
                          "n_obs": r["n"], "model": r["model"],
                          "high_dist": r.get("high_dist"),
                          "event_date": d_lst.isoformat()}

        obs_age = round(now_ts - obs[-1][0])   # time since last MADIS observation
        hourly = sorted(metar_raw.get(ic, {}).items())   # official hourly METAR overlay
        charts.append({"icao": ic,
                       "svg": dash.build_chart(ic, pts, high_cuts, low_cuts, dmax, dmin,
                                               x_min=gx0, x_max=gx1, fc=fc,
                                               now_ts=now_ts, data_age_sec=obs_age,
                                               hourly_points=hourly)})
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
        {"forecasts": snap_fc_full, "prices": snap.get("prices", [])})

    obs_ages = [now_ts - m[-1][0] for m in merged.values()]
    return {
        "now": now.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "obs_age_sec": round(min(obs_ages)) if obs_ages else None,   # freshest obs
        "refresh_age_sec": refresh_age,                              # poll health
        "refresh_sec": REFRESH_SEC,
        "prices_age_sec": prices_age,                                # Kalshi quote age
        "n_stations": len(merged),
        "errors": errors,
        "charts": charts, "metar": metar_table, "forecasts": forecasts,
        "contracts": contracts, "opportunities": opportunities,
        "model_markets": model_markets,
        "n_contracts": len(contracts),
    }


@app.route("/api/data")
def api_data():
    return jsonify(build_payload())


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
</style></head><body>
<div class="header">
  <h1>Weather Live <span class="dim" style="font-size:0.6em">MADIS HF-ASOS 5-min</span></h1>
  <span class="dim" id="status">loading…</span>
</div>

<h2>Predicted daily high <span class="dim" id="fcast-meta"></span></h2>
<p class="legend">MADIS HF-ASOS 5-minute series; forecast re-fit to it.
  <b>± is the 95% interval</b>; <span class="yes">✓ peaked</span> = predicted peak time passed.
  &nbsp; Tick a row to show its live chart below.
  &nbsp; <a href="#" id="selnone">deselect all</a> / <a href="#" id="selall2">select all</a></p>
<table id="ftable"><thead><tr>
  <th><input type="checkbox" id="selall" title="select / deselect all" checked></th>
  <th class="txt">City</th><th>Series</th><th>5min max °F</th><th>Pred high °F</th>
  <th>± 95%</th><th>Peak (Z)</th><th>Status</th><th>n</th><th class="txt">Model</th>
</tr></thead><tbody></tbody></table>

<h2>Model vs market — daily-high bins <span class="dim" id="mm-meta"></span></h2>
<p class="legend">Per city, each Kalshi daily-high bin with the <b>market-implied probability</b>
  (YES mid), our <b>model probability</b> from the running-max Monte-Carlo, and the
  <b>edge</b> = model − market (points). Highlighted when |edge| ≥ 8 pts:
  <span class="yes">green = model says YES underpriced</span> (buy YES),
  <span class="no">red = overpriced</span> (buy NO). Click a city for its market.</p>
<div id="mm" class="mm-grid"></div>

<h2>Temperature charts <span class="dim" style="font-size:0.7em">merged 5-min series; forecast fit to it</span></h2>
<p class="legend">
  <b style="color:#58a6ff">━ 5-min temp °F</b> &nbsp;|&nbsp; <b style="color:#58a6ff">○ official hourly METAR</b> &nbsp;|&nbsp;
  <b style="color:#d29922">┄ HIGH bin edge</b> &nbsp;|&nbsp; <b style="color:#a371f7">┄ LOW bin edge</b> &nbsp;|&nbsp;
  <b style="color:#3fb950">┄ reached</b> &nbsp;|&nbsp; <b style="color:#f0883e">━ day max</b> &nbsp;|&nbsp;
  <b style="color:#58a6ff">┄ forecast</b> + <b style="color:#58a6ff">95% band</b> &nbsp;<b style="color:#f0883e">● pred high</b>
  &nbsp;|&nbsp; <b style="color:#c9d1d9">┊ now</b> (obs label shows data-refresh age, always &lt; 30s)
</p>
<div class="chart-grid" id="charts"></div>

<h2>Potential opportunities <span class="dim" id="opp-meta"></span></h2>
<table id="otable"><thead><tr>
  <th class="txt">City</th><th class="txt">Bin</th><th>Floor °F</th><th>Band top °F</th><th>Gap °F</th>
  <th>YES bid</th><th>YES ask</th><th>NO bid</th><th>NO ask</th><th>Last</th><th>Vol</th>
</tr></thead><tbody></tbody></table>

<h2>Latest obs (5-min) <span class="dim" id="metar-meta"></span></h2>
<table id="mtable"><thead><tr>
  <th class="txt">City</th><th>Station</th><th>Temp °F</th><th>Day max</th><th>Day min</th>
  <th>Obs (Z)</th><th>Age</th><th>n</th>
</tr></thead><tbody></tbody></table>

<script>
let DATA={};
const $=id=>document.getElementById(id);
// Chart-selection controls (master checkbox + text links).
$('selall').onchange=e=>{ setAllSel(e.target.checked); renderForecasts(); renderCharts(); renderModelMarkets(); };
$('selnone').onclick=e=>{ e.preventDefault(); setAllSel(false); renderForecasts(); renderCharts(); renderModelMarkets(); };
$('selall2').onclick=e=>{ e.preventDefault(); setAllSel(true); renderForecasts(); renderCharts(); renderModelMarkets(); };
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
      +`<td>${f.day_max_f??''}</td>`
      +`<td style="color:#f0883e"><b>${ph}</b></td><td class="dim">${ci}</td>`
      +`<td>${f.peak_z||''}${f.peak_z?'Z':''}</td><td>${st}</td>`
      +`<td class="dim">${f.n_obs??''}</td><td class="txt dim">${f.model||''}</td></tr>`;
  }).join('');
  $('ftable').querySelectorAll('.selbox').forEach(b=>b.onchange=()=>{
    setSel(b.dataset.icao,b.checked); syncSelAll(); renderCharts(); renderModelMarkets();
  });
  syncSelAll();
  $('fcast-meta').textContent=`— ${rows.length} stations`;
}
function renderCharts(){
  const sel=(DATA.charts||[]).filter(c=>isSel(c.icao));
  $('charts').innerHTML=sel.length?sel.map(c=>c.svg).join('')
    :'<p class="dim">No stations selected — tick rows above to show charts.</p>';
}
const MM_THRESH=0.08;
function renderModelMarkets(){
  const all=DATA.model_markets||[];
  const groups=all.filter(g=>isSel(g.icao));
  if(!groups.length){
    $('mm').innerHTML=all.length
      ?'<p class="dim">No stations selected — tick rows above to show model-vs-market tables.</p>'
      :'<p class="dim">No model distributions yet — stations need ≥6 five-minute obs today.</p>';
    $('mm-meta').textContent=''; return; }
  const pct=v=>v==null?'—':(100*v).toFixed(0)+'%';
  $('mm').innerHTML=groups.map(g=>{
    const rows=g.rows.map(r=>{
      let edge='—',cls='';
      if(r.misprice!=null){ const e=100*r.misprice; edge=(e>0?'+':'')+e.toFixed(0);
        if(Math.abs(r.misprice)>=MM_THRESH) cls=r.misprice>0?'mm-buy':'mm-sell'; }
      return `<tr class="${cls}"><td class="txt">${r.subtitle||''}</td>`
        +`<td>${pct(r.kalshi_p)}</td><td>${pct(r.model_p)}</td><td>${edge}</td></tr>`;
    }).join('');
    const name=g.kalshi_url?`<a href="${g.kalshi_url}" target="_blank" rel="noopener">${g.city}</a>`:g.city;
    const om=g.obs_max==null?'':`max ${g.obs_max}°`;
    const ph=g.pred_hi==null?'':` · pred ${g.pred_hi.toFixed(0)}°`;
    return `<div class="mm-card"><div class="mm-h"><b>${name}</b>`
      +`<span class="dim">${om}${ph}</span></div>`
      +`<table class="mm-t"><thead><tr><th class="txt">Bin</th><th>Kalshi</th>`
      +`<th>Model</th><th>Edge</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }).join('');
  const flagged=groups.reduce((n,g)=>n
    +g.rows.filter(r=>r.misprice!=null&&Math.abs(r.misprice)>=MM_THRESH).length,0);
  $('mm-meta').textContent=`— ${groups.length} cities, ${flagged} flagged`;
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
async function refresh(){
  try{ const r=await fetch('/api/data',{cache:'no-store'}); DATA=await r.json();
    renderStatus();renderForecasts();renderModelMarkets();renderCharts();renderOpps();renderMetar();
  }catch(e){ $('status').innerHTML='<span class="stale">fetch error</span>'; }
}
refresh(); setInterval(refresh,30000);
</script></body></html>"""


@app.route("/")
def index():
    return render_template_string(HTML)


def start_background():
    reload_today()
    refresh_madis()                     # prime the data source before first request
    refresh_metar()                     # prime the official hourly-METAR overlay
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
