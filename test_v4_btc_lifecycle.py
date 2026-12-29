"""Multi-signal BTC lifecycle: identity, independent closure, restart recovery."""
from datetime import datetime, timedelta, timezone
import glob
import os
import tempfile
import threading
import unittest
from unittest.mock import patch

import requests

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



# ---------- memory, daily review, news, oil and reversal alerts ----------

import v4_btc_daily as daily
import v4_btc_memory as memory
from v4_btc_intel import (
    Background, BTCIntel, CALENDAR_KEY, EVENTS_KEY, FORECAST_LOG_KEY, HEADLINES_KEY, LOCAL,
    NewsProvider, OIL_KEY, OilProvider, classify_oil_cause, forecast, parse_calendar, parse_rss,
    parse_status, report_extra,
)
from v4_btc_reversal_journal import reversal_alert_due, reversal_alert_sent
from v4_bitcoin_signals import CoinbaseBTC
from v4_telegram import V4Telegram


class StoreCase(unittest.TestCase):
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


def m15(i, high=101., low=99., close=100.):
    return Bar(NOW + timedelta(minutes=15 * i), close, high, low, close, 15)


def swing_series(extra=()):
    bars = [m15(i) for i in range(30)]
    bars[20] = m15(20, high=110.)
    return bars + list(extra)


class MemoryTests(StoreCase):
    def update(self, bars):
        return memory.update(self.store, bars, "M15", bars[-1].end)

    def resistances(self):
        return [x for x in memory.load(self.store)["levels"] if x["kind"] == "RESISTANCE"]

    def test_level_has_provenance_and_survives_restart_without_double_count(self):
        self.update(swing_series())
        self.restart()
        self.update(swing_series())
        [level] = self.resistances()
        self.assertEqual((level["price"], level["touches"]), (110., 1))
        self.assertIn("M15 swing high", level["source"])
        self.assertEqual(level["created"], m15(20).end.timestamp())
        sessions = memory.load(self.store)["sessions"]
        self.assertEqual(sum(v["bars"] for d in sessions.values() for v in d.values()), 28)
        self.assertIsNotNone(memory.session_summary(self.store, "WEEKEND"))

    def test_nearby_swing_merges_into_one_liquidity_zone(self):
        bars = swing_series([m15(i) for i in range(30, 40)])
        bars[30] = m15(30, high=110.1)
        self.update(bars)
        [level] = self.resistances()
        self.assertTrue(level["liquidity_zone"])
        self.assertGreaterEqual(level["touches"], 2)

    def test_breakout_retest_then_failure_invalidates(self):
        self.update(swing_series([m15(30, 113, 100, 112), m15(31, 112, 109.9, 111)]))
        level = self.resistances()[0]
        self.assertEqual([h["event"] for h in level["history"]], ["BREAKOUT", "RETEST_HELD"])
        now = m15(31).end
        self.assertEqual(memory.context(self.store, 111., now)["support"]["price"], 110.)
        self.update(swing_series([m15(30, 113, 100, 112), m15(31, 112, 109.9, 111),
                                  m15(32, 111, 99, 100)]))
        old = [x for x in self.resistances() if x["price"] == 110.][0]
        self.assertEqual(old["status"], "INVALIDATED")

    def test_signal_card_shows_memory_and_report_shows_sessions(self):
        self.update(swing_series())
        found = memory.context(self.store, 100., m15(29).end)
        card = _message(signal(memory=found, side="BUY"), NOW)
        self.assertIn("ذاكرة السوق", card)
        self.assertIn("مقاومة $110 (M15", card)
        self.assertIn("متوسط مدى شمعة M15", report_extra(self.store, NOW))

    def test_expired_level_is_not_context(self):
        self.update(swing_series())
        later = NOW + timedelta(days=4)
        self.assertIsNone(memory.context(self.store, 100., later)["resistance"])
        self.assertEqual(memory.context_line(memory.context(self.store, 100., later)), "")


def close_event(i, event, lane="M15", r=None, minutes=60, tp1=False):
    created = (NOW + timedelta(minutes=minutes)).timestamp()
    base = {"id": i, "lane": lane, "created": created, "tp1_seen": tp1}
    return [{"kind": "SIGNAL", **base},
            {"kind": "CLOSE", **base, "event": event, "r_multiple": r, "closed": created + 60}]


class DailyTests(StoreCase):
    boundary = datetime(2026, 11, 8, 23, 30, tzinfo=LOCAL)

    def test_accounting_edge_cases(self):
        events = (close_event("a", "MODEL_TP3", r=3.8, tp1=True)
                  + close_event("b", "MODEL_STOP", r=0.0, tp1=True)
                  + close_event("c", "MODEL_STOP", r=-1.0)
                  + close_event("d", "MODEL_INVALIDATED", r=-0.5)
                  + close_event("e", "MODEL_EXPIRED_UNSCORED")
                  + close_event("f", "SAME_BAR_AMBIGUOUS", lane="M5")
                  + close_event("g", "MODEL_TP2", lane="M5", r=2.2, tp1=True))
        self.store.set(JOURNAL_KEY, events + events[:2])  # replayed close
        start_observation(self.store, signal(), NOW, delivery="SENT")
        data = daily.summarize(self.store, self.boundary - timedelta(days=1), self.boundary)
        m15_row, total = data["M15"], data["TOTAL"]
        self.assertEqual((m15_row["win"], m15_row["partial"], m15_row["loss"]), (1, 1, 1))
        self.assertEqual((m15_row["cancelled"], m15_row["expired"], m15_row["open"]), (1, 1, 1))
        self.assertEqual((data["M5"]["win"], data["M5"]["unverified"]), (1, 1))
        self.assertEqual((total["closed"], total["denominator"], total["signals"]), (7, 4, 8))
        self.assertEqual(total["win_rate"], 50.0)
        self.assertAlmostEqual(total["net_r"], 4.5)

    def test_sends_once_at_2330_local_retries_and_survives_restart(self):
        before = self.boundary - timedelta(minutes=5)
        self.store.set(daily.LAST_KEY, "2026-11-07")
        self.assertFalse(daily.maybe_send(self.store, self.telegram, before))
        at = self.boundary + timedelta(seconds=35)
        self.assertFalse(daily.maybe_send(self.store, Telegram(False), at))
        self.assertTrue(daily.maybe_send(self.store, self.telegram, at))
        self.restart()
        self.assertFalse(daily.maybe_send(self.store, self.telegram, at + timedelta(minutes=5)))
        [message] = self.telegram.sent
        for text in ("تقرير البيتكوين اليومي", "2026-11-08", "M5", "M15", "المجموع", "غير متاح"):
            self.assertIn(text, message)

    def test_boundary_is_local_across_midnight(self):
        after_midnight = datetime(2026, 11, 9, 0, 10, tzinfo=LOCAL)
        self.assertEqual(daily.due_boundary(after_midnight), self.boundary)


RELEASE = NOW + timedelta(hours=2)


def event(**extra):
    return {"id": "cpi", "title": "CPI MoM", "time": RELEASE.timestamp(), "impact": "high",
            "forecast": "0.2%", "previous": "0.3%", "actual": "", "confidence": "official", **extra}


class News:
    def __init__(self, events=(), items=()):
        self.events, self.items, self.fail = list(events), list(items), False

    def calendar(self, now):
        if self.fail:
            raise ValueError("down")
        return [dict(x) for x in self.events]

    def headline_sources(self):
        return {"fake": lambda now: self.items}


class Inline(Background):
    """Runs each fetch immediately: message logic without thread timing."""

    def _launch(self, name, job, fetch, now):
        self._run(job, fetch, now)


class Oil:
    def __init__(self, change=None):
        self.change = change

    def brent(self, now):
        if self.change is None:
            raise ValueError("oil_stale")
        return {"price": 90., "change_pct": self.change, "time": now.timestamp(), "source": "test"}


class Market:
    """Flat tape that rises 0.5% in the half hour after RELEASE."""

    def candles(self, now, minutes):
        step = timedelta(minutes=minutes)
        start = NOW - step * 200
        bars = []
        while start + step <= now:
            price = 100500. if start >= RELEASE else 100000.
            bars.append(Bar(start, price, price + 50, price - 50, price, minutes))
            start += step
        return bars[-299:]


class IntelTests(StoreCase):
    def tick(self, news, at, oil=None, telegram=None):
        BTCIntel(news, oil or Oil(), Inline()).tick(self.store, telegram or self.telegram, Market(), at)

    def setUp(self):
        super().setUp()
        self.store.set(daily.LAST_KEY, "2026-11-07")

    def test_warning_is_thirty_minutes_before_once_then_scored(self):
        news = News([event()])
        self.tick(news, RELEASE - timedelta(hours=1))
        self.assertEqual(self.telegram.sent, [])
        self.tick(news, RELEASE - timedelta(minutes=30))
        self.restart()
        self.tick(news, RELEASE - timedelta(minutes=25))
        [warning] = self.telegram.sent
        for text in ("تنبيه خبر", "استثنائي", "بعد 30 دقيقة", "0.2%", "صعود", "منخفضة",
                     "غير مؤكد", "بتوقيت فلسطين", "showmytrades"):
            self.assertIn(text, warning)
        news.events = [event(actual="0.1%")]
        self.tick(news, RELEASE + timedelta(minutes=35))
        self.tick(news, RELEASE + timedelta(minutes=40))
        self.assertEqual(len(self.telegram.sent), 2)
        [record] = self.store.get(FORECAST_LOG_KEY)
        self.assertEqual((record["lean"], record["lean_correct"], record["surprise_correct"]),
                         ("UP", True, True))
        self.assertAlmostEqual(record["reaction_pct"], 0.5)
        self.assertIn("صح 1 من 1 (عينة صغيرة", report_extra(self.store, RELEASE))

    def test_revised_consensus_sends_one_update_and_failed_send_retries(self):
        news = News([event()])
        at = RELEASE - timedelta(minutes=30)
        self.tick(news, at, telegram=Telegram(False))
        self.assertIsNone(self.store.get(EVENTS_KEY) or None)
        self.tick(news, at + timedelta(minutes=5))
        news.events = [event(forecast="0.4%")]
        self.tick(news, at + timedelta(minutes=10))
        self.tick(news, at + timedelta(minutes=15))
        self.assertEqual(len(self.telegram.sent), 2)
        self.assertIn("تحديث توقع", self.telegram.sent[1])
        self.assertIn("هبوط", self.telegram.sent[1])

    def test_no_source_means_no_alert(self):
        news = News()
        news.fail = True
        self.tick(news, RELEASE - timedelta(minutes=30))
        self.assertEqual(self.telegram.sent, [])
        self.assertIn("النفط: غير متاح", report_extra(self.store, NOW))

    def test_oil_alert_is_context_once_a_day_and_cause_needs_evidence(self):
        self.tick(News(), NOW, oil=Oil(-5.))
        self.tick(News(), NOW + timedelta(minutes=35), oil=Oil(-5.5))
        [message] = self.telegram.sent
        self.assertIn("ليس إشارة", message)
        self.assertIn("غير مؤكد", message)
        self.assertTrue(classify_oil_cause(
            [{"title": "OPEC cuts oil output", "source": "x"}]).startswith("العرض"))
        with self.assertRaises(ValueError):
            class Response:
                status_code = 200

                def json(self):
                    return {"chart": {"result": [{"timestamp": [1], "indicators": {
                        "quote": [{"close": [80.]}]}}]}}

            class Session:
                def get(self, *a, **k):
                    return Response()

            OilProvider(Session()).brent(NOW)

    def test_headline_is_escaped_deduplicated_and_dated(self):
        rss = ("<rss><channel><item><title>A &lt;b&gt; statement</title>"
               "<link>https://fed.example/1</link>"
               "<pubDate>Sun, 8 Nov 2026 09:50:00 GMT</pubDate></item></channel></rss>")
        items = parse_rss(rss, NOW, "Federal Reserve")
        self.assertEqual(parse_rss(rss, NOW + timedelta(hours=2), "Federal Reserve"), [])
        self.assertEqual(parse_rss(b"\xef\xbb\xbf" + rss.encode(), NOW, "Federal Reserve"), items)
        self.tick(News(items=items), NOW)
        self.restart()
        self.tick(News(items=items), NOW + timedelta(minutes=15))
        [message] = self.telegram.sent
        self.assertIn("&lt;b&gt;", message)
        self.assertIn("غير محدد", message)

    def test_parsers_reject_stale_or_unverified_data(self):
        raw = {"currency": "USD", "confidence": "official", "status": "scheduled", "id": "1",
               "title": "CPI", "time": "2026-11-08T12:00:00Z", "impact": "high"}
        payload = {"server_time": NOW.timestamp(), "generated_at": "2026-11-08T10:00:00Z",
                   "events": [raw, {**raw, "id": "2", "confidence": "rumour"}, {"bad": 1}]}
        self.assertEqual([x["id"] for x in parse_calendar(payload, NOW)], ["1"])
        with self.assertRaises(ValueError):
            parse_calendar(payload, NOW + timedelta(hours=1))
        incident = {"impact": "critical", "status": "investigating", "id": "i",
                    "name": "Outage", "created_at": "2026-11-08T09:30:00Z"}
        self.assertEqual(len(parse_status({"incidents": [incident]}, NOW)), 1)
        self.assertEqual(parse_status({"incidents": [{**incident, "impact": "minor"}]}, NOW), [])
        self.assertEqual(forecast(event(title="Retail Sales", forecast=""))["lean"], "NONE")

    def test_live_provider_only_carries_side_services_and_failures_are_contained(self):
        self.assertIsInstance(CoinbaseBTC().intel, BTCIntel)
        self.assertIsNone(CoinbaseBTC(session=object()).intel)

        class Broken(Feed):
            class intel:
                @staticmethod
                def tick(*args):
                    raise RuntimeError("x")

        self.assertEqual(follow_observation(self.store, self.telegram, Broken(), NOW), "idle")


def item(at, ident="h1"):
    return {"id": ident, "title": "statement", "url": "https://x.example/" + ident,
            "source": "Federal Reserve", "time": at.timestamp(), "summary": ""}


class Gate:
    """A provider call that blocks until released. No assertion depends on timing:
    a caller that waited for it would see `returned` set."""

    def __init__(self, value=None, error=None):
        self.value, self.error = value, error
        self.calls = 0
        self.release, self.returned = threading.Event(), threading.Event()

    def __call__(self, now=None, *args, **kwargs):
        self.calls += 1
        self.release.wait(5)  # safety net so a regression fails instead of hanging CI
        self.returned.set()
        if self.error:
            raise self.error
        return self.value


class Sources:
    def __init__(self, **gates):
        self.gates = gates
        self.calendar = gates.get("calendar", lambda now: [])
        self.brent = gates.get("oil", Oil().brent)

    def headline_sources(self):
        return {k: v for k, v in self.gates.items() if k in ("fed", "sec", "coinbase")}


class LiveMarket(Market):
    def __init__(self, intel):
        self.intel = intel


class NonBlockingTests(StoreCase):
    PROVIDERS = ("calendar", "fed", "sec", "coinbase", "oil")

    def setUp(self):
        super().setUp()
        self.store.set(daily.LAST_KEY, "2026-11-07")
        self.gates = []

    def tearDown(self):
        for gate in self.gates:
            gate.release.set()
        super().tearDown()

    def gate(self, *args, **kwargs):
        self.gates.append(Gate(*args, **kwargs))
        return self.gates[-1]

    def intel(self, **gates):
        sources = Sources(**gates)
        return BTCIntel(sources, sources)

    def loop_once(self, intel, at):
        """The runtime's work: BTC follow tick, BTC analysis, then Telegram polling."""
        polled = []

        class Client:
            def __init__(self, token, chat_id):
                pass

            def read(self, method, **params):
                polled.append(method)
                return []

        chat = V4Telegram("fake", self.store, chat_id="1", client_cls=Client)
        follow_observation(self.store, self.telegram, LiveMarket(intel), at)
        with patch.dict(os.environ, {"V4_BTC_QUARTERLY_REPORTS_ENABLED": "0"}):
            publisher = BitcoinSignalPublisher(self.store, self.telegram, provider=object())
            with patch("v4_bitcoin_signals.analyze_btc", return_value=signal()):
                result = publisher.cycle(at)
        chat.poll()
        return result, polled

    def test_each_hanging_provider_leaves_analysis_and_polling_responsive(self):
        for name in self.PROVIDERS:
            with self.subTest(provider=name):
                gate = self.gate([])
                intel = self.intel(**{name: gate})
                self.store.set("v4_btc_headlines_checked", 0)
                self.store.set(OIL_KEY, {})
                self.store.set(CALENDAR_KEY, {})
                for i in range(12):  # an hour of ticks
                    result, polled = self.loop_once(intel, NOW + timedelta(minutes=5 * i))
                    self.assertEqual(polled, ["getUpdates"])
                self.assertFalse(gate.returned.is_set())
                self.assertEqual(gate.calls, 1)  # never a duplicate concurrent fetch
                alive = [t for t in threading.enumerate() if t.name.startswith("btc-intel-")
                         and t.name.endswith(name) and t.is_alive()]
                self.assertEqual(len(alive), 1)
                self.assertTrue(alive[0].daemon)
                gate.release.set()
                alive[0].join(5)

    def test_all_hanging_is_bounded_to_one_thread_per_provider(self):
        gates = {name: self.gate([]) for name in self.PROVIDERS}
        intel = self.intel(**gates)
        before = threading.active_count()
        for i in range(24):
            intel.tick(self.store, self.telegram, Market(), NOW + timedelta(minutes=5 * i))
        self.assertEqual(threading.active_count() - before, len(self.PROVIDERS))
        self.assertEqual([g.calls for g in gates.values()], [1] * 5)
        self.assertFalse(any(g.returned.is_set() for g in gates.values()))
        self.assertEqual(self.telegram.sent, [])

    def test_timeouts_in_the_real_providers_stay_off_the_loop(self):
        for provider in ("news", "oil"):
            with self.subTest(provider=provider):
                gate = self.gate(error=requests.Timeout("slow"))

                class Session:
                    get = staticmethod(lambda *a, **k: gate())

                news = NewsProvider(Session()) if provider == "news" else Sources()
                oil = OilProvider(Session()) if provider == "oil" else Oil()
                intel = BTCIntel(news, oil)
                self.store.set("v4_btc_headlines_checked", 0)
                self.store.set(OIL_KEY, {})
                self.store.set(CALENDAR_KEY, {})
                intel.tick(self.store, self.telegram, Market(), NOW)
                self.assertFalse(gate.returned.is_set())
                gate.release.set()
                self.assertTrue(intel.background.wait(5))
                with self.assertLogs("laith.v4.btc.intel", "WARNING") as logs:
                    intel.tick(self.store, self.telegram, Market(), NOW + timedelta(minutes=5))
                self.assertIn("reason=Timeout", " ".join(logs.output))
                intel.background.wait(5)
                self.assertEqual(self.telegram.sent, [])

    def test_hung_source_does_not_hold_back_the_others_and_is_reported(self):
        fed = self.gate([])
        intel = self.intel(fed=fed, sec=lambda now: [item(NOW, "sec")])
        intel.tick(self.store, self.telegram, Market(), NOW)
        sec_done = [t for t in threading.enumerate() if t.name == "btc-intel-headlines_sec"]
        for thread in sec_done:
            thread.join(5)
        with self.assertLogs("laith.v4.btc.intel", "WARNING") as logs:
            intel.tick(self.store, self.telegram, Market(), NOW + timedelta(minutes=5))
        self.assertIn("btc_provider_fetch_stuck provider=headlines_fed", " ".join(logs.output))
        self.assertEqual(self.store.get(HEADLINES_KEY), ["sec"])

    def test_results_are_applied_on_a_later_tick_from_the_loop_thread(self):
        release = self.gate([event()])
        intel = self.intel(calendar=release, oil=lambda now: Oil(-5.).brent(now))
        at = RELEASE - timedelta(minutes=35)
        intel.tick(self.store, self.telegram, Market(), at)
        release.release.set()
        self.assertTrue(intel.background.wait(5))
        intel.news.calendar = self.gate([])  # the next refresh does not answer
        intel.tick(self.store, self.telegram, Market(), at + timedelta(minutes=5))
        self.assertEqual(self.store.get(CALENDAR_KEY)["fetched"], at.timestamp())
        text = "\n".join(self.telegram.sent)
        self.assertIn("تنبيه خبر", text)
        self.assertIn("النفط", text)

    def test_late_results_are_not_treated_as_fresh(self):
        calendar = self.gate([event()])
        fed = self.gate([item(NOW)])
        oil = self.gate(Oil(-6.).brent(NOW))
        intel = self.intel(calendar=calendar, fed=fed, oil=oil)
        intel.tick(self.store, self.telegram, Market(), NOW)
        for gate in (calendar, fed, oil):
            gate.release.set()
        self.assertTrue(intel.background.wait(5))
        # Sources go quiet, then the old answers are collected three hours later.
        intel.news = Sources(calendar=self.gate([]), fed=self.gate([]))
        intel.oil = Sources(oil=self.gate(None))
        intel.tick(self.store, self.telegram, Market(), NOW + timedelta(hours=3))
        self.assertEqual(self.telegram.sent, [])
        self.assertNotIn("latest", self.store.get(OIL_KEY))
        self.assertEqual(self.store.get(CALENDAR_KEY)["fetched"], NOW.timestamp())

    def test_cache_is_reused_then_expires_when_the_source_fails(self):
        news = News([event(time=(NOW + timedelta(hours=10)).timestamp())])
        intel = BTCIntel(news, Oil(), Inline())
        self.assertEqual(len(intel._refresh_calendar(self.store, NOW)), 1)
        news.fail = True
        self.assertEqual(len(intel._refresh_calendar(self.store, NOW + timedelta(hours=1))), 1)
        self.assertEqual(intel._refresh_calendar(self.store, NOW + timedelta(hours=2, seconds=1)), [])

    def test_shutdown_drops_pending_work_and_restart_fetches_again(self):
        hung = self.gate([item(NOW)])
        intel = self.intel(fed=hung)
        intel.tick(self.store, self.telegram, Market(), NOW)
        intel.close()  # returns while the request is still blocked
        self.assertFalse(hung.returned.is_set())
        intel.tick(self.store, self.telegram, Market(), NOW + timedelta(minutes=15))
        self.assertEqual(hung.calls, 1)
        hung.release.set()
        self.restart()
        fresh = BTCIntel(News(items=[item(NOW)]), Oil(), Inline())
        fresh.tick(self.store, self.telegram, Market(), NOW + timedelta(minutes=20))
        self.assertEqual(self.store.get(HEADLINES_KEY), ["h1"])


class CompileTests(unittest.TestCase):
    def test_every_btc_module_compiles(self):
        root = os.path.dirname(os.path.abspath(__file__))
        names = glob.glob(os.path.join(root, "v4_btc_*.py")) + [
            os.path.join(root, "v4_bitcoin_signals.py")]
        self.assertGreaterEqual(len(names), 10)
        for name in names:
            with open(name, "rb") as source:
                compile(source.read(), name, "exec")


class ReversalAlertTests(StoreCase):
    def due(self, status, minutes, side="SELL"):
        reversal = {"status": status, "side": side}
        now = NOW + timedelta(minutes=minutes)
        due = reversal_alert_due(self.store, reversal, now)
        if due:
            reversal_alert_sent(self.store, reversal, now)
        return due

    def test_one_alert_per_episode_across_restart(self):
        self.assertTrue(self.due("WARNING", 0))
        self.restart()
        self.assertFalse(self.due("WARNING", 15))
        self.assertFalse(self.due("PULLBACK", 30))
        self.assertTrue(self.due("CONFIRMED", 45))
        self.assertFalse(self.due("WARNING", 60))
        self.assertTrue(self.due("WARNING", 75, side="BUY"))
        self.assertFalse(self.due("UNAVAILABLE", 90))
        self.assertFalse(self.due("NONE", 105))
        self.assertFalse(self.due("NONE", 170))
        self.assertTrue(self.due("WARNING", 185, side="BUY"))

    def test_stale_feed_publishes_nothing(self):
        publisher = BitcoinSignalPublisher(self.store, self.telegram, provider=object())
        with patch("v4_bitcoin_signals.analyze_btc", side_effect=DataError("btc_m15_stale")), \
                patch.dict(os.environ, {"V4_BTC_QUARTERLY_REPORTS_ENABLED": "0"}):
            self.assertEqual(publisher.cycle(NOW), "wait_data")
        self.assertEqual(self.telegram.sent, [])


if __name__ == "__main__":
    unittest.main()
