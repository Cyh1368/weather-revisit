"""Regression tests for complete-ladder selection and quote confirmation."""
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ladder_strategy import complete_ladder, replay

EVENT = "KXHIGHAUS-26NOV15"
FIRST = "2026-11-15T17:00:00+00:00"
NEXT = "2026-11-15T17:01:00+00:00"
LATER = "2026-11-15T17:02:01+00:00"


def snapshot(stamp, yes=(20, 20, 20), no=(80, 80, 80)):
    specs = [
        ("T1", "0° or below", "", 1),
        ("B1.5", "1° to 2°", 1, 2),
        ("T2", "3° or above", 2, ""),
    ]
    return {"captured_at_utc": stamp, "quotes": [
        dict(event_ticker=EVENT, ticker=f"{EVENT}-{suffix}", subtitle=subtitle,
             floor_strike=floor, cap_strike=cap, series="KXHIGHAUS", climate_id="CLIAUS",
             settlement_source="The Weather Company", event_date="2026-11-15",
             status="active", is_low=0, ts_utc=stamp, yes_ask_c=yes_ask, no_ask_c=no_ask)
        for (suffix, subtitle, floor, cap), yes_ask, no_ask in zip(specs, yes, no)
    ]}


class LadderStrategyTest(unittest.TestCase):
    def run_replay(self, *snapshots, since=None):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "quotes.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in snapshots))
            return replay([path], since)

    def test_requires_exhaustive_disjoint_integer_ranges(self):
        rows = snapshot(FIRST)["quotes"]
        self.assertEqual(len(complete_ladder(rows, EVENT, FIRST)), 3)
        self.assertFalse(complete_ladder(rows[::2], EVENT, FIRST))
        self.assertFalse(complete_ladder(rows + rows[:1], EVENT, FIRST))
        rows[1].update(subtitle="0° to 2°", floor_strike=0, ticker=f"{EVENT}-B1")
        self.assertFalse(complete_ladder(rows, EVENT, FIRST))

    def test_rejects_inconsistent_strikes_and_stale_rows(self):
        for fields in ({"floor_strike": 2}, {"floor_strike": True}, {"climate_id": "CLIDAL"}, {"ts_utc": NEXT},
                       {"status": "closed"}, {"event_date": "2026-11-16"}):
            with self.subTest(fields=fields):
                rows = snapshot(FIRST)["quotes"]
                rows[1].update(fields)
                self.assertFalse(complete_ladder(rows, EVENT, FIRST))

    def test_yes_and_no_baskets_and_event_cap(self):
        for side, yes, no, payout, margin in (
            ("YES", (20, 20, 20), (80, 80, 80), 100, 31),
            ("NO", (40, 40, 40), (60, 60, 60), 200, 11),
        ):
            with self.subTest(side=side):
                report = self.run_replay(*(snapshot(t, yes, no) for t in (FIRST, NEXT, LATER)))
                self.assertEqual(report["summary"]["signals"], 1)
                self.assertEqual(report["summary"]["confirmed_baskets"], 1)
                entry, = report["entries"]
                self.assertEqual((entry["side"], entry["payout_cents"],
                                  entry["confirmed_margin_cents"]), (side, payout, margin))

    def test_next_distinct_poll_is_required_and_limit_rise_invalidates_basket(self):
        report = self.run_replay(snapshot(FIRST), snapshot(FIRST),
                                 snapshot(NEXT, yes=(21, 20, 20)), snapshot(LATER))
        entry, = report["entries"]
        self.assertEqual(entry["signal_at_utc"], NEXT)
        self.assertEqual(report["summary"]["snapshots"], 3)
        self.assertEqual(report["summary"]["rejected_confirmations"], 1)

    def test_requires_one_contract_when_ask_depth_is_available(self):
        for side, depth_field, yes, no in (
            ("YES", "yes_ask_size", (20, 20, 20), (80, 80, 80)),
            ("NO", "yes_bid_size", (40, 40, 40), (60, 60, 60)),
        ):
            with self.subTest(side=side):
                initial = snapshot(FIRST, yes, no)
                insufficient = snapshot(NEXT, yes, no)
                sufficient = snapshot(LATER, yes, no)
                insufficient["quotes"][0][depth_field] = "0.99"
                sufficient["quotes"][0][depth_field] = "1.00"
                report = self.run_replay(initial, insufficient, sufficient)
                self.assertEqual(report["summary"]["confirmed_baskets"], 0)
                self.assertEqual(report["summary"]["rejected_confirmations"], 1)
                self.assertEqual(report["pending"][0]["side"], side)

    def test_timeout_and_prospective_cutoff(self):
        report = self.run_replay(snapshot(FIRST), snapshot(LATER))
        self.assertEqual(report["summary"]["rejected_confirmations"], 1)
        self.assertEqual(report["summary"]["confirmed_baskets"], 0)
        report = self.run_replay(snapshot(FIRST), snapshot(NEXT), since=datetime.fromisoformat(NEXT))
        self.assertEqual(report["summary"]["snapshots"], 1)
        self.assertEqual(report["summary"]["pending_signals"], 1)

    def test_missing_ask_and_fee_reserve_remove_apparent_edge(self):
        report = self.run_replay(snapshot(FIRST, yes=(None, 20, 20)),
                                 snapshot(NEXT, yes=(30, 30, 35)))
        self.assertEqual(report["summary"]["signals"], 0)
        self.assertEqual(report["summary"]["best_margin_cents"]["YES"], -4)


if __name__ == "__main__":
    unittest.main()
