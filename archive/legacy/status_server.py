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
th{background:#161b22;color:#8b949e;cursor:pointer;white-space:nowrap;user-select:none}
th:hover{color:#c9d1d9} th.sort-asc::after{content:" ▲"} th.sort-desc::after{content:" ▼"}
tr.win td{background:#0f2417} tr.loss td{background:#2d1316}
tr.fire td{background:#1c2a3a} tr.locked td{background:#1a1f2e}
.kpi{display:inline-block;background:#161b22;border:1px solid #30363d;padding:8px 14px;margin:4px 8px 4px 0;border-radius:6px}
.big{font-size:18px;color:#58a6ff} .mode{color:#f0883e} .err{color:#f85149}
#stale{color:#f85149;font-weight:bold;display:none}
.filters{background:#161b22;border:1px solid #30363d;border-radius:6px;padding:8px 14px;margin:8px 0 10px;
  display:flex;flex-wrap:wrap;align-items:center;gap:16px}
.fgroup{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.fgroup span{color:#8b949e;font-size:11px;text-transform:uppercase;letter-spacing:.05em;white-space:nowrap}
.chip{display:inline-block;padding:2px 8px;border-radius:4px;border:1px solid #30363d;
  cursor:pointer;user-select:none;background:#0d1117;font-size:12px}
.chip.on{background:#1f4a8a;border-color:#58a6ff;color:#c9d1d9}
#mktcount{color:#8b949e;font-size:12px;margin-left:auto}
</style></head><body>
<h1>🌡️ weather-trader <span id=stale>● POLL STALLED</span></h1>
<div id=kpis></div>
<h2>Stations (latest obs)</h2><table id=sta></table>
<h2>All monitored contracts</h2>
<div class=filters>
  <div class=fgroup><span>Type:</span><div id=f-type style="display:flex;gap:4px"></div></div>
  <div class=fgroup><span>Location:</span><div id=f-loc style="display:flex;gap:4px;flex-wrap:wrap"></div></div>
  <div class=fgroup><span>Status:</span><div id=f-status style="display:flex;gap:4px"></div></div>
  <span id=mktcount></span>
</div>
<table id=lk></table>
<h2 id=trhdr>Trades</h2><table id=tr></table>
<script>
const esc = x => (x===null||x===undefined) ? "—" : String(x)
  .replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
function deg(v){
  if(v===null||v===undefined||v==="") return "—";
  const n = Number(v);
  if(!Number.isFinite(n)) return esc(v);
  let t = (n-20)/(100-20);
  t = Math.max(0, Math.min(1, t));
  const hue = 210*(1-t);
  return `<span style="color:hsl(${hue},85%,66%);font-weight:600">${n}°</span>`;
}
const degText = s => (s===null||s===undefined) ? "—"
  : esc(String(s)).replace(/(-?\\d+)\\s*°/g, (_,d)=>deg(d));

// sortable table: cols = [{label, sortVal: row=>val}]
const lkSort = {col: 0, dir: 1};  // default: sort by ticker asc
function sortTbl(id, cols, rows, sortState){
  const {col, dir} = sortState;
  const sorted = [...rows].sort((a,b)=>{
    const av = cols[col].sortVal(a), bv = cols[col].sortVal(b);
    if(av===null||av===undefined) return 1;
    if(bv===null||bv===undefined) return -1;
    return (av<bv?-1:av>bv?1:0)*dir;
  });
  const h = "<tr>"+cols.map((c,i)=>{
    const cls = i===col?(dir===1?"sort-asc":"sort-desc"):"";
    return `<th class="${cls}" data-col="${i}">${c.label}</th>`;
  }).join("")+"</tr>";
  const b = sorted.length
    ? sorted.map(r=>`<tr class="${r._cls||''}">`+r.cells.map(c=>`<td>${c}</td>`).join("")+"</tr>").join("")
    : `<tr><td colspan=${cols.length}><i>none</i></td></tr>`;
  const el = document.getElementById(id);
  el.innerHTML = h+b;
  el.querySelectorAll("th[data-col]").forEach(th=>{
    th.onclick = ()=>{
      const c = +th.dataset.col;
      if(sortState.col===c) sortState.dir*=-1; else {sortState.col=c; sortState.dir=1;}
      renderContracts();
    };
  });
}
function tbl(id, head, rows){
  const h = "<tr>"+head.map(c=>`<th>${c}</th>`).join("")+"</tr>";
  const b = rows.length ? rows.map(r=>`<tr class="${r._cls||''}">`+r.cells.map(c=>`<td>${c}</td>`).join("")+"</tr>").join("")
                        : `<tr><td colspan=${head.length}><i>none</i></td></tr>`;
  document.getElementById(id).innerHTML = h+b;
}

function parseSeries(ticker){
  const s = ticker.split("-")[0];
  let rest = s.replace(/^KXHIGHT/,"H:").replace(/^KXLOWT/,"L:").replace(/^KXHIGH/,"H:").replace(/^KXLOW/,"L:");
  const type = rest.startsWith("H:") ? "HIGH" : "LOW";
  const city = rest.slice(2);
  return {city, type};
}

const filters = {type: new Set(), loc: new Set(), status: new Set()};

function makeChips(containerId, key, values){
  const el = document.getElementById(containerId);
  el.innerHTML = "";
  [...values].sort().forEach(v => {
    const chip = document.createElement("span");
    chip.className = "chip on";
    chip.textContent = v;
    chip.onclick = () => {
      const on = chip.classList.toggle("on");
      if(on) filters[key].delete(v); else filters[key].add(v);
      renderContracts();
    };
    el.appendChild(chip);
  });
}

// columns definition for contracts table
const LK_COLS = [
  {label:"ticker",    sortVal: r=>r._d.ticker},
  {label:"city",      sortVal: r=>r._d.city},
  {label:"type",      sortVal: r=>r._d.type},
  {label:"bucket",    sortVal: r=>r._d.sub||""},
  {label:"obs ext",   sortVal: r=>r._d.obs_ext},
  {label:"lock",      sortVal: r=>r._d.lock||""},
  {label:"locked at", sortVal: r=>r._d.locked_at||""},
  {label:"locked for",sortVal: r=>r._d.locked_for_s!=null?r._d.locked_for_s:null},
  {label:"margin°",   sortVal: r=>r._d.margin!=null?r._d.margin:null},
  {label:"bid¢",      sortVal: r=>r._d.yes_bid},
  {label:"ask¢",      sortVal: r=>r._d.yes_ask},
  {label:"buy@",      sortVal: r=>r._d.buy_price!=null?r._d.buy_price:r._d.yes_ask},
  {label:"net¢",      sortVal: r=>r._d.net_c},
  {label:"decision",  sortVal: r=>r._d.decision||""},
  {label:"reason",    sortVal: r=>r._d.reason||""},
];

let _lastMon = [];
function renderContracts(){
  const visible = _lastMon.filter(m => {
    const {city, type} = parseSeries(m.ticker);
    const status = m.lock ? (m.decision==="TRADE"?"TRADE":"LOCKED") : m.decision==="skip"?"SKIP":"MONITOR";
    if(filters.type.size && !filters.type.has(type)) return false;
    if(filters.loc.size && !filters.loc.has(city)) return false;
    if(filters.status.size && !filters.status.has(status)) return false;
    return true;
  });
  document.getElementById("mktcount").textContent = `Showing ${visible.length} / ${_lastMon.length}`;
  const rows = visible.map(m => {
    const {city, type} = parseSeries(m.ticker);
    const la = m.locked_at ? m.locked_at.replace('T',' ').replace(/\\.\\d+.*/,'').replace('+00:00','')+" UTC" : "—";
    const buyAt = m.buy_price != null ? m.buy_price : m.yes_ask;
    const cls = m.decision==="TRADE" ? "fire" : m.lock ? "locked" : "";
    const marginStr = m.margin==null ? "—" : (m.margin>0?(m.lock?"+":"")+m.margin : String(m.margin));
    const lfs = m.locked_for_s;
    const lockedForStr = lfs==null ? "—" : lfs>=60 ? Math.floor(lfs/60)+"m"+String(lfs%60).padStart(2,'0')+"s" : lfs+"s";
    return {_cls: cls, _d: {...m, city, type},
      cells:[esc(m.ticker),esc(city),esc(type),degText(m.sub),deg(m.obs_ext),esc(m.lock),la,lockedForStr,marginStr,
        esc(m.yes_bid),esc(m.yes_ask),esc(buyAt),esc(m.net_c),
        `<b>${esc(m.decision)}</b>`,esc(m.reason)]};
  });
  sortTbl("lk", LK_COLS, rows, lkSort);
}

let _filtersBuilt = false;
async function poll(){
  try{
    const r = await fetch("/api/state",{cache:"no-store"});
    const s = await r.json();
    document.getElementById("stale").style.display="none";
    const mon = s.monitored||[];
    const locked = mon.filter(m=>m.lock);
    const trades = s._trades||[];
    document.getElementById("kpis").innerHTML = [
      `mode <span class="big mode">${esc(s.mode)}</span>`,
      `last tick <span class=big>#${esc(s.tick)}</span><br><small>${esc(s.updated)}</small>`,
      `balance <span class=big>$${esc(s.balance_dollars)}</span>`,
      `realized P&L <span class=big>${(s._pnl_cents>=0?'+':'')+(s._pnl_cents||0)}¢</span> <small>(${s._n_settled||0} settled)</small>`,
      `open trades <span class=big>${s._n_open||0}</span>`,
      `monitoring <span class=big>${mon.length}</span> mkts (${locked.length} locked)`,
      `schedule <small>every ${((s.params||{}).interval_s||60)}s per tick</small>`,
    ].map(k=>`<div class=kpi>${k}</div>`).join("")
      + ((s.errors&&s.errors.length)?`<div class="kpi err">ERRORS: ${esc(JSON.stringify(s.errors))}</div>`:"");
    tbl("sta", ["series","stn","kind","date","running ext","latest","#obs","ob age"],
      (s.stations||[]).map(x=>({cells:[x.series,x.station,x.kind,x.date,deg(x.ext),deg(x.latest_F),x.n_obs,x.latest_ob_age_min+"m"]})));

    if(!_filtersBuilt && mon.length){
      const cities = [...new Set(mon.map(m=>parseSeries(m.ticker).city))];
      const statuses = [...new Set(mon.map(m=>m.lock?(m.decision==="TRADE"?"TRADE":"LOCKED"):m.decision==="skip"?"SKIP":"MONITOR"))];
      makeChips("f-type","type",["HIGH","LOW"]);
      makeChips("f-loc","loc",cities);
      makeChips("f-status","status",statuses);
      _filtersBuilt = true;
    }
    _lastMon = mon;
    renderContracts();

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
