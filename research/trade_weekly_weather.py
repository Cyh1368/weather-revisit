"""Run the weekly daily-high model at 19:00 UTC, in paper mode by default."""
import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import fcntl
import json
import os
from pathlib import Path
import sys
import time
import uuid

from collect_weekly_weather import ROOT, collect
from fetch_strategy_outcomes import public_json
from market_weather_update import all_in, eligible_events, evaluate, read_sample, read_weather
from train_weekly_weather import save, train, week

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from collect_strategy_inputs import market_row
from kalshi_auth import Kalshi


def now():
    return datetime.now(timezone.utc)


def log(directory, **fields):
    record = dict(at=now().isoformat(), **fields)
    with (directory / "journal.jsonl").open("a") as output:
        output.write(json.dumps(record, allow_nan=False) + "\n")
        output.flush()
        os.fsync(output.fileno())


def order(signal, market, station, series):
    row = market_row(market, station, series)
    if row is None or row["event_ticker"] != signal["event"] or row["ticker"] != signal["ticker"]:
        return None
    yes = signal["side"] == "yes"
    depth = row["yes_ask_size" if yes else "yes_bid_size"]
    ask = row["yes_ask_c" if yes else "no_ask_c"]
    if depth is None or depth < 1 or ask is None or not 0 < ask < 100:
        return None
    cost = Decimal(str(ask)) / 100
    if cost > Decimal(str(signal["ask_limit"])) or all_in(float(cost)) > 100:
        return None
    return dict(ticker=signal["ticker"], side="bid" if yes else "ask", count="1.00",
                price=f"{cost if yes else 1-cost:.4f}", time_in_force="fill_or_kill",
                self_trade_prevention_type="taker_at_cross", cancel_order_on_pause=True,
                client_order_id=str(uuid.uuid5(uuid.NAMESPACE_URL, "weekly-weather/" + signal["event"])))


def run(root, live, day, deadline):
    folder = root / day.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    if (folder / "complete.json").exists():
        return
    capture = folder / now().strftime("%H%M%S.%f")
    collect(day, capture)
    path = root / f"model_{week(day)}.json"
    if not path.exists():
        model = train(day, capture)
        save(path, dict(model, capture=str(capture)))
    model = json.loads(path.read_text())
    if not model["first"] <= day.isoformat() <= model["last"]:
        raise ValueError("Model is outside its scoring week")
    save(capture / "model.json", model)
    rows = [row for row in read_sample(capture / "markets.csv") if row["event_date"] == str(day)]
    if not rows:
        raise ValueError("No markets returned for the decision day")
    metadata = {row["ticker"]: row for row in rows}
    events = eligible_events(rows, read_weather(capture / "weather.csv"), model["rises"])
    if not any(observations for _, observations in events.values()):
        raise ValueError("No eligible closed books and weather for the decision day")
    stats, signals = evaluate(events, model["coefficients"], str(day), str(day), paper=True)
    save(capture / "signals.json", dict(summary=stats, signals=signals))
    client = Kalshi() if live and signals and now() < deadline else None
    for signal in signals:
        if now() >= deadline:
            log(capture, event="decision_window_closed")
            break
        if not live:
            continue
        ticker = signal["ticker"]
        claim = folder / f'{signal["event"]}.json'
        if claim.exists():
            continue
        requested = now()
        market = public_json(f"markets/{ticker}").get("market", {})
        log(capture, event="quote_check", requested=requested.isoformat(), ticker=ticker, market=market)
        row = metadata[ticker]
        body = order(signal, market, row["station"], row["series"])
        if body is None or now() >= deadline or now() - requested > timedelta(seconds=8):
            log(capture, event="skip", ticker=ticker, reason="quote, depth, cost or timing")
            continue
        # Claim before sending. An ambiguous response is reconciled from exchange
        # records using the client order ID and never retried automatically.
        with claim.open("x") as output:
            json.dump(body, output)
            output.flush()
            os.fsync(output.fileno())
        log(capture, event="submit", body=body)
        try:
            response = client.req("POST", "/portfolio/events/orders", json=body, timeout=8)
        except Exception as exc:
            log(capture, event="order_error", ticker=ticker, error=str(exc))
        else:
            log(capture, event="order_response", ticker=ticker, response=response)
    save(folder / "complete.json", dict(capture=str(capture), live=live))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--loop", action="store_true", help="Wait for and process each daily decision window")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    root = args.root.resolve() / ("live" if args.live else "paper")
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            current = now()
            close = current.replace(hour=19, minute=0, second=0, microsecond=0)
            deadline = close + timedelta(minutes=5)
            if close + timedelta(seconds=20) <= current < deadline:
                try:
                    run(root, args.live, current.date(), deadline)
                except Exception as exc:
                    log(root, event="run_error", error=str(exc))
                    if not args.loop:
                        raise
            if not args.loop:
                return
            time.sleep(15)


if __name__ == "__main__":
    main()
