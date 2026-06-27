#!/usr/bin/env python3
"""
Weather replayer — port 8100

A point-in-time replay of the live weather dashboard.  Pick a measurement day and
scrub a time slider to any tick ``T``; the display shows EXACTLY what the live
dashboard would have shown at ``T`` and nothing from after it:

  * contracts / prices / signals  -> the collector's tick whose timestamp is the
                                      latest at or before ``T`` (each tick already
                                      contains the full contract set, like the
                                      live snapshot.json).
  * temperature charts            -> only METAR observations with obs time <= T.
  * forecast curve + 95% band     -> RE-FIT from those observations alone, so the
                                      prediction is genuinely what we'd have drawn
                                      at ``T`` (no forward-looking bias).

It reads the date-stamped CSVs archived by ``fetch_data.sh`` under
``data/history/``.  The giant prices_/signals_ logs are never loaded whole: a
one-time per-file *tick offset index* lets us seek straight to the bytes of the
selected tick, so scrubbing stays fast and memory-light.

  GET /                       -> HTML shell + JS (slider / prev / next / play).
  GET /api/dates              -> available days + tick count/range.
  GET /api/replay?date=&i=    -> dashboard-shaped payload reconstructed at tick i.
"""
import csv, os, io, json, datetime, bisect
from flask import Flask, jsonify, request, render_template_string

import forecast
import dashboard as dash   # reuse charts/contracts/cutoffs/opportunities + maps
import asos_temp           # 5-min rolling-average series + settled-max reconciliation

app = Flask(__name__)
HISTDIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "history")

Z95 = forecast.Z95


# ── tick offset index over a huge append-only CSV ────────────────────────────
# Rows are written in tick order, all rows of one tick contiguous and sharing the
# leading ts_utc field.  We scan once to record, per tick, the byte span of its
# rows, then seek to read just that tick on demand.
class TickFile:
    def __init__(self, path):
        self.path = path
        self.header = ""
        self.cols = []
        self.tick_ts = []      # parsed datetimes, ascending
        self.spans = []        # (start_byte, end_byte) parallel to tick_ts
        self._index()

    def _index(self):
        with open(self.path, "rb") as f:
            header = f.readline()
            self.header = header.decode("utf-8", "replace")
            self.cols = self.header.rstrip("\n").split(",")
            cur = None
            start = f.tell()
            while True:
                pos = f.tell()
                line = f.readline()
                if not line:
                    if cur is not None:
                        self._add(cur, start, pos)
                    break
                ts = line.split(b",", 1)[0]
                if ts != cur:
                    if cur is not None:
                        self._add(cur, start, pos)
                    cur, start = ts, pos

    def _add(self, ts_bytes, start, end):
        try:
            dt = datetime.datetime.fromisoformat(ts_bytes.decode())
        except ValueError:
            return
        self.tick_ts.append(dt)
        self.spans.append((start, end))

    def rows_at_or_before(self, when):
        """Parsed rows of the latest tick whose timestamp is <= ``when`` (or [])."""
        i = bisect.bisect_right(self.tick_ts, when) - 1
        if i < 0:
            return [], None
        start, end = self.spans[i]
        with open(self.path, "rb") as f:
            f.seek(start)
            blob = f.read(end - start).decode("utf-8", "replace")
        rows = list(csv.DictReader(io.StringIO(blob), fieldnames=self.cols))
        return rows, self.tick_ts[i]


# ── per-date data store (cached across requests) ─────────────────────────────
class DayData:
    def __init__(self, date_str):
        self.date = date_str
        self.prices = TickFile(self._p("prices"))
        try:
            self.signals = TickFile(self._p("signals"))
        except FileNotFoundError:
            self.signals = None
        self.metar = self._load_metar()       # icao -> sorted [(dt, temp_f)] (hourly)
        self.temp5 = asos_temp.load_5min(HISTDIR, date_str)   # icao -> [(dt, 5min avg)]
        self.settled = self._load_reconcile()  # icao -> official settled max (°F)
        # The scrub axis is the price-log tick timeline.
        self.ticks = self.prices.tick_ts

    def series_for(self, icao):
        """The temperature series to display/forecast: the 5-min rolling average
        when we have it (matches settlement), else the hourly METAR as a fallback
        so the chart still draws.  Returns (points, source_label)."""
        five = self.temp5.get(icao)
        if five and len(five) >= 6:
            return five, "5min"
        return self.metar.get(icao, []), "metar"

    def _load_reconcile(self):
        path = os.path.join(HISTDIR, f"reconcile_{self.date}.csv")
        out = {}
        try:
            with open(path) as f:
                for r in csv.DictReader(f):
                    v = r.get("official_max_tmpf") or r.get("our_max5_f")
                    try:
                        out[r["icao"]] = float(v)
                    except (TypeError, ValueError):
                        pass
        except FileNotFoundError:
            pass
        return out

    def _p(self, kind):
        return os.path.join(HISTDIR, f"{kind}_{self.date}.csv")

    def _load_metar(self):
        path = self._p("metar")
        by_icao = {}
        try:
            with open(path) as f:
                for r in csv.DictReader(f):
                    try:
                        obs = datetime.datetime.fromisoformat(r["obs_ts_utc"])
                        t = float(r["temp_f"])
                    except (ValueError, KeyError, TypeError):
                        continue
                    # dedupe on the actual observation time (logged each tick)
                    by_icao.setdefault(r["icao"], {})[obs] = t
        except FileNotFoundError:
            pass
        return {ic: sorted(d.items()) for ic, d in by_icao.items()}


_CACHE = {}


def get_day(date_str):
    if date_str not in _CACHE:
        _CACHE[date_str] = DayData(date_str)
    return _CACHE[date_str]


def list_dates():
    out = []
    if os.path.isdir(HISTDIR):
        for fn in os.listdir(HISTDIR):
            if fn.startswith("prices_") and fn.endswith(".csv") \
               and not fn.startswith("poly_"):
                out.append(fn[len("prices_"):-len(".csv")])
    return sorted(set(out))


# ── point-in-time forecast (re-fit from obs up to T, no look-ahead) ───────────
def forecasts_at(day, T):
    """icao -> snapshot-shaped forecast dict, fit on the 5-min rolling-average
    series (falling back to hourly METAR) using only points with time <= T."""
    fc = {}
    icaos = set(day.metar) | set(day.temp5)
    for icao in icaos:
        series, src = day.series_for(icao)
        obs = [(dt.timestamp(), t) for dt, t in series if dt <= T]
        if len(obs) < 6:
            continue
        # LST midnight ending the climate day — lets the forecast solar-anchor the
        # diurnal phase and bound the running-max Monte-Carlo, matching the live path.
        off = asos_temp.ICAO_TO_LST_OFFSET.get(icao, 0)
        d_lst = datetime.date.fromisoformat(asos_temp.lst_date(icao, T))
        day_end_epoch = (datetime.datetime.combine(
            d_lst + datetime.timedelta(days=1), datetime.time(0, 0))
            - datetime.timedelta(hours=off)).replace(
                tzinfo=datetime.timezone.utc).timestamp()
        r = forecast.fit_and_predict(obs, day_end_epoch=day_end_epoch)
        if not r:
            continue
        hser = dash.ICAO_TO_SERIES.get(icao, "")
        pk = datetime.datetime.fromtimestamp(r["peak_time_epoch"], datetime.timezone.utc)
        fc[icao] = {
            "series": hser,
            "day_max_f": max(t for _, t in obs),
            "day_min_f": min(t for _, t in obs),
            "predicted_high_f": r["predicted_high"],
            "high_ci95_f": r["high_ci95"],
            "peak_time_utc": pk.isoformat(),
            "peak_time_epoch": r["peak_time_epoch"],
            "peak_reached": int(r["peak_reached"]),
            "n_obs": r["n"],
            "model": r["model"],
            "line": r["line"],
            "band": r["band"],
            "src": src,
            "settled_high_f": day.settled.get(icao),
        }
    return fc


def build_charts_at(day, T, fc_map):
    """SVG charts using only METAR obs up to T; 'now' marker sits at T."""
    charts, metar_table = [], []
    src_by_icao = {}
    pts_by_icao = {}
    for ic in (set(day.metar) | set(day.temp5)):
        series, src = day.series_for(ic)
        p = [(dt, t) for dt, t in series if dt <= T]
        if p:
            pts_by_icao[ic] = p
            src_by_icao[ic] = src

    all_first = [p[0][0].timestamp() for p in pts_by_icao.values()]
    all_last = [p[-1][0].timestamp() for p in pts_by_icao.values()]
    gx0 = min(all_first) if all_first else None
    gx1 = (max(all_last) + dash.HORIZON_SEC) if all_last else None
    t_now = T.timestamp()

    # integer bin cutoffs from the prices tick at T (same logic as live dash)
    snap_prices, _ = day.prices.rows_at_or_before(T)
    high_map, low_map = dash.integer_cutoffs({"prices": snap_prices}, day.date)

    for icao in sorted(pts_by_icao):
        pts = pts_by_icao[icao]
        hser = dash.ICAO_TO_SERIES.get(icao)
        lser = dash.ICAO_TO_LOW_SERIES.get(icao)
        high_cuts = sorted(high_map.get(hser, set())) if hser else []
        low_cuts = sorted(low_map.get(lser, set())) if lser else []
        dmax = max(t for _, t in pts)
        dmin = min(t for _, t in pts)
        settled = day.settled.get(icao)
        charts.append({
            "icao": icao,
            "svg": dash.build_chart(icao, pts, high_cuts, low_cuts, dmax, dmin,
                                    x_min=gx0, x_max=gx1, fc=fc_map.get(icao),
                                    now_ts=t_now, settled_high=settled),
        })
        last_dt, last_t = pts[-1]
        lag = round((t_now - last_dt.timestamp()) / 60)
        metar_table.append({
            "icao": icao, "city": dash.CITY.get(icao, icao),
            "temp_f": round(last_t, 1),
            "day_max_f": round(dmax, 1), "day_min_f": round(dmin, 1),
            "obs": last_dt.strftime("%H:%M"), "lag_min": lag,
            "n_obs": len(pts), "src": src_by_icao.get(icao),
            "settled_high_f": settled,
        })
    return charts, metar_table, snap_prices


@app.route("/api/dates")
def api_dates():
    out = []
    for d in list_dates():
        try:
            day = get_day(d)
        except FileNotFoundError:
            continue
        if not day.ticks:
            continue
        out.append({
            "date": d,
            "n_ticks": len(day.ticks),
            "first": day.ticks[0].strftime("%H:%M:%S"),
            "last": day.ticks[-1].strftime("%H:%M:%S"),
        })
    return jsonify({"dates": out})


@app.route("/api/replay")
def api_replay():
    date_str = request.args.get("date", "")
    if date_str not in list_dates():
        return jsonify({"error": "unknown date"}), 404
    day = get_day(date_str)
    n = len(day.ticks)
    if n == 0:
        return jsonify({"error": "no ticks"}), 404

    i = request.args.get("i")
    i = (n - 1) if i is None else max(0, min(n - 1, int(i)))
    T = day.ticks[i]

    fc_map = forecasts_at(day, T)
    charts, metar_table, snap_prices = build_charts_at(day, T, fc_map)

    snap_signals, _ = day.signals.rows_at_or_before(T) if day.signals else ([], None)
    snap = {"prices": snap_prices, "signals": snap_signals, "forecasts": fc_map}

    contracts = dash.build_contracts(snap)
    opportunities = dash.build_opportunities(snap, contracts, date_str)
    n_signals = sum(1 for c in contracts if c["trade_signal"] == 1)

    lag_by_icao = {m["icao"]: m.get("lag_min") for m in metar_table}
    forecasts = []
    for icao, f in fc_map.items():
        pk = f.get("peak_time_utc", "") or ""
        forecasts.append({
            "icao": icao, "city": dash.CITY.get(icao, icao),
            "series": f.get("series", ""),
            "kalshi_url": dash.kalshi_url(f.get("series", "")),
            "obs_age_min": lag_by_icao.get(icao),
            "day_max_f": f.get("day_max_f"),
            "predicted_high_f": f.get("predicted_high_f"),
            "high_ci95_f": f.get("high_ci95_f"),
            "peak_z": pk[11:16] if len(pk) >= 16 else "",
            "peak_reached": f.get("peak_reached", 0),
            "n_obs": f.get("n_obs"), "model": f.get("model", ""),
            "src": f.get("src"), "settled_high_f": f.get("settled_high_f"),
        })
    forecasts.sort(key=lambda x: x["icao"])

    return jsonify({
        "date": date_str,
        "tick_index": i,
        "n_ticks": n,
        "ts_utc": T.isoformat(),
        "now": T.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "metar": metar_table,
        "charts": charts,
        "contracts": contracts,
        "forecasts": forecasts,
        "opportunities": opportunities,
        "n_contracts": len(contracts),
        "n_signals": n_signals,
    })


HTML = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>Weather Replayer</title>
<style>
  body { font-family: monospace; background:#0d1117; color:#c9d1d9; margin:0; padding:16px; }
  h1 { color:#d2a8ff; margin:0; font-size:1.3em; }
  h2 { color:#58a6ff; margin:22px 0 6px; font-size:1.05em; }
  .header { display:flex; justify-content:space-between; align-items:center; }
  .dim { color:#8b949e; } .yes { color:#3fb950; } .no { color:#f85149; } .warn { color:#d29922; }
  .legend { color:#8b949e; font-size:0.8em; margin:8px 0; }
  .legend b { font-weight:bold; }
  .chart-grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(440px,1fr)); gap:12px; }
  .chart-grid svg { width:100%; height:auto; }
  table { border-collapse:collapse; width:100%; font-size:0.82em; margin-top:6px; }
  th { background:#161b22; color:#58a6ff; padding:5px 9px; text-align:right; border-bottom:1px solid #30363d;
       cursor:pointer; user-select:none; white-space:nowrap; }
  th.txt, td.txt { text-align:left; }
  th:hover { background:#1f2730; }
  th.active { color:#fff; }
  td { padding:4px 9px; border-bottom:1px solid #21262d; text-align:right; white-space:nowrap; }
  tr:hover td { background:#161b22; }
  tr.signal td { background:#16261a; }
  .controls { position:sticky; top:0; z-index:10; background:#0d1117; padding:10px 0;
              border-bottom:1px solid #21262d; margin-bottom:6px; }
  .ctlrow { display:flex; gap:12px; align-items:center; flex-wrap:wrap; }
  select, input, button { background:#161b22; color:#c9d1d9; border:1px solid #30363d; border-radius:4px;
                  padding:4px 8px; font-family:monospace; }
  button { cursor:pointer; } button:hover { background:#1f2730; }
  #slider { flex:1; min-width:280px; accent-color:#d2a8ff; }
  #clock { color:#d2a8ff; font-weight:bold; font-size:1.1em; min-width:230px; }
  #ftable td a, #otable td a { color:#fff; text-decoration:none; }
</style>
</head>
<body>
<div class="header">
  <h1>Weather Replayer <span class="dim" style="font-size:0.6em">point-in-time, no look-ahead</span></h1>
  <span class="dim" id="status">loading…</span>
</div>

<div class="controls">
  <div class="ctlrow">
    <label>Day <select id="date"></select></label>
    <button id="first">⏮</button>
    <button id="prev">◀ prev</button>
    <button id="play">▶ play</button>
    <button id="next">next ▶</button>
    <button id="last">⏭</button>
    <label>speed
      <select id="speed">
        <option value="500">1×</option>
        <option value="200">2.5×</option>
        <option value="80">6×</option>
        <option value="20">25×</option>
      </select>
    </label>
    <span id="clock">—</span>
  </div>
  <div class="ctlrow" style="margin-top:8px">
    <input type="range" id="slider" min="0" max="0" value="0">
    <span class="dim" id="tickmeta">—</span>
  </div>
</div>

<h2>Predicted daily high <span class="dim" id="fcast-meta"></span></h2>
<p class="legend">Diurnal harmonic forecast re-fit from observations up to the
  selected time only. <b>± is the 95% interval</b>; <span class="yes">✓ peaked</span>
  means the predicted peak time has passed as of T. Tick a row to show its chart.
  &nbsp; <a href="#" id="selnone">deselect all</a> / <a href="#" id="selall2">select all</a></p>
<table id="ftable"><thead><tr>
  <th><input type="checkbox" id="selall" checked></th>
  <th class="txt">City</th><th>Series</th><th>Src</th><th>Obs age</th><th>5min max °F</th>
  <th>Settled HI °F</th><th>Pred high °F</th>
  <th>± 95%</th><th>Peak (Z)</th><th>Status</th><th>n</th><th class="txt">Model</th>
</tr></thead><tbody></tbody></table>

<h2>Temperature charts <span class="dim" style="font-size:0.7em">5-min rolling average (ASOS), forecast fit to it</span></h2>
<p class="legend">
  <b style="color:#58a6ff">━ 5-min avg temp °F</b> &nbsp;|&nbsp;
  <b style="color:#3fb950">━ settled daily HIGH</b> (official CLI/reconciled) &nbsp;|&nbsp;
  <b style="color:#d29922">┄ HIGH bin edge</b> &nbsp;|&nbsp;
  <b style="color:#a371f7">┄ LOW bin edge</b> &nbsp;|&nbsp;
  <b style="color:#3fb950">┄ reached</b> &nbsp;|&nbsp;
  <b style="color:#f0883e">━ day max</b> &nbsp;<b style="color:#39c5cf">━ day min</b> &nbsp;|&nbsp;
  <b style="color:#58a6ff">┄ forecast</b> + <b style="color:#58a6ff">95% band</b> &nbsp;
  <b style="color:#f0883e">● pred high</b> &nbsp;|&nbsp;
  <b style="color:#c9d1d9">┊ T (replay clock)</b>
</p>
<div class="chart-grid" id="charts"></div>

<h2>Potential opportunities <span class="dim" id="opp-meta"></span></h2>
<p class="legend">HIGH bins whose floor strike ≥ the top of the forecast's 95% band as of T.</p>
<table id="otable"><thead><tr>
  <th class="txt" data-k="city">City</th><th class="txt" data-k="subtitle">Bin</th>
  <th data-k="floor_strike">Floor °F</th><th data-k="band_top_f">Band top °F</th>
  <th data-k="gap_f">Gap °F</th>
  <th data-k="yes_bid">YES bid</th><th data-k="yes_ask">YES ask</th>
  <th data-k="no_bid">NO bid</th><th data-k="no_ask">NO ask</th>
  <th data-k="last">Last</th><th data-k="volume">Vol</th>
</tr></thead><tbody></tbody></table>

<h2>METAR as of T <span class="dim" id="metar-meta"></span></h2>
<table id="mtable"><thead><tr>
  <th class="txt">City</th><th>Station</th><th>Temp °F</th><th>Day max</th><th>Day min</th><th>Obs (Z)</th><th>Lag</th><th>Obs to T</th>
</tr></thead><tbody></tbody></table>

<script>
let DATA = {};
let DATES = [];
let curDate = null, curIdx = 0, nTicks = 0;
let playTimer = null;

const $ = id => document.getElementById(id);

// chart selection (persist deselected set)
let deselected = new Set(JSON.parse(localStorage.getItem('rp_deselected')||'[]'));
const isSel = ic => !deselected.has(ic);
const persistSel = () => localStorage.setItem('rp_deselected', JSON.stringify([...deselected]));
function setSel(ic,on){ on?deselected.delete(ic):deselected.add(ic); persistSel(); }
function setAllSel(on){ deselected.clear(); if(!on)(DATA.forecasts||[]).forEach(f=>deselected.add(f.icao)); persistSel(); }
$('selall').onchange = e => { setAllSel(e.target.checked); renderForecasts(); renderCharts(); };
$('selnone').onclick = e => { e.preventDefault(); setAllSel(false); renderForecasts(); renderCharts(); };
$('selall2').onclick = e => { e.preventDefault(); setAllSel(true); renderForecasts(); renderCharts(); };

function renderClock(){
  const t = DATA.ts_utc ? DATA.ts_utc.slice(11,19) : '—';
  $('clock').textContent = `T = ${DATA.date||''} ${t}Z`;
  $('tickmeta').textContent = `tick ${curIdx+1} / ${nTicks}`;
  $('status').innerHTML = `${DATA.n_contracts||0} contracts · ${DATA.n_signals||0} signals`;
}
function renderForecasts(){
  const rows = (DATA.forecasts||[]).slice().sort((a,b)=>(a.city||'').localeCompare(b.city||''));
  const tb = $('ftable').querySelector('tbody');
  tb.innerHTML = rows.map(f=>{
    const ph = f.predicted_high_f==null?'':f.predicted_high_f.toFixed(1);
    const ci = f.high_ci95_f==null?'':'±'+f.high_ci95_f.toFixed(1);
    const st = f.peak_reached ? '<span class="yes">✓ peaked</span>' : '<span class="warn">→ rising</span>';
    const ck = isSel(f.icao)?'checked':'';
    const name = f.kalshi_url?`<a href="${f.kalshi_url}" target="_blank">${f.city||f.icao}</a>`:(f.city||f.icao);
    const age=f.obs_age_min, ageStale=age!=null&&age>15;
    const ageCell=`<td style="color:${ageStale?'#6e7681':'#c9d1d9'}">${age==null?'—':age+'m'}</td>`;
    const srcBadge = f.src==='5min'
      ? '<span style="color:#3fb950">5min</span>'
      : `<span class="warn" title="no 1-min coverage; hourly METAR fallback">${f.src||'?'}</span>`;
    const settled = f.settled_high_f==null?'—':f.settled_high_f.toFixed(0);
    return `<tr><td><input type="checkbox" class="selbox" data-icao="${f.icao}" ${ck}></td>`
      +`<td class="txt"><b>${name}</b></td><td class="dim">${f.series||''}</td><td>${srcBadge}</td>${ageCell}`
      +`<td>${f.day_max_f??''}</td><td style="color:#3fb950"><b>${settled}</b></td>`
      +`<td style="color:#f0883e"><b>${ph}</b></td><td class="dim">${ci}</td>`
      +`<td>${f.peak_z||''}${f.peak_z?'Z':''}</td><td>${st}</td>`
      +`<td class="dim">${f.n_obs??''}</td><td class="txt dim">${f.model||''}</td></tr>`;
  }).join('');
  tb.querySelectorAll('.selbox').forEach(b=>b.onchange=()=>{ setSel(b.dataset.icao,b.checked); renderCharts(); });
  $('fcast-meta').textContent = `— ${rows.length} stations`;
}
function renderCharts(){
  const sel=(DATA.charts||[]).filter(c=>isSel(c.icao));
  $('charts').innerHTML = sel.length?sel.map(c=>c.svg).join(''):'<p class="dim">No stations selected.</p>';
}
let oppSort=JSON.parse(localStorage.getItem('rp_oppSort')||'{"k":"yes_ask","dir":1}');
function setOppSort(k){ if(oppSort.k===k)oppSort.dir*=-1; else oppSort={k,dir:1};
  localStorage.setItem('rp_oppSort',JSON.stringify(oppSort)); renderOpps(); }
document.querySelectorAll('#otable th').forEach(th=>th.onclick=()=>setOppSort(th.dataset.k));
function renderOpps(){
  const rows=(DATA.opportunities||[]).slice(); const {k,dir}=oppSort;
  rows.sort((a,b)=>{let x=a[k],y=b[k];
    if(typeof x==='string'||typeof y==='string'){x=(x??'').toString();y=(y??'').toString();return dir*x.localeCompare(y);}
    if(x==null)return 1; if(y==null)return -1; return dir*(x-y);});
  document.querySelectorAll('#otable th').forEach(th=>{th.classList.toggle('active',th.dataset.k===k);
    th.textContent=th.textContent.replace(/[ ▲▼]+$/,'')+(th.dataset.k===k?(dir>0?' ▲':' ▼'):'');});
  const fmt=v=>v==null?'':(Number.isInteger(v)?v:v.toFixed(1)); const c=v=>v==null?'—':v;
  const tb=$('otable').querySelector('tbody');
  tb.innerHTML = rows.length?rows.map(o=>{
    const name=o.kalshi_url?`<a href="${o.kalshi_url}" target="_blank">${o.city}</a>`:o.city;
    return `<tr><td class="txt"><b>${name}</b></td><td class="txt dim">${o.subtitle||''}</td>`
      +`<td>${fmt(o.floor_strike)}</td><td class="dim">${fmt(o.band_top_f)}</td>`
      +`<td class="yes">+${fmt(o.gap_f)}</td><td>${c(o.yes_bid)}</td>`
      +`<td style="color:#f0883e"><b>${c(o.yes_ask)}</b></td><td>${c(o.no_bid)}</td><td>${c(o.no_ask)}</td>`
      +`<td class="dim">${c(o.last)}</td><td class="dim">${o.volume==null?'':o.volume}</td></tr>`;
  }).join(''):'<tr><td colspan="11" class="dim">No opportunities at T.</td></tr>';
  $('opp-meta').textContent=`— ${rows.length} contracts`;
}
function renderMetar(){
  const tb=$('mtable').querySelector('tbody');
  tb.innerHTML=(DATA.metar||[]).map(m=>{
    const lagCls=m.lag_min==null?'dim':(m.lag_min>90?'no':(m.lag_min>45?'warn':'yes'));
    return `<tr><td class="txt"><b>${m.city||m.icao}</b></td><td class="txt dim">${m.icao}</td><td>${m.temp_f??''}</td>`
      +`<td class="warn">${m.day_max_f??''}</td><td style="color:#58a6ff">${m.day_min_f??''}</td>`
      +`<td class="dim">${m.obs}Z</td><td class="${lagCls}">${m.lag_min==null?'?':m.lag_min+'m'}</td>`
      +`<td class="dim">${m.n_obs??''}</td></tr>`;
  }).join('');
  $('metar-meta').textContent=`— ${(DATA.metar||[]).length} stations`;
}
function renderAll(){ renderClock(); renderForecasts(); renderCharts(); renderOpps(); renderMetar(); }

async function loadTick(i){
  curIdx = Math.max(0, Math.min(nTicks-1, i));
  $('slider').value = curIdx;
  const r = await fetch(`/api/replay?date=${curDate}&i=${curIdx}`, {cache:'no-store'});
  DATA = await r.json();
  nTicks = DATA.n_ticks; curIdx = DATA.tick_index;
  renderAll();
}
function stopPlay(){ if(playTimer){clearInterval(playTimer); playTimer=null; $('play').textContent='▶ play';} }
function startPlay(){
  if(playTimer) return stopPlay();
  $('play').textContent='⏸ pause';
  const step=()=>{ if(curIdx>=nTicks-1){stopPlay();return;} loadTick(curIdx+1); };
  playTimer=setInterval(step, parseInt($('speed').value));
}
$('play').onclick=startPlay;
$('speed').onchange=()=>{ if(playTimer){stopPlay(); startPlay();} };
$('prev').onclick=()=>{ stopPlay(); loadTick(curIdx-1); };
$('next').onclick=()=>{ stopPlay(); loadTick(curIdx+1); };
$('first').onclick=()=>{ stopPlay(); loadTick(0); };
$('last').onclick=()=>{ stopPlay(); loadTick(nTicks-1); };
$('slider').oninput=e=>{ stopPlay(); $('tickmeta').textContent=`tick ${parseInt(e.target.value)+1} / ${nTicks}`; };
$('slider').onchange=e=>loadTick(parseInt(e.target.value));

async function pickDate(d){
  stopPlay(); curDate=d;
  const meta=DATES.find(x=>x.date===d);
  nTicks=meta?meta.n_ticks:0;
  $('slider').max=Math.max(0,nTicks-1);
  await loadTick(nTicks-1);   // default to end of day
}
$('date').onchange=e=>pickDate(e.target.value);

async function init(){
  const r=await fetch('/api/dates'); const j=await r.json();
  DATES=j.dates||[];
  $('date').innerHTML=DATES.map(d=>`<option value="${d.date}">${d.date} (${d.n_ticks} ticks, ${d.first}–${d.last}Z)</option>`).join('');
  if(DATES.length){ $('date').value=DATES[DATES.length-1].date; await pickDate(DATES[DATES.length-1].date); }
  else $('status').textContent='no data in data/history/';
}
init();
</script>
</body>
</html>"""


@app.route("/")
def index():
    return render_template_string(HTML)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8100)
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args()
    print(f"Replayer running at http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, debug=False, threaded=True)
