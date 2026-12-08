#!/usr/bin/env python3
"""Replay auto-entry threshold rules against archived candidate snapshots.

Candidate snapshots are prospective inputs, not proof that an order was
submitted.  The script therefore reports both a candidate-snapshot cohort and
an executed-claim cohort.  P&L is normalized to one contract so it can be
compared independently of the historical $1/$5 stake changes.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import itertools
import json
from collections import Counter
from pathlib import Path


GAP_CENTS = (4, 5, 6, 8, 10, 12, 15, 20)
PROFIT_CENTS = (0, 4, 5, 8, 10, 12, 15, 20)
SIDE_PRICE_CENTS = (75, 80, 85, 90, 95)
MAX_ENSEMBLE_DISTANCE_F = (None, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0)


def _timestamp(value: str, fallback: int) -> float:
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (AttributeError, TypeError, ValueError):
        return float(fallback)


def _load_candidates(path: Path, outcomes: dict) -> list[dict]:
    rows = []
    with path.open() as handle:
        for number, line in enumerate(handle):
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            ticker = row.get("ticker")
            outcome = outcomes.get(ticker)
            if not ticker or outcome not in ("yes", "no"):
                continue
            row["_ts"] = _timestamp(row.get("ts_utc"), number)
            row["_outcome"] = outcome
            row["_event"] = (row.get("icao"), row.get("event_date"))
            rows.append(row)
    return sorted(rows, key=lambda row: (row["_ts"], row["ticker"]))


def _load_claims(path: Path, outcomes: dict) -> list[dict]:
    rows, seen = [], set()
    with path.open() as handle:
        for number, line in enumerate(handle):
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("event") != "auto_trade_claim":
                continue
            ticker, outcome = row.get("ticker"), outcomes.get(row.get("ticker"))
            if not ticker or ticker in seen or outcome not in ("yes", "no"):
                continue
            seen.add(ticker)
            row["_ts"] = _timestamp(row.get("ts_utc"), number)
            row["_outcome"] = outcome
            row["_event"] = (row.get("icao"), row.get("event_date"))
            rows.append(row)
    return sorted(rows, key=lambda row: (row["_ts"], row["ticker"]))


def _pnl(row: dict) -> tuple[float, bool, float]:
    cost, fee = float(row["cost"]), float(row.get("fee") or 0.0)
    won = (str(row.get("side", "")).lower() == "yes") == (row["_outcome"] == "yes")
    pnl = ((1.0 - cost - fee) if won else -(cost + fee))
    # The live order target is a $1 market stake.  Fractional contracts are
    # supported by the order path, so one-stake P&L is one-contract P&L / cost.
    return pnl, won, pnl / cost


def simulate(rows: list[dict], gap_cents: float, profit_cents: float,
             side_price_cents: float, max_ensemble_distance_f: float | None) -> dict:
    """Apply one-entry-per-location/event in chronological sweep order."""
    claimed_events: set[tuple] = set()
    selected: list[dict] = []
    index = 0
    while index < len(rows):
        end = index + 1
        while end < len(rows) and rows[end]["_ts"] == rows[index]["_ts"]:
            end += 1
        eligible = []
        for row in rows[index:end]:
            if row["_event"] in claimed_events:
                continue
            if float(row.get("robust_gap_cents", -1)) < gap_cents:
                continue
            if float(row.get("max_profit_cents", -1)) < profit_cents:
                continue
            if float(row.get("quote_cents", 101)) < side_price_cents:
                continue
            if (max_ensemble_distance_f is not None
                    and float(row.get("ensemble_distance_f", 999)) > max_ensemble_distance_f):
                continue
            eligible.append(row)
        # The live loop ranks qualified candidates by maximum profit before its
        # one-location cap, so same-sweep alternatives use the same ordering.
        for row in sorted(eligible,
                          key=lambda item: (-float(item.get("max_profit_cents", -1)),
                                            item["ticker"])):
            if row["_event"] in claimed_events:
                continue
            pnl, won, stake_pnl = _pnl(row)
            selected.append({
                "ticker": row["ticker"], "event_date": row.get("event_date"),
                "icao": row.get("icao"), "side": row.get("side"),
                "outcome": row["_outcome"], "won": won, "pnl_one_contract": pnl,
                "pnl_one_dollar_stake": stake_pnl,
                "robust_gap_cents": row.get("robust_gap_cents"),
                "max_profit_cents": row.get("max_profit_cents"),
                "quote_cents": row.get("quote_cents"),
                "ensemble_distance_f": row.get("ensemble_distance_f"),
            })
            claimed_events.add(row["_event"])
        index = end
    return {
        "trades": len(selected),
        "wins": sum(row["won"] for row in selected),
        "losses": sum(not row["won"] for row in selected),
        "pnl_one_contract": sum(row["pnl_one_contract"] for row in selected),
        "pnl_one_dollar_stake": sum(row["pnl_one_dollar_stake"] for row in selected),
        "selected": selected,
    }


def sweep(rows: list[dict]) -> list[dict]:
    results = []
    for gap, profit, price, max_distance in itertools.product(
            GAP_CENTS, PROFIT_CENTS, SIDE_PRICE_CENTS, MAX_ENSEMBLE_DISTANCE_F):
        stats = simulate(rows, gap, profit, price, max_distance)
        results.append({
            "min_robust_gap_cents": gap,
            "min_profit_cents": profit,
            "min_side_price_cents": price,
            "max_ensemble_distance_f": max_distance,
            **{key: value for key, value in stats.items() if key != "selected"},
        })
    return results


def _write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", default="data/auto_trade_candidates.jsonl")
    parser.add_argument("--decisions", default="data/auto_trade_decisions.jsonl")
    parser.add_argument("--results", default="data/market_results_cache.json")
    parser.add_argument("--output-dir", default="results/replays")
    args = parser.parse_args(argv)
    outcomes = json.loads(Path(args.results).read_text())
    candidates = _load_candidates(Path(args.candidates), outcomes)
    claims = _load_claims(Path(args.decisions), outcomes)
    candidate_sweep = sweep(candidates)
    claim_sweep = sweep(claims)
    out = Path(args.output_dir)
    _write_csv(out / "threshold_rule_sweep_candidates.csv", candidate_sweep)
    _write_csv(out / "threshold_rule_sweep_claims.csv", claim_sweep)

    def best(rows):
        return max(rows, key=lambda row: row["pnl_one_contract"])

    for label, source, rows in (("candidate snapshots", candidates, candidate_sweep),
                                ("executed claims", claims, claim_sweep)):
        top = best(rows)
        print(f"{label}: {len(source)} input rows; best {top}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
