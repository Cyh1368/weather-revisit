#!/usr/bin/env python3
"""
Synoptic HF-ASOS fetcher — 1-minute cadence, ~2-5 min latency.

Synoptic redistributes the full 1-minute MADIS HF-ASOS stream in real time.  The
1-minute station is referenced by appending ``1M`` to the ICAO (e.g. KSEA1M), per
Synoptic's HF-ASOS docs.  We hit the time-series endpoint, request air_temp in
Fahrenheit for the most recent N minutes, and return per-station (epoch, temp_f).

This is the 1-minute source; ``fetch_madis`` is the 5-minute source.  Both emit
the same tick shape and feed ``asos_temp`` (rolling 5-min average + stores).

Token: read from $SYNOPTIC_API_KEY, else the SYNOPTIC_API_KEY line in .env.

CLI:
  python3 fetch_synoptic.py --icao KSEA --recent 120
"""
import argparse, datetime, json, os, urllib.parse, urllib.request

BASE = "https://api.synopticdata.com/v2/stations/timeseries"
AUTH = "https://api.synopticdata.com/v2/auth"

_TOKEN_CACHE = {"token": None}


def load_api_key():
    key = os.environ.get("SYNOPTIC_API_KEY")
    if key:
        return key.strip()
    env = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    try:
        with open(env) as f:
            for line in f:
                if line.startswith("SYNOPTIC_API_KEY"):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    raise RuntimeError("SYNOPTIC_API_KEY not set (env or .env)")


def load_token(refresh=False):
    """Synoptic needs a short-lived TOKEN minted from the long-lived API KEY."""
    if _TOKEN_CACHE["token"] and not refresh:
        return _TOKEN_CACHE["token"]
    key = load_api_key()
    with urllib.request.urlopen(f"{AUTH}?apikey={urllib.parse.quote(key)}", timeout=20) as r:
        tok = json.load(r).get("TOKEN")
    if not tok:
        raise RuntimeError("Synoptic auth: no token returned (bad API key?)")
    _TOKEN_CACHE["token"] = tok
    return tok


def fetch_ticks(icaos, recent_min=120, token=None, hf=False):
    """Return {icao: sorted[(epoch_s, temp_f)]} from Synoptic.

    Default (``hf=False``) uses the standard station id with ``hfmetars=1``, which
    returns the 5-minute HF-METAR cadence — the best this account is entitled to.
    ``hf=True`` requests the true 1-minute variant (ICAO+'1M'), which needs a
    Synoptic HF-ASOS entitlement (otherwise the station returns no data).
    """
    token = token or load_token()
    stid_map = {f"{ic}1M" if hf else ic: ic for ic in icaos}
    params = {
        "token": token,
        "stid": ",".join(stid_map),
        "vars": "air_temp",
        "units": "english",         # Fahrenheit
        "obtimezone": "UTC",
        "recent": int(recent_min),
        "hfmetars": 1,
    }
    def _call(tok):
        params["token"] = tok
        url = BASE + "?" + urllib.parse.urlencode(params)
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.load(r)

    try:
        data = _call(token)
    except urllib.error.HTTPError as e:
        data = json.load(e) if e.code == 401 else (_ for _ in ()).throw(e)
    if str(data.get("SUMMARY", {}).get("RESPONSE_CODE")) == "2":   # token expired/invalid
        data = _call(load_token(refresh=True))

    resp = (data.get("SUMMARY") or {}).get("RESPONSE_MESSAGE", "")
    code = data.get("SUMMARY", {}).get("RESPONSE_CODE")
    if code not in (1, "1", None) and not data.get("STATION"):
        raise RuntimeError(f"Synoptic error: {resp or data.get('SUMMARY')}")

    out = {ic: [] for ic in icaos}
    for st in data.get("STATION", []) or []:
        stid = st.get("STID", "")
        ic = stid_map.get(stid) or stid.replace("1M", "")
        if ic not in out:
            continue
        obs = st.get("OBSERVATIONS", {}) or {}
        times = obs.get("date_time", []) or []
        temps = (obs.get("air_temp_set_1") or obs.get("air_temp_set_1d") or [])
        for ts, val in zip(times, temps):
            if val is None:
                continue
            try:
                dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
            except ValueError:
                continue
            out[ic].append((dt.timestamp(), round(float(val), 2)))
    return {ic: sorted(v) for ic, v in out.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--icao", help="single ICAO (default: all dashboard stations)")
    ap.add_argument("--recent", type=int, default=120, help="recent minutes")
    ap.add_argument("--hf", action="store_true",
                    help="request true 1-minute (ICAO+'1M'); needs HF-ASOS entitlement")
    args = ap.parse_args()
    import asos_temp
    icaos = [args.icao] if args.icao else sorted(asos_temp.ICAO_TO_LST_OFFSET)
    res = fetch_ticks(icaos, args.recent, hf=args.hf)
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
