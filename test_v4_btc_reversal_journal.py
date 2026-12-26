import unittest
from datetime import datetime, timezone

from v4_btc_reversal_journal import (
    record_reversal_alert, advance_reversal_observations, reversal_stats_message,
    JOURNAL_KEY, ACTIVE_KEY,
)


class Store:
    def __init__(self):
        self.data = {}
    def get(self, key, default=None):
        return self.data.get(key, default)
    def set(self, key, value):
        self.data[key] = value


class ReversalJournalTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
        self.alert = {
            "status": "WARNING", "base": "BUY", "side": "SELL", "strength": 52,
            "m15_confirmation": True, "target_low": 98000, "target_high": 98200,
            "reference_high": 100500, "reference_low": 99000, "atr15": 200,
            "bar_end": self.now.timestamp(), "bar_high": 100300,
            "bar_low": 99500, "bar_close": 99800, "h1": "BUY", "h4": "BUY",
        }
        self.assertTrue(record_reversal_alert(self.store, self.alert, self.now, "alert-1"))

    def bar(self, minutes, high, low, close, h1="BUY", h4="BUY"):
        result = dict(self.alert)
        result.update(
            bar_end=self.now.timestamp() + minutes * 60,
            bar_high=high, bar_low=low, bar_close=close, h1=h1, h4=h4,
        )
        return result

    def test_duplicate_alert_is_not_recorded(self):
        self.assertFalse(record_reversal_alert(self.store, self.alert, self.now, "alert-1"))
        self.assertEqual(len(self.store.get(JOURNAL_KEY)), 1)

    def test_target_then_both_trends_flip_confirms_reversal(self):
        next_bar = self.bar(15, 99900, 98100, 98200, "SELL", "SELL")
        self.assertEqual(advance_reversal_observations(self.store, next_bar, self.now), 1)
        item = self.store.get(JOURNAL_KEY)[0]
        self.assertEqual(item["outcome"], "REVERSAL_CONFIRMED")
        self.assertTrue(item["target_reached"])

    def test_target_reached_then_original_trend_resumes_is_pullback(self):
        next_bar = self.bar(15, 99900, 98100, 98200)
        self.assertEqual(advance_reversal_observations(self.store, next_bar, self.now), 0)
        later = self.bar(30, 100600, 99000, 100550)
        self.assertEqual(advance_reversal_observations(self.store, later, self.now), 1)
        self.assertEqual(self.store.get(JOURNAL_KEY)[0]["outcome"], "PULLBACK_ONLY")

    def test_invalidated_before_target_is_trend_resumed(self):
        next_bar = self.bar(15, 100700, 99000, 100600)
        self.assertEqual(advance_reversal_observations(self.store, next_bar, self.now), 1)
        self.assertEqual(self.store.get(JOURNAL_KEY)[0]["outcome"], "TREND_RESUMED")

    def test_missing_m15_bar_is_unverified_not_loss(self):
        next_bar = self.bar(30, 99900, 98100, 98200)
        self.assertEqual(advance_reversal_observations(self.store, next_bar, self.now), 1)
        self.assertEqual(self.store.get(JOURNAL_KEY)[0]["outcome"], "DATA_GAP_UNVERIFIED")

    def test_same_bar_target_and_invalidation_is_ambiguous(self):
        next_bar = self.bar(15, 100700, 98100, 100600)
        self.assertEqual(advance_reversal_observations(self.store, next_bar, self.now), 1)
        self.assertEqual(self.store.get(JOURNAL_KEY)[0]["outcome"], "SAME_BAR_AMBIGUOUS")

    def test_timeout_after_target_is_pullback_only(self):
        for i in range(1, 17):
            bar = self.bar(15 * i, 99900, 98100 if i == 1 else 99000, 99500)
            advance_reversal_observations(self.store, bar, self.now)
        self.assertEqual(self.store.get(JOURNAL_KEY)[0]["outcome"], "PULLBACK_ONLY")

    def test_stats_disclose_unmeasured_probability(self):
        message = reversal_stats_message(self.store)
        self.assertIn("قيد المتابعة: 1", message)
        self.assertIn("لا يمثل احتمالاً معايراً", message)


if __name__ == "__main__":
    unittest.main()
