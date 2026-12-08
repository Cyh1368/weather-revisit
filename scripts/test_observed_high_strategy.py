import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from observed_high_strategy import crossing, score, simulate


class ObservedHighTest(unittest.TestCase):
    def setUp(self):
        self.quote = {"ticker": "KXHIGHAUS-26NOV06-B82.5", "series": "KXHIGHAUS",
                      "event_date": "2026-11-06", "settlement_source": "The Weather Company",
                      "climate_id": "CLIAUS", "floor_strike": 82, "cap_strike": 83,
                      "status": "active", "result": "", "no_ask_c": 90, "yes_ask_c": 10}

    def test_strikes_and_liquidity(self):
        self.assertIsNone(crossing(self.quote, 84))
        self.assertEqual(crossing(self.quote, 85), ("no", 90, 1))
        self.assertEqual(crossing({**self.quote, "floor_strike": ""}, 84), ("no", 90, 1))
        self.assertEqual(crossing({**self.quote, "cap_strike": ""}, 84), ("yes", 10, 1))
        self.assertIsNone(crossing({**self.quote, "yes_bid_size": 0}, 85))

    def test_asof_confirmation_and_settlement(self):
        stamps = [f"2026-11-06T18:{m:02}:00+00:00" for m in range(5)]
        reports = [(datetime.fromisoformat(stamps[1]), datetime.fromisoformat(stamps[0]), "KAUS", 85)]
        quotes = [(t, [{**self.quote, "ts_utc": t}]) for t in stamps]
        with patch("observed_high_strategy.observations", return_value=iter(reports)), \
                patch("observed_high_strategy.snapshots", return_value=quotes):
            rows = simulate(Path("."), True)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["signal"], rows[0]["confirmation"]), (stamps[2], stamps[3]))
        self.assertEqual(score(rows, {})["scored"], 0)
        self.assertEqual(score(rows, {self.quote["ticker"]: "no"})["net_cents"], 8)
        self.assertEqual(score(rows, {self.quote["ticker"]: "yes"})["net_cents"], -92)


if __name__ == "__main__":
    unittest.main()
