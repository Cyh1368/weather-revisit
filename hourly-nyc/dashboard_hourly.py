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

app = Flask(__name__)
_cache = {"ts": 0, "payload": None}
_lock = threading.Lock()
# 2026-07-07: 30s server-side refresh — well under the 60s collector cadence
# and far more frequent than the hourly official METAR; keeps data non-stale
# without hammering AWC/Kalshi.
REFRESH_S = 30
OB_STALE_MIN = 75  # one hourly METAR missed -> flag red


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
        recent = obs_nyc.fetch_recent(hours=4)[:8]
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
function curveSvg(pts){
 if(!pts.length) return '';
 const W=940,H=180,P=40;
 const ts=pts.map((p,i)=>i), lo=Math.min(...pts.map(p=>p.t_hat_f-p.sigma_f))-0.5,
       hi=Math.max(...pts.map(p=>p.t_hat_f+p.sigma_f))+0.5;
 const x=i=>P+(W-2*P)*i/(pts.length-1), y=v=>H-P-(H-2*P)*(v-lo)/(hi-lo);
 let band='M', up='', dn='';
 pts.forEach((p,i)=>{up+=(i?'L':'M')+x(i)+' '+y(p.t_hat_f+p.sigma_f)+' ';});
 for(let i=pts.length-1;i>=0;i--) dn+='L'+x(i)+' '+y(pts[i].t_hat_f-pts[i].sigma_f)+' ';
 let line=''; pts.forEach((p,i)=>{line+=(i?'L':'M')+x(i)+' '+y(p.t_hat_f)+' ';});
 let ticks='';
 for(let v=Math.ceil(lo);v<=hi;v++){
  ticks+=`<line x1="${P}" x2="${W-P}" y1="${y(v)}" y2="${y(v)}" stroke="#2a2a2a"/>
          <text x="${P-6}" y="${y(v)+4}" fill="#888" font-size="10" text-anchor="end">${v}°</text>`;}
 let labels='';
 pts.forEach((p,i)=>{ if(i%2==0) labels+=`<text x="${x(i)}" y="${H-P+14}" fill="#888" font-size="10" text-anchor="middle">${p.t_iso.slice(11,16)}</text>`;});
 return `<svg width="${W}" height="${H}">${ticks}
   <path d="${up}${dn}Z" fill="#274427" opacity="0.55"/>
   <path d="${line}" fill="none" stroke="#6c6" stroke-width="2"/>${labels}</svg>`;
}
async function load(){
 const r = await fetch('/api/state'); const d = await r.json();
 if(d.error){document.getElementById('out').textContent='error: '+d.error; return}
 let h='';
 const stale = d.ob_age_min!=null && d.ob_age_min>d.ob_stale_min;
 h += `<p>Last KNYC ob: ${d.ob?`<b>${d.ob.temp_f.toFixed(1)}°F</b> at ${d.ob.time_iso} (${d.ob.kind})`:'<span class=bad>NONE</span>'}
   · age <span class="${stale?'bad':'pos'}">${fmtAge(d.ob_age_min)}</span>${stale?' <span class=bad>STALE (>'+d.ob_stale_min+' min)</span>':''}
   · dashboard refresh ${d.refresh_s}s (official source: 1 METAR/h + SPECIs — we poll ~120× more often)</p>`;
 h += '<h2>Prediction curve — next ~2 h (T̂ ± σ, UTC)</h2>' + curveSvg(d.pred_curve||[]);
 const allOpps = (d.events||[]).flatMap(ev=>ev.opportunities.map(o=>({...o,event:ev.event,close:ev.close})));
 h += `<h2>Opportunities (edge ≥ ${d.opp_min_edge_c}¢ at the ask, price ${d.opp_price_lo}–${d.opp_price_hi}¢)</h2>`;
 if(!allOpps.length) h += '<p class=muted>None right now.</p>';
 else{ h += '<table><tr><th>event</th><th>strike</th><th>side</th><th>ask¢</th><th>edge¢</th><th>model P(yes)</th></tr>';
  for(const o of allOpps) h+=`<tr class=opp><td>${o.event}</td><td>${o.sub_title}</td><td>${o.side}</td><td>${o.ask}</td><td class=pos>+${o.edge}</td><td>${(o.model_p_yes*100).toFixed(1)}%</td></tr>`;
  h += '</table>';}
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
 for(const o of d.recent_obs) h += `<tr><td>${o.time_iso}</td><td>${o.temp_f.toFixed(1)}</td><td class=muted>${o.kind}</td></tr>`;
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
