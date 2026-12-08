import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from market_weather_update import (
    Observation, day_block_intervals, eligible_events, evaluate, fit, linear_predictor, load_model,
    logit, save_model, sigmoid, training_observations,
)


def observation(ticker="sample", day="2026-09-28", result="yes",
                status="finalized", settlement_ts="2026-09-29T12:00:00Z", midpoint=.75):
    row = dict(ticker=ticker, event_date=day, result=result, status=status, settlement_ts=settlement_ts)
    return Observation(row, (midpoint-.01, midpoint+.01), midpoint,
                       (1, logit(midpoint), .25, .1))


class MarketWeatherUpdateTest(unittest.TestCase):
    def test_balanced_labels_leave_fixed_market_offset_at_its_midpoint(self):
        observations = [observation(result=result) for result in ("yes", "yes", "yes", "no")]
        coefficients = fit(observations)
        for coefficient in coefficients:
            self.assertAlmostEqual(coefficient, 0)
        self.assertAlmostEqual(sigmoid(linear_predictor(observations[0], coefficients)), .75)

    def test_training_excludes_other_dates_late_labels_and_open_markets(self):
        expected = observation()
        events = {
            "sep": ("2026-09-28", [expected, observation(status="active"),
                    observation(settlement_ts="2026-10-01T19:00:00Z")]),
            "sep30": ("2026-09-30", [observation(day="2026-09-30")]),
            "oct": ("2026-10-01", [observation(day="2026-10-01")]),
        }
        self.assertEqual(training_observations(events), [expected])

    def test_requires_both_quotes_and_weather_no_later_than_17_utc(self):
        event, day = "KXHIGHAUS-26OCT01", "2026-10-01"
        ladder = []
        for suffix in ("T60", "B60.5", "T61"):
            row = dict(ticker=f"{event}-{suffix}", station="KAUS", event_date=day, event_ticker=event)
            for hour in (18, 19):
                row.update({f"missing_{hour}": "0", f"forward_fill_suspected_{hour}": "0",
                            f"yes_bid_{hour}": ".48", f"yes_ask_{hour}": ".52", f"volume_{hour}": "1"})
            ladder.append(row)
        ladder[2]["volume_18"] = "0"
        weather = {("KAUS", day): {
            datetime(2026, 10, 1, 16, 55, tzinfo=timezone.utc): 60.,
            datetime(2026, 10, 1, 17, 1, tzinfo=timezone.utc): 90.,
        }}
        observations = eligible_events(ladder, weather, {"KAUS": {"2026-09-14": 0.}})[event][1]
        self.assertEqual(len(observations), 2)
        self.assertEqual([obs.features[-1] for obs in observations], [-.5, .5])

    def test_training_weather_feature_excludes_own_eventual_high(self):
        day, event = "2026-09-28", "KXHIGHAUS-26SEP28"
        common = dict(station="KAUS", event_date=day, event_ticker=event)
        for hour in (18, 19):
            common.update({f"missing_{hour}": "0", f"forward_fill_suspected_{hour}": "0",
                           f"yes_bid_{hour}": ".48", f"yes_ask_{hour}": ".52", f"volume_{hour}": "1"})
        ladder = [{**common, "ticker": f"{event}-{suffix}"} for suffix in ("T60", "B60.5", "T61")]
        weather = {("KAUS", day): {datetime(2026, 9, 28, 16, 55, tzinfo=timezone.utc): 60.}}
        rises = {"KAUS": {"2026-09-27": 0., day: 30.}}
        observations = eligible_events(ladder, weather, rises)[event][1]
        self.assertEqual([obs.features[-1] for obs in observations], [-.5, .5, -.5])

    def test_paper_and_scored_modes_choose_same_single_contract(self):
        day = "2026-10-01"
        events = {"event": (day, [observation("b", day), observation("a", day, result="no")])}
        scored, trades = evaluate(events, [1.5, 0, 0, 0], day, day)
        paper, signals = evaluate(events, [1.5, 0, 0, 0], day, day, paper=True)
        self.assertEqual(scored["scored_trades"], 1)
        self.assertEqual(paper["signals"], 1)
        self.assertEqual(trades[0]["ticker"], "a")
        self.assertEqual(signals[0]["ticker"], "a")
        self.assertLess(trades[0]["net_cents"], 0)
        self.assertNotIn("net_cents", signals[0])

    def test_identical_daily_losses_have_degenerate_return_interval(self):
        days = [[1, .2, .3, .4, .5, 1, -45, 45]] * 6
        intervals = day_block_intervals(days)
        self.assertEqual(intervals["mean_net_cents_per_trade"], [-45., -45.])
        self.assertEqual(intervals["return_on_modeled_spend"], [-1., -1.])

    def test_saved_model_round_trip_and_invalid_coefficient_rejection(self):
        coefficients = [.1, .2, .3, .4]
        rises = {"KAUS": {"2026-09-27": 1.}}
        counts = {"KAUS": 5}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.json"
            save_model(path, coefficients, rises, counts)
            self.assertEqual(load_model(path), (coefficients, rises, counts))
            data = json.loads(path.read_text())
            for invalid in ([.1, .2], [.1, .2, .3, float("inf")]):
                data["coefficients"] = invalid
                path.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, "four finite"):
                    load_model(path)


if __name__ == "__main__":
    unittest.main()
