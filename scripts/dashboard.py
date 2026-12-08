#!/usr/bin/env python3
"""
Weather collector dashboard — LEGACY as a server; LIVE as a library.

``live_dashboard.py`` is what actually serves port 8099 now (it imports this
module for chart/SVG/table helpers). Running this file standalone still works
but shows the old hourly-METAR view — don't develop against it.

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
import csv, os, json, datetime, math, bisect
from flask import Flask, jsonify, render_template_string

app = Flask(__name__)
DATADIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
SNAPSHOT = os.path.join(DATADIR, "snapshot.json")

# METAR station ICAO -> Kalshi high-temp series (irregular mapping).
ICAO_TO_SERIES = {
    "KMIA": "KXHIGHMIA", "KMDW": "KXHIGHCHI",
    "KPHL": "KXHIGHPHIL","KATL": "KXHIGHTATL","KBOS": "KXHIGHTBOS",
    "KDFW": "KXHIGHTDAL","KDCA": "KXHIGHTDC", "KHOU": "KXHIGHTHOU",
    "KLAS": "KXHIGHTLV", "KMSP": "KXHIGHTMIN","KMSY": "KXHIGHTNOLA",
    "KOKC": "KXHIGHTOKC","KPHX": "KXHIGHTPHX","KSAT": "KXHIGHTSATX",
    "KSEA": "KXHIGHTSEA","KSFO": "KXHIGHTSFO","KAUS": "KXHIGHAUS",
    "KDEN": "KXHIGHDEN", "KLAX": "KXHIGHLAX",
}

# Only a subset of stations also have a LOWEST-temperature market.
ICAO_TO_LOW_SERIES = {
    "KMDW": "KXLOWTCHI", "KBOS": "KXLOWTBOS",
    "KDCA": "KXLOWTDC",  "KLAX": "KXLOWTLAX", "KMIA": "KXLOWTMIA",
    "KSFO": "KXLOWTSFO", "KSEA": "KXLOWTSEA", "KPHX": "KXLOWTPHX",
}

# Station ICAO -> the city name Kalshi uses for its temperature contracts.
CITY = {
    "KMDW": "Chicago",       "KLAX": "Los Angeles",
    "KDEN": "Denver",        "KMIA": "Miami",        "KAUS": "Austin",
    "KPHL": "Philadelphia",  "KBOS": "Boston",       "KDCA": "Washington DC",
    "KDFW": "Dallas",        "KHOU": "Houston",      "KOKC": "Oklahoma City",
    "KPHX": "Phoenix",       "KLAS": "Las Vegas",    "KMSP": "Minneapolis",
    "KMSY": "New Orleans",   "KATL": "Atlanta",      "KSAT": "San Antonio",
    "KSEA": "Seattle",       "KSFO": "San Francisco",
}


# Kalshi HIGH series ticker -> city name (reverse of ICAO_TO_SERIES via CITY).
CITY_BY_SERIES = {ser: CITY.get(ic, ic) for ic, ser in ICAO_TO_SERIES.items()}


def kalshi_url(series):
    """Public Kalshi page for a series ticker (e.g. KXHIGHCHI)."""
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
# MADIS hfmetar temperature is whole-°C (round-to-nearest), so each reading is
# uniform over ±0.5°C = ±0.9°F.  We render that band rather than a bare point.
Q_HALF_F = 0.9


# ── SVG temperature chart ────────────────────────────────────────────────────
def _fmt_age(s):
    """Human-readable age: raw seconds under 90s, else whole minutes."""
    return f"{s}s" if s < 90 else f"{round(s/60)}m"


def high_bin_label(temp_f, high_cuts):
    """Short label for the Kalshi HIGH bin a temperature settles in.

    Settlement rounds the daily-high (a continuous rolling-5-min value) to whole
    °F *first*, using NWS round-half-up, then picks the bin.  HIGH bins are 2°F
    wide pairs ``[floor, floor+1]``; ``high_cuts`` are those floor strikes (their
    parity varies by city — Denver floors are odd, Chicago even — so the pair is
    read from the cuts, never assumed).  Values past the outermost bins fall in
    the unbounded "or above" / "or below" tails.
    """
    if temp_f is None:
        return ""
    r = int(math.floor(temp_f + 0.5))          # round half up (NWS CLI convention)
    floors = sorted(high_cuts)
    if not floors:
        return ""
    if r < floors[0]:
        return f"≤{floors[0] - 1}°"            # bottom tail ("X or below")
    if r > floors[-1] + 1:
        return f"{floors[-1] + 2}°+"           # top tail ("X or above")
    f = floors[bisect.bisect_right(floors, r) - 1]   # largest floor ≤ r
    return f"{f}–{f + 1}°"


# ── METAR present-weather → plain English ────────────────────────────────────
_WX_INTENS = {"-": "light", "+": "heavy"}
_WX_PHEN = {  # phenomena (precip + obscurations + other)
    "DZ": "drizzle", "RA": "rain", "SN": "snow", "SG": "snow grains",
    "IC": "ice crystals", "PL": "ice pellets", "GR": "hail", "GS": "small hail",
    "UP": "unknown precip", "BR": "mist", "FG": "fog", "FU": "smoke",
    "VA": "volcanic ash", "DU": "dust", "SA": "sand", "HZ": "haze", "PY": "spray",
    "SQ": "squalls", "FC": "funnel cloud", "SS": "sandstorm", "DS": "duststorm",
    "PO": "dust whirls",
}
_WX_PRECIP = {"DZ", "RA", "SN", "SG", "IC", "PL", "GR", "GS", "UP"}


def _decode_wx_group(g):
    """One METAR weather group (e.g. '-RA', '+TSRA', 'BCFG', 'VCSH') → English."""
    vicinity = g.startswith("VC")
    if vicinity:
        g = g[2:]
    intens = ""
    if g[:1] in _WX_INTENS:
        intens, g = _WX_INTENS[g[:1]], g[1:]
    toks = [g[i:i + 2] for i in range(0, len(g), 2)]
    descs = [t for t in toks if t in ("MI", "BC", "PR", "DR", "BL", "SH", "TS", "FZ")]
    phens = [_WX_PHEN[t] for t in toks if t in _WX_PHEN]
    pw = " and ".join(phens)
    if "TS" in descs:
        s = f"thunderstorm with {pw}" if pw else "thunderstorm"
    elif "SH" in descs:
        s = f"{pw} showers" if pw else "showers"
    elif "FZ" in descs:
        s = f"freezing {pw}" if pw else "freezing"
    elif "BC" in descs:
        s = f"patches of {pw}"
    elif "MI" in descs:
        s = f"shallow {pw}"
    elif "BL" in descs:
        s = f"blowing {pw}"
    elif "DR" in descs:
        s = f"low drifting {pw}"
    elif "PR" in descs:
        s = f"partial {pw}"
    else:
        s = pw or "weather"
    if intens:
        s = f"{intens} {s}"
    if vicinity:
        s += " nearby"
    return s


def decode_wx(code):
    """Full METAR present-weather string (space-separated groups) → English phrase."""
    groups = [g for g in (code or "").split() if g]
    return ", ".join(_decode_wx_group(g) for g in groups)


def wx_has_precip(code):
    """True if the present-weather string contains precipitation reaching the ground."""
    return bool(code) and any(t in code for t in _WX_PRECIP)


def build_chart(icao, points, high_cuts, low_cuts, day_max, day_min,
                x_min=None, x_max=None, fc=None, now_ts=None, settled_high=None,
                data_age_sec=None, hourly_points=None, tz=None, tz_label=None, wx=None,
                ens=None):
    """Inline SVG: temp_f vs time with integer bin-cutoff lines.

    Time-axis labels are drawn in ``tz`` (a tzinfo) with the suffix ``tz_label``
    (e.g. "ET"); when ``tz`` is None they fall back to UTC with a "Z" suffix.

    high_cuts : lower-edge integers of HIGH bins   -> reached when day_max >= c
    low_cuts  : upper-edge integers of LOW bins    -> reached when day_min <= c
    hourly_points : optional [(epoch_s, temp_f)] of the official hourly METAR obs,
        drawn as bigger hollow dots in the series colour over the 5-min line.
    """
    W, H = 440, 210
    L, R, T, B = 38, 60, 28, 26   # T leaves room for two header lines (max / pred hi)
    pw, ph = W - L - R, H - T - B
    if not points:
        return f'<svg width="{W}" height="{H}"></svg>'

    xs = [p[0].timestamp() for p in points]
    ys = [p[1] for p in points]

    # time-axis labels in local time (tz) with a "ET"-style suffix, else UTC "Z"
    _axis_tz = tz if tz is not None else datetime.timezone.utc
    _zlab = (f" {tz_label}" if tz_label else "") if tz is not None else "Z"
    def _hm(ep):
        return datetime.datetime.fromtimestamp(ep, _axis_tz).strftime("%H:%M")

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
    if hourly_points:
        allv = allv + [v for _, v in hourly_points]
    if settled_high is not None:
        allv = allv + [settled_high]
    if fc_band:
        allv = allv + [b[1] for b in fc_band] + [b[2] for b in fc_band]
    # ensemble overlay points participate in the y-range so the (deliberately
    # off-level) overlay stays on-chart when toggled on
    ens_curve = ens.get("curve") if ens else None
    ens_band = ens.get("band") if ens else None
    if ens_curve:
        allv = allv + [v for t, v in ens_curve if x_min is None or x_min <= t <= x_max]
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

    # Multi-model ensemble overlay (pink): faint member envelope + mean diurnal
    # curve + peak marker.  Wrapped in a class="ens-overlay" group, hidden by
    # default; the per-chart "ensemble" checkbox toggles its display.  Its absolute
    # level is NOT trusted (model grid temp ≠ ASOS); it's a shape/timing cross-check.
    if ens_curve:
        EC = "#f778ba"
        g = ['<g class="ens-overlay" style="display:none">']
        vis = [(t, v) for t, v in ens_curve if x0 <= t <= x1]
        if ens_band:
            bvis = [(t, l, hh) for t, l, hh in ens_band if x0 <= t <= x1]
            if bvis:
                topb = [f"{px(t):.1f},{py(hh):.1f}" for t, _, hh in bvis]
                botb = [f"{px(t):.1f},{py(l):.1f}" for t, l, _ in reversed(bvis)]
                g.append(f'<polygon points="{" ".join(topb + botb)}" fill="{EC}" '
                         f'fill-opacity="0.08" stroke="none"/>')
        if vis:
            epts = " ".join(f"{px(t):.1f},{py(v):.1f}" for t, v in vis)
            g.append(f'<polyline points="{epts}" fill="none" stroke="{EC}" '
                     f'stroke-width="1.4" stroke-dasharray="2 2" opacity="0.9"/>')
            # peak marker at the ensemble-mean curve's max within the visible window
            pt_t, pt_v = max(vis, key=lambda tv: tv[1])
            g.append(f'<circle cx="{px(pt_t):.1f}" cy="{py(pt_v):.1f}" r="4" fill="none" '
                     f'stroke="{EC}" stroke-width="1.6"/>')
            ptm = ens.get("peak_temp_mean")
            psd = ens.get("peak_temp_sd")
            if ptm is not None:
                lbl = f"ens {ptm:g}°±{psd:g}" if psd is not None else f"ens {ptm:g}°"
                g.append(f'<text x="{L+pw}" y="35" fill="{EC}" font-size="9" '
                         f'text-anchor="end" font-family="monospace">{lbl}</text>')
        g.append('</g>')
        p.append("".join(g))

    # Latest-observation rule: METAR can be tens of minutes stale, so mark when
    # the last reading actually was (dim dotted) — distinct from wall-clock now —
    # and show its age, greyed out once it's >15 min old (possibly outdated).
    if x0 <= t_now <= x1:
        xo = px(t_now)
        obs_hm = _hm(t_now)
        if data_age_sec is not None:        # explicit obs-age supplied by caller
            age_sec = round(data_age_sec)
        else:
            age_sec = round(now_ts - t_now) if now_ts is not None else None
        stale = age_sec is not None and age_sec > 900   # >15 min ⇒ possibly outdated
        age_txt = f" · {_fmt_age(age_sec)} old" if age_sec is not None else ""
        age_col = "#6e7681" if stale else "#c9d1d9"
        p.append(f'<line x1="{xo:.1f}" y1="{T}" x2="{xo:.1f}" y2="{T+ph}" '
                 f'stroke="#6e7681" stroke-width="1" stroke-dasharray="1 3" opacity="0.7"/>')
        p.append(f'<text x="{xo-2:.1f}" y="{T+ph-3:.1f}" fill="{age_col}" font-size="7" '
                 f'text-anchor="end" font-family="monospace">obs {obs_hm}{_zlab}{age_txt}</text>')

    # Actual wall-clock "now" rule — typically sits ahead of the last obs, inside
    # the forecast zone, since the latest METAR is already minutes old.
    if now_ts is not None and x0 <= now_ts <= x1:
        xn = px(now_ts)
        p.append(f'<line x1="{xn:.1f}" y1="{T}" x2="{xn:.1f}" y2="{T+ph}" '
                 f'stroke="#c9d1d9" stroke-width="1" stroke-dasharray="3 2" opacity="0.65"/>')

    # 5-min series drawn as a ±0.9°F quantization ribbon (each whole-°C reading is an
    # interval, not a point) with a thin centre line.  A ribbon is the readable form
    # of a per-point error bar at ~200-point density; an explicit error-bar tick is
    # added on the latest reading below.
    top = " ".join(f"{px(t):.1f},{py(v + Q_HALF_F):.1f}" for t, v in zip(xs, ys))
    bot = " ".join(f"{px(t):.1f},{py(v - Q_HALF_F):.1f}" for t, v in zip(reversed(xs), reversed(ys)))
    p.append(f'<polygon points="{top} {bot}" fill="#58a6ff" fill-opacity="0.18" stroke="none"/>')
    pts = " ".join(f"{px(t):.1f},{py(v):.1f}" for t, v in zip(xs, ys))
    p.append(f'<polyline points="{pts}" fill="none" stroke="#58a6ff" stroke-width="1.2" opacity="0.6"/>')

    # official hourly METAR obs: bigger hollow dots in the series colour, scattered
    # over the 5-min jagged line (same temperature, coarser official cadence).
    if hourly_points:
        for t, v in hourly_points:
            if x0 <= t <= x1 and lo <= v <= hi:
                p.append(f'<circle cx="{px(t):.1f}" cy="{py(v):.1f}" r="4" fill="none" '
                         f'stroke="#58a6ff" stroke-width="1.4"/>')

    lt, lv = xs[-1], ys[-1]
    # explicit ±0.9°F error bar on the latest reading (caps + whisker)
    xl = px(lt)
    p.append(f'<line x1="{xl:.1f}" y1="{py(lv-Q_HALF_F):.1f}" x2="{xl:.1f}" y2="{py(lv+Q_HALF_F):.1f}" '
             f'stroke="#58a6ff" stroke-width="1.3"/>')
    for cap in (lv - Q_HALF_F, lv + Q_HALF_F):
        p.append(f'<line x1="{xl-3:.1f}" y1="{py(cap):.1f}" x2="{xl+3:.1f}" y2="{py(cap):.1f}" '
                 f'stroke="#58a6ff" stroke-width="1.3"/>')
    p.append(f'<circle cx="{xl:.1f}" cy="{py(lv):.1f}" r="3.5" fill="#58a6ff"/>')
    # current temperature, parked in the bottom-right corner rather than beside the
    # last-obs dot (which crowds the predicted-high marker and obs label there)
    p.append(f'<text x="{L+pw:.1f}" y="{T+ph-5:.1f}" fill="#58a6ff" font-size="13" '
             f'font-weight="bold" text-anchor="end" font-family="monospace">{lv:g}°</text>')

    # day-max (orange) drawn as a ±0.9°F band (the running max is itself a quantized
    # reading), with the midpoint line on top; day-min (cyan) when there's a low market
    p.append(f'<rect x="{L}" y="{py(day_max+Q_HALF_F):.1f}" width="{pw}" '
             f'height="{abs(py(day_max-Q_HALF_F)-py(day_max+Q_HALF_F)):.1f}" '
             f'fill="#f0883e" fill-opacity="0.12"/>')
    p.append(f'<line x1="{L}" y1="{py(day_max):.1f}" x2="{L+pw}" y2="{py(day_max):.1f}" '
             f'stroke="#f0883e" stroke-width="1" opacity="0.5"/>')
    if low_cuts:
        p.append(f'<line x1="{L}" y1="{py(day_min):.1f}" x2="{L+pw}" y2="{py(day_min):.1f}" '
                 f'stroke="#39c5cf" stroke-width="1" opacity="0.4"/>')

    # predicted daily HIGH — purple dot at (predicted peak time, predicted high),
    # drawn last so it stays visible on top of the orange day-max line and the
    # forecast band.  The value itself is shown in the header line.
    if fc:
        pt = fc.get("peak_time_epoch")
        ph_v = fc.get("predicted_high_f")
        if pt is not None and ph_v is not None:
            # Keep the existing display range (never stretch the y-axis to the pred
            # high); clamp the marker's height into the plot so it stays on-chart.
            cy = max(T, min(T + ph, py(ph_v)))
            # larger HOLLOW circle so it and the orange day-max line stay separately
            # visible where they overlap (pred-high often equals the running max).
            if x0 <= pt <= x1:
                # peak time is on-screen: solid outline at its true (time, height)
                p.append(f'<circle cx="{px(pt):.1f}" cy="{cy:.1f}" r="5.5" '
                         f'fill="none" stroke="#bc8cff" stroke-width="1.7"/>')
            else:
                # peak is later than (or before) the visible window — park the circle
                # at the near edge at the predicted-high HEIGHT, with a DOTTED outline
                # to signal that only its height is meaningful, not its time position.
                edge = L + pw if pt > x1 else L
                p.append(f'<circle cx="{edge:.1f}" cy="{cy:.1f}" r="5.5" '
                         f'fill="none" stroke="#bc8cff" stroke-width="1.7" '
                         f'stroke-dasharray="2 2.5"/>')

    # settled daily HIGH (authoritative CLI / reconciled max) — bold green rule.
    if settled_high is not None and lo <= settled_high <= hi:
        ys_ = py(settled_high)
        p.append(f'<line x1="{L}" y1="{ys_:.1f}" x2="{L+pw}" y2="{ys_:.1f}" '
                 f'stroke="#3fb950" stroke-width="1.5" opacity="0.9"/>')
        p.append(f'<text x="{L+pw+3}" y="{ys_-2:.1f}" fill="#3fb950" font-size="7.5" '
                 f'font-family="monospace">settled {settled_high:g}°</text>')

    t_start = _hm(x0)
    t_end = _hm(x1)
    p.append(f'<text x="{L}" y="{H-8}" fill="#8b949e" font-size="9" font-family="monospace">{t_start}{_zlab}</text>')
    p.append(f'<text x="{L+pw}" y="{H-8}" fill="#8b949e" font-size="9" text-anchor="end" '
             f'font-family="monospace">{t_end}{_zlab}</text>')
    title = CITY.get(icao, icao)
    title_txt = (f'<text x="{L}" y="11" fill="#c9d1d9" font-size="11" font-weight="bold" '
                 f'font-family="monospace" text-decoration="underline">{title}</text>')
    turl = kalshi_url(ICAO_TO_SERIES.get(icao, ""))
    p.append(f'<a href="{turl}" target="_blank">{title_txt}</a>' if turl else title_txt)

    # Header line 1: running 5-min max so far + the bin it currently settles, plus
    # day-min for low markets.  Header line 2: predicted daily high + its bin
    # (moved up from the in-chart peak marker so both bins read at a glance).
    # MADIS-max as an uncertainty-aware interval: the running max is a quantized
    # reading, so report midpoint ±0.9°F and the settled whole-°F range it spans
    # (round-half-up of the band edges).  The point estimate is the MIDPOINT, never
    # the upper bound — the true peak is as likely to sit at the low end (Vegas).
    lo_set = int(math.floor((day_max - Q_HALF_F) + 0.5))
    hi_set = int(math.floor((day_max + Q_HALF_F) + 0.5))
    rng = f"{lo_set}°" if lo_set == hi_set else f"{lo_set}–{hi_set}°"
    mx_txt = f"MADIS-max {day_max:g}° ±0.9 ({rng})"
    if low_cuts:
        mx_txt += f" · min {day_min:g}°"
    p.append(f'<text x="{L+pw}" y="11" fill="#f0883e" font-size="10" text-anchor="end" '
             f'font-family="monospace">{mx_txt}</text>')
    ph_v = fc.get("predicted_high_f") if fc else None
    if ph_v is not None:
        ph_bin = high_bin_label(ph_v, high_cuts)
        ph_txt = f"pred hi {ph_v:g}° → {ph_bin}" if ph_bin else f"pred hi {ph_v:g}°"
        # flag when present weather (rain/fog) capped the remaining rise + widened
        # the band, so the lower pred-high is read as deliberate, not a glitch.
        wx_adj = fc.get("wx_adj")
        if wx_adj:
            ph_txt += f" ⚠{wx_adj}"
        p.append(f'<text x="{L+pw}" y="23" fill="#58a6ff" font-size="10" text-anchor="end" '
                 f'font-family="monospace">{ph_txt}</text>')

    # Precipitation indicator (left of header line 2), in plain English.  Active
    # precip — rain, snow, thunder — flattens and cools the curve and makes the daily
    # high hard to forecast, so flag it for trading judgment.  Colour: red thunder,
    # blue rain/drizzle, pale snow/ice, grey obscuration (fog/mist/haze, no precip),
    # green dry.  Appends hourly precip and low visibility in words when reported.
    if wx is not None:
        code = (wx.get("wx") or "").strip()
        precip = wx_has_precip(code) or "SH" in code or "TS" in code
        try:
            vis = float(str(wx.get("visib")).rstrip("+"))
        except (TypeError, ValueError):
            vis = None
        pin = wx.get("precip_in")
        if code:
            phrase = decode_wx(code)
            if precip:
                col = ("#f85149" if "TS" in code else
                       "#79c0ff" if any(t in code for t in ("RA", "DZ")) else "#d2e0ff")
                if isinstance(pin, (int, float)) and pin > 0:
                    phrase += f" · {pin:g} in/hr"
                if vis is not None and vis <= 3:
                    phrase += f" · vis {vis:g} mi"
            else:
                col = "#8b949e"                          # obscuration only, no precip
        else:
            col, phrase = "#3fb950", "Dry"
        phrase = phrase[:1].upper() + phrase[1:]          # sentence-case
        # Dewpoint depression T−Td: how far the air is from saturation, i.e. how much
        # solar-heating headroom remains and whether a wet day is drying out (large &
        # rising = clearing/recovering; near 0 = saturated, still raining/foggy).
        t_f, td_f = wx.get("temp"), wx.get("dewp")
        if isinstance(t_f, (int, float)) and isinstance(td_f, (int, float)):
            sp = t_f - td_f
            phrase += f" · T−Td {sp:.0f}°"
        p.append(f'<text x="{L}" y="23" fill="{col}" font-size="9" '
                 f'font-family="monospace">{phrase}</text>')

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
            "floor_strike": to_num(pr.get("floor_strike")),
            "cap_strike": to_num(pr.get("cap_strike")),
            "yes_bid": yb, "yes_ask": ya, "no_bid": nb, "no_ask": na,
            "favored": favored, "fav_ask": fav_ask, "fav_prob": fav_prob,
            "margin": margin,
            "volume": to_num(pr.get("volume_fp")),
            "oi": to_num(pr.get("open_interest_fp")),
            "last": to_num(pr.get("last_price_c")),
            "event_date": pr.get("event_date", ""),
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


def build_opportunities(snap, contracts, date_str):
    """Surface HIGH contracts the forecast says are out of reach.

    The 95% prediction band's highest point (top of the shaded region, often
    larger than the central predicted-high and at a different time) is the upper
    bound on where the day's max could plausibly land.  A HIGH bin whose *lower*
    bound (floor_strike) sits at/above that band top should resolve NO — so any
    non-trivial YES price on it is a potential mispricing worth a look.
    """
    forecasts = snap.get("forecasts", {}) or {}
    # series ticker -> top of the 95% band (max upper-edge over the curve)
    band_top = {}
    for icao, f in forecasts.items():
        ser = f.get("series") or ICAO_TO_SERIES.get(icao)
        band = f.get("band") or []
        if not ser or not band:
            continue
        try:
            band_top[ser] = max(b[2] for b in band)
        except (IndexError, TypeError, ValueError):
            continue

    opps = []
    for c in contracts:
        if c["is_low"]:                              # high-temp forecast only
            continue
        if c["event_date"] and c["event_date"] != date_str:
            continue                                 # band only bounds today's max
        ser = c["series"]
        fb = band_top.get(ser)
        fl = c["floor_strike"]
        if fb is None or fl is None or fl < fb:
            continue
        # price = cost to take the favored (NO) side; YES ask is the mispricing.
        opps.append({
            "ticker": c["ticker"], "series": ser,
            "city": CITY_BY_SERIES.get(ser, ser),
            "kalshi_url": kalshi_url(ser),
            "subtitle": c["subtitle"],
            "floor_strike": fl, "cap_strike": c["cap_strike"],
            "band_top_f": round(fb, 1),
            "gap_f": round(fl - fb, 1),
            "yes_bid": c["yes_bid"], "yes_ask": c["yes_ask"],
            "no_bid": c["no_bid"], "no_ask": c["no_ask"],
            "last": c["last"], "volume": c["volume"], "oi": c["oi"],
        })
    return opps


def yes_prob(dist, floor, cap):
    """Model P(YES) for a HIGH bin, summing the daily-high distribution.

    Kalshi HIGH contracts come in three shapes, identified by which strike is set:
      * both floor & cap  -> "F° to C°"      YES iff floor <= high <= cap
      * cap only          -> "C-1° or below" YES iff high <= cap-1
      * floor only        -> "F+1° or above" YES iff high >= floor+1
    """
    if floor is not None and cap is not None:
        return sum(p for k, p in dist.items() if floor <= k <= cap)
    if cap is not None:
        return sum(p for k, p in dist.items() if k <= cap - 1)
    if floor is not None:
        return sum(p for k, p in dist.items() if k >= floor + 1)
    return None


def condition_dist_floor(dist, floor_f):
    """Condition a daily-high distribution on ``high >= floor_f`` and renormalize.

    The METAR 6-hour-max group proves the station already reached ``floor_f``, so any
    mass the model still puts below it belongs to outcomes that can no longer happen.
    Simply zeroing those bins (the old behavior) silently deleted that mass and left
    every surviving bin under-weighted — a NO on the true settling bin kept looking
    cheap after the very correction meant to rule it out.  Renormalizing moves the
    dead mass onto the surviving bins instead.  If the floor invalidates the entire
    distribution (model badly wrong), return it unchanged rather than divide by zero.
    """
    if floor_f is None or not dist:
        return dist
    kept = {k: v for k, v in dist.items() if k >= floor_f}
    tot = sum(kept.values())
    if tot <= 0:
        return dist
    return {k: v / tot for k, v in kept.items()}


def build_model_markets(snap, floors=None):
    """Per-city model-vs-market table for the daily-high bins.

    For each station with a forecast distribution (``high_dist``), pair every
    HIGH contract for the matching event date with: the market-implied prob
    (YES mid), the model prob (from the running-max Monte-Carlo), and the edge
    (model − market).  Grouped by city, one small table each.

    ``floors`` (optional) maps a HIGH series ticker -> a hard lower bound on the
    settled daily high in whole °F, derived from the METAR 6-hour-max group.  Any
    bin whose entire range sits below that floor (``cap < floor``) is impossible —
    the day already reached a temperature it can't fall under — so it is flagged
    ``impossible`` and its model prob is pinned to 0 (the UI strikes it out).  The
    distribution itself is conditioned on ``high >= floor`` (renormalized) first, so
    the impossible mass is redistributed onto the bins that can still settle.
    """
    floors = floors or {}
    fc = snap.get("forecasts", {}) or {}
    info = {}
    for icao, f in fc.items():
        dist = f.get("high_dist")
        ser = f.get("series")
        if not dist or not ser:
            continue
        info[ser] = {
            "dist": {int(k): v for k, v in dist.items()}, "icao": icao,
            "city": CITY.get(icao, icao), "kalshi_url": kalshi_url(ser),
            "event_date": f.get("event_date", ""),
            "pred_hi": f.get("predicted_high_f"), "obs_max": f.get("day_max_f"),
        }

    by_ser = {}
    for pr in snap.get("prices", []):
        ser = pr.get("series", "")
        if ser not in info:
            continue
        if int(to_num(pr.get("is_low")) or 0):
            continue
        if pr.get("event_date", "") != info[ser]["event_date"]:
            continue
        by_ser.setdefault(ser, []).append(pr)

    out = []
    for ser, prs in by_ser.items():
        meta = info[ser]
        floor_f = floors.get(ser)
        dist = condition_dist_floor(meta["dist"], floor_f)
        rows = []
        for pr in prs:
            floor, cap = to_int(pr.get("floor_strike")), to_int(pr.get("cap_strike"))
            mp = yes_prob(dist, floor, cap)
            if mp is None:
                continue
            # The 6-hour-max group is a confirmed temperature the station already
            # reached, so the settled high cannot be below it: a bin is impossible
            # (model prob 0) when the TOP of its YES range is below that floor.  The
            # top is ``cap`` for an "F° to C°" bin but ``cap-1`` for a cap-only
            # "C-1° or below" tail (its YES set is high ≤ cap-1, not ≤ cap) — using
            # ``cap`` there missed the boundary case (e.g. floor reached 92 leaves
            # "91° or below" impossible, yet cap=92 < 92 is False).  Floor-only
            # "or above" tails are never impossible from a lower floor.
            bin_top = None
            if cap is not None:
                bin_top = cap if floor is not None else cap - 1
            impossible = (floor_f is not None and bin_top is not None and bin_top < floor_f)
            if impossible:
                mp = 0.0
            yb, ya = to_num(pr.get("yes_bid_c")), to_num(pr.get("yes_ask_c"))
            kp = ((yb + ya) / 200.0) if (yb is not None and ya is not None) else None
            rows.append({
                "subtitle": pr.get("subtitle", ""),
                "floor": floor, "cap": cap,
                "sort": floor if floor is not None
                else (cap - 1 if cap is not None else -999),
                "kalshi_p": kp, "model_p": round(mp, 4),
                "misprice": round(mp - kp, 4) if kp is not None else None,
                "impossible": impossible,
                "yes_bid": yb, "yes_ask": ya,
                "ticker": pr.get("ticker", ""),
                "volume": to_num(pr.get("volume_fp")),
            })
        rows.sort(key=lambda r: r["sort"])
        out.append({
            "series": ser, "icao": meta["icao"],
            "city": meta["city"], "kalshi_url": meta["kalshi_url"],
            "event_date": meta["event_date"], "pred_hi": meta["pred_hi"],
            "obs_max": meta["obs_max"], "six_floor_f": floor_f, "rows": rows,
        })
    out.sort(key=lambda g: g["city"])
    return out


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
    opportunities = build_opportunities(snap, contracts, date_str)
    model_markets = build_model_markets(snap, floors=snap.get("six_floors"))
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
        "opportunities": opportunities,
        "model_markets": model_markets,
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
  .mm-grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(270px,1fr)); gap:10px; }
  .mm-card { border:1px solid #21262d; border-radius:6px; padding:6px 9px; background:#0b0f14; }
  .mm-h { display:flex; justify-content:space-between; align-items:baseline; margin-bottom:2px; }
  .mm-h a { color:#fff; text-decoration:none; } .mm-h a:hover { text-decoration:underline; }
  table.mm-t { margin-top:2px; font-size:0.82em; }
  table.mm-t th { padding:2px 6px; } table.mm-t td { padding:2px 6px; }
  table.mm-t tr.mm-buy td  { background:#10301c; color:#3fb950; font-weight:bold; }
  table.mm-t tr.mm-sell td { background:#3a1418; color:#f85149; font-weight:bold; }
  table.mm-t tr.mm-imp td  { color:#484f58; text-decoration:line-through; background:#0b0f14; font-weight:normal; }
  .pill { padding:1px 7px; border-radius:9px; font-size:0.9em; background:#1c3a22; color:#3fb950; }
  .controls { margin:6px 0; font-size:0.85em; color:#8b949e; }
  select, input { background:#161b22; color:#c9d1d9; border:1px solid #30363d; border-radius:4px;
                  padding:3px 6px; font-family:monospace; }
  .stale { color:#f85149; font-weight:bold; }
  #ftable td a, #otable td a { color:#fff; text-decoration:none; }
  #ftable td a:hover, #otable td a:hover { color:#fff; text-decoration:underline; }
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

<h2>Model vs market — daily-high bins <span class="dim" id="mm-meta"></span></h2>
<p class="legend">Per city, each Kalshi daily-high bin with the <b>market-implied probability</b>
  (YES mid), our <b>model probability</b> from the running-max Monte-Carlo, and the
  <b>edge</b> = model − market (percentage points). Rows are highlighted when |edge| ≥ 8 pts:
  <span class="yes">green = model says YES underpriced</span> (buy YES),
  <span class="no">red = overpriced</span> (buy NO). Click a city for its Kalshi market.</p>
<div id="mm" class="mm-grid"></div>

<h2>Live temperature charts</h2>
<p class="legend">
  <b style="color:#58a6ff">━ temp °F</b> &nbsp;|&nbsp;
  <b style="color:#d29922">┄ HIGH bin edge</b> (reached when day max ≥ line) &nbsp;|&nbsp;
  <b style="color:#a371f7">┄ LOW bin edge</b> (reached when day min ≤ line) &nbsp;|&nbsp;
  <b style="color:#3fb950">┄ reached</b> &nbsp;|&nbsp;
  <b style="color:#f0883e">━ MADIS-max</b> &nbsp;<b style="color:#39c5cf">━ day min</b> &nbsp;|&nbsp;
  <b style="color:#58a6ff">┄ diurnal forecast</b> + <b style="color:#58a6ff">95% band</b> (24h harmonic fit) &nbsp;
  <b style="color:#bc8cff">● pred high</b> &nbsp;|&nbsp;
  <b style="color:#6e7681">┊ last obs</b> &nbsp; <b style="color:#c9d1d9">┊ now</b> (obs is often minutes stale)
</p>
<div class="chart-grid" id="charts"></div>

<h2>Potential opportunities <span class="dim" id="opp-meta"></span></h2>
<p class="legend">HIGH bins whose <b>lower bound (floor strike) ≥ the top of the forecast's
  95% shaded band</b> — the forecast says the day's max should fall short, so these
  ought to resolve NO and any meaningful YES price is a candidate mispricing.
  Click a column to sort (▲ asc / ▼ desc); click a city to open its Kalshi market.</p>
<table id="otable"><thead><tr>
  <th class="txt" data-k="city">City</th><th class="txt" data-k="subtitle">Bin</th>
  <th data-k="floor_strike">Floor °F</th><th data-k="band_top_f">Band top °F</th>
  <th data-k="gap_f">Gap °F</th>
  <th data-k="yes_bid">YES bid</th><th data-k="yes_ask">YES ask</th>
  <th data-k="no_bid">NO bid</th><th data-k="no_ask">NO ask</th>
  <th data-k="last">Last</th><th data-k="volume">Vol</th>
</tr></thead><tbody></tbody></table>

<h2>Latest METAR <span class="dim" id="metar-meta"></span></h2>
<table id="mtable"><thead><tr>
  <th class="txt">City</th><th>Station</th><th>Temp °F</th><th>MADIS max</th><th>Day min</th><th>Obs (Z)</th><th>Lag</th><th>Obs today</th>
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
// Opportunities table — sortable; default sort by YES ask (price), ascending.
let oppSort = JSON.parse(localStorage.getItem('oppSort')||'{"k":"yes_ask","dir":1}');
function setOppSort(k){
  if(oppSort.k===k) oppSort.dir*=-1; else oppSort={k,dir:1};
  localStorage.setItem('oppSort', JSON.stringify(oppSort));
  renderOpps();
}
document.querySelectorAll('#otable th').forEach(th=>{
  th.style.cursor='pointer';
  th.onclick=()=>setOppSort(th.dataset.k);
});
function renderOpps(){
  const rows=(DATA.opportunities||[]).slice();
  const {k,dir}=oppSort;
  rows.sort((a,b)=>{
    let x=a[k], y=b[k];
    if(typeof x==='string'||typeof y==='string'){
      x=(x??'').toString(); y=(y??'').toString();
      return dir*x.localeCompare(y);
    }
    if(x==null) return 1; if(y==null) return -1;   // nulls last
    return dir*(x-y);
  });
  document.querySelectorAll('#otable th').forEach(th=>{
    th.classList.toggle('active', th.dataset.k===k);
    th.textContent=th.textContent.replace(/[ ▲▼]+$/,'')+(th.dataset.k===k?(dir>0?' ▲':' ▼'):'');
  });
  const fmt=v=>v==null?'':(Number.isInteger(v)?v:v.toFixed(1));
  const c=v=>v==null?'—':v;
  const tb=document.querySelector('#otable tbody');
  tb.innerHTML = rows.length ? rows.map(o=>{
    const name=o.kalshi_url
      ? `<a href="${o.kalshi_url}" target="_blank" rel="noopener">${o.city}</a>` : o.city;
    return `<tr><td class="txt"><b>${name}</b></td>`
      + `<td class="txt dim">${o.subtitle||''}</td>`
      + `<td>${fmt(o.floor_strike)}</td><td class="dim">${fmt(o.band_top_f)}</td>`
      + `<td class="yes">+${fmt(o.gap_f)}</td>`
      + `<td>${c(o.yes_bid)}</td><td style="color:#f0883e"><b>${c(o.yes_ask)}</b></td>`
      + `<td>${c(o.no_bid)}</td><td>${c(o.no_ask)}</td>`
      + `<td class="dim">${c(o.last)}</td><td class="dim">${o.volume==null?'':o.volume}</td></tr>`;
  }).join('') : '<tr><td colspan="11" class="dim">No opportunities — every HIGH bin sits within the forecast band.</td></tr>';
  document.getElementById('opp-meta').textContent=`— ${rows.length} contracts`;
}
// Model-vs-market: one small table per city, edge-highlighted.
const MM_THRESH = 0.08;   // |model − market| to flag a row (probability units)
function renderModelMarkets(){
  const groups = DATA.model_markets || [];
  const host = document.getElementById('mm');
  if(!groups.length){ host.innerHTML='<p class="dim">No model distributions yet — '
    + 'stations need ≥6 observations today.</p>';
    document.getElementById('mm-meta').textContent=''; return; }
  const pct = v => v==null ? '—' : (100*v).toFixed(0)+'%';
  host.innerHTML = groups.map(g=>{
    const rows = g.rows.map(r=>{
      if(r.impossible){                                  // ruled out by the 6h-max floor
        return `<tr class="mm-imp"><td class="txt">${r.subtitle||''}</td>`
          + `<td>${pct(r.kalshi_p)}</td><td>0%</td><td>—</td></tr>`;
      }
      let edge='—', cls='';
      if(r.misprice!=null){
        const e = 100*r.misprice;
        edge = (e>0?'+':'')+e.toFixed(0);
        if(Math.abs(r.misprice)>=MM_THRESH) cls = r.misprice>0 ? 'mm-buy' : 'mm-sell';
      }
      return `<tr class="${cls}"><td class="txt">${r.subtitle||''}</td>`
        + `<td>${pct(r.kalshi_p)}</td><td>${pct(r.model_p)}</td><td>${edge}</td></tr>`;
    }).join('');
    const name = g.kalshi_url
      ? `<a href="${g.kalshi_url}" target="_blank" rel="noopener">${g.city}</a>` : g.city;
    const om = g.obs_max==null ? '' : `max ${g.obs_max}°`;
    const ph = g.pred_hi==null ? '' : ` · pred ${g.pred_hi.toFixed(0)}°`;
    return `<div class="mm-card"><div class="mm-h"><b>${name}</b>`
      + `<span class="dim">${om}${ph}</span></div>`
      + `<table class="mm-t"><thead><tr><th class="txt">Bin</th><th>Kalshi</th>`
      + `<th>Model</th><th>Edge</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }).join('');
  const flagged = groups.reduce((n,g)=>n
    + g.rows.filter(r=>!r.impossible && r.misprice!=null && Math.abs(r.misprice)>=MM_THRESH).length, 0);
  document.getElementById('mm-meta').textContent =
    `— ${groups.length} cities, ${flagged} flagged`;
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
    renderMeta(); renderForecasts(); renderModelMarkets();
    renderCharts(); renderOpps(); renderMetar();
  } catch(e){ document.getElementById('status').innerHTML='<span class="stale">fetch error</span>'; }
}

refresh();
setInterval(refresh, 10000);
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
