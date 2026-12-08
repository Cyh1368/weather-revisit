#!/usr/bin/env python3
"""Checks for Kalshi rule provenance and the public NWS CLI proxy."""
import datetime
import unittest
from unittest import mock

import fetch_nws_cli
import live_dashboard as live


class SettlementSourceTests(unittest.TestCase):
    def test_kalshi_rule_exposes_source_and_climate_code(self):
        rule = {"rules_primary": "If Chicago (CLIMDW) is below 70 according to "
                                 "The Weather Company, then Yes."}
        self.assertEqual(live._market_settlement_rule(rule),
                         ("The Weather Company", "CLIMDW"))
        self.assertEqual(live._market_settlement_rule({}), ("unverified", None))

    def test_cli_product_needs_matching_site_and_distinguishes_full_day(self):
        sample = {
            "id": "sample", "issuanceTime": "2026-10-25T06:39:00+00:00",
            "productText": "CLIMDW\n...THE CHICAGO-MIDWAY CLIMATE SUMMARY FOR OCTOBER 24 2026...\n"
                           "TEMPERATURE (F)\n YESTERDAY\n  MAXIMUM         70   2:30 PM\n"
                           "PRECIPITATION (IN)\n",
        }
        report = fetch_nws_cli.parse_product(sample, "CLIMDW")
        self.assertEqual((report["date"], report["high_f"], report["coverage"]),
                         ("2026-10-24", 70, "full_day"))
        self.assertIsNone(fetch_nws_cli.parse_product(sample, "CLIORD"))
        sample["productText"] = sample["productText"].replace("YESTERDAY", "TODAY")
        self.assertEqual(fetch_nws_cli.parse_product(sample, "CLIMDW")["coverage"], "partial")

    def test_current_event_shows_rule_and_proxy_without_hard_floor(self):
        now = datetime.datetime(2026, 10, 25, 15, tzinfo=datetime.timezone.utc)
        price = {"ticker": "KXHIGHCHI-26OCT25-T70", "series": "KXHIGHCHI",
                 "event_date": "2026-10-25", "settlement_source": "The Weather Company",
                 "climate_id": "CLIMDW", "is_low": 0, "cap_strike": 70,
                 "floor_strike": "", "subtitle": "69 or below"}
        prior = {"date": "2026-10-24", "high_f": 70, "coverage": "full_day",
                 "url": "https://api.weather.gov/products/sample", "fetched_at": now.timestamp() - 60}
        with live.LOCK:
            old_prices, old_cli = live.STATE["prices"], live.STATE["nws_cli"]
            live.STATE["prices"] = [price]
            live.STATE["nws_cli"] = {"CLIMDW": {"2026-10-24": prior}}
        try:
            with mock.patch.object(live.dash, "build_model_markets", return_value=[]) as build:
                payload = live.build_payload(now=now)
            row = next(r for r in payload["settlement_sources"] if r["icao"] == "KMDW")
            self.assertEqual((row["source"], row["climate_id"]),
                             ("The Weather Company", "CLIMDW"))
            self.assertEqual(row["nws_cli_previous"]["high_f"], 70)
            self.assertEqual(build.call_args.kwargs["floors"], {})
        finally:
            with live.LOCK:
                live.STATE["prices"], live.STATE["nws_cli"] = old_prices, old_cli

    def test_cli_refresh_uses_rule_code_and_keeps_report_date(self):
        price = {"settlement_source": "The Weather Company", "climate_id": "CLIMDW"}
        prior_day = (datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=1)).isoformat()
        report = {"date": prior_day, "high_f": 70, "coverage": "full_day"}
        with live.LOCK:
            old_prices, old_cli = live.STATE["prices"], live.STATE["nws_cli"]
            old_timestamp, old_errors = live.STATE["last_nws_cli"], live.STATE["errors"]
            live.STATE["prices"], live.STATE["nws_cli"] = [price], {}
        try:
            with mock.patch.object(live, "backup_nws_cli"), mock.patch.object(live.fetch_nws_cli, "fetch_recent",
                                   return_value={prior_day: report}) as fetch:
                self.assertTrue(live.refresh_nws_cli())
            fetch.assert_called_once_with("CLIMDW", max_products=6)
            self.assertEqual(live.STATE["nws_cli"]["CLIMDW"][prior_day]["high_f"], 70)
        finally:
            with live.LOCK:
                live.STATE["prices"], live.STATE["nws_cli"] = old_prices, old_cli
                live.STATE["last_nws_cli"], live.STATE["errors"] = old_timestamp, old_errors

    def test_positions_only_include_current_event_dates(self):
        now = datetime.datetime(2026, 10, 27, 15, tzinfo=datetime.timezone.utc)
        old_position = {"ticker": "KXHIGHCHI-26OCT26-T70", "fp": -1.0,
                        "exposure": 0.50, "traded": 0.50, "realized_pnl": 0.0,
                        "fees": 0.0}
        today_position = {"ticker": "KXHIGHCHI-26OCT27-T70", "fp": -1.0,
                          "exposure": 0.50, "traded": 0.50, "realized_pnl": 0.0,
                          "fees": 0.0}
        with live.LOCK:
            old_positions, old_prices = live.STATE["positions"], live.STATE["prices"]
            live.STATE["positions"] = [old_position, today_position]
            live.STATE["prices"] = []
        try:
            with mock.patch.object(live.dash, "build_model_markets", return_value=[]):
                payload = live.build_payload(now=now)
            self.assertEqual([p["ticker"] for p in payload["positions"]],
                             [today_position["ticker"]])
        finally:
            with live.LOCK:
                live.STATE["positions"], live.STATE["prices"] = old_positions, old_prices


if __name__ == "__main__":
    unittest.main()
