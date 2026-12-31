"""Daily BTC signal review at 23:50 Asia/Hebron.

This is model tracking of manually delivered recommendations, not broker execution.
Window: previous 23:50 (exclusive) to this 23:50 (inclusive), local time.
"""
from datetime import datetime, time, timedelta
import logging
from math import isfinite
from zoneinfo import ZoneInfo

from v4_btc_followups import JOURNAL_KEY, load_signals

LOG = logging.getLogger("laith.v4.btc.daily")
LOCAL = ZoneInfo("Asia/Hebron")
AT = time(23, 50)
LAST_KEY = "v4_btc_daily_last"
CATCH_UP = 12 * 3600


def due_boundary(now):
    """Most recent 23:50 local that is not in the future."""
    local = now.astimezone(LOCAL)
    day = local.date() if local.time() >= AT else local.date() - timedelta(days=1)
    return datetime.combine(day, AT, LOCAL)


def classify(event):
    """Reaching TP1 is a success, even if a later protective stop closes the model."""
    if event.get("tp1_seen"):
        return "win"
    reason = event.get("event")
    if reason in ("MODEL_TP3", "MODEL_TP2"):
        return "win"
    if reason == "MODEL_STOP":
        return "loss"
    if reason == "MODEL_INVALIDATED":
        return "cancelled"
    if reason == "MODEL_EXPIRED_UNSCORED":
        return "expired"
    return "unverified"


def _valid_r(event):
    value = event.get("r_multiple")
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and isfinite(float(value)))


def summarize(store, start, end):
    signals, closes = {}, {}
    for event in store.get(JOURNAL_KEY) or []:
        if not isinstance(event, dict) or not event.get("id"):
            continue
        key = event["id"]
        if event.get("kind") == "SIGNAL":
            signals.setdefault(key, event)
        elif event.get("kind") == "CLOSE":
            # Keep the first close if a restart replayed a journal write.
            closes.setdefault(key, event)

    low, high = start.timestamp(), end.timestamp()
    in_window = {
        key: signal for key, signal in signals.items()
        if low < float(signal.get("created", 0)) <= high
    }
    open_ids = {
        item.get("id") for item in load_signals(store)
        if isinstance(item, dict) and item.get("status") == "OPEN"
        and low < float(item.get("created", 0)) <= high
    }

    result = {}
    for lane in ("M15", "M5", "TOTAL"):
        selected = {
            key: signal for key, signal in in_window.items()
            if lane == "TOTAL" or signal.get("lane", "M15") == lane
        }
        row = {
            "signals": len(selected),
            "win": 0, "loss": 0, "cancelled": 0, "expired": 0,
            "unverified": 0, "open": sum(key in open_ids for key in selected),
            "net_r": 0.0, "r_count": 0, "closed": 0,
        }
        for key in selected:
            event = closes.get(key)
            if not event or not low < float(event.get("closed", 0)) <= high:
                continue
            row["closed"] += 1
            row[classify(event)] += 1
            if _valid_r(event):
                row["net_r"] += float(event["r_multiple"])
                row["r_count"] += 1

        decided = row["win"] + row["loss"]
        row["denominator"] = decided
        row["win_rate"] = row["win"] / decided * 100 if decided else None
        result[lane] = row
    return result


def _block(title, row):
    rate = (f"{row['win_rate']:.1f}% ({row['win']} من {row['denominator']})"
            if row["denominator"] else "غير متاح — لا توجد نتائج محسومة")
    net = f"{row['net_r']:+.2f}R من {row['r_count']} نتيجة" if row["r_count"] else "غير متاح"
    return (
        f"<b>{title}</b>\n"
        f"📨 الإشارات: <b>{row['signals']}</b> · ⏳ المفتوحة: {row['open']}\n"
        f"🟢 نجاح TP1: <b>{row['win']}</b> · 🔴 خسارة: <b>{row['loss']}</b>\n"
        f"📊 نسبة النجاح: <b>{rate}</b>\n"
        f"🧱 ملغاة: {row['cancelled']} ·⌛ منتهية: {row['expired']} · ⚠️ غير محسومة: {row['unverified']}\n"
        f"📐 صافي R النموذجي: <b>{net}</b>\n"
        "━━━━━━━━━━━━━━\n"
    )


def build_report(store, end, extra=""):
    end = end.astimezone(LOCAL)
    start = datetime.combine(end.date() - timedelta(days=1), AT, LOCAL)
    data = summarize(store, start, end)
    return (
        f"<b>₿ تقرير البيتكوين اليومي · {end:%Y-%m-%d}</b>\n"
        f"<i>الفترة: {start:%d/%m %H:%M} ← {end:%d/%m %H:%M} · توقيت فلسطين</i>\n"
        "━━━━━━━━━━━━━━\n"
        + _block("🟦 نظام 15 دقيقة — M15", data["M15"])
        + _block("🟪 نظام 5 دقائق — M5", data["M5"])
        + _block("📌 الإجمالي", data["TOTAL"])
        + "<b>💰 التنفيذ الفعلي</b>\n"
        "غير متاح: هذا البوت يتابع توصيات يدوية ولا يسجل تعبئة أو أرباح حساب وسيط.\n\n"
        + (extra or "")
        + "\n<i>النجاح يُحتسب بمجرد وصول الإشارة إلى TP1. المفتوحة لا تدخل في النسبة. "
          "R نتيجة نموذجية منفصلة، وليس ربحاً بالدولار أو إثبات تنفيذ.</i>"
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
