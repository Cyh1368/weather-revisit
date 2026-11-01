"""Historical, station-specific calibration for the live daily-high forecast.

This module deliberately depends only on the Python standard library.  It streams
the archived ``forecasts_`` and ``sixmax_`` CSVs into a small cache, then applies
the same local-level Kalman bias update used by ``research/model_comparison.py``.
"""
from __future__ import annotations

import csv
import datetime as dt
import glob
import math
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo


BIAS_BUCKET_HOURS = (10, 12, 14)


def _parse_ts(value: str) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


def _bucket_hour(hour: float) -> int:
    """Assign a local forecast time to the nearest tested 2-hour lead bucket."""
    return min(BIAS_BUCKET_HOURS, key=lambda candidate: abs(candidate - hour))


def _normal_cdf(value: float) -> float:
    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def normal_pmf(mean: float, sd: float, running_max: float) -> dict[int, float]:
    """Rounded-Fahrenheit PMF, conditioned on the already observed high."""
    sd = max(float(sd), 0.5)
    lo = int(math.floor(min(mean, running_max) - 5 * sd - 2))
    hi = int(math.ceil(max(mean, running_max) + 5 * sd + 2))
    raw = {}
    for degree in range(lo, hi + 1):
        mass = (_normal_cdf((degree + 0.5 - mean) / sd)
                - _normal_cdf((degree - 0.5 - mean) / sd))
        raw[degree] = max(0.0, mass)
    floor = int(math.floor(running_max + 0.5))
    conditioned: dict[int, float] = {}
    for degree, mass in raw.items():
        target = floor if degree < floor else degree
        conditioned[target] = conditioned.get(target, 0.0) + mass
    total = sum(conditioned.values())
    return ({degree: mass / total for degree, mass in conditioned.items()}
            if total else {floor: 1.0})


@dataclass(frozen=True)
class BiasRecord:
    event_date: dt.date
    icao: str
    bucket_hour: int
    predicted_high_f: float
    label_f: float


def kalman_bias(records: list[BiasRecord]) -> tuple[float, float]:
    """Return (additive bias, predictive sd) from ordered historical residuals."""
    residuals = [record.label_f - record.predicted_high_f for record in records]
    if not residuals:
        return 0.0, 0.0
    mean = sum(residuals) / len(residuals)
    observation_var = max(0.25, sum((value - mean) ** 2 for value in residuals) / len(residuals))
    process_var = max(
        0.05,
        sum((residuals[index] - residuals[index - 1]) ** 2
            for index in range(1, len(residuals))) / max(1, 2 * (len(residuals) - 1)),
    )
    state = 0.0
    variance = observation_var
    for observation in residuals:
        variance += process_var
        gain = variance / (variance + observation_var)
        state += gain * (observation - state)
        variance = (1.0 - gain) * variance
    return state, math.sqrt(max(0.25, variance + process_var + observation_var))


class KalmanBiasArchive:
    """Memory-bounded, periodically refreshed archive of calibration records."""

    def __init__(self, history_dir: str, station_tz: dict[str, str], refresh_sec: int = 300):
        self.history_dir = Path(history_dir)
        self.station_tz = station_tz
        self.refresh_sec = refresh_sec
        self._records: list[BiasRecord] = []
        self._loaded_at = 0.0
        self._lock = threading.Lock()

    def _load(self) -> list[BiasRecord]:
        labels: dict[tuple[dt.date, str], float] = {}
        for filename in glob.glob(str(self.history_dir / "sixmax_*.csv")):
            date_text = Path(filename).stem.removeprefix("sixmax_")
            try:
                event_date = dt.date.fromisoformat(date_text)
            except ValueError:
                continue
            with open(filename, newline="") as handle:
                for row in csv.DictReader(handle):
                    try:
                        key = (event_date, row["icao"])
                        labels[key] = max(labels.get(key, float("-inf")), float(row["six_f"]))
                    except (KeyError, TypeError, ValueError):
                        continue

        # One forecast nearest to each evaluated local cutoff per station-day.
        chosen: dict[tuple[dt.date, str, int], tuple[float, float]] = {}
        for filename in glob.glob(str(self.history_dir / "forecasts_*.csv")):
            with open(filename, newline="") as handle:
                for row in csv.DictReader(handle):
                    try:
                        event_date = dt.date.fromisoformat(row["event_date"])
                        icao = row["icao"]
                        zone = ZoneInfo(self.station_tz.get(icao, "UTC"))
                        stamp = _parse_ts(row["ts_utc"])
                        predicted = float(row["predicted_high_f"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    if stamp is None:
                        continue
                    local = stamp.astimezone(zone)
                    if local.date() != event_date:
                        continue
                    bucket = _bucket_hour(local.hour + local.minute / 60.0)
                    distance = abs((local.hour + local.minute / 60.0) - bucket)
                    key = (event_date, icao, bucket)
                    if key not in chosen or distance < chosen[key][0]:
                        chosen[key] = (distance, predicted)

        records = []
        for (event_date, icao, bucket), (_, predicted) in chosen.items():
            label = labels.get((event_date, icao))
            if label is not None:
                records.append(BiasRecord(event_date, icao, bucket, predicted, label))
        return sorted(records, key=lambda record: (record.icao, record.bucket_hour, record.event_date))

    def _refresh(self) -> None:
        now = time.monotonic()
        if now - self._loaded_at < self.refresh_sec:
            return
        with self._lock:
            if now - self._loaded_at >= self.refresh_sec:
                self._records = self._load()
                self._loaded_at = now

    def estimate(self, icao: str, asof: dt.datetime, min_history_days: int = 5,
                 max_history_days: int = 30) -> dict:
        self._refresh()
        zone = ZoneInfo(self.station_tz.get(icao, "UTC"))
        local = asof.astimezone(zone)
        bucket = _bucket_hour(local.hour + local.minute / 60.0)
        history = [record for record in self._records
                   if record.icao == icao and record.bucket_hour == bucket
                   and record.event_date < local.date()]
        history = history[-max_history_days:]
        if len(history) < min_history_days:
            return {"active": False, "bias_f": 0.0, "sd_f": None,
                    "n_history_days": len(history), "bucket_hour": bucket}
        bias, sd = kalman_bias(history)
        return {"active": True, "bias_f": round(bias, 3), "sd_f": round(sd, 3),
                "n_history_days": len(history), "bucket_hour": bucket}


def apply_kalman_bias(raw: dict, estimate: dict, running_max_f: float) -> dict:
    """Return an adjusted copy whose chart, point high, band, and PMF agree."""
    if not estimate.get("active"):
        return {**raw, "model": f"{raw.get('model', 'harmonic')}+kalman-fallback",
                "kalman_bias": estimate}
    bias = float(estimate["bias_f"])
    sd = float(estimate["sd_f"])
    start = raw["line"][0][0] if raw.get("line") else raw.get("peak_time_epoch", 0.0)
    peak = raw.get("peak_time_epoch", start)
    span = max(1.0, peak - start)

    def ramp(epoch: float) -> float:
        return min(1.0, max(0.0, (epoch - start) / span))

    result = dict(raw)
    result["line"] = [[epoch, value + bias * ramp(epoch)] for epoch, value in raw.get("line", [])]
    calibrated_halfwidth = 1.96 * sd
    result["band"] = [
        [epoch,
         lo + bias * ramp(epoch) - max(0.0, calibrated_halfwidth - (hi - lo) / 2) * ramp(epoch),
         hi + bias * ramp(epoch) + max(0.0, calibrated_halfwidth - (hi - lo) / 2) * ramp(epoch)]
        for epoch, lo, hi in raw.get("band", [])
    ]
    corrected_high = max(float(running_max_f), float(raw["predicted_high"]) + bias)
    result["predicted_high"] = round(corrected_high, 1)
    result["high_ci95"] = round(calibrated_halfwidth, 1)
    result["high_dist"] = normal_pmf(corrected_high, sd, running_max_f)
    result["model"] = f"{raw.get('model', 'harmonic')}+kalman-bias"
    result["kalman_bias"] = estimate
    return result
