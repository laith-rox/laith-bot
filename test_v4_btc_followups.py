"""Regression tests for BTC virtual observation integrity."""
import math
import unittest
from datetime import datetime, timezone

from v4_btc_followups import (
    ACTIVE_KEY, JOURNAL_KEY, btc_stats_message, start_observation,
)

UTC = timezone.utc
NOW = datetime(2026, 12, 26, 20, 0, tzinfo=UTC)


class Store:
    def __init__(self):
        self.values = {}

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value


class BTCFollowupIntegrityTests(unittest.TestCase):
    def test_valid_buy_plan_starts_observation(self):
        store = Store()
        signal = {"side": "BUY", "entry": 100000, "sl": 99000,
                  "tp1": 101000, "tp2": 102000, "tp3": 103000, "score": 7}
        self.assertTrue(start_observation(store, signal, NOW))
        self.assertEqual(store.get(ACTIVE_KEY)["side"], "BUY")
        self.assertEqual(len(store.get(JOURNAL_KEY)), 1)

    def test_invalid_or_misordered_levels_are_not_journaled(self):
        invalid = [
            {"side": "BUY", "entry": 100000, "sl": 99000, "tp1": 98000, "tp2": 102000},
            {"side": "SELL", "entry": 100000, "sl": 99000, "tp1": 98000, "tp2": 97000},
            {"side": "BUY", "entry": float("nan"), "sl": 99000, "tp1": 101000, "tp2": 102000},
            {"side": "HOLD", "entry": 100000, "sl": 99000, "tp1": 101000, "tp2": 102000},
        ]
        for signal in invalid:
            with self.subTest(signal=signal):
                store = Store()
                self.assertFalse(start_observation(store, signal, NOW))
                self.assertIsNone(store.get(ACTIVE_KEY))
                self.assertIsNone(store.get(JOURNAL_KEY))

    def test_same_side_open_observation_still_blocks_duplicate(self):
        store = Store()
        store.set(ACTIVE_KEY, {"status": "OPEN", "side": "BUY"})
        signal = {"side": "BUY", "entry": 100000, "sl": 99000,
                  "tp1": 101000, "tp2": 102000}
        self.assertFalse(start_observation(store, signal, NOW))
        self.assertEqual(store.get(ACTIVE_KEY)["side"], "BUY")
        self.assertEqual(store.get(JOURNAL_KEY), None)

    def test_opposite_signal_supersedes_open_observation_without_scoring(self):
        store = Store()
        store.set(ACTIVE_KEY, {"status": "OPEN", "side": "SELL", "entry": 100000})
        signal = {"side": "BUY", "entry": 100000, "sl": 99000,
                  "tp1": 101000, "tp2": 102000, "tp3": 103000, "score": 5}
        self.assertTrue(start_observation(store, signal, NOW))
        events = store.get(JOURNAL_KEY)
        self.assertEqual(events[0]["kind"], "CLOSE")
        self.assertEqual(events[0]["event"], "SUPERSEDED_BY_OPPOSITE_SIGNAL")
        self.assertIsNone(events[0]["r_multiple"])
        self.assertEqual(store.get(ACTIVE_KEY)["status"], "OPEN")
        self.assertEqual(store.get(ACTIVE_KEY)["side"], "BUY")

    def test_stats_exclude_boolean_nan_and_infinite_r_results(self):
        store = Store()
        store.set(JOURNAL_KEY, [
            {"kind": "CLOSE", "r_multiple": 1.5, "tp1_seen": True,
             "tp2_seen": False, "tp3_seen": False, "side": "BUY"},
            {"kind": "CLOSE", "r_multiple": math.nan},
            {"kind": "CLOSE", "r_multiple": math.inf},
            {"kind": "CLOSE", "r_multiple": True},
            {"kind": "CLOSE", "r_multiple": None},
        ])
        message = btc_stats_message(store)
        self.assertIn("نتائج قابلة للقياس: 1", message)
        self.assertIn("غير محسومة/غير مكتملة: 4", message)
        self.assertIn("100.0%", message)
        self.assertIn("متابعة افتراضية", message)


if __name__ == "__main__":
    unittest.main()
