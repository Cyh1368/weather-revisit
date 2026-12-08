"""Capture the exact hourly books, settlements and weather used by a daily run."""
import argparse
from datetime import date, timedelta
from pathlib import Path
import subprocess
import sys

from market_weather_update import DATA

ROOT = DATA / "weekly_weather"
HERE = Path(__file__).resolve().parent


def collect(day, directory):
    directory.mkdir(parents=True, exist_ok=True)
    start = day - timedelta(days=36)
    for script, options in (
        ("fetch_weather_hourly_sample.py", ["--live-only", "--start", str(start),
                                           "--output", str(directory / "markets.csv")]),
        ("fetch_weather_rise_metar.py", ["--output", str(directory / "weather.csv")]),
    ):
        subprocess.run([sys.executable, str(HERE / script), "--end", str(day), *options],
                       check=True, timeout=240)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    collect(args.day, args.directory)
