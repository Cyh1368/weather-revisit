#!/usr/bin/env python3
"""Record public Kalshi daily-high quotes and Aviation Weather Center METARs."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import fcntl
import json
import math
from pathlib import Path
import re
import sys
from threading import Lock
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from dashboard import ICAO_TO_SERIES
from fetch_metar import fetch_hourly
from ladder_strategy import MONTHS, decode_leg

KALSHI_MARKETS = "https://external-api.kalshi.com/trade-api/v2/markets"
DEFAULT_DATA = Path(__file__).resolve().parents[1] / "data/strategy_forward"
CLIMATE_ID = re.compile(r"\bCLI[A-Z0-9]{3,4}\b")
WEATHER_COMPANY = re.compile(r"\baccording to the weather company\b", re.IGNORECASE)
MARKET_REQUEST_LOCK = Lock()
NEXT_MARKET_REQUEST = 0.0
MAX_REQUEST_AGE = timedelta(seconds=8)
MAX_QUOTE_AGE = timedelta(seconds=15)
MAX_POLL_AGE = timedelta(seconds=25)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def number(value, scale=1, maximum=None) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value)) * scale
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount < 0 or (maximum is not None and amount > maximum):
        return None
    result = float(amount)
    return result if math.isfinite(result) else None


def market_row(market: dict, station: str, series: str) -> dict | None:
    rules = market.get("rules_primary")
    expected_climate = "CLI" + station[1:]
    if (not isinstance(rules, str) or not WEATHER_COMPANY.search(rules)
            or set(CLIMATE_ID.findall(rules)) != {expected_climate}):
        return None
    event = market.get("event_ticker")
    if not isinstance(event, str):
        return None
    match = re.fullmatch(rf"{series}-(\d{{2}})([A-Z]{{3}})(\d{{2}})", event)
    if not match:
        return None
    year, month, day = match.groups()
    try:
        event_date = datetime(2000 + int(year), MONTHS.index(month) + 1, int(day)).date()
    except ValueError:
        return None
    if (market.get("market_type") != "binary" or market.get("status") != "active"
            or market.get("result")):
        return None
    row = {
        "ticker": market.get("ticker"), "series": series, "event_date": event_date.isoformat(),
        "event_ticker": event, "settlement_source": "The Weather Company",
        "climate_id": expected_climate, "subtitle": market.get("yes_sub_title") or "",
        "cap_strike": market.get("cap_strike"), "floor_strike": market.get("floor_strike"),
        "is_low": 0, "status": market["status"], "result": "",
        "volume_fp": market.get("volume_fp", ""),
        "open_interest_fp": market.get("open_interest_fp", ""),
    }
    for field in ("yes_bid", "yes_ask", "no_bid", "no_ask", "last_price"):
        row[field + "_c"] = number(market.get(field + "_dollars"), 100, 100)
    for field in ("yes_bid_size", "yes_ask_size"):
        row[field] = number(market.get(field + "_fp"))
    return row if decode_leg(row, event) is not None else None


def market_page(params: dict) -> tuple[dict, str, str]:
    global NEXT_MARKET_REQUEST
    request = Request(KALSHI_MARKETS + "?" + urlencode(params),
                      headers={"User-Agent": "weather-revisit-paper/1.0",
                               "Accept": "application/json"})
    for attempt in range(2):
        with MARKET_REQUEST_LOCK:
            time.sleep(max(0, NEXT_MARKET_REQUEST - time.monotonic()))
            NEXT_MARKET_REQUEST = time.monotonic() + 0.5
        requested = utc_now()
        try:
            with urlopen(request, timeout=8) as response:
                document = json.load(response)
                received = utc_now()
            if not timedelta(0) <= received - requested <= MAX_REQUEST_AGE:
                raise ValueError("quote response exceeded its request age limit")
            return document, requested.isoformat(), received.isoformat()
        except HTTPError as exc:
            if exc.code != 429 or attempt:
                raise
            retry_after = exc.headers.get("Retry-After", "")
            delay = min(15, int(retry_after)) if retry_after.isascii() and retry_after.isdigit() else 3
            with MARKET_REQUEST_LOCK:
                NEXT_MARKET_REQUEST = max(NEXT_MARKET_REQUEST, time.monotonic() + delay)
    raise AssertionError("Market request retry exhausted")


def fetch_series(station: str, series: str) -> tuple[list[dict], str | None]:
    params = {"series_ticker": series, "status": "open", "limit": 100}
    rows = {}
    seen_cursors = set()
    rejected = 0
    try:
        while True:
            document, requested, received = market_page(params)
            for market in document["markets"]:
                row = market_row(market, station, series)
                if row is None:
                    rejected += 1
                    continue
                row["quote_requested_at_utc"] = requested
                row["quote_received_at_utc"] = received
                rows[row["ticker"]] = row
            cursor = document.get("cursor")
            if not cursor:
                break
            if not isinstance(cursor, str) or cursor in seen_cursors:
                raise ValueError("invalid or repeated pagination cursor")
            seen_cursors.add(cursor)
            params["cursor"] = cursor
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return [], f"{type(exc).__name__}: {exc}"
    if not rows:
        return [], f"no verified active markets ({rejected} filtered)"
    warning = f"{rejected} market(s) filtered" if rejected else None
    return sorted(rows.values(), key=lambda row: row["ticker"]), warning


def append_lines(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(row, allow_nan=False) + "\n" for row in rows))


def collect_cycle(directory: Path, pool: ThreadPoolExecutor) -> dict:
    problems = {}
    try:
        observations = fetch_hourly(ICAO_TO_SERIES, hours=2, timeout=8)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        problems["metar"] = f"{type(exc).__name__}: {exc}"
        observations = {}
    received = utc_now()
    metars = []
    missing_metars = []
    for station in ICAO_TO_SERIES:
        station_metars = []
        for epoch, temperature in observations.get(station, ()):
            if not math.isfinite(epoch) or not math.isfinite(temperature):
                continue
            try:
                observed = datetime.fromtimestamp(epoch, timezone.utc)
            except (OSError, OverflowError, ValueError):
                continue
            if not timedelta(0) <= received - observed <= timedelta(minutes=90):
                continue
            station_metars.append({
                "icao": station, "ts_utc": observed.isoformat(), "temp_f": temperature,
                "fetched_at_utc": received.isoformat(),
            })
        if not station_metars:
            missing_metars.append(station)
        metars.extend(station_metars)
    if metars:
        append_lines(directory / "metar_history" / f"metar_{received:%Y-%m-%d}.jsonl", metars)

    started = utc_now()
    station_series = sorted(ICAO_TO_SERIES.items())
    jobs = {series: pool.submit(fetch_series, station, series) for station, series in station_series}
    series_rows = {}
    for series, job in jobs.items():
        rows, warning = job.result()
        series_rows[series] = rows
        if warning:
            problems[series] = warning
    captured = utc_now()
    stamp = captured.isoformat()
    quotes = []
    if not timedelta(0) <= captured - started <= MAX_POLL_AGE:
        problems["quotes"] = "collection cycle exceeded its poll age limit"
    else:
        for series, rows in series_rows.items():
            if any(not timedelta(0) <= captured - datetime.fromisoformat(
                    row["quote_requested_at_utc"]) <= MAX_QUOTE_AGE for row in rows):
                problems[series] = "series quotes exceeded the batch age limit"
                continue
            quotes.extend(rows)
    for row in quotes:
        row["ts_utc"] = stamp
    summary = {
        "captured_at_utc": stamp, "poll_started_at_utc": started.isoformat(),
        "quotes": len(quotes), "market_series": len({row["series"] for row in quotes}),
        "metars": len(metars), "missing_metar_stations": missing_metars, "problems": problems,
    }
    append_lines(directory / "kalshi_quotes_history" / f"quotes_{captured:%Y-%m-%d}.jsonl",
                 [{**summary, "quotes": quotes}])
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--interval", type=int, metavar="SECONDS",
                        help="Repeat at this poll cadence (minimum 60 seconds)")
    args = parser.parse_args(argv)
    if args.interval is not None and args.interval < 60:
        parser.error("--interval must be at least 60 seconds")
    try:
        args.data_dir.mkdir(parents=True, exist_ok=True)
        with (args.data_dir / ".collector.lock").open("a") as lock, ThreadPoolExecutor(5) as pool:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                parser.exit(1, f"Another recorder owns {args.data_dir}\n")
            while True:
                started = time.monotonic()
                summary = collect_cycle(args.data_dir, pool)
                print(json.dumps(summary), flush=True)
                if args.interval is None:
                    return 1 if not summary["metars"] or not summary["quotes"] else 0
                time.sleep(max(0, args.interval - (time.monotonic() - started)))
    except KeyboardInterrupt:
        return 0
    except OSError as exc:
        print(f"Recorder could not write {args.data_dir}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
