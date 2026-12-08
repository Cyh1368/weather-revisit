#!/usr/bin/env python3
"""
MADIS HF-ASOS fetcher — 5-minute cadence, ~2-5 min latency, NO credentials.

MADIS stores the high-frequency (1-minute) ASOS obs at the 5-minute marks
(:00,:05,...,:55) in publicly-readable classic-netCDF files, one per hour:

  https://madis-data.ncep.noaa.gov/madisPublic1/data/LDAD/hfmetar/netCDF/YYYYMMDD_HHMM.gz

Each file is CONUS-wide; we parse it with the dependency-free ``nc_classic`` reader
(no scipy/netCDF4 — keeps the 2 GB box happy), filter to our stations, convert
Kelvin -> F, drop QC-failed obs, and return per-station (epoch, temp_f) ticks.

This is the 5-minute source.  ``fetch_synoptic`` is the 1-minute source.  Both
emit the same tick shape and feed ``asos_temp`` (rolling 5-min average + stores).

CLI:
  python3 fetch_madis.py --icao KSEA --hours 2
"""
import argparse, datetime, gzip, io, os, tempfile, urllib.request

import nc_classic

BASE = "https://madis-data.ncep.noaa.gov/madisPublic1/data/LDAD/hfmetar/netCDF"
# MADIS temperatureDD descriptors we accept (exclude 'X' coarse-fail, 'Q'/'B' bad).
GOOD_QC = {b"V", b"S", b"G", b"C", b"K", b" ", b"\x00", b""}


def _cstr(b):
    return b.split(b"\x00")[0].decode("ascii", "replace")


def _hour_files(hours_back):
    """UTC hour-stamped filenames for now and the previous ``hours_back`` hours."""
    now = datetime.datetime.now(datetime.timezone.utc).replace(
        minute=0, second=0, microsecond=0)
    return [(now - datetime.timedelta(hours=h)).strftime("%Y%m%d_%H00.gz")
            for h in range(hours_back + 1)]


def _fetch_file(fname):
    """Download+gunzip one hourly netCDF into a temp file; return its path or None."""
    url = f"{BASE}/{fname}"
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            raw = r.read()
    except Exception as e:
        print(f"  [madis] skip {fname}: {e}")
        return None
    data = gzip.decompress(raw) if fname.endswith(".gz") else raw
    tf = tempfile.NamedTemporaryFile(suffix=".nc", delete=False)
    tf.write(data); tf.close()
    return tf.name


def fetch_ticks(icaos, hours_back=1):
    """Return {icao: sorted[(epoch_s, temp_f)]} from MADIS HF-ASOS."""
    want = set(icaos)
    out = {ic: {} for ic in want}        # ic -> {epoch: temp_f} (dedupe per time)
    for fname in _hour_files(hours_back):
        path = _fetch_file(fname)
        if not path:
            continue
        try:
            d = nc_classic.read_record_vars(
                path, {"stationId", "observationTime", "temperature", "temperatureDD"})
        finally:
            os.unlink(path)
        sid = d.get("stationId", [])
        ot = d.get("observationTime", [])
        tk = d.get("temperature", [])
        dd = d.get("temperatureDD", [b""] * len(sid))
        for i in range(len(sid)):
            ic = _cstr(sid[i])
            if ic not in want:
                continue
            t, k, q = ot[i], tk[i], dd[i]
            if k is None or k > 1e30 or k < 150:      # MADIS fill / nonsense
                continue
            if q not in GOOD_QC:
                continue
            f = (k - 273.15) * 9 / 5 + 32
            out[ic][float(t)] = round(f, 2)
    return {ic: sorted(v.items()) for ic, v in out.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--icao", help="single ICAO (default: all dashboard stations)")
    ap.add_argument("--hours", type=int, default=1, help="hours back to fetch")
    args = ap.parse_args()
    import asos_temp
    icaos = [args.icao] if args.icao else sorted(asos_temp.ICAO_TO_LST_OFFSET)
    res = fetch_ticks(icaos, args.hours)
    for ic in icaos:
        ticks = res.get(ic, [])
        if not ticks:
            print(f"{ic}: no data")
            continue
        last = datetime.datetime.fromtimestamp(ticks[-1][0], datetime.timezone.utc)
        print(f"{ic}: {len(ticks)} obs, last {last:%H:%M}Z = {ticks[-1][1]}°F, "
              f"max {max(f for _, f in ticks)}°F")


if __name__ == "__main__":
    main()
