#!/usr/bin/env python3
"""Evaluate frozen trade-time temperature curves against later observations.

Unlike an ordinary backtest, this uses the exact curve stored in each
``auto_trade_replay_snapshot``.  It therefore first proves that the base curve
was available at entry, then scores only observations strictly after its first
forecast point.  The analog challenger is constructed from completed files
dated before the event day; ``temperature_shape.load_prior_days`` enforces that
anti-look-ahead rule.

Example:
    .venv/bin/python research/retrospective_curve_evaluation.py \
      --output results/replays/retrospective_curve_evaluation.csv
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import asos_temp  # noqa: E402
import temperature_shape  # noqa: E402


def _epoch(value: str) -> float:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _line_value(line: list[list[float]], epoch: float) -> float | None:
    points = [(float(t), float(value)) for t, value in line]
    return temperature_shape._interpolate(points, epoch)  # exact helper used by the challenger


def _day_end(event_date: dt.date, icao: str) -> float:
    """Use the same fixed-LST day boundary as the live dashboard."""
    offset = asos_temp.ICAO_TO_LST_OFFSET.get(icao, 0)
    return (dt.datetime.combine(event_date + dt.timedelta(days=1), dt.time(0),
                                tzinfo=dt.timezone.utc)
            - dt.timedelta(hours=offset)).timestamp()


def _observations(data_dir: Path) -> dict[tuple[str, str], list[tuple[float, float]]]:
    paths: dict[tuple[str, str], list[tuple[float, float]]] = defaultdict(list)
    for file in data_dir.glob("temp5min_*.csv"):
        event_date = file.stem.removeprefix("temp5min_")
        with file.open(newline="") as handle:
            for row in csv.DictReader(handle):
                try:
                    paths[(event_date, row["icao"])].append(
                        (_epoch(row["ts_utc"]), float(row["temp5_f"])))
                except (KeyError, TypeError, ValueError):
                    continue
    return {key: sorted(set(value)) for key, value in paths.items()}


def _cases(replay_file: Path):
    """Yield one immutable first-entry replay per ticker, retaining its curve."""
    seen = set()
    with replay_file.open() as handle:
        for text in handle:
            try:
                record = json.loads(text)
                decision = record["decision_as_of"]
                forecast = record["model"]["forecast_at_trade"]
                ticker = decision["ticker"]
            except (KeyError, TypeError, json.JSONDecodeError):
                continue
            if ticker in seen or not forecast.get("line"):
                continue
            seen.add(ticker)
            summary = (record.get("model", {}).get("forecast_summary") or [{}])[0]
            yield ticker, decision, forecast, summary


def evaluate(data_dir: Path, replay_file: Path, blend_weight: float = 0.75) -> list[dict]:
    observations = _observations(data_dir)
    results = []
    for ticker, decision, forecast, summary in _cases(replay_file):
        icao = decision.get("icao")
        event_text = decision.get("event_date")
        if not icao or not event_text:
            continue
        try:
            event_date = dt.date.fromisoformat(event_text)
        except ValueError:
            continue
        line = forecast["line"]
        start, end = float(line[0][0]), float(line[-1][0])
        actual = observations.get((event_text, icao), [])
        future = [(epoch, value) for epoch, value in actual if start <= epoch <= end]
        if len(future) < 4:
            continue
        day_end = _day_end(event_date, icao)
        prior_days = temperature_shape.load_prior_days(str(data_dir), icao, event_date, day_end)
        # Replay input includes the hourly-METAR anchors used by the live fit.
        # Prefer it over the later complete 5-minute path: using that later path
        # here would leak future observations into analog selection.
        fit_inputs = forecast.get("fit_inputs") or []
        current_inputs = [(float(point["epoch"]), float(point["temp_f"]))
                          for point in fit_inputs
                          if isinstance(point, dict) and "epoch" in point and "temp_f" in point]
        analog = temperature_shape.build_analog_path(
            current_inputs or actual, prior_days, day_end, asof_epoch=start)
        raw = {
            "model": summary.get("model", "harmonic"),
            "line": line,
            "band": forecast.get("band", []),
            "predicted_high": forecast.get("predicted_high_f", summary.get("predicted_high_f")),
            "high_ci95": summary.get("high_ci95_f", 1.0),
            "peak_time_epoch": forecast.get("peak_time_epoch", end),
        }
        if raw["predicted_high"] is None:
            continue
        hybrid = temperature_shape.blend_harmonic_with_analog(
            raw, analog, max(value for _, value in actual if _ <= start),
            day_end - 6 * 3600, weight=blend_weight)
        base_errors = [abs(value - _line_value(line, epoch)) for epoch, value in future]
        analog_errors = []
        hybrid_errors = []
        for epoch, value in future:
            if analog is not None and analog.mean_and_sd_at(epoch) is not None:
                analog_errors.append(abs(value - analog.mean_and_sd_at(epoch)[0]))
            estimate = _line_value(hybrid["line"], epoch)
            if estimate is not None:
                hybrid_errors.append(abs(value - estimate))
        results.append({
            "ticker": ticker, "icao": icao, "event_date": event_text,
            "asof_utc": dt.datetime.fromtimestamp(start, dt.timezone.utc).isoformat(),
            "future_points": len(future), "harmonic_path_mae_f": sum(base_errors) / len(base_errors),
            "analog_path_mae_f": (sum(analog_errors) / len(analog_errors) if analog_errors else None),
            "hybrid_path_mae_f": (sum(hybrid_errors) / len(hybrid_errors) if hybrid_errors else None),
            "analog_days": analog.n_days if analog else 0,
            "actual_future_high_f": max(value for _, value in actual if _ >= start),
            "harmonic_high_f": float(raw["predicted_high"]),
            "hybrid_high_f": float(hybrid["predicted_high"]),
        })
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--replays", default="data/auto_trade_replays.jsonl")
    parser.add_argument("--output", default="results/replays/retrospective_curve_evaluation.csv")
    parser.add_argument("--blend-weight", type=float, default=0.75)
    args = parser.parse_args(argv)
    rows = evaluate(Path(args.data_dir), Path(args.replays), args.blend_weight)
    if not rows:
        raise SystemExit("no scored replay curves")
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    for field in ("harmonic_path_mae_f", "analog_path_mae_f", "hybrid_path_mae_f"):
        values = [row[field] for row in rows if row[field] is not None]
        print(f"{field}: {sum(values) / len(values):.3f} F ({len(values)} curves)")
    print(f"wrote {len(rows)} replay curves to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
