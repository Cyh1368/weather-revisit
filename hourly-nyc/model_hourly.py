"""Nowcast model for KXTEMPNYCH.

Settlement target: whole-degF rounding of the KNYC :51 METAR before event
close (see README — TWC's hourly value maps to that ob; verify over time).

Estimate: T_hat = last precise ob + Open-Meteo minutely_15 delta between the
ob time and the target time. Uncertainty is a horizon-scaled Gaussian plus a
rounding/conversion term. P(yes) per strike from the normal CDF.
"""
import datetime as dt
import math

import obs_nyc
import om_nyc
import kalshi_hourly

# 2026-07-07: starting values, to be recalibrated from collected METAR history.
# sigma(h) = sqrt(SIGMA_BASE^2 + (SIGMA_RATE * h_minutes)^2) in degF.
SIGMA_BASE = 0.45   # irreducible: TWC conversion/rounding + SPECI-vs-:51 noise
SIGMA_RATE = 0.025  # ~1.5F/h drift uncertainty on top of the forecast delta


def _iso_to_epoch_min(iso):
    iso = iso.replace("Z", "+00:00")
    return dt.datetime.fromisoformat(iso).timestamp() / 60.0


def settlement_ob_time(close_iso):
    """Epoch-minute of the :51 METAR that (per current understanding) settles
    an event closing at close_iso (top of hour)."""
    return _iso_to_epoch_min(close_iso) - 9.0  # :51 of the prior hour


def nowcast(close_iso, ob=None, curve=None):
    """Return dict: t_hat_f, sigma_f, horizon_min, ob, delta_f."""
    ob = ob or obs_nyc.latest()
    if ob is None:
        return None
    curve = curve if curve is not None else om_nyc.fetch_curve()
    t_target = settlement_ob_time(close_iso)
    t_obs = _iso_to_epoch_min(ob["time_iso"])
    horizon = max(0.0, t_target - t_obs)
    f_obs = om_nyc.value_at(curve, t_obs)
    f_tgt = om_nyc.value_at(curve, t_target)
    delta = (f_tgt - f_obs) if (f_obs is not None and f_tgt is not None) else 0.0
    sigma = math.hypot(SIGMA_BASE, SIGMA_RATE * horizon)
    return {"t_hat_f": ob["temp_f"] + delta, "sigma_f": sigma,
            "horizon_min": round(horizon, 1), "delta_f": round(delta, 2), "ob": ob}


def p_above(t_hat, sigma, floor_strike):
    """P(settled whole-degF value > floor_strike). floor_strike is X.99, so the
    threshold on the continuous temp is the rounding boundary X.99+0.01-0.5."""
    boundary = math.floor(floor_strike) + 0.5  # e.g. 74.99 -> settled >= 75 -> raw >= 74.5
    z = (boundary - t_hat) / max(sigma, 1e-6)
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def _rows_for(nc, mkts):
    rows = []
    for m in mkts:
        if m["floor_strike"] is None:
            continue
        p = p_above(nc["t_hat_f"], nc["sigma_f"], m["floor_strike"])
        rows.append({**m, "model_p_yes": round(p, 3),
                     "edge_yes": None if m["yes_ask"] is None else round(p * 100 - m["yes_ask"], 1),
                     "edge_no": None if m["no_ask"] is None else round((1 - p) * 100 - m["no_ask"], 1)})
    return rows


def evaluate(event=None):
    """Model-vs-market table for the next open event (kept for CLI/collector)."""
    ne = event or kalshi_hourly.next_event()
    if ne is None:
        return None
    et, close, mkts = ne
    nc = nowcast(close)
    if nc is None:
        return None
    return {"event": et, "close": close, "nowcast": nc, "rows": _rows_for(nc, mkts)}


# 2026-07-07: display-only opportunity bar — actionable quote (2..97c) and
# model edge >= 5c after crossing the spread; mirrors "edge must clear wide
# spreads" in README. Rendered live on the dashboard, never hard-coded there.
OPP_MIN_EDGE_C = 5.0
OPP_PRICE_LO, OPP_PRICE_HI = 2, 97


def evaluate_all():
    """Evaluate every open KXTEMPNYCH event (usually the current hour, plus the
    next hour once it opens). One obs+curve fetch shared across events."""
    events = kalshi_hourly.open_markets()
    if not events:
        return []
    ob = obs_nyc.latest()
    if ob is None:
        return []
    curve = om_nyc.fetch_curve()
    out = []
    for et, mkts in sorted(events.items(),
                           key=lambda kv: min(m["close_time"] or "9999" for m in kv[1])):
        close = min(m["close_time"] for m in mkts if m["close_time"])
        nc = nowcast(close, ob=ob, curve=curve)
        if nc is None:
            continue
        rows = _rows_for(nc, mkts)
        opps = []
        for r in rows:
            for side, ask, edge in (("YES", r["yes_ask"], r["edge_yes"]),
                                    ("NO", r["no_ask"], r["edge_no"])):
                if (ask is not None and edge is not None
                        and OPP_PRICE_LO <= ask <= OPP_PRICE_HI
                        and edge >= OPP_MIN_EDGE_C):
                    opps.append({"ticker": r["ticker"], "sub_title": r["sub_title"],
                                 "side": side, "ask": ask, "edge": edge,
                                 "model_p_yes": r["model_p_yes"]})
        out.append({"event": et, "close": close, "nowcast": nc,
                    "rows": rows, "opportunities": opps})
    return out


def prediction_curve(ob=None, curve=None, minutes=130, step=15):
    """Model temperature trajectory from the last ob out ~2h:
    [{t_iso, t_hat_f, sigma_f}] every `step` minutes."""
    ob = ob or obs_nyc.latest()
    if ob is None:
        return []
    curve = curve if curve is not None else om_nyc.fetch_curve()
    t0 = _iso_to_epoch_min(ob["time_iso"])
    f0 = om_nyc.value_at(curve, t0)
    pts = []
    for h in range(0, minutes + 1, step):
        f = om_nyc.value_at(curve, t0 + h)
        delta = (f - f0) if (f is not None and f0 is not None) else 0.0
        pts.append({
            "t_iso": dt.datetime.fromtimestamp((t0 + h) * 60, dt.timezone.utc)
                       .isoformat(timespec="minutes").replace("+00:00", "Z"),
            "t_hat_f": round(ob["temp_f"] + delta, 2),
            "sigma_f": round(math.hypot(SIGMA_BASE, SIGMA_RATE * h), 2),
        })
    return pts


if __name__ == "__main__":
    ev = evaluate()
    if ev is None:
        print("no open event or no observation")
    else:
        nc = ev["nowcast"]
        print(f"{ev['event']}  closes {ev['close']}")
        print(f"ob {nc['ob']['time_iso']} {nc['ob']['temp_f']:.1f}F ({nc['ob']['kind']})  "
              f"delta {nc['delta_f']:+.2f}F over {nc['horizon_min']}min  "
              f"-> T_hat {nc['t_hat_f']:.2f}F  sigma {nc['sigma_f']:.2f}F")
        for r in ev["rows"]:
            print(f"  {r['sub_title']:>14}  model {r['model_p_yes']:5.3f}  "
                  f"yes {r['yes_bid']}/{r['yes_ask']}  no {r['no_bid']}/{r['no_ask']}  "
                  f"edgeY {r['edge_yes']}  edgeN {r['edge_no']}")
