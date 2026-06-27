#!/usr/bin/env python3
"""
ASOS-faithful temperature engine — the single source of truth for daily highs.

WHY THIS EXISTS
---------------
Kalshi settles its daily-high markets on the NWS Daily Climate Report (CLI)
maximum, which the NWS/ASOS defines as the highest *rolling 5-minute average*
ambient temperature over the local climate day (see FORECAST_MODEL / contract
terms).  Our old collector sampled METARs only hourly, so it took the max of the
:53 snapshots and missed peaks that occur between hours.  Seattle 2026-06-26 is
the canonical failure: hourly max = 64 F, official CLI max = 65 F, and the market
settled the 65-66 bin.

THE FIX (this module)
---------------------
Reproduce the ASOS computation exactly:

  1. ingest a temperature reading once per minute       -> the "1-minute tick"
  2. keep a per-station cache and, each minute, average the last five 1-minute
     values (needs >= 4 valid of the last 5, per the ASOS rule)  -> "5-min avg"
  3. the daily high/low is the max/min of that 5-minute-average series over the
     local climate day (Local Standard Time, per the contract).

BOTH series are persisted (temp1min_*.csv and temp5min_*.csv) so nothing is lost;
the display and the forecast use the 5-minute series because that is what
settlement uses.  A separate end-of-day reconciliation (ingest_1min.py) compares
our computed daily max against the authoritative IEM/NWS daily max as a safety
net, so a 64-vs-65 disagreement cannot silently recur even if the 1-minute stream
has gaps.

Pure stdlib so it can run on the 2 GB collector box.
"""
import csv, os, math, datetime, bisect
from collections import OrderedDict

WINDOW_MIN = 5          # rolling window length (minutes), per ASOS
MIN_VALID = 4           # ASOS won't compute a 5-min avg with < 4 valid minutes

# Station ICAO -> Local Standard Time offset from UTC (hours).  The CLI climate
# "day" is midnight-to-midnight LST, so we bucket the 5-min series by LST date.
# (PHX is MST year-round; everything else is given as its standard offset.)
ICAO_TO_LST_OFFSET = {
    # Eastern (-5)
    "KNYC": -5, "KMIA": -5, "KPHL": -5, "KBOS": -5, "KDCA": -5, "KATL": -5,
    # Central (-6)
    "KMDW": -6, "KDFW": -6, "KHOU": -6, "KOKC": -6, "KMSP": -6, "KMSY": -6,
    "KSAT": -6, "KAUS": -6,
    # Mountain (-7)
    "KDEN": -7, "KPHX": -7,
    # Pacific (-8)
    "KLAX": -8, "KLAS": -8, "KSEA": -8, "KSFO": -8,
}


def lst_date(icao, dt_utc):
    """Local-Standard-Time calendar date (YYYY-MM-DD) for a UTC datetime."""
    off = ICAO_TO_LST_OFFSET.get(icao, 0)
    return (dt_utc + datetime.timedelta(hours=off)).strftime("%Y-%m-%d")


def floor_min(epoch):
    """Epoch seconds floored to the start of its minute."""
    return int(epoch // 60) * 60


# ── core: rolling 5-minute average over a set of 1-minute ticks ───────────────
def rolling_5min(ticks):
    """Reproduce the ASOS rolling 5-minute average.

    ``ticks`` is an iterable of ``(epoch_seconds, temp_f)``.  Multiple readings in
    the same minute are averaged into that minute's 1-minute value first.  For
    every minute that has a 1-minute value, we average the 1-minute values found
    in the trailing 5-minute window [m-4 .. m]; if fewer than ``MIN_VALID`` of
    those 5 minutes have data, no 5-min average is emitted for that minute (gap).

    Returns a sorted list of ``(epoch_seconds_at_minute, avg5_f)``.
    """
    # collapse to one value per minute (mean of sub-minute samples)
    per_min = {}
    for ep, f in ticks:
        if f is None:
            continue
        m = floor_min(ep)
        per_min.setdefault(m, []).append(float(f))
    minute_val = {m: sum(v) / len(v) for m, v in per_min.items()}

    out = []
    for m in sorted(minute_val):
        vals = [minute_val[m - 60 * k] for k in range(WINDOW_MIN)
                if (m - 60 * k) in minute_val]
        if len(vals) >= MIN_VALID:
            out.append((m, sum(vals) / len(vals)))
    return out


def daily_extremes(icao, avg5_series):
    """Per-LST-date max/min of a 5-min-average series.

    Returns {date: {"max": f, "min": f, "max_epoch": e, "min_epoch": e,
                    "max_f_round": int, "min_f_round": int}}.
    Rounding to whole F matches how the CLI reports the settled value.
    """
    by_date = {}
    for ep, v in avg5_series:
        d = lst_date(icao, datetime.datetime.fromtimestamp(ep, datetime.timezone.utc))
        b = by_date.setdefault(d, {"max": None, "min": None,
                                   "max_epoch": None, "min_epoch": None})
        if b["max"] is None or v > b["max"]:
            b["max"], b["max_epoch"] = v, ep
        if b["min"] is None or v < b["min"]:
            b["min"], b["min_epoch"] = v, ep
    for b in by_date.values():
        b["max_f_round"] = int(round(b["max"])) if b["max"] is not None else None
        b["min_f_round"] = int(round(b["min"])) if b["min"] is not None else None
    return by_date


# ── persistence: both series live next to the rest of the daily CSVs ──────────
ONE_MIN_COLS = ["ts_utc", "icao", "temp_f"]
FIVE_MIN_COLS = ["ts_utc", "icao", "temp5_f", "day_max5_f", "day_min5_f"]


def _iso(ep):
    return datetime.datetime.fromtimestamp(ep, datetime.timezone.utc).isoformat()


def write_series(datadir, date_str, icao, ticks_1min, avg5_series, extremes):
    """Append/overwrite the 1-min and 5-min CSVs for one station+date.

    For simplicity this rewrites the station's rows for the date (callers build
    the full day in backfill; the live collector appends minute by minute via
    ``append_minute`` below).
    """
    _rewrite(os.path.join(datadir, f"temp1min_{date_str}.csv"), ONE_MIN_COLS, icao,
             [{"ts_utc": _iso(ep), "icao": icao, "temp_f": round(f, 2)}
              for ep, f in sorted(ticks_1min)])
    ext = extremes.get(date_str, {})
    rows5 = []
    for ep, v in avg5_series:
        if lst_date(icao, datetime.datetime.fromtimestamp(ep, datetime.timezone.utc)) != date_str:
            continue
        rows5.append({"ts_utc": _iso(ep), "icao": icao, "temp5_f": round(v, 2),
                      "day_max5_f": ext.get("max_f_round"),
                      "day_min5_f": ext.get("min_f_round")})
    _rewrite(os.path.join(datadir, f"temp5min_{date_str}.csv"), FIVE_MIN_COLS, icao, rows5)


def _rewrite(path, cols, icao, new_rows):
    """Replace all rows for ``icao`` in ``path`` with ``new_rows`` (keep others)."""
    kept = []
    if os.path.exists(path):
        with open(path) as f:
            for r in csv.DictReader(f):
                if r.get("icao") != icao:
                    kept.append(r)
    rows = kept + new_rows
    keyc = cols[0]                       # ts_utc for series, date_lst for reconcile
    rows.sort(key=lambda r: (r.get(keyc, ""), r.get("icao", "")))
    tmp = path + ".tmp"
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def load_5min(datadir, date_str, icao=None):
    """Return {icao: sorted[(datetime, temp5_f)]} from temp5min_<date>.csv."""
    path = os.path.join(datadir, f"temp5min_{date_str}.csv")
    out = {}
    if not os.path.exists(path):
        return out
    with open(path) as f:
        for r in csv.DictReader(f):
            if icao and r["icao"] != icao:
                continue
            try:
                dt = datetime.datetime.fromisoformat(r["ts_utc"])
                v = float(r["temp5_f"])
            except (ValueError, KeyError, TypeError):
                continue
            out.setdefault(r["icao"], []).append((dt, v))
    for ic in out:
        out[ic].sort()
    return out


# ── live cache: feed one minute at a time (used by the collector) ─────────────
class StationCache:
    """Rolling per-station cache for the live collector.

    Call ``add(epoch, temp_f)`` each minute with the latest 1-minute tick; it
    returns the current 5-minute average (or None during gaps) and keeps the
    running daily max/min of the 5-min series for the current LST date.
    """
    def __init__(self, icao, keep_minutes=WINDOW_MIN):
        self.icao = icao
        self.keep = keep_minutes
        self.minute_val = OrderedDict()     # minute_epoch -> 1-min value
        self.day = None
        self.day_max = self.day_min = None
        self.day_max_epoch = self.day_min_epoch = None

    def add(self, epoch, temp_f):
        m = floor_min(epoch)
        if temp_f is not None:
            self.minute_val[m] = float(temp_f)
        # trim cache to the window
        while len(self.minute_val) > self.keep:
            self.minute_val.popitem(last=False)
        vals = [self.minute_val[m - 60 * k] for k in range(WINDOW_MIN)
                if (m - 60 * k) in self.minute_val]
        if len(vals) < MIN_VALID:
            return None
        avg5 = sum(vals) / len(vals)
        d = lst_date(self.icao, datetime.datetime.fromtimestamp(m, datetime.timezone.utc))
        if d != self.day:                    # new climate day -> reset extremes
            self.day, self.day_max, self.day_min = d, avg5, avg5
            self.day_max_epoch = self.day_min_epoch = m
        else:
            if avg5 > self.day_max:
                self.day_max, self.day_max_epoch = avg5, m
            if avg5 < self.day_min:
                self.day_min, self.day_min_epoch = avg5, m
        return avg5
