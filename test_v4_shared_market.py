from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock, patch

from market import Bar, DataError, _QUOTA_LOCK
import market as market_module
from v4_shared_market import SharedV4Market, closed_bar_reference

UTC = timezone.utc


class V4SharedMarketTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 9, 17, 12, 0, 12, tzinfo=UTC)
        self.bars = [
            Bar(
                datetime(2026, 9, 17, 11, 55, tzinfo=UTC),
                4300.0,
                4303.0,
                4299.0,
                4302.0,
                5,
            )
        ]
        self.current = Bar(
            datetime(2026, 9, 17, 12, 0, tzinfo=UTC),
            4302.2,
            4303.4,
            4301.8,
            4302.9,
            5,
        )

    def tearDown(self):
        with _QUOTA_LOCK:
            market_module._QUOTA_BLOCK_UNTIL = 0.0

    def test_daily_quota_breaker_blocks_followup_v4_requests(self):
        market = SharedV4Market("dummy")
        response = Mock()
        response.status_code = 429
        response.headers = {"api-credits-used": "802", "api-credits-left": "0"}
        response.json.return_value = {"code": 429, "status": "error", "message": "daily API credits exhausted"}
        market.session.get = Mock(return_value=response)
        with self.assertRaisesRegex(DataError, "market_daily_quota_reached"):
            market.fetch(self.now)
        with self.assertRaisesRegex(DataError, "market_daily_quota_reached"):
            market.fetch(self.now + timedelta(minutes=5))
        self.assertEqual(market.session.get.call_count, 1)

    def test_minute_quota_429_does_not_activate_daily_breaker(self):
        market = SharedV4Market("dummy")
        response = Mock()
        response.status_code = 429
        response.headers = {"api-credits-used": "10", "api-credits-left": "0"}
        response.json.return_value = {
            "code": 429,
            "status": "error",
            "message": "You have run out of API credits for the current minute. Wait for the next minute.",
        }
        market.session.get = Mock(return_value=response)
        with self.assertRaisesRegex(DataError, "market_http_429"):
            market.fetch(self.now)
        self.assertFalse(market_module._quota_blocked())
        with self.assertRaisesRegex(DataError, "market_http_429"):
            market.fetch(self.now + timedelta(minutes=1))
        self.assertEqual(market.session.get.call_count, 2)

    def test_same_five_minute_slot_reuses_one_provider_fetch(self):
        market = SharedV4Market("dummy")
        with patch.object(market, "_fetch_provider_snapshot", return_value=(self.bars, self.current)) as provider_fetch:
            first = market.fetch(self.now)
            second = market.fetch(self.now + timedelta(seconds=30))
        self.assertEqual(first, self.bars)
        self.assertEqual(second, self.bars)
        self.assertEqual(provider_fetch.call_count, 1)
        self.assertEqual(market.provider_fetches, 1)
        self.assertEqual(market.cache_hits, 1)

    def test_cached_forming_bar_keeps_original_observation_time(self):
        market = SharedV4Market("dummy")
        market._store_snapshot(self.now, self.bars, self.current)
        reference = market.current_candle_reference(self.now + timedelta(seconds=70))
        self.assertEqual(reference["time"], self.now.timestamp())
        self.assertEqual(reference["observed_at"], self.now.timestamp())

    def test_old_cached_forming_bar_requires_new_quote(self):
        market = SharedV4Market("dummy")
        market._store_snapshot(self.now, self.bars, self.current)
        with patch.object(market, "_quote_slot_reference", return_value={"price": 4305}) as quote:
            reference = market.current_candle_reference(self.now + timedelta(seconds=91))
        self.assertEqual(reference["price"], 4305)
        quote.assert_called_once()

    def test_new_five_minute_slot_fetches_once_again(self):
        market = SharedV4Market("dummy")
        next_current = Bar(
            datetime(2026, 9, 17, 12, 5, tzinfo=UTC),
            4303.0, 4304.0, 4302.0, 4303.5, 5,
        )
        with patch.object(
            market,
            "_fetch_provider_snapshot",
            side_effect=[(self.bars, self.current), (self.bars, next_current)],
        ) as provider_fetch:
            market.fetch(self.now)
            market.fetch(self.now + timedelta(minutes=5))
        self.assertEqual(provider_fetch.call_count, 2)
        self.assertEqual(market.provider_fetches, 2)

    def test_quick_reference_uses_latest_closed_bar_for_monitoring(self):
        reference = closed_bar_reference(self.bars, self.now)
        self.assertEqual(reference["price"], 4302.0)
        self.assertTrue(reference["shared_candle_reference"])
        self.assertFalse(reference["delayed_reference"])
        self.assertIn("V4", reference["source"])

    def test_current_candle_reference_matches_slot_and_uses_live_observed_price(self):
        market = SharedV4Market("dummy")
        with patch.object(market, "_fetch_provider_snapshot", return_value=(self.bars, self.current)):
            market.fetch(self.now)
            reference = market.current_candle_reference(self.now)
        self.assertEqual(reference["price"], 4302.9)
        self.assertEqual(reference["candle_open"], 4302.2)
        self.assertEqual(reference["candle_start"], self.current.start.timestamp())
        self.assertEqual(reference["entry_delay_seconds"], 12.0)
        self.assertTrue(reference["current_five_minute_candle"])
        self.assertTrue(reference["timing_aligned"])
        self.assertFalse(reference["candle_open_estimated"])

    def test_current_candle_reference_accepts_late_fresh_entry(self):
        market = SharedV4Market("dummy")
        with patch.object(market, "_fetch_provider_snapshot", return_value=(self.bars, self.current)):
            market.fetch(self.now)
            reference = market.current_candle_reference(self.now + timedelta(seconds=70))
        self.assertTrue(reference["current_five_minute_candle"])
        self.assertTrue(reference["timing_aligned"])

    def test_missing_current_candle_does_not_repeat_time_series_in_same_slot(self):
        market = SharedV4Market("dummy")
        quote_stamp = self.now.timestamp() - 2
        with patch.object(market, "_fetch_provider_snapshot", return_value=(self.bars, None)) as provider_fetch, \
             patch.object(market, "_quote_slot_reference", side_effect=DataError("market_quote_unavailable")), \
             patch.object(market, "quote", return_value={"price": 4302.7, "time": quote_stamp, "source": "Twelve Data"}):
            market.fetch(self.now)
            reference = market.current_candle_reference(self.now)
        self.assertEqual(provider_fetch.call_count, 1)
        self.assertTrue(reference["current_five_minute_candle"])

    def test_missing_current_candle_uses_current_slot_quote_endpoint(self):
        market = SharedV4Market("dummy")
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "symbol": "XAU/USD",
            "timestamp": int(datetime(2026, 9, 17, 12, 0, tzinfo=UTC).timestamp()),
            "open": "4302.10",
            "high": "4303.20",
            "low": "4301.90",
            "close": "4302.80",
            "status": "ok",
        }
        market.session.get = Mock(return_value=response)
        with patch.object(market, "_fetch_provider_snapshot", return_value=(self.bars, None)):
            market.fetch(self.now)
            reference = market.current_candle_reference(self.now)
        self.assertEqual(reference["price"], 4302.8)
        self.assertEqual(reference["candle_open"], 4302.1)
        self.assertFalse(reference["candle_open_estimated"])
        self.assertTrue(reference["timing_aligned"])
        self.assertEqual(reference["candle_start"], datetime(2026, 9, 17, 12, 0, tzinfo=UTC).timestamp())
        self.assertIn("/quote", reference["source"])

    def test_quote_endpoint_previous_slot_falls_back_to_fresh_live_quote(self):
        market = SharedV4Market("dummy")
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "symbol": "XAU/USD",
            "timestamp": int(datetime(2026, 9, 17, 11, 55, tzinfo=UTC).timestamp()),
            "open": "4300.0", "high": "4303.0", "low": "4299.0", "close": "4302.0",
            "status": "ok",
        }
        market.session.get = Mock(return_value=response)
        stale_slot_stamp = datetime(2026, 9, 17, 11, 59, 50, tzinfo=UTC).timestamp()
        with patch.object(market, "_fetch_provider_snapshot", return_value=(self.bars, None)), \
             patch.object(market, "_quote_slot_reference", side_effect=DataError("quick_quote_not_current_5m_slot")), \
             patch.object(market, "quote", return_value={"price": 4302.7, "time": stale_slot_stamp, "source": "Twelve Data"}):
            market.fetch(self.now)
            reference = market.current_candle_reference(self.now)
        self.assertEqual(reference["price"], 4302.7)
        self.assertEqual(reference["entry_delay_seconds"], 22.0)
        self.assertTrue(reference["candle_open_estimated"])

    def test_missing_current_candle_uses_current_slot_live_quote(self):
        market = SharedV4Market("dummy")
        quote_stamp = self.now.timestamp() - 2
        with patch.object(market, "_fetch_provider_snapshot", return_value=(self.bars, None)), \
             patch.object(market, "_quote_slot_reference", side_effect=DataError("market_quote_unavailable")), \
             patch.object(market, "quote", return_value={"price": 4302.7, "time": quote_stamp, "source": "Twelve Data"}):
            market.fetch(self.now)
            reference = market.current_candle_reference(self.now)
        self.assertEqual(reference["price"], 4302.7)
        self.assertEqual(reference["candle_open"], 4302.0)
        self.assertTrue(reference["candle_open_estimated"])
        self.assertTrue(reference["timing_aligned"])
        self.assertEqual(reference["candle_start"], datetime(2026, 9, 17, 12, 0, tzinfo=UTC).timestamp())
        self.assertIn("live quote", reference["source"])

    def test_live_quote_fallback_accepts_recent_quote_across_slot_boundary(self):
        market = SharedV4Market("dummy")
        stale_slot_stamp = datetime(2026, 9, 17, 11, 59, 50, tzinfo=UTC).timestamp()
        with patch.object(market, "_fetch_provider_snapshot", return_value=(self.bars, None)), \
             patch.object(market, "quote", return_value={"price": 4302.7, "time": stale_slot_stamp, "source": "Twelve Data"}):
            market.fetch(self.now)
            reference = market.current_candle_reference(self.now)
        self.assertEqual(reference["price"], 4302.7)
        self.assertEqual(reference["entry_delay_seconds"], 22.0)


    def test_live_quote_fallback_rejects_quote_older_than_thirty_seconds(self):
        market = SharedV4Market("dummy")
        stale_stamp = self.now.timestamp() - 31
        with patch.object(market, "_fetch_provider_snapshot", return_value=(self.bars, None)), \
             patch.object(market, "quote", return_value={"price": 4302.7, "time": stale_stamp, "source": "Twelve Data"}):
            market.fetch(self.now)
            with self.assertRaisesRegex(DataError, "quick_live_quote_stale"):
                market.current_candle_reference(self.now)


if __name__ == "__main__":
    unittest.main()

