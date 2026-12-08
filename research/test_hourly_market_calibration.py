import unittest

from hourly_market_calibration import book, cell, evaluate, fit, signal


def market(day="2026-10-01", **extras):
    return {"ticker": "KXHIGHMIA-26OCT01-B83.5", "event_date": day, "event_ticker": "event",
            "status": "finalized", "result": "yes", "settlement_ts": "2026-10-02T12:00:00Z",
            **{f"{k}_{h}": v for h in (18, 19) for k, v in
               (("yes_bid", ".48"), ("yes_ask", ".50"), ("volume", "10"),
                ("missing", "0"), ("forward_fill_suspected", "0"))}, **extras}


class CalibrationTest(unittest.TestCase):
    def test_training_excludes_future_resolutions(self):
        good = market()
        model = fit([good, market("2026-11-01"), market(settlement_ts="2026-11-04T05:00:00Z")])
        self.assertEqual(model[cell(good["ticker"], .49)][0], 1)

    def test_unpriced_or_inactive_book(self):
        for modification in ({"missing_18": "1"}, {"volume_18": "0"}, {"yes_bid_18": ""},
                             {"yes_ask_18": ".70"}, {"forward_fill_suspected_18": "1"}):
            self.assertIsNone(book(market(**modification), 18))

    def test_selection_does_not_depend_on_result_or_next_quote(self):
        row = market("2026-11-02")
        model = {cell(row["ticker"], .49): (100, .20)}
        self.assertEqual(signal(row, model), signal({**row, "result": ""}, model))
        stats, _ = evaluate([row], model)
        self.assertEqual(stats["net_cents"], 47)
        stats, _ = evaluate([{**row, "yes_ask_19": ".52"}], model)
        self.assertEqual((stats["signals"], stats["confirmed"]), (1, 0))
        stats, _ = evaluate([{**row, "result": ""}], model)
        self.assertEqual((stats["confirmed"], stats["scored"]), (1, 0))


if __name__ == "__main__":
    unittest.main()
