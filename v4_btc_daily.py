"""Daily BTC performance review at 23:30 Asia/Hebron, from the signal journal.

Model tracking of manual recommendations only; never broker results.
Window: previous 23:30 (exclusive) to this 23:30 (inclusive), local time.
"""
from datetime import datetime, time, timedelta
import logging
from zoneinfo import ZoneInfo

from v4_btc_followups import JOURNAL_KEY, load_signals

LOG = logging.getLogger("laith.v4.btc.daily")
LOCAL = ZoneInfo("Asia/Hebron")
AT = time(23, 30)
LAST_KEY = "v4_btc_daily_last"
CATCH_UP = 12 * 3600


def due_boundary(now):
    """Most recent 23:30 local that is not in the future."""
    local = now.astimezone(LOCAL)
    day = local.date() if local.time() >= AT else local.date() - timedelta(days=1)
    return datetime.combine(day, AT, LOCAL)


def classify(event):
    """One outcome per closed record. A partial target is never a full win."""
    reason = event.get("event")
    if reason == "MODEL_TP3" or (reason == "MODEL_TP2" and event.get("lane") == "M5"):
        return "win"
    if reason == "MODEL_STOP":
        return "partial" if event.get("tp1_seen") else "loss"
    if reason == "MODEL_INVALIDATED":
        return "cancelled"
    if reason == "MODEL_EXPIRED_UNSCORED":
        return "expired"
    return "unverified"


def summarize(store, start, end):
    signals, closes, closed_ids = {}, {}, set()
    for event in store.get(JOURNAL_KEY) or []:
        key = event.get("id")
        if event.get("kind") == "SIGNAL":
            signals.setdefault(key, event)
        elif event.get("kind") == "CLOSE":
            # A crash between journal and save can replay a close: count the first.
            if key not in closed_ids:
                closed_ids.add(key)
                closes[key] = event
    low, high = start.timestamp(), end.timestamp()
    open_now = [r for r in load_signals(store)
                if r.get("status") == "OPEN" and r.get("created", 0) <= high]
    result = {}
    for lane in ("M15", "M5", "TOTAL"):
        def mine(item):
            return lane == "TOTAL" or item.get("lane", "M15") == lane
        row = {"signals": sum(1 for s in signals.values()
                              if mine(s) and low < s.get("created", 0) <= high),
               "closed": 0, "win": 0, "partial": 0, "loss": 0, "cancelled": 0,
               "expired": 0, "unverified": 0, "net_r": 0.0, "r_count": 0,
               "open": sum(1 for r in open_now if mine(r))}
        for event in closes.values():
            if not mine(event) or not low < event.get("closed", 0) <= high:
                continue
            row["closed"] += 1
            row[classify(event)] += 1
            r = event.get("r_multiple")
            if isinstance(r, (int, float)) and not isinstance(r, bool):
                row["net_r"] += r
                row["r_count"] += 1
        decided = row["win"] + row["partial"] + row["loss"]
        row["denominator"] = decided
        row["win_rate"] = row["win"] / decided * 100 if decided else None
        result[lane] = row
    return result


def _block(title, row):
    rate = (f"{row['win_rate']:.1f}% ({row['win']} من {row['denominator']})"
            if row["denominator"] else "غير متاح (لا صفقات محسومة)")
    net = f"{row['net_r']:+.2f}R ({row['r_count']})" if row["r_count"] else "غير متاح"
    return (
        f"<b>{title}</b>\n"
        f"إشارات: {row['signals']} · أُغلقت: {row['closed']} · مفتوحة: {row['open']}\n"
        f"✅ رابحة: {row['win']} · ❌ خاسرة: {row['loss']} · ◐ هدف جزئي: {row['partial']}\n"
        f"🧱 ملغاة: {row['cancelled']} · ⌛ منتهية: {row['expired']} · ❔ غير محسومة: {row['unverified']}\n"
        f"🏆 نسبة الفوز: {rate}\n"
        f"📐 الصافي: {net}\n"
    )


def build_report(store, end, extra=""):
    end = end.astimezone(LOCAL)
    start = datetime.combine(end.date() - timedelta(days=1), AT, LOCAL)
    data = summarize(store, start, end)
    return (
        f"<b>₿ تقرير البيتكوين اليومي · {end:%Y-%m-%d}</b>\n"
        f"<i>من {start:%d/%m %H:%M} إلى {end:%d/%m %H:%M} بتوقيت فلسطين</i>\n"
        "━━━━━━━━━━━━━━\n"
        + _block("M15", data["M15"]) + _block("M5", data["M5"]) + _block("المجموع", data["TOTAL"])
        + extra
        + "<i>رابحة = الهدف الأخير فقط. نسبة الفوز = رابحة ÷ (رابحة + خاسرة + جزئية). "
          "الصافي: R عند الخروج النهائي دون إغلاق جزئي ودون رسوم، ويشمل الملغاة. "
          "متابعة نموذجية لتوصيات يدوية، لا أرباح حساب.</i>"
    )


def maybe_send(store, notifier, now, extra=lambda: ""):
    """Send once per local day; a failed send is retried on the next tick."""
    boundary = due_boundary(now)
    key = boundary.date().isoformat()
    if store.get(LAST_KEY) == key or (now - boundary).total_seconds() > CATCH_UP:
        return False
    message = build_report(store, boundary, extra())
    if notifier is None or notifier.send(message) is not True:
        LOG.warning("btc_daily_report_delivery_failed date=%s", key)
        return False
    store.set(LAST_KEY, key)
    return True
