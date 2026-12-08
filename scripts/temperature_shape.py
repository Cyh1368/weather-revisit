"""Live-safe analog temperature-path prior.

The intraday harmonic fit is deliberately local to the current day.  That makes
it responsive, but a transient residual can make its first extrapolated points
move in the wrong direction.  This module adds a separate, conservative source
of information: completed temperature paths at the same station on prior days.

It has no network or model dependency.  Every input is either a completed local
``temp5min_<LST-date>.csv`` file or an observation already available to the
live dashboard, so it is safe to call on every live refresh.
"""
from __future__ import annotations

import bisect
import csv
import datetime as dt
import math
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


MIN_PRIOR_DAYS = 3
MAX_PRIOR_DAYS = 7
MAX_LOOKBACK_DAYS = 35
SIMILARITY_START_SEC = 6 * 3600
SIMILARITY_STEP_SEC = 30 * 60
SIMILARITY_FLOOR_F2 = 1.0


def _interpolate(points: list[tuple[float, float]], epoch: float) -> float | None:
    """Linearly interpolate a chronologically ordered temperature path."""
    if not points or epoch < points[0][0] or epoch > points[-1][0]:
        return None
    at = bisect.bisect_left(points, (epoch, -float("inf")))
    lo = points[max(0, at - 1)]
    hi = points[min(at, len(points) - 1)]
    if hi[0] == lo[0]:
        return lo[1]
    return lo[1] + (hi[1] - lo[1]) * (epoch - lo[0]) / (hi[0] - lo[0])


@lru_cache(maxsize=256)
def _load_file(path_text: str, icao: str) -> tuple[tuple[float, float], ...]:
    """Read one station's archived 5-minute path once per process."""
    path = Path(path_text)
    rows: list[tuple[float, float]] = []
    try:
        with path.open(newline="") as handle:
            for row in csv.DictReader(handle):
                if row.get("icao") != icao:
                    continue
                stamp = dt.datetime.fromisoformat(row["ts_utc"].replace("Z", "+00:00"))
                rows.append((stamp.timestamp(), float(row["temp5_f"])))
    except (OSError, KeyError, TypeError, ValueError):
        return ()
    return tuple(sorted(set(rows)))


def load_prior_days(data_dir: str, icao: str, event_date: dt.date,
                    day_end_epoch: float, max_days: int = MAX_PRIOR_DAYS,
                    max_lookback_days: int = MAX_LOOKBACK_DAYS) -> list[tuple[float, list[tuple[float, float]]]]:
    """Return completed prior LST-day paths, newest first.

    ``event_date`` is compared with the filename date before reading it.  This
    is the anti-look-ahead gate: today's partial file and any future file can
    never become an analog, even if a developer runs a retrospective analysis
    against a directory containing the whole period.
    """
    root = Path(data_dir)
    candidates: list[tuple[dt.date, Path]] = []
    for path in root.glob("temp5min_*.csv"):
        try:
            date_text = path.stem.removeprefix("temp5min_")
            prior_date = dt.date.fromisoformat(date_text)
        except ValueError:
            continue
        age = (event_date - prior_date).days
        if 0 < age <= max_lookback_days:
            candidates.append((prior_date, path))
    result: list[tuple[float, list[tuple[float, float]]]] = []
    for prior_date, path in sorted(candidates, reverse=True):
        points = list(_load_file(os.fspath(path), icao))
        if len(points) < 12:
            continue
        # Every LST measurement day is exactly 86400 seconds in the live
        # convention.  The path's absolute UTC stamps can differ with DST, but
        # its phase is correctly represented by this shifted day-end epoch.
        offset_days = (event_date - prior_date).days
        result.append((day_end_epoch - 86400.0 * offset_days, points))
        if len(result) >= max_days:
            break
    return result


@dataclass(frozen=True)
class AnalogPath:
    """Similarity-weighted, current-temperature-anchored prior-day paths."""
    current_anchor_f: float
    asof_epoch: float
    day_start_epoch: float
    members: tuple[tuple[float, float, tuple[tuple[float, float], ...]], ...]

    @property
    def n_days(self) -> int:
        return len(self.members)

    def values_at(self, epoch: float) -> list[tuple[float, float]]:
        """Return (predicted temperature, weight) pairs available at ``epoch``."""
        phase = epoch - self.day_start_epoch
        values = []
        for weight, prior_start, points in self.members:
            value = _interpolate(list(points), prior_start + phase)
            anchor = _interpolate(list(points), prior_start + (self.asof_epoch - self.day_start_epoch))
            if value is not None and anchor is not None:
                values.append((self.current_anchor_f + value - anchor, weight))
        return values

    def mean_and_sd_at(self, epoch: float) -> tuple[float, float] | None:
        values = self.values_at(epoch)
        if not values:
            return None
        total = sum(weight for _, weight in values)
        mean = sum(value * weight for value, weight in values) / total
        variance = sum(weight * (value - mean) ** 2 for value, weight in values) / total
        return mean, math.sqrt(max(0.0, variance))


def build_analog_path(current_points: list[tuple[float, float]],
                      prior_days: list[tuple[float, list[tuple[float, float]]]],
                      day_end_epoch: float, asof_epoch: float | None = None,
                      min_days: int = MIN_PRIOR_DAYS) -> AnalogPath | None:
    """Build an analog ensemble using only observations at or before ``asof``.

    A candidate day is shifted vertically to today's latest observation.  Its
    weight is inverse normalized-shape MSE over today's observed morning/early
    afternoon, so a warm or cold day is still useful if its *path* matches.
    """
    current = sorted((float(t), float(v)) for t, v in current_points)
    if not current:
        return None
    asof = float(asof_epoch if asof_epoch is not None else current[-1][0])
    current = [(t, v) for t, v in current if t <= asof]
    if len(current) < 4:
        return None
    anchor = _interpolate(current, asof)
    if anchor is None:
        return None
    day_start = day_end_epoch - 86400.0
    sample_start = max(day_start + SIMILARITY_START_SEC, asof - 6 * 3600.0)
    samples = list(range(int(sample_start), int(asof) + 1, SIMILARITY_STEP_SEC))
    candidates = []
    for prior_end, raw_points in prior_days:
        points = tuple(sorted((float(t), float(v)) for t, v in raw_points))
        prior_start = prior_end - 86400.0
        prior_anchor = _interpolate(list(points), prior_start + (asof - day_start))
        if prior_anchor is None:
            continue
        squared = []
        for epoch in samples:
            actual = _interpolate(current, epoch)
            historical = _interpolate(list(points), prior_start + (epoch - day_start))
            if actual is not None and historical is not None:
                squared.append(((actual - anchor) - (historical - prior_anchor)) ** 2)
        if len(squared) < 4:
            continue
        mse = sum(squared) / len(squared)
        candidates.append((mse, prior_start, points))
    candidates.sort(key=lambda row: row[0])
    candidates = candidates[:MAX_PRIOR_DAYS]
    if len(candidates) < min_days:
        return None
    members = tuple((1.0 / (mse + SIMILARITY_FLOOR_F2), prior_start, points)
                    for mse, prior_start, points in candidates)
    return AnalogPath(anchor, asof, day_start, members)


def _normal_cdf(value: float) -> float:
    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def _normal_pmf(mean: float, sd: float, running_max_f: float) -> dict[int, float]:
    """A rounded-degree distribution conditioned on the observed maximum."""
    sd = max(0.5, float(sd))
    lo = int(math.floor(min(mean, running_max_f) - 5 * sd - 2))
    hi = int(math.ceil(max(mean, running_max_f) + 5 * sd + 2))
    masses: dict[int, float] = {}
    floor = int(math.floor(running_max_f + 0.5))
    for degree in range(lo, hi + 1):
        mass = max(0.0, (_normal_cdf((degree + 0.5 - mean) / sd)
                         - _normal_cdf((degree - 0.5 - mean) / sd)))
        target = max(floor, degree)
        masses[target] = masses.get(target, 0.0) + mass
    total = sum(masses.values())
    return {degree: mass / total for degree, mass in masses.items()} if total else {floor: 1.0}


def blend_harmonic_with_analog(raw: dict, analog: AnalogPath | None,
                               running_max_f: float, peak_end_epoch: float,
                               weight: float = 0.75) -> dict:
    """Blend a harmonic forecast with analog paths while keeping outputs coherent.

    The blend has a strict escape hatch: with fewer than three complete prior
    paths (or a zero weight), it returns the original object unchanged.  The
    analog is anchored at the latest current observation, so the visible curve
    cannot make an artificial jump at the forecast boundary.
    """
    if analog is None or not raw.get("line") or weight <= 0.0:
        return raw
    weight = min(1.0, float(weight))
    base_line = raw["line"]
    blended_line = []
    blended_band = []
    base_band = {float(t): (float(lo), float(hi)) for t, lo, hi in raw.get("band", [])}
    for epoch, value in base_line:
        epoch, value = float(epoch), float(value)
        prior = analog.mean_and_sd_at(epoch)
        if prior is None:
            blended_line.append([epoch, value])
            if epoch in base_band:
                lo, hi = base_band[epoch]
                blended_band.append([epoch, lo, hi])
            continue
        mean, analog_sd = prior
        center = (1.0 - weight) * value + weight * mean
        blended_line.append([epoch, round(center, 2)])
        if epoch in base_band:
            lo, hi = base_band[epoch]
            half = max(0.25, (hi - lo) / 2.0)
            # Analog days disagree for genuine weather reasons.  Add that
            # disagreement rather than claiming that a smooth average is certain.
            half = math.sqrt(half * half + (weight * analog_sd) ** 2)
            blended_band.append([epoch, round(center - half, 2), round(center + half, 2)])

    start = float(base_line[0][0])
    line_last = float(base_line[-1][0])
    raw_peak = float(raw.get("predicted_high", running_max_f))
    # The visible chart is intentionally short.  For the daily high, use the raw
    # peak as a neutral continuation after that chart ends, then let the analog
    # provide the only remaining path variation.  This avoids inventing a second
    # harmonic extrapolation while still checking all of the tradable afternoon.
    best_value = float(running_max_f)
    best_epoch = start
    analog_highs = []
    step = 10 * 60
    for epoch in range(int(start), int(max(start, peak_end_epoch)) + 1, step):
        prior = analog.mean_and_sd_at(float(epoch))
        if prior is None:
            continue
        analog_value, _ = prior
        raw_value = (_interpolate([(float(t), float(v)) for t, v in base_line], epoch)
                     if epoch <= line_last else raw_peak)
        if raw_value is None:
            raw_value = raw_peak
        value = (1.0 - weight) * raw_value + weight * analog_value
        analog_highs.append(analog_value)
        if value > best_value:
            best_value, best_epoch = value, float(epoch)
    if not analog_highs:
        return raw

    # Calibrate the distribution's scale to both the existing model uncertainty
    # and the spread among analog daily paths.  This is intentionally wider than
    # the point-path average whenever the historical days disagree.
    analog_peak_values = []
    for _, prior_start, points in analog.members:
        values = []
        for epoch in range(int(start), int(max(start, peak_end_epoch)) + 1, step):
            value = _interpolate(list(points), prior_start + (epoch - analog.day_start_epoch))
            anchor = _interpolate(list(points), prior_start + (analog.asof_epoch - analog.day_start_epoch))
            if value is not None and anchor is not None:
                values.append(analog.current_anchor_f + value - anchor)
        if values:
            analog_peak_values.append(max(values))
    analog_sd = (math.sqrt(sum((value - sum(analog_peak_values) / len(analog_peak_values)) ** 2
                               for value in analog_peak_values) / len(analog_peak_values))
                 if len(analog_peak_values) > 1 else 1.0)
    raw_sd = max(0.5, float(raw.get("high_ci95", 1.0)) / 1.96)
    predictive_sd = math.sqrt(raw_sd * raw_sd + (weight * analog_sd) ** 2)
    result = dict(raw)
    result.update({
        "line": blended_line,
        "band": blended_band,
        "predicted_high": round(best_value, 1),
        "high_ci95": round(1.96 * predictive_sd, 1),
        "peak_time_epoch": best_epoch,
        "peak_reached": best_epoch <= start + 1,
        "high_dist": _normal_pmf(best_value, predictive_sd, running_max_f),
        "model": f"{raw.get('model', 'harmonic')}+analog-blend",
        "analog_prior": {"active": True, "n_days": analog.n_days,
                         "weight": weight, "sd_f": round(analog_sd, 2)},
    })
    return result
