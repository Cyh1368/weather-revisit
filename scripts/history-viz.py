#!/usr/bin/env python3
"""Standalone historical trade viewer.

Run:
    .venv/bin/python history-viz.py --port 8101

This server is read-only. It never imports or starts the live dashboard and never
places orders. Newer trades use auto_trade_replays.jsonl when present; older trades
are joined to the archived temperature, forecast, ensemble, and settlement files.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import threading
import time
from typing import Any

from flask import Flask, jsonify, render_template_string, request

import dashboard as dash
import asos_temp
import forecast_calibration
import temperature_shape

UTC = dt.timezone.utc
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
DECISIONS = os.path.join(DATA, "auto_trade_decisions.jsonl")
REPLAYS = os.path.join(DATA, "auto_trade_replays.jsonl")
LEGACY = os.path.join(DATA, "auto_exit_log.jsonl")
CANDIDATES = os.path.join(DATA, "auto_trade_candidates.jsonl")
RESULTS = os.path.join(DATA, "market_results_cache.json")

_OFFSET_TO_TZ = {-5: "America/New_York", -6: "America/Chicago",
                 -7: "America/Denver", -8: "America/Los_Angeles"}
HISTORY_ICAO_TO_TZ = {
    icao: ("America/Phoenix" if icao == "KPHX" else _OFFSET_TO_TZ.get(offset, "UTC"))
    for icao, offset in asos_temp.ICAO_TO_LST_OFFSET.items()
}
HISTORY_BIAS_ARCHIVE = forecast_calibration.KalmanBiasArchive(
    os.path.join(DATA, "history"), HISTORY_ICAO_TO_TZ, refresh_sec=300)

app = Flask(__name__)
_CACHE: dict[str, Any] = {"loaded_at": 0.0, "payload": None}
_CACHE_LOCK = threading.Lock()


def parse_ts(value: Any) -> float | None:
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def iso(epoch: float | None) -> str | None:
    return dt.datetime.fromtimestamp(epoch, UTC).isoformat() if epoch is not None else None


def number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def json_safe(value: Any) -> Any:
    """Convert non-finite numeric values before sending JSON to browsers."""
    if isinstance(value, float) and not (value == value and abs(value) != float("inf")):
        return None
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_safe(item) for item in value]
    return value


def read_jsonl(path: str) -> list[dict[str, Any]]:
    if not os.path.exists(path):
        return []
    rows = []
    with open(path) as fh:
        for line in fh:
            try:
                row = json.loads(line)
                if isinstance(row, dict):
                    rows.append(row)
            except json.JSONDecodeError:
                continue
    return rows


def archive_paths(prefix: str, event_date: str | None):
    if not event_date:
        return
    for root in (DATA, os.path.join(DATA, "history"), os.path.join(DATA, "replay")):
        path = os.path.join(root, f"{prefix}_{event_date}.csv")
        if os.path.exists(path):
            yield path


def archived_temperature(icao: str | None, event_date: str | None, trade_epoch: float | None):
    rows: dict[float, dict[str, Any]] = {}
    if not icao:
        return [], []
    for path in archive_paths("temp5min", event_date):
        with open(path, newline="") as fh:
            for row in csv.DictReader(fh):
                if row.get("icao") != icao:
                    continue
                epoch, temp = parse_ts(row.get("ts_utc")), number(row.get("temp5_f"))
                if epoch is None or temp is None:
                    continue
                rows[epoch] = {"epoch": epoch, "ts_utc": row.get("ts_utc"),
                               "temp_f": round(temp, 1),
                               "day_max_f": number(row.get("day_max5_f")),
                               "day_min_f": number(row.get("day_min5_f"))}
    full = [rows[key] for key in sorted(rows)]
    before = [row for row in full if trade_epoch is None or row["epoch"] <= trade_epoch]
    return full, before


def archived_forecast(icao: str | None, event_date: str | None, trade_epoch: float | None):
    rows = []
    if not icao:
        return None
    for path in archive_paths("forecasts", event_date):
        with open(path, newline="") as fh:
            for row in csv.DictReader(fh):
                if row.get("icao") != icao:
                    continue
                epoch = parse_ts(row.get("ts_utc"))
                if epoch is None:
                    continue
                value = {key: item for key, item in row.items()
                         if key not in ("icao", "series", "event_date")}
                value["epoch"] = epoch
                for key in ("n_obs", "day_max_f", "predicted_high_f", "high_ci95_f", "sigma_f"):
                    if key in value:
                        value[key] = number(value[key])
                rows.append(value)
    rows.sort(key=lambda row: row["epoch"])
    eligible = [row for row in rows if trade_epoch is None or row["epoch"] <= trade_epoch]
    return (eligible or rows)[-1] if rows else None


def archived_ensemble(icao: str | None, event_date: str | None, trade_epoch: float | None):
    if not icao or not event_date:
        return None
    path = os.path.join(DATA, "ensemble_history", f"ensemble_{event_date}.jsonl")
    rows = []
    for row in read_jsonl(path):
        epoch = parse_ts(row.get("ts_utc"))
        station = (row.get("ensemble") or {}).get(icao)
        if epoch is not None and station:
            rows.append((epoch, station))
    if not rows:
        return None
    eligible = [row for row in rows if trade_epoch is None or row[0] <= trade_epoch]
    epoch, station = (eligible or rows)[-1]
    return {"ts_utc": iso(epoch), **station}


def _day_end(event_date: str | None, icao: str | None) -> float | None:
    if not event_date or not icao:
        return None
    try:
        date = dt.date.fromisoformat(event_date)
    except ValueError:
        return None
    offset = asos_temp.ICAO_TO_LST_OFFSET.get(icao, 0)
    return (dt.datetime.combine(date + dt.timedelta(days=1), dt.time(0), tzinfo=UTC)
            - dt.timedelta(hours=offset)).timestamp()


def model_views(forecast: dict[str, Any] | None, icao: str | None,
                event_date: str | None, trade_epoch: float | None,
                before: list[dict[str, Any]], full: list[dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
    """Return stored harmonic, analog-only, and hybrid chart payloads.

    Replay ``fit_inputs`` are preferred over the later full-day observations so
    analog selection is strictly as-of the trade cutoff.  If the replay lacks
    enough prior-day data, the two challenger views are omitted rather than
    silently using future information.
    """
    if not forecast:
        return {}
    harmonic = dict(forecast)
    views = {"harmonic": harmonic}
    predicted = number(harmonic.get("predicted_high_f"))
    if not icao or trade_epoch is None or predicted is None or not harmonic.get("line"):
        return views
    observed = [number(row.get("temp_f")) for row in before]
    running_max = max((value for value in observed if value is not None), default=None)
    if running_max is None:
        return views
    raw = {
        "predicted_high": predicted,
        "high_ci95": number(harmonic.get("high_ci95_f")) or 0.0,
        "peak_time_epoch": number(harmonic.get("peak_time_epoch")) or trade_epoch,
        "model": harmonic.get("model") or "harmonic",
        "line": harmonic.get("line") or [],
        "band": harmonic.get("band") or [],
        "high_dist": harmonic.get("high_dist"),
    }
    current_inputs = []
    for point in harmonic.get("fit_inputs") or []:
        if isinstance(point, dict) and point.get("epoch") is not None and point.get("temp_f") is not None:
            current_inputs.append((float(point["epoch"]), float(point["temp_f"])))
    day_end = _day_end(event_date, icao)
    if day_end is not None and current_inputs:
        prior_days = temperature_shape.load_prior_days(DATA, icao, dt.date.fromisoformat(event_date), day_end)
        analog = temperature_shape.build_analog_path(
            current_inputs, prior_days, day_end,
            asof_epoch=float((raw.get("line") or [[trade_epoch]])[0][0]))
        if analog is not None:
            analog_only = temperature_shape.blend_harmonic_with_analog(
                raw, analog, running_max, day_end - 6 * 3600, weight=1.0)
            hybrid = temperature_shape.blend_harmonic_with_analog(
                raw, analog, running_max, day_end - 6 * 3600, weight=0.75)
            views["analog-only"] = {**harmonic,
                                    "line": analog_only["line"], "band": analog_only["band"],
                                    "high_dist": analog_only["high_dist"],
                                    "predicted_high_f": analog_only["predicted_high"],
                                    "high_ci95_f": analog_only["high_ci95"],
                                    "peak_time_epoch": analog_only["peak_time_epoch"],
                                    "model": analog_only["model"],
                                    "analog_prior": analog_only.get("analog_prior")}
            views["hybrid"] = {**harmonic,
                               "line": hybrid["line"], "band": hybrid["band"],
                               "high_dist": hybrid["high_dist"],
                               "predicted_high_f": hybrid["predicted_high"],
                               "high_ci95_f": hybrid["high_ci95"],
                               "peak_time_epoch": hybrid["peak_time_epoch"],
                               "model": hybrid["model"],
                               "analog_prior": hybrid.get("analog_prior")}
    estimate = HISTORY_BIAS_ARCHIVE.estimate(
        icao, dt.datetime.fromtimestamp(trade_epoch, UTC), min_history_days=5,
        max_history_days=30)
    corrected = forecast_calibration.apply_kalman_bias(raw, estimate, running_max)
    views["harmonic-kalman-bias"] = {
        **harmonic,
        "line": corrected["line"], "band": corrected["band"],
        "high_dist": corrected["high_dist"],
        "predicted_high_f": corrected["predicted_high"],
        "high_ci95_f": corrected["high_ci95"], "model": corrected["model"],
        "kalman_bias": corrected.get("kalman_bias"),
    }
    return views


def contract_context(trade: dict[str, Any], candidate: dict[str, Any], replay: dict[str, Any] | None):
    ticker = trade.get("ticker") or candidate.get("ticker") or ""
    series = ticker.split("-", 1)[0]
    icao = trade.get("icao") or candidate.get("icao")
    if not icao:
        icao = next((key for key, value in dash.ICAO_TO_SERIES.items() if value == series), None)
    event_date = trade.get("event_date") or candidate.get("event_date")
    if not event_date:
        match = re.search(r"-26([A-Z]{3}\d{2})-", ticker)
        if match:
            try:
                year = dt.datetime.fromtimestamp(parse_ts(trade.get("trade_ts_utc")) or time.time(), UTC).year
                event_date = dt.datetime.strptime(match.group(1), "%b%d").replace(year=year).date().isoformat()
            except ValueError:
                pass
    trade["icao"] = icao
    trade["event_date"] = event_date
    trade["city"] = trade.get("city") or candidate.get("city") or dash.CITY_BY_SERIES.get(series, icao)
    trade_epoch = parse_ts(trade.get("trade_ts_utc"))
    full, before = archived_temperature(icao, event_date, trade_epoch)

    model = (replay or {}).get("model") or {}
    observations = (replay or {}).get("observations") or {}
    snapshot_before = observations.get("madis_5min_f") or []
    if snapshot_before:
        before = snapshot_before
    forecast = (model.get("stored_harmonic_at_trade") or model.get("forecast_at_trade")
                or archived_forecast(icao, event_date, trade_epoch))
    ensemble = model.get("ensemble_raw") or archived_ensemble(icao, event_date, trade_epoch)
    if ensemble and replay:
        ensemble = {"ts_utc": replay.get("captured_at_utc"), **ensemble}
    all_obs = full or before
    return {
        "observations_before_trade": before,
        "observations_full_day": all_obs,
        "forecast_at_trade": forecast,
        "model_views": model_views(forecast, icao, event_date, trade_epoch, before, all_obs),
        "ensemble_at_trade": ensemble,
        "observed_max_full_day_f": (round(max(row["temp_f"] for row in all_obs), 1)
                                     if all_obs else None),
        "availability": {
            "replay_snapshot": replay is not None,
            "temperature_curve": bool(all_obs),
            "temperature_before_trade": bool(before),
            "forecast_snapshot": forecast is not None,
            "forecast_curve": bool((forecast or {}).get("line")),
            "forecast_uncertainty_band": bool((forecast or {}).get("band")),
            "ensemble_curve": bool((ensemble or {}).get("curve")),
            "ensemble_uncertainty_band": bool((ensemble or {}).get("band")),
        },
    }


def load_history() -> dict[str, Any]:
    now = time.time()
    with _CACHE_LOCK:
        if _CACHE["payload"] is not None and now - _CACHE["loaded_at"] < 20:
            return _CACHE["payload"]

    decisions = read_jsonl(DECISIONS)
    replays = {row.get("replay_id"): row for row in read_jsonl(REPLAYS) if row.get("replay_id")}
    candidates = read_jsonl(CANDIDATES)
    legacy = read_jsonl(LEGACY)
    signals = [row for row in legacy if row.get("event") == "buy_signal"]
    try:
        results = json.load(open(RESULTS))
    except (OSError, ValueError):
        results = {}

    trades = []
    filled_current = set()
    for row in decisions:
        result = row.get("result") or {}
        if row.get("event") != "auto_trade_result" or row.get("action") != "order_result":
            continue
        if not result.get("ok") or not number(result.get("spent_dollars")):
            continue
        filled_current.add(row.get("ticker"))
        replay = replays.get(row.get("replay_id"))
        candidate = (replay or {}).get("decision_as_of", {}).get("candidate")
        if candidate is None:
            matches = [item for item in candidates if item.get("ticker") == row.get("ticker")]
            candidate = matches[-1] if matches else row
        trades.append({"source": "auto_trade", "trade_ts_utc": row.get("ts_utc"),
                       "ticker": row.get("ticker"), "side": row.get("side"),
                       "city": row.get("city"), "icao": row.get("icao"),
                       "event_date": row.get("event_date"), "candidate": candidate,
                       "execution": result, "raw": row, "replay": replay})

    for row in legacy:
        if row.get("ticker") in filled_current or row.get("event") not in ("buy_order", "buy_result"):
            continue
        result = row.get("result") or {}
        filled = (number(result.get("spent_dollars")) if row.get("event") == "buy_result"
                  else number(row.get("fill_count")))
        if not filled:
            continue
        prior_signals = [signal for signal in signals
                         if signal.get("ticker") == row.get("ticker")
                         and (parse_ts(signal.get("ts_utc")) or 0) <= (parse_ts(row.get("ts_utc")) or float("inf"))]
        candidate = prior_signals[-1] if prior_signals else {}
        trades.append({"source": "legacy_buy", "trade_ts_utc": row.get("ts_utc"),
                       "ticker": row.get("ticker"), "side": result.get("side") or row.get("side") or candidate.get("side"),
                       "city": row.get("city") or candidate.get("city"), "icao": row.get("icao"),
                       "event_date": row.get("event_date") or candidate.get("event_date"),
                       "candidate": candidate, "execution": result or row, "raw": row, "replay": None})

    # One legacy order can produce several fill rows and a result row.
    compact = []
    for trade in sorted(trades, key=lambda row: parse_ts(row.get("trade_ts_utc")) or 0):
        if compact and trade["source"] == compact[-1]["source"] == "legacy_buy" \
                and trade.get("ticker") == compact[-1].get("ticker") \
                and (parse_ts(trade.get("trade_ts_utc")) or 0) - (parse_ts(compact[-1].get("trade_ts_utc")) or 0) <= 10:
            if (trade.get("raw") or {}).get("event") == "buy_result":
                compact[-1] = trade
        else:
            compact.append(trade)

    for trade in compact:
        trade.update(contract_context(trade, trade.get("candidate") or {}, trade.get("replay")))
        settlement = results.get(trade.get("ticker"))
        side = trade.get("side")
        trade["outcome"] = {
            "market_result": settlement,
            "won": ((settlement == "yes") if side == "YES" else (settlement == "no"))
                    if settlement in ("yes", "no") else None,
        }
        trade["data_quality"] = {
            "missing": [key for key, value in trade["availability"].items() if not value],
            "replay_id": (trade.get("replay") or {}).get("replay_id"),
        }

    compact.sort(key=lambda row: parse_ts(row.get("trade_ts_utc")) or 0, reverse=True)
    payload = {
        "generated_at_utc": dt.datetime.now(UTC).isoformat(),
        "n_trades": len(compact),
        "trades": compact,
        "notes": {
            "primary_source": "auto_trade_replays.jsonl when a replay_id exists",
            "fallback": "archived data files and legacy ledgers",
            "read_only": True,
        },
    }
    payload = json_safe(payload)
    with _CACHE_LOCK:
        _CACHE.update({"loaded_at": now, "payload": payload})
    return payload


@app.get("/api/trades")
def api_trades():
    payload = load_history()
    ticker = request.args.get("ticker")
    if ticker:
        return jsonify({**payload, "trades": [row for row in payload["trades"] if row.get("ticker") == ticker]})
    return jsonify(payload)


PAGE = r'''<!doctype html><meta charset="utf-8"><title>Trade history</title>
<style>
body{margin:0;background:#0d1117;color:#c9d1d9;font:13px system-ui,sans-serif}main{max-width:1500px;margin:auto;padding:20px}h1{margin:0 0 4px;font-size:24px}p,.muted{color:#8b949e}.layout{display:grid;grid-template-columns:400px 1fr;gap:16px}.panel{border:1px solid #30363d;border-radius:6px;background:#161b22}.toolbar{display:flex;gap:8px;padding:8px;border-bottom:1px solid #30363d}select{background:#0d1117;color:#c9d1d9;border:1px solid #30363d;padding:5px}table{width:100%;border-collapse:collapse}th,td{padding:7px 8px;border-bottom:1px solid #21262d;text-align:left;font-size:12px}th{color:#8b949e;font-weight:500;position:sticky;top:0;background:#161b22}.trade{cursor:pointer}.trade:hover,.selected{background:#21262d}.won{color:#3fb950}.lost{color:#f85149}.open{color:#d29922}.detail{padding:12px}.stats{display:flex;gap:8px;flex-wrap:wrap}.stat{background:#0d1117;padding:7px;border-radius:4px;min-width:105px}.stat small{display:block;color:#8b949e}.stat b{font-size:15px}.missing{color:#d29922;margin:8px 0}.chart{width:100%;height:360px;background:#0b0f14;border-radius:4px}.chart text{fill:#8b949e;font:11px monospace}.grid{stroke:#21262d;stroke-width:.6}.observed{fill:none;stroke:#58a6ff;stroke-width:2}.before{fill:none;stroke:#f0883e;stroke-width:2}.forecast{fill:none;stroke:#bc8cff;stroke-width:2}.ensemble{fill:none;stroke:#f778ba;stroke-width:2}.forecast-band{fill:#bc8cff;fill-opacity:.14}.ensemble-band{fill:#f778ba;fill-opacity:.14}.trade-line{stroke:#fff;stroke-dasharray:4 4}.fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:5px 14px;margin-top:10px}.fields div{border-bottom:1px solid #21262d;padding:4px 0}.fields span{color:#8b949e}.raw{max-height:300px;overflow:auto;white-space:pre-wrap;color:#8b949e;font-size:11px}@media(max-width:900px){.layout{grid-template-columns:1fr}}
</style><main><h1>Historical trade review</h1><p>Read-only view of trade-time snapshots and archived source data. Missing fields are shown explicitly.</p><div id="meta" class="muted"></div><div class="layout"><div class="panel"><div class="toolbar"><select id="city"><option value="">All cities</option></select><select id="out"><option value="">All outcomes</option><option value="won">Won</option><option value="lost">Lost</option><option value="open">Unresolved</option></select><select id="model" title="Forecast model shown in the chart"><option value="harmonic">Harmonic</option><option value="harmonic-kalman-bias">Harmonic + Kalman</option></select></div><div style="max-height:720px;overflow:auto"><table><thead><tr><th>Time</th><th>Trade</th><th>Side</th><th>Outcome</th></tr></thead><tbody id="rows"></tbody></table></div></div><div id="detail" class="panel detail"><p>Select a trade.</p></div></div></main>
<script>
let trades=[];const $=id=>document.getElementById(id),esc=x=>String(x??'—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),out=t=>t.outcome?.won===true?'won':t.outcome?.won===false?'lost':'open',num=x=>x==null?'—':(+x).toFixed(1),time=x=>x?new Date(x).toLocaleString([], {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}):'—',pct=x=>x==null?'—':Math.round(+x*100)+'%';
function selectedForecast(t){const views=t.model_views||{},key=$('model').value,chosen=views[key];return chosen||{model:key+' unavailable',unavailable:true,line:[],band:[],predicted_high_f:null}}
function filtered(){return trades.filter(t=>(!$('city').value||t.city===$('city').value)&&(!$('out').value||out(t)===$('out').value))}
function renderRows(){const selected=$('detail').dataset.ticker,rows=filtered();$('rows').innerHTML=rows.map(t=>`<tr class="trade ${t.ticker===selected?'selected':''}" data-t="${esc(t.ticker)}"><td>${time(t.trade_ts_utc)}</td><td>${esc(t.city)}<br><span class="muted">${esc(t.ticker)}</span></td><td>${esc(t.side)}</td><td class="${out(t)}">${out(t)}</td></tr>`).join('')||'<tr><td colspan="4" class="muted">No trades.</td></tr>';$('rows').querySelectorAll('[data-t]').forEach(row=>row.onclick=()=>show(trades.find(t=>t.ticker===row.dataset.t)))}
function path(points,x,y,fn){return points?.length?points.map((p,i)=>(i?'L':'M')+x(fn(p)[0])+','+y(fn(p)[1])).join(' '):''}
function band(points,x,y,fn){if(!points?.length)return'';return path(points,x,y,p=>[fn(p)[0],fn(p)[1]])+points.slice().reverse().map(p=>'L'+x(fn(p)[0])+','+y(fn(p)[2])).join(' ')+'Z'}
function chart(t){const obs=t.observations_full_day||[],before=t.observations_before_trade||[],fc=selectedForecast(t),en=t.ensemble_at_trade||{},fl=fc.line||[],fb=fc.band||[],el=en.curve||[],eb=en.band||[],temps=obs.map(p=>p.temp_f).concat(fl.map(p=>p[1]),fb.flatMap(p=>[p[1],p[2]]),el.map(p=>p[1]),eb.flatMap(p=>[p[1],p[2]]));if(!temps.length)return'<div class="missing">No temperature curve archived.</div>';const times=obs.map(p=>p.epoch).concat(fl.map(p=>p[0]),el.map(p=>p[0])),x0=Math.min(...times),x1=Math.max(...times),lo=Math.floor(Math.min(...temps)-2),hi=Math.ceil(Math.max(...temps)+2),W=900,H=360,L=45,R=12,T=16,B=30,x=v=>L+(v-x0)/(x1-x0||1)*(W-L-R),y=v=>T+(hi-v)/(hi-lo||1)*(H-T-B),tr=x(Date.parse(t.trade_ts_utc)/1000),grid=Array.from({length:hi-lo+1},(_,i)=>lo+i).map(v=>`<line class="grid" x1="${L}" x2="${W-R}" y1="${y(v)}" y2="${y(v)}"/><text x="4" y="${y(v)+4}">${v}°</text>`).join('');return`<svg class="chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">${grid}<path class="forecast-band" d="${band(fb,x,y,p=>[p[0],p[1],p[2]])}"/><path class="ensemble-band" d="${band(eb,x,y,p=>[p[0],p[1],p[2]])}"/><path class="observed" d="${path(obs,x,y,p=>[p.epoch,p.temp_f])}"/><path class="before" d="${path(before,x,y,p=>[p.epoch,p.temp_f])}"/><path class="forecast" d="${path(fl,x,y,p=>[p[0],p[1]])}"/><path class="ensemble" d="${path(el,x,y,p=>[p[0],p[1]])}"/><line class="trade-line" x1="${tr}" x2="${tr}" y1="${T}" y2="${H-B}"/><text x="${Math.max(L,tr+4)}" y="${T+12}">trade</text><text x="${L}" y="${H-8}">${time(obs[0]?.ts_utc)}</text><text x="${W-95}" y="${H-8}">${time(obs.at(-1)?.ts_utc)}</text></svg>`}
function show(t){if(!t)return;const c=t.candidate||{},a=t.availability||{},fc=selectedForecast(t),missing=t.data_quality?.missing||[],sample=t.observed_max_full_day_f,err=sample==null||fc.predicted_high_f==null?null:fc.predicted_high_f-sample,bias=fc.kalman_bias,ps=fc.high_dist?Object.entries(fc.high_dist).sort((x,y)=>+x[0]-+y[0]).map(([k,p])=>`${k}° ${pct(p)}`).join(' · '):(c.model_ps||[]).map(pct).join(' / ')||'—';$('detail').dataset.ticker=t.ticker;$('detail').innerHTML=`<div class="stats"><div class="stat"><small>trade</small><b>${esc(t.city)} · ${esc(t.side)}</b></div><div class="stat"><small>selected model</small><b>${esc(fc.model||'unavailable')}</b></div><div class="stat"><small>selected high</small><b>${num(fc.predicted_high_f)}°</b></div><div class="stat"><small>vs sampled final</small><b>${err==null?'—':(err>=0?'+':'')+num(err)+'°'}</b></div><div class="stat"><small>outcome</small><b class="${out(t)}">${out(t)}</b></div></div>${missing.length?`<div class="missing">Unavailable: ${missing.join(', ')}</div>`:''}${bias?`<p class="muted">Kalman calibration: ${bias.active?`${num(bias.bias_f)}° bias from ${bias.n_history_days} prior days (local ${bias.bucket_hour}:00 bucket; σ ${num(bias.sd_f)}°)`: `fallback to harmonic; only ${bias.n_history_days} prior days (need 5)`}.</p>`:''}<p class="muted">Orange = before trade · blue = observed full day · purple = selected model forecast/band · pink = ensemble/band. Use the model selector to compare purple against the realized blue curve.</p>${chart(t)}<div class="fields"><div><span>timestamp</span> ${esc(t.trade_ts_utc)}</div><div><span>ticker</span> ${esc(t.ticker)}</div><div><span>bin</span> ${esc(c.bin)}</div><div><span>harmonic high at trade</span> ${num((t.model_views?.harmonic||{}).predicted_high_f)}°</div><div><span>selected high at trade</span> ${num(fc.predicted_high_f)}°</div><div><span>sampled final high</span> ${num(sample)}°</div><div><span>selected model probabilities</span> ${ps}</div><div><span>quote / cost</span> ${c.quote_cents==null?'—':num(c.quote_cents)+'¢'} / $${num(t.execution?.spent_dollars)}</div><div><span>ensemble peak</span> ${c.ensemble_peak_temp_mean==null?'—':num(c.ensemble_peak_temp_mean)+'° ± '+num(c.ensemble_peak_temp_sd)+'°'}</div><div><span>robust gap</span> ${num(c.robust_gap_cents)}¢</div><div><span>forecast snapshot</span> ${a.forecast_snapshot?'yes':'—'}</div><div><span>forecast band</span> ${a.forecast_uncertainty_band?'saved':'—'}</div><div><span>ensemble band</span> ${a.ensemble_uncertainty_band?'saved':'—'}</div><div><span>settlement</span> ${esc(t.outcome?.market_result)}</div></div><details><summary>Full stored record</summary><pre class="raw">${esc(JSON.stringify({replay:t.replay,raw:t.raw,candidate:t.candidate,outcome:t.outcome},null,2))}</pre></details>`;renderRows()}
function configureComparison(){ $('model').innerHTML='<option value="harmonic">Stored harmonic</option><option value="analog-only">Analog only</option><option value="hybrid">Hybrid (75% analog)</option>'; const renderOriginal=show; show=function(t){renderOriginal(t); const views=t?.model_views||{}, sample=t?.observed_max_full_day_f; const rows=['harmonic','analog-only','hybrid'].map(k=>{const v=views[k]; if(!v)return `<span>${k}: unavailable</span>`; const e=sample==null||v.predicted_high_f==null?'—':((+v.predicted_high_f-+sample>=0?'+':'')+(+v.predicted_high_f-+sample).toFixed(1)+'°'); return `<span>${k}: ${(+v.predicted_high_f).toFixed(1)}° (${e} vs final)</span>`}).join(' · '); const detail=$('detail'); const old=detail.querySelector('.comparison-strip'); if(old)old.remove(); detail.insertAdjacentHTML('afterbegin',`<div class="comparison-strip muted">${rows}</div>`); }; }
configureComparison();
async function load(){const payload=await fetch('/api/trades',{cache:'no-store'}).then(r=>r.json());trades=payload.trades||[];$('meta').textContent=`${trades.length} filled entries · refreshed ${new Date(payload.generated_at_utc).toLocaleTimeString()} · cutoff = trade timestamp`;const cities=[...new Set(trades.map(t=>t.city).filter(Boolean))].sort();$('city').innerHTML='<option value="">All cities</option>'+cities.map(c=>`<option>${esc(c)}</option>`).join('');renderRows();if(trades.length&&!$('detail').dataset.ticker)show(trades[0])}load().catch(error=>{$('meta').textContent=`Load error: ${error}`});$('city').onchange=renderRows;$('out').onchange=renderRows;$('model').onchange=()=>{const ticker=$('detail').dataset.ticker;show(trades.find(t=>t.ticker===ticker)||trades[0])};setInterval(load,30000);
</script>'''


@app.get("/")
def index():
    return render_template_string(PAGE)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8101)
    args = parser.parse_args()
    app.run(host=args.host, port=args.port, debug=False, threaded=True)
