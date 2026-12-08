import csv
import datetime as dt
import tempfile
import unittest
from pathlib import Path

import temperature_shape as shape


class TemperatureShapeTests(unittest.TestCase):
    def test_loader_excludes_current_and_future_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for date, temp in (("2026-11-02", 60), ("2026-11-03", 61),
                               ("2026-11-04", 99), ("2026-11-05", 99)):
                with (root / f"temp5min_{date}.csv").open("w", newline="") as handle:
                    writer = csv.DictWriter(handle, fieldnames=["ts_utc", "icao", "temp5_f"])
                    writer.writeheader()
                    for hour in range(12):
                        writer.writerow({"ts_utc": f"{date}T{hour:02d}:00:00+00:00",
                                         "icao": "KTEST", "temp5_f": temp})
            end = dt.datetime(2026, 11, 5, tzinfo=dt.timezone.utc).timestamp()
            days = shape.load_prior_days(tmp, "KTEST", dt.date(2026, 11, 4), end)
            self.assertEqual(len(days), 2)
            self.assertTrue(all(max(value for _, value in rows) < 90 for _, rows in days))

    def test_analog_is_anchored_and_corrects_a_nonphysical_initial_drop(self):
        day_start = 1_000_000.0
        day_end = day_start + 86400.0
        asof = day_start + 12 * 3600.0
        current = [(day_start + hour * 1800, 50 + hour * 0.5) for hour in range(12, 25)]
        prior_days = []
        for days_ago in (1, 2, 3):
            prior_start = day_start - days_ago * 86400.0
            # Matching recent rise, followed by another 3°F rise.
            prior_days.append((prior_start + 86400.0,
                               [(prior_start + hour * 1800, 50 + hour * 0.5)
                                for hour in range(12, 31)]))
        analog = shape.build_analog_path(current, prior_days, day_end, asof_epoch=asof)
        self.assertIsNotNone(analog)
        self.assertAlmostEqual(analog.mean_and_sd_at(asof)[0], current[-1][1])
        raw = {"model": "harmonic-2a", "predicted_high": 51.0, "high_ci95": 1.0,
               "peak_time_epoch": asof + 3 * 3600,
               "line": [[asof, 50.0], [asof + 1800, 48.0], [asof + 3600, 48.0]],
               "band": [[asof, 49.0, 51.0], [asof + 1800, 47.0, 49.0],
                        [asof + 3600, 47.0, 49.0]]}
        blended = shape.blend_harmonic_with_analog(raw, analog, 50.0, asof + 4 * 3600)
        self.assertTrue(blended["model"].endswith("+analog-blend"))
        self.assertGreater(blended["line"][1][1], raw["line"][1][1])
        self.assertAlmostEqual(sum(blended["high_dist"].values()), 1.0)
        self.assertGreaterEqual(min(blended["high_dist"]), 50)

    def test_insufficient_prior_days_preserves_harmonic_object(self):
        raw = {"line": [[10.0, 70.0]], "predicted_high": 72.0}
        self.assertIs(shape.blend_harmonic_with_analog(raw, None, 70.0, 20.0), raw)


if __name__ == "__main__":
    unittest.main()
