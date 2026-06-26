#!/usr/bin/env python3
"""
Weather collector dashboard — port 8099
Shows most recently collected prices, METAR, and signals.
"""
import csv, os, glob, datetime
from flask import Flask, render_template_string

app = Flask(__name__)
DATADIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

HTML = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="15">
<title>Weather Collector</title>
<style>
  body { font-family: monospace; background: #0d1117; color: #c9d1d9; margin: 0; padding: 16px; }
  h2 { color: #58a6ff; margin: 20px 0 6px; }
  .meta { color: #8b949e; font-size: 0.85em; margin-bottom: 8px; }
  table { border-collapse: collapse; width: 100%; margin-bottom: 24px; font-size: 0.82em; }
  th { background: #161b22; color: #58a6ff; padding: 5px 10px; text-align: left; border-bottom: 1px solid #30363d; }
  td { padding: 4px 10px; border-bottom: 1px solid #21262d; }
  tr:hover td { background: #161b22; }
  .yes   { color: #3fb950; }
  .no    { color: #f85149; }
  .warn  { color: #d29922; }
  .dim   { color: #8b949e; }
  .signal { background: #1c2d1c; }
  .header { display: flex; justify-content: space-between; align-items: center; }
  .pill { display: inline-block; padding: 2px 8px; border-radius: 10px; font-size:0.8em; }
  .pill-green { background:#1c3a22; color:#3fb950; }
  .pill-red   { background:#3a1c1c; color:#f85149; }
  .pill-grey  { background:#21262d; color:#8b949e; }
</style>
</head>
<body>
<div class="header">
  <h1 style="color:#58a6ff;margin:0">Weather Collector</h1>
  <span class="dim">auto-refresh 15s &nbsp;|&nbsp; {{ now }}</span>
</div>

<h2>Latest METAR readings</h2>
<p class="meta">{{ metar_age }}</p>
<table>
  <tr><th>ICAO</th><th>Obs time (UTC)</th><th>Temp °F</th><th>Day max</th><th>Day min</th><th>Obs today</th><th>Lag</th></tr>
  {% for r in metar %}
  <tr>
    <td><b>{{ r.icao }}</b></td>
    <td class="dim">{{ r.obs_ts_utc[11:16] }}Z</td>
    <td>{{ r.temp_f }}</td>
    <td class="warn">{{ r.day_max_f }}</td>
    <td style="color:#58a6ff">{{ r.day_min_f }}</td>
    <td class="dim">{{ r.n_obs_today }}</td>
    <td class="{% if r._lag_min|int > 90 %}no{% elif r._lag_min|int > 45 %}warn{% else %}yes{% endif %}">
      {{ r._lag_min }}m ago</td>
  </tr>
  {% endfor %}
</table>

<h2>Signal rows with trade_signal=1 (gap ≤1°, P≥86%)</h2>
<p class="meta">{{ signal_meta }}</p>
{% if trade_signals %}
<table>
  <tr><th>Ticker</th><th>Event</th><th>Threshold</th><th>Extreme</th><th>Gap</th><th>Hour local</th><th>P model</th><th>YES bid/ask</th><th>NO ask</th><th>Mins to close</th></tr>
  {% for r in trade_signals %}
  <tr class="signal">
    <td><b>{{ r.ticker }}</b></td>
    <td class="dim">{{ r.event_date }}</td>
    <td>{{ r.threshold }}°</td>
    <td class="warn">{{ r.current_extreme_f }}°</td>
    <td class="yes">{{ r.gap_f }}°</td>
    <td>{{ r.hour_local }}h</td>
    <td class="yes">{{ (r.p_model|float * 100)|round|int }}%</td>
    <td>{{ r.yes_bid_c }}/{{ r.yes_ask_c }}c</td>
    <td class="warn"><b>{{ r.no_ask_c }}c</b></td>
    <td class="dim">{{ r.mins_to_close }}</td>
  </tr>
  {% endfor %}
</table>
{% else %}
<p class="dim">None right now (signals fire 6am–2pm local time when gap ≤1°)</p>
{% endif %}

<h2>All signal rows — latest tick</h2>
<p class="meta">{{ sig_tick_meta }}</p>
<table>
  <tr><th>Ticker</th><th>Event</th><th>Gap°</th><th>Hour</th><th>Locked</th><th>P model</th><th>YES bid/ask</th><th>NO ask</th><th>Signal</th></tr>
  {% for r in latest_signals %}
  <tr>
    <td>{{ r.ticker }}</td>
    <td class="dim">{{ r.event_date }}</td>
    <td class="{% if r.gap_f|float <= 1 %}yes{% elif r.gap_f|float <= 3 %}warn{% else %}dim{% endif %}">
      {{ r.gap_f }}</td>
    <td class="dim">{{ r.hour_local }}h</td>
    <td class="{% if r.is_locked == '1' %}no{% else %}dim{% endif %}">
      {{ 'YES' if r.is_locked == '1' else '-' }}</td>
    <td>{{ r.p_model }}</td>
    <td class="dim">{{ r.yes_bid_c }}/{{ r.yes_ask_c }}c</td>
    <td>{{ r.no_ask_c }}c</td>
    <td>{% if r.trade_signal == '1' %}<span class="pill pill-green">SIGNAL</span>{% endif %}</td>
  </tr>
  {% endfor %}
</table>

<h2>Price rows — latest tick sample (first 20)</h2>
<p class="meta">{{ price_meta }}</p>
<table>
  <tr><th>Ticker</th><th>Event</th><th>Subtitle</th><th>YES bid/ask</th><th>NO bid/ask</th><th>Volume</th><th>OI</th><th>Status</th></tr>
  {% for r in prices %}
  <tr>
    <td>{{ r.ticker }}</td>
    <td class="dim">{{ r.event_date }}</td>
    <td class="dim">{{ r.subtitle }}</td>
    <td>{{ r.yes_bid_c }}/{{ r.yes_ask_c }}c</td>
    <td>{{ r.no_bid_c }}/{{ r.no_ask_c }}c</td>
    <td class="dim">{{ r.volume_fp }}</td>
    <td class="dim">{{ r.open_interest_fp }}</td>
    <td class="{% if r.result %}yes{% else %}dim{% endif %}">{{ r.status }}{{ ' → '+r.result if r.result }}</td>
  </tr>
  {% endfor %}
</table>

<h2>Collector health</h2>
<table>
  <tr><th>File</th><th>Total rows</th><th>Last tick</th><th>Ticks today</th><th>Status</th></tr>
  {% for f in file_stats %}
  <tr>
    <td>{{ f.name }}</td>
    <td>{{ f.total }}</td>
    <td class="dim">{{ f.last_tick }}</td>
    <td>{{ f.n_ticks }}</td>
    <td><span class="pill {% if f.ok %}pill-green{% else %}pill-red{% endif %}">
      {{ 'OK' if f.ok else 'STALE' }}</span></td>
  </tr>
  {% endfor %}
</table>
</body>
</html>"""


def read_csv_tail(path, n=500):
    try:
        with open(path) as f:
            rows = list(csv.DictReader(f))
        return rows[-n:]
    except:
        return []


def latest_by_key(rows, key_field):
    """Return only the rows from the most recent value of key_field."""
    if not rows: return []
    latest = rows[-1][key_field]
    return [r for r in rows if r[key_field] == latest]


@app.route("/")
def index():
    now = datetime.datetime.utcnow()
    now_str = now.strftime("%Y-%m-%d %H:%M:%S UTC")
    date_str = now.strftime("%Y-%m-%d")

    # ── METAR ────────────────────────────────────────────────────────────────
    metar_rows = read_csv_tail(os.path.join(DATADIR, f"metar_{date_str}.csv"))
    # Latest reading per station
    by_icao = {}
    for r in metar_rows:
        by_icao[r["icao"]] = r
    metar = sorted(by_icao.values(), key=lambda r: r["icao"])
    for r in metar:
        try:
            obs_dt = datetime.datetime.fromisoformat(r["obs_ts_utc"])
            lag = round((now.replace(tzinfo=datetime.timezone.utc) - obs_dt).total_seconds() / 60)
            r["_lag_min"] = str(lag)
        except:
            r["_lag_min"] = "?"
    if metar:
        oldest_lag = max(int(r["_lag_min"]) for r in metar if r["_lag_min"].lstrip('-').isdigit())
        metar_age = f"{len(metar)} stations | oldest reading {oldest_lag}m ago"
    else:
        metar_age = "No METAR data yet"

    # ── Signals ───────────────────────────────────────────────────────────────
    sig_rows = read_csv_tail(os.path.join(DATADIR, f"signals_{date_str}.csv"))
    latest_signals = latest_by_key(sig_rows, "ts_utc")
    trade_signals = [r for r in latest_signals if r.get("trade_signal") == "1"]
    # Also collect all trade signals seen today (any tick)
    all_trade_today = [r for r in sig_rows if r.get("trade_signal") == "1"]
    uniq_tickers = set(r["ticker"] for r in all_trade_today)
    signal_meta = (f"{len(trade_signals)} active now | {len(uniq_tickers)} unique tickers fired today"
                   if sig_rows else "No signal data yet")
    sig_tick_meta = (f"Tick: {latest_signals[0]['ts_utc'][11:19]}Z | {len(latest_signals)} contracts"
                     if latest_signals else "No data")

    # ── Prices ────────────────────────────────────────────────────────────────
    price_rows = read_csv_tail(os.path.join(DATADIR, f"prices_{date_str}.csv"))
    latest_prices = latest_by_key(price_rows, "ts_utc")
    price_meta = (f"Tick: {latest_prices[0]['ts_utc'][11:19]}Z | {len(latest_prices)} contracts"
                  if latest_prices else "No data")

    # ── File stats ────────────────────────────────────────────────────────────
    file_stats = []
    for kind in ("prices", "metar", "signals"):
        path = os.path.join(DATADIR, f"{kind}_{date_str}.csv")
        try:
            with open(path) as f:
                all_rows = list(csv.DictReader(f))
            ticks = set(r["ts_utc"][:19] for r in all_rows)
            last_tick = sorted(ticks)[-1] + "Z" if ticks else "—"
            # Stale if last tick > 5 minutes ago
            try:
                lt = datetime.datetime.fromisoformat(sorted(ticks)[-1]).replace(
                    tzinfo=datetime.timezone.utc)
                ok = (now.replace(tzinfo=datetime.timezone.utc) - lt).total_seconds() < 300
            except:
                ok = False
            file_stats.append({"name": f"{kind}_{date_str}.csv",
                                "total": len(all_rows), "last_tick": last_tick[11:],
                                "n_ticks": len(ticks), "ok": ok})
        except:
            file_stats.append({"name": f"{kind}_{date_str}.csv",
                                "total": 0, "last_tick": "—", "n_ticks": 0, "ok": False})

    return render_template_string(HTML,
        now=now_str,
        metar=metar, metar_age=metar_age,
        trade_signals=trade_signals, signal_meta=signal_meta,
        latest_signals=latest_signals[:50], sig_tick_meta=sig_tick_meta,
        prices=latest_prices[:20], price_meta=price_meta,
        file_stats=file_stats,
    )


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args()
    print(f"Dashboard running at http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, debug=False)
