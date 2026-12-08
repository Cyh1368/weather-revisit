import math
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from research.model_comparison import (
    Case, EMOSModel, normal_pmf, scores, run,
)


class ModelComparisonTests(unittest.TestCase):
    def test_normal_pmf_is_normalized_and_respects_running_max(self):
        pmf = normal_pmf(70.0, 2.0, 72.0)
        self.assertAlmostEqual(sum(pmf.values()), 1.0)
        self.assertEqual(min(pmf), 72)

    def test_scores_are_finite(self):
        result = scores({70: 0.25, 71: 0.5, 72: 0.25}, 71)
        self.assertTrue(all(math.isfinite(v) for v in result.values()))
        self.assertEqual(result["mae_f"], 0.0)

    def test_walk_forward_does_not_score_before_training_window(self):
        cases = []
        for day in range(8):
            cases.append(Case(
                event_date=f"2026-07-{day + 1:02d}", icao="KATL",
                asof_ts=float(day), lead_hour=12, label_f=80 + day,
                running_max_f=78 + day, obs=[(float(day), 78 + day)],
                ensemble_mean_f=80 + day, ensemble_sd_f=2.0,
                harmonic_pmf={78 + day: 0.5, 80 + day: 0.5},
                harmonic_expected_f=79 + day,
            ))
        rows = run(cases, [EMOSModel()], min_train_days=5)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["event_date"], "2026-07-06")


if __name__ == "__main__":
    unittest.main()
