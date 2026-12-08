#!/usr/bin/env python3
"""Compare archived weather observations with settled high-temperature bins."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections import defaultdict
from pathlib import Path

from candidate_forward_evaluation import DATA, load_outcomes, records

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from asos_temp import lst_date
from dashboard import ICAO_TO_SERIES, yes_prob


def read_weather_company_quotes(data):
    markets = {}
    for path in sorted((data / "kalshi_quotes_history").glob("quotes_*.jsonl")):
        for batch in records(path):
            for quote in batch["quotes"]:
                if quote["is_low"] or quote["settlement_source"] != "The Weather Company":
                    continue
                if not quote.get("climate_id"):
                    continue
                fields = ("series", "climate_id", "event_date", "floor_strike", "cap_strike")
                market = tuple(None if quote[field] == "" else quote[field] for field in fields)
                ticker = quote["ticker"]
                if ticker in markets and markets[ticker] != market:
                    raise ValueError(f"Conflicting quote geometry for {ticker}")
                markets[ticker] = market
    return markets


def read_cli_highs(data):
    reports = {}
    for path in sorted((data / "nws_cli_history").glob("nws_cli_*.jsonl")):
        for batch in records(path):
            for climate_id, days in batch["reports"].items():
                for day, report in days.items():
                    if (report["coverage"] != "full_day" or report.get("high_f") is None
                            or not report.get("issued_at")):
                        continue
                    key = climate_id, day
                    issued = report.get("issued_at") or ""
                    if key not in reports or issued > reports[key][0]:
                        reports[key] = issued, report["high_f"]
                    elif issued == reports[key][0] and report["high_f"] != reports[key][1]:
                        raise ValueError(f"Conflicting CLI high at same issuance for {key}")
    return {key: high for key, (_, high) in reports.items()}


def read_metar_daily_maxima(data):
    maxima = {}
    for path in sorted((data / "metar_history").glob("metar_*.jsonl")):
        for observation in records(path):
            icao = observation["icao"]
            temp = observation.get("temp_f")
            if icao not in ICAO_TO_SERIES or temp is None:
                continue
            when = dt.datetime.fromisoformat(observation["ts_utc"])
            key = ICAO_TO_SERIES[icao], lst_date(icao, when)
            maxima[key] = max(maxima.get(key, temp), temp)
    return maxima


def analyze(data):
    outcomes = load_outcomes(data)
    markets = read_weather_company_quotes(data)
    cli_highs = read_cli_highs(data)
    metar_maxima = read_metar_daily_maxima(data)
    wins_by_event = defaultdict(list)
    for ticker, (series, cli, day, low, high) in markets.items():
        if outcomes.get(ticker) == "yes":
            wins_by_event[series, day].append((ticker, cli, low, high))

    cli_checked = {}
    for key, winners in wins_by_event.items():
        if len(winners) != 1:
            raise ValueError(f"Multiple settled YES winners for {key}")
        ticker, cli, lower_strike, upper_strike = winners[0]
        high = cli_highs.get((cli, key[1]))
        if high is not None:
            agrees = yes_prob({high: 1}, lower_strike, upper_strike) == 1
            cli_checked[ticker] = {"high_f": high, "agrees": agrees}

    metar_checked = {}
    for ticker, (series, _, day, lower_strike, upper_strike) in markets.items():
        outcome = outcomes.get(ticker)
        metar_max = metar_maxima.get((series, day))
        if outcome in ("yes", "no") and metar_max is not None and upper_strike is not None:
            upper_temp = upper_strike if lower_strike is not None else upper_strike - 1
            metar_checked[ticker] = {
                "metar_max_f": metar_max,
                "highest_winning_temp_f": upper_temp,
                "outcome": outcome,
                "would_signal_no": metar_max >= upper_temp + 2,
            }
    matched_cli_keys = {(markets[ticker][1], markets[ticker][2]) for ticker in cli_checked}
    return {
        "archived_full_day_cli_station_days": len(cli_highs),
        "cli_station_days_without_matching_quote_and_settlement": len(set(cli_highs) - matched_cli_keys),
        "cli_matched_station_days": len(cli_checked),
        "cli_disagreements": {ticker: info for ticker, info in cli_checked.items() if not info["agrees"]},
        "metar_markets_with_finite_upper_bound_and_observations": len(metar_checked),
        "metar_winners_with_finite_upper_bound_and_observations": sum(
            info["outcome"] == "yes" for info in metar_checked.values()
        ),
        "metar_no_signals_at_2f": sum(info["would_signal_no"] for info in metar_checked.values()),
        "metar_station_days_with_no_signal_at_2f": len({
            (markets[ticker][0], markets[ticker][2])
            for ticker, info in metar_checked.items() if info["would_signal_no"]
        }),
        "metar_false_no_signals_at_2f": {
            ticker: info for ticker, info in metar_checked.items()
            if info["would_signal_no"] and info["outcome"] == "yes"
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DATA)
    args = parser.parse_args()
    print(json.dumps(analyze(args.data), indent=2))


if __name__ == "__main__":
    main()
