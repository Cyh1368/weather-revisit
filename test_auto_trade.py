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
        "surf_grid": [840, 900, 960],
        "ensemble": [{
            "icao": "KORD", "peak_wall_min": 900, "peak_sd_min": 60,
            "peak_temp_mean": 80.0, "peak_temp_sd": 1.0,
        }],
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

    def test_existing_position_blocks_order(self):
        payload = candidate_payload()
        payload["positions"] = [{"ticker": "KXHIGHCHI-26OCT27-T80"}]
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(live, "AUTO_TRADE_LEDGER", os.path.join(tmp, "ledger.jsonl")), \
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
                 mock.patch.object(live, "AUTO_TRADE_ENABLED", True), \
                 mock.patch.object(live, "AUTO_EXIT_ARMED", True), \
                 mock.patch.object(live, "build_payload", return_value=payload), \
                 mock.patch.object(live, "buy_contract") as buy:
                live.auto_buy_check()
        buy.assert_not_called()


if __name__ == "__main__":
    unittest.main()
