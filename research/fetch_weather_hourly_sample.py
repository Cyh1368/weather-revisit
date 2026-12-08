"""Collect two consecutive UTC hourly quotes and final daily-high outcomes.

Uses public Kalshi market listings and hourly candlesticks. The exchange's
synthetic initial-candle option is off. The suspicious carry-forward flag
marks zero-trade candles with flat bid and ask OHLC. Flat quotes can also
reflect genuine inactivity. Missing fields stay empty.
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timezone
from pathlib import Path
from threading import Lock
from time import monotonic, sleep
from urllib.error import HTTPError, URLError

from fetch_strategy_outcomes import DATA, finalized, public_json

sys.path.insert(0, str(DATA.parent))
from scripts.dashboard import ICAO_TO_SERIES

STATIONS = {series: station for station, series in ICAO_TO_SERIES.items()}
BASE_FIELDS = (
    "event_date", "series", "station", "event_ticker", "ticker",
    "status", "result", "settlement_ts", "quote_source",
)
HOURS = (18, 19)
QUOTE_FIELDS = ("yes_bid", "yes_ask", "volume", "missing", "forward_fill_suspected")
FIELDS = (*BASE_FIELDS, *(f"{field}_{hour}" for hour in HOURS for field in QUOTE_FIELDS))


class PublicAPI:
    def __init__(self, requests_per_second: float = 4):
        self.interval = 1 / requests_per_second
        self.next_request = 0.0
        self.lock = Lock()

    def get(self, path: str, **query: str | int) -> dict:
        for attempt in range(4):
            with self.lock:
                wait = max(0, self.next_request - monotonic())
                if wait:
                    sleep(wait)
                self.next_request = monotonic() + self.interval
            try:
                return public_json(path, **query)
            except (URLError, TimeoutError) as error:
                if attempt == 3 or isinstance(error, HTTPError) and error.code != 429:
                    raise
                with self.lock:
                    self.next_request = max(self.next_request, monotonic() + 3)


def event_day(market: dict) -> date:
    return datetime.strptime(market["event_ticker"].rsplit("-", 1)[1], "%y%b%d").date()


def market_list(api: PublicAPI, series: str, start: date, end: date, archive: bool) -> list[dict]:
    path = "historical/markets" if archive else "markets"
    markets = []
    cursor = ""
    while True:
        page = api.get(path, series_ticker=series, limit=1000, cursor=cursor)
        rows = page.get("markets", [])
        markets.extend(market for market in rows if start <= event_day(market) <= end)
        cursor = page.get("cursor")
        if not cursor or not rows or min(map(event_day, rows)) < start:
            return markets


def utc_hour(day: date, hour: int) -> int:
    return int(datetime.combine(day, time(hour), timezone.utc).timestamp())


def batch_candles(api: PublicAPI, day: date, markets: list[dict]) -> dict[str, list[dict]]:
    response = api.get(
        "markets/candlesticks",
        market_tickers=",".join(market["ticker"] for market in markets),
        start_ts=utc_hour(day, HOURS[0] - 1),
        end_ts=utc_hour(day, HOURS[-1]),
        period_interval=60,
        include_latest_before_start="false",
    )
    return {market["market_ticker"]: market["candlesticks"] for market in response["markets"]}


def archived_candles(api: PublicAPI, market: dict) -> list[dict]:
    day = event_day(market)
    response = api.get(
        f'historical/markets/{market["ticker"]}/candlesticks',
        start_ts=utc_hour(day, HOURS[0] - 1),
        end_ts=utc_hour(day, HOURS[-1]),
        period_interval=60,
    )
    return response.get("candlesticks", [])


def values(candle: dict, previous: dict) -> tuple:
    bid = candle.get("yes_bid") or {}
    ask = candle.get("yes_ask") or {}
    close_bid = bid.get("close_dollars", bid.get("close"))
    close_ask = ask.get("close_dollars", ask.get("close"))
    volume = candle.get("volume_fp", candle.get("volume"))
    missing = close_bid is None or close_ask is None
    previous_bid = previous.get("yes_bid") or {}
    previous_ask = previous.get("yes_ask") or {}
    same_quotes = (
        previous_bid.get("close_dollars", previous_bid.get("close")) == close_bid
        and previous_ask.get("close_dollars", previous_ask.get("close")) == close_ask
    )
    flat = all(
        quote.get(f"{field}_dollars", quote.get(field)) == close
        for quote, close in ((bid, close_bid), (ask, close_ask))
        for field in ("open", "high", "low")
    )
    suspected = (
        not missing and volume is not None and float(volume) == 0
        and flat and (not previous or same_quotes)
    )
    return close_bid, close_ask, volume, int(missing), int(suspected)


def sample(
    market: dict, candles: list[dict], source: str, as_of: float | None = None,
) -> dict:
    if as_of is None:
        as_of = datetime.now(timezone.utc).timestamp()
    day = event_day(market)
    event = market["event_ticker"]
    series = event.rsplit("-", 1)[0]
    row = dict(zip(BASE_FIELDS, (
        day.isoformat(), series, STATIONS[series], event, market["ticker"],
        market["status"], market["result"] if finalized(market) else None,
        market.get("settlement_ts"), source,
    )))
    by_hour = {candle["end_period_ts"]: candle for candle in candles}
    for hour in HOURS:
        timestamp = utc_hour(day, hour)
        candle = by_hour.get(timestamp, {}) if timestamp <= as_of else {}
        previous = by_hour.get(timestamp - 3600, {})
        row.update({
            f"{field}_{hour}": value
            for field, value in zip(QUOTE_FIELDS, values(candle, previous))
        })
    return row


def write_sample(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".csv.tmp")
    with temporary.open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda row: (row["event_date"], row["ticker"])))
    temporary.replace(path)
    print(f"{path}: {len(rows)} markets by source {dict(Counter(row['quote_source'] for row in rows))}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2026, 9, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=date(2026, 12, 6))
    parser.add_argument("--output", type=Path, default=DATA / "strategy_hourly_validation.csv")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live-only", action="store_true")
    mode.add_argument("--resume", action="store_true", help="reuse rows from the existing output")
    args = parser.parse_args()
    if args.end < args.start:
        parser.error("--end must be on or after --start")

    as_of = datetime.now(timezone.utc).timestamp()
    api = PublicAPI()
    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = []
        if args.resume:
            with args.output.open(newline="") as checkpoint:
                rows.extend(
                    row for row in csv.DictReader(checkpoint)
                    if args.start <= date.fromisoformat(row["event_date"]) <= args.end
                    and row["status"] == "finalized"
                    and all(row[f"missing_{hour}"] == "0" for hour in HOURS)
                )
        live = [
            market for listing in pool.map(
                lambda series: market_list(api, series, args.start, args.end, False), STATIONS
            ) for market in listing
        ]
        collected = {row["ticker"] for row in rows}
        by_day = defaultdict(list)
        for market in live:
            if market["ticker"] not in collected:
                by_day[event_day(market)].append(market)
        batches = [
            (day, markets[start:start + 100])
            for day, markets in sorted(by_day.items())
            for start in range(0, len(markets), 100)
        ]
        for (_, markets), candles in zip(batches, pool.map(lambda batch: batch_candles(api, *batch), batches)):
            rows.extend(
                sample(market, candles.get(market["ticker"], []), "live", as_of)
                for market in markets
            )
        write_sample(args.output, rows)
        if args.live_only:
            return

        collected = {row["ticker"] for row in rows}
        api.interval = 1 / 8
        archived = [
            market for listing in pool.map(
                lambda series: market_list(api, series, args.start, args.end, True), STATIONS
            ) for market in listing if market["ticker"] not in collected
        ]
        print(f"Collecting {len(archived)} archived markets one ticker per request", flush=True)
        for market, candles in zip(archived, pool.map(lambda market: archived_candles(api, market), archived)):
            rows.append(sample(market, candles, "historical", as_of))
            if len(rows) % 250 == 0:
                write_sample(args.output, rows)
        write_sample(args.output, rows)


if __name__ == "__main__":
    main()
