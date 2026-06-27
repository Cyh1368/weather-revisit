#!/usr/bin/env python3
"""Flask dashboard for poly_arb_scanner.py — port 8099."""
import argparse, json, os
from flask import Flask, jsonify, Response

HERE  = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "poly_arb_state.json")
LOG   = os.path.join(HERE, "poly_arb_log.jsonl")

app = Flask(__name__)

def load_state():
    try:
        with open(STATE) as f: return json.load(f)
    except Exception:
        return {}

def load_log_tail(n=100):
    try:
        with open(LOG) as f: lines = f.readlines()
        return [json.loads(l) for l in lines[-n:] if l.strip()]
    except Exception:
        return []

@app.get("/api/state")
def api_state():
    s = load_state()
    s["_log"] = load_log_tail(60)
    return jsonify(s)

PAGE = r"""<!doctype html><html><head><meta charset=utf-8>
<title>Polymarket arb scanner</title>
<style>
body{font-family:ui-monospace,Menlo,monospace;margin:18px;background:#0d1117;color:#c9d1d9;font-size:13px}
h1{margin:0 0 10px} h2{color:#58a6ff;margin:18px 0 6px}
table{border-collapse:collapse;width:100%;margin-bottom:8px}
th,td{border:1px solid #30363d;padding:3px 8px;text-align:left}
th{background:#161b22;color:#8b949e}
.kpi{display:inline-block;background:#161b22;border:1px solid #30363d;padding:8px 14px;margin:4px 8px 4px 0;border-radius:6px}
.big{font-size:18px;color:#58a6ff} .pos{color:#3fb950} .neg{color:#f85149} .warn{color:#d29922}
#stale{color:#f85149;font-weight:bold;display:none}
tr.arb td{background:#0f2417}
.cell{display:inline-block;width:10px;height:16px;border-radius:2px;margin:1px;vertical-align:middle;cursor:default}
.cell-arb{background:#3fb950} .cell-edge{background:#d29922} .cell-none{background:#21262d}
.cmp{background:#161b22;border:1px solid #30363d;border-radius:6px;padding:10px 16px;margin:8px 0}
</style></head><body>
<h1>📊 Polymarket arb scanner <span id=stale>● STALE</span></h1>
<div id=kpis></div>

<h2>Kalshi vs Polymarket — live comparison</h2>
<div id=cmp class=cmp></div>

<h2>Current arb opportunities</h2>
<table id=cur></table>

<h2>History (last 60 scans)</h2>
<div id=hist></div>

<h2>Log (last 30 scans)</h2>
<table id=log></table>

<script>
const esc = x => x==null ? "—" : String(x).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
function tbl(id, head, rows){
  const h = "<tr>"+head.map(c=>`<th>${c}</th>`).join("")+"</tr>";
  const b = rows.length ? rows.map(r=>`<tr class="${r._cls||''}">`+r.cells.map(c=>`<td>${c}</td>`).join("")+"</tr>").join("")
                        : `<tr><td colspan=${head.length} style="color:#8b949e"><i>none</i></td></tr>`;
  document.getElementById(id).innerHTML = h+b;
}

async function poll(){
  try{
    const r = await fetch("/api/state",{cache:"no-store"});
    const s = await r.json();
    const age = s.ts ? (Date.now() - new Date(s.ts).getTime())/1000 : 0;
    document.getElementById("stale").style.display = age > 900 ? "inline" : "none";

    const opps = s.opps || [];
    const tradeable = opps.filter(o => o.net_c >= (s.min_net_c||10));

    document.getElementById("kpis").innerHTML = [
      `mode <span class="big ${s.mode==='LIVE'?'pos':''}"> ${esc(s.mode)}</span>`,
      `scan <span class=big>#${esc(s.scan)}</span>`,
      `events <span class=big>${esc(s.n_events)}</span>`,
      `arbs (net≥${esc(s.min_net_c)}¢) <span class="big ${tradeable.length>0?'pos':''}">${tradeable.length}</span><small style="color:#8b949e"> (${opps.length} gross)</small>`,
      `interval <span class=big>${Math.round((s.interval_s||600)/60)}min</span>`,
      `updated <small>${esc(s.ts)}</small>`,
    ].map(k=>`<div class=kpi>${k}</div>`).join("")
      + (s.error ? `<div class="kpi" style="color:#f85149">ERROR: ${esc(s.error)}</div>` : "");

    // Kalshi vs Polymarket comparison
    const k = s.kalshi || {};
    const polyBest = opps.length ? opps[0].net_c : null;
    const kBest = k.best_net_c;
    const winner = polyBest != null && kBest != null
      ? (polyBest > kBest ? '<span class=pos>POLY wins</span>' : '<span class=warn>KALSHI wins</span>')
      : "—";
    document.getElementById("cmp").innerHTML = `
      <b>Polymarket:</b> best net = <span class="${polyBest>0?'pos':'neg'}">${polyBest!=null?polyBest+'¢':'—'}</span>
      &nbsp;|&nbsp;
      <b>Kalshi arb scanner:</b> best net = <span class="${kBest>0?'pos':'neg'}">${kBest!=null?kBest+'¢':'—'}</span>
      &nbsp;→&nbsp; ${winner}
      <br><small style="color:#8b949e">Kalshi scan #${esc(k.scan)} at ${esc(k.ts)} · ${esc(k.n_opps||0)} gross arbs</small>
    `;

    // Current opportunities
    const curRows = opps.slice(0,20).map(o => {
      const netCls = o.net_c > 0 ? "pos" : "neg";
      const arb = `<span class=pos>${o.type} +${o.arb_c}¢</span>`
        + ` − <span style="color:#8b949e">${o.fees_c}¢ (${o.fee_rate_pct}%)</span>`
        + ` = <span class="${netCls}">${o.net_c>0?'+':''}${o.net_c}¢</span>`;
      const topLegs = (o.legs||[]).slice(0,5).map(l=>`${esc(l.question)} ${o.type==='BUY_ALL'?l.ask:l.bid}¢`).join(" | ");
      return {_cls:"arb", cells:[
        `<a href="https://polymarket.com/event/${o.event_id}" target=_blank style="color:#58a6ff">${esc(o.event_title.slice(0,50))}</a>`,
        esc(o.category), esc(o.type), esc(o.n),
        `$${(o.liq_usd||0).toLocaleString()}`, arb,
        `<small>${esc(topLegs)}</small>`
      ]};
    });
    tbl("cur", ["event","category","type","n","liquidity","arb","top legs"], curRows);

    // History heatmap
    const log = s._log || [];
    const histEl = document.getElementById("hist");
    histEl.innerHTML = log.map(entry => {
      const ops = entry.opps || [];
      const hasNet = ops.some(o => o.net_c > 0);
      const hasGross = ops.length > 0;
      const cls = hasNet ? "cell-arb" : hasGross ? "cell-edge" : "cell-none";
      const tip = hasGross
        ? `scan #${entry.scan} ${entry.ts}\n`+ops.slice(0,3).map(o=>`${o.event_title.slice(0,40)} net=${o.net_c}¢`).join("\n")
        : `scan #${entry.scan} ${entry.ts}\nnone`;
      return `<span class="cell ${cls}" title="${tip.replace(/&/g,'&amp;').replace(/"/g,'&quot;')}"></span>`;
    }).join("") + `<span style="color:#8b949e;font-size:11px;margin-left:6px">${log.length} scans</span>`;

    // Log table
    const logRows = [...log].reverse().slice(0,30).map(entry => {
      const ops = entry.opps || [];
      const best = ops[0];
      const bestStr = best
        ? `${best.event_title.slice(0,35)} ${best.type} <span class="${best.net_c>0?'pos':'neg'}">${best.net_c>0?'+':''}${best.net_c}¢ net</span>`
        : `<span style="color:#8b949e">—</span>`;
      const k = entry.kalshi || {};
      const vs = k.best_net_c != null ? `kalshi=${k.best_net_c}¢` : "—";
      return {cells:[esc(entry.ts), esc(entry.scan), esc(entry.n_events), esc(ops.length), bestStr, vs,
        entry.error ? `<span style="color:#f85149">${esc(entry.error)}</span>` : "—"]};
    });
    tbl("log", ["time","scan#","events","n_arbs","best opportunity","vs kalshi","error"], logRows);

  } catch(e){
    document.getElementById("stale").style.display="inline";
  }
}
poll(); setInterval(poll, 15000);
</script></body></html>"""

@app.get("/")
def index():
    return Response(PAGE, mimetype="text/html")

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--port", type=int, default=8099)
    args = ap.parse_args()
    print(f"poly arb server: http://localhost:{args.port}", flush=True)
    app.run(host="0.0.0.0", port=args.port, threaded=True)
