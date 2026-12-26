"""Offline tests for BTC market regime classification."""
import unittest
from datetime import datetime, timedelta, timezone

from market import Bar
from v4_btc_regime import classify_market_regime

UTC = timezone.utc


def make_bars(minutes, count, close_fn, spread=30):
    start = datetime(2026, 12, 1, tzinfo=UTC)
    bars = []
    for i in range(count):
        close = float(close_fn(i))
        bars.append(Bar(
            start + timedelta(minutes=minutes * i),
            close - 5, close + spread, close - spread, close, minutes,
        ))
    return bars


class BTCRegimeTests(unittest.TestCase):
    def test_aligned_directional_market_is_trending(self):
        h1 = make_bars(60, 120, lambda i: 100000 + i * 180, 45)
        h4 = make_bars(240, 120, lambda i: 100000 + i * 720, 180)
        result = classify_market_regime(h1, h4)
        self.assertEqual(result["key"], "TRENDING_UP")
        self.assertEqual(result["bias"], "BUY")

    def test_flat_choppy_market_is_range(self):
        h1 = make_bars(60, 120, lambda i: 100000 + (i % 4 - 2) * 3, 20)
        h4 = make_bars(240, 120, lambda i: 100000 + (i % 4 - 2) * 12, 80)
        result = classify_market_regime(h1, h4)
        self.assertEqual(result["key"], "RANGE")
        self.assertEqual(result["bias"], "WAIT")

    def test_extreme_hourly_range_is_high_volatility(self):
        h1 = make_bars(60, 120, lambda i: 100000 + i * 10, 1400)
        h4 = make_bars(240, 120, lambda i: 100000 + i * 40, 5600)
        result = classify_market_regime(h1, h4)
        self.assertEqual(result["key"], "HIGH_VOLATILITY")
        self.assertEqual(result["bias"], "WAIT")

    def test_short_history_is_unavailable_not_guessed(self):
        h1 = make_bars(60, 20, lambda i: 100000 + i, 10)
        result = classify_market_regime(h1, h1)
        self.assertEqual(result["key"], "UNAVAILABLE")
        self.assertIsNone(result["efficiency"])


if __name__ == "__main__":
    unittest.main()
