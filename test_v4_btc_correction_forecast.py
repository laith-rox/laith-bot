"""Unit tests for BTC correction depth and duration forecast."""
import unittest
from datetime import datetime, timedelta, timezone

from market import Bar
from v4_btc_correction import correction_forecast
from v4_bitcoin_signals import _reversal_message

UTC = timezone.utc


class CorrectionForecastTests(unittest.TestCase):
    def setUp(self):
        start = datetime(2026, 12, 27, 10, 0, tzinfo=UTC)
        lows = [95, 96, 94, 96, 98, 97, 93, 96, 99, 98, 91, 97, 100, 103, 106, 109, 112, 115]
        self.bars = []
        for i, low in enumerate(lows):
            close = 100 + i
            self.bars.append(Bar(
                start + timedelta(minutes=15 * i),
                close - .2, close + 1, low, close, 15,
            ))

    def test_buy_forecast_has_two_ordered_depth_scenarios_and_time_windows(self):
        result = correction_forecast("BUY", self.bars, 5)
        self.assertTrue(result["available"])
        shallow, deep = result["shallow"], result["deep"]
        self.assertGreater(shallow["price"], deep["price"])
        for scenario in (shallow, deep):
            self.assertGreaterEqual(scenario["duration_min_minutes"], 15)
            self.assertGreaterEqual(scenario["duration_max_minutes"], scenario["duration_min_minutes"])
            self.assertGreater(scenario["eta_min_epoch"], self.bars[-1].end.timestamp())
            self.assertGreaterEqual(scenario["eta_max_epoch"], scenario["eta_min_epoch"])

    def test_short_history_and_invalid_atr_are_not_forecast(self):
        self.assertFalse(correction_forecast("BUY", self.bars[:5], 5)["available"])
        self.assertFalse(correction_forecast("BUY", self.bars, 0)["available"])

    def test_reversal_message_shows_depth_and_duration_scenarios(self):
        reversal = {
            "base": "BUY", "side": "SELL", "kind": "تصحيح محتمل",
            "status": "PULLBACK", "strength": 35, "h1": "BUY", "h4": "BUY",
            "rsi5": 44, "m15_confirmation": False,
            "correction_forecast": correction_forecast("BUY", self.bars, 5),
        }
        message = _reversal_message(reversal)
        self.assertIn("السيناريو الأقرب", message)
        self.assertIn("السيناريو الأعمق", message)
        self.assertIn("المدة", message)
        self.assertIn("الانتهاء المحتمل", message)


if __name__ == "__main__":
    unittest.main()
