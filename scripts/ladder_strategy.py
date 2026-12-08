#!/usr/bin/env python3
"""Replay one-unit daily-high baskets from archived or newly appended quote polls.

A complete integer ladder pays 100 cents for all YES or 100 * (n - 1)
for all NO under ordinary settlement, provided every leg fills. An ask
in the next poll is a price check. The archive has no order-book sizes.
This script uses local files and models hypothetical entries.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import json
from pathlib import Path
import re

RESERVE_CENTS = 1
MAX_CONFIRM_SECONDS = 120
TAKER_RATE = Decimal("0.07")
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN",
          "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
LOWER_TAIL = re.compile(r"(-?\d+)° or below")
UPPER_TAIL = re.compile(r"(-?\d+)° or above")
INTERVAL = re.compile(r"(-?\d+)° to (-?\d+)°")


@dataclass(frozen=True)
class Leg:
    ticker: str
    lower: int | None
    upper: int | None
    yes_ask: Decimal | None
    no_ask: Decimal | None


@dataclass(frozen=True)
class Basket:
    side: str
    limits: dict[str, Decimal]
    payout_cents: int
    margin_cents: Decimal


def ask_cents(value) -> Decimal | None:
    if isinstance(value, bool):
        return None
    try:
        cents = Decimal(str(value))
    except InvalidOperation:
        return None
    return cents if cents.is_finite() and 0 < cents < 100 else None


def executable_ask(row: dict, side: str, size_field: str) -> Decimal | None:
    if size_field in row:
        try:
            size = Decimal(str(row[size_field]))
        except InvalidOperation:
            return None
        if not size.is_finite() or size < 1:
            return None
    return ask_cents(row.get(side + "_ask_c"))


def event_identity(row: dict, event: str) -> tuple[str, str] | None:
    series = row.get("series")
    if not isinstance(series, str) or not re.fullmatch(r"KXHIGH[A-Z]+", series):
        return None
    try:
        day = date.fromisoformat(row.get("event_date"))
    except (TypeError, ValueError):
        return None
    expected = f"{series}-{day.year % 100:02d}{MONTHS[day.month - 1]}{day.day:02d}"
    climate = row.get("climate_id")
    source = row.get("settlement_source")
    if (event != expected or row.get("is_low") != 0 or
            source != "The Weather Company" or not isinstance(climate, str) or not climate):
        return None
    return source, climate


def decode_leg(row: dict, event: str) -> Leg | None:
    subtitle = row.get("subtitle")
    if not isinstance(subtitle, str):
        return None
    floor, cap = row.get("floor_strike"), row.get("cap_strike")
    if any(value not in (None, "") and type(value) is not int for value in (floor, cap)):
        return None
    lower_tail = LOWER_TAIL.fullmatch(subtitle)
    upper_tail = UPPER_TAIL.fullmatch(subtitle)
    interval = INTERVAL.fullmatch(subtitle)
    if lower_tail:
        lower, upper = None, int(lower_tail[1])
        if floor not in (None, "") or cap != upper + 1:
            return None
        suffix = f"T{upper + 1}"
    elif upper_tail:
        lower, upper = int(upper_tail[1]), None
        if floor != lower - 1 or cap not in (None, ""):
            return None
        suffix = f"T{lower - 1}"
    elif interval:
        lower, upper = map(int, interval.groups())
        if lower > upper or floor != lower or cap != upper:
            return None
        midpoint = (Decimal(lower) + Decimal(upper)) / 2
        suffix = f"B{midpoint}"
    else:
        return None
    ticker = f"{event}-{suffix}"
    if row.get("ticker") != ticker:
        return None
    return Leg(ticker, lower, upper, executable_ask(row, "yes", "yes_ask_size"),
               executable_ask(row, "no", "yes_bid_size"))


def complete_ladder(rows: list[dict], event: str, captured_at: str) -> tuple[Leg, ...]:
    if len(rows) < 2:
        return ()
    identity = event_identity(rows[0], event)
    if identity is None:
        return ()
    legs = []
    for row in rows:
        if (row.get("status") != "active" or row.get("result") not in ("", None)
                or row.get("ts_utc") != captured_at or event_identity(row, event) != identity):
            return ()
        leg = decode_leg(row, event)
        if leg is None:
            return ()
        legs.append(leg)
    if (len({leg.ticker for leg in legs}) != len(legs)
            or sum(leg.lower is None for leg in legs) != 1
            or sum(leg.upper is None for leg in legs) != 1):
        return ()
    legs.sort(key=lambda leg: (leg.lower is not None, leg.lower))
    for left, right in zip(legs, legs[1:]):
        if left.upper is None or right.lower != left.upper + 1:
            return ()
    return tuple(legs)


def ladder_bounds(legs: tuple[Leg, ...]) -> tuple:
    return tuple((leg.ticker, leg.lower, leg.upper) for leg in legs)


def fee_cents(price: Decimal) -> Decimal:
    # Budget the general taker fee rounded up to a whole cent for each order.
    return (TAKER_RATE * price * (1 - price / 100)).to_integral_value(rounding=ROUND_CEILING)


def basket(legs: tuple[Leg, ...], side: str) -> Basket | None:
    limits = {}
    for leg in legs:
        ask = leg.yes_ask if side == "YES" else leg.no_ask
        if ask is None:
            return None
        limits[leg.ticker] = ask
    payout = 100 if side == "YES" else 100 * (len(legs) - 1)
    cost = sum(ask + fee_cents(ask) + RESERVE_CENTS for ask in limits.values())
    return Basket(side, limits, payout, payout - cost)


def parse_timestamp(value: str) -> datetime:
    timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if timestamp.utcoffset() is None:
        raise ValueError("Quote timestamps must include a UTC offset")
    return timestamp


def replay(paths: list[Path], since: datetime | None = None) -> dict:
    pending = {}
    entered = set()
    entries = []
    previous = None
    stats = dict(snapshots=0, complete_ladder_snapshots=0, signals=0,
                 signaled_events=0, rejected_confirmations=0, confirmed_baskets=0,
                 pending_signals=0)
    signaled_events = set()
    best_margin = {"YES": None, "NO": None}
    for path in paths:
        with path.open() as handle:
            for number, line in enumerate(handle, 1):
                try:
                    snapshot = json.loads(line)
                    captured_at = snapshot["captured_at_utc"]
                    timestamp = parse_timestamp(captured_at)
                    quotes = snapshot["quotes"]
                except (AttributeError, KeyError, TypeError, ValueError) as exc:
                    raise ValueError(f"Invalid quote snapshot at {path}:{number}") from exc
                if since is not None and timestamp < since:
                    continue
                if previous is not None and timestamp < previous:
                    raise ValueError(f"Out-of-order quote snapshot at {path}:{number}")
                if timestamp == previous:
                    continue
                stats["snapshots"] += 1
                groups = defaultdict(list)
                for row in quotes:
                    event = row.get("event_ticker")
                    if isinstance(event, str) and event.startswith("KXHIGH"):
                        groups[event].append(row)
                ladders = {event: legs for event, rows in groups.items()
                           if (legs := complete_ladder(rows, event, captured_at))}
                stats["complete_ladder_snapshots"] += len(ladders)
                for event, (signal, previous_bounds, previous_identity) in pending.items():
                    elapsed = (timestamp - previous).total_seconds()
                    current = basket(ladders[event], signal.side) if event in ladders else None
                    if (elapsed > MAX_CONFIRM_SECONDS or current is None or current.margin_cents <= 0
                            or previous_bounds != ladder_bounds(ladders[event])
                            or previous_identity != event_identity(groups[event][0], event)
                            or any(current.limits[ticker] > limit
                                   for ticker, limit in signal.limits.items())):
                        stats["rejected_confirmations"] += 1
                        continue
                    entered.add(event)
                    entries.append({
                        "event_ticker": event,
                        "side": signal.side,
                        "signal_at_utc": previous.isoformat(),
                        "confirmed_at_utc": timestamp.isoformat(),
                        "payout_cents": signal.payout_cents,
                        "signal_margin_cents": float(signal.margin_cents),
                        "confirmed_margin_cents": float(current.margin_cents),
                        "signal_limits_cents": {k: float(v) for k, v in signal.limits.items()},
                        "confirmed_asks_cents": {k: float(v) for k, v in current.limits.items()},
                    })
                pending = {}
                for event, legs in ladders.items():
                    options = []
                    for side in ("YES", "NO"):
                        candidate = basket(legs, side)
                        if candidate is None:
                            continue
                        best = best_margin[side]
                        if best is None or candidate.margin_cents > best:
                            best_margin[side] = candidate.margin_cents
                        if candidate.margin_cents > 0:
                            options.append(candidate)
                    if options and event not in entered:
                        signal = max(options, key=lambda item: item.margin_cents)
                        pending[event] = (signal, ladder_bounds(legs), event_identity(groups[event][0], event))
                        signaled_events.add(event)
                        stats["signals"] += 1
                previous = timestamp
    stats["signaled_events"] = len(signaled_events)
    stats["confirmed_baskets"] = len(entries)
    stats["pending_signals"] = len(pending)
    stats["best_margin_cents"] = {side: float(value) if value is not None else None
                                 for side, value in best_margin.items()}
    return {"summary": stats, "entries": entries,
            "pending": [{"event_ticker": event, "side": signal.side,
                         "signal_at_utc": previous.isoformat(),
                         "signal_margin_cents": float(signal.margin_cents),
                         "signal_limits_cents": {k: float(v) for k, v in signal.limits.items()}}
                        for event, (signal, _, _) in pending.items()]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path,
                        help="Quote JSONL files in time order (default: all repository quote archives)")
    parser.add_argument("--since", type=parse_timestamp,
                        help="Start a prospective cohort at this ISO timestamp (inclusive)")
    args = parser.parse_args(argv)
    default_dir = Path(__file__).resolve().parents[1] / "data/kalshi_quotes_history"
    paths = args.files or sorted(default_dir.glob("quotes_*.jsonl"))
    if not paths:
        parser.error("No quote archive files found")
    try:
        print(json.dumps(replay(paths, args.since), indent=2))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
