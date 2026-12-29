"""BTC side services: memory upkeep, scheduled/breaking news, oil context, daily report.

Context only: nothing here creates, blocks or changes a trade signal. Missing or
stale sources produce no alert and no invented values.
"""
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import escape
import logging
import math
import os
import re
import xml.etree.ElementTree as ElementTree
from zoneinfo import ZoneInfo

import requests

from engine import atr
import v4_btc_daily as daily
import v4_btc_memory as memory

LOG = logging.getLogger("laith.v4.btc.intel")
UTC = timezone.utc
LOCAL = ZoneInfo("Asia/Hebron")

CALENDAR_URL = ("https://showmytrades.com/api/public/calendar/v1"
                "?currency=USD&impact=high,medium&days=3")
FED_URL = "https://www.federalreserve.gov/feeds/press_monetary.xml"
SEC_URL = "https://www.sec.gov/news/pressreleases.rss"
COINBASE_STATUS_URL = "https://status.coinbase.com/api/v2/incidents.json"
# Unofficial public endpoint; treated as optional context and freshness checked.
OIL_URL = "https://query1.finance.yahoo.com/v8/finance/chart/BZ=F?interval=15m&range=5d"

CALENDAR_KEY = "v4_btc_news_calendar"
EVENTS_KEY = "v4_btc_news_events"
FORECAST_LOG_KEY = "v4_btc_forecast_log"
HEADLINES_KEY = "v4_btc_headlines_seen"
OIL_KEY = "v4_btc_oil"
LEAD = 31 * 60          # the 5-minute tick after T-31m gives a ~30 minute warning
REACTION = 30 * 60
GIVE_UP = 6 * 3600
CALENDAR_MAX_AGE = 2 * 3600

TIER_AR = {"weak": "ضعيف", "medium": "متوسط", "strong": "قوي", "exceptional": "استثنائي"}
# Heuristic multiples of current M15 ATR; not calibrated to measured reactions.
TIER_ATR = {"weak": (.5, 1), "medium": (1, 2), "strong": (1.5, 3), "exceptional": (2, 5)}
LEAN_AR = {"UP": "صعود", "DOWN": "هبوط", "NONE": "غير محدد"}
CRYPTO_WORDS = re.compile(
    r"\b(bitcoin|btc|crypto\w*|digital asset\w*|stablecoin\w*|spot etf|exchange-traded product)\b", re.I)


# ---------- providers ----------

def _get(session, url):
    response = session.get(url, timeout=(3, 6), headers={
        "User-Agent": "LaithV4-BTC-Context/1.0", "Accept": "*/*"})
    if response.status_code != 200:
        raise ValueError(f"http_{response.status_code}")
    return response


def _aware(text):
    value = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("naive_time")
    return value


def parse_calendar(payload, now):
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        raise ValueError("invalid_calendar")
    clock = payload.get("server_time")
    if not isinstance(clock, (int, float)) or abs(clock - now.timestamp()) > 300:
        raise ValueError("stale_calendar_clock")
    generated = _aware(payload.get("generated_at"))
    if not now - timedelta(minutes=30) <= generated <= now + timedelta(minutes=2):
        raise ValueError("stale_calendar_snapshot")
    events = []
    for raw in payload["events"]:
        try:
            if (raw["currency"] != "USD" or raw["confidence"] not in ("official", "sources_agree")
                    or raw["status"] not in ("scheduled", "moved", "released")):
                continue
            events.append({
                "id": str(raw["id"]), "title": str(raw["title"])[:120],
                "time": _aware(raw["time"]).timestamp(), "impact": str(raw["impact"]),
                "forecast": str(raw.get("forecast") or ""),
                "previous": str(raw.get("previous") or ""),
                "actual": str(raw.get("actual") or ""),
                "confidence": raw["confidence"],
            })
        except (KeyError, TypeError, ValueError):
            continue  # one malformed row is dropped, never guessed
    return events


def parse_rss(document, now, source):
    """Takes raw bytes so the XML declaration and byte-order mark decide encoding."""
    items = []
    root = ElementTree.fromstring(document)
    for node in root.iter("item"):
        title = (node.findtext("title") or "").strip()
        link = (node.findtext("link") or "").strip()
        try:
            published = parsedate_to_datetime((node.findtext("pubDate") or "").strip())
            if published.tzinfo is None:
                continue
        except (TypeError, ValueError):
            continue
        if title and link.startswith("https://"):
            items.append({"id": link, "title": title[:160], "url": link, "source": source,
                          "time": published.timestamp(),
                          "summary": (node.findtext("description") or "")[:600]})
    return [x for x in items if 0 <= now.timestamp() - x["time"] <= 3600]


def parse_status(payload, now):
    items = []
    for raw in payload.get("incidents", []):
        try:
            if raw["impact"] not in ("major", "critical") or raw["status"] in ("resolved", "postmortem"):
                continue
            stamp = _aware(raw["created_at"]).timestamp()
            if not 0 <= now.timestamp() - stamp <= 3600:
                continue
            items.append({"id": str(raw["id"]), "title": str(raw["name"])[:160],
                          "url": str(raw.get("shortlink") or "https://status.coinbase.com"),
                          "source": "Coinbase Status", "time": stamp, "summary": ""})
        except (KeyError, TypeError, ValueError):
            continue
    return items


class NewsProvider:
    def __init__(self, session=None):
        self.session = session or requests.Session()

    def calendar(self, now):
        return parse_calendar(_get(self.session, CALENDAR_URL).json(), now)

    def headlines(self, now):
        """Official sources only. A failed source is skipped and logged."""
        items = []
        sources = (
            ("fed", lambda: parse_rss(_get(self.session, FED_URL).content, now, "Federal Reserve")),
            ("sec", lambda: [x for x in parse_rss(_get(self.session, SEC_URL).content, now, "SEC")
                             if CRYPTO_WORDS.search(x["title"] + " " + x["summary"])]),
            ("coinbase", lambda: parse_status(_get(self.session, COINBASE_STATUS_URL).json(), now)),
        )
        for name, fetch in sources:
            try:
                items.extend(fetch())
            except Exception as exc:
                LOG.warning("btc_headline_source_unavailable source=%s reason=%s", name, type(exc).__name__)
        return items

    def etf_flows(self, now):
        """No trustworthy credential-free feed is configured: unavailable, never zero."""
        return None


class OilProvider:
    def __init__(self, session=None):
        self.session = session or requests.Session()

    def brent(self, now):
        result = _get(self.session, OIL_URL).json()["chart"]["result"][0]
        points = [(t, c) for t, c in zip(result["timestamp"], result["indicators"]["quote"][0]["close"])
                  if isinstance(c, (int, float)) and math.isfinite(c) and c > 0 and t <= now.timestamp()]
        if not points or now.timestamp() - points[-1][0] > 45 * 60:
            raise ValueError("oil_stale")
        stamp, price = points[-1]
        earlier = [c for t, c in points if t <= stamp - 86400]
        # A reference older than a long weekend is not a "one day" move.
        earlier_times = [t for t, _ in points if t <= stamp - 86400]
        if not earlier or stamp - earlier_times[-1] > 4 * 86400:
            raise ValueError("oil_history_short")
        return {"price": price, "change_pct": (price / earlier[-1] - 1) * 100, "time": stamp,
                "source": "Yahoo Finance BZ=F (غير رسمي)"}


def classify_oil_cause(headlines):
    """Label a cause only when a supplied headline supports it."""
    rules = (
        ("صدمة جيوسياسية", r"\b(war|attack|strike|sanction\w*|missile|hormuz)\b"),
        ("العرض", r"\b(opec|output|production cut|supply|pipeline|inventor\w+)\b"),
        ("الطلب", r"\b(demand|recession|consumption)\b"),
    )
    for label, pattern in rules:
        for item in headlines or ():
            title = str(item.get("title", ""))
            if re.search(r"\b(oil|crude|brent|opec)\b", title, re.I) and re.search(pattern, title, re.I):
                return f"{label} — حسب: {title[:100]} ({item.get('source', 'مصدر غير مسمى')})"
    return "غير مؤكد (لا يوجد خبر موثوق يحدده)"


# ---------- forecast ----------

def number(text):
    match = re.fullmatch(r"\s*\$?(-?\d+(?:\.\d+)?)\s*([%KMBT]?)\s*", str(text).replace(",", ""))
    if not match:
        return None
    return float(match[1]) * {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}.get(match[2], 1)


def profile(event):
    """(impact tier, BTC sign of a HIGHER-than-expected value or 0 if unclear)."""
    title = event["title"].lower()
    if re.search(r"federal funds|rate decision|interest rate", title):
        return "exceptional", -1
    if "fomc" in title or re.search(r"(fed chair|powell).*(speak|testif|press)", title):
        return ("exceptional" if re.search(r"statement|press|projection", title) else "strong"), 0
    if re.search(r"\bcpi\b|consumer price", title):
        return "exceptional", -1
    if "pce" in title:
        return "strong", -1
    if re.search(r"non-?farm|payrolls", title) and "adp" not in title:
        return "exceptional", -1
    if re.search(r"unemployment rate", title):
        return "strong", 1
    if re.search(r"jobless claims|unemployment claims", title):
        return "medium", 1
    if re.search(r"\bppi\b|producer price|average hourly earnings", title):
        return "medium", -1
    if re.search(r"adp|jolts", title):
        return "medium", -1
    if event["impact"] == "high":
        return "medium", 0
    return "weak", 0


def _direction(value, reference, sign):
    if not sign or value is None or reference is None or value == reference:
        return "NONE"
    return "UP" if (value - reference) * sign > 0 else "DOWN"


def forecast(event):
    tier, sign = profile(event)
    lean = _direction(number(event["forecast"]), number(event["previous"]), sign)
    return {"tier": tier, "sign": sign, "lean": lean,
            "confidence": "منخفضة" if lean != "NONE" else "غير متاحة",
            "consensus": event["forecast"], "previous": event["previous"], "time": event["time"]}


def _clock(stamp):
    return datetime.fromtimestamp(stamp, LOCAL).strftime("%d/%m %H:%M")


def warning_message(event, view, now, atr_pct, updated=False):
    minutes = max(0, int((event["time"] - now.timestamp()) // 60))
    if view["sign"]:
        higher = "صعود" if view["sign"] > 0 else "هبوط"
        lower = "هبوط" if view["sign"] > 0 else "صعود"
        scenarios = f"أعلى من التوقع ← {higher} محتمل · أقل ← {lower} محتمل · مطابق ← تذبذب بلا اتجاه"
    else:
        scenarios = "نبرة متشددة ← ضغط هبوطي محتمل · نبرة تيسيرية ← دعم صعودي محتمل"
    if atr_pct:
        low, high = (atr_pct * m for m in TIER_ATR[view["tier"]])
        move = f"{low:.2f}% – {high:.2f}% (تقدير غير مؤكد من تقلب M15)"
    else:
        move = "غير متاح"
    head = "🔄 تحديث توقع خبر" if updated else "⏰ تنبيه خبر"
    return (
        f"<b>₿ {head} · تأثير {TIER_AR[view['tier']]}</b>\n"
        f"📰 <b>{escape(event['title'])}</b>\n"
        f"🕒 {_clock(event['time'])} بتوقيت فلسطين (بعد {minutes} دقيقة)\n"
        f"📊 التوقع: {escape(event['forecast'] or 'غير متاح')} · السابق: {escape(event['previous'] or 'غير متاح')}\n"
        f"🔀 {scenarios}\n"
        f"🧭 الأرجح: {LEAN_AR[view['lean']]} · الثقة: {view['confidence']}\n"
        f"📏 المدى: {move}\n"
        "<i>المصدر: تقويم showmytrades. ليست إشارة دخول.</i>"
    )


def result_message(event, record):
    surprise = {"UP": "يدعم الصعود", "DOWN": "يدعم الهبوط", "NONE": "بلا اتجاه واضح"}
    move = record["reaction_pct"]
    reaction = f"{move:+.2f}% خلال 30 دقيقة" if move is not None else "غير متاح"
    score = record["lean_correct"]
    verdict = "لا يُقيّم" if score is None else "✅ صح" if score else "❌ خطأ"
    return (
        "<b>₿ نتيجة الخبر</b>\n"
        f"📰 <b>{escape(event['title'])}</b> · {_clock(event['time'])}\n"
        f"الفعلي: <b>{escape(event['actual'])}</b> · التوقع: {escape(event['forecast'] or 'غير متاح')}\n"
        f"المفاجأة: {surprise[record['surprise']]}\n"
        f"₿ رد الفعل: {reaction}\n"
        f"🧭 توقعنا المسبق: {LEAN_AR[record['lean']]} — {verdict}\n"
        "<i>حركة السعر قد يكون لها أسباب أخرى. المصدر: showmytrades + Coinbase.</i>"
    )


def headline_message(item):
    tier = {"Federal Reserve": "exceptional", "Coinbase Status": "strong"}.get(item["source"], "medium")
    return (
        f"<b>₿ 🚨 خبر عاجل · تأثير {TIER_AR[tier]}</b>\n"
        f"📰 {escape(item['title'])}\n"
        f"🕒 {_clock(item['time'])} بتوقيت فلسطين · المصدر: {escape(item['source'])}\n"
        "🧭 الاتجاه: غير محدد — راقب رد فعل السعر\n"
        f"{escape(item['url'])}"
    )


def oil_message(oil, cause):
    word = "ارتفاع" if oil["change_pct"] > 0 else "هبوط"
    return (
        f"<b>₿ 🛢 سياق النفط · {word} {abs(oil['change_pct']):.1f}% خلال يوم</b>\n"
        f"برنت: ${oil['price']:,.2f} · {_clock(oil['time'])} بتوقيت فلسطين\n"
        f"السبب: {escape(cause)}\n"
        "قنوات غير مباشرة محتملة: توقعات التضخم، الدولار والعوائد، شهية المخاطرة.\n"
        "<i>لا علاقة ثابتة بين النفط والبيتكوين؛ سياق فقط وليس إشارة.</i>\n"
        f"<i>المصدر: {escape(oil['source'])}</i>"
    )


# ---------- orchestration ----------

def _send(notifier, message):
    try:
        return notifier is not None and notifier.send(message) is True
    except Exception:
        LOG.exception("btc_intel_delivery_failed")
        return False


class BTCIntel:
    def __init__(self, news=None, oil=None):
        self.news = news or NewsProvider()
        self.oil = oil or OilProvider()

    def tick(self, store, notifier, market, now):
        """Called every 5 minutes. Each part fails alone."""
        if os.getenv("V4_BTC_INTEL_ENABLED", "1") != "1":
            return
        bars = self._safe("memory", self._memory, store, market, now) or []
        self._safe("calendar", self._calendar, store, notifier, bars, now)
        self._safe("headlines", self._headlines, store, notifier, now)
        self._safe("oil", self._oil, store, notifier, now)
        self._safe("daily", daily.maybe_send, store, notifier, now, lambda: report_extra(store, now))

    @staticmethod
    def _safe(name, function, *args):
        try:
            return function(*args)
        except Exception as exc:
            LOG.warning("btc_intel_part_unavailable part=%s reason=%s", name, type(exc).__name__)
            return None

    def _memory(self, store, market, now):
        from v4_bitcoin_signals import _aggregate
        def source(minutes):
            return getattr(market, "candle_source", {}).get(minutes, "coinbase_spot")

        m5 = market.candles(now, 5)
        memory.update(store, _aggregate(m5, 15), "M15", now, source(5))
        hour = int(now.timestamp() // 3600)
        if store.get("v4_btc_memory_hour") != hour:
            h1 = market.candles(now, 60)
            memory.update(store, h1, "H1", now, source(60))
            store.set("v4_btc_memory_hour", hour)
        return m5

    def _refresh_calendar(self, store, now):
        cached = store.get(CALENDAR_KEY) or {}
        stamp = now.timestamp()
        # Refresh faster around releases so revisions and actuals are seen.
        near = any(-GIVE_UP <= x["time"] - stamp <= 3600 for x in cached.get("events", []))
        if stamp - cached.get("fetched", 0) >= (290 if near else 1790):
            try:
                cached = {"fetched": stamp, "events": self.news.calendar(now)}
                store.set(CALENDAR_KEY, cached)
            except Exception as exc:
                LOG.warning("btc_calendar_unavailable reason=%s", type(exc).__name__)
        if stamp - cached.get("fetched", 0) > CALENDAR_MAX_AGE:
            return []
        return cached.get("events", [])

    def _calendar(self, store, notifier, bars, now):
        stamp = now.timestamp()
        tracked = store.get(EVENTS_KEY) or {}
        atr_pct = None
        if len(bars) >= 60 and 0 <= (now - bars[-1].end).total_seconds() <= 600:
            from v4_bitcoin_signals import _aggregate
            m15 = _aggregate(bars, 15)
            if len(m15) >= 20:
                atr_pct = atr(m15[-40:]) / m15[-1].close * 100
        for event in self._refresh_calendar(store, now):
            view = forecast(event)
            lead = event["time"] - stamp
            state = tracked.get(event["id"])
            if state and state["view"]["time"] != event["time"]:
                state = None  # rescheduled: warn again for the new time
            if view["tier"] == "weak":
                continue
            if 0 < lead <= LEAD:
                changed = state and any(state["view"][k] != view[k] for k in ("consensus", "previous"))
                if (not state or changed) and _send(notifier, warning_message(
                        event, view, now, atr_pct, updated=bool(changed))):
                    tracked[event["id"]] = {"view": view, "scored": False}
                    store.set(EVENTS_KEY, tracked)
            elif REACTION <= -lead <= GIVE_UP and event["actual"] and not (state or {}).get("scored"):
                self._score(store, notifier, tracked, event, state, view, bars, now)
        store.set(EVENTS_KEY, {k: v for k, v in tracked.items()
                               if stamp - v["view"]["time"] < 7 * 86400})

    def _score(self, store, notifier, tracked, event, state, view, bars, now):
        # Only a forecast actually published before the release can be scored.
        lean = state["view"]["lean"] if state else "NONE"
        before = next((b for b in bars if b.end.timestamp() == event["time"] // 300 * 300), None)
        after = next((b for b in bars
                      if b.end.timestamp() == (event["time"] + REACTION) // 300 * 300), None)
        move = (after.close / before.close - 1) * 100 if before and after else None
        if move is None and now.timestamp() - event["time"] < GIVE_UP - 600:
            return
        record = {
            "id": event["id"], "title": event["title"], "time": event["time"],
            "actual": event["actual"], "consensus": event["forecast"], "lean": lean,
            "surprise": _direction(number(event["actual"]), number(event["forecast"]), view["sign"]),
            "reaction_pct": round(move, 3) if move is not None else None,
            "warned": bool(state), "lean_correct": None, "surprise_correct": None,
        }
        if move is not None and abs(move) >= .1:
            went = "UP" if move > 0 else "DOWN"
            if lean != "NONE":
                record["lean_correct"] = lean == went
            if record["surprise"] != "NONE":
                record["surprise_correct"] = record["surprise"] == went
        if not _send(notifier, result_message(event, record)):
            return
        log = store.get(FORECAST_LOG_KEY) or []
        if not any(x["id"] == record["id"] and x["time"] == record["time"] for x in log):
            store.set(FORECAST_LOG_KEY, (log + [record])[-500:])
        tracked[event["id"]] = {"view": state["view"] if state else view, "scored": True}
        store.set(EVENTS_KEY, tracked)

    def _headlines(self, store, notifier, now):
        if now.timestamp() - (store.get("v4_btc_headlines_checked") or 0) < 590:
            return
        store.set("v4_btc_headlines_checked", now.timestamp())
        seen = store.get(HEADLINES_KEY) or []
        sent = 0
        for item in self.news.headlines(now):
            if item["id"] in seen or sent >= 3:
                continue
            if _send(notifier, headline_message(item)):
                seen.append(item["id"])
                sent += 1
                store.set(HEADLINES_KEY, seen[-200:])

    def _oil(self, store, notifier, now):
        state = store.get(OIL_KEY) or {}
        stamp = now.timestamp()
        if stamp - state.get("checked", 0) < 1790:
            return
        state["checked"] = stamp
        store.set(OIL_KEY, state)
        state["latest"] = self.oil.brent(now)
        change = state["latest"]["change_pct"]
        if abs(change) >= 4:
            key = now.astimezone(LOCAL).date().isoformat() + (":up" if change > 0 else ":down")
            if state.get("alerted") != key and _send(
                    notifier, oil_message(state["latest"], classify_oil_cause(()))):
                state["alerted"] = key
        store.set(OIL_KEY, state)


def report_extra(store, now):
    """Forecast scorekeeping and oil context lines for the daily report."""
    log = store.get(FORECAST_LOG_KEY) or []
    scored = [x for x in log if x.get("lean_correct") is not None]
    if scored:
        hits = sum(x["lean_correct"] for x in scored)
        line = f"🧭 توقعات الأخبار المقيّمة: صح {hits} من {len(scored)}"
        if len(scored) < 30:
            line += " (عينة صغيرة، لا تثبت دقة)"
    else:
        line = "🧭 توقعات الأخبار المقيّمة: لا يوجد بعد"
    oil = (store.get(OIL_KEY) or {}).get("latest")
    if oil and 0 <= now.timestamp() - oil["time"] <= 3 * 3600:
        line += f"\n🛢 برنت: ${oil['price']:,.2f} ({oil['change_pct']:+.1f}% يومياً) — سياق فقط"
    else:
        line += "\n🛢 النفط: غير متاح"
    sessions = []
    for name, label in (("ASIA", "آسيا"), ("EU", "أوروبا"), ("US", "أمريكا"), ("WEEKEND", "عطلة")):
        found = memory.session_summary(store, name)
        if found:
            sessions.append(f"{label} {found['avg_range_pct']:.2f}%")
    if sessions:
        line += "\n⏱ متوسط مدى شمعة M15 (14 يوم): " + " · ".join(sessions)
    return line + "\n"
