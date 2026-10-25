"""Dry-run dashboard for KXTEMPNYCH. Read-only research view: latest KNYC obs
with staleness guard, ~2h prediction curve, model-vs-market tables for every
open hourly event, and an opportunity list (display only — no trading code).

Local: python3 dashboard_hourly.py            -> 127.0.0.1:8110
Lightsail: python3 dashboard_hourly.py --port 8098 --host 0.0.0.0
"""
import argparse
import datetime as dt
import threading
import time

from flask import Flask, jsonify

import obs_nyc
import om_nyc
import model_hourly
import proxy_nyc

app = Flask(__name__)
_cache = {"ts": 0, "payload": None}
_lock = threading.Lock()
# 2026-07-07: 30s server-side refresh — well under the 60s collector cadence
# and far more frequent than the hourly official METAR; keeps data non-stale
# without hammering AWC/Kalshi.
REFRESH_S = 30
OB_STALE_MIN = 75  # one hourly METAR missed -> flag red


def _safe(fn, default):
    try:
        return fn()
    except Exception:
        return default


def build_payload():
    ob = obs_nyc.latest()
    curve = []
    try:
        curve = om_nyc.fetch_curve()
    except Exception:
        pass
    events = []
    try:
        events = model_hourly.evaluate_all()
    except Exception:
        pass
    recent = []
    try:
        recent = obs_nyc.fetch_recent(hours=4)
    except Exception:
        pass
    now = dt.datetime.now(dt.timezone.utc)
    ob_age_min = None
    if ob:
        t = dt.datetime.fromisoformat(ob["time_iso"].replace("Z", "+00:00"))
        ob_age_min = round((now - t).total_seconds() / 60.0, 1)
    return {
        "generated_utc": now.isoformat(timespec="seconds"),
        "sigma_base": model_hourly.SIGMA_BASE,
        "sigma_rate": model_hourly.SIGMA_RATE,
        "opp_min_edge_c": model_hourly.OPP_MIN_EDGE_C,
        "opp_price_lo": model_hourly.OPP_PRICE_LO,
        "opp_price_hi": model_hourly.OPP_PRICE_HI,
        "refresh_s": REFRESH_S,
        "ob": ob, "ob_age_min": ob_age_min, "ob_stale_min": OB_STALE_MIN,
        "pred_curve": model_hourly.prediction_curve(ob=ob, curve=curve) if ob else [],
        "proxies": _safe(proxy_nyc.summary, []),
        "proxy_ticks": _safe(proxy_nyc.chart_ticks, {}),
        "events": events,
        "recent_obs": recent,
    }


@app.route("/api/state")
def api_state():
    with _lock:
        if time.time() - _cache["ts"] > REFRESH_S or _cache["payload"] is None:
            try:
                _cache["payload"] = build_payload()
                _cache["ts"] = time.time()
            except Exception as e:
                return jsonify({"error": str(e)}), 500
        return jsonify(_cache["payload"])


PAGE = """<!doctype html><meta charset="utf-8"><title>hourly-nyc (dry-run)</title>
<style>
body{font:14px/1.45 system-ui;margin:20px;background:#111;color:#ddd;max-width:980px}
h1{font-size:18px} h2{font-size:15px;margin:18px 0 6px}
table{border-collapse:collapse;width:100%} td,th{padding:3px 8px;border-bottom:1px solid #333;text-align:right}
th{color:#999} td:first-child,th:first-child{text-align:left}
.pos{color:#6c6} .neg{color:#c66} .muted{color:#777} .warn{color:#ca4} .bad{color:#e55;font-weight:600}
.opp{background:#1c2a1c} svg{background:#161616;border:1px solid #333;border-radius:4px}
</style>
<h1>KXTEMPNYCH — hourly NYC temp <span class="warn">(research, dry-run — no orders)</span></h1>
<div id=out>loading…</div>
<script>
function fmtAge(m){return m==null?'—':(m<1?'<1 min':m.toFixed(0)+' min')}
function kalshiUrl(eventTicker){return 'https://kalshi.com/markets/kxtempnych/hourly-directional-nyc-temperature/'+eventTicker.toLowerCase()}
const PROXY_COLORS={KLGA:'#e6a23c',KJFK:'#c07ae0'};
function curveSvg(pts, obs, proxyTicks){
 if(!pts.length && !(obs||[]).length) return '';
 const W=940,H=260,P=44;
 const cp=(pts||[]).map(p=>({t:Date.parse(p.t_iso), v:p.t_hat_f, s:p.sigma_f}));
 const op=(obs||[]).map(o=>({t:Date.parse(o.time_iso), v:o.temp_f, k:o.kind})).filter(o=>!isNaN(o.t));
 const px=[];
 for(const [ic,tk] of Object.entries(proxyTicks||{}))
  for(const o of tk){const t=Date.parse(o.t_iso); if(!isNaN(t)) px.push({t, v:o.temp_f, ic});}
 const t0=Math.min(...cp.map(p=>p.t), ...op.map(p=>p.t), ...px.map(p=>p.t)),
       t1=Math.max(...cp.map(p=>p.t), ...op.map(p=>p.t), ...px.map(p=>p.t));
 const vs=[...cp.map(p=>p.v-p.s), ...cp.map(p=>p.v+p.s), ...op.map(p=>p.v), ...px.map(p=>p.v)];
 const lo=Math.min(...vs)-0.6, hi=Math.max(...vs)+0.6;
 const x=t=>P+(W-2*P)*(t-t0)/(t1-t0||1), y=v=>H-P-(H-2*P)*(v-lo)/(hi-lo);
 let ticks='';
 for(let v=Math.ceil(lo);v<=hi;v++){
  ticks+=`<line x1="${P}" x2="${W-P}" y1="${y(v)}" y2="${y(v)}" stroke="#2a2a2a"/>
          <text x="${P-6}" y="${y(v)+4}" fill="#888" font-size="10" text-anchor="end">${v}°</text>`;}
 // hourly time gridlines
 for(let t=Math.ceil(t0/3600000)*3600000; t<=t1; t+=3600000){
  const d=new Date(t);
  ticks+=`<line x1="${x(t)}" x2="${x(t)}" y1="${P-14}" y2="${H-P}" stroke="#252525"/>
    <text x="${x(t)}" y="${H-P+14}" fill="#888" font-size="10" text-anchor="middle">${String(d.getUTCHours()).padStart(2,'0')}:00Z</text>`;}
 // "now" marker
 const now=Date.now();
 let nowline = (now>=t0&&now<=t1)?`<line x1="${x(now)}" x2="${x(now)}" y1="${P-14}" y2="${H-P}" stroke="#ca4" stroke-dasharray="3 3"/><text x="${x(now)+3}" y="${P-4}" fill="#ca4" font-size="10">now</text>`:'';
 let up='', dn='', line='';
 cp.forEach((p,i)=>{up+=(i?'L':'M')+x(p.t)+' '+y(p.v+p.s)+' '; line+=(i?'L':'M')+x(p.t)+' '+y(p.v)+' ';});
 for(let i=cp.length-1;i>=0;i--) dn+='L'+x(cp[i].t)+' '+y(cp[i].v-cp[i].s)+' ';
 // observation scatter: METAR = filled circle, SPECI/NWS = hollow
 let dots='';
 op.forEach(o=>{
  const filled = o.k==='METAR';
  dots+=`<circle cx="${x(o.t)}" cy="${y(o.v)}" r="4" fill="${filled?'#7ab8ff':'none'}" stroke="#7ab8ff" stroke-width="1.5"><title>${new Date(o.t).toISOString().slice(11,16)}Z ${o.v.toFixed(1)}°F ${o.k}</title></circle>`;});
 let pdots='';
 px.forEach(o=>{pdots+=`<circle cx="${x(o.t)}" cy="${y(o.v)}" r="2" fill="${PROXY_COLORS[o.ic]||'#999'}" opacity="0.8"><title>${o.ic} ${new Date(o.t).toISOString().slice(11,16)}Z ${o.v.toFixed(1)}°F</title></circle>`;});
 let legend=`<circle cx="${W-440}" cy="16" r="4" fill="#7ab8ff"/><text x="${W-432}" y="20" fill="#888" font-size="10">KNYC METAR</text>
   <circle cx="${W-355}" cy="16" r="4" fill="none" stroke="#7ab8ff" stroke-width="1.5"/><text x="${W-347}" y="20" fill="#888" font-size="10">SPECI</text>
   <line x1="${W-295}" x2="${W-275}" y1="16" y2="16" stroke="#6c6" stroke-width="2"/><text x="${W-270}" y="20" fill="#888" font-size="10">model T̂ ± σ</text>`;
 let lx=W-185;
 for(const ic of Object.keys(proxyTicks||{})){
  legend+=`<circle cx="${lx}" cy="16" r="2.5" fill="${PROXY_COLORS[ic]||'#999'}"/><text x="${lx+7}" y="20" fill="#888" font-size="10">${ic} 5-min</text>`; lx+=85;}
 return `<svg width="${W}" height="${H}">${ticks}${nowline}
   <path d="${up}${dn}Z" fill="#274427" opacity="0.55"/>
   <path d="${line}" fill="none" stroke="#6c6" stroke-width="2"/>${pdots}${dots}${legend}</svg>`;
}
async function load(){
 const r = await fetch('/api/state'); const d = await r.json();
 if(d.error){document.getElementById('out').textContent='error: '+d.error; return}
 let h='';
 const stale = d.ob_age_min!=null && d.ob_age_min>d.ob_stale_min;
 h += `<p>Last KNYC ob: ${d.ob?`<b>${d.ob.temp_f.toFixed(1)}°F</b> at ${d.ob.time_iso} (${d.ob.kind})`:'<span class=bad>NONE</span>'}
   · age <span class="${stale?'bad':'pos'}">${fmtAge(d.ob_age_min)}</span>${stale?' <span class=bad>STALE (>'+d.ob_stale_min+' min)</span>':''}
   · dashboard refresh ${d.refresh_s}s (official source: 1 METAR/h + SPECIs — we poll ~120× more often)</p>`;
 h += '<h2>Observations + prediction — past 4 h obs, next ~2 h model (UTC)</h2>' + curveSvg(d.pred_curve||[], d.recent_obs||[], d.proxy_ticks||{});
 h += '<p class=muted>The model curve re-anchors to the newest KNYC observation (incl. SPECIs) on every refresh. Airport dots are 5-min MADIS proxies — their level runs offset from Central Park; watch their <i>trend</i> between KNYC obs.</p>';
 if((d.proxies||[]).length){
  h += '<p>Proxy stations: ';
  h += d.proxies.map(p=>{
   const tr = p.trend_30m_f==null?'—':(p.trend_30m_f>=0?'+':'')+p.trend_30m_f.toFixed(1)+'°F/30m';
   const cls = p.trend_30m_f>0.4?'pos':(p.trend_30m_f<-0.4?'neg':'muted');
   return `<b style="color:${{KLGA:'#e6a23c',KJFK:'#c07ae0'}[p.icao]||'#ddd'}">${p.icao}</b> ${p.temp_f.toFixed(1)}°F (${fmtAge(p.age_min)} old, trend <span class="${cls}">${tr}</span>)`;
  }).join(' · ') + '</p>';
 }
 const allOpps = (d.events||[]).flatMap(ev=>ev.opportunities.map(o=>({...o,event:ev.event,close:ev.close})));
 h += `<h2>Opportunities (edge ≥ ${d.opp_min_edge_c}¢ at the ask, price ${d.opp_price_lo}–${d.opp_price_hi}¢)</h2>`;
 if(!allOpps.length) h += '<p class=muted>None right now.</p>';
 else{ h += '<table><tr><th>event</th><th>contract</th><th>buy</th><th>cost¢</th><th>model P(win)¢</th><th>edge¢</th></tr>';
  for(const o of allOpps){
   const pwin = o.side==='YES' ? o.model_p_yes : 1-o.model_p_yes;
   h+=`<tr class=opp><td><a href="${kalshiUrl(o.event)}" target="_blank" style="color:#7ab8ff">${o.event}</a></td>
     <td>${o.sub_title}</td><td>${o.side}</td><td>${o.ask}</td>
     <td>${(pwin*100).toFixed(1)}</td><td class=pos>+${o.edge}</td></tr>`;}
  h += '</table><p class=muted>“buy NO on 67° or above” = betting the temp settles at 66°F or below; “model P(win)” is the model probability that side pays out, so edge = P(win) − cost.</p>';}
 for(const ev of (d.events||[])){
  const nc=ev.nowcast;
  h += `<h2>${ev.event} · closes ${ev.close}</h2>
    <p class=muted>T̂ ${nc.t_hat_f.toFixed(2)}°F ± ${nc.sigma_f.toFixed(2)} (Δ ${nc.delta_f>=0?'+':''}${nc.delta_f}°F over ${nc.horizon_min} min to the settling :51 ob)</p>`;
  h += '<table><tr><th>strike</th><th>model P(yes)</th><th>yes bid/ask</th><th>no bid/ask</th><th>edge YES¢</th><th>edge NO¢</th><th>vol</th></tr>';
  for(const r of ev.rows){
   h += `<tr><td>${r.sub_title}</td><td>${(r.model_p_yes*100).toFixed(1)}%</td>
     <td>${r.yes_bid??'—'}/${r.yes_ask??'—'}</td><td>${r.no_bid??'—'}/${r.no_ask??'—'}</td>
     <td class="${r.edge_yes>0?'pos':'neg'}">${r.edge_yes??'—'}</td>
     <td class="${r.edge_no>0?'pos':'neg'}">${r.edge_no??'—'}</td>
     <td class=muted>${r.volume??0}</td></tr>`;}
  h += '</table>';
 }
 h += '<h2>Recent KNYC obs</h2><table><tr><th>time</th><th>°F</th><th>kind</th></tr>';
 for(const o of (d.recent_obs||[]).slice(0,10)) h += `<tr><td>${o.time_iso}</td><td>${o.temp_f.toFixed(1)}</td><td class=muted>${o.kind}</td></tr>`;
 h += `</table><p class=muted>generated ${d.generated_utc} · σ base ${d.sigma_base}°F, rate ${d.sigma_rate}°F/min</p>`;
 document.getElementById('out').innerHTML = h;
}
load(); setInterval(load, 30000);
</script>"""


@app.route("/")
def index():
    return PAGE


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8110)
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args()
    app.run(host=a.host, port=a.port)
