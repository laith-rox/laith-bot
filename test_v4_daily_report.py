import json
import tempfile
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from storage import Store
from v4_daily_report import build_daily_report


class DailyReportTests(unittest.TestCase):
    def test_report_includes_quick_official_and_news_sections(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(folder + "/v4.db")
            store.db.executescript(
                "CREATE TABLE v4_paper(id TEXT PRIMARY KEY, data TEXT NOT NULL);"
                "CREATE TABLE v4_quick_paper(id TEXT PRIMARY KEY, data TEXT NOT NULL);"
            )
            now = datetime(2026, 12, 30, 23, 50, tzinfo=ZoneInfo("Asia/Hebron"))
            stamp = now.timestamp()
            store.db.execute(
                "INSERT INTO v4_quick_paper VALUES (?,?)",
                ("q1", json.dumps({"id":"q1","created":stamp,"status":"closed","r":1.5,"outcome":"WIN"})),
            )
            store.db.execute(
                "INSERT INTO v4_paper VALUES (?,?)",
                ("o1", json.dumps({"id":"o1","created":stamp,"status":"closed","r":-1.0,"outcome":"LOSS"})),
            )
            store.set("calendar", {"events":[{"title":"CPI","time":stamp}]})
            message = build_daily_report(store, now)
            self.assertIn("M5", message)
            self.assertIn("M15", message)
            self.assertIn("CPI", message)
            self.assertIn("التقرير اليومي", message)
            store.close()


if __name__ == "__main__":
    unittest.main()
