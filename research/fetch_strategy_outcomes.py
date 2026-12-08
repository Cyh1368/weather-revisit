"""Refresh the audit's finalized Kalshi outcomes using public market data.

Run from any directory with Python 3.10 or later:
    python3 research/fetch_strategy_outcomes.py

The output contains only finalized exchange results. Cached results marked
provisional are refreshed from the exchange before use in the audit.
"""

from __future__ import annotations

import csv
import json
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

DATA = Path(__file__).resolve().parents[1] / "data"
BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"
RESULTS = {"yes", "no"}
BATCH_SIZE = 30
RETRYABLE = {429, 500, 502, 503, 504}


def jsonl(path: Path) -> Iterator[dict]:
    with path.open() as records:
        for line in records:
            yield json.loads(line)


def public_json(path: str, **query: str | int) -> dict:
    url = f"{BASE_URL}/{path}"
    if query:
        url += f"?{urlencode(query)}"
    for attempt in range(4):
        try:
            with urlopen(url, timeout=20) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code == 404:
                return {}
            if error.code not in RETRYABLE or attempt == 3:
                raise
            time.sleep(2**attempt)


def market_batch(tickers: list[str]) -> list[dict]:
    return public_json("markets", tickers=",".join(tickers), limit=100).get("markets", [])


def historical_market(ticker: str) -> dict:
    return public_json(f"historical/markets/{ticker}").get("market", {})


def finalized(market: dict) -> bool:
    return market.get("status") == "finalized" and market.get("result") in RESULTS


def main() -> None:
    cache = json.loads((DATA / "market_results_cache.json").read_text())
    provisional = json.loads((DATA / "provisional_market_results.json").read_text())["markets"]
    trusted_cache = {
        ticker: result for ticker, result in cache.items()
        if result in RESULTS and ticker not in provisional
    }

    quotes = {
        quote["ticker"]
        for path in (DATA / "kalshi_quotes_history").glob("quotes_*.jsonl")
        for row in jsonl(path)
        for quote in row["quotes"]
        if quote["ticker"]
    }
    candidates = {row["ticker"] for row in jsonl(DATA / "auto_trade_candidates.jsonl")}
    decisions = {
        row["ticker"] for row in jsonl(DATA / "auto_trade_decisions.jsonl")
        if row["event"] == "auto_trade_result"
    }
    summer = set()
    for path in sorted((DATA / "history").glob("prices_2026-0[67]-*.csv")):
        with path.open(newline="") as records:
            summer.update(
                row["ticker"] for row in csv.DictReader(records)
                if row["ticker"].startswith("KXHIGH") and row["is_low"] == "0"
            )

    sources = {
        "quote archives": quotes,
        "candidates": candidates,
        "order results": decisions,
        "summer HIGH": summer - trusted_cache.keys(),
    }
    requested = sorted(set().union(*sources.values()))
    batches = [
        requested[start:start + BATCH_SIZE]
        for start in range(0, len(requested), BATCH_SIZE)
    ]
    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = {
            market["ticker"]: market["result"]
            for batch in pool.map(market_batch, batches)
            for market in batch
            if finalized(market)
        }
        absent = sorted(set(requested) - outcomes.keys())
        outcomes.update(
            (market["ticker"], market["result"])
            for market in pool.map(historical_market, absent)
            if finalized(market)
        )

    missing = set(requested) - outcomes.keys()
    conflicts = {
        ticker: (trusted_cache[ticker], result)
        for ticker, result in outcomes.items()
        if ticker in trusted_cache and trusted_cache[ticker] != result
    }
    if conflicts:
        raise SystemExit(f"Exchange disagrees with the final cache: {conflicts}")
    output = DATA / "strategy_exchange_outcomes.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(outcomes, indent=2, sort_keys=True) + "\n")
    temporary.replace(output)

    for name, tickers in sources.items():
        print(f"{name}: {len(tickers & outcomes.keys())}/{len(tickers)} verified")
    print(f"Wrote {len(outcomes)} finalized outcomes to {output}")
    if missing:
        print(f"Unverified tickers omitted: {', '.join(sorted(missing))}")


if __name__ == "__main__":
    main()
