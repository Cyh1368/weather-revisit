"""Fixture checks for the public paper feed's market and observation mapping."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from collect_strategy_inputs import collect_cycle, market_row

NOW = datetime(2026, 12, 8, 2, 18, tzinfo=timezone.utc)
MARKET = {
    "ticker": "KXHIGHAUS-26DEC08-T63", "event_ticker": "KXHIGHAUS-26DEC08",
    "floor_strike": 63, "cap_strike": None, "yes_sub_title": "64° or above",
    "rules_primary": "Austin (CLIAUS) exceeds 63° according to The Weather Company.",
    "market_type": "binary", "status": "active", "result": "",
    "yes_ask_dollars": "0.4760", "no_ask_dollars": "0.5310",
    "yes_ask_size_fp": "3.12", "yes_bid_size_fp": "0.00",
}


class PaperInputTest(unittest.TestCase):
    def test_maps_public_currency_and_depth(self):
        row = market_row(MARKET, "KAUS", "KXHIGHAUS")
        self.assertEqual(row["event_date"], "2026-12-08")
        self.assertEqual(row["yes_ask_c"], 47.6)
        self.assertEqual(row["yes_ask_size"], 3.12)
        self.assertEqual(row["yes_bid_size"], 0)

    def test_unverified_markets_do_not_become_strategy_quotes(self):
        for update in (
            {"rules_primary": "Austin (CLIAUS) uses the National Weather Service."},
            {"rules_primary": "Dallas (CLIDAL) according to The Weather Company."},
            {"event_ticker": "KXHIGHAUS-26DEC32"},
            {"yes_sub_title": "63° or above"},
            {"floor_strike": 64},
            {"status": "closed"},
        ):
            with self.subTest(update=update):
                self.assertIsNone(market_row({**MARKET, **update}, "KAUS", "KXHIGHAUS"))

    @patch("collect_strategy_inputs.ICAO_TO_SERIES", {"KAUS": "KXHIGHAUS"})
    @patch("collect_strategy_inputs.utc_now", return_value=NOW)
    @patch("collect_strategy_inputs.fetch_series", return_value=([], "no markets"))
    @patch("collect_strategy_inputs.fetch_hourly")
    def test_retains_metars_and_records_empty_poll_on_quote_failure(self, metar, markets, clock):
        metar.return_value = {"KAUS": [(NOW.timestamp() - 60, 47.6),
                                     (NOW.timestamp() - 6000, 46),
                                     (NOW.timestamp() + 60, 48)]}
        with TemporaryDirectory() as work, ThreadPoolExecutor(1) as pool:
            directory = Path(work)
            summary = collect_cycle(directory, pool)
            snapshot = json.loads(next(directory.glob("kalshi_quotes_history/*")).read_text())
            obs = json.loads(next(directory.glob("metar_history/*")).read_text())
        self.assertEqual(summary["problems"], {"KXHIGHAUS": "no markets"})
        self.assertEqual(snapshot["quotes"], [])
        self.assertEqual(obs["temp_f"], 47.6)
        self.assertEqual(obs["fetched_at_utc"], NOW.isoformat())
        self.assertEqual(obs["ts_utc"], "2026-12-08T02:17:00+00:00")

    @patch("collect_strategy_inputs.ICAO_TO_SERIES", {"KAUS": "KXHIGHAUS"})
    @patch("collect_strategy_inputs.fetch_hourly", return_value={})
    @patch("collect_strategy_inputs.fetch_series")
    @patch("collect_strategy_inputs.utc_now")
    def test_drops_stale_series_and_overdue_poll(self, clock, markets, metar):
        row = market_row(MARKET, "KAUS", "KXHIGHAUS")
        row["quote_requested_at_utc"] = NOW.isoformat()
        markets.return_value = ([row], None)
        for elapsed, problem in ((14, None), (16, "KXHIGHAUS"), (26, "quotes")):
            with self.subTest(elapsed=elapsed):
                clock.side_effect = [NOW, NOW, NOW + timedelta(seconds=elapsed)]
                with TemporaryDirectory() as work, ThreadPoolExecutor(1) as pool:
                    summary = collect_cycle(Path(work), pool)
                if problem is None:
                    self.assertEqual(summary["quotes"], 1)
                else:
                    self.assertEqual(summary["quotes"], 0)
                    self.assertIn(problem, summary["problems"])


if __name__ == "__main__":
    unittest.main()
