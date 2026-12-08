#!/usr/bin/env python3
"""Replay live entry rules after rebuilding the *hybrid* probability surface.

The candidate ledger predates the hybrid rollout, so it cannot be used to tune
hybrid thresholds.  This script starts from immutable auto-trade replay
snapshots, refits the archived observations with the live harmonic/analog
pipeline, and then sweeps the entry thresholds on the resulting probabilities.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import itertools
import json
import random
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import asos_temp  # noqa: E402
import dashboard as dash  # noqa: E402
import fetch_metar  # noqa: E402
import forecast  # noqa: E402
import live_dashboard as live  # noqa: E402
import temperature_shape  # noqa: E402


GRID = (4, 5, 6, 8, 10, 12, 15, 20)
PROFIT = (0, 4, 5, 8, 10, 12, 15, 20)
PRICE = (75, 80, 85, 90, 95)
DISTANCE = (None, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0)
WEIGHTS = (0.50, 0.65, 0.75, 0.85, 1.00)
FIT_START_HOURS = (6, 7, 8, 9, 10)
PRIOR_DAYS = (3, 5, 7)


def _day_end(event_date: dt.date, icao: str) -> float:
    offset = asos_temp.ICAO_TO_LST_OFFSET.get(icao, 0)
    return (dt.datetime.combine(event_date + dt.timedelta(days=1), dt.time(),
                                tzinfo=dt.timezone.utc)
            - dt.timedelta(hours=offset)).timestamp()


def _unique_replays(path: Path) -> list[dict]:
    rows, seen = [], set()
    with path.open() as handle:
        for line in handle:
            try:
                row = json.loads(line)
                ticker = row["decision_as_of"]["ticker"]
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                continue
            if ticker in seen:
                continue
            seen.add(ticker)
            rows.append(row)
    return rows


def _points(record: dict) -> tuple[list[tuple[float, float]], list[float], float]:
    """Return full current-day points, half-widths, and the exact cutoff."""
    obs = record.get("observations") or {}
    points = []
    for p in obs.get("madis_5min_f") or []:
        try:
            points.append(((float(p["epoch"])), float(p["temp_f"]), 0.9))
        except (KeyError, TypeError, ValueError):
            continue
    for p in obs.get("metar_hourly_f") or []:
        try:
            points.append(((float(p["epoch"])), float(p["temp_f"]), 0.09))
        except (KeyError, TypeError, ValueError):
            continue
    points.sort(key=lambda p: p[0])
    f = (record.get("model") or {}).get("forecast_at_trade") or {}
    try:
        cutoff = float((f.get("line") or [])[0][0])
    except (IndexError, TypeError, ValueError):
        cutoff = max((p[0] for p in points), default=0.0)
    points = [p for p in points if p[0] <= cutoff + 1e-6]
    return ([(t, v) for t, v, _ in points], [h for _, _, h in points], cutoff)


def _fit_inputs(record: dict, start_hour: int) -> tuple[list[tuple[float, float]], list[float]]:
    """Build the live fit window, with the stored window as the exact baseline."""
    full, hws, cutoff = _points(record)
    decision = record["decision_as_of"]
    event_date = dt.date.fromisoformat(decision["event_date"])
    icao = decision["icao"]
    tz = ZoneInfo(live.ICAO_TO_TZ.get(icao, "UTC"))
    start = dt.datetime.combine(event_date, dt.time(start_hour), tzinfo=tz).timestamp()
    kept = [(p, hw) for p, hw in zip(full, hws) if start <= p[0] <= cutoff + 1e-6]
    return [p for p, _ in kept], [hw for _, hw in kept]


def _weather_state(record: dict) -> dict | None:
    w = ((record.get("model") or {}).get("weather_snapshot") or {})
    if not w:
        return None
    temp, dew = w.get("temp_f"), w.get("dewpoint_f")
    spread = temp - dew if isinstance(temp, (int, float)) and isinstance(dew, (int, float)) else None
    return fetch_metar.classify_wx(w.get("raw"), w.get("precip_in"),
                                   w.get("visibility_mi"), spread=spread)


def _analog(record: dict, data_dir: Path, max_days: int, min_days: int,
            start_hour: int) -> tuple[temperature_shape.AnalogPath | None, list[tuple[float, float]], list[float], float, float, float]:
    decision = record["decision_as_of"]
    date = dt.date.fromisoformat(decision["event_date"])
    icao = decision["icao"]
    end = _day_end(date, icao)
    full, _, cutoff = _points(record)
    fit, hws = _fit_inputs(record, start_hour)
    prior = temperature_shape.load_prior_days(str(data_dir), icao, date, end,
                                              max_days=max_days)
    analog = temperature_shape.build_analog_path(full, prior, end,
                                                 asof_epoch=cutoff,
                                                 min_days=min_days)
    local = dt.datetime.fromtimestamp(cutoff, dt.timezone.utc).astimezone(
        ZoneInfo(live.ICAO_TO_TZ.get(icao, "UTC")))
    peak_end = local.replace(hour=18, minute=0, second=0, microsecond=0).timestamp()
    return analog, fit, hws, cutoff, end, peak_end


def _weathered_raw(record: dict, fit: list[tuple[float, float]], hws: list[float],
                   end: float, peak_end: float, pm: int, seed: str) -> dict | None:
    decision = record["decision_as_of"]
    icao = decision["icao"]
    cutoff = float((record["model"]["forecast_at_trade"]["line"] or [[0]])[0][0])
    local_mid = end - 86400.0
    local = dt.datetime.fromtimestamp(cutoff, dt.timezone.utc).astimezone(
        ZoneInfo(live.ICAO_TO_TZ.get(icao, "UTC")))
    peak_sec = (local.replace(hour=pm // 60, minute=pm % 60, second=0,
                              microsecond=0).timestamp() - local_mid)
    full, full_hws, _ = _points(record)
    return forecast.fit_and_predict(
        fit, day_end_epoch=end, halfwidths=hws, peak_end_epoch=peak_end,
        wx_state=_weather_state(record), peak_sec=peak_sec, n_sims=800,
        rng=random.Random(f"hybrid:{seed}:{pm}"),
        running_max_temps=full, running_max_halfwidths=full_hws)


def _dist_for(raw: dict | None, analog, running_max: float, peak_end: float,
              weight: float, floor: float | None) -> dict[int, float]:
    if not raw:
        return {}
    hybrid = temperature_shape.blend_harmonic_with_analog(
        raw, analog, running_max, peak_end, weight=weight)
    dist = {int(k): float(v) for k, v in (hybrid.get("high_dist") or {}).items()}
    return dash.condition_dist_floor(dist, floor)


def _row_prob(dist: dict[int, float], floor, cap) -> float | None:
    return dash.yes_prob(dist, floor, cap)


def reconstruct(record: dict, data_dir: Path, weight: float, max_days: int,
                min_days: int, start_hour: int, raw_cache=None, analog_cache=None) -> dict | None:
    decision = record["decision_as_of"]
    ticker, icao = decision.get("ticker"), decision.get("icao")
    if not ticker or not icao:
        return None
    outcomes = {}  # filled by caller after reconstruction
    cache_key = (ticker, start_hour, max_days, min_days)
    if analog_cache is not None and cache_key in analog_cache:
        analog, fit, hws, cutoff, end, peak_end = analog_cache[cache_key]
    else:
        analog, fit, hws, cutoff, end, peak_end = _analog(
            record, data_dir, max_days, min_days, start_hour)
        if analog_cache is not None:
            analog_cache[cache_key] = (analog, fit, hws, cutoff, end, peak_end)
    if len(fit) < 6:
        return None
    model = record.get("model") or {}
    grid = model.get("surf_grid") or list(range(720, 1141, 30))
    full, _, _ = _points(record)
    running_max = max((v for _, v in full), default=None)
    if running_max is None:
        return None
    dists = {pm: {} for pm in grid}
    raw_key = (ticker, start_hour)
    raw_by_pm = (raw_cache.setdefault(raw_key, {}) if raw_cache is not None else {})
    for pm in grid:
        if pm not in raw_by_pm:
            raw_by_pm[pm] = _weathered_raw(record, fit, hws, end, peak_end, int(pm), ticker)
        raw = raw_by_pm[pm]
        dists[pm] = _dist_for(raw, analog, running_max, peak_end, weight, None)

    # Refit once at the stored slider peak for the live ``pred_hi`` diagnostic.
    fwin = (model.get("forecast_at_trade") or {}).get("fit_window") or {}
    main_pm = int(fwin.get("peak_wall_min") or 900)
    if main_pm not in raw_by_pm:
        raw_by_pm[main_pm] = _weathered_raw(record, fit, hws, end, peak_end, main_pm, ticker)
    raw_main = raw_by_pm[main_pm]
    hybrid_main = temperature_shape.blend_harmonic_with_analog(
        raw_main, analog, running_max, peak_end, weight=weight) if raw_main else None
    ens = ((model.get("ensemble_summary") or [{}])[0])
    if not ens:
        ens = model.get("ensemble_raw") or {}
    quotes = {q.get("ticker"): q for q in (record.get("market") or {}).get("quote_surface_all_bins") or []}
    rows = []
    for b in model.get("surfaced_sweep_all_bins") or []:
        tk = b.get("ticker")
        q = quotes.get(tk) or {}
        floor, cap = b.get("floor"), b.get("cap")
        if floor is None and q.get("floor_strike") is not None:
            floor = q.get("floor_strike")
        if cap is None and q.get("cap_strike") is not None:
            cap = q.get("cap_strike")
        try:
            floor = int(float(floor)) if floor not in (None, "") else None
        except (TypeError, ValueError):
            floor = None
        try:
            cap = int(float(cap)) if cap not in (None, "") else None
        except (TypeError, ValueError):
            cap = None
        ps = [_row_prob(dists.get(pm, {}), floor, cap) or 0.0 for pm in grid]
        # The live magnitude stress shifts the bin, not the simulated distribution.
        up = [_row_prob(dists.get(pm, {}), None if floor is None else floor - 1,
                        None if cap is None else cap - 1) or 0.0 for pm in grid]
        down = [_row_prob(dists.get(pm, {}), None if floor is None else floor + 1,
                          None if cap is None else cap + 1) or 0.0 for pm in grid]
        ya, yb = q.get("yes_ask_c"), q.get("yes_bid_c")
        kalshi_p = ((float(yb) + float(ya)) / 200.0
                    if ya is not None and yb is not None else b.get("kalshi_p"))
        if kalshi_p is None or ya is None or yb is None:
            continue
        side = "YES" if float(kalshi_p) >= 0.5 else "NO"
        quote = float(ya) if side == "YES" else 100.0 - float(yb)
        rows.append({
            "ticker": tk, "icao": icao, "event_date": decision.get("event_date"),
            "floor": floor, "cap": cap, "side": side, "quote_cents": quote,
            "cost": quote / 100.0, "fee": 0.07 * (quote / 100.0) * (1 - quote / 100.0),
            "kalshi_p": float(kalshi_p), "local_min": b.get("local_min"),
            "model_ps": ps, "model_ps_up": up, "model_ps_down": down,
            "pred_hi": float(hybrid_main.get("predicted_high", running_max)) if hybrid_main else running_max,
            "ensemble_temp": ens.get("peak_temp_mean"), "ensemble_sd": ens.get("peak_temp_sd"),
            "ensemble_peak_wall_min": ens.get("peak_wall_min"),
            "ensemble_peak_sd_min": ens.get("peak_sd_min"),
            "ensemble_distance_f": abs(float(hybrid_main.get("predicted_high", running_max)) - float(ens["peak_temp_mean"]))
            if hybrid_main and ens.get("peak_temp_mean") is not None else None,
        })
    return {"ticker": ticker, "icao": icao, "event_date": decision.get("event_date"),
            "captured_at": record.get("captured_at_utc"), "rows": rows,
            "grid": grid, "weight": weight, "start_hour": start_hour,
            "max_days": max_days, "analog_days": analog.n_days if analog else 0}


def _window(grid, row):
    p = row.get("ensemble_peak_wall_min")
    if p is None:
        return (780, 1020)
    sd = row.get("ensemble_peak_sd_min")
    hw = 60 if sd is None else max(30, min(120, round(float(sd))))
    lo = max(min(grid), min(max(grid), float(p) - hw))
    hi = max(min(grid), min(max(grid), float(p) + hw))
    return min(lo, hi), max(lo, hi)


def qualify(row, grid, gap, profit, price, max_distance):
    lmin = row.get("local_min")
    if lmin is None or not (660 <= float(lmin) < 1080):
        return None
    peak = row.get("ensemble_peak_wall_min")
    if peak is None or max(0.0, (float(peak) - float(lmin)) / 60.0) >= 2.5:
        return None
    if row["quote_cents"] < price:
        return None
    lo, hi = _window(grid, row)
    idx = [i for i, pm in enumerate(grid) if lo <= pm <= hi]
    if not idx:
        return None
    all_p = [row["model_ps"][i] for i in idx] + [row["model_ps_up"][i] for i in idx] + [row["model_ps_down"][i] for i in idx]
    robust_lo, robust_hi = min(all_p), max(all_p)
    worst = robust_lo if row["side"] == "YES" else 1 - robust_hi
    robust_gap = 100 * (worst - row["cost"] - row["fee"])
    max_profit = 100 * (1 - row["cost"] - row["fee"])
    if robust_gap < gap or max_profit < profit:
        return None
    ens = row.get("ensemble_temp")
    if ens is None:
        return None
    in_bin = ((row["floor"] is None or float(ens) >= float(row["floor"]) - 0.5)
              and (row["cap"] is None or float(ens) < float(row["cap"]) + 0.5))
    if (in_bin if row["side"] == "YES" else not in_bin) is False:
        return None
    if max_distance is not None and (row.get("ensemble_distance_f") is None or row["ensemble_distance_f"] > max_distance):
        return None
    result = dict(row)
    result.update({"robust_gap_cents": robust_gap, "max_profit_cents": max_profit,
                   "worst_win_probability": worst})
    return result


def simulate(snapshots, outcomes, gap, profit, price, max_distance):
    claimed = set(); selected = []
    for snap in sorted(snapshots, key=lambda x: (x.get("captured_at") or "", x.get("ticker", ""))):
        event = (snap.get("icao"), snap.get("event_date"))
        if event in claimed:
            continue
        eligible = []
        for row in snap.get("rows", []):
            if outcomes.get(row["ticker"]) not in ("yes", "no"):
                continue
            q = qualify(row, snap["grid"], gap, profit, price, max_distance)
            if q:
                q["outcome"] = outcomes[row["ticker"]]
                q["won"] = ((q["side"] == "YES") == (q["outcome"] == "yes"))
                q["pnl_one_contract"] = (1 - q["cost"] - q["fee"]) if q["won"] else -(q["cost"] + q["fee"])
                q["pnl_one_dollar_stake"] = q["pnl_one_contract"] / q["cost"]
                eligible.append(q)
        if not eligible:
            continue
        chosen = max(eligible, key=lambda r: (r["max_profit_cents"], r["ticker"]))
        selected.append(chosen); claimed.add(event)
    return {"trades": len(selected), "wins": sum(r["won"] for r in selected),
            "losses": sum(not r["won"] for r in selected),
            "pnl_one_contract": sum(r["pnl_one_contract"] for r in selected),
            "pnl_one_dollar_stake": sum(r["pnl_one_dollar_stake"] for r in selected),
            "selected": selected}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--replays", default="data/auto_trade_replays.jsonl")
    ap.add_argument("--results", default="data/market_results_cache.json")
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--output", default="results/replays/hybrid_replay_rows.csv")
    ap.add_argument("--sweep-output", default="results/replays/hybrid_rule_sweep.csv")
    ap.add_argument("--quick", action="store_true", help="only current weight/window for a faster smoke test")
    args = ap.parse_args(argv)
    outcomes = json.loads(Path(args.results).read_text())
    replays = _unique_replays(Path(args.replays))
    settings = [(0.75, 7, 3, 8)] if args.quick else list(itertools.product(WEIGHTS, PRIOR_DAYS, (3,), FIT_START_HOURS))
    all_stats = []
    best = None
    raw_cache, analog_cache = {}, {}
    for weight, max_days, min_days, start_hour in settings:
        snaps = []
        for record in replays:
            row = reconstruct(record, Path(args.data_dir), weight, max_days, min_days, start_hour,
                              raw_cache=raw_cache, analog_cache=analog_cache)
            if row:
                snaps.append(row)
        for gap, profit, price, distance in itertools.product(GRID, PROFIT, PRICE, DISTANCE):
            stats = simulate(snaps, outcomes, gap, profit, price, distance)
            item = {"weight": weight, "max_prior_days": max_days, "fit_start_hour": start_hour,
                    "min_robust_gap_cents": gap, "min_profit_cents": profit,
                    "min_side_price_cents": price, "max_ensemble_distance_f": distance,
                    **{k: v for k, v in stats.items() if k != "selected"}}
            all_stats.append(item)
            if best is None or item["pnl_one_dollar_stake"] > best["pnl_one_dollar_stake"]:
                best = item
        if args.quick:
            with Path(args.output).open("w", newline="") as h:
                # Flatten the row-level surface only for the quick/current setting.
                w = csv.DictWriter(h, fieldnames=["ticker", "icao", "event_date", "captured_at", "weight", "max_days", "start_hour", "rows"])
                w.writeheader()
                for s in snaps:
                    w.writerow({k: s.get(k) for k in ("ticker", "icao", "event_date", "captured_at", "weight", "max_days", "start_hour")} | {"rows": json.dumps(s["rows"])})
    out = Path(args.sweep_output); out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="") as h:
        w = csv.DictWriter(h, fieldnames=list(all_stats[0])); w.writeheader(); w.writerows(all_stats)
    print(f"replays={len(replays)} settings={len(settings)}")
    print("best", best)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
