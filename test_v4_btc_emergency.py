"""BTC emergency correction targets and completed M15 confirmation tests."""
import unittest
from datetime import datetime, timedelta, timezone
from market import Bar
from v4_btc_quality import reversal_watch
from v4_bitcoin_signals import _reversal_message

UTC = timezone.utc

def series(minutes, count, start, step):
    out = []
    stamp = datetime(2026, 12, 1, tzinfo=UTC)
    for i in range(count):
        p = start + step * i
        out.append(Bar(stamp + timedelta(minutes=minutes*i), p, p+30, p-30, p+step*.8, minutes))
    return out

class EmergencyCorrectionTests(unittest.TestCase):
    def test_message_shows_target_probability_and_m15_state(self):
        message = _reversal_message({
            "side": "SELL", "base": "BUY", "kind": "تصحيح محتمل",
            "strength": 42, "h1": "BUY", "h4": "BUY", "rsi5": 39.2,
            "target_low": 98000, "target_high": 98200,
            "target_probability": 61.5, "m15_confirmation": True,
        })
        self.assertIn("منطقة وصول التصحيح", message)
        self.assertIn("$98,000.00", message)
        self.assertIn("61.5%", message)
        self.assertIn("مؤكدة بإغلاق شمعة 15 دقيقة", message)
        self.assertIn("غير مُعاير إحصائياً", message)

    def test_message_does_not_invent_target_when_unavailable(self):
        message = _reversal_message({
            "side": "WAIT", "base": "BUY", "kind": "مراقبة",
            "strength": 0, "h1": "BUY", "h4": "BUY",
            "m15_confirmation": False,
        })
        self.assertIn("غير متاحة", message)
        self.assertIn("لم تتأكد شمعة 15 دقيقة", message)
        self.assertNotIn("تقدير وصول المنطقة:</b> <b>", message)

    def test_reversal_watch_exposes_m15_confirmation_and_target_fields(self):
        h1 = series(60, 70, 90000, 100)
        h4 = series(240, 70, 80000, 300)
        m15 = series(15, 70, 99000, 25)
        m5 = series(5, 70, 99000, 10)
        # Force a completed bearish M15 close and a bearish M5 candle.
        last = m15[-1]
        m15[-1] = Bar(last.start, last.open, last.open+10, last.open-500,
                      last.open-450, 15)
        last5 = m5[-1]
        m5[-1] = Bar(last5.start, last5.open, last5.open+5, last5.open-40,
                     last5.open-35, 5)
        result = reversal_watch(h1, h4, m15, m5, 200)
        self.assertIn("m15_confirmation", result)
        self.assertIn("target_probability", result)
        self.assertIn("target_low", result)
        self.assertIn("target_high", result)
        if result["status"] in ("WARNING", "PULLBACK", "CONFIRMED"):
            self.assertIsNotNone(result["target_low"])
            self.assertGreaterEqual(result["target_probability"], 35)
            self.assertLessEqual(result["target_probability"], 85)

if __name__ == "__main__":
    unittest.main()
