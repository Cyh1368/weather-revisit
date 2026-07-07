"""Dry-run dashboard for KXTEMPNYCH on port 8110. Read-only research view:
latest KNYC obs, nowcast, and model-vs-market table for the open hourly event.
No trading code. Separate from the daily-high live_dashboard (:8099).
"""
import datetime as dt
import json
import threading
import time

from flask import Flask, jsonify

import obs_nyc
import om_nyc
import model_hourly

app = Flask(__name__)
_cache = {"ts": 0, "payload": None}
_lock = threading.Lock()
REFRESH_S = 60


def build_payload():
    ev = model_hourly.evaluate()
    recent = []
    try:
        recent = obs_nyc.fetch_recent(hours=4)[:8]
    except Exception:
        pass
    curve = []
    try:
        curve = om_nyc.fetch_curve()
    except Exception:
        pass
    return {
        "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "sigma_base": model_hourly.SIGMA_BASE,
        "sigma_rate": model_hourly.SIGMA_RATE,
        "event": ev,
        "recent_obs": recent,
        "om_curve": curve,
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
body{font:14px/1.45 system-ui;margin:20px;background:#111;color:#ddd;max-width:900px}
h1{font-size:18px} h2{font-size:15px;margin:18px 0 6px}
table{border-collapse:collapse;width:100%} td,th{padding:3px 8px;border-bottom:1px solid #333;text-align:right}
th{color:#999} td:first-child,th:first-child{text-align:left}
.pos{color:#6c6} .neg{color:#c66} .muted{color:#777} .warn{color:#ca4}
</style>
<h1>KXTEMPNYCH — hourly NYC temp <span class="warn">(research, dry-run — no orders)</span></h1>
<div id=out>loading…</div>
<script>
async function load(){
 const r = await fetch('/api/state'); const d = await r.json();
 let h = '';
 if(d.error){document.getElementById('out').textContent = 'error: '+d.error; return}
 const ev = d.event;
 if(!ev){ h += '<p class=muted>No open event or no observation.</p>'; }
 else {
  const nc = ev.nowcast, ob = nc.ob;
  h += `<p>Event <b>${ev.event}</b> · closes ${ev.close}<br>
    Last ob ${ob.time_iso} — <b>${ob.temp_f.toFixed(1)}°F</b> (${ob.kind})
    · Δforecast ${nc.delta_f>=0?'+':''}${nc.delta_f}°F over ${nc.horizon_min} min
    → T̂ <b>${nc.t_hat_f.toFixed(2)}°F</b> ± ${nc.sigma_f.toFixed(2)} (σ base ${d.sigma_base}, rate ${d.sigma_rate}/min)</p>`;
  h += '<table><tr><th>strike</th><th>model P(yes)</th><th>yes bid/ask</th><th>no bid/ask</th><th>edge YES¢</th><th>edge NO¢</th><th>vol</th></tr>';
  for(const r of ev.rows){
   const eY=r.edge_yes, eN=r.edge_no;
   h += `<tr><td>${r.sub_title}</td><td>${(r.model_p_yes*100).toFixed(1)}%</td>
     <td>${r.yes_bid??'—'}/${r.yes_ask??'—'}</td><td>${r.no_bid??'—'}/${r.no_ask??'—'}</td>
     <td class="${eY>0?'pos':'neg'}">${eY??'—'}</td><td class="${eN>0?'pos':'neg'}">${eN??'—'}</td>
     <td class=muted>${r.volume??0}</td></tr>`;
  }
  h += '</table>';
 }
 h += '<h2>Recent KNYC obs</h2><table><tr><th>time</th><th>°F</th><th>kind</th></tr>';
 for(const o of d.recent_obs) h += `<tr><td>${o.time_iso}</td><td>${o.temp_f.toFixed(1)}</td><td class=muted>${o.kind}</td></tr>`;
 h += `</table><p class=muted>generated ${d.generated_utc} · refresh 60s</p>`;
 document.getElementById('out').innerHTML = h;
}
load(); setInterval(load, 60000);
</script>"""


@app.route("/")
def index():
    return PAGE


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8110)
