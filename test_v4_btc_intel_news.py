import unittest

from v4_btc_intel import headline_message, _headline_outlook, _plain_summary


class BitcoinHeadlineMessageTests(unittest.TestCase):
    def test_fed_alert_includes_source_summary_and_scenario(self):
        item = {
            "title": "FOMC Minutes show officials discussed restrictive policy",
            "source": "Federal Reserve",
            "time": 1798664400,
            "url": "https://www.federalreserve.gov/example",
            "summary": "<p>Officials said inflation remains elevated and policy may need to stay restrictive.</p>",
        }
        message = headline_message(item)
        self.assertIn("تفاصيل الخبر", message)
        self.assertIn("inflation remains elevated", message)
        self.assertIn("تحليل تأثيره على البيتكوين", message)
        self.assertIn("الترجيح الأولي: هبوط", message)
        self.assertIn("الثقة: متوسطة", message)

    def test_dovish_fed_language_supports_conditional_btc_upside(self):
        lean, confidence, explanation = _headline_outlook(
            {"source": "Federal Reserve", "title": "Fed minutes"},
            "Officials discussed rate cuts and easing policy.",
        )
        self.assertEqual(lean, "UP")
        self.assertEqual(confidence, "متوسطة")
        self.assertIn("قد يدعم BTC", explanation)

    def test_missing_summary_is_not_fabricated(self):
        message = headline_message({
            "title": "Federal Reserve update",
            "source": "Federal Reserve",
            "time": 1798664400,
            "url": "https://www.federalreserve.gov/example",
            "summary": "",
        })
        self.assertIn("المصدر لم يرفق ملخصاً نصياً", message)
        self.assertIn("الاتجاه الأساسي محايد", message)

    def test_summary_html_is_cleaned(self):
        self.assertEqual(_plain_summary("<p>Policy &amp; rates</p>"), "Policy & rates")


if __name__ == "__main__":
    unittest.main()
