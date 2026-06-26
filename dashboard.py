#!/usr/bin/env python3
"""
Weather collector dashboard — port 8099

Re-engineered to be memory-cheap: the live view reads ONLY the collector's
compact per-tick ``data/snapshot.json`` (a few hundred KB) plus the small,
bounded ``data/metar_YYYY-MM-DD.csv``.  It never parses the giant append-only
``prices_*.csv`` / ``signals_*.csv`` logs (those grow into the 100s of MB over a
day and previously OOM-thrashed the 2 GB box).

Architecture:
  * GET /          -> static HTML shell + JS (polls the API every 15 s, renders
                      client-side so the chosen sort survives each refresh).
  * GET /api/data  -> JSON {ts, age, metar, charts(svg), contracts, health}.

If snapshot.json is missing/stale (e.g. collector not yet redeployed) the API
falls back to a bounded tail-read of the CSVs so the dashboard still works.
"""
import csv, os, json, datetime, math
from flask import Flask, jsonify, render_template_string

app = Flask(__name__)
DATADIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
SNAPSHOT = os.path.join(DATADIR, "snapshot.json")

# METAR station ICAO -> Kalshi high-temp series (irregular mapping).
ICAO_TO_SERIES = {
    "KMIA": "KXHIGHMIA", "KNYC": "KXHIGHNY",  "KMDW": "KXHIGHCHI",
    "KPHL": "KXHIGHPHIL","KATL": "KXHIGHTATL","KBOS": "KXHIGHTBOS",
    "KDFW": "KXHIGHTDAL","KDCA": "KXHIGHTDC", "KHOU": "KXHIGHTHOU",
    "KLAS": "KXHIGHTLV", "KMSP": "KXHIGHTMIN","KMSY": "KXHIGHTNOLA",
    "KOKC": "KXHIGHTOKC","KPHX": "KXHIGHTPHX","KSAT": "KXHIGHTSATX",
    "KSEA": "KXHIGHTSEA","KSFO": "KXHIGHTSFO","KAUS": "KXHIGHAUS",
    "KDEN": "KXHIGHDEN", "KLAX": "KXHIGHLAX",
}

# Only a subset of stations also have a LOWEST-temperature market.
ICAO_TO_LOW_SERIES = {
    "KNYC": "KXLOWTNYC", "KMDW": "KXLOWTCHI", "KBOS": "KXLOWTBOS",
    "KDCA": "KXLOWTDC",  "KLAX": "KXLOWTLAX", "KMIA": "KXLOWTMIA",
    "KSFO": "KXLOWTSFO", "KSEA": "KXLOWTSEA", "KPHX": "KXLOWTPHX",
}

# Station ICAO -> the city name Kalshi uses for its temperature contracts.
CITY = {
    "KNYC": "New York City", "KMDW": "Chicago",      "KLAX": "Los Angeles",
    "KDEN": "Denver",        "KMIA": "Miami",        "KAUS": "Austin",
    "KPHL": "Philadelphia",  "KBOS": "Boston",       "KDCA": "Washington DC",
    "KDFW": "Dallas",        "KHOU": "Houston",      "KOKC": "Oklahoma City",
    "KPHX": "Phoenix",       "KLAS": "Las Vegas",    "KMSP": "Minneapolis",
    "KMSY": "New Orleans",   "KATL": "Atlanta",      "KSAT": "San Antonio",
    "KSEA": "Seattle",       "KSFO": "San Francisco",
}


def kalshi_url(series):
    """Public Kalshi page for a series ticker (e.g. KXHIGHNY)."""
    return f"https://kalshi.com/markets/{series.lower()}" if series else ""


# ── low-memory CSV helpers (used for the small metar file + fallback) ─────────
def read_csv_tail(path, n=4000, block=4_000_000):
    """Parse only the last ``block`` bytes of a (possibly huge) CSV."""
    try:
        with open(path) as f:
            header = f.readline()
            if not header:
                return []
            size = os.path.getsize(path)
            if size > block:
                f.seek(size - block)
                f.readline()                    # discard partial line
            cols = header.rstrip("\n").split(",")
            rows = list(csv.DictReader(f, fieldnames=cols))
        return rows[-n:]
    except Exception:
        return []


def latest_by_key(rows, key_field):
    if not rows:
        return []
    latest = rows[-1][key_field]
    return [r for r in rows if r[key_field] == latest]


def to_num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def to_int(v):
    n = to_num(v)
    return int(round(n)) if n is not None else None


HORIZON_SEC = 5 * 3600          # how far past the last reading every chart projects


# ── SVG temperature chart ────────────────────────────────────────────────────
def build_chart(icao, points, high_cuts, low_cuts, day_max, day_min,
                x_min=None, x_max=None, fc=None, now_ts=None):
    """Inline SVG: temp_f vs time with integer bin-cutoff lines.

    high_cuts : lower-edge integers of HIGH bins   -> reached when day_max >= c
    low_cuts  : upper-edge integers of LOW bins    -> reached when day_min <= c
    """
    W, H = 440, 210
    L, R, T, B = 38, 60, 14, 26
    pw, ph = W - L - R, H - T - B
    if not points:
        return f'<svg width="{W}" height="{H}"></svg>'

    xs = [p[0].timestamp() for p in points]
    ys = [p[1] for p in points]

    fc_line = fc.get("line") if fc else None     # [[t_unix, ŷ], …] from collector
    fc_band = fc.get("band") if fc else None     # [[t_unix, lo, hi], …]
    t_now = xs[-1]                               # last observation = "now" marker

    # Axis x-range: use the shared global range when given so every chart lines
    # up on the same clock (so "now" sits at different x positions per station).
    if x_min is not None and x_max is not None:
        x0, x1 = x_min, x_max
    else:
        x0, x1 = min(xs), max(xs)
        if fc_line:
            x1 = max(x1, fc_line[-1][0])         # extend axis past now into forecast
    if x1 == x0:
        x1 = x0 + 1

    allv = ys + high_cuts + low_cuts + [day_max, day_min]
    if fc_band:
        allv = allv + [b[1] for b in fc_band] + [b[2] for b in fc_band]
    lo = min(allv) - 2
    hi = max(allv) + 2
    if hi == lo:
        hi = lo + 1

    def px(t): return L + (t - x0) / (x1 - x0) * pw
    def py(v): return T + (hi - v) / (hi - lo) * ph

    p = [f'<svg viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
         f'style="background:#0b0f14;border:1px solid #21262d;border-radius:6px">']
    p.append(f'<rect x="{L}" y="{T}" width="{pw}" height="{ph}" fill="none" stroke="#21262d"/>')

    def cutline(c, reached, miss_col):
        if not (lo <= c <= hi):
            return
        y = py(c)
        col = "#3fb950" if reached else miss_col
        p.append(f'<line x1="{L}" y1="{y:.1f}" x2="{L+pw}" y2="{y:.1f}" stroke="{col}" '
                 f'stroke-width="1" stroke-dasharray="4 3" opacity="0.5"/>')
        p.append(f'<text x="{L+pw+3}" y="{y+2.5:.1f}" fill="{col}" font-size="7.5" '
                 f'font-family="monospace">{c:d}</text>')

    # HIGH bin lower-edges: reached when the running max has climbed to >= c
    for c in high_cuts:
        cutline(c, day_max >= c, "#d29922")
    # LOW bin upper-edges: reached when the running min has dropped to <= c
    for c in low_cuts:
        cutline(c, day_min <= c, "#a371f7")

    for v in (lo, (lo + hi) / 2, hi):
        p.append(f'<text x="{L-5}" y="{py(v)+3:.1f}" fill="#8b949e" font-size="9" '
                 f'text-anchor="end" font-family="monospace">{v:.0f}</text>')

    # forecast: shaded 95% prediction band + dashed central line, plus a "now" rule
    if fc_band:
        top = [f"{px(t):.1f},{py(h):.1f}" for t, _, h in fc_band]
        bot = [f"{px(t):.1f},{py(l):.1f}" for t, l, _ in reversed(fc_band)]
        p.append(f'<polygon points="{" ".join(top + bot)}" fill="#58a6ff" '
                 f'fill-opacity="0.12" stroke="none"/>')
    if fc_line:
        fpts = " ".join(f"{px(t):.1f},{py(v):.1f}" for t, v in fc_line)
        p.append(f'<polyline points="{fpts}" fill="none" stroke="#58a6ff" '
                 f'stroke-width="1.5" stroke-dasharray="5 3" opacity="0.85"/>')

    # Latest-observation rule: METAR can be tens of minutes stale, so mark when
    # the last reading actually was (dim dotted) — distinct from wall-clock now —
    # and show its age, greyed out once it's >15 min old (possibly outdated).
    if x0 <= t_now <= x1:
        xo = px(t_now)
        obs_hm = datetime.datetime.fromtimestamp(t_now, datetime.timezone.utc).strftime("%H:%M")
        age_min = round((now_ts - t_now) / 60) if now_ts is not None else None
        stale = age_min is not None and age_min > 15
        age_txt = f" · {age_min}m old" if age_min is not None else ""
        age_col = "#6e7681" if stale else "#c9d1d9"
        p.append(f'<line x1="{xo:.1f}" y1="{T}" x2="{xo:.1f}" y2="{T+ph}" '
                 f'stroke="#6e7681" stroke-width="1" stroke-dasharray="1 3" opacity="0.7"/>')
        p.append(f'<text x="{xo-2:.1f}" y="{T+ph-3:.1f}" fill="{age_col}" font-size="7" '
                 f'text-anchor="end" font-family="monospace">obs {obs_hm}Z{age_txt}</text>')

    # Actual wall-clock "now" rule — typically sits ahead of the last obs, inside
    # the forecast zone, since the latest METAR is already minutes old.
    if now_ts is not None and x0 <= now_ts <= x1:
        xn = px(now_ts)
        p.append(f'<line x1="{xn:.1f}" y1="{T}" x2="{xn:.1f}" y2="{T+ph}" '
                 f'stroke="#c9d1d9" stroke-width="1" stroke-dasharray="3 2" opacity="0.65"/>')
        p.append(f'<text x="{xn+2:.1f}" y="{T+9}" fill="#c9d1d9" font-size="7.5" '
                 f'font-family="monospace">now</text>')

    # mark the predicted daily HIGH at the predicted peak time
    if fc:
        pt = fc.get("peak_time_epoch")
        ph_v = fc.get("predicted_high_f")
        if pt is not None and ph_v is not None and x0 <= pt <= x1:
            ec = "#f0883e"
            xpk = px(pt)
            p.append(f'<circle cx="{xpk:.1f}" cy="{py(ph_v):.1f}" r="3" fill="{ec}"/>')
            p.append(f'<text x="{xpk:.1f}" y="{py(ph_v)-6:.1f}" fill="{ec}" '
                     f'font-size="8" text-anchor="middle" font-family="monospace">'
                     f'pred hi {ph_v:.0f}°</text>')

    pts = " ".join(f"{px(t):.1f},{py(v):.1f}" for t, v in zip(xs, ys))
    p.append(f'<polyline points="{pts}" fill="none" stroke="#58a6ff" stroke-width="2"/>')

    lt, lv = xs[-1], ys[-1]
    p.append(f'<circle cx="{px(lt):.1f}" cy="{py(lv):.1f}" r="3.5" fill="#58a6ff"/>')
    p.append(f'<text x="{px(lt)-6:.1f}" y="{py(lv)-7:.1f}" fill="#58a6ff" font-size="11" '
             f'text-anchor="end" font-family="monospace">{lv:g}°</text>')

    # day-max (orange) and, when there's a low market, day-min (cyan) references
    p.append(f'<line x1="{L}" y1="{py(day_max):.1f}" x2="{L+pw}" y2="{py(day_max):.1f}" '
             f'stroke="#f0883e" stroke-width="1" opacity="0.4"/>')
    if low_cuts:
        p.append(f'<line x1="{L}" y1="{py(day_min):.1f}" x2="{L+pw}" y2="{py(day_min):.1f}" '
                 f'stroke="#39c5cf" stroke-width="1" opacity="0.4"/>')

    t_start = datetime.datetime.fromtimestamp(x0, datetime.timezone.utc).strftime("%H:%M")
    t_end = datetime.datetime.fromtimestamp(x1, datetime.timezone.utc).strftime("%H:%M")
    p.append(f'<text x="{L}" y="{H-8}" fill="#8b949e" font-size="9" font-family="monospace">{t_start}Z</text>')
    p.append(f'<text x="{L+pw}" y="{H-8}" fill="#8b949e" font-size="9" text-anchor="end" '
             f'font-family="monospace">{t_end}Z</text>')
    title = CITY.get(icao, icao)
    title_txt = (f'<text x="{L}" y="11" fill="#c9d1d9" font-size="11" font-weight="bold" '
                 f'font-family="monospace" text-decoration="underline">{title}</text>')
    turl = kalshi_url(ICAO_TO_SERIES.get(icao, ""))
    p.append(f'<a href="{turl}" target="_blank">{title_txt}</a>' if turl else title_txt)
    p.append(f'<text x="{L+pw}" y="11" fill="#f0883e" font-size="10" text-anchor="end" '
             f'font-family="monospace">max {day_max:g}° / min {day_min:g}°</text>')
    p.append('</svg>')
    return "".join(p)


# ── data assembly ────────────────────────────────────────────────────────────
def load_snapshot():
    """Return (snapshot_dict_or_None, age_seconds)."""
    try:
        with open(SNAPSHOT) as f:
            snap = json.load(f)
        ts = datetime.datetime.fromisoformat(snap["ts_utc"])
        age = (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds()
        return snap, age
    except Exception:
        return None, None


def fallback_snapshot(date_str):
    """Build a snapshot-shaped dict from a bounded CSV tail (no full-file read)."""
    sig = latest_by_key(read_csv_tail(os.path.join(DATADIR, f"signals_{date_str}.csv")), "ts_utc")
    prc = latest_by_key(read_csv_tail(os.path.join(DATADIR, f"prices_{date_str}.csv")), "ts_utc")
    cutoffs = {}
    import re
    for pr in prc:
        suf = pr["ticker"].rsplit("-", 1)[-1]
        num = re.sub(r"^[A-Za-z]+", "", suf)
        try:
            cutoffs.setdefault(pr["series"], set()).add(float(num))
        except ValueError:
            pass
    ts = prc[0]["ts_utc"] if prc else (sig[0]["ts_utc"] if sig else "")
    return {"ts_utc": ts, "cutoffs": {s: sorted(v) for s, v in cutoffs.items()},
            "metar": [], "signals": sig, "prices": prc}


def build_contracts(snap):
    """Merge price + signal rows into one sortable contract list."""
    sig_by_ticker = {s["ticker"]: s for s in snap.get("signals", [])}
    out = []
    for pr in snap.get("prices", []):
        s = sig_by_ticker.get(pr["ticker"], {})
        yb, ya = to_num(pr.get("yes_bid_c")), to_num(pr.get("yes_ask_c"))
        nb, na = to_num(pr.get("no_bid_c")), to_num(pr.get("no_ask_c"))

        yes_mid = (yb + ya) / 2 if yb is not None and ya is not None else None
        if yes_mid is None:
            favored, fav_ask, fav_prob = "", None, None
        elif yes_mid >= 50:
            favored, fav_ask, fav_prob = "YES", ya, yes_mid
        else:
            favored, fav_ask, fav_prob = "NO", na, 100 - yes_mid
        margin = (100 - fav_ask) if fav_ask is not None else None

        out.append({
            "ticker": pr["ticker"],
            "series": pr.get("series", ""),
            "city": pr.get("series", "").replace("KXHIGH", "").replace("KXLOW", ""),
            "subtitle": pr.get("subtitle", ""),
            "is_low": int(to_num(pr.get("is_low")) or 0),
            "yes_bid": yb, "yes_ask": ya, "no_bid": nb, "no_ask": na,
            "favored": favored, "fav_ask": fav_ask, "fav_prob": fav_prob,
            "margin": margin,
            "volume": to_num(pr.get("volume_fp")),
            "oi": to_num(pr.get("open_interest_fp")),
            "last": to_num(pr.get("last_price_c")),
            "status": pr.get("status", ""), "result": pr.get("result", ""),
            # signal-derived (may be absent for non-cap contracts)
            "threshold": to_num(s.get("threshold")),
            "gap": to_num(s.get("gap_f")),
            "p_model": to_num(s.get("p_model")),
            "is_locked": int(to_num(s.get("is_locked")) or 0) if s else None,
            "trade_signal": int(to_num(s.get("trade_signal")) or 0) if s else 0,
            "mins_to_close": to_num(s.get("mins_to_close")),
        })
    return out


def integer_cutoffs(snap, date_str):
    """Integer bin edges per series, derived from the price strikes.

    The ticker's ``.5`` (e.g. -B88.5) is just Kalshi's label for the *midpoint*
    of the 88–89 bin; observed temps are integers, so the real cutoffs are the
    integer strikes.  HIGH bins -> lower edge (floor); LOW bins -> upper edge
    (cap), reflecting their opposite reach criteria.  Restricted to the
    in-progress measurement day; falls back to all dates if that's empty.
    """
    def collect(rows):
        high, low = {}, {}
        for pr in rows:
            fl, cp = to_int(pr.get("floor_strike")), to_int(pr.get("cap_strike"))
            if fl is None or cp is None:            # tails are unbounded -> no line
                continue
            ser = pr.get("series", "")
            if int(to_num(pr.get("is_low")) or 0):
                low.setdefault(ser, set()).add(cp)
            else:
                high.setdefault(ser, set()).add(fl)
        return high, low

    prices = snap.get("prices", [])
    today = [p for p in prices if p.get("event_date") == date_str]
    h_today, l_today = collect(today)
    h_all, l_all = collect(prices)
    # prefer today's bins per series, fall back to any if absent
    high = {s: h_today.get(s, h_all.get(s, set())) for s in set(h_today) | set(h_all)}
    low = {s: l_today.get(s, l_all.get(s, set())) for s in set(l_today) | set(l_all)}
    return high, low


def build_charts(snap, date_str):
    """SVG temp charts from the small metar CSV + integer bin cutoffs."""
    metar_rows = read_csv_tail(os.path.join(DATADIR, f"metar_{date_str}.csv"), n=4000)
    series_by_icao, latest_by_icao = {}, {}
    for r in metar_rows:
        try:
            obs = datetime.datetime.fromisoformat(r["obs_ts_utc"])
            series_by_icao.setdefault(r["icao"], {})[r["obs_ts_utc"]] = (obs, float(r["temp_f"]))
            latest_by_icao[r["icao"]] = r
        except (ValueError, KeyError):
            continue

    high_map, low_map = integer_cutoffs(snap, date_str)
    fc_map = snap.get("forecasts", {}) or {}     # icao -> forecast dict (collector)
    charts, metar_table = [], []
    now = datetime.datetime.now(datetime.timezone.utc)

    # Shared horizontal range across every chart: earliest observation of the
    # day → latest observation + forecast horizon.  Keeping x identical for all
    # stations means "now" lands at different x positions (later-reporting
    # stations sit further right), which is the intended read.
    pts_by_icao = {ic: sorted(v.values(), key=lambda p: p[0])
                   for ic, v in series_by_icao.items()}
    all_first = [p[0][0].timestamp() for p in pts_by_icao.values() if p]
    all_last = [p[-1][0].timestamp() for p in pts_by_icao.values() if p]
    gx0 = min(all_first) if all_first else None
    gx1 = (max(all_last) + HORIZON_SEC) if all_last else None

    for icao in sorted(series_by_icao):
        r = latest_by_icao[icao]
        pts = pts_by_icao[icao]
        hser = ICAO_TO_SERIES.get(icao)
        lser = ICAO_TO_LOW_SERIES.get(icao)
        high_cuts = sorted(high_map.get(hser, set())) if hser else []
        low_cuts = sorted(low_map.get(lser, set())) if lser else []
        try:
            dmax, dmin = float(r["day_max_f"]), float(r["day_min_f"])
        except (ValueError, KeyError):
            dmax = dmin = pts[-1][1] if pts else 0
        charts.append({"icao": icao,
                       "svg": build_chart(icao, pts, high_cuts, low_cuts, dmax, dmin,
                                          x_min=gx0, x_max=gx1, fc=fc_map.get(icao),
                                          now_ts=now.timestamp())})
        try:
            obs_dt = datetime.datetime.fromisoformat(r["obs_ts_utc"])
            lag = round((now - obs_dt).total_seconds() / 60)
        except Exception:
            lag = None
        metar_table.append({"icao": icao, "city": CITY.get(icao, icao),
                            "temp_f": r.get("temp_f"),
                            "day_max_f": r.get("day_max_f"), "day_min_f": r.get("day_min_f"),
                            "obs": r.get("obs_ts_utc", "")[11:16], "lag_min": lag,
                            "n_obs": r.get("n_obs_today")})
    return charts, metar_table


@app.route("/api/data")
def api_data():
    now = datetime.datetime.now(datetime.timezone.utc)
    date_str = now.strftime("%Y-%m-%d")
    snap, age = load_snapshot()
    source = "snapshot"
    if snap is None or (age is not None and age > 120):
        snap = fallback_snapshot(date_str)
        source = "fallback(csv-tail)"
        try:
            ts = datetime.datetime.fromisoformat(snap["ts_utc"])
            age = (now - ts).total_seconds()
        except Exception:
            age = None

    contracts = build_contracts(snap)
    charts, metar_table = build_charts(snap, date_str)
    n_signals = sum(1 for c in contracts if c["trade_signal"] == 1)

    # Latest-observation age per station (minutes), from the METAR table.
    lag_by_icao = {m["icao"]: m.get("lag_min") for m in metar_table}

    # Daily-high forecast summary (computed + logged by the collector each tick).
    forecasts = []
    for icao, f in (snap.get("forecasts", {}) or {}).items():
        pk = f.get("peak_time_utc", "") or ""
        forecasts.append({
            "icao": icao,
            "city": CITY.get(icao, icao),
            "series": f.get("series", ""),
            "kalshi_url": kalshi_url(f.get("series", "")),
            "obs_age_min": lag_by_icao.get(icao),
            "day_max_f": f.get("day_max_f"),
            "predicted_high_f": f.get("predicted_high_f"),
            "high_ci95_f": f.get("high_ci95_f"),
            "peak_z": pk[11:16] if len(pk) >= 16 else "",
            "peak_reached": f.get("peak_reached", 0),
            "n_obs": f.get("n_obs"),
            "model": f.get("model", ""),
        })
    forecasts.sort(key=lambda x: x["icao"])

    return jsonify({
        "ts_utc": snap.get("ts_utc", ""),
        "age_sec": round(age) if age is not None else None,
        "source": source,
        "now": now.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "metar": metar_table,
        "charts": charts,
        "contracts": contracts,
        "forecasts": forecasts,
        "n_contracts": len(contracts),
        "n_signals": n_signals,
    })


HTML = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>Weather Collector</title>
<style>
  body { font-family: monospace; background:#0d1117; color:#c9d1d9; margin:0; padding:16px; }
  h1 { color:#58a6ff; margin:0; font-size:1.3em; }
  h2 { color:#58a6ff; margin:22px 0 6px; font-size:1.05em; }
  .header { display:flex; justify-content:space-between; align-items:center; }
  .dim { color:#8b949e; } .yes { color:#3fb950; } .no { color:#f85149; } .warn { color:#d29922; }
  .legend { color:#8b949e; font-size:0.8em; margin:8px 0; }
  .legend b { font-weight:bold; }
  .chart-grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(440px,1fr)); gap:12px; }
  .chart-grid svg { width:100%; height:auto; }
  table { border-collapse:collapse; width:100%; font-size:0.82em; margin-top:6px; }
  th { background:#161b22; color:#58a6ff; padding:5px 9px; text-align:right; border-bottom:1px solid #30363d;
       cursor:pointer; user-select:none; white-space:nowrap; }
  th.txt, td.txt { text-align:left; }
  th:hover { background:#1f2730; }
  th.active { color:#fff; }
  td { padding:4px 9px; border-bottom:1px solid #21262d; text-align:right; white-space:nowrap; }
  tr:hover td { background:#161b22; }
  tr.signal td { background:#16261a; }
  tr.locked td { opacity:0.55; }
  .pill { padding:1px 7px; border-radius:9px; font-size:0.9em; background:#1c3a22; color:#3fb950; }
  .controls { margin:6px 0; font-size:0.85em; color:#8b949e; }
  select, input { background:#161b22; color:#c9d1d9; border:1px solid #30363d; border-radius:4px;
                  padding:3px 6px; font-family:monospace; }
  .stale { color:#f85149; font-weight:bold; }
  #ftable td a { color:#fff; text-decoration:none; }
  #ftable td a:hover { color:#fff; text-decoration:underline; }
</style>
</head>
<body>
<div class="header">
  <h1>Weather Collector</h1>
  <span class="dim" id="status">loading…</span>
</div>

<h2>Predicted daily high <span class="dim" id="fcast-meta"></span></h2>
<p class="legend">Diurnal harmonic forecast (24h Fourier fit), computed &amp; logged by the
  collector each tick. <b>± is the 95% interval</b>; <span class="yes">✓ peaked</span>
  means the predicted peak time has passed. &nbsp; Tick a row to show its live chart
  below; click a city to open its Kalshi market.
  &nbsp; <a href="#" id="selnone">deselect all</a> / <a href="#" id="selall2">select all</a></p>
<table id="ftable"><thead><tr>
  <th><input type="checkbox" id="selall" title="select / deselect all" checked></th>
  <th class="txt">City</th><th>Series</th><th>Obs age</th><th>Obs max °F</th><th>Pred high °F</th>
  <th>± 95%</th><th>Peak (Z)</th><th>Status</th><th>n</th><th class="txt">Model</th>
</tr></thead><tbody></tbody></table>

<h2>Live temperature charts</h2>
<p class="legend">
  <b style="color:#58a6ff">━ temp °F</b> &nbsp;|&nbsp;
  <b style="color:#d29922">┄ HIGH bin edge</b> (reached when day max ≥ line) &nbsp;|&nbsp;
  <b style="color:#a371f7">┄ LOW bin edge</b> (reached when day min ≤ line) &nbsp;|&nbsp;
  <b style="color:#3fb950">┄ reached</b> &nbsp;|&nbsp;
  <b style="color:#f0883e">━ day max</b> &nbsp;<b style="color:#39c5cf">━ day min</b> &nbsp;|&nbsp;
  <b style="color:#58a6ff">┄ diurnal forecast</b> + <b style="color:#58a6ff">95% band</b> (24h harmonic fit) &nbsp;
  <b style="color:#f0883e">● pred high</b> &nbsp;|&nbsp;
  <b style="color:#6e7681">┊ last obs</b> &nbsp; <b style="color:#c9d1d9">┊ now</b> (obs is often minutes stale)
</p>
<div class="chart-grid" id="charts"></div>

<h2>Latest METAR <span class="dim" id="metar-meta"></span></h2>
<table id="mtable"><thead><tr>
  <th class="txt">City</th><th>Station</th><th>Temp °F</th><th>Day max</th><th>Day min</th><th>Obs (Z)</th><th>Lag</th><th>Obs today</th>
</tr></thead><tbody></tbody></table>

<script>
let DATA = {};

// Chart-selection controls (master checkbox + text links).
document.getElementById('selall').onchange = e => {
  setAllSel(e.target.checked); renderForecasts(); renderCharts();
};
document.getElementById('selnone').onclick = e => {
  e.preventDefault(); setAllSel(false); renderForecasts(); renderCharts();
};
document.getElementById('selall2').onclick = e => {
  e.preventDefault(); setAllSel(true); renderForecasts(); renderCharts();
};

function renderMeta(){
  const st = document.getElementById('status');
  const age = DATA.age_sec;
  const stale = age!=null && age>90;
  st.innerHTML = `tick ${DATA.ts_utc ? DATA.ts_utc.slice(11,19)+'Z':'—'} `
    + `<span class="${stale?'stale':'dim'}">(${age==null?'?':age}s ago)</span> `
    + `&nbsp;|&nbsp; <span class="dim">${DATA.source}</span> &nbsp;|&nbsp; ${DATA.now}`;
}

// Chart selection: persist the DESELECTED set, so stations default to selected
// (including any that appear later).
let deselected = new Set(JSON.parse(localStorage.getItem('deselectedIcaos')||'[]'));
function isSel(icao){ return !deselected.has(icao); }
function persistSel(){ localStorage.setItem('deselectedIcaos', JSON.stringify([...deselected])); }
function setSel(icao,on){ on ? deselected.delete(icao) : deselected.add(icao); persistSel(); }
function setAllSel(on){
  deselected.clear();
  if(!on) (DATA.forecasts||[]).forEach(f=>deselected.add(f.icao));
  persistSel();
}

function renderCharts(){
  const sel = (DATA.charts||[]).filter(c=>isSel(c.icao));
  const host = document.getElementById('charts');
  host.innerHTML = sel.length ? sel.map(c=>c.svg).join('')
    : '<p class="dim">No stations selected — tick rows above to show charts.</p>';
}
function syncSelAll(){
  const rows = DATA.forecasts||[];
  const nSel = rows.filter(f=>isSel(f.icao)).length;
  const box = document.getElementById('selall');
  box.checked = nSel>0;
  box.indeterminate = nSel>0 && nSel<rows.length;
}
function renderForecasts(){
  const rows = (DATA.forecasts||[]).slice().sort((a,b)=>(a.city||'').localeCompare(b.city||''));
  const tb = document.querySelector('#ftable tbody');
  tb.innerHTML = rows.map(f=>{
    const ph = f.predicted_high_f==null?'':f.predicted_high_f.toFixed(1);
    const ci = f.high_ci95_f==null?'':'±'+f.high_ci95_f.toFixed(1);
    const st = f.peak_reached ? '<span class="yes">✓ peaked</span>'
                              : '<span class="warn">→ rising</span>';
    const ck = isSel(f.icao) ? 'checked' : '';
    const name = f.kalshi_url
      ? `<a href="${f.kalshi_url}" target="_blank" rel="noopener">${f.city||f.icao}</a>`
      : (f.city||f.icao);
    const age = f.obs_age_min;
    const ageStale = age!=null && age>15;
    const ageCell = `<td style="color:${ageStale?'#6e7681':'#c9d1d9'}">`
      + `${age==null?'—':age+'m'}</td>`;
    return `<tr><td><input type="checkbox" class="selbox" data-icao="${f.icao}" ${ck}></td>`
      + `<td class="txt"><b>${name}</b></td>`
      + `<td class="dim">${f.series||''}</td>${ageCell}<td>${f.day_max_f??''}</td>`
      + `<td style="color:#f0883e"><b>${ph}</b></td><td class="dim">${ci}</td>`
      + `<td>${f.peak_z||''}${f.peak_z?'Z':''}</td><td>${st}</td>`
      + `<td class="dim">${f.n_obs??''}</td><td class="txt dim">${f.model||''}</td></tr>`;
  }).join('');
  tb.querySelectorAll('.selbox').forEach(b => b.onchange = () => {
    setSel(b.dataset.icao, b.checked); syncSelAll(); renderCharts();
  });
  syncSelAll();
  document.getElementById('fcast-meta').textContent = `— ${rows.length} stations`;
}
function renderMetar(){
  const tb = document.querySelector('#mtable tbody');
  tb.innerHTML = (DATA.metar||[]).map(m=>{
    const lagCls = m.lag_min==null?'dim':(m.lag_min>90?'no':(m.lag_min>45?'warn':'yes'));
    return `<tr><td class="txt"><b>${m.city||m.icao}</b></td><td class="txt dim">${m.icao}</td><td>${m.temp_f??''}</td>`
      + `<td class="warn">${m.day_max_f??''}</td><td style="color:#58a6ff">${m.day_min_f??''}</td>`
      + `<td class="dim">${m.obs}Z</td><td class="${lagCls}">${m.lag_min==null?'?':m.lag_min+'m'}</td>`
      + `<td class="dim">${m.n_obs??''}</td></tr>`;
  }).join('');
  document.getElementById('metar-meta').textContent = `— ${(DATA.metar||[]).length} stations`;
}

async function refresh(){
  try {
    const r = await fetch('/api/data', {cache:'no-store'});
    DATA = await r.json();
    renderMeta(); renderForecasts(); renderCharts(); renderMetar();
  } catch(e){ document.getElementById('status').innerHTML='<span class="stale">fetch error</span>'; }
}

refresh();
setInterval(refresh, 15000);
</script>
</body>
</html>"""


@app.route("/")
def index():
    return render_template_string(HTML)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args()
    print(f"Dashboard running at http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, debug=False, threaded=True)
