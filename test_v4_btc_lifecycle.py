"""Multi-signal BTC lifecycle: identity, independent closure, restart recovery."""
from datetime import datetime, timedelta, timezone
import os
import tempfile
import unittest
from unittest.mock import patch

from market import Bar, DataError
from storage import Store
from v4_bitcoin_signals import BitcoinSignalPublisher, _message
from v4_btc_followups import (
    ACTIVE_KEY, JOURNAL_KEY, btc_stats_message, btc_status_message,
    follow_observation, open_signals, start_observation,
)

UTC = timezone.utc
NOW = datetime(2026, 11, 8, 10, 0, tzinfo=UTC)


def signal(side="BUY", entry=100000., level=None, **extra):
    s = 1 if side == "BUY" else -1
    return {"status": "SIGNAL", "side": side, "score": 6, "atr15": 200.,
            "entry": entry, "sl": entry - s * 300, "tp1": entry + s * 500,
            "tp2": entry + s * 800, "tp3": entry + s * 1100,
            "invalidation_level": level, **extra}


def bar(i, low, high, close=None):
    close = (low + high) / 2 if close is None else close
    return Bar(NOW + timedelta(minutes=5 * i), close, high, low, close, 5)


class Feed:
    def __init__(self, *bars):
        self.bars = list(bars)

    def candles(self, now, minutes):
        return self.bars


class Telegram:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def send(self, message):
        self.sent.append(message)
        return self.ok


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "btc.db")
        self.store = Store(self.path)
        self.telegram = Telegram()

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def restart(self):
        self.store.close()
        self.store = Store(self.path)

    def follow(self, *bars, minutes=None):
        now = NOW + timedelta(minutes=minutes or 5 * len(bars), seconds=35)
        return follow_observation(self.store, self.telegram, Feed(*bars), now)

    def closes(self):
        return [e for e in self.store.get(JOURNAL_KEY) or [] if e["kind"] == "CLOSE"]

    def publish(self, value, at, telegram=None):
        publisher = BitcoinSignalPublisher(self.store, telegram or self.telegram, provider=object())
        with patch("v4_bitcoin_signals.analyze_btc", return_value=value):
            return publisher.cycle(at)

    def test_concurrent_same_and_opposite_side_signals_are_all_published(self):
        for i, value in enumerate((signal(level=99900.), signal(entry=100600., level=100500.),
                                   signal("SELL", 100600.))):
            self.assertEqual(self.publish(value, NOW + timedelta(minutes=15 * i)), "sent")
        self.assertEqual(len(open_signals(self.store)), 3)
        self.assertEqual(self.closes(), [])
        self.assertIn("إشارات قيد المراقبة: 3", btc_status_message(self.store))

    def test_duplicates_by_level_or_entry_are_suppressed_even_after_restart(self):
        self.assertEqual(self.publish(signal(level=99900.), NOW), "sent")
        self.restart()
        later = NOW + timedelta(hours=2)
        # Same level at another price, and another level at nearly the same price.
        self.assertEqual(self.publish(signal(entry=100400., level=99920.), later), "duplicate")
        self.assertEqual(self.publish(signal(entry=100100., level=99000.),
                                      later + timedelta(minutes=15)), "duplicate")
        self.assertEqual(len(self.telegram.sent), 1)

    def test_closed_setup_can_return_only_after_repeat_window(self):
        self.publish(signal(), NOW)
        self.follow(bar(0, 99600, 100100))
        self.assertEqual(open_signals(self.store), [])
        self.assertEqual(self.publish(signal(), NOW + timedelta(minutes=15)), "duplicate")
        self.assertEqual(self.publish(signal(), NOW + timedelta(minutes=45)), "sent")

    def test_stop_and_targets_close_each_signal_independently(self):
        start_observation(self.store, signal(), NOW)
        start_observation(self.store, signal("SELL", 100600.), NOW)
        # The BUY runs TP1 > TP2 > TP3 while the SELL hits its stop on bar 2.
        self.follow(bar(0, 100200, 100550))
        self.assertEqual(len(open_signals(self.store)), 2)
        self.follow(bar(0, 100200, 100550), bar(1, 100400, 100850))
        self.restart()
        self.follow(bar(0, 100200, 100550), bar(1, 100400, 100850), bar(2, 100850, 101150))
        events = {e["side"]: (e["event"], round(e["r_multiple"], 2)) for e in self.closes()}
        self.assertEqual(events, {"BUY": ("MODEL_TP3", 3.67), "SELL": ("MODEL_STOP", -1.0)})
        self.assertEqual(open_signals(self.store), [])
        self.assertEqual(self.store.get(ACTIVE_KEY)["status"], "CLOSED")
        self.assertTrue(all(m.startswith("🔖 M15 · ") for m in self.telegram.sent))
        count = len(self.telegram.sent)
        self.assertEqual(self.follow(bar(2, 100850, 101150)), "idle")
        self.assertEqual(len(self.telegram.sent), count)

    def test_invalidation_needs_an_m15_close(self):
        start_observation(self.store, signal(level=99900.), NOW)
        self.follow(bar(0, 99800, 100100, 99850), bar(1, 99800, 100100, 99850))
        self.assertEqual(len(open_signals(self.store)), 1)
        self.follow(bar(0, 99800, 100100, 99850), bar(1, 99800, 100100, 99850),
                    bar(2, 99800, 100100, 99850))
        self.assertEqual(self.closes()[0]["event"], "MODEL_INVALIDATED")
        self.assertEqual(round(self.closes()[0]["r_multiple"], 2), -0.5)

    def test_level_on_winning_side_of_entry_is_neither_shown_nor_tracked(self):
        value = signal(level=100200.)
        self.assertNotIn("إلغاء الفكرة", _message(value, NOW))
        self.assertIn("إلغاء الفكرة", _message(signal(level=99900.), NOW))
        start_observation(self.store, value, NOW)
        self.assertIsNone(open_signals(self.store)[0]["invalidation_level"])

    def test_expiry_ignores_bars_after_the_deadline(self):
        start_observation(self.store, signal(), NOW)
        bars = [bar(i, 99900, 100100) for i in range(144)] + [bar(144, 99900, 102000)]
        self.follow(*bars)
        self.assertEqual(self.closes()[0]["event"], "MODEL_EXPIRED_UNSCORED")
        self.assertFalse(self.closes()[0]["tp1_seen"])

    def test_m5_plan_finishes_at_second_target(self):
        value = signal(atr5=100.)
        del value["tp3"]
        start_observation(self.store, value, NOW, "M5")
        self.follow(bar(0, 100000, 100900))
        self.assertEqual(self.closes()[0]["event"], "MODEL_TP2")
        self.assertIn("TP3: غير متاح", btc_stats_message(self.store))

    def test_stale_feed_changes_nothing_and_long_outage_is_unscored(self):
        start_observation(self.store, signal(), NOW)

        class Stale:
            def candles(self, now, minutes):
                raise DataError("market_closed_candles_stale")
        self.assertEqual(follow_observation(self.store, self.telegram, Stale(), NOW), "data_wait")
        self.assertEqual(len(open_signals(self.store)), 1)
        self.restart()
        self.follow(bar(5, 99000, 103000))
        self.assertEqual(self.closes()[0]["event"], "DATA_GAP_UNVERIFIED")
        self.assertIsNone(self.closes()[0]["r_multiple"])

    def test_failed_delivery_leaves_nothing_tracked(self):
        self.assertEqual(self.publish(signal(), NOW, Telegram(ok=False)), "undelivered")
        self.assertEqual(open_signals(self.store), [])
        self.assertIsNone(self.store.get(JOURNAL_KEY))
        self.assertEqual(self.publish(signal(), NOW + timedelta(minutes=15)), "sent")

    def test_crash_during_send_is_tracked_and_not_repeated(self):
        class Crash:
            def send(self, message):
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.publish(signal(), NOW, Crash())
        self.restart()
        self.assertEqual(self.publish(signal(), NOW + timedelta(minutes=15)), "duplicate")
        self.follow(bar(0, 99900, 100100))
        self.assertEqual(open_signals(self.store)[0]["delivery"], "UNCERTAIN")

    def test_pre_upgrade_open_observation_is_carried_over(self):
        self.store.set(ACTIVE_KEY, {
            "id": "btc-1", "status": "OPEN", "side": "BUY", "created": NOW.timestamp(),
            "entry": 100000., "sl": 99700., "original_sl": 99700., "tp1": 100500.,
            "tp2": 100800., "tp3": 101100., "last_bar_end": 0})
        start_observation(self.store, signal("SELL", 100000.), NOW)
        self.assertEqual(len(open_signals(self.store)), 2)
        self.follow(bar(0, 99600, 100100))
        self.assertEqual([(e["id"], e["event"]) for e in self.closes()], [("btc-1", "MODEL_STOP")])


if __name__ == "__main__":
    unittest.main()
