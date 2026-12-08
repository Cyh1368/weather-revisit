"""Evaluate a frozen supervised update to 19:00 UTC daily-high market odds."""
import argparse
import csv
import json
import math
import random
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import quantiles

from hourly_market_calibration import DATA, TEST_END, TRAIN_START, all_in, book
from weather_rise_calibration import as_of_max, bin_bounds, read_weather, signal, training_daily_rises

TRAIN_END = "2026-09-29"
MODEL_FREEZE = datetime(2026, 10, 1, 19, tzinfo=timezone.utc)
L2 = 20
BOOTSTRAP_BLOCK = 5
BOOTSTRAP_DRAWS = 10_000
MODEL_VERSION = 1
FEATURE_NAMES = ("intercept", "market_logit_19", "logit_change", "weather_minus_market")


@dataclass(frozen=True)
class Observation:
    row: dict
    book_19: tuple
    midpoint_19: float
    features: tuple

    @property
    def offset(self):
        return self.features[1]


def logit(p):
    return math.log(p) - math.log1p(-p)


def sigmoid(value):
    if value >= 0:
        return 1 / (1 + math.exp(-value))
    odds = math.exp(value)
    return odds / (1 + odds)


def settled_result(row):
    result = row.get("result")
    if row.get("status") in ("settled", "finalized") and result in ("yes", "no"):
        return result


def eligible_events(rows, weather, rises):
    events = defaultdict(list)
    for row in rows:
        events[row["event_ticker"]].append(row)
    result = {}
    for event, ladder in sorted(events.items()):
        first = ladder[0]
        station, day = first["station"], first["event_date"]
        observations = []
        result[event] = (day, observations)
        running = as_of_max(day, weather.get((station, day), {}))
        # A September sample's own eventual high is unavailable at its quote time.
        station_rises = [rise for rise_day, rise in rises.get(station, {}).items() if rise_day != day]
        if running is None or not station_rises:
            continue
        projected = [math.floor(running + rise + .5) for rise in station_rises]
        bounds = bin_bounds(ladder)
        for row in ladder:
            quote_18, quote_19 = book(row, 18), book(row, 19)
            if quote_18 is None or quote_19 is None or row["ticker"] not in bounds:
                continue
            mid_18, mid_19 = sum(quote_18) / 2, sum(quote_19) / 2
            low, high = bounds[row["ticker"]]
            p_weather = sum(low <= value <= high for value in projected) / len(projected)
            logit_19 = logit(mid_19)
            features = (1, logit_19, logit_19 - logit(mid_18), p_weather - mid_19)
            observations.append(Observation(row, quote_19, mid_19, features))
    return result


def training_observations(events, train_start=TRAIN_START, train_end=TRAIN_END, settlement_cutoff=MODEL_FREEZE):
    return [
        obs for day, observations in events.values() if train_start <= day <= train_end
        for obs in observations
        if settled_result(obs.row)
        and obs.row.get("settlement_ts")
        and datetime.fromisoformat(obs.row["settlement_ts"]) < settlement_cutoff
    ]


def solve(matrix, values):
    """Solve the four-dimensional positive definite ridge Hessian."""
    augmented = [list(row) + [value] for row, value in zip(matrix, values)]
    size = len(augmented)
    for k in range(size):
        pivot = augmented[k][k]
        augmented[k] = [value / pivot for value in augmented[k]]
        for i in range(size):
            if i != k:
                factor = augmented[i][k]
                augmented[i] = [value - factor * base for value, base in zip(augmented[i], augmented[k])]
    return [row[-1] for row in augmented]


def linear_predictor(obs, coefficients):
    return obs.offset + sum(feature * coefficient for feature, coefficient in zip(obs.features, coefficients))


def fit(observations):
    if not observations:
        raise ValueError("No eligible settled training observations")
    coefficients = [0.0] * 4
    # Minimize summed binary log loss plus (L2/2) times all four squared
    # corrections, keeping the market logit offset fixed.
    for _ in range(50):
        gradient = [L2 * value for value in coefficients]
        hessian = [[L2 * (i == j) for j in range(4)] for i in range(4)]
        for obs in observations:
            probability = sigmoid(linear_predictor(obs, coefficients))
            error = probability - (obs.row["result"] == "yes")
            curvature = probability * (1 - probability)
            for i, feature in enumerate(obs.features):
                gradient[i] += error * feature
                for j, other in enumerate(obs.features):
                    hessian[i][j] += curvature * feature * other
        step = solve(hessian, gradient)
        coefficients = [value - change for value, change in zip(coefficients, step)]
        if max(map(abs, step)) < 1e-9:
            return coefficients
    raise ValueError("Ridge logistic fit did not converge")


def days_between(start, end):
    day = date.fromisoformat(start)
    while day <= date.fromisoformat(end):
        yield day.isoformat()
        day += timedelta(days=1)


def score(draw):
    n_forecasts, market_brier, model_brier, market_log, model_log, trades, net, spend = (
        sum(values) for values in zip(*draw)
    )
    return {
        "brier_delta": (model_brier - market_brier) / n_forecasts if n_forecasts else None,
        "log_loss_delta": (model_log - market_log) / n_forecasts if n_forecasts else None,
        "mean_net_cents_per_trade": net / trades if trades else None,
        "return_on_modeled_spend": net / spend if spend else None,
    }


def day_block_intervals(days):
    """Percentile intervals from chronological moving blocks of whole event days."""
    size = len(days)
    if size < BOOTSTRAP_BLOCK:
        return {}
    blocks = [days[i:i + BOOTSTRAP_BLOCK] for i in range(size - BOOTSTRAP_BLOCK + 1)]
    rng = random.Random(20261207)
    estimates = defaultdict(list)
    for _ in range(BOOTSTRAP_DRAWS):
        draw = [day for _ in range(math.ceil(size / BOOTSTRAP_BLOCK)) for day in rng.choice(blocks)]
        for key, value in score(draw[:size]).items():
            if value is not None:
                estimates[key].append(value)
    return {
        key: [cutoffs[0], cutoffs[-1]] for key, values in estimates.items() if len(values) >= 2
        for cutoffs in [quantiles(values, n=40, method="inclusive")]
    }


def evaluate(events, coefficients, start, end, paper=False):
    days = {day: [0.0] * 8 for day in days_between(start, end)}
    entries = []
    all_events = eligible = 0
    for event, (day, observations) in events.items():
        if day not in days:
            continue
        all_events += 1
        eligible += bool(observations)
        choices = []
        for obs in observations:
            row = obs.row
            eta = linear_predictor(obs, coefficients)
            model = sigmoid(eta)
            outcome = None if paper else settled_result(row)
            if not paper and outcome in ("yes", "no"):
                y = outcome == "yes"
                market = obs.midpoint_19
                days[day][0] += 1
                days[day][1] += (y - market) ** 2
                days[day][2] += (y - model) ** 2
                days[day][3] -= math.log(market) if y else math.log1p(-market)
                signed = -eta if y else eta
                days[day][4] += max(signed, 0) + math.log1p(math.exp(-abs(signed)))
            choice = signal(row, model, obs.book_19)
            if choice:
                choices.append((dict(choice, market_yes_19=obs.midpoint_19), outcome))
        if not choices:
            continue
        choice, outcome = min(choices, key=lambda pair: (-pair[0]["edge_cents"], pair[0]["ticker"]))
        entry = dict(choice, event=event, day=day)
        entries.append(entry)
        if not paper and outcome in ("yes", "no"):
            spend = all_in(choice["ask_limit"])
            won = choice["side"] == outcome
            net = 100 * won - spend
            entry.update(won=won, net_cents=net)
            days[day][5] += 1
            days[day][6] += net
            days[day][7] += spend
    daily = list(days.values())
    n, market_brier, model_brier, market_log, model_log, trades, net, spend = map(sum, zip(*daily))
    stats = dict(events=all_events, eligible_events=eligible, signals=len(entries))
    if not paper:
        stats.update(
            scored_forecasts=int(n), market_brier=market_brier/n if n else None,
            model_brier=model_brier/n if n else None, market_log_loss=market_log/n if n else None,
            model_log_loss=model_log/n if n else None, scored_trades=int(trades),
            wins=sum(entry.get("won", False) for entry in entries), net_cents=net, spend_cents=spend,
            **score(daily), day_block_95pct=day_block_intervals(daily),
            daily_net_cents={day: values[6] for day, values in days.items()},
        )
    return stats, entries


def read_sample(path):
    with path.open() as source:
        rows = list(csv.DictReader(source))
    if len({row["ticker"] for row in rows}) != len(rows):
        raise ValueError(f"Duplicate market tickers in {path}")
    return rows


def save_model(path, coefficients, rises, training_markets_by_station):
    payload = {
        "version": MODEL_VERSION,
        "training_start": TRAIN_START,
        "training_end": TRAIN_END,
        "market_settlement_cutoff_utc": MODEL_FREEZE.isoformat(),
        "l2": L2,
        "features": FEATURE_NAMES,
        "coefficients": coefficients,
        "station_daily_rises": rises,
        "training_markets_by_station": training_markets_by_station,
    }
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n")
    temporary.replace(path)


def load_model(path):
    payload = json.loads(path.read_text())
    expected = (MODEL_VERSION, TRAIN_START, TRAIN_END, MODEL_FREEZE.isoformat(), L2, list(FEATURE_NAMES))
    keys = ("version", "training_start", "training_end", "market_settlement_cutoff_utc", "l2", "features")
    if tuple(payload.get(key) for key in keys) != expected:
        raise ValueError("Saved model does not match the frozen training and feature protocol")
    coefficients = payload.get("coefficients")
    if (not isinstance(coefficients, list) or len(coefficients) != len(FEATURE_NAMES)
            or any(type(value) not in (int, float) or not math.isfinite(value) for value in coefficients)):
        raise ValueError("Saved coefficients must be four finite real values")
    rises = payload.get("station_daily_rises")
    if not isinstance(rises, dict) or not rises:
        raise ValueError("Saved model has no station weather distributions")
    for station, observations in rises.items():
        if not isinstance(observations, dict) or not observations:
            raise ValueError(f"Saved model has no weather distribution for {station}")
        for day, rise in observations.items():
            if (date.fromisoformat(day).isoformat() != day or not TRAIN_START <= day <= TRAIN_END
                    or type(rise) not in (int, float) or not math.isfinite(rise) or rise < 0):
                raise ValueError(f"Invalid saved weather rise for {station} {day}")
    market_counts = payload.get("training_markets_by_station")
    if (not isinstance(market_counts, dict) or not market_counts or set(market_counts) - set(rises)
            or any(type(count) is not int or count <= 0 for count in market_counts.values())):
        raise ValueError("Invalid saved supervised training counts")
    return coefficients, rises, market_counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=Path, default=DATA / "strategy_hourly_validation.csv")
    parser.add_argument("--weather", type=Path, default=DATA / "strategy_routine_metar.csv")
    parser.add_argument("--paper-day", type=date.fromisoformat)
    parser.add_argument("--paper-sample", type=Path, help="Optional separate candle CSV for --paper-day.")
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--model", type=Path, help="Load a frozen model for paper inference.")
    parser.add_argument("--save-model", type=Path, help="Save the trained model for future paper inference.")
    args = parser.parse_args()
    if args.paper_sample and not args.paper_day:
        parser.error("--paper-sample requires --paper-day")
    if args.paper_day and args.paper_day.isoformat() < "2026-10-01":
        parser.error("--paper-day must follow the fixed training period")
    if args.model and (not args.paper_day or args.save_model):
        parser.error("--model is for paper-only inference and cannot be combined with --save-model")
    weather = read_weather(args.weather)
    if args.model:
        coefficients, rises, training_counts = load_model(args.model)
        events = eligible_events(read_sample(args.paper_sample or args.sample), weather, rises)
    else:
        rises = training_daily_rises(weather, train_end=TRAIN_END)
        events = eligible_events(read_sample(args.sample), weather, rises)
        training = training_observations(events)
        coefficients = fit(training)
        training_counts = dict(sorted(Counter(obs.row["station"] for obs in training).items()))
        if args.save_model:
            save_model(args.save_model, coefficients, rises, training_counts)
        if args.paper_sample:
            events = eligible_events(read_sample(args.paper_sample), weather, rises)
    output = dict(
        training_markets=sum(training_counts.values()),
        training_stations=len(training_counts),
        training_markets_by_station=training_counts,
        weather_training_days={station: len(rises[station]) for station in sorted(rises)},
        coefficients=dict(zip(FEATURE_NAMES, coefficients)),
    )
    if args.paper_day:
        day = args.paper_day.isoformat()
        output["paper"], entries = evaluate(events, coefficients, day, day, paper=True)
        output["signals"] = entries
    else:
        output["october"], entries = evaluate(events, coefficients, "2026-10-01", "2026-10-31")
        output["november_december"], later = evaluate(events, coefficients, "2026-11-01", TEST_END)
        entries.extend(later)
    print(json.dumps(output, indent=2))
    if args.ledger:
        args.ledger.write_text("".join(json.dumps(entry) + "\n" for entry in entries))


if __name__ == "__main__":
    main()
