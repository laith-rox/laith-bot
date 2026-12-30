"""Regression tests for BTC virtual observation integrity."""
import math
import unittest
from datetime import datetime, timezone

from v4_btc_followups import (
    ACTIVE_KEY, JOURNAL_KEY, btc_stats_message, btc_daily_report_message, start_observation,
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

    def test_daily_report_splits_m15_and_m5_and_counts_tp1_as_success(self):
        store = Store()
        m15 = {"side": "BUY", "entry": 100000, "sl": 99000,
               "tp1": 101000, "tp2": 102000, "tp3": 103000}
        m5 = {"side": "SELL", "entry": 100000, "sl": 101000,
              "tp1": 99000, "tp2": 98000}
        start_observation(store, m15, NOW, lane="M15", delivery="SENT")
        start_observation(store, m5, NOW, lane="M5", delivery="SENT")
        events = store.get(JOURNAL_KEY)
        m15_signal = next(item for item in events if item.get("kind") == "SIGNAL" and item.get("lane") == "M15")
        store.set(JOURNAL_KEY, events + [{
            "kind": "CLOSE", "id": m15_signal["id"], "lane": "M15",
            "created": m15_signal["created"], "tp1_seen": True, "r_multiple": 0.0,
        }])
        message = btc_daily_report_message(store, NOW)
        self.assertIn("M15: 1 إشارة", message)
        self.assertIn("M5: 1 إشارة", message)
        self.assertIn("1 نجاح TP1", message)
        self.assertIn("1 مفتوحة", message)
        self.assertIn("متابعة نموذجية", message)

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
