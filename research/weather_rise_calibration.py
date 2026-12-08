"""Replay a fixed weather/market blend or score a single ungraded paper day."""
import argparse
import csv
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from hourly_market_calibration import (
    DATA, MIN_EDGE_CENTS, TEST_END, TEST_START, TRAIN_END, TRAIN_START, all_in, book,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from asos_temp import lst_date

MIN_TRAINING_HOURS = 18
WEATHER_WEIGHT = 0.30


def read_weather(path):
    by_station_day = defaultdict(dict)
    with path.open() as source:
        for row in csv.DictReader(source):
            try:
                temp = float(row["tmpf"])
            except ValueError:
                continue
            if not math.isfinite(temp):
                continue
            when = datetime.fromisoformat(row["valid"]).replace(tzinfo=timezone.utc)
            station = row["station"]
            key = station, lst_date(station, when)
            if when in by_station_day[key] and not math.isclose(by_station_day[key][when], temp):
                raise ValueError(f"Conflicting METAR temperatures for {station} at {when}")
            by_station_day[key][when] = temp
    return by_station_day


def as_of_max(day, observations):
    # A reading at 16:00 is two hours old at the 18:00 decision.
    cutoff = datetime.combine(date.fromisoformat(day), time(17), timezone.utc)
    available = {when: temp for when, temp in observations.items() if when <= cutoff}
    if available and max(available) >= cutoff - timedelta(hours=1):
        return max(available.values())


def training_daily_rises(weather, train_end=TRAIN_END, train_start=TRAIN_START):
    rises = defaultdict(dict)
    for (station, day), observations in weather.items():
        if not train_start <= day <= train_end:
            continue
        hours = {when.replace(minute=0, second=0, microsecond=0) for when in observations}
        if len(hours) < MIN_TRAINING_HOURS:
            continue
        running = as_of_max(day, observations)
        if running is not None:
            rises[station][day] = max(observations.values()) - running
    return rises


def fit(weather, train_end=TRAIN_END):
    return {station: list(rises.values())
            for station, rises in training_daily_rises(weather, train_end).items()}


def bin_bounds(ladder):
    """Decode the whole-degree bins from centered B tickers and outer T tickers."""
    strikes = {
        row["ticker"]: row["ticker"].removeprefix(row["event_ticker"] + "-")
        for row in ladder
    }
    centers = [float(strike[1:]) for strike in strikes.values() if strike.startswith("B")]
    if not centers:
        return {}
    bounds = {}
    for ticker, strike in strikes.items():
        value = float(strike[1:])
        if strike.startswith("B") and value % 1 == .5:
            bounds[ticker] = (math.floor(value), math.ceil(value))
        elif strike.startswith("T") and value.is_integer():
            if value < min(centers):
                bounds[ticker] = (-math.inf, value - 1)
            elif value > max(centers):
                bounds[ticker] = (value + 1, math.inf)
    ordered = sorted(bounds.values())
    if (len(ordered) != len(ladder) or ordered[0][0] != -math.inf
            or ordered[-1][1] != math.inf
            or any(left[1] + 1 != right[0] for left, right in zip(ordered, ordered[1:]))):
        return {}
    return bounds


def signal(row, probability, quote):
    bid, ask = quote
    edge, side, limit = max(
        (100 * probability - all_in(ask), "yes", ask),
        (100 * (1 - probability) - all_in(1 - bid), "no", 1 - bid),
    )
    if edge >= MIN_EDGE_CENTS:
        return dict(ticker=row["ticker"], side=side, ask_limit=round(limit, 6),
                    model_yes=probability, edge_cents=edge)


def execution_summary(entries, net_field, ask_field):
    scored = [entry for entry in entries if entry.get(net_field) is not None]
    return dict(
        scored=len(scored), wins=sum(entry["won"] for entry in scored),
        net_cents=sum(entry[net_field] for entry in scored),
        spend_cents=sum(all_in(entry[ask_field]) for entry in scored),
    )


def evaluate(rows, weather, model, paper_day=None):
    events = defaultdict(list)
    for row in rows:
        day = row["event_date"]
        if (paper_day is not None and day == paper_day) or (paper_day is None and TEST_START <= day <= TEST_END):
            events[row["event_ticker"]].append(row)

    entries = []
    counts = Counter()
    brier = Counter()
    for event, ladder in sorted(events.items()):
        station, day = ladder[0]["station"], ladder[0]["event_date"]
        running = as_of_max(day, weather.get((station, day), {}))
        rises = model.get(station)
        if running is None or not rises:
            continue
        counts["events_with_weather"] += 1
        projected = [math.floor(running + rise + .5) for rise in rises]
        bounds = bin_bounds(ladder)
        options = []
        n_available = 0
        for row in ladder:
            quote = book(row, 18)
            if quote is None or row["ticker"] not in bounds:
                continue
            n_available += 1
            lower, upper = bounds[row["ticker"]]
            weather_yes = sum(lower <= high <= upper for high in projected) / len(projected)
            midpoint = sum(quote) / 2
            probability = WEATHER_WEIGHT * weather_yes + (1 - WEATHER_WEIGHT) * midpoint
            if paper_day is None and row.get("result") in ("yes", "no"):
                y = row["result"] == "yes"
                counts["scored_forecasts"] += 1
                brier["market"] += (y - midpoint) ** 2
                brier["weather"] += (y - weather_yes) ** 2
                brier["blend"] += (y - probability) ** 2
            choice = signal(row, probability, quote)
            if choice:
                options.append((dict(choice, weather_yes=weather_yes, market_yes=midpoint), row))
        counts["eligible_events"] += n_available > 0
        if not options:
            continue
        choice, row = min(options, key=lambda pair: (-pair[0]["edge_cents"], pair[0]["ticker"]))
        rec = dict(choice, event=event, day=day, station=station, running_max_f=running,
                   training_days=len(rises), confirmed=False, confirmation="unavailable",
                   ask_18=choice["ask_limit"], ask_19=None, net_cents=None)
        entries.append(rec)
        if paper_day is None and row.get("result") in ("yes", "no"):
            rec["won"] = choice["side"] == row["result"]
            rec["net_cents_at_18_ask"] = round(100 * rec["won"] - all_in(rec["ask_18"]), 6)
        quote = book(row, 19)
        if quote is None:
            continue
        ask = quote[1] if choice["side"] == "yes" else 1 - quote[0]
        rec["ask_19"] = round(ask, 6)
        if rec["ask_19"] > rec["ask_18"]:
            rec["confirmation"] = "price_worse"
            continue
        rec["confirmed"] = True
        rec["confirmation"] = "no_worse"
        if "won" in rec:
            rec["net_cents"] = rec["net_cents_at_18_ask"]
            rec["net_cents_at_19_ask"] = round(100 * rec["won"] - all_in(rec["ask_19"]), 6)

    scored = [entry for entry in entries if entry["net_cents"] is not None]
    daily = Counter()
    for entry in scored:
        daily[entry["day"]] += entry["net_cents"]
    n_scores = counts["scored_forecasts"]
    stats = dict(all_events=len(events), events_with_weather=counts["events_with_weather"],
                 eligible_events=counts["eligible_events"], signals=len(entries),
                 confirmed=sum(entry["confirmed"] for entry in entries), scored=len(scored),
                 wins=sum(entry["won"] for entry in scored), net_cents=sum(daily.values()),
                 spend_cents=sum(all_in(entry["ask_limit"]) for entry in scored),
                 daily_net_cents=dict(sorted(daily.items())), scored_forecasts=n_scores,
                 brier={key: brier[key] / n_scores if n_scores else None
                        for key in ("market", "weather", "blend")})
    if paper_day is None:
        stats["execution_sensitivity"] = {
            "all_signals_at_18_ask": execution_summary(entries, "net_cents_at_18_ask", "ask_18"),
            "confirmed_at_19_ask": execution_summary(entries, "net_cents_at_19_ask", "ask_19"),
        }
    return stats, entries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=Path, default=DATA / "strategy_hourly_validation.csv")
    parser.add_argument("--weather", type=Path, default=DATA / "strategy_routine_metar.csv")
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--paper-day", type=date.fromisoformat)
    args = parser.parse_args()
    if args.paper_day and args.paper_day.isoformat() < TEST_START:
        parser.error("--paper-day must follow the fixed training period")
    with args.sample.open() as source:
        rows = list(csv.DictReader(source))
    if len({row["ticker"] for row in rows}) != len(rows):
        raise ValueError("Duplicate market tickers in sample")
    weather = read_weather(args.weather)
    model = fit(weather)
    paper_day = args.paper_day.isoformat() if args.paper_day else None
    stats, entries = evaluate(rows, weather, model, paper_day)
    result = {"training_days": {station: len(rises) for station, rises in sorted(model.items())},
              "paper_day": paper_day, "test": stats}
    if paper_day:
        result["signals"] = entries
    print(json.dumps(result, indent=2))
    if args.ledger:
        args.ledger.write_text("".join(json.dumps(entry) + "\n" for entry in entries))


if __name__ == "__main__":
    main()
