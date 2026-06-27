#!/usr/bin/env python3
"""
Live weather dashboard — port 8099 — Synoptic + MADIS 5-minute sources.

Replaces the old hourly-METAR data path for BOTH collection and display:

  * a background thread polls Synoptic (1-min entitlement -> 5-min) AND MADIS
    HF-ASOS (5-min) every REFRESH_SEC, cross-checks the two, and merges them into
    one 5-minute temperature series per station (current Local-Standard-Time day);
  * the merged series is what the charts plot and what the diurnal forecast curve
    is fit to — so the displayed daily high matches the ASOS/CLI value Kalshi
    settles on (no more 64-vs-65);
  * because we re-poll every REFRESH_SEC (< 30 s), the data-freshness age shown
    never exceeds 30 s; a 5-minute obs is "kept" between refreshes and "updated"
    the moment a new 5-minute mark arrives.

Cross-check scheme (per station, per 5-min timestamp):
  - both sources present & agree (|Δ| ≤ XCHECK_TOL_F)  -> use Synoptic, mark ✓
  - both present but disagree                          -> use Synoptic, FLAG ⚠ + log
  - only one present                                   -> use it, mark its letter
  - neither                                            -> gap
Synoptic is primary (covers Central Park/KNYC, which MADIS HF lacks); MADIS is the
independent check and gap-filler.

Kalshi contracts / bin cutoffs / opportunities still come from the collector's
``data/snapshot.json`` (kept fresh by sync_live.sh); only the temperature/forecast
half is replaced.

Persistence (the "data collection"):
  data/temp5min_<LSTdate>.csv   merged 5-minute series  (ts_utc,icao,temp5_f,day_max5_f,day_min5_f)
  data/temp_src_<LSTdate>.csv   per-source audit        (ts_utc,icao,source,temp_f)
"""
import csv, os, json, time, datetime, threading

from flask import Flask, jsonify, render_template_string

import dashboard as dash
import forecast
import asos_temp
import fetch_synoptic
import fetch_madis

app = Flask(__name__)
DATADIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
SNAPSHOT = os.path.join(DATADIR, "snapshot.json")

STATIONS = sorted(asos_temp.ICAO_TO_LST_OFFSET)
REFRESH_SEC = 20            # MADIS poll cadence (main source; < 30 s -> age < 30 s)
SYN_VERIFY_SEC = 600        # Synoptic poll cadence (divergence check only; 10 min)
SYN_RECENT_MIN = 60         # Synoptic look-back (small -> low service-unit cost)
MADIS_HOURS = 2
XCHECK_TOL_F = 1.5          # |MADIS - Synoptic| above this is flagged as divergence
UTC = datetime.timezone.utc

# Roles: MADIS is the MAIN data source (drives plots/forecast/daily-max and the
# < 30 s freshness).  Synoptic is pulled every 10 min purely to VERIFY MADIS isn't
# diverging (the free-tier 5,000 req/month cap rules out polling it every 20 s).
# Synoptic values are never plotted for a MADIS-covered station; the only
# exception is a station with NO MADIS coverage at all (e.g. KNYC/Central Park),
# which falls back to Synoptic so we don't lose that market.

# in-memory state, guarded by LOCK
LOCK = threading.Lock()
STATE = {
    "raw": {ic: {} for ic in STATIONS},   # ic -> {minute_epoch: {"S": f, "M": f}}
    "last_madis": None,                    # epoch of last successful MADIS refresh
    "last_synoptic": None,                 # epoch of last successful Synoptic verify
    "errors": [],                          # recent fetch errors
}


# ── cross-check + merge ──────────────────────────────────────────────────────
def _minute(ep):
    return int(ep // 60) * 60


def merge_station(mad, syn):
    """MADIS-primary series + Synoptic divergence verification for one station.

    MADIS is the data: the plotted value at each 5-min mark is the MADIS value.
    Synoptic is only used to (a) compute divergence where both exist, and (b) act
    as a fallback for a station with NO MADIS coverage at all.  Returns
    (merged[(epoch,f)], status).
    """
    has_m = bool(mad)
    slots = {}
    for ep, f in mad:
        slots.setdefault(_minute(ep), {})["M"] = f
    for ep, f in syn:
        slots.setdefault(_minute(ep), {})["S"] = f

    merged, n_both, max_diff, disagree = [], 0, 0.0, 0
    for ts in sorted(slots):
        e = slots[ts]
        if "M" in e and "S" in e:
            n_both += 1
            diff = abs(e["M"] - e["S"])
            max_diff = max(max_diff, diff)
            if diff > XCHECK_TOL_F:
                disagree += 1
            merged.append((ts, e["M"]))               # MADIS is primary
        elif "M" in e:
            merged.append((ts, e["M"]))
        elif "S" in e and not has_m:                  # fallback only if no MADIS at all
            merged.append((ts, e["S"]))
        # else: Synoptic point on a MADIS-covered station -> verification only, not plotted
    status = {
        "primary": "M" if has_m else ("S" if syn else ""),
        "fallback": (not has_m and bool(syn)),
        "verified": n_both > 0,
        "n_both": n_both, "max_diff": round(max_diff, 2), "disagree": disagree,
    }
    return merged, status


# ── persistence ──────────────────────────────────────────────────────────────
def _iso(ep):
    return datetime.datetime.fromtimestamp(ep, UTC).isoformat()


def persist():
    """Write the merged 5-min series + per-source audit for each LST date present."""
    by_date_merged = {}     # date -> list of rows
    by_date_src = {}
    with LOCK:
        for ic, slots in STATE["raw"].items():
            # extremes per LST date for this station
            merged_pts = []
            for ts, e in slots.items():
                v = e.get("S", e.get("M"))
                merged_pts.append((ts, v))
            ext = asos_temp.daily_extremes(ic, merged_pts)
            for ts in sorted(slots):
                e = slots[ts]
                v = e.get("S", e.get("M"))
                d = asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ts, UTC))
                ed = ext.get(d, {})
                by_date_merged.setdefault(d, []).append(
                    {"ts_utc": _iso(ts), "icao": ic, "temp5_f": round(v, 2),
                     "day_max5_f": ed.get("max_f_round"), "day_min5_f": ed.get("min_f_round")})
                for src in ("S", "M"):
                    if src in e:
                        by_date_src.setdefault(d, []).append(
                            {"ts_utc": _iso(ts), "icao": ic,
                             "source": "synoptic" if src == "S" else "madis",
                             "temp_f": round(e[src], 2)})
    for d, rows in by_date_merged.items():
        _write(os.path.join(DATADIR, f"temp5min_{d}.csv"),
               ["ts_utc", "icao", "temp5_f", "day_max5_f", "day_min5_f"], rows)
    for d, rows in by_date_src.items():
        _write(os.path.join(DATADIR, f"temp_src_{d}.csv"),
               ["ts_utc", "icao", "source", "temp_f"], rows)


def _write(path, cols, rows):
    rows.sort(key=lambda r: (r["ts_utc"], r["icao"], r.get("source", "")))
    tmp = path + ".tmp"
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def reload_today():
    """On startup, repopulate STATE from today's per-source audit CSVs."""
    now = datetime.datetime.now(UTC)
    dates = {asos_temp.lst_date(ic, now) for ic in STATIONS}
    for d in dates:
        path = os.path.join(DATADIR, f"temp_src_{d}.csv")
        if not os.path.exists(path):
            continue
        with open(path) as f:
            for r in csv.DictReader(f):
                try:
                    ts = _minute(datetime.datetime.fromisoformat(r["ts_utc"]).timestamp())
                    v = float(r["temp_f"])
                except (ValueError, KeyError):
                    continue
                ic = r["icao"]
                if ic not in STATE["raw"]:
                    continue
                src = "S" if r["source"] == "synoptic" else "M"
                # only keep current-LST-day points for this station
                if asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ts, UTC)) \
                        == asos_temp.lst_date(ic, now):
                    STATE["raw"][ic].setdefault(ts, {})[src] = v


# ── background refresher ─────────────────────────────────────────────────────
def _ingest(source_key, fetched):
    """Merge a {icao: [(epoch,f)]} fetch into STATE['raw'] under 'M' or 'S',
    keeping only current-LST-day points per station."""
    now = datetime.datetime.now(UTC)
    with LOCK:
        for ic in STATIONS:
            today = asos_temp.lst_date(ic, now)
            for ep, f in fetched.get(ic, []):
                if asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ep, UTC)) == today:
                    STATE["raw"][ic].setdefault(_minute(ep), {})[source_key] = f


def refresh_madis():
    """Main source — pulled every cycle; drives the < 30 s freshness."""
    try:
        mad = fetch_madis.fetch_ticks(STATIONS, hours_back=MADIS_HOURS)
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("madis")] \
                              + [f"madis: {e}"]
        return False
    if not mad:
        return False
    _ingest("M", mad)
    with LOCK:
        STATE["last_madis"] = time.time()
        STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("madis")]
    persist()
    return True


def refresh_synoptic():
    """Verification source — pulled every 10 min only (free-tier quota)."""
    try:
        syn = fetch_synoptic.fetch_ticks(STATIONS, recent_min=SYN_RECENT_MIN)
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("synoptic")] \
                              + [f"synoptic: {e}"]
        return False
    if not syn:
        return False
    _ingest("S", syn)
    with LOCK:
        STATE["last_synoptic"] = time.time()
        STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("synoptic")]
    persist()
    return True


def refresher_loop():
    last_syn = 0
    while True:
        try:
            refresh_madis()
            if time.time() - last_syn >= SYN_VERIFY_SEC:
                if refresh_synoptic():
                    last_syn = time.time()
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
        last_madis = STATE["last_madis"]
        last_synoptic = STATE["last_synoptic"]
        errors = list(STATE["errors"])
    refresh_age = round(now_ts - last_madis) if last_madis else None
    syn_age = round(now_ts - last_synoptic) if last_synoptic else None

    # per-station MADIS-primary series + Synoptic divergence status
    merged, status = {}, {}
    for ic in STATIONS:
        mad = sorted((ts, e["M"]) for ts, e in raw[ic].items() if "M" in e)
        syn = sorted((ts, e["S"]) for ts, e in raw[ic].items() if "S" in e)
        m, st = merge_station(mad, syn)
        if m:
            merged[ic] = m
            status[ic] = st

    snap = load_snapshot()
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
        charts.append({"icao": ic,
                       "svg": dash.build_chart(ic, pts, high_cuts, low_cuts, dmax, dmin,
                                               x_min=gx0, x_max=gx1, fc=fc,
                                               now_ts=now_ts, data_age_sec=obs_age)})
        st = status[ic]
        last_dt = pts[-1][0]
        metar_table.append({
            "icao": ic, "city": dash.CITY.get(ic, ic),
            "temp_f": round(pts[-1][1], 1),
            "day_max_f": round(dmax, 1), "day_min_f": round(dmin, 1),
            "obs": last_dt.strftime("%H:%M"), "obs_age_sec": obs_age,
            "n_obs": len(obs),
            "primary": st["primary"], "fallback": st["fallback"],
            "verified": st["verified"], "max_diff": st["max_diff"],
            "disagree": st["disagree"],
        })

    for ic, f in fc_map.items():
        pk = f.get("peak_time_utc", "") or ""
        st = status.get(ic, {})
        forecasts.append({
            "icao": ic, "city": dash.CITY.get(ic, ic), "series": f.get("series", ""),
            "kalshi_url": dash.kalshi_url(f.get("series", "")),
            "day_max_f": f.get("day_max_f"),
            "predicted_high_f": f.get("predicted_high_f"),
            "high_ci95_f": f.get("high_ci95_f"),
            "peak_z": pk[11:16] if len(pk) >= 16 else "",
            "peak_reached": f.get("peak_reached", 0),
            "n_obs": f.get("n_obs"), "model": f.get("model", ""),
            "primary": st.get("primary", ""), "fallback": st.get("fallback", False),
            "verified": st.get("verified", False),
            "max_diff": st.get("max_diff"), "disagree": st.get("disagree", 0),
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

    n_disagree = sum(1 for s in status.values() if s["disagree"] > 0)
    obs_ages = [now_ts - m[-1][0] for m in merged.values()]
    return {
        "now": now.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "obs_age_sec": round(min(obs_ages)) if obs_ages else None,   # freshest obs
        "refresh_age_sec": refresh_age,                              # poll health
        "refresh_sec": REFRESH_SEC,
        "syn_age_sec": syn_age,
        "syn_verify_sec": SYN_VERIFY_SEC,
        "n_stations": len(merged),
        "n_verified": sum(1 for s in status.values() if s["verified"]),
        "n_fallback": sum(1 for s in status.values() if s["fallback"]),
        "n_disagree": n_disagree,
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
  <h1>Weather Live <span class="dim" style="font-size:0.6em">MADIS 5-min (main) · Synoptic verify (10 min)</span></h1>
  <span class="dim" id="status">loading…</span>
</div>

<h2>Predicted daily high <span class="dim" id="fcast-meta"></span></h2>
<p class="legend">MADIS is the data source; forecast re-fit to its 5-minute series.
  <b>Src</b>: <span class="yes">✓ MADIS</span> = Synoptic verified, agrees;
  <span class="no">⚠ M≠S</span> = Synoptic diverges (&gt;1.5°F); <span class="dim">MADIS</span> = not yet
  re-verified; <span class="warn">S only</span> = no MADIS coverage (Synoptic fallback).
  <b>± is the 95% interval</b>; <span class="yes">✓ peaked</span> = predicted peak time passed.
  &nbsp; Tick a row to show its live chart below.
  &nbsp; <a href="#" id="selnone">deselect all</a> / <a href="#" id="selall2">select all</a></p>
<table id="ftable"><thead><tr>
  <th><input type="checkbox" id="selall" title="select / deselect all" checked></th>
  <th class="txt">City</th><th>Series</th><th>Src</th><th>5min max °F</th><th>Pred high °F</th>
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
  <b style="color:#58a6ff">━ 5-min temp °F</b> &nbsp;|&nbsp;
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
  <th>Obs (Z)</th><th>Age</th><th>Src</th><th>Δ S-M</th><th>n</th>
</tr></thead><tbody></tbody></table>

<script>
let DATA={};
const $=id=>document.getElementById(id);
// Chart-selection controls (master checkbox + text links).
$('selall').onchange=e=>{ setAllSel(e.target.checked); renderForecasts(); renderCharts(); renderModelMarkets(); };
$('selnone').onclick=e=>{ e.preventDefault(); setAllSel(false); renderForecasts(); renderCharts(); renderModelMarkets(); };
$('selall2').onclick=e=>{ e.preventDefault(); setAllSel(true); renderForecasts(); renderCharts(); renderModelMarkets(); };
// Badge from MADIS-primary + Synoptic-verification status fields.
function srcBadge(r){
  if(r.fallback) return '<span class="warn" title="no MADIS coverage; Synoptic fallback">S only</span>';
  if(r.primary!=='M') return '<span class="dim">—</span>';
  if(r.disagree>0) return `<span class="no" title="Synoptic diverges by ${r.max_diff}°F">⚠ M≠S</span>`;
  if(r.verified) return '<span class="yes" title="Synoptic verified, agrees">✓ MADIS</span>';
  return '<span class="dim" title="awaiting next 10-min Synoptic check">MADIS</span>';
}
function fmtAge(s){ if(s==null) return '?'; return s<90?s+'s':Math.round(s/60)+'m'; }
function renderStatus(){
  const o=DATA.obs_age_sec;            // time since newest MADIS observation
  const oCls=o==null?'dim':(o>900?'stale':(o<600?'fresh':'warn'));
  const poll=DATA.refresh_age_sec;
  let e=DATA.errors&&DATA.errors.length?` <span class="no">[${DATA.errors.join('; ')}]</span>`:'';
  $('status').innerHTML=`newest obs <span class="${oCls}">${o==null?'?':fmtAge(o)} ago</span> `
    +`<span class="dim">(MADIS 5-min · poll ${poll==null?'?':poll}s/${DATA.refresh_sec}s)</span> &nbsp;|&nbsp; `
    +`Synoptic check <span class="dim">${fmtAge(DATA.syn_age_sec)} ago</span> &nbsp;|&nbsp; `
    +`${DATA.n_stations} stns · <span class="yes">verified:${DATA.n_verified}</span> · `
    +`<span class="${DATA.n_disagree?'no':'dim'}">diverge:${DATA.n_disagree}</span>`
    +(DATA.n_fallback?` · <span class="warn">S-only:${DATA.n_fallback}</span>`:'')
    +` &nbsp;|&nbsp; ${DATA.now}${e}`;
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
      +`<td>${srcBadge(f)}</td><td>${f.day_max_f??''}</td>`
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
    +`<td>${srcBadge(m)}</td>`
    +`<td class="${m.disagree?'no':'dim'}">${m.max_diff==null?'':m.max_diff+'°'}</td>`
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
    refresh_madis()                     # prime main source before first request
    refresh_synoptic()                  # one verification pass at startup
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
