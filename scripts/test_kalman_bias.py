#!/usr/bin/env python3
"""Regression checks for the selectable harmonic + Kalman live forecast."""
import csv
import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import forecast_calibration as calibration
import dashboard as dash
import live_dashboard as live


class KalmanBiasTests(unittest.TestCase):
    def test_archive_uses_only_completed_prior_station_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zone = ZoneInfo("America/Chicago")
            for day, residual in enumerate((1.0, 2.0, 3.0, 4.0, 5.0), start=1):
                date = dt.date(2026, 7, day)
                with (root / f"sixmax_{date}.csv").open("w", newline="") as handle:
                    writer = csv.DictWriter(handle, fieldnames=["ts_utc", "icao", "six_c", "six_f"])
                    writer.writeheader()
                    writer.writerow({"ts_utc": "2026-07-01T18:00:00+00:00", "icao": "KAUS",
                                     "six_c": 0, "six_f": 80 + residual})
                stamp = dt.datetime.combine(date, dt.time(12), zone).astimezone(dt.timezone.utc).isoformat()
                with (root / f"forecasts_{date}.csv").open("w", newline="") as handle:
                    writer = csv.DictWriter(handle, fieldnames=["ts_utc", "icao", "event_date", "predicted_high_f"])
                    writer.writeheader()
                    writer.writerow({"ts_utc": stamp, "icao": "KAUS", "event_date": str(date),
                                     "predicted_high_f": 80})
            # This future day would radically alter the estimate if it leaked into July 6.
            future = dt.date(2026, 7, 7)
            with (root / f"sixmax_{future}.csv").open("w", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=["ts_utc", "icao", "six_c", "six_f"])
                writer.writeheader(); writer.writerow({"ts_utc": "", "icao": "KAUS", "six_c": 0, "six_f": 140})
            with (root / f"forecasts_{future}.csv").open("w", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=["ts_utc", "icao", "event_date", "predicted_high_f"])
                writer.writeheader(); writer.writerow({"ts_utc": dt.datetime.combine(future, dt.time(12), zone).astimezone(dt.timezone.utc).isoformat(), "icao": "KAUS", "event_date": str(future), "predicted_high_f": 80})

            archive = calibration.KalmanBiasArchive(str(root), {"KAUS": "America/Chicago"}, refresh_sec=3600)
            estimate = archive.estimate("KAUS", dt.datetime(2026, 7, 6, 18, tzinfo=dt.timezone.utc), min_history_days=5)
            self.assertTrue(estimate["active"])
            self.assertEqual(estimate["n_history_days"], 5)
            self.assertGreater(estimate["bias_f"], 3.0)
            self.assertLess(estimate["bias_f"], 6.0)

    def test_correction_keeps_chart_and_distribution_consistent(self):
        raw = {"predicted_high": 74.0, "high_ci95": 1.0, "peak_time_epoch": 200.0,
               "model": "harmonic-2a", "line": [[100.0, 70.0], [200.0, 74.0]],
               "band": [[100.0, 69.0, 71.0], [200.0, 72.0, 76.0]], "high_dist": {74: 1.0}}
        adjusted = calibration.apply_kalman_bias(
            raw, {"active": True, "bias_f": 2.0, "sd_f": 1.5, "n_history_days": 6,
                  "bucket_hour": 12}, running_max_f=70.0)
        self.assertEqual(adjusted["predicted_high"], 76.0)
        self.assertEqual(adjusted["line"], [[100.0, 70.0], [200.0, 76.0]])
        self.assertEqual(adjusted["band"][0], [100.0, 69.0, 71.0])
        self.assertAlmostEqual((adjusted["band"][-1][2] - adjusted["band"][-1][1]) / 2,
                               adjusted["high_ci95"], places=1)
        self.assertTrue(adjusted["model"].endswith("+kalman-bias"))
        self.assertAlmostEqual(sum(adjusted["high_dist"].values()), 1.0)
        self.assertGreaterEqual(min(adjusted["high_dist"]), 70)

    def test_dashboard_model_switch_preserves_harmonic_escape_hatch(self):
        raw = {"predicted_high": 74.0, "high_ci95": 1.0, "peak_time_epoch": 200.0,
               "model": "harmonic-2a", "line": [[100.0, 70.0], [200.0, 74.0]],
               "band": [], "high_dist": {74: 1.0}}
        asof = dt.datetime(2026, 7, 6, 18, tzinfo=dt.timezone.utc)
        with mock.patch.object(live, "FORECAST_MODEL", "harmonic"):
            self.assertIs(live.apply_selected_forecast_model(raw, "KAUS", asof, 70.0), raw)
        with mock.patch.object(live.KALMAN_BIAS_ARCHIVE, "estimate", return_value={
            "active": True, "bias_f": 1.0, "sd_f": 1.0, "n_history_days": 6, "bucket_hour": 12}), \
             mock.patch.object(live, "FORECAST_MODEL", "harmonic-kalman-bias"):
            adjusted = live.apply_selected_forecast_model(raw, "KAUS", asof, 70.0)
        self.assertEqual(adjusted["predicted_high"], 75.0)

    def test_dashboard_analog_model_uses_the_explicit_escape_hatch_without_prior(self):
        raw = {"predicted_high": 74.0, "high_ci95": 1.0, "peak_time_epoch": 200.0,
               "model": "harmonic-2a", "line": [[100.0, 70.0], [200.0, 74.0]],
               "band": [], "high_dist": {74: 1.0}}
        asof = dt.datetime(2026, 7, 6, 18, tzinfo=dt.timezone.utc)
        with mock.patch.object(live, "FORECAST_MODEL", "harmonic-analog-blend"):
            # The live model is unable to invent an analog before it has three
            # complete prior days, so it must retain the raw harmonic result.
            self.assertIs(live.apply_selected_forecast_model(raw, "KAUS", asof, 70.0), raw)

    def test_live_default_is_analog_hybrid_and_archives_raw_compatible_rows(self):
        self.assertEqual(live.FORECAST_MODEL, "harmonic-analog-blend")
        raw = {"predicted_high": 74.0, "high_ci95": 1.0, "peak_time_epoch": 200.0,
               "model": "harmonic-2a", "high_dist": {74: 1.0}}
        asof = dt.datetime(2026, 11, 1, 18, 0, tzinfo=dt.timezone.utc)
        snapshot = live.make_forecast_snapshot(
            "KAUS", "2026-11-01", asof, raw, running_max_f=70.0, n_obs=42)
        with tempfile.TemporaryDirectory() as tmp:
            live.write_forecast_snapshot_batch([snapshot], directory=tmp)
            with open(Path(tmp) / "forecasts_2026-11-01.csv", newline="") as handle:
                rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["icao"], "KAUS")
        self.assertEqual(float(rows[0]["predicted_high_f"]), 74.0)
        self.assertEqual(rows[0]["model"], "harmonic-2a")
        self.assertEqual(rows[0]["high_dist_json"], '{"74":1.0}')

    def test_dashboard_svg_accepts_the_corrected_curve_and_band(self):
        raw = {"predicted_high": 74.0, "high_ci95": 1.0, "peak_time_epoch": 200.0,
               "model": "harmonic-2a", "line": [[100.0, 70.0], [200.0, 74.0]],
               "band": [[100.0, 69.0, 71.0], [200.0, 72.0, 76.0]], "high_dist": {74: 1.0}}
        adjusted = calibration.apply_kalman_bias(
            raw, {"active": True, "bias_f": 2.0, "sd_f": 1.5, "n_history_days": 6,
                  "bucket_hour": 12}, running_max_f=70.0)
        point = (dt.datetime.fromtimestamp(100, dt.timezone.utc), 70.0)
        svg = dash.build_chart("KSEA", [point], [75], [], 70.0, 70.0,
                               fc=adjusted, now_ts=100.0)
        self.assertIn("<polygon", svg)
        self.assertIn("<polyline", svg)


if __name__ == "__main__":
    unittest.main()
