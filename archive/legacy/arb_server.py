#!/usr/bin/env python3
"""Flask dashboard for arb_scanner.py.  python3 arb_server.py [--port 8098]"""
import argparse, json, os
from flask import Flask, jsonify, Response

HERE  = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "arb_state.json")
LOG   = os.path.join(HERE, "arb_log.jsonl")

app = Flask(__name__)

def load_state():
    try:
        with open(STATE) as f: return json.load(f)
    except Exception:
        return {}

def load_log_tail(n=200):
    try:
        with open(LOG) as f: lines = f.readlines()
        return [json.loads(l) for l in lines[-n:] if l.strip()]
    except Exception:
        return []

@app.get("/api/state")
def api_state():
    s = load_state()
    s["_log"] = load_log_tail(300)
    return jsonify(s)

PAGE = r"""<!doctype html><html><head><meta charset=utf-8>
<title>arb scanner</title>
<style>
body{font-family:ui-monospace,Menlo,monospace;margin:18px;background:#0d1117;color:#c9d1d9;font-size:13px}
h1{margin:0 0 10px} h2{color:#58a6ff;margin:18px 0 6px}
table{border-collapse:collapse;width:100%;margin-bottom:8px}
th,td{border:1px solid #30363d;padding:3px 8px;text-align:left}
th{background:#161b22;color:#8b949e}
.kpi{display:inline-block;background:#161b22;border:1px solid #30363d;padding:8px 14px;margin:4px 8px 4px 0;border-radius:6px}
.big{font-size:18px;color:#58a6ff}
.err{color:#f85149} .pos{color:#3fb950} .neg{color:#f85149}
#stale{color:#f85149;font-weight:bold;display:none}
tr.arb td{background:#0f2417}
/* history heatmap */
.cell{display:inline-block;width:10px;height:16px;border-radius:2px;margin:1px;vertical-align:middle;cursor:default}
.cell-arb{background:#3fb950} .cell-edge{background:#d29922} .cell-none{background:#21262d}
</style></head><body>
<h1>📊 arb scanner <span id=stale>● STALE</span></h1>
<div id=kpis></div>

<h2>Current opportunities</h2>
<table id=cur></table>

<h2>History — opportunity presence per scan (green = arb found)</h2>
<div id=hist></div>

<h2>Log (latest 50 scans)</h2>
<table id=log></table>

<script>
const esc = x => x==null ? "—" : String(x).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
function tbl(id, head, rows){
  const h = "<tr>"+head.map(c=>`<th>${c}</th>`).join("")+"</tr>";
  const b = rows.length ? rows.map(r=>`<tr class="${r._cls||''}">`+r.cells.map(c=>`<td>${c}</td>`).join("")+"</tr>").join("")
                        : `<tr><td colspan=${head.length} style="color:#8b949e"><i>none</i></td></tr>`;
  document.getElementById(id).innerHTML = h+b;
}

function parseSeries(series){
  let s = series.replace(/^KXHIGHT/,"H:").replace(/^KXLOWT/,"L:").replace(/^KXHIGH/,"H:").replace(/^KXLOW/,"L:");
  const type = s.startsWith("H:")?"HIGH":"LOW";
  return {city: s.slice(2), type};
}

let _lastScan = 0;
async function poll(){
  try{
    const r = await fetch("/api/state",{cache:"no-store"});
    const s = await r.json();
    // stale if last scan timestamp is >60s old (scanner runs every 10s, allow 6x margin)
    const age = s.ts ? (Date.now() - new Date(s.ts).getTime()) / 1000 : 0;
    document.getElementById("stale").style.display = age > 60 ? "inline" : "none";

    const opps = s.opps || [];
    document.getElementById("kpis").innerHTML = [
      `mode <span class="big ${s.mode==='LIVE'?'pos':''}"> ${esc(s.mode)}</span>`,
      `scan <span class=big>#${esc(s.scan)}</span>`,
      `markets <span class=big>${esc(s.markets)}</span> <small style="color:#8b949e">across ${esc(s.n_series||'?')} series</small>`,
      (()=>{ const tradeable = opps.filter(o=>o.net_c > (s.min_net_c||5));
        return `arbs (net>${esc(s.min_net_c)}¢) <span class="big ${tradeable.length>0?'pos':''}">` + tradeable.length + `</span> <small style="color:#8b949e">(${opps.length} gross)</small>`; })(),
      `traded this session <span class=big>${esc(s.trades_session||0)}</span>`,
      `interval <span class=big>${esc(s.interval_s)}s</span>`,
      `updated <small>${esc(s.ts)}</small>`,
    ].map(k=>`<div class=kpi>${k}</div>`).join("")
      + (s.error ? `<div class="kpi err">ERROR: ${esc(s.error)}</div>` : "");

    // Current opportunities table
    const curRows = opps.map(o => {
      const {city, type} = parseSeries(o.series);
      const netCls = o.net_c > 0 ? "pos" : "neg";
      const arb = `<span class=pos>${o.type} +${o.arb_c}¢ gross</span>`
        + ` − <span style="color:#8b949e">${o.fees_c}¢ fees</span>`
        + ` = <span class="${netCls}">${o.net_c > 0 ? '+' : ''}${o.net_c}¢ net</span>`;
      const action = o.type==="BUY_ALL"
        ? `buy each at ask → pay ${o.sum_ask}¢, collect 100¢`
        : `sell each at bid → collect ${o.sum_bid}¢, pay 100¢`;
      const legs = o.contracts.map(c=> {
        const price = o.type==="BUY_ALL" ? c.ask+"¢" : c.bid+"¢";
        const size  = o.type==="BUY_ALL" ? c.ask_size : c.bid_size;
        return `${esc(c.ticker.split("-").pop())} ${price}×${size}`;
      }).join(" | ");
      return {_cls:"arb", cells:[esc(o.series), esc(o.date_code), esc(city), esc(type),
        arb, esc(action), `<small>${esc(legs)}</small>`]};
    });
    tbl("cur", ["series","date","city","type","arb","action","legs"], curRows);

    // History heatmap — last 60 scans, grey=none, yellow=gross arb but net<=0, green=net>0
    const log = s._log || [];
    const recent = log.slice(-60);
    const histEl = document.getElementById("hist");
    histEl.innerHTML = recent.map(entry => {
      const opps = entry.opps || [];
      const hasGross = opps.length > 0;
      const hasNet   = opps.some(o => o.net_c > 0);
      const cls = hasNet ? "cell-arb" : hasGross ? "cell-edge" : "cell-none";
      const tip = hasGross
        ? `scan #${entry.scan} ${entry.ts}\n` + opps.map(o=>`${o.series}/${o.date_code} ${o.type} gross=${o.arb_c}c net=${o.net_c}c`).join("\n")
        : `scan #${entry.scan} ${entry.ts}\nnone`;
      return `<span class="cell ${cls}" title="${tip.replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;')}"></span>`;
    }).join("") + `<span style="color:#8b949e;font-size:11px;margin-left:6px">${recent.length} scans</span>`;

    // Log table (latest 50)
    const logRows = [...log].reverse().slice(0,50).map(entry => {
      const arbs = entry.opps || [];
      const topStr = arbs.length
        ? arbs.map(o=>{
            const netCls = o.net_c > 0 ? "pos" : "neg";
            return `${o.series}/${o.date_code} ${o.type} +${o.arb_c}¢ − ${o.fees_c}¢ = <span class="${netCls}">${o.net_c > 0?'+':''}${o.net_c}¢</span>`;
          }).join(", ")
        : `<span style="color:#8b949e">—</span>`;
      return {cells:[esc(entry.ts), esc(entry.scan), esc(entry.markets), esc(arbs.length), topStr,
        entry.error ? `<span class=err>${esc(entry.error)}</span>` : "—"]};
    });
    tbl("log", ["time","scan#","markets","n_arbs","opportunities","error"], logRows);

  } catch(e){
    document.getElementById("stale").style.display="inline";
  }
}
poll(); setInterval(poll, 5000);
</script></body></html>"""

@app.get("/")
def index():
    return Response(PAGE, mimetype="text/html")

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--port", type=int, default=8098)
    args = ap.parse_args()
    print(f"arb server: http://localhost:{args.port}", flush=True)
    app.run(host="0.0.0.0", port=args.port, threaded=True)
