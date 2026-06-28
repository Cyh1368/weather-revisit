#!/usr/bin/env python3
"""
peak_robustness.py — rank daily-high contracts by how ROBUST their model-vs-market
edge is to the assumed diurnal peak time.

WHY
  The forecast pins the diurnal peak (default 15:00 LST ≈ 4pm wall).  For some
  contracts the model's per-bin probabilities — and therefore the edge vs Kalshi —
  barely move when you slide the peak across the afternoon; for others they swing a
  lot.  We only want to trade the contracts whose edge stays clear regardless of the
  (uncertain) peak time.  This automates the manual "drag the peak slider 1pm→7pm and
  see if the edge holds" check.

METHOD  (mirrors dragging each station's 1pm–7pm peak-time slider)
  1. Hit the LIVE dashboard /api/data?peak=ICAO:<wall-minutes> for each peak setting
     in PEAKS (so it's the exact production fit/Monte-Carlo, all stations at once).
  2. At each setting, for every daily-high bin read model_p, kalshi_p, and
     edge = misprice = model_p − kalshi_p  (ignoring bins ruled out by the 6h-max floor).
  3. A bin's edge is ROBUST iff across ALL peak settings it keeps the SAME SIGN and
     |edge| ≥ EDGE_MIN.  A station's trade-worthiness = its best bin's WORST-CASE edge
     (the smallest |edge| over the sweep, same sign) — if even the worst case clears the
     bar, the trade survives peak-time uncertainty.
  4. Even already-peaked stations are swept, not assumed safe: the point predicted_high
     is fixed at obs_max, but the daily-high *distribution* (and thus the bins) can still
     move with the assumed peak via the running-max forward sim — so their edge is
     checked for robustness like everyone else.

OUTPUT
  - ROBUST TRADES: best bin, edge@default, worst-case edge, edge range, model_p swing.
  - FRAGILE: a strong edge at the default that decays / flips sign across the sweep
    (do NOT trade — the edge is an artifact of the assumed peak).
  - the model_p "swing" column quantifies how peak-sensitive each contract is.

RUN  (dashboard must be up — local or via tunnel):
  python3 peak_robustness.py [BASE_URL]      # default http://127.0.0.1:8099
"""
import sys, json, urllib.request, urllib.parse

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8099").rstrip("/") + "/api/data"
PEAKS = list(range(13 * 60, 19 * 60 + 1, 30))   # wall-clock minutes: 1pm..7pm, 30-min steps
EDGE_MIN = 0.12                                  # |edge| bar (same as the live monitor)


def fetch(peak_minutes=None):
    url = BASE
    if peak_minutes is not None:
        d0 = _stations
        url += "?peak=" + urllib.parse.quote(",".join(f"{ic}:{peak_minutes}" for ic in d0))
    return json.load(urllib.request.urlopen(url, timeout=180))


base = json.load(urllib.request.urlopen(BASE, timeout=180))
_stations = [g["icao"] for g in base.get("model_markets", [])]
city = {m["icao"]: m.get("city", m["icao"]) for m in base.get("metar", [])}
reached = {f["icao"]: f.get("peak_reached") for f in base["forecasts"]}

# sweep: per station -> per bin -> {edges:[...], mps:[...], kp:..}
data = {ic: {} for ic in _stations}
for pm in PEAKS:
    d = fetch(pm)
    for g in d.get("model_markets", []):
        ic = g["icao"]
        for r in g.get("rows", []):
            if r.get("impossible") or r.get("misprice") is None:
                continue
            b = data[ic].setdefault(r["subtitle"], {"edges": [], "mps": [], "kp": r.get("kalshi_p")})
            b["edges"].append(r["misprice"])
            b["mps"].append(r.get("model_p"))

rows = []
for ic in _stations:
    best = None                                   # (worst_mag, bin, default_edge, lo, hi, swing, sign)
    fragile = None                                # strongest default edge that is NOT robust
    for binname, b in data[ic].items():
        e = b["edges"]
        if len(e) < len(PEAKS):
            continue
        lo, hi = min(e), max(e)
        swing = (max(b["mps"]) - min(b["mps"])) if all(m is not None for m in b["mps"]) else None
        e_def = e[len(e) // 2]                     # ~4pm (middle of sweep) as "default"
        robust = (lo > 0 or hi < 0) and min(abs(lo), abs(hi)) >= EDGE_MIN
        worst = min(abs(lo), abs(hi)) if (lo > 0 or hi < 0) else 0.0
        if robust and (best is None or worst > best[0]):
            best = (worst, binname, e_def, lo, hi, swing, "+" if lo > 0 else "-")
        if not robust and abs(e_def) >= EDGE_MIN and (fragile is None or abs(e_def) > abs(fragile[1])):
            fragile = (binname, e_def, lo, hi, swing)
    rows.append((ic, best, fragile))

# --- report ---
def pct(x): return f"{x*100:+.0f}%" if x is not None else "  —"
robusts = [r for r in rows if r[1]]
fragiles = [r for r in rows if not r[1] and r[2]]
robusts.sort(key=lambda r: -r[1][0])

print(f"PEAK-ROBUSTNESS OF EDGE   ({base['now']})   peaks swept 1pm–7pm, EDGE_MIN={EDGE_MIN:.0%}\n")
print("ROBUST EDGES — edge holds the same sign & ≥bar across every peak time (TRADE THESE):")
print(f"  {'city':14}{'bin':14}{'edge@4pm':>10}{'worst':>7}{'range':>14}{'mp swing':>9} pk")
for ic, best, _ in robusts:
    w, bn, ed, lo, hi, sw, sg = best
    print(f"  {city.get(ic,ic)[:13]:14}{bn[:13]:14}{pct(ed):>10}{pct(w*(1 if sg=='+' else -1)):>7}"
          f"{('['+pct(lo).strip()+','+pct(hi).strip()+']'):>14}{(pct(sw) if sw is not None else '—'):>9}"
          f"{'  ✓' if reached.get(ic) else ''}")
print("    (pk ✓ = high already realised at obs_max; bins can still shift via the forward"
      " sim, so robustness is still checked, not assumed)\n")

print("FRAGILE — a strong edge at the default that decays/flips across the sweep (AVOID):")
for ic, _, frag in fragiles:
    bn, ed, lo, hi, sw = frag
    print(f"  {city.get(ic,ic)[:13]:14}{bn[:13]:14} edge@4pm {pct(ed)}  range [{pct(lo).strip()},{pct(hi).strip()}]"
          f"  mp swing {pct(sw) if sw is not None else '—'}")
if not fragiles:
    print("  (none)")
print(f"\nSUMMARY: {len(robusts)} robust / {len(fragiles)} fragile / {len(rows)-len(robusts)-len(fragiles)} no-edge"
      f"   of {len(rows)} contracts")
