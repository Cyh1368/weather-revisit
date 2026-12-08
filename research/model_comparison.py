#!/usr/bin/env python3
"""Walk-forward comparison of daily-high probability models.

This module deliberately does not import ``live_dashboard``.  It reads the
append-only/history artifacts and gives every model the same as-of observation
cutoff.  The default outcome is the best available local settlement proxy:
the maximum six-hour report, falling back to the maximum 5-minute observation.

Example::

    python3 research/model_comparison.py --data-root data/history \
        --output results/replays/model_comparison.csv

The output is case-level CSV, suitable for aggregating by model, station, lead
time, and weather regime without rerunning the forecasts.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import glob
import json
import math
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from forecast import fit_and_predict  # noqa: E402


STATION_TZ = {
    "KMDW": "America/Chicago", "KLAX": "America/Los_Angeles",
    "KDEN": "America/Denver", "KMIA": "America/New_York",
    "KAUS": "America/Chicago", "KPHL": "America/New_York",
    "KBOS": "America/New_York", "KDCA": "America/New_York",
    "KDFW": "America/Chicago", "KHOU": "America/Chicago",
    "KOKC": "America/Chicago", "KPHX": "America/Phoenix",
    "KLAS": "America/Los_Angeles", "KMSP": "America/Chicago",
    "KMSY": "America/Chicago", "KATL": "America/New_York",
    "KSAT": "America/Chicago", "KSEA": "America/Los_Angeles",
    "KSFO": "America/Los_Angeles",
}


def parse_ts(value: str) -> float:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def local_cutoff(event_date: str, icao: str, hour: int) -> float:
    zone = ZoneInfo(STATION_TZ.get(icao, "UTC"))
    day = dt.date.fromisoformat(event_date)
    return dt.datetime.combine(day, dt.time(hour), tzinfo=zone).timestamp()


def normal_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def normal_pmf(mean: float, sd: float, running_max: float) -> dict[int, float]:
    """Return a rounded-Fahrenheit PMF, conditioned on the running maximum."""
    sd = max(float(sd), 0.5)
    lo = int(math.floor(min(mean, running_max) - 5 * sd - 2))
    hi = int(math.ceil(max(mean, running_max) + 5 * sd + 2))
    raw: dict[int, float] = {}
    for k in range(lo, hi + 1):
        # Integer k represents the interval [k-.5, k+.5).
        mass = normal_cdf((k + 0.5 - mean) / sd) - normal_cdf((k - 0.5 - mean) / sd)
        raw[k] = max(0.0, mass)
    floor = int(round(running_max))
    # Condition on the already-observed running maximum.  All mass below the
    # integer settlement floor is transferred to that floor exactly once.
    conditioned: dict[int, float] = {}
    for k, v in raw.items():
        target = floor if k < floor else k
        conditioned[target] = conditioned.get(target, 0.0) + v
    total = sum(conditioned.values())
    return {k: v / total for k, v in conditioned.items()} if total else {int(round(running_max)): 1.0}


def normalize(pmf: dict[int, float]) -> dict[int, float]:
    total = sum(max(0.0, float(v)) for v in pmf.values())
    if total <= 0:
        raise ValueError("PMF has no positive mass")
    return {int(k): max(0.0, float(v)) / total for k, v in pmf.items()}


@dataclass
class Case:
    event_date: str
    icao: str
    asof_ts: float
    lead_hour: int
    label_f: float
    running_max_f: float
    obs: list[tuple[float, float]]
    ensemble_mean_f: float | None
    ensemble_sd_f: float | None
    harmonic_pmf: dict[int, float] | None
    harmonic_expected_f: float | None


class Archive:
    def __init__(self, root: str | os.PathLike[str]):
        self.root = Path(root)
        self.temps: dict[tuple[str, str], list[tuple[float, float]]] = {}
        self.sixmax: dict[tuple[str, str], list[float]] = {}
        self.ensemble: list[tuple[float, dict]] = []
        self._load()

    def _load(self) -> None:
        for path in sorted(self.root.glob("temp5min_*.csv")):
            event_date = path.stem.removeprefix("temp5min_")
            with path.open() as fh:
                for row in csv.DictReader(fh):
                    try:
                        key = (event_date, row["icao"])
                        self.temps.setdefault(key, []).append(
                            (parse_ts(row["ts_utc"]), float(row["temp5_f"])))
                    except (KeyError, TypeError, ValueError):
                        continue
        for path in sorted(self.root.glob("sixmax_*.csv")):
            event_date = path.stem.removeprefix("sixmax_")
            with path.open() as fh:
                for row in csv.DictReader(fh):
                    try:
                        self.sixmax.setdefault((event_date, row["icao"]), []).append(float(row["six_f"]))
                    except (KeyError, TypeError, ValueError):
                        continue
        for path in sorted(self.root.glob("ensemble_history/*.jsonl")):
            with path.open() as fh:
                for line in fh:
                    try:
                        rec = json.loads(line)
                        self.ensemble.append((parse_ts(rec["ts_utc"]), rec["ensemble"]))
                    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                        continue
        self.ensemble.sort(key=lambda x: x[0])

    def cases(self, hours: tuple[int, ...] = (10, 12, 14), min_obs: int = 6) -> list[Case]:
        cases: list[Case] = []
        for (event_date, icao), rows in sorted(self.temps.items()):
            rows.sort()
            if len(rows) < min_obs:
                continue
            six = self.sixmax.get((event_date, icao), [])
            label = max(six) if six else max(v for _, v in rows)
            for hour in hours:
                cutoff = local_cutoff(event_date, icao, hour)
                obs = [(t, v) for t, v in rows if t <= cutoff]
                if len(obs) < min_obs:
                    continue
                ens = self.ensemble_at(cutoff, icao)
                harmonic = fit_and_predict(obs, day_end_epoch=local_cutoff(
                    (dt.date.fromisoformat(event_date) + dt.timedelta(days=1)).isoformat(), icao, 0),
                    n_sims=500)
                pmf = normalize(harmonic["high_dist"]) if harmonic and harmonic.get("high_dist") else None
                cases.append(Case(
                    event_date=event_date, icao=icao, asof_ts=cutoff,
                    lead_hour=hour, label_f=float(label),
                    running_max_f=max(v for _, v in obs), obs=obs,
                    ensemble_mean_f=ens[0] if ens else None,
                    ensemble_sd_f=ens[1] if ens else None,
                    harmonic_pmf=pmf,
                    harmonic_expected_f=(float(harmonic["predicted_high"])
                                         if harmonic and harmonic.get("predicted_high") is not None else None),
                ))
        return cases

    def ensemble_at(self, asof_ts: float, icao: str) -> tuple[float, float] | None:
        best = None
        for ts, payload in self.ensemble:
            if ts > asof_ts:
                break
            station = payload.get(icao) or {}
            mean = station.get("peak_temp_mean")
            spread = station.get("peak_temp_sd")
            if isinstance(mean, (int, float)) and isinstance(spread, (int, float)):
                best = (float(mean), max(0.1, float(spread)))
        return best


class Model:
    name = "model"

    def fit(self, history: list[Case]) -> None:
        return None

    def predict(self, case: Case) -> dict[int, float]:
        raise NotImplementedError


class RunningMaxModel(Model):
    name = "running-max"

    def predict(self, case: Case) -> dict[int, float]:
        return {int(round(case.running_max_f)): 1.0}


class HarmonicModel(Model):
    name = "harmonic-current"

    def predict(self, case: Case) -> dict[int, float]:
        return case.harmonic_pmf or RunningMaxModel().predict(case)


class EMOSModel(Model):
    name = "emos-peak"

    def __init__(self) -> None:
        self.a = 0.0
        self.b = 1.0
        self.sd = 4.0

    def fit(self, history: list[Case]) -> None:
        rows = [(c.ensemble_mean_f, c.label_f) for c in history if c.ensemble_mean_f is not None]
        if len(rows) < 5:
            return
        xbar = sum(x for x, _ in rows) / len(rows)
        ybar = sum(y for _, y in rows) / len(rows)
        denom = sum((x - xbar) ** 2 for x, _ in rows)
        self.b = sum((x - xbar) * (y - ybar) for x, y in rows) / denom if denom > 1e-9 else 1.0
        self.b = min(3.0, max(-1.0, self.b))
        self.a = ybar - self.b * xbar
        residuals = [y - (self.a + self.b * x) for x, y in rows]
        self.sd = max(1.0, math.sqrt(sum(e * e for e in residuals) / max(1, len(residuals) - 2)))

    def predict(self, case: Case) -> dict[int, float]:
        if case.ensemble_mean_f is None:
            return HarmonicModel().predict(case)
        mean = self.a + self.b * case.ensemble_mean_f
        sd = self.sd
        if case.ensemble_sd_f is not None:
            # Dispersion correction: learned residual uncertainty plus a modest
            # fraction of the raw spread, without trusting uncalibrated spread.
            sd = math.sqrt(sd * sd + (0.35 * case.ensemble_sd_f) ** 2)
        return normal_pmf(mean, sd, case.running_max_f)


class NWPRegressionModel(Model):
    """Small ridge regression directly targeting the final daily high."""

    name = "nwp-ridge-high"

    def __init__(self) -> None:
        self.beta = [0.0, 1.0, 0.0, 0.0]
        self.sd = 4.0

    def fit(self, history: list[Case]) -> None:
        rows = [c for c in history if c.ensemble_mean_f is not None]
        if len(rows) < 8:
            return
        X = [[1.0, c.ensemble_mean_f / 100.0, (c.ensemble_sd_f or 0.0) / 10.0,
              c.running_max_f / 100.0] for c in rows]
        y = [c.label_f for c in rows]
        p = 4
        lam = 0.25
        A = [[sum(row[i] * row[j] for row in X) + (lam if i == j and i else 0.0)
              for j in range(p)] for i in range(p)]
        b = [sum(X[r][i] * y[r] for r in range(len(rows))) for i in range(p)]
        self.beta = _solve_linear(A, b)
        errors = [y[r] - sum(self.beta[i] * X[r][i] for i in range(p)) for r in range(len(rows))]
        self.sd = max(1.0, math.sqrt(sum(e * e for e in errors) / max(1, len(errors) - p)))

    def predict(self, case: Case) -> dict[int, float]:
        if case.ensemble_mean_f is None:
            return HarmonicModel().predict(case)
        x = [1.0, case.ensemble_mean_f / 100.0, (case.ensemble_sd_f or 0.0) / 10.0,
             case.running_max_f / 100.0]
        mean = sum(self.beta[i] * x[i] for i in range(4))
        return normal_pmf(mean, self.sd, case.running_max_f)


class KalmanBiasModel(Model):
    """Local-level Kalman correction to the harmonic daily-high forecast."""

    name = "harmonic-kalman-bias"

    def __init__(self) -> None:
        self.bias = 0.0
        self.variance = 9.0

    def fit(self, history: list[Case]) -> None:
        rows = [(c.label_f - c.harmonic_expected_f) for c in history
                if c.harmonic_expected_f is not None]
        if len(rows) < 5:
            return
        obs_var = max(0.25, sum((e - sum(rows) / len(rows)) ** 2 for e in rows) / len(rows))
        process_var = max(0.05, sum((rows[i] - rows[i - 1]) ** 2 for i in range(1, len(rows)))
                           / max(1, 2 * (len(rows) - 1)))
        state = 0.0
        variance = obs_var
        for observation in rows:
            variance += process_var
            gain = variance / (variance + obs_var)
            state += gain * (observation - state)
            variance = (1.0 - gain) * variance
        self.bias = state
        self.variance = max(0.25, variance + process_var + obs_var)

    def predict(self, case: Case) -> dict[int, float]:
        if case.harmonic_expected_f is None:
            return HarmonicModel().predict(case)
        return normal_pmf(case.harmonic_expected_f + self.bias,
                          math.sqrt(self.variance), case.running_max_f)


def _solve_linear(A: list[list[float]], b: list[float]) -> list[float]:
    """Small Gaussian elimination helper for the research-only regressions."""
    n = len(b)
    M = [A[i][:] + [b[i]] for i in range(n)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(M[r][col]))
        if abs(M[pivot][col]) < 1e-10:
            return [0.0] * n
        M[col], M[pivot] = M[pivot], M[col]
        d = M[col][col]
        M[col] = [v / d for v in M[col]]
        for r in range(n):
            if r == col:
                continue
            factor = M[r][col]
            M[r] = [M[r][j] - factor * M[col][j] for j in range(n + 1)]
    return [M[i][n] for i in range(n)]


class BlendModel(Model):
    name = "harmonic-emos-blend"

    def __init__(self) -> None:
        self.emos = EMOSModel()

    def fit(self, history: list[Case]) -> None:
        self.emos.fit(history)

    def predict(self, case: Case) -> dict[int, float]:
        a = HarmonicModel().predict(case)
        b = self.emos.predict(case)
        keys = set(a) | set(b)
        return normalize({k: 0.5 * a.get(k, 0.0) + 0.5 * b.get(k, 0.0) for k in keys})


def quantile(pmf: dict[int, float], q: float) -> int:
    total = 0.0
    for k in sorted(pmf):
        total += pmf[k]
        if total >= q:
            return k
    return max(pmf)


def scores(pmf: dict[int, float], outcome: float) -> dict[str, float]:
    pmf = normalize(pmf)
    y = int(round(outcome))
    support = range(min(min(pmf), y) - 1, max(max(pmf), y) + 2)
    cdf = 0.0
    crps = 0.0
    brier = 0.0
    for k in support:
        cdf += pmf.get(k, 0.0)
        target = 1.0 if k >= y else 0.0
        crps += (cdf - target) ** 2
        brier += (pmf.get(k, 0.0) - (1.0 if k == y else 0.0)) ** 2
    return {
        "expected_f": sum(k * p for k, p in pmf.items()),
        "mae_f": abs(sum(k * p for k, p in pmf.items()) - outcome),
        "log_score": -math.log(max(1e-12, pmf.get(y, 0.0))),
        "crps_f": crps,
        "brier_categorical": brier,
        "coverage_50": float(quantile(pmf, 0.25) <= y <= quantile(pmf, 0.75)),
        "coverage_80": float(quantile(pmf, 0.10) <= y <= quantile(pmf, 0.90)),
        "interval_width_80_f": float(quantile(pmf, 0.90) - quantile(pmf, 0.10)),
    }


def run(cases: list[Case], models: list[Model], min_train_days: int = 5) -> list[dict]:
    results: list[dict] = []
    for i, case in enumerate(cases):
        prior = [c for c in cases[:i] if c.icao == case.icao and c.lead_hour == case.lead_hour]
        if len({c.event_date for c in prior}) < min_train_days:
            continue
        for model in models:
            model.fit(prior)
            pmf = model.predict(case)
            row = {
                "event_date": case.event_date, "icao": case.icao,
                "asof_utc": dt.datetime.fromtimestamp(case.asof_ts, dt.timezone.utc).isoformat(),
                "lead_hour_local": case.lead_hour,
                "label_f": case.label_f, "running_max_f": case.running_max_f,
                "model": model.name,
            }
            row.update(scores(pmf, case.label_f))
            results.append(row)
    return results


def write_csv(rows: list[dict], path: str | os.PathLike[str]) -> None:
    if not rows:
        raise ValueError("no scored cases; reduce --min-train-days or inspect archive coverage")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fields = list(rows[0])
    with Path(path).open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-root", default="data/history")
    ap.add_argument("--output", default="results/replays/model_comparison.csv")
    ap.add_argument("--hours", default="10,12,14", help="local forecast hours")
    ap.add_argument("--min-train-days", type=int, default=5)
    args = ap.parse_args(argv)
    hours = tuple(int(x) for x in args.hours.split(",") if x.strip())
    archive = Archive(args.data_root)
    cases = archive.cases(hours=hours)
    rows = run(cases, [RunningMaxModel(), HarmonicModel(), EMOSModel(),
                       NWPRegressionModel(), KalmanBiasModel(), BlendModel()], args.min_train_days)
    write_csv(rows, args.output)
    print(f"loaded {len(cases)} cases; wrote {len(rows)} scored model/case rows to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
