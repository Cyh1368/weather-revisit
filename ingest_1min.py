#!/usr/bin/env python3
"""
Ingest 1-minute ASOS temperatures and reconcile against the authoritative daily
maximum — so our daily high always matches what Kalshi settles on.

For each station + LST climate day it:
  1. pulls the IEM 1-minute ASOS temperature feed (the same ASOS data the NWS CLI
     is derived from) over that day's UTC window,
  2. writes the 1-minute ticks (temp1min_<date>.csv) and the rolling 5-minute
     average series + daily max/min (temp5min_<date>.csv) via asos_temp,
  3. fetches the official IEM daily summary max_tmpf/min_tmpf and writes a
     reconciliation row (reconcile_<date>.csv) flagging any disagreement between
     our rolling-5-min max and the authoritative max.

The reconciliation is the safety net: even if the 1-minute stream has gaps (so
our rolling max under-reads), the authoritative max is recorded as the settled
value and the mismatch is surfaced — a silent 64-vs-65 error becomes impossible.

Usage:
  python3 ingest_1min.py 2026-06-26                 # all stations, that LST date
  python3 ingest_1min.py 2026-06-26 --icao KSEA     # one station
  python3 ingest_1min.py 2026-06-26 --datadir data/history
"""
import argparse, csv, datetime, io, os, sys, urllib.parse, urllib.request

import asos_temp

IEM_1MIN = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos1min.py"
IEM_DAILY = "https://mesonet.agron.iastate.edu/api/1/daily.json"

# ICAO -> (IEM station id, IEM network) for the daily-summary reconciliation.
ICAO_TO_IEM = {
    "KNYC": ("NYC", "NY_ASOS"), "KMIA": ("MIA", "FL_ASOS"),
    "KMDW": ("MDW", "IL_ASOS"), "KPHL": ("PHL", "PA_ASOS"),
    "KBOS": ("BOS", "MA_ASOS"), "KDCA": ("DCA", "VA_ASOS"),
    "KATL": ("ATL", "GA_ASOS"), "KDFW": ("DFW", "TX_ASOS"),
    "KHOU": ("HOU", "TX_ASOS"), "KOKC": ("OKC", "OK_ASOS"),
    "KMSP": ("MSP", "MN_ASOS"), "KMSY": ("MSY", "LA_ASOS"),
    "KSAT": ("SAT", "TX_ASOS"), "KAUS": ("AUS", "TX_ASOS"),
    "KDEN": ("DEN", "CO_ASOS"), "KPHX": ("PHX", "AZ_ASOS"),
    "KLAX": ("LAX", "CA_ASOS"), "KLAS": ("LAS", "NV_ASOS"),
    "KSEA": ("SEA", "WA_ASOS"), "KSFO": ("SFO", "CA_ASOS"),
}

RECON_COLS = ["date_lst", "icao", "our_max5_f", "official_max_tmpf",
              "our_min5_f", "official_min_tmpf", "n_1min", "max_match", "note"]


def _get(url, params):
    full = url + "?" + urllib.parse.urlencode(params, doseq=True)
    with urllib.request.urlopen(full, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def lst_window_utc(icao, date_str):
    """UTC [start, end) covering the LST climate day ``date_str`` for a station."""
    off = asos_temp.ICAO_TO_LST_OFFSET.get(icao, 0)      # e.g. -8 for Pacific
    d = datetime.datetime.strptime(date_str, "%Y-%m-%d")
    start = d - datetime.timedelta(hours=off)            # LST 00:00 -> UTC
    return start, start + datetime.timedelta(days=1)


def fetch_1min(icao, date_str):
    """Return list of (epoch_s, temp_f) from IEM 1-min over the LST day window."""
    sid, _ = ICAO_TO_IEM.get(icao, (icao.lstrip("K"), None))
    a, b = lst_window_utc(icao, date_str)
    txt = _get(IEM_1MIN, {
        "station": sid, "vars": "tmpf",
        "year1": a.year, "month1": a.month, "day1": a.day, "hour1": a.hour, "minute1": a.minute,
        "year2": b.year, "month2": b.month, "day2": b.day, "hour2": b.hour, "minute2": b.minute,
        "tz": "UTC", "format": "onlycomma", "missing": "M",
    })
    ticks = []
    for r in csv.DictReader(io.StringIO(txt)):
        v = r.get("tmpf")
        if v in (None, "", "M"):
            continue
        try:
            dt = datetime.datetime.strptime(r["valid(UTC)"], "%Y-%m-%d %H:%M") \
                 .replace(tzinfo=datetime.timezone.utc)
            ticks.append((dt.timestamp(), float(v)))
        except (ValueError, KeyError):
            continue
    return ticks


def fetch_official_daily(icao, date_str):
    """Return (max_tmpf, min_tmpf) from the IEM daily summary, or (None, None)."""
    sid, net = ICAO_TO_IEM.get(icao, (icao.lstrip("K"), None))
    if not net:
        return None, None
    try:
        import json
        txt = _get(IEM_DAILY, {"date": date_str, "station": sid, "network": net})
        data = json.loads(txt).get("data", [])
        if not data:
            return None, None
        row = data[0]
        return row.get("max_tmpf"), row.get("min_tmpf")
    except Exception:
        return None, None


def ingest(date_str, icao, datadir):
    ticks = fetch_1min(icao, date_str)
    avg5 = asos_temp.rolling_5min(ticks)
    extremes = asos_temp.daily_extremes(icao, avg5)
    asos_temp.write_series(datadir, date_str, icao, ticks, avg5, extremes)

    our_max = extremes.get(date_str, {}).get("max_f_round")
    our_min = extremes.get(date_str, {}).get("min_f_round")
    off_max, off_min = fetch_official_daily(icao, date_str)

    match = (our_max is not None and off_max is not None
             and int(round(our_max)) == int(round(off_max)))
    note = ""
    if off_max is None:
        note = "no official daily yet"
    elif our_max is None:
        note = "no 1-min coverage; using official as settled"
    elif not match:
        note = f"MISMATCH our={our_max} official={off_max} -> trust official"
    rec = {
        "date_lst": date_str, "icao": icao,
        "our_max5_f": our_max, "official_max_tmpf": off_max,
        "our_min5_f": our_min, "official_min_tmpf": off_min,
        "n_1min": len(ticks),
        "max_match": int(bool(match)), "note": note,
    }
    asos_temp._rewrite(os.path.join(datadir, f"reconcile_{date_str}.csv"),
                       RECON_COLS, icao, [rec])
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("date", help="LST climate date YYYY-MM-DD")
    ap.add_argument("--icao", help="single station ICAO (default: all)")
    ap.add_argument("--datadir", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "data", "history"))
    args = ap.parse_args()

    icaos = [args.icao] if args.icao else sorted(ICAO_TO_IEM)
    os.makedirs(args.datadir, exist_ok=True)
    print(f"{'station':8} {'our_max':>7} {'official':>8} {'n_1min':>6}  note")
    for ic in icaos:
        try:
            r = ingest(args.date, ic, args.datadir)
        except Exception as e:
            print(f"{ic:8} ERROR {e}")
            continue
        flag = "" if r["max_match"] else " <-- check"
        print(f"{ic:8} {str(r['our_max5_f']):>7} {str(r['official_max_tmpf']):>8} "
              f"{r['n_1min']:>6}  {r['note']}{flag}")


if __name__ == "__main__":
    main()
