import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from v4_daily_report import _summary, build_daily_report


class FakePaper:
    def __init__(self):
        self.quick = [
            {"status": "closed", "r": 2.0, "outcome": "TP2", "announced": 1798660000},
            {"status": "closed", "r": -1.0, "outcome": "STOP", "announced": 1798660000},
            {"status": "active", "announced": 1798660000},
        ]
        self.official = [
            {"status": "closed", "r": 0.5, "outcome": "TP1", "announced": 1798660000},
        ]

    def _quick_rows(self):
        return self.quick

    def _paper_rows(self):
        return self.official


class FakeStore:
    def get(self, key, default=None):
        return {
            "v4_last_analysis": {"side": "BUY", "v4": {"volatility_regime": "NORMAL"}},
            "v4_macro": {"alignment": "POSITIVE"},
        }.get(key, default)


class DailyReportTests(unittest.TestCase):
    def test_summary_counts_and_r(self):
        result = _summary([
            {"status": "closed", "r": 2.0, "outcome": "TP2"},
            {"status": "closed", "r": -1.0, "outcome": "STOP"},
            {"status": "closed", "r": 0.5, "outcome": "TP1"},
            {"status": "active"},
            {"status": "cancelled"},
        ])
        self.assertEqual(result["wins"], 1)
        self.assertEqual(result["losses"], 1)
        self.assertEqual(result["partial"], 1)
        self.assertEqual(result["open"], 1)
        self.assertEqual(result["cancelled"], 1)
        self.assertAlmostEqual(result["net_r"], 1.5)
        self.assertAlmostEqual(result["win_rate"], 100 / 3)

    def test_report_has_both_timeframes_and_totals(self):
        now = datetime(2026, 12, 30, 23, 50, tzinfo=ZoneInfo("Asia/Hebron"))
        report = build_daily_report(FakePaper(), FakeStore(), now)
        self.assertIn("M5", report)
        self.assertIn("M15", report)
        self.assertIn("المجموع اليومي", report)
        self.assertIn("المجموع التراكمي", report)
        self.assertIn("توقعات الأخبار", report)


if __name__ == "__main__":
    unittest.main()
