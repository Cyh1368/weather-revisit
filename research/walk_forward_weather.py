"""Compare fixed retraining schedules against the frozen daily-high strategy."""
import json
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from market_weather_update import (
    DATA, TEST_END, TRAIN_START, days_between, eligible_events, evaluate, fit,
    load_model, read_sample, read_weather, training_daily_rises, training_observations,
)
from walk_forward_uncertainty import paired_daily_uncertainty

FIRST = date(2026, 10, 1)
LAST = date.fromisoformat(TEST_END)
ROOT = Path(__file__).resolve().parents[1]
DAY = timedelta(days=1)


def replay(rows, weather, cadence, window):
    folds = []
    daily = {}
    first = FIRST
    while first <= LAST:
        last = min(LAST, first + (cadence - 1) * DAY)
        # Skip yesterday as in the baseline fit. Only finalized labels available
        # by 19:00 UTC on the first scoring day may enter this fold.
        train_end = first - 2 * DAY
        train_start = date.fromisoformat(TRAIN_START)
        if window:
            train_start = max(train_start, train_end - (window - 1) * DAY)
        begin, end = train_start.isoformat(), train_end.isoformat()
        rises = training_daily_rises(weather, train_start=begin, train_end=end)
        sample = [r for r in rows if begin <= r["event_date"] <= last.isoformat()]
        events = eligible_events(sample, weather, rises)
        cutoff = datetime.combine(first, time(19), timezone.utc)
        training = training_observations(events, begin, end, cutoff)
        coefficients = fit(training)
        folds.append(dict(first=str(first), last=str(last), training_start=begin,
                          training_end=end, training_markets=len(training)))
        daily.update(score_days(events, coefficients, first, last))
        first = last + DAY
    return daily, folds


def score_days(events, coefficients, first, last):
    daily = {}
    for day in days_between(first.isoformat(), last.isoformat()):
        stats, _ = evaluate(events, coefficients, day, day)
        daily[day] = {key: stats[key] for key in
                      ("signals", "scored_trades", "wins", "net_cents", "spend_cents",
                       "scored_forecasts", "model_brier")}
    return daily


def summarize(days):
    out = {key: sum(row[key] for row in days) for key in
           ("signals", "scored_trades", "wins", "net_cents", "spend_cents", "scored_forecasts")}
    out["return_on_spend"] = out["net_cents"] / out["spend_cents"] if out["spend_cents"] else None
    n = out["scored_forecasts"]
    out["brier"] = sum((row["model_brier"] or 0) * row["scored_forecasts"] for row in days) / n if n else None
    return out


def main():
    rows = read_sample(DATA / "strategy_hourly_validation.csv")
    weather = read_weather(DATA / "strategy_routine_metar.csv")
    coefficients, rises, _ = load_model(ROOT / "results/daily_high_paper_model.json")
    baseline = score_days(eligible_events(rows, weather, rises), coefficients, FIRST, LAST)
    output = {}
    for name, cadence, window in (("frozen", 0, 0), ("weekly_rolling", 7, 29),
                                  ("four_week_rolling", 28, 29), ("weekly_expanding", 7, None)):
        daily, folds = replay(rows, weather, cadence, window) if cadence else (baseline, [])
        if cadence and any(daily[d] != baseline[d] for d in sorted(baseline)[:cadence]):
            raise ValueError("The first fold must reproduce the original frozen fit")
        output[name] = {
            "october": summarize([v for k, v in daily.items() if k < "2026-11-01"]),
            "nov_dec": summarize([v for k, v in daily.items() if k >= "2026-11-01"]),
            "all": summarize(daily.values()),
            "paired": paired_daily_uncertainty(
                {k: v["net_cents"] for k, v in baseline.items()},
                {k: v["net_cents"] for k, v in daily.items()},
                start_date=FIRST.isoformat(), end_date=LAST.isoformat()),
            "folds": folds,
        }
    print(json.dumps(output, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
