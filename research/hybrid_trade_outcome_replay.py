#!/usr/bin/env python3
"""Compare original trade outcomes with a cutoff-safe hybrid model replay.

For each unique recorded auto-trade replay, this reconstructs the hybrid from
the immutable cutoff fit inputs and strictly earlier completed station days.
It then treats the model's more-likely contract side (YES when P(YES) >= 50%,
otherwise NO) as the hybrid decision.  This is a directional-model comparison,
not a claim that the complete auto-entry price/stress rule would submit every
such order again.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import asos_temp  # noqa: E402
import dashboard as dash  # noqa: E402
import temperature_shape  # noqa: E402


def day_end(event_date: dt.date, icao: str) -> float:
    offset = asos_temp.ICAO_TO_LST_OFFSET.get(icao, 0)
    return (dt.datetime.combine(event_date + dt.timedelta(days=1), dt.time(0),
                                tzinfo=dt.timezone.utc)
            - dt.timedelta(hours=offset)).timestamp()


def first_replays(replays: Path):
    """Yield one stored cutoff per actually attempted contract."""
    seen = set()
    with replays.open() as handle:
        for line in handle:
            try:
                record = json.loads(line)
                decision = record["decision_as_of"]
                ticker = decision["ticker"]
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                continue
            if ticker in seen:
                continue
            seen.add(ticker)
            yield record


def replay_record(record: dict, data_dir: Path, outcomes: dict) -> dict | None:
    decision = record["decision_as_of"]
    model = record.get("model") or {}
    forecast = model.get("stored_harmonic_at_trade") or model.get("forecast_at_trade") or {}
    ticker, icao = decision.get("ticker"), decision.get("icao")
    if not ticker or not icao or outcomes.get(ticker) not in ("yes", "no"):
        return None
    try:
        event_date = dt.date.fromisoformat(decision["event_date"])
        line = forecast["line"]
        asof = float(line[0][0])
        predicted_high = float(forecast["predicted_high_f"])
    except (KeyError, TypeError, ValueError, IndexError):
        return None
    inputs = []
    for point in forecast.get("fit_inputs") or []:
        try:
            inputs.append((float(point["epoch"]), float(point["temp_f"])))
        except (KeyError, TypeError, ValueError):
            continue
    observed = []
    for point in (record.get("observations") or {}).get("madis_5min_f") or []:
        try:
            epoch, value = float(point["epoch"]), float(point["temp_f"])
            if epoch <= asof:
                observed.append((epoch, value))
        except (KeyError, TypeError, ValueError):
            continue
    running_max = max((value for _, value in observed), default=None)
    if not inputs or running_max is None:
        return None
    end = day_end(event_date, icao)
    analog = temperature_shape.build_analog_path(
        inputs, temperature_shape.load_prior_days(str(data_dir), icao, event_date, end),
        end, asof_epoch=asof)
    raw = {
        "model": forecast.get("model", "harmonic"), "line": line,
        "band": forecast.get("band") or [], "predicted_high": predicted_high,
        "high_ci95": float(forecast.get("high_ci95_f") or 1.0),
        "peak_time_epoch": float(forecast.get("peak_time_epoch") or asof),
        "high_dist": forecast.get("high_dist"),
    }
    hybrid = temperature_shape.blend_harmonic_with_analog(
        raw, analog, running_max, end - 6 * 3600, weight=0.75)
    candidate = decision.get("candidate") or {}
    yes_probability = dash.yes_prob(hybrid.get("high_dist") or {},
                                    candidate.get("floor"), candidate.get("cap"))
    if yes_probability is None:
        return None
    original_side = str(decision.get("side") or "").upper()
    settled_yes = outcomes[ticker] == "yes"
    hybrid_side = "YES" if yes_probability >= 0.5 else "NO"
    return {
        "ticker": ticker, "event_date": event_date.isoformat(), "icao": icao,
        "settled_yes": settled_yes, "original_side": original_side,
        "original_outcome": "won" if (original_side == "YES") == settled_yes else "lost",
        "hybrid_side": hybrid_side,
        "hybrid_outcome": "won" if (hybrid_side == "YES") == settled_yes else "lost",
        "hybrid_yes_probability": round(yes_probability, 6),
        "harmonic_high_f": round(predicted_high, 2),
        "hybrid_high_f": round(float(hybrid["predicted_high"]), 2),
        "analog_days": analog.n_days if analog else 0,
        "hybrid_used_analog": bool(analog),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replays", default="data/auto_trade_replays.jsonl")
    parser.add_argument("--results", default="data/market_results_cache.json")
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--output", default="results/replays/hybrid_trade_outcome_replay.csv")
    args = parser.parse_args(argv)
    outcomes = json.loads(Path(args.results).read_text())
    rows = [row for record in first_replays(Path(args.replays))
            if (row := replay_record(record, Path(args.data_dir), outcomes))]
    if not rows:
        raise SystemExit("no replay rows with a cached yes/no outcome")
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    matrix = Counter((row["original_outcome"], row["hybrid_outcome"]) for row in rows)
    print(f"scored {len(rows)} unique replay contracts; wrote {output}")
    print("                     hybrid won  hybrid lost")
    print(f"original won       {matrix['won', 'won']:>10}  {matrix['won', 'lost']:>11}")
    print(f"original lost      {matrix['lost', 'won']:>10}  {matrix['lost', 'lost']:>11}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
