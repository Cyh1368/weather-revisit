#!/usr/bin/env python3
"""Regression checks for the fixed-threshold surfaced auto-trade rule."""
import json
import os
import tempfile
import unittest
from unittest import mock

import live_dashboard as live


def candidate_payload(*, yes_mid=0.5, yes_ask=80, yes_bid=20,
                      model=0.9, model_up=0.9, model_down=0.9):
    return {
        "now_ts": 1000,
        "surf_grid": [840, 900, 960],
        "forecast_detail": {
            "KORD": {"line": [[1000, 78.0], [1600, 80.5]]},
        },
        "ensemble": [{
            "icao": "KORD", "peak_wall_min": 900, "peak_sd_min": 60,
            "peak_temp_mean": 80.0, "peak_temp_sd": 1.0,
        }],
        "weather": {
            "KORD": {"status": "fresh", "label": "dry", "raw": None,
                     "english": "dry/clear", "age_sec": 30, "is_precip": False},
        },
        "surfaced_sweep": [{
            "ticker": "KXHIGHCHI-26OCT27-T80", "icao": "KORD", "city": "Chicago",
            "subtitle": "80-80", "floor": 80, "cap": 81, "local_min": 840,
            "pred_hi": 80.0, "obs_max": 78.0, "kalshi_p": yes_mid,
            "yes_bid": yes_bid, "yes_ask": yes_ask,
            "model_ps": [model] * 3, "model_ps_up": [model_up] * 3,
            "model_ps_down": [model_down] * 3,
        }],
    }


class AutoTradeTests(unittest.TestCase):
    def test_surface_rule_uses_fixed_thresholds_and_can_select_yes(self):
        with mock.patch.object(live, "AUTO_TRADE_MIN_ROBUST_GAP_CENTS", 8), \
             mock.patch.object(live, "AUTO_TRADE_MIN_PROFIT_CENTS", 5):
            out = live.evaluate_surface_auto_trades(candidate_payload())
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["side"], "YES")
        self.assertGreaterEqual(out[0]["robust_gap_cents"], 8)
        self.assertGreaterEqual(out[0]["max_profit_cents"], 5)
        self.assertEqual(out[0]["dollars"], live.AUTO_TRADE_DOLLARS)
        self.assertEqual(out[0]["weather"]["label"], "dry")

    def test_candidate_records_exact_forecast_input_cutoff_and_age(self):
        payload = candidate_payload()
        payload["now_ts"] = 1900  # exactly the 15-minute freshness limit
        with mock.patch.object(live, "AUTO_TRADE_MIN_ROBUST_GAP_CENTS", 8), \
             mock.patch.object(live, "AUTO_TRADE_MIN_PROFIT_CENTS", 5):
            out = live.evaluate_surface_auto_trades(payload)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["forecast_cutoff_epoch"], 1000.0)
        self.assertEqual(out[0]["forecast_input_age_sec"], 900.0)
        self.assertTrue(out[0]["forecast_input_fresh"])

    def test_stale_forecast_input_is_logged_but_never_ordered(self):
        payload = candidate_payload()
        payload["now_ts"] = 1901
        with tempfile.TemporaryDirectory() as tmp:
            ledger = os.path.join(tmp, "ledger.jsonl")
            candidates = os.path.join(tmp, "candidates.jsonl")
            with mock.patch.object(live, "AUTO_TRADE_LEDGER", ledger), \
                 mock.patch.object(live, "AUTO_TRADE_CANDIDATE_LEDGER", candidates), \
                 mock.patch.object(live, "AUTO_TRADE_REPLAY_LEDGER",
                                   os.path.join(tmp, "replays.jsonl")), \
                 mock.patch.object(live, "AUTO_TRADE_ENABLED", True), \
                 mock.patch.object(live, "AUTO_EXIT_ARMED", True), \
                 mock.patch.object(live, "build_payload", return_value=payload), \
                 mock.patch.object(live, "buy_contract") as buy:
                live.auto_buy_check()
            with open(candidates) as fh:
                snapshots = [json.loads(line) for line in fh]
        buy.assert_not_called()
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0]["forecast_input_age_sec"], 901.0)
        self.assertFalse(snapshots[0]["forecast_input_fresh"])
        self.assertFalse(snapshots[0]["active_trade_eligible"])

    def test_surface_rule_uses_11_to_18_station_local_window(self):
        for local_min, expected in ((659, 0), (660, 1), (1079, 1), (1080, 0)):
            payload = candidate_payload()
            payload["surfaced_sweep"][0]["local_min"] = local_min
            payload["ensemble"][0]["peak_wall_min"] = local_min + 120
            with mock.patch.object(live, "AUTO_TRADE_MIN_ROBUST_GAP_CENTS", 8), \
                 mock.patch.object(live, "AUTO_TRADE_MIN_PROFIT_CENTS", 5), \
                 mock.patch.object(live, "_exit_sweep_window", return_value=(0, 2000)):
                self.assertEqual(len(live.evaluate_surface_auto_trades(payload)), expected,
                                 f"unexpected result at local minute {local_min}")

    def test_observation_invalidation_is_yes_only(self):
        base = {"ticker": "T", "floor": 80, "cap": 81, "obs_max": 83.0,
                "side": "YES", "side_price": 0.2}
        self.assertEqual(len(live.evaluate_observation_invalidations({"positions": [base]})), 1)

        # NO positions have no automatic observation exit, even when the observed
        # high is currently inside the contract's YES range.
        no = {**base, "side": "NO"}
        self.assertEqual(live.evaluate_observation_invalidations({"positions": [no]}), [])
        no["obs_max"] = 80.0
        self.assertEqual(live.evaluate_observation_invalidations({"positions": [no]}), [])

    def test_surface_candidate_records_rain_without_silently_losing_context(self):
        payload = candidate_payload()
        payload["weather"]["KORD"] = {
            "status": "fresh", "label": "rain", "raw": "-RA",
            "english": "light rain", "age_sec": 20, "is_precip": True,
        }
        with mock.patch.object(live, "AUTO_TRADE_MIN_ROBUST_GAP_CENTS", 8), \
             mock.patch.object(live, "AUTO_TRADE_MIN_PROFIT_CENTS", 5):
            out = live.evaluate_surface_auto_trades(payload)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["weather"]["label"], "rain")
        self.assertTrue(out[0]["weather"]["is_precip"])

    def test_surface_rule_can_select_no_using_executable_no_cost(self):
        payload = candidate_payload(yes_mid=0.4, yes_ask=45, yes_bid=20,
                                    model=0.1, model_up=0.1, model_down=0.1)
        payload["surfaced_sweep"][0]["floor"] = 82
        payload["surfaced_sweep"][0]["cap"] = 83
        payload["surfaced_sweep"][0]["pred_hi"] = 80.0
        with mock.patch.object(live, "AUTO_TRADE_MIN_ROBUST_GAP_CENTS", 8), \
             mock.patch.object(live, "AUTO_TRADE_MIN_PROFIT_CENTS", 5):
            out = live.evaluate_surface_auto_trades(payload)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["side"], "NO")
        self.assertEqual(out[0]["quote_cents"], 80)

    def test_robust_gap_uses_worst_stress_probability_and_executable_cost(self):
        payload = candidate_payload(yes_mid=0.67, yes_ask=80, yes_bid=54,
                                    model=0.90, model_up=0.90, model_down=0.20)
        with mock.patch.object(live, "AUTO_TRADE_MIN_ROBUST_GAP_CENTS", -70), \
             mock.patch.object(live, "AUTO_TRADE_MIN_PROFIT_CENTS", 5):
            out = live.evaluate_surface_auto_trades(payload)
        self.assertEqual(len(out), 1)
        # YES cost is the ask (80¢), not the midpoint (67¢); the worst stressed
        # win probability is 20%; fee is 7% * 0.80 * 0.20 = 1.12¢.
        self.assertAlmostEqual(out[0]["robust_gap_cents"], -61.12, places=2)

    def test_profit_floor_rejects_four_cent_trade(self):
        payload = candidate_payload(yes_mid=0.95, yes_ask=95, yes_bid=94,
                                    model=0.99, model_up=0.99, model_down=0.99)
        with mock.patch.object(live, "AUTO_TRADE_MIN_PROFIT_CENTS", 5):
            self.assertEqual(live.evaluate_surface_auto_trades(payload), [])

    def test_seattle_replay_is_rejected_by_market_confidence(self):
        """The Oct-27 auto trade cost 69¢ on the held side, below the 75¢ floor."""
        payload = candidate_payload(yes_mid=0.315, yes_ask=32, yes_bid=31,
                                    model=0.0, model_up=0.0275, model_down=0.0)
        row = payload["surfaced_sweep"][0]
        row.update({"ticker": "KXHIGHTSEA-26OCT27-B56.5", "icao": "KSEA",
                    "city": "Seattle", "subtitle": "56° to 57°", "floor": 56,
                    "cap": 57, "local_min": 805, "pred_hi": 52.0,
                    "yes_bid": 31})
        payload["ensemble"] = [{"icao": "KSEA", "peak_wall_min": 880,
                                "peak_sd_min": 39, "peak_temp_mean": 53.8,
                                "peak_temp_sd": 1.3}]
        with mock.patch.object(live, "AUTO_TRADE_MIN_ROBUST_GAP_CENTS", 4):
            self.assertEqual(live.evaluate_surface_auto_trades(payload), [])

    def test_houston_trade_can_pass_four_point_gap(self):
        payload = candidate_payload(yes_mid=0.05, yes_ask=6, yes_bid=5,
                                    model=0.002, model_up=0.002, model_down=0.002)
        row = payload["surfaced_sweep"][0]
        row.update({"ticker": "KXHIGHTHOU-26OCT27-B80.5", "icao": "KHOU",
                    "city": "Houston", "subtitle": "80° to 81°", "floor": 80,
                    "cap": 81, "local_min": 840, "pred_hi": 73.4})
        payload["ensemble"] = [{"icao": "KHOU", "peak_wall_min": 905,
                                "peak_sd_min": 109, "peak_temp_mean": 78.3,
                                "peak_temp_sd": 3.3}]
        with mock.patch.object(live, "AUTO_TRADE_MIN_ROBUST_GAP_CENTS", 4), \
             mock.patch.object(live, "AUTO_TRADE_MIN_PROFIT_CENTS", 4):
            out = live.evaluate_surface_auto_trades(payload)
        self.assertEqual(len(out), 1)
        self.assertGreaterEqual(out[0]["robust_gap_cents"], 4)

    def test_directional_ensemble_agreement_ignores_level_gap(self):
        """Denver won despite an 8.5°F model/ensemble gap; both supported <59°F."""
        payload = candidate_payload(yes_mid=0.97, yes_ask=90, yes_bid=89,
                                    model=0.99, model_up=0.99, model_down=0.99)
        row = payload["surfaced_sweep"][0]
        row.update({"ticker": "KXHIGHDEN-26OCT26-T59", "icao": "KDEN",
                    "city": "Denver", "subtitle": "58° or below", "floor": None,
                    "cap": 59, "local_min": 780, "pred_hi": 48.2})
        payload["ensemble"] = [{"icao": "KDEN", "peak_wall_min": 840,
                                "peak_sd_min": 90, "peak_temp_mean": 56.7,
                                "peak_temp_sd": 2.9}]
        with mock.patch.object(live, "AUTO_TRADE_MIN_PROFIT_CENTS", 5):
            self.assertEqual(len(live.evaluate_surface_auto_trades(payload)), 1)

    def test_market_confidence_floor_rejects_74_cent_side(self):
        payload = candidate_payload(yes_mid=0.70, yes_ask=74,
                                    model=0.95, model_up=0.95, model_down=0.95)
        self.assertEqual(live.evaluate_surface_auto_trades(payload), [])

    def test_ensemble_direction_rejects_austin_like_no(self):
        payload = candidate_payload(yes_mid=0.26, yes_bid=26,
                                    model=0.05, model_up=0.05, model_down=0.05)
        row = payload["surfaced_sweep"][0]
        row.update({"ticker": "KXHIGHAUS-26OCT25-B81.5", "icao": "KAUS",
                    "city": "Austin", "subtitle": "81° to 82°", "floor": 81,
                    "cap": 82, "local_min": 798, "pred_hi": 82.6})
        payload["ensemble"] = [{"icao": "KAUS", "peak_wall_min": 870,
                                "peak_sd_min": 60, "peak_temp_mean": 80.6,
                                "peak_temp_sd": 1.7}]
        self.assertEqual(live.evaluate_surface_auto_trades(payload), [])

    def test_claims_are_persistent_and_ticker_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = os.path.join(tmp, "auto_trade_decisions.jsonl")
            with mock.patch.object(live, "AUTO_TRADE_LEDGER", ledger):
                with open(ledger, "w") as fh:
                    fh.write(json.dumps({"event": "auto_trade_claim",
                                         "ticker": "KXHIGHCHI-26OCT27-T80"}) + "\n")
                self.assertEqual(live._auto_trade_claims(), {"KXHIGHCHI-26OCT27-T80"})

    def test_confirmed_zero_fill_releases_claim_but_a_fill_does_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = os.path.join(tmp, "auto_trade_decisions.jsonl")
            rows = [
                {"event": "auto_trade_claim", "ticker": "ZERO", "icao": "KORD",
                 "event_date": "2026-10-27"},
                {"event": "auto_trade_result", "ticker": "ZERO",
                 "result": {"ok": True, "spent_dollars": 0, "fills": []}},
                {"event": "auto_trade_claim", "ticker": "FILLED", "icao": "KORD",
                 "event_date": "2026-10-27"},
                {"event": "auto_trade_result", "ticker": "FILLED",
                 "result": {"ok": True, "spent_dollars": 1, "fills": [{"filled": 1}]}},
            ]
            with open(ledger, "w") as fh:
                for row in rows:
                    fh.write(json.dumps(row) + "\n")
            with mock.patch.object(live, "AUTO_TRADE_LEDGER", ledger):
                self.assertEqual(live._auto_trade_claims(), {"FILLED"})
                self.assertEqual(live._auto_trade_claimed_location_events(),
                                 {("KORD", "2026-10-27")})

    def test_existing_position_blocks_order(self):
        payload = candidate_payload()
        payload["positions"] = [{"ticker": "KXHIGHCHI-26OCT27-T80"}]
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(live, "AUTO_TRADE_LEDGER", os.path.join(tmp, "ledger.jsonl")), \
                 mock.patch.object(live, "AUTO_TRADE_CANDIDATE_LEDGER",
                                   os.path.join(tmp, "candidates.jsonl")), \
                 mock.patch.object(live, "AUTO_TRADE_REPLAY_LEDGER",
                                   os.path.join(tmp, "replays.jsonl")), \
                 mock.patch.object(live, "AUTO_TRADE_ENABLED", True), \
                 mock.patch.object(live, "build_payload", return_value=payload), \
                 mock.patch.object(live, "buy_contract") as buy:
                live.auto_buy_check()
        buy.assert_not_called()

    def test_prior_claim_blocks_order_after_restart(self):
        payload = candidate_payload()
        with tempfile.TemporaryDirectory() as tmp:
            ledger = os.path.join(tmp, "ledger.jsonl")
            with open(ledger, "w") as fh:
                fh.write(json.dumps({"event": "auto_trade_claim",
                                     "ticker": "KXHIGHCHI-26OCT27-T80"}) + "\n")
            with mock.patch.object(live, "AUTO_TRADE_LEDGER", ledger), \
                 mock.patch.object(live, "AUTO_TRADE_CANDIDATE_LEDGER",
                                   os.path.join(tmp, "candidates.jsonl")), \
                 mock.patch.object(live, "AUTO_TRADE_REPLAY_LEDGER",
                                   os.path.join(tmp, "replays.jsonl")), \
                 mock.patch.object(live, "AUTO_TRADE_ENABLED", True), \
                 mock.patch.object(live, "AUTO_EXIT_ARMED", True), \
                 mock.patch.object(live, "build_payload", return_value=payload), \
                 mock.patch.object(live, "buy_contract") as buy:
                live.auto_buy_check()
        buy.assert_not_called()

    def test_only_one_auto_trade_per_location_event(self):
        payload = candidate_payload()
        payload["forecast_detail"] = {
            "KORD": {"line": [[1000, 78.0], [1600, 80.5]],
                     "band": [[1000, 76.0, 80.0], [1600, 78.0, 83.0]],
                     "predicted_high_f": 80.5, "high_ci95_f": 2.5,
                     "fit_inputs": [{"epoch": 900, "temp_f": 75.0, "half_width_f": 0.9}],
                     "fit_window": {"from_epoch": 900, "to_epoch": 1600,
                                    "peak_wall_min": 900, "n_obs": 1}}
        }
        second = dict(payload["surfaced_sweep"][0])
        second.update({"ticker": "KXHIGHCHI-26OCT27-B80.5"})
        payload["surfaced_sweep"].append(second)
        with tempfile.TemporaryDirectory() as tmp:
            ledger = os.path.join(tmp, "ledger.jsonl")
            candidates = os.path.join(tmp, "candidates.jsonl")
            with mock.patch.object(live, "AUTO_TRADE_LEDGER", ledger), \
                 mock.patch.object(live, "AUTO_TRADE_CANDIDATE_LEDGER", candidates), \
                 mock.patch.object(live, "AUTO_TRADE_REPLAY_LEDGER",
                                   os.path.join(tmp, "replays.jsonl")), \
                 mock.patch.object(live, "AUTO_TRADE_ENABLED", True), \
                 mock.patch.object(live, "AUTO_EXIT_ARMED", True), \
                 mock.patch.object(live, "STATE", {**live.STATE,
                     "ensemble": {"KORD": {"curve": [[1000, 78.0], [1600, 80.0]],
                                            "band": [[1000, 76.0, 80.0], [1600, 77.0, 83.0]]}}}), \
                 mock.patch.object(live, "build_payload", return_value=payload), \
                 mock.patch.object(live, "buy_contract", return_value={"ok": True}) as buy:
                live.auto_buy_check()
            with open(ledger) as fh:
                decisions = [json.loads(line) for line in fh]
            with open(candidates) as fh:
                snapshots = [json.loads(line) for line in fh]
            with open(os.path.join(tmp, "replays.jsonl")) as fh:
                replays = [json.loads(line) for line in fh]
        self.assertEqual(buy.call_count, 1)
        self.assertEqual(len(snapshots), 2)
        self.assertEqual(snapshots[0]["frozen_profit_thresholds_cents"], [5, 10, 15])
        self.assertEqual(snapshots[0]["profit_threshold_pass"],
                         {"5": True, "10": True, "15": True})
        self.assertTrue(any(r.get("reason") == "location/event auto-trade limit reached"
                            for r in decisions))
        self.assertEqual(len(replays), 1)
        self.assertEqual(replays[0]["event"], "auto_trade_replay_snapshot")
        self.assertEqual(replays[0]["replay_schema_version"], 2)
        self.assertEqual(replays[0]["model"]["surf_grid"], [840, 900, 960])
        self.assertEqual(replays[0]["model"]["forecast_at_trade"]["predicted_high_f"], 80.5)
        self.assertEqual(replays[0]["model"]["forecast_at_trade"]["band"][0], [1000, 76.0, 80.0])
        self.assertEqual(replays[0]["model"]["ensemble_uncertainty_band"][0], [1000, 76.0, 80.0])
        self.assertEqual(replays[0]["decision_as_of"]["forecast_cutoff_epoch"], 1000.0)
        self.assertEqual(replays[0]["decision_as_of"]["forecast_input_age_sec"], 0.0)
        self.assertTrue(replays[0]["decision_as_of"]["forecast_input_fresh"])
        self.assertEqual(replays[0]["market"]["quote_count"], 0)
        self.assertTrue(replays[0]["replay_id"])

    def test_shadow_ledger_records_candidate_rejected_by_live_ten_cent_floor(self):
        payload = candidate_payload(yes_mid=0.05, yes_ask=6, yes_bid=5,
                                    model=0.0, model_up=0.0, model_down=0.0)
        row = payload["surfaced_sweep"][0]
        row.update({"floor": 82, "cap": 83, "pred_hi": 80.0})
        with tempfile.TemporaryDirectory() as tmp:
            ledger = os.path.join(tmp, "ledger.jsonl")
            candidates = os.path.join(tmp, "candidates.jsonl")
            with mock.patch.object(live, "AUTO_TRADE_LEDGER", ledger), \
                 mock.patch.object(live, "AUTO_TRADE_CANDIDATE_LEDGER", candidates), \
                 mock.patch.object(live, "AUTO_TRADE_REPLAY_LEDGER",
                                   os.path.join(tmp, "replays.jsonl")), \
                 mock.patch.object(live, "AUTO_TRADE_ENABLED", True), \
                 mock.patch.object(live, "AUTO_EXIT_ARMED", True), \
                 mock.patch.object(live, "AUTO_TRADE_RESEARCH_MIN_ROBUST_GAP_CENTS", 0), \
                 mock.patch.object(live, "build_payload", return_value=payload), \
                 mock.patch.object(live, "buy_contract") as buy:
                live.auto_buy_check()
            with open(candidates) as fh:
                snapshots = [json.loads(line) for line in fh]
        buy.assert_not_called()
        self.assertEqual(len(snapshots), 1)
        self.assertFalse(snapshots[0]["active_trade_eligible"])
        self.assertEqual(snapshots[0]["profit_threshold_pass"],
                         {"5": False, "10": False, "15": False})


if __name__ == "__main__":
    unittest.main()
