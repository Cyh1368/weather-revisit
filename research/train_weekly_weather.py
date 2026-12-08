"""Fit the trailing-29-day model for the seven-day period containing a date."""
import argparse
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
from pathlib import Path

from market_weather_update import (
    FEATURE_NAMES, L2, eligible_events, fit, read_sample, read_weather,
    training_daily_rises, training_observations,
)
from walk_forward_weather import FIRST


def week(day):
    if day < FIRST:
        raise ValueError("Date precedes the walk-forward schedule")
    return day - timedelta(days=(day - FIRST).days % 7)


def train(day, directory):
    first = week(day)
    end = first - timedelta(days=2)
    start = end - timedelta(days=28)
    rows = [r for r in read_sample(directory / "markets.csv")
            if str(start) <= r["event_date"] <= str(end)]
    coverage = Counter(r["event_date"] for r in rows)
    if len(coverage) != 29 or any(count < 114 for count in coverage.values()):
        raise ValueError("Training market archive is missing contracts or dates")
    weather = read_weather(directory / "weather.csv")
    rises = training_daily_rises(weather, train_start=str(start), train_end=str(end))
    cutoff = datetime.combine(first, time(19), timezone.utc)
    observations = training_observations(eligible_events(rows, weather, rises), str(start), str(end), cutoff)
    return dict(version=1, first=str(first), last=str(first + timedelta(days=6)),
                training_start=str(start), training_end=str(end), cutoff=cutoff.isoformat(),
                features=FEATURE_NAMES, l2=L2, training_markets=len(observations),
                coefficients=fit(observations), rises=rises, inputs={
                    name: hashlib.sha256((directory / name).read_bytes()).hexdigest()
                    for name in ("markets.csv", "weather.csv")
                })


def save(path, record):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("directory", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    save(args.output, train(args.day, args.directory))
