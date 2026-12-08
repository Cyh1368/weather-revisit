#!/usr/bin/env python3
"""Replayer — reconstruct the live dashboard EXACTLY as it was at a past tick T.

Rather than re-implement the dashboard (the old replayer drifted badly: no ensemble,
no peak-time model, no surfaced-opportunity sweep, no model-vs-market table), this
reuses ``live_dashboard.build_payload`` itself.  We rebuild ``live_dashboard.STATE``
from the day's persisted CSVs clamped to ``ts <= T`` and call ``build_payload(now=T)``
so the forecast, Monte-Carlo high-distribution, surfaced-opps sweep, charts and
model-markets are computed by the *same code path* the live dashboard runs — only the
clock and the observations are rolled back.  No look-ahead: every series is filtered to
``ts <= T`` and prices use the latest snapshot tick at or before T.

The frontend is the dashboard's own HTML/JS, served verbatim with a replay control bar
(time slider + transport) injected and a ``fetch`` shim that appends ``at=<epoch>`` to
every ``/api/data`` call, so the tables / charts / sliders render identically.

Ensemble and present-weather are replayed from the live archives
(data/replay/ensemble_history/*.jsonl and data/replay/wx_history/*.jsonl — the record
active at T is loaded, so the overlay / peak pin / wx levers match what the live model
saw).  Days before the archives existed (ensemble < 2026-06-30, wx < 2026-07-02) fall
back to the dashboard's own empty-state behaviour: static peak prior, dry-day fit.

Run:  scripts/replay_day.sh YYYY-MM-DD    ->  http://localhost:8100
Data: data/replay/{prices,temp5min,metar,sixmax,forecasts}_<DATE>.csv
      data/replay/{ensemble,wx}_history/*.jsonl
"""
import os, csv, glob, bisect, datetime, io, json
from datetime import timezone
from zoneinfo import ZoneInfo
from flask import Flask, request, jsonify, Response

import live_dashboard as L          # reuse the real dashboard's compute + frontend
import asos_temp                    # noqa: F401

UTC = timezone.utc
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATADIR = os.path.join(HERE, "data", "replay")
PORT = 8100

app = Flask(__name__)                # own app; reuses L.build_payload for compute


# ── byte-indexed reader over the big per-minute price log ────────────────────
class TickFile:
    """Append-only CSV where all rows of one tick share the leading ts_utc and are
    contiguous.  We index byte spans per tick so a query reads only the needed tick."""

    def __init__(self, path):
        self.path = path
        self.tick_ts = []            # ascending aware datetimes
        self.spans = []              # (start_byte, end_byte) parallel to tick_ts
        with open(path, "rb") as f:
            self.header = f.readline()
            cur, start = None, f.tell()
            while True:
                pos = f.tell()
                line = f.readline()
                if not line:
                    if cur is not None:
                        self.tick_ts.append(self._dt(cur)); self.spans.append((start, pos))
                    break
                ts = line.split(b",", 1)[0]
                if ts != cur:
                    if cur is not None:
                        self.tick_ts.append(self._dt(cur)); self.spans.append((start, pos))
                    cur, start = ts, pos

    @staticmethod
    def _dt(b):
        return datetime.datetime.fromisoformat(b.decode())

    def rows_at_or_before(self, when):
        i = bisect.bisect_right(self.tick_ts, when) - 1
        if i < 0:
            return []
        s, e = self.spans[i]
        with open(self.path, "rb") as f:
            f.seek(s)
            block = f.read(e - s)
        text = self.header.decode() + block.decode()
        return list(csv.DictReader(io.StringIO(text)))


# ── small full-load series (temp5min / metar / sixmax) ───────────────────────
def _ep(iso):
    return datetime.datetime.fromisoformat(iso).timestamp()


def _load_small():
    """Return (TEMP5, METAR, SIX) as time-sorted lists for clamping by <= T.
      TEMP5 : (ts, icao, temp5_f)             keyed later by minute(ts)
      METAR : (log_ts, icao, obs_ts, temp_f)  gated by log_ts, keyed by minute(obs_ts)
      SIX   : (ts, icao, six_c)               gated + keyed by ts
    """
    temp5, metar, six, fcast = [], [], [], {}
    # Recover the peak-time PIN the live model actually used each minute (it was driven
    # by the ensemble, which wasn't persisted).  forecasts_<date>.csv logs peak_time_utc
    # per station per minute; we convert it to a local wall-clock minute and use it as
    # the default peak pin so the predicted-high table / charts / sweep match what was
    # shown.  A user drag (peak= in the URL) still overrides it.
    pf = os.path.join(DATADIR, f"forecasts_{DATE}.csv")
    if os.path.exists(pf):
        for r in csv.DictReader(open(pf)):
            pk = r.get("peak_time_utc") or ""
            ic = r.get("icao", "")
            if len(pk) < 16 or ic not in L.ICAO_TO_TZ:
                continue
            try:
                logt = _ep(r["ts_utc"])
                loc = datetime.datetime.fromisoformat(pk).astimezone(ZoneInfo(L.ICAO_TO_TZ[ic]))
            except (ValueError, KeyError):
                continue
            fcast.setdefault(ic, []).append((logt, loc.hour * 60 + loc.minute))
    for ic in fcast:
        fcast[ic].sort()
    p = os.path.join(DATADIR, f"temp5min_{DATE}.csv")
    if os.path.exists(p):
        for r in csv.DictReader(open(p)):
            try: temp5.append((_ep(r["ts_utc"]), r["icao"], float(r["temp5_f"])))
            except (ValueError, KeyError): continue
    p = os.path.join(DATADIR, f"metar_{DATE}.csv")
    if os.path.exists(p):
        for r in csv.DictReader(open(p)):
            try: metar.append((_ep(r["ts_utc"]), r["icao"], _ep(r["obs_ts_utc"]), float(r["temp_f"])))
            except (ValueError, KeyError): continue
    p = os.path.join(DATADIR, f"sixmax_{DATE}.csv")
    if os.path.exists(p):
        for r in csv.DictReader(open(p)):
            try: six.append((_ep(r["ts_utc"]), r["icao"], float(r["six_c"])))
            except (ValueError, KeyError): continue
    temp5.sort(); metar.sort(); six.sort()
    return temp5, metar, six, fcast


def _load_jsonl_series(subdir, key):
    """Time-sorted [(ts, payload)] from every data/replay/<subdir>/*.jsonl line.
    The live dashboard archives one line per genuinely NEW set (deduped), so files
    are a handful of lines/day — full load is fine.  Stage the previous UTC day's
    file too (replay_day.sh does): the set active at local-day start was usually
    archived the previous UTC day."""
    out = []
    d = os.path.join(DATADIR, subdir)
    for p in sorted(glob.glob(os.path.join(d, "*.jsonl"))):
        with open(p) as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                    out.append((_ep(rec["ts_utc"]), rec[key]))
                except (ValueError, KeyError):
                    continue
    out.sort(key=lambda r: r[0])
    return [t for t, _ in out], [v for _, v in out]


def _at_or_before(ts_list, vals, T):
    """Latest archived payload at or before T (no look-ahead), or (None, {})."""
    i = bisect.bisect_right(ts_list, T) - 1
    return (ts_list[i], vals[i]) if i >= 0 else (None, {})


def recovered_peaks(Tdt):
    """The peak pin the live model used at the latest minute <= T, per station."""
    T = Tdt.timestamp()
    out = {}
    for ic, rows in FCAST.items():
        i = bisect.bisect_right([t for t, _ in rows], T) - 1
        if i >= 0:
            out[ic] = rows[i][1]
    return out


def load_state_at(Tdt):
    """Rebuild live_dashboard.STATE from the day's data clamped to ts <= Tdt."""
    T = Tdt.timestamp()
    with L.LOCK:
        for ic in L.STATIONS:
            L.STATE["raw"][ic] = {}
            L.STATE["metar"][ic] = {}
            L.STATE["sixmax"][ic] = {}
        # ensemble + present weather: the archived set the live model had at T
        # (empty for days before the archives existed -> dashboard's own fallbacks)
        ens_ts, ens = _at_or_before(ENS_TS, ENS_VALS, T)
        L.STATE["ensemble"] = ens or {}
        wx_ts, wx = _at_or_before(WX_TS, WX_VALS, T)
        L.STATE["wx"] = wx or {}
        for ts, ic, v in TEMP5:
            if ts > T: break
            if ic in L.STATE["raw"]:
                L.STATE["raw"][ic][L._minute(ts)] = v
        for logts, ic, obsts, v in METAR:
            if logts > T: break        # only obs the dashboard had *received* by T
            if ic in L.STATE["metar"]:
                L.STATE["metar"][ic][L._minute(obsts)] = v
        for ts, ic, c in SIX:
            if ts > T: break
            if ic in L.STATE["sixmax"]:
                L.STATE["sixmax"][ic][ts] = c
        L.STATE["prices"] = PRICES.rows_at_or_before(Tdt)
        L.STATE["last_madis"] = L.STATE["last_metar"] = T
        L.STATE["last_sixmax"] = L.STATE["last_prices"] = T
        L.STATE["last_ensemble"] = ens_ts
        L.STATE["errors"] = []


# ── routes (override the live app's /api/data and / for replay) ──────────────
def _parse_args():
    """win= / peak= / only= parsed exactly as live_dashboard.api_data."""
    def ep(x):
        try: return float(x)
        except (TypeError, ValueError): return None
    windows = {}
    for part in request.args.get("win", "").split(","):
        if ":" not in part: continue
        ic, rng = part.split(":", 1); a, _, b = rng.partition("-")
        windows[ic] = (ep(a), ep(b))
    peaks = {}
    for part in request.args.get("peak", "").split(","):
        if ":" not in part: continue
        ic, mn = part.split(":", 1)
        try: peaks[ic] = max(0, min(1439, int(float(mn))))
        except (TypeError, ValueError): continue
    only = [s for s in request.args.get("only", "").split(",") if s] or None
    return windows, peaks, only


@app.route("/api/data")
def api_data():
    at = request.args.get("at")
    Tdt = (datetime.datetime.fromtimestamp(float(at), UTC) if at else TICKS_DT[-1])
    if Tdt < TICKS_DT[0]: Tdt = TICKS_DT[0]
    if Tdt > TICKS_DT[-1]: Tdt = TICKS_DT[-1]
    windows, peaks, only = _parse_args()
    # default the peak pin to what the live model used at T (recovered from the
    # forecasts log); an explicit user drag (peaks) overrides per station.
    peaks = {**recovered_peaks(Tdt), **peaks}
    load_state_at(Tdt)
    return jsonify(L.build_payload(windows=windows, peaks=peaks, only=only, now=Tdt))


@app.route("/api/replay_meta")
def api_replay_meta():
    return jsonify({"date": DATE, "n": len(TICKS_DT),
                    "ts": [round(t.timestamp()) for t in TICKS_DT]})


# ── frontend: dashboard HTML + injected replay bar / fetch shim ──────────────
def _build_html():
    default_at = round(TICKS_DT[-1].timestamp())
    bar = (
        '<div id="rp-bar" style="position:sticky;top:0;z-index:999;background:#10212b;'
        'border-bottom:1px solid #2a6;padding:6px 10px;font:12px monospace;color:#cde;'
        'display:flex;gap:8px;align-items:center;flex-wrap:wrap">'
        '<b style="color:#6cf">REPLAY ' + DATE + '</b>'
        '<button id="rp-first">&#9198;</button><button id="rp-prev">&#9664;</button>'
        '<button id="rp-play">&#9654; play</button>'
        '<button id="rp-next">&#9654;</button><button id="rp-last">&#9197;</button>'
        '<select id="rp-speed"><option value="400">1x</option><option value="160">2.5x</option>'
        '<option value="60">6x</option><option value="20">25x</option></select>'
        '<input id="rp-slider" type="range" min="0" max="1" value="1" '
        'style="flex:1;min-width:220px">'
        '<span id="rp-clock" style="color:#fc6"></span></div>'
    )
    prescript = (
        "<script>\n"
        "window.__REPLAY_AT=" + str(default_at) + ";\n"
        "(function(){var of=window.fetch;window.fetch=function(u,o){"
        "try{if(typeof u==='string'&&u.indexOf('/api/data')===0){"
        "u+=(u.indexOf('?')>=0?'&':'?')+'at='+window.__REPLAY_AT;}}catch(e){}"
        "return of(u,o);};})();\n"
        "</script>\n<script>"
    )
    wiring = (
        "<script>\n(async function(){\n"
        " var meta=await (await fetch('/api/replay_meta')).json(); var ts=meta.ts;\n"
        " var sl=document.getElementById('rp-slider'),clk=document.getElementById('rp-clock');\n"
        " sl.min=0; sl.max=ts.length-1; sl.value=ts.length-1;\n"
        " function lbl(i){var d=new Date(ts[i]*1000);"
        "clk.textContent=d.toISOString().slice(0,16).replace('T',' ')+'Z  (tick '+(i+1)+'/'+ts.length+')';}\n"
        " function setIdx(i){i=Math.max(0,Math.min(ts.length-1,i|0));sl.value=i;"
        "window.__REPLAY_AT=ts[i];lbl(i);if(window.refresh)window.refresh(true);}\n"
        " window.__rp_setIdx=setIdx;\n"
        " sl.addEventListener('input',function(){window.__REPLAY_AT=ts[sl.value|0];lbl(sl.value|0);});\n"
        " sl.addEventListener('change',function(){setIdx(sl.value|0);});\n"
        " document.getElementById('rp-first').onclick=function(){setIdx(0);};\n"
        " document.getElementById('rp-prev').onclick=function(){setIdx((sl.value|0)-1);};\n"
        " document.getElementById('rp-next').onclick=function(){setIdx((sl.value|0)+1);};\n"
        " document.getElementById('rp-last').onclick=function(){setIdx(ts.length-1);};\n"
        " var timer=null;\n"
        " document.getElementById('rp-play').onclick=function(){\n"
        "  if(timer){clearInterval(timer);timer=null;this.innerHTML='&#9654; play';return;}\n"
        "  this.innerHTML='&#9208; stop'; var spd=+document.getElementById('rp-speed').value;\n"
        "  timer=setInterval(function(){var i=(sl.value|0)+1;"
        "if(i>ts.length-1){clearInterval(timer);timer=null;"
        "document.getElementById('rp-play').innerHTML='&#9654; play';return;}setIdx(i);},spd);};\n"
        " setIdx(ts.length-1);\n})();\n</script>"
    )
    html = L.HTML
    html = html.replace("</style></head><body>", "</style></head><body>" + bar, 1)
    html = html.replace("<script>", prescript, 1)
    html = html.replace("</script></body></html>", "</script>" + wiring + "</body></html>", 1)
    return html


@app.route("/")
def index():
    return Response(_HTML, mimetype="text/html")


# ── boot ─────────────────────────────────────────────────────────────────────
def _discover_date():
    files = sorted(glob.glob(os.path.join(DATADIR, "prices_*.csv")))
    files = [f for f in files if "poly_" not in os.path.basename(f)]
    if not files:
        raise SystemExit(f"No prices_*.csv in {DATADIR} (download from Lightsail first).")
    return os.path.basename(files[-1])[len("prices_"):-len(".csv")]


DATE = os.environ.get("REPLAY_DATE") or _discover_date()
PRICES = TickFile(os.path.join(DATADIR, f"prices_{DATE}.csv"))
TICKS_DT = PRICES.tick_ts
TEMP5, METAR, SIX, FCAST = _load_small()
ENS_TS, ENS_VALS = _load_jsonl_series("ensemble_history", "ensemble")
WX_TS, WX_VALS = _load_jsonl_series("wx_history", "wx")
_HTML = _build_html()

if __name__ == "__main__":
    print(f"Replayer for {DATE}: {len(TICKS_DT)} ticks "
          f"({TICKS_DT[0]:%H:%M} .. {TICKS_DT[-1]:%H:%M} UTC), "
          f"{len(TEMP5)} temp5 / {len(METAR)} metar / {len(SIX)} sixmax rows, "
          f"{len(ENS_TS)} ensemble / {len(WX_TS)} wx sets.")
    print(f"  http://localhost:{PORT}")
    app.run(host="0.0.0.0", port=PORT, threaded=True)
