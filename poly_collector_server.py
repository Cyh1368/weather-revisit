#!/usr/bin/env python3
"""Flask dashboard for poly_collector.py — reads CSVs from data/. Port 8098."""
import argparse, csv, datetime, os
from flask import Flask, jsonify, Response

HERE    = os.path.dirname(os.path.abspath(__file__))
DATADIR = os.path.join(HERE, "data")
app     = Flask(__name__)

def today_str():
    return datetime.datetime.utcnow().strftime("%Y-%m-%d")

def read_csv_tail(kind, date_str, n=500, block=4_000_000):
    """Parse only the last ``block`` bytes of a (possibly huge) CSV.

    poly_prices_*.csv grows past 150 MB/day; parsing the whole file per request
    pins ~200 MB resident and thrashes the 2 GB box. Keep the header, seek to the
    end, and parse just the tail.
    """
    path = os.path.join(DATADIR, f"poly_{kind}_{date_str}.csv")
    if not os.path.exists(path):
        return [], []
    try:
        with open(path, newline="") as f:
            header = f.readline()
            if not header:
                return [], []
            cols = header.rstrip("\n").split(",")
            size = os.path.getsize(path)
            if size > block:
                f.seek(size - block)
                f.readline()                    # discard partial line
            rows = list(csv.DictReader(f, fieldnames=cols))
        return cols, rows[-n:]
    except Exception:
        return [], []

@app.get("/api/state")
def api_state():
    ds = today_str()

    # Latest signals — one row per (ts, market); keep only the latest ts
    _, sig_rows = read_csv_tail("signals", ds, n=2000)
    _, price_rows = read_csv_tail("prices", ds, n=2000)
    _, metar_rows = read_csv_tail("metar", ds, n=500)

    # Latest tick timestamp
    last_ts = sig_rows[-1]["ts_utc"] if sig_rows else (price_rows[-1]["ts_utc"] if price_rows else None)

    # Latest signal per market (most recent ts wins)
    latest_sig = {}
    for r in sig_rows:
        latest_sig[r["condition_id"]] = r

    # Latest metar per station
    latest_metar = {}
    for r in metar_rows:
        latest_metar[r["icao"]] = r

    # Stats
    signals = list(latest_sig.values())
    trade_signals = [s for s in signals if float(s.get("gap") or 99) <= 1 and s.get("is_locked","0") == "0"]
    locked = [s for s in signals if s.get("is_locked","0") == "1"]

    # Unique markets from prices
    latest_price = {}
    for r in price_rows:
        latest_price[r["condition_id"]] = r
    n_markets = len(latest_price)

    return jsonify({
        "ts": last_ts,
        "date": ds,
        "n_markets": n_markets,
        "n_signals": len(signals),
        "n_trade_signals": len(trade_signals),
        "n_locked": len(locked),
        "n_stations": len(latest_metar),
        "signals": signals,
        "metars": list(latest_metar.values()),
        "trade_signals": trade_signals,
    })

PAGE = r"""<!doctype html><html><head><meta charset=utf-8>
<title>poly-weather-collector</title>
<style>
body{font-family:ui-monospace,Menlo,monospace;margin:18px;background:#0d1117;color:#c9d1d9;font-size:13px}
h1{margin:0 0 10px}h2{color:#58a6ff;margin:18px 0 6px}
table{border-collapse:collapse;width:100%;margin-bottom:8px}
th,td{border:1px solid #30363d;padding:3px 8px;text-align:left}
th{background:#161b22;color:#8b949e}
.kpi{display:inline-block;background:#161b22;border:1px solid #30363d;padding:8px 14px;margin:4px 8px 4px 0;border-radius:6px}
.big{font-size:18px;color:#58a6ff}.pos{color:#3fb950}.neg{color:#f85149}.warn{color:#d29922}
#stale{color:#f85149;font-weight:bold;display:none}
tr.hot td{background:#0f2417}tr.lock td{background:#26203a}
</style></head><body>
<h1>📡 poly-weather-collector <span id=stale>● STALE</span></h1>
<div id=kpis></div>

<h2>Trade signals (gap ≤ 1, not locked)</h2>
<table id=tsig></table>

<h2>All signals (threshold markets)</h2>
<table id=sig></table>

<h2>METAR — latest per station</h2>
<table id=met></table>

<script>
const esc=x=>(x===null||x===undefined||x==="")?"—":String(x).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
function tbl(id,head,rows){
  const h="<tr>"+head.map(c=>`<th>${c}</th>`).join("")+"</tr>";
  const b=rows.length?rows.map(r=>`<tr class="${r._cls||''}">`+r.cells.map(c=>`<td>${c}</td>`).join("")+"</tr>").join("")
                     :`<tr><td colspan=${head.length} style="color:#8b949e"><i>none</i></td></tr>`;
  document.getElementById(id).innerHTML=h+b;
}
async function poll(){
  try{
    const s=await(await fetch("/api/state",{cache:"no-store"})).json();
    const age=s.ts?(Date.now()-new Date(s.ts).getTime())/1000:999;
    document.getElementById("stale").style.display=age>120?"inline":"none";

    document.getElementById("kpis").innerHTML=[
      `markets <span class=big>${esc(s.n_markets)}</span>`,
      `signal rows <span class=big>${esc(s.n_signals)}</span>`,
      `<span class="pos">trade signals</span> <span class="big pos">${esc(s.n_trade_signals)}</span>`,
      `locked <span class=big>${esc(s.n_locked)}</span>`,
      `stations <span class=big>${esc(s.n_stations)}</span>`,
      `updated <small>${esc(s.ts)}</small>`,
    ].map(k=>`<div class=kpi>${k}</div>`).join("");

    const sigHead=["city/date","station","H/L","bucket","thr","extreme","gap","locked","yes","no","yes_bid","yes_ask","mins_close"];
    function sigRow(r,hot){
      const locked=r.is_locked==="1";
      const gap=parseFloat(r.gap)||0;
      const cls=locked?"lock":hot?"hot":"";
      return{_cls:cls,cells:[
        esc(r.event_title.replace(/^(Highest|Lowest) temperature in /,"").replace(/ on .+/,"")+
            " "+esc(r.event_date)),
        esc(r.icao),
        r.is_highest==="1"?"HIGH":"LOW",
        esc(r.bucket_type),
        esc(r.threshold)+"°"+esc(r.unit),
        esc(r.current_extreme)+"°"+esc(r.unit),
        `<span class="${gap<=1&&!locked?'pos':gap<=3?'warn':''}">${esc(r.gap)}</span>`,
        locked?`<span class=pos>YES</span>`:"no",
        esc(r.yes_price),esc(r.no_price),
        esc(r.clob_yes_bid),esc(r.clob_yes_ask),
        esc(r.mins_to_close),
      ]};
    }

    tbl("tsig",sigHead,(s.trade_signals||[]).map(r=>sigRow(r,true)));

    const allSigs=(s.signals||[]).slice().sort((a,b)=>parseFloat(a.gap||99)-parseFloat(b.gap||99));
    tbl("sig",sigHead,allSigs.slice(0,60).map(r=>sigRow(r,false)));

    tbl("met",["station","obs_ts","temp_c","temp_f","day_max_c","day_max_f","day_min_c","day_min_f","#obs"],
      (s.metars||[]).sort((a,b)=>a.icao.localeCompare(b.icao)).map(r=>({cells:[
        esc(r.icao),esc((r.obs_ts_utc||"").slice(11,16))+"Z",
        esc(r.temp_c),esc(r.temp_f),
        esc(r.day_max_c),esc(r.day_max_f),
        esc(r.day_min_c),esc(r.day_min_f),
        esc(r.n_obs_today),
      ]})));
  }catch(e){document.getElementById("stale").style.display="inline";}
}
poll();setInterval(poll,15000);
</script></body></html>"""

@app.get("/")
def index(): return Response(PAGE, mimetype="text/html")

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8098)
    a = ap.parse_args()
    print(f"poly collector dashboard: http://localhost:{a.port}", flush=True)
    app.run(host="0.0.0.0", port=a.port, threaded=True)
