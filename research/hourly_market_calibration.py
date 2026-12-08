"""Fit a price calibration on earlier daily highs and replay a frozen paper rule."""
import argparse
import csv
import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data"
TRAIN_START = "2026-09-01"
TRAIN_END = "2026-10-30"  # Allow time for settlement before the first validation day.
TEST_START = "2026-11-01"
TEST_END = "2026-12-06"
MODEL_FREEZE = datetime(2026, 11, 1, 18, tzinfo=timezone.utc)
PRIOR_MARKETS = 100
MIN_CELL_MARKETS = 100
MIN_EDGE_CENTS = 3
ALLOWANCE_CENTS = 1


def book(row, hour):
    """Require a two-sided close, hourly activity and a spread of at most 10c."""
    if row.get(f"missing_{hour}") != "0" or row.get(f"forward_fill_suspected_{hour}") != "0":
        return None
    try:
        bid = float(row[f"yes_bid_{hour}"])
        ask = float(row[f"yes_ask_{hour}"])
        volume = float(row[f"volume_{hour}"])
    except (TypeError, ValueError, KeyError):
        return None
    if 0 < bid <= ask < 1 and ask - bid <= .1000001 and math.isfinite(volume) and volume > 0:
        return bid, ask
    return None


def cell(ticker, price):
    # Integer price in tenths of a dollar and contractual bin type.
    kind = ticker.rsplit("-", 1)[-1][0]
    return kind, math.floor(round(price * 10, 8))


def fit(rows):
    counts = Counter()
    residual = Counter()
    for r in rows:
        if not TRAIN_START <= r["event_date"] <= TRAIN_END or r["result"] not in ("yes", "no"):
            continue
        if not r.get("settlement_ts") or datetime.fromisoformat(r["settlement_ts"].replace("Z", "+00:00")) >= MODEL_FREEZE:
            continue
        quote = book(r, 18)
        if quote is None:
            continue
        price = sum(quote) / 2
        key = cell(r["ticker"], price)
        counts[key] += 1
        residual[key] += (r["result"] == "yes") - price
    return {key: (n, residual[key] / (n + PRIOR_MARKETS)) for key, n in counts.items()}


def all_in(ask):
    cents = round(100 * ask, 6)
    return cents + math.ceil(7 * ask * (1 - ask)) + ALLOWANCE_CENTS


def signal(row, model):
    quote = book(row, 18)
    if quote is None:
        return None
    bid, ask = quote
    mid = (bid + ask) / 2
    n, correction = model.get(cell(row["ticker"], mid), (0, 0))
    if n < MIN_CELL_MARKETS:
        return None
    probability = min(1, max(0, mid + correction))
    options = [(100 * probability - all_in(ask), "yes", ask),
               (100 * (1 - probability) - all_in(1 - bid), "no", 1 - bid)]
    edge, side, limit = max(options)
    if edge >= MIN_EDGE_CENTS:
        return dict(ticker=row["ticker"], side=side, ask_limit=round(limit, 6),
                    model_yes=probability, edge_cents=edge)


def evaluate(rows, model, start=TEST_START, end=TEST_END):
    events = defaultdict(list)
    for row in rows:
        if start <= row["event_date"] <= end:
            events[row["event_ticker"]].append(row)
    entries, available = [], 0
    brier_market, brier_model, n_scores = 0, 0, 0
    for event, ladder in sorted(events.items()):
        choices = []
        has_quote = False
        for row in ladder:
            quote = book(row, 18)
            if quote is None:
                continue
            has_quote = True
            mid = sum(quote) / 2
            n, correction = model.get(cell(row["ticker"], mid), (0, 0))
            if n >= MIN_CELL_MARKETS and row.get("result") in ("yes", "no"):
                prob = max(0, min(1, mid + correction))
                y = float(row["result"] == "yes")
                n_scores += 1
                brier_market += (y - mid) ** 2
                brier_model += (y - prob) ** 2
            s = signal(row, model)
            if s is not None:
                choices.append((s, row))
        available += has_quote
        if not choices:
            continue
        choice, row = min(choices, key=lambda pair: (-pair[0]["edge_cents"], pair[0]["ticker"]))
        rec = dict(choice, event=event, day=row["event_date"], confirmed=False, net_cents=None,
                   ask_19=None, immediate_net_cents=None, repriced_net_cents=None)
        known = row.get("result") in ("yes", "no")
        if known:
            rec["won"] = choice["side"] == row["result"]
            rec["immediate_net_cents"] = round(100 * rec["won"] - all_in(choice["ask_limit"]), 6)
        entries.append(rec)
        quote = book(row, 19)
        if quote is None:
            continue
        ask = quote[1] if choice["side"] == "yes" else 1 - quote[0]
        rec["ask_19"] = round(ask, 6)
        if rec["ask_19"] > choice["ask_limit"]:
            continue
        # At the original limit including costs. No benefit from price improvement.
        rec["confirmed"] = True
        if known:
            rec["net_cents"] = rec["immediate_net_cents"]
            rec["repriced_net_cents"] = round(100 * rec["won"] - all_in(ask), 6)
    scored = [r for r in entries if r["net_cents"] is not None]
    daily = Counter()
    for r in scored:
        daily[r["day"]] += r["net_cents"]
    return dict(eligible_events=available, all_events=len(events), signals=len(entries),
                confirmed=sum(r["confirmed"] for r in entries), scored=len(scored),
                wins=sum(r["won"] for r in scored), net_cents=sum(daily.values()),
                immediate_scored=sum(r["immediate_net_cents"] is not None for r in entries),
                immediate_net_cents=sum(r["immediate_net_cents"] or 0 for r in entries),
                repriced_net_cents=sum(r["repriced_net_cents"] for r in scored),
                spend_cents=sum(all_in(r["ask_limit"]) for r in scored),
                daily_net_cents=dict(sorted(daily.items())), scored_forecasts=n_scores,
                market_brier=brier_market/n_scores if n_scores else None,
                calibrated_brier=brier_model/n_scores if n_scores else None), entries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=Path, default=DATA / "strategy_hourly_validation.csv")
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--paper-sample", type=Path, help="Score a later public quote CSV using the frozen model")
    args = parser.parse_args()
    with args.sample.open() as f:
        rows = list(csv.DictReader(f))
    if len({r["ticker"] for r in rows}) != len(rows):
        raise ValueError("Duplicate market tickers in sample")
    model = fit(rows)
    if args.paper_sample:
        with args.paper_sample.open() as handle:
            later = list(csv.DictReader(handle))
        if not later or min(r["event_date"] for r in later) <= TEST_END:
            parser.error("Paper inputs must contain dates after the validation period")
        if len({r["ticker"] for r in later}) != len(later):
            parser.error("Duplicate paper-market tickers")
        stats, entries = evaluate(later, model, min(r["event_date"] for r in later),
                                  max(r["event_date"] for r in later))
        print(json.dumps({"summary": stats, "paper_signals": entries}, indent=2))
        return
    stats, entries = evaluate(rows, model)
    print(json.dumps({"fit_markets": sum(n for n, _ in model.values()),
                      "fit_cells": {f"{k[0]}{k[1]}": v for k, v in sorted(model.items())},
                      "test": stats}, indent=2))
    if args.ledger:
        args.ledger.write_text("".join(json.dumps(r) + "\n" for r in entries))


if __name__ == "__main__":
    main()
