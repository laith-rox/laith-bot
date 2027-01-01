import unittest
from datetime import datetime, timedelta, timezone

from market import Bar
from experimental_tv_confirmation import adx_di, bollinger, evaluate_confirmation


class ExperimentalConfirmationTests(unittest.TestCase):
    def make_bars(self, count=240):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        bars = []
        previous = 2000.0
        for i in range(count):
            # Smooth trend with a small repeating range, all 5-minute candles.
            close = previous + 0.08 + (0.12 if i % 3 == 0 else -0.03)
            opening = previous
            bars.append(Bar(start + timedelta(minutes=5 * i), opening,
                            max(opening, close) + 0.25,
                            min(opening, close) - 0.25, close))
            previous = close
        return bars

    def test_indicators_return_finite_values(self):
        bars = self.make_bars()
        from market import resample
        m15 = resample(bars, 15)
        result = adx_di(m15)
        bands = bollinger(m15)
        self.assertIsNotNone(result)
        self.assertGreaterEqual(result["adx"], 0)
        self.assertLessEqual(result["adx"], 100)
        self.assertLess(bands["lower"], bands["middle"])
        self.assertLess(bands["middle"], bands["upper"])

    def test_confirmation_is_research_label_only(self):
        result = evaluate_confirmation(self.make_bars(), "BUY")
        self.assertIn(result["label"], ("SUPPORTIVE", "NEUTRAL", "CONFLICT"))
        self.assertEqual(result["note"], "research_only_no_entry_effect")

    def test_wait_and_short_history_are_unavailable(self):
        self.assertEqual(evaluate_confirmation(self.make_bars(), "WAIT")["label"], "UNAVAILABLE")
        self.assertEqual(evaluate_confirmation(self.make_bars(30), "BUY")["label"], "UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
