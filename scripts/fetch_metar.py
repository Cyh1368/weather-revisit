#!/usr/bin/env python3
"""
Official hourly-METAR fetcher (AviationWeather API) — the routine top-of-hour
observation the old display server plotted.

The live dashboard's main series is MADIS HF-ASOS at 5-minute cadence (the jagged
line).  This fetches the *official* routine METAR (one obs/hour, ``metarType ==
'METAR'``, SPECIs dropped) so the dashboard can also scatter the hourly points on
top — same temperature, just the coarser official cadence rounded to whole °F.

Pure stdlib (urllib) to match the rest of the live-dashboard data path.

CLI:
  python3 fetch_metar.py --icao KSEA --hours 6
"""
import argparse, datetime, json, urllib.parse, urllib.request

API = "https://aviationweather.gov/api/data/metar"


def c2f(c):
    """°C -> whole °F (matches the old collector's stored METAR temp_f)."""
    return round(c * 9 / 5 + 32)


def fetch_hourly(icaos, hours=18, timeout=20):
    """Return {icao: sorted[(epoch_s, temp_f)]} of routine hourly METARs.

    One batched request for all stations.  Only ``metarType == 'METAR'`` rows are
    kept (the official top-of-hour obs); SPECIs are dropped.  Missing/bad temps are
    skipped.  Network/parse failures raise, for the caller to log.
    """
    out = {ic: [] for ic in icaos}
    if not icaos:
        return out
    params = {"ids": ",".join(icaos), "format": "json",
              "hours": int(hours), "taf": "false"}
    url = API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "weather-dashboard/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)
    for ob in data or []:
        if ob.get("metarType") != "METAR":          # drop SPECIs; keep routine obs
            continue
        ic = ob.get("icaoId")
        t = ob.get("obsTime")
        c = ob.get("temp")
        if ic not in out or t is None or c is None:
            continue
        try:
            # aviationweather's ``temp`` (and the T-group it mirrors) is advertised
            # as 0.1°C, but US ASOS reports WHOLE °F underneath: empirically every
            # value lands within 0.08°F of an integer °F (only 12% are whole °C).  So
            # the real resolution is 1°F (±0.5°F band, see METAR_HW_F) — finer than
            # MADIS's whole-°C but NOT the 0.1°C it claims.  Keep the 0.1°F here so the
            # back-converted value stays faithful; the band is applied downstream.
            out[ic].append((float(t), round(float(c) * 9 / 5 + 32, 1)))
        except (TypeError, ValueError):
            continue
    return {ic: sorted(set(v)) for ic, v in out.items()}


# present-weather codes that mean active precipitation reaching the ground (a cool,
# flat, hard-to-forecast temperature curve).  DZ drizzle, RA rain, SN snow, SG/IC/PL/GR/
# GS frozen, SH showers, TS thunderstorm, UP unknown precip.  Obscurations (BR/FG/HZ)
# and blowing/whirls are intentionally excluded — they don't wet the thermometer.
_PRECIP_TOKENS = ("DZ", "RA", "SN", "SG", "IC", "PL", "GR", "GS", "SH", "TS", "UP")


def is_precip(wx):
    """True if a METAR wxString reports precipitation hitting the ground."""
    return bool(wx) and any(tok in wx for tok in _PRECIP_TOKENS)


# Obscurations: they don't wet the thermometer, but they DO mean thick/near-saturated
# air that suppresses the diurnal swing (mist/fog/haze).  Treated more gently than
# precip because morning radiation fog often burns off into a hot afternoon.
_OBSCURATION_TOKENS = ("BR", "FG", "HZ", "FU", "VA", "DU", "SA", "PY")

# Every 2-letter METAR weather code (descriptors + phenomena), for parsing the
# present-weather group out of a raw METAR body (see wx_from_raw).
_WX_CODES = (set(_PRECIP_TOKENS) | set(_OBSCURATION_TOKENS) |
             {"SQ", "FC", "SS", "DS", "PO", "MI", "BC", "PR", "DR", "BL", "FZ"})


# Dewpoint-depression (T−Td, °F) → recovery-timescale mapping (the "is it clearing?"
# sensor; see docs/research/intraday-weather/09-rain-temperature-dynamics.md §3.3).  Near
# saturation the surface is wet/overcast and the suppression lingers (slow recovery);
# as the air dries the sun is returning and the day recovers fast.
SPREAD_SAT_F = 3.0          # ≤ this: saturated/still wet  → TAU_SLOW
SPREAD_DRY_F = 9.0          # ≥ this: drying/clearing      → TAU_FAST
TAU_SLOW_H = 6.0            # recovery time when still saturated (hours)
TAU_FAST_H = 1.0           # recovery time when air is drying out (hours)
TAU_DEFAULT_H = 3.0        # used when no dewpoint is available


def _tau_recover_h(spread):
    """Recovery timescale (hours) for the decaying rain cap, from T−Td (°F)."""
    if spread is None:
        return TAU_DEFAULT_H
    f = (spread - SPREAD_SAT_F) / (SPREAD_DRY_F - SPREAD_SAT_F)
    f = max(0.0, min(1.0, f))                            # 0 = saturated, 1 = dry
    return TAU_SLOW_H + f * (TAU_FAST_H - TAU_SLOW_H)


def classify_wx(wx, precip_in=None, visib=None, spread=None):
    """Map present weather (+ dewpoint depression) to forecast modulation factors.

    Returns ``{"rise_factor", "sigma_factor", "tau_recover_h", "spread", "label"}``:

      rise_factor    scales the remaining-rise cap (Lever 1) at the LAST reading —
                     how much the day may climb above its running max *right now*.
      sigma_factor   scales the predictive spread (Lever 2) — widens the band/high
                     distribution when the rest of the day is less predictable.
      tau_recover_h  recovery timescale (hours) over which the cap relaxes from
                     rise_factor back toward full headroom — the forecast uses this
                     for a HORIZON-DECAYING cap (rain suppresses the near term, then
                     the day is allowed to recover).  Set from T−Td: small spread
                     (saturated) → slow recovery; large spread (drying) → fast.

    Dry/clear returns the identity ``(1.0, 1.0)`` so the model is byte-for-byte
    unchanged on a normal day.  ``spread`` is T−Td in °F (the recovery sensor);
    ``None`` falls back to a default timescale.  Full rationale:
    docs/research/intraday-weather/{08,09}-*.md.
    """
    s = (wx or "").upper()
    try:
        vis = float(str(visib).rstrip("+")) if visib is not None else None
    except (TypeError, ValueError):
        vis = None
    has_precip = any(tok in s for tok in _PRECIP_TOKENS)
    # "in the vicinity" (VCSH/VCTS): flagged but not falling on the gauge, and with
    # no on-station intensity marker — soften toward dry rather than hard-cap.
    vicinity = "VC" in s and "-" not in s and "+" not in s
    tau = _tau_recover_h(spread)

    def out(rf, sf, label):
        return {"rise_factor": rf, "sigma_factor": sf, "tau_recover_h": tau,
                "spread": spread, "label": label}

    if "TS" in s:                                       # thunderstorm: downdraft risk
        return out(0.12, 1.6, "thunderstorm")
    if has_precip:
        if vicinity:
            return out(0.55, 1.25, "precip nearby")
        if "+" in s:
            return out(0.09, 1.45, "heavy precip")
        # drizzle, an explicit "-", or a light hourly rate all read as light precip
        if "-" in s or "DZ" in s or (precip_in is not None and precip_in <= 0.05):
            return out(0.18, 1.30, "light precip")
        return out(0.12, 1.40, "precip")
    if any(tok in s for tok in _OBSCURATION_TOKENS):
        dense = vis is not None and vis < 0.5            # dense fog suppresses more
        return out(0.30 if dense else 0.45, 1.6 if dense else 1.4, "fog/mist")
    return {"rise_factor": 1.0, "sigma_factor": 1.0, "tau_recover_h": None,
            "spread": spread, "label": "dry"}


def wx_from_raw(raw):
    """Extract ``(present_weather_string, visibility_mi)`` from a raw METAR body.

    For callers (collector.py) that hold the raw report but not the structured
    ``wxString``/``visib`` fields the AviationWeather JSON provides.  Scans the
    space-separated groups: a token is present-weather if, after stripping a leading
    ``+``/``-``/``VC``, it is an even run of known 2-letter codes; visibility is the
    ``..SM`` group.  Returns ``("", None)`` when neither is present.
    """
    groups, visib = [], None
    for tok in (raw or "").split():
        if tok.endswith("SM"):
            v = tok[:-2].lstrip("M")                     # M = "less than"
            try:
                if "/" in v:
                    num, den = v.split("/")
                    visib = float(num) / float(den)
                else:
                    visib = float(v)
            except (ValueError, ZeroDivisionError):
                pass
            continue
        body = tok[2:] if tok.startswith("VC") else (tok[1:] if tok[:1] in "+-" else tok)
        if body and len(body) % 2 == 0 and \
                all(body[i:i + 2] in _WX_CODES for i in range(0, len(body), 2)):
            groups.append(tok)
    return " ".join(groups), visib


def dewp_f_from_raw(raw):
    """Dewpoint (°F) from a raw METAR, or None.

    Prefers the precise remarks T-group ``Tttttdddd`` (tenths °C, sign digits) used
    elsewhere in the pipeline; falls back to the body ``TT/DD`` group (whole °C,
    ``M`` = negative).  Used to form the dewpoint depression T−Td (the recovery
    sensor) on the collector path, which has only the raw text.
    """
    toks = (raw or "").split()
    for tok in toks:                                    # precise T-group first
        if len(tok) == 9 and tok[0] == "T" and tok[1] in "01" and tok[5] in "01":
            d = (-1 if tok[5] == "1" else 1) * int(tok[6:9]) / 10.0
            return d * 9 / 5 + 32
    for tok in toks:                                    # body TT/DD fallback
        if "/" in tok and tok not in ("",):
            a, _, b = tok.partition("/")
            ar = a.lstrip("M"); br = b.lstrip("M")
            if ar.isdigit() and br.isdigit() and len(ar) <= 2 and len(br) <= 2:
                d = (-1 if b.startswith("M") else 1) * int(br)
                return d * 9 / 5 + 32
    return None


def fetch_wx(icaos, timeout=20):
    """Latest present-weather per station: {icao: {wx, precip_in, visib, ts}}.

    One batched call (any metarType, so a fresh SPECI issued for a weather change is
    used).  ``wx`` is the raw METAR present-weather string (e.g. "-RA BR"); ``precip_in``
    is the API's hourly precip in inches if present; ``ts`` is the obs epoch.  Stations
    with no current weather report a None ``wx``.  Network/parse failures raise.
    """
    out = {}
    if not icaos:
        return out
    params = {"ids": ",".join(icaos), "format": "json", "hours": 2, "taf": "false"}
    url = API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "weather-dashboard/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)
    for ob in data or []:
        ic = ob.get("icaoId")
        t = ob.get("obsTime")
        if ic is None or t is None:
            continue
        prev = out.get(ic)
        if prev is not None and t <= prev["ts"]:        # keep only the most recent obs
            continue
        # temp/dewp (°C in the API) -> °F so the caller can form the dewpoint
        # depression T−Td, the recovery sensor used by classify_wx / the forecast.
        tc, dc = ob.get("temp"), ob.get("dewp")
        out[ic] = {"wx": ob.get("wxString"), "precip_in": ob.get("precip"),
                   "visib": ob.get("visib"), "ts": float(t),
                   "temp": (tc * 9 / 5 + 32) if isinstance(tc, (int, float)) else None,
                   "dewp": (dc * 9 / 5 + 32) if isinstance(dc, (int, float)) else None}
    return out


def parse_6h_max_c(raw):
    """6-hour maximum temperature (°C, 0.1° resolution) from a raw METAR's
    ``1xxxx`` remark group, or None if absent.

    The group is ``1`` + sign digit (0=+, 1=−) + 3 digits of tenths-°C.  It is
    emitted only in the synoptic-hour METARs (00/06/12/18Z) and reports the max
    over the preceding 6 hours — the settlement-grade continuous maximum that the
    instantaneous T-group and the whole-°C MADIS series both miss.
    """
    for tok in (raw or "").split():
        if len(tok) == 5 and tok[0] == "1" and tok[1] in "01" and tok[2:].isdigit():
            return (-1 if tok[1] == "1" else 1) * int(tok[2:]) / 10.0
    return None


def fetch_6h_max(icaos, hours=20, timeout=20):
    """Return {icao: sorted[(epoch_s, six_c)]} of 6-hour max temps (°C).

    One batched request; parses the ``1xxxx`` remark from each obs's ``rawOb``.
    Only obs that actually carry the group (the synoptic-hour reports) appear.
    """
    out = {ic: [] for ic in icaos}
    if not icaos:
        return out
    params = {"ids": ",".join(icaos), "format": "json",
              "hours": int(hours), "taf": "false"}
    url = API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "weather-dashboard/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)
    for ob in data or []:
        ic = ob.get("icaoId")
        t = ob.get("obsTime")
        if ic not in out or t is None:
            continue
        c = parse_6h_max_c(ob.get("rawOb", ""))
        if c is None:
            continue
        try:
            out[ic].append((float(t), c))
        except (TypeError, ValueError):
            continue
    return {ic: sorted(set(v)) for ic, v in out.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--icao", default="KSEA")
    ap.add_argument("--hours", type=int, default=6)
    ap.add_argument("--sixmax", action="store_true", help="show 6-hour max groups instead")
    args = ap.parse_args()
    if args.sixmax:
        res = fetch_6h_max([args.icao], max(args.hours, 14))
        for ic, ticks in res.items():
            for t, c in ticks:
                hm = datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%H:%MZ")
                print(f"{ic} {hm} 6h-max {c:.1f}°C = {c2f(c)}°F")
            print(f"{ic}: {len(ticks)} 6h-max groups")
        return
    res = fetch_hourly([args.icao], args.hours)
    for ic, ticks in res.items():
        for t, f in ticks:
            hm = datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%H:%MZ")
            print(f"{ic} {hm} {f}°F")
        print(f"{ic}: {len(ticks)} hourly obs")


if __name__ == "__main__":
    main()
