"""Telegram command access to BTC virtual observation memory."""
import unittest

from v4_telegram import V4Telegram


class Store:
    def __init__(self):
        self.values = {}
    def get(self, key, default=None):
        return self.values.get(key, default)
    def set(self, key, value):
        self.values[key] = value


class FakeTelegram:
    def __init__(self, token, chat_id):
        self.chat_id = chat_id
        self.sent = []
        self.updates = []
    def read(self, method, **kwargs):
        updates, self.updates = self.updates, []
        return updates
    def send(self, message):
        self.sent.append(message)
        return True


def update(uid, command):
    return {
        "update_id": uid,
        "message": {
            "text": command,
            "chat": {"id": 123, "type": "private"},
            "from": {"id": 123},
        },
    }


class BTCCommandTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.store.set("v4_telegram_chat_id", "123")
        self.telegram = V4Telegram("token", self.store, chat_id="123", client_cls=FakeTelegram)

    def test_btcstats_command_returns_measured_model_metrics(self):
        self.store.set("v4_btc_observed_journal", [
            {"kind": "SIGNAL", "side": "BUY", "market_regime": "TRENDING_UP",
             "session": "US", "setup_score": 6},
            {"kind": "CLOSE", "side": "BUY", "market_regime": "TRENDING_UP",
             "session": "US", "r_multiple": 1.8, "tp1_seen": True,
             "tp2_seen": True, "tp3_seen": False},
        ])
        self.telegram.client.updates = [update(1, "/btcstats")]
        self.telegram.poll()
        self.assertEqual(len(self.telegram.client.sent), 1)
        message = self.telegram.client.sent[0]
        self.assertIn("نسبة وصول الأهداف", message)
        self.assertIn("عامل الربح/الخسارة", message)
        self.assertIn("1/1", message)
        self.assertIn("متابعة افتراضية", message)

    def test_btcstatus_command_returns_last_analysis_and_active_watch(self):
        self.store.set("v4_btc_status", {"status": "WAIT", "reason": "conditions_incomplete", "score": 4})
        self.store.set("v4_btc_observed_active", {"status": "OPEN", "side": "SELL"})
        self.telegram.client.updates = [update(2, "/btcstatus")]
        self.telegram.poll()
        self.assertEqual(len(self.telegram.client.sent), 1)
        message = self.telegram.client.sent[0]
        self.assertIn("حالة إشارات البيتكوين", message)
        self.assertIn("conditions_incomplete", message)
        self.assertIn("SELL", message)
        self.assertIn("افتراضية", message)


if __name__ == "__main__":
    unittest.main()
