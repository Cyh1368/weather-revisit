#!/usr/bin/env python3
"""Regression checks for the historical forecast-model selector."""
import datetime as dt
import importlib.util
import unittest
from pathlib import Path
from unittest import mock


spec = importlib.util.spec_from_file_location("history_viz", Path(__file__).with_name("history-viz.py"))
history_viz = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(history_viz)


class HistoryVisualizerTests(unittest.TestCase):
    def test_page_exposes_both_model_choices(self):
        response = history_viz.app.test_client().get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="model"', response.data)
        self.assertIn(b'Analog only', response.data)
        self.assertIn(b'Hybrid (75% analog)', response.data)

    def test_model_views_keep_raw_and_return_coherent_kalman_view(self):
        raw = {
            "predicted_high_f": 74.0, "high_ci95_f": 1.0,
            "peak_time_epoch": 200.0, "model": "harmonic-2a",
            "line": [[100.0, 70.0], [200.0, 74.0]],
            "band": [[100.0, 69.0, 71.0], [200.0, 72.0, 76.0]],
            "high_dist": {74: 1.0},
        }
        estimate = {"active": True, "bias_f": 2.0, "sd_f": 1.5,
                    "n_history_days": 6, "bucket_hour": 12}
        before = [{"temp_f": 70.0}]
        asof = dt.datetime(2026, 7, 6, 18, tzinfo=dt.timezone.utc).timestamp()
        with mock.patch.object(history_viz.HISTORY_BIAS_ARCHIVE, "estimate", return_value=estimate):
            views = history_viz.model_views(raw, "KAUS", "2026-07-06", asof, before)
        self.assertEqual(views["harmonic"], raw)
        calibrated = views["harmonic-kalman-bias"]
        self.assertEqual(calibrated["predicted_high_f"], 76.0)
        self.assertEqual(calibrated["line"][-1][1], 76.0)
        self.assertTrue(calibrated["model"].endswith("+kalman-bias"))
        self.assertAlmostEqual(sum(calibrated["high_dist"].values()), 1.0)


if __name__ == "__main__":
    unittest.main()
