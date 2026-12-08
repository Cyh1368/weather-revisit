"""Paper-trade observed high crossings using the collector and dashboard archives.

One attempt per station and climate day. Decisions use the latest received
station report and two consecutive quote polls. Settlement is joined afterward.
"""
import argparse
import csv
import json
import math
from collections import defaultdict
from datetime import datetime, timedelta
from itertools import groupby
from operator import itemgetter
from pathlib import Path

from asos_temp import ICAO_TO_LST_OFFSET, lst_date
from dashboard import ICAO_TO_SERIES

STATIONS = {series: station for station, series in ICAO_TO_SERIES.items()}
DATA = Path(__file__).resolve().parents[1] / "data"


def observations(data, modern):
    # Keep revisions to the same report, and their original receipt times.
    records = []
    last_value = {}
    paths = (data.glob("metar_history/metar_*.jsonl") if modern
             else data.glob("history/metar_*.csv"))
    for path in sorted(paths):
        with path.open() as f:
            rows = map(json.loads, f) if modern else csv.DictReader(f)
            for r in rows:
                station = r["icao"]
                if station not in ICAO_TO_LST_OFFSET:
                    continue
                received = r["fetched_at_utc"] if modern else r["ts_utc"]
                issued = r["ts_utc"] if modern else r["obs_ts_utc"]
                if not issued or r.get("temp_f") in ("", None):
                    continue
                temp = float(r["temp_f"])
                identity = (station, issued)
                if last_value.get(identity) == temp or not math.isfinite(temp):
                    continue
                rec, obs = datetime.fromisoformat(received), datetime.fromisoformat(issued)
                if obs > rec or (rec - obs) > timedelta(minutes=90):
                    continue
                records.append((rec, obs, station, temp))
                # Preserve subsequent corrections, even a revision back to the original.
                last_value[identity] = temp
    return iter(sorted(records))


def snapshots(data, modern):
    paths = (data.glob("kalshi_quotes_history/quotes_*.jsonl") if modern
             else data.glob("history/prices_*.csv"))
    for path in sorted(paths):
        with path.open() as f:
            if modern:
                for line in f:
                    batch = json.loads(line)
                    yield batch["captured_at_utc"], batch["quotes"]
            else:
                for stamp, rows in groupby(csv.DictReader(f), itemgetter("ts_utc")):
                    yield stamp, rows


def crossing(quote, temp):
    """Return the supported side and its ask when 2°F past the last losing high."""
    floor, cap = quote.get("floor_strike"), quote.get("cap_strike")
    if cap not in ("", None):
        # A lower tail with cap 78 pays YES through 77. Ranges include the cap.
        last_losing = float(cap) - (floor in ("", None))
        side = "no"
    elif floor not in ("", None):
        last_losing = float(floor)
        side = "yes"
    else:
        return None
    if not math.isfinite(last_losing) or not math.isfinite(temp) or temp < last_losing + 2:
        return None
    ask = float(quote.get(side + "_ask_c") or 0)
    if not 0 < ask < 100:
        return None
    # If a depth field exists, require at least one contract across the spread.
    depth_field = "yes_ask_size" if side == "yes" else "yes_bid_size"
    if depth_field in quote:
        depth = float(quote[depth_field] or 0)
        if not math.isfinite(depth) or depth < 1:
            return None
    fee = math.ceil(7 * ask * (100 - ask) / 10000)
    if 100 - ask - fee - 1 < 5:
        return None
    return side, ask, fee


def simulate(data, modern):
    reports = observations(data, modern)
    next_obs = next(reports, None)
    latest, attempts, pending = {}, {}, {}
    previous = None
    for stamp, rows in snapshots(data, modern):
        now = datetime.fromisoformat(stamp)
        if previous is not None and now <= previous:
            continue
        previous = now
        while next_obs and next_obs[0] < now:
            rec, obs, station, temp = next_obs
            if station not in latest or obs >= latest[station][0]:
                latest[station] = obs, rec, temp
            next_obs = next(reports, None)
        available = {}
        for station, (obs, rec, temp) in latest.items():
            if now - obs <= timedelta(minutes=90) and lst_date(station, now) == lst_date(station, obs):
                available[station] = lst_date(station, now), obs, rec, temp
        choices = {}
        for row in rows:
            station = STATIONS.get(row["series"])
            if station not in available or row["status"] != "active" or row.get("result"):
                continue
            day, obs, rec, temp = available[station]
            event = (station, day)
            if row["event_date"] != day or row["ts_utc"] != stamp:
                continue
            if modern and (row.get("climate_id") != "CLI" + station[1:] or
                           row.get("settlement_source") != "The Weather Company"):
                continue
            if event in attempts and event not in pending:
                continue
            decision = crossing(row, temp)
            if not decision:
                continue
            side, ask, fee = decision
            if event in pending:
                signal = attempts[event]
                if (row["ticker"] == signal["ticker"] and side == signal["side"]
                        and ask <= signal["ask"] and now - pending[event] <= timedelta(seconds=120)):
                    signal["confirmation"] = stamp
                continue
            key = (ask, row["ticker"])
            if event not in choices or key < choices[event][0]:
                choices[event] = key, dict(day=day, station=station, ticker=row["ticker"],
                                           side=side, ask=ask, fee=fee, allowance=1,
                                           observation=obs.isoformat(), received=rec.isoformat(),
                                           temp_f=temp, signal=stamp, confirmation=None)
        pending = {}
        for event, (_, signal) in choices.items():
            attempts[event] = signal
            pending[event] = now
    return list(attempts.values())


def score(attempts, labels):
    for trade in attempts:
        outcome = labels.get(trade["ticker"])
        trade["outcome"] = outcome
        trade["net_cents"] = None
        if trade["confirmation"] and outcome in ("yes", "no"):
            payout = 100 if trade["side"] == outcome else 0
            trade["net_cents"] = payout - trade["ask"] - trade["fee"] - trade["allowance"]
    scored = [t for t in attempts if t["net_cents"] is not None]
    daily = defaultdict(float)
    for t in scored:
        daily[t["day"]] += t["net_cents"]
    return dict(attempts=len(attempts), confirmed=sum(bool(t["confirmation"]) for t in attempts),
                scored=len(scored), wins=sum(t["side"] == t["outcome"] for t in scored),
                spend_cents=sum(t["ask"] + t["fee"] + t["allowance"] for t in scored),
                net_cents=sum(daily.values()), daily_net_cents=dict(sorted(daily.items())))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DATA)
    parser.add_argument("--period", choices=("summer", "modern", "all"), default="all")
    parser.add_argument("--ledger", type=Path, help="Write per-signal JSONL including missed confirmations")
    args = parser.parse_args()
    provisional_path = args.data_dir / "provisional_market_results.json"
    provisional = json.loads(provisional_path.read_text())["markets"] if provisional_path.exists() else {}
    labels = {}
    for name in ("market_results_cache.json", "strategy_exchange_outcomes.json"):
        path = args.data_dir / name
        if path.exists():
            additions = json.loads(path.read_text())
            for ticker, outcome in additions.items():
                if name == "market_results_cache.json" and ticker in provisional:
                    continue
                if outcome in ("yes", "no"):
                    if ticker in labels and labels[ticker] != outcome:
                        raise ValueError(f"Conflicting settlements for {ticker}")
                    labels[ticker] = outcome
    ledger = []
    for period in ("summer", "modern"):
        if args.period in ("all", period):
            trades = simulate(args.data_dir, period == "modern")
            print(period, json.dumps(score(trades, labels)))
            ledger.extend(trades)
    if args.ledger:
        args.ledger.write_text("".join(json.dumps(t) + "\n" for t in ledger))


if __name__ == "__main__":
    main()
