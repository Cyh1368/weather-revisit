#!/usr/bin/env python3
"""Score fixed entry rules on later, archived candidate snapshots."""
from __future__ import annotations

import argparse
import bisect
import datetime as dt
import itertools
import json
from collections import defaultdict
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data"
MAX_SWEEP_MARKER_DELAY_SEC = 0.25


def records(path):
    with path.open() as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def timestamp(row):
    return dt.datetime.fromisoformat(row["ts_utc"]).timestamp()


def load_sweeps(data):
    markers = sorted(
        timestamp(row) for row in records(data / "auto_trade_decisions.jsonl")
        if row["event"] == "auto_trade_sweep"
    )
    groups = defaultdict(list)
    matched = 0
    unmatched = 0
    for row in records(data / "auto_trade_candidates.jsonl"):
        if row["event"] != "auto_trade_candidate_snapshot":
            continue
        when = timestamp(row)
        index = bisect.bisect_left(markers, when)
        # Candidate rows are written before the sweep marker and each row
        # gets its own timestamp. Lack of a shared ID makes the join inferred.
        if index < len(markers) and markers[index] - when <= MAX_SWEEP_MARKER_DELAY_SEC:
            groups[(markers[index], 0)].append(row)
            matched += 1
        else:
            groups[(when, 1)].append(row)
            unmatched += 1
    return [groups[key] for key in sorted(groups)], matched, unmatched


def load_outcomes(data):
    cached = json.loads((data / "market_results_cache.json").read_text())
    provisional_path = data / "provisional_market_results.json"
    provisional = json.loads(provisional_path.read_text()) if provisional_path.exists() else {}
    provisional_markets = provisional.get("markets", provisional)
    outcomes = {
        ticker: result for ticker, result in cached.items()
        if ticker not in provisional_markets and result in ("yes", "no")
    }
    final_path = data / "strategy_exchange_outcomes.json"
    if final_path.exists():
        final = json.loads(final_path.read_text())
        for ticker, item in final.items():
            result = item.get("result") if isinstance(item, dict) else item
            if result not in ("yes", "no"):
                continue
            if isinstance(item, dict) and item.get("status") not in ("finalized", "settled"):
                continue
            if ticker in outcomes and outcomes[ticker] != result:
                raise ValueError(f"Conflicting final results for {ticker}: {outcomes[ticker]} vs {result}")
            outcomes[ticker] = result
    return outcomes


def baseline_gate(row, require_known_freshness):
    distance = row["ensemble_distance_f"]
    distance_limit = row.get("active_max_ensemble_distance_f")
    distance_passes = distance_limit is None or distance is None or distance <= distance_limit
    freshness = row.get("forecast_input_fresh")
    freshness_passes = freshness is True or (freshness is None and not require_known_freshness)
    return distance_passes and freshness_passes


def select(sweeps, predicate, after_date, require_known_freshness):
    selected = {}
    for sweep in sweeps:
        for row in sorted(sweep, key=lambda item: item["max_profit_cents"], reverse=True):
            station_day = (row["icao"], row["event_date"])
            if (row["event_date"] > after_date and station_day not in selected
                    and baseline_gate(row, require_known_freshness) and predicate(row)):
                selected[station_day] = row
    return selected


def summarize(selected, outcomes):
    days = defaultdict(lambda: {
        "entries": 0, "wins": 0, "losses": 0, "unresolved": 0, "quote_pnl_dollars": 0.0,
    })
    missing_freshness = 0
    unresolved_cost = 0.0
    for (_, day), row in selected.items():
        stats = days[day]
        stats["entries"] += 1
        missing_freshness += "forecast_input_fresh" not in row
        outcome = outcomes.get(row["ticker"])
        if outcome not in ("yes", "no"):
            stats["unresolved"] += 1
            unresolved_cost += row["cost"] + row["fee"]
            continue
        won = row["side"].lower() == outcome
        stats["wins" if won else "losses"] += 1
        stats["quote_pnl_dollars"] += won - row["cost"] - row["fee"]
    columns = ("entries", "wins", "losses", "unresolved", "quote_pnl_dollars")
    totals = {column: sum(day[column] for day in days.values()) for column in columns}
    lower_bound = totals["quote_pnl_dollars"] - unresolved_cost
    return {
        **totals,
        "quote_pnl_bounds_given_unresolved": [lower_bound, lower_bound + totals["unresolved"]],
        "selected_missing_freshness": missing_freshness,
        "by_event_date": dict(sorted(days.items())),
    }


def floor(row, cents=10):
    return row["profit_threshold_pass"][str(cents)]


def confidence(row):
    return row["worst_win_probability"] <= 0.96


def late(row):
    return row["local_min"] >= 770


def clear_weather(row):
    weather = row.get("weather") or {}
    return not (weather.get("status") == "fresh" and weather.get("is_precip") is True)


def tight_ensemble_agreement(row):
    distance = row["ensemble_distance_f"]
    return floor(row) and row["robust_gap_cents"] >= 5 and distance is not None and distance <= 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DATA)
    args = parser.parse_args()
    sweeps, matched, unmatched = load_sweeps(args.data)
    outcomes = load_outcomes(args.data)
    cohorts = {
        "frozen_payoff_floors": ("2026-10-28", {
            "baseline_10c": floor,
            "payoff_5c": lambda row: floor(row, 5),
            "payoff_15c": lambda row: floor(row, 15),
        }),
        "retrospective_filters_after_provisional_sample": ("2026-11-01", {
            "baseline_10c": floor,
            "confidence_cap_96pct": lambda row: floor(row) and confidence(row),
            "after_1250_local": lambda row: floor(row) and late(row),
            "confidence_cap_and_after_1250": lambda row: floor(row) and confidence(row) and late(row),
        }),
        "fresh_precipitation_component_after_reliability_report": ("2026-11-04", {
            "baseline_10c": floor,
            "block_fresh_precipitation": lambda row: floor(row) and clear_weather(row),
        }),
        "original_level_agreement_rule_after_threshold_report": ("2026-11-05", {
            "baseline_10c": floor,
            "gap_5c_ensemble_distance_1f": tight_ensemble_agreement,
        }),
    }
    result = {"candidate_rows_matched_to_sweep_marker": matched,
              "candidate_rows_without_sweep_marker": unmatched, "cohorts": {}}
    for name, (after_date, rules) in cohorts.items():
        cohort = {"after_event_date": after_date}
        for require_known_freshness, (label, predicate) in itertools.product((False, True), rules.items()):
            view = "freshness_required" if require_known_freshness else "historical_gates"
            selected = select(sweeps, predicate, after_date, require_known_freshness)
            cohort.setdefault(view, {})[label] = summarize(selected, outcomes)
        result["cohorts"][name] = cohort
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
