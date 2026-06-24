#!/usr/bin/env python3
"""Flask status dashboard for weather_trader.py.

Serves a JSON API (/api/state) and a single-page UI that polls it with fetch()
and updates the DOM in place — no full-page refresh / flicker.
  python3 status_server.py [--port 8097]
Then open http://localhost:8097
"""
import argparse, json, os
from flask import Flask, jsonify, Response

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state.json")
TRADES = os.path.join(HERE, "trades.json")

app = Flask(__name__)

def load(path, default):
    try:
        with open(path) as f: return json.load(f)
    except Exception:
        return default

@app.get("/api/state")
def api_state():
    st = load(STATE, {})
    trades = list(load(TRADES, {}).values())
    settled = [t for t in trades if t.get("settled")]
    st["_trades"] = trades
    st["_pnl_cents"] = round(sum(t.get("pnl_cents", 0) for t in settled), 3)
    st["_n_settled"] = len(settled)
    st["_n_open"] = len([t for t in trades if not t.get("settled")])
    return jsonify(st)

PAGE = """<!doctype html><html><head><meta charset=utf-8>
<title>weather-trader status</title>
<style>
body{font-family:ui-monospace,Menlo,monospace;margin:18px;background:#0d1117;color:#c9d1d9;font-size:13px}
h1{margin:0 0 10px} h2{color:#58a6ff;margin:18px 0 6px}
table{border-collapse:collapse;width:100%;margin-bottom:8px}
th,td{border:1px solid #30363d;padding:3px 7px;text-align:left}
th{background:#161b22;color:#8b949e} tr.win td{background:#0f2417} tr.loss td{background:#2d1316}
tr.fire td{background:#1c2a3a}
.kpi{display:inline-block;background:#161b22;border:1px solid #30363d;padding:8px 14px;margin:4px 8px 4px 0;border-radius:6px}
.big{font-size:18px;color:#58a6ff} .mode{color:#f0883e} .err{color:#f85149}
#stale{color:#f85149;font-weight:bold;display:none}
</style></head><body>
<h1>🌡️ weather-trader <span id=stale>● POLL STALLED</span></h1>
<div id=kpis></div>
<h2>Stations (latest obs)</h2><table id=sta></table>
<h2>Locked / candidate contracts</h2><table id=lk></table>
<h2 id=trhdr>Trades</h2><table id=tr></table>
<script>
const esc = x => (x===null||x===undefined) ? "—" : String(x)
  .replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
function tbl(id, head, rows){
  const h = "<tr>"+head.map(c=>`<th>${c}</th>`).join("")+"</tr>";
  const b = rows.length ? rows.map(r=>`<tr class="${r._cls||''}">`+r.cells.map(c=>`<td>${c}</td>`).join("")+"</tr>").join("")
                        : `<tr><td colspan=${head.length}><i>none</i></td></tr>`;
  document.getElementById(id).innerHTML = h+b;
}
async function poll(){
  try{
    const r = await fetch("/api/state",{cache:"no-store"});
    const s = await r.json();
    document.getElementById("stale").style.display="none";
    const mon = s.monitored||[], locked = mon.filter(m=>m.lock);
    const trades = s._trades||[];
    document.getElementById("kpis").innerHTML = [
      `mode <span class="big mode">${esc(s.mode)}</span>`,
      `last tick <span class=big>#${esc(s.tick)}</span><br><small>${esc(s.updated)}</small>`,
      `balance <span class=big>$${esc(s.balance_dollars)}</span>`,
      `realized P&L <span class=big>${(s._pnl_cents>=0?'+':'')+ (s._pnl_cents||0)}¢</span> <small>(${s._n_settled||0} settled)</small>`,
      `open trades <span class=big>${s._n_open||0}</span>`,
      `monitoring <span class=big>${mon.length}</span> mkts (${locked.length} locked)`,
      `params <small>${esc(JSON.stringify(s.params||{}))}</small>`,
    ].map(k=>`<div class=kpi>${k}</div>`).join("")
      + ((s.errors&&s.errors.length)?`<div class="kpi err">ERRORS: ${esc(JSON.stringify(s.errors))}</div>`:"");
    tbl("sta", ["series","stn","kind","date","running ext","latest","#obs","ob age"],
      (s.stations||[]).map(x=>({cells:[x.series,x.station,x.kind,x.date,x.ext+"°",x.latest_F+"°",x.n_obs,x.latest_ob_age_min+"m"]})));
    tbl("lk", ["ticker","bucket","obs ext","lock","margin°","bid/ask","buy@","net¢","decision","reason"],
      locked.map(m=>({_cls:(m.decision==="TRADE"?"fire":""),
        cells:[esc(m.ticker),esc(m.sub),esc(m.obs_ext),esc(m.lock),esc(m.margin),
          esc(m.yes_bid)+"/"+esc(m.yes_ask),esc(m.buy_price),esc(m.net_c),
          `<b>${esc(m.decision)}</b>`,esc(m.reason)]})));
    document.getElementById("trhdr").textContent = `Trades (${trades.length})`;
    trades.sort((a,b)=>(b.intended_ts||"").localeCompare(a.intended_ts||""));
    tbl("tr", ["ticker","bucket","mode","side","price¢","edge¢","net¢","status","lock","margin°","result","pnl¢","time"],
      trades.map(t=>({_cls:(t.settled?(t.won?"win":"loss"):""),
        cells:[esc(t.ticker),esc(t.sub),esc(t.mode),esc(t.own_side),esc(t.price_cents),
          esc(t.edge_cents),esc(t.net_cents_est),esc(t.status),esc(t.lock_type),esc(t.margin_F),
          esc(t.result),esc(t.pnl_cents),esc(t.intended_ts)]})));
  }catch(e){ document.getElementById("stale").style.display="inline"; }
}
poll(); setInterval(poll, 5000);
</script></body></html>"""

@app.get("/")
def index():
    return Response(PAGE, mimetype="text/html")

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--port", type=int, default=8097)
    args = ap.parse_args()
    print(f"status server (Flask): http://localhost:{args.port}", flush=True)
    app.run(host="0.0.0.0", port=args.port, threaded=True)
