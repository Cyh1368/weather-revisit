"""Download fixed-date routine hourly ASOS temperatures from IEM."""
import argparse
import csv
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from fetch_weather_hourly_sample import DATA, STATIONS

SOURCE = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
FIELDS = ("station", "valid", "tmpf")


def station_rows(last_event_day):
    stations = {icao[1:]: icao for icao in STATIONS.values()}
    end = last_event_day + timedelta(days=2)
    query = urlencode({"station": sorted(stations), "data": "tmpf",
                       "year1": 2026, "month1": 9, "day1": 1,
                       "year2": end.year, "month2": end.month, "day2": end.day,
                       "tz": "Etc/UTC", "format": "onlycomma", "report_type": 3},
                      doseq=True)
    request = Request(f"{SOURCE}?{query}", headers={"User-Agent": "weather-revisit research"})
    with urlopen(request, timeout=60) as response:
        reader = csv.DictReader(response.read().decode().splitlines())
        if reader.fieldnames != list(FIELDS):
            raise ValueError(f"Unexpected IEM columns: {reader.fieldnames}")
        rows = [{**row, "station": stations[row["station"]]} for row in reader]
    missing = set(stations.values()) - {row["station"] for row in rows}
    if missing:
        raise ValueError(f"Missing IEM stations: {sorted(missing)}")
    return sorted(rows, key=lambda row: (row["station"], row["valid"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DATA / "strategy_routine_metar.csv")
    parser.add_argument("--end", type=date.fromisoformat, default=date(2026, 12, 6))
    args = parser.parse_args()
    temporary = args.output.with_suffix(".csv.tmp")
    rows = station_rows(args.end)
    with temporary.open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(args.output)
    print(f"{args.output}: {len(rows)} observations from {len(STATIONS)} stations")


if __name__ == "__main__":
    main()
