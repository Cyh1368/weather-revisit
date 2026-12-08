#!/usr/bin/env python3
"""Reconstruct logged auto-entry costs and hypothetical settlement P&L.

Fee attribution uses matching cumulative portfolio snapshots where available.
Exit proceeds are valued at recorded order limits. This is an audit of the
local logs, with neither exchange fill prices nor realized account P&L inferred.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path

from candidate_forward_evaluation import load_outcomes

DATA = Path(__file__).resolve().parents[1] / "data"
ZERO = Decimal(0)
TAKER_RATE = Decimal("0.07")


def records(path: Path):
    with path.open() as stream:
        for line in stream:
            yield json.loads(line, parse_float=Decimal)


def stamp(row):
    return datetime.fromisoformat(row["ts_utc"])


def taker_fee(quantity, price):
    return quantity * TAKER_RATE * price * (1 - price)


def entries(path: Path):
    by_ticker = {}
    for row in records(path):
        if row.get("event") != "auto_trade_result":
            continue
        result = row["result"]
        if result.get("ok") is not True or result.get("armed") is not True:
            continue
        fills = [(Decimal(fill["filled"]), Decimal(fill["cost_c"]) / 100)
                 for fill in result.get("fills", []) if Decimal(fill.get("filled", 0)) > 0]
        if not fills:
            continue
        quantity = sum(qty for qty, _ in fills)
        ticker = row["ticker"]
        if quantity != Decimal(result["contracts"]) or ticker in by_ticker:
            raise ValueError(f"Cannot reconcile logged fill quantities for {ticker}")
        side = row["side"].lower()
        if side not in ("yes", "no"):
            raise ValueError(f"Unrecognized entry side for {ticker}: {side}")
        by_ticker[ticker] = {
            "ticker": ticker,
            "entered_at": stamp(row),
            "side": side,
            "quantity": quantity,
            "logged_spend": Decimal(result["spent_dollars"]),
            "entry_cost_at_logged_prices": sum(qty * price for qty, price in fills),
            "fee_at_logged_prices": sum(taker_fee(qty, price) for qty, price in fills),
        }
    return by_ticker


def portfolio_positions(directory: Path, tickers):
    snapshots = defaultdict(list)
    for path in sorted(directory.glob("portfolio_*.jsonl")):
        for row in records(path):
            for position in row["positions"]:
                if position["ticker"] in tickers:
                    snapshots[position["ticker"]].append((stamp(row), position))
    return snapshots


def match_fee(entry, snapshots):
    candidates = []
    for when, position in snapshots:
        if when < entry["entered_at"] or position["realized_pnl"] or position.get("fees") is None:
            continue
        quantity = Decimal(position["fp"]) * (1 if entry["side"] == "yes" else -1)
        spend = Decimal(position["traded"])
        if quantity == entry["quantity"] and spend == entry["entry_cost_at_logged_prices"]:
            return Decimal(position["fees"]), "portfolio_exact"
        if quantity > entry["quantity"] and spend > entry["entry_cost_at_logged_prices"]:
            candidates.append((when, spend, Decimal(position["fees"])))
    if candidates:
        _, spend, fee = min(candidates)
        return fee * entry["entry_cost_at_logged_prices"] / spend, "portfolio_cost_prorated"
    return entry["fee_at_logged_prices"], "taker_formula_estimate"


def logged_exit_limits(path: Path, by_ticker):
    exits = defaultdict(list)
    for row in records(path):
        ticker = row.get("ticker")
        if (ticker not in by_ticker or row.get("event") != "liquidate_order"
                or row.get("armed") is not True or stamp(row) < by_ticker[ticker]["entered_at"]):
            continue
        quantity = Decimal(row.get("fill_count", 0))
        if quantity <= 0:
            continue
        yes_price = Decimal(row["price_c"]) / 100
        sale_price = yes_price if by_ticker[ticker]["side"] == "yes" else 1 - yes_price
        exits[ticker].append((quantity, sale_price))
    return exits


def audit(data: Path) -> tuple[dict, list[dict]]:
    filled = entries(data / "auto_trade_decisions.jsonl")
    outcomes = load_outcomes(data)
    positions = portfolio_positions(data / "portfolio_history", filled)
    exits = logged_exit_limits(data / "auto_exit_log.jsonl", filled)
    details = []
    for ticker, entry in filled.items():
        fee, fee_source = match_fee(entry, sorted(positions[ticker], key=lambda item: item[0]))
        outcome = outcomes.get(ticker)
        won = outcome == entry["side"] if outcome in ("yes", "no") else None
        payout = entry["quantity"] * won if won is not None else None
        exit_qty = sum((qty for qty, _ in exits[ticker]), ZERO)
        if exit_qty > entry["quantity"]:
            raise ValueError(f"Recorded exits exceed the audited entry for {ticker}")
        details.append({
            **entry, "settlement": outcome, "won": won, "hold_payout": payout, "entry_fee": fee,
            "entry_fee_source": fee_source, "logged_exit_quantity": exit_qty,
            "exit_proceeds_at_limit": sum((qty * price for qty, price in exits[ticker]), ZERO),
            "estimated_exit_fee": sum((taker_fee(qty, price) for qty, price in exits[ticker]), ZERO),
        })

    settled = [row for row in details if row["won"] is not None]
    totals = {
        name: sum((row[name] for row in settled), ZERO)
        for name in ("logged_spend", "entry_cost_at_logged_prices", "hold_payout", "entry_fee",
                     "exit_proceeds_at_limit", "estimated_exit_fee")
    }
    hold_net = totals["hold_payout"] - totals["entry_cost_at_logged_prices"] - totals["entry_fee"]
    hold_payout_replaced = sum((row["logged_exit_quantity"] for row in settled if row["won"]), ZERO)
    cohorts = {
        "filled_entries": len(filled), "settled_entries": len(settled),
        "wins_if_held": sum(row["won"] for row in settled),
        "fee_sources": dict(Counter(row["entry_fee_source"] for row in settled)),
        "filled_entries_with_logged_exit": sum(row["logged_exit_quantity"] > 0 for row in details),
        "hold_net": hold_net,
        "hold_payout_replaced_by_logged_exits": hold_payout_replaced,
        "net_with_exits_at_logged_limits": (hold_net - hold_payout_replaced
                                           + totals["exit_proceeds_at_limit"]
                                           - totals["estimated_exit_fee"]),
        **totals,
    }
    return cohorts, details


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DATA)
    parser.add_argument("--details", action="store_true", help="Include per-entry audit records")
    args = parser.parse_args()
    summary, details = audit(args.data_dir)
    report = {"settled_cohort": summary}
    if args.details:
        report["entries"] = details
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    main()
