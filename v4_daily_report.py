"""Daily V4 performance report for Telegram (paper trades only)."""
from datetime import datetime
from zoneinfo import ZoneInfo
import math

LOCAL = ZoneInfo("Asia/Hebron")
PARTIAL_OUTCOMES = {"TP1", "PARTIAL", "TP1_ONLY", "PROTECTED_STOP", "BREAKEVEN_AFTER_TP1"}
CANCELLED_STATUSES = {"cancelled", "canceled", "expired", "void"}


def _stamp(trade):
    for key in ("announced", "created", "time"):
        value = trade.get(key)
        if isinstance(value, (int, float)) and math.isfinite(value):
            return datetime.fromtimestamp(value, LOCAL).date()
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                return parsed.astimezone(LOCAL).date() if parsed.tzinfo else parsed.replace(tzinfo=LOCAL).date()
            except ValueError:
                pass
    return None


def _summary(rows):
    rows = list(rows or [])
    wins = losses = partial = cancelled = open_count = unmeasured = 0
    net_r = 0.0
    measured = 0
    for trade in rows:
        status = str(trade.get("status") or "").lower()
        outcome = str(trade.get("outcome") or "").upper()
        if status in ("active", "pending", "open", "uncertain_delivery"):
            open_count += 1
            continue
        if status in CANCELLED_STATUSES:
            cancelled += 1
            continue
        if status != "closed":
            unmeasured += 1
            continue
        try:
            r_value = float(trade.get("r"))
            if not math.isfinite(r_value):
                raise ValueError
        except (TypeError, ValueError):
            unmeasured += 1
            continue
        measured += 1
        net_r += r_value
        if outcome in PARTIAL_OUTCOMES:
            partial += 1
        elif r_value > 0:
            wins += 1
        elif r_value < 0:
            losses += 1
        else:
            unmeasured += 1
    denominator = wins + losses + partial
    return {
        "signals": len(rows), "wins": wins, "losses": losses,
        "partial": partial, "cancelled": cancelled, "open": open_count,
        "unmeasured": unmeasured, "measured": measured,
        "win_rate": (wins / denominator * 100) if denominator else None,
        "net_r": net_r,
    }


def _line(label, rows):
    s = _summary(rows)
    rate = "غير متاح" if s["win_rate"] is None else f'{s["win_rate"]:.1f}%'
    return (
        f"<b>{label}</b>\n"
        f"الإشارات: {s['signals']} · رابحة: {s['wins']} · خاسرة: {s['losses']}\n"
        f"جزئية: {s['partial']} · ملغاة: {s['cancelled']} · مفتوحة: {s['open']}\n"
        f"غير محسومة: {s['unmeasured']} · الفوز: {rate}\n"
        f"صافي R: {s['net_r']:+.2f}R"
    )


def build_daily_report(paper, store, now):
    """Build both today's and cumulative M5/M15 stats from V4's own SQLite tables."""
    today = now.astimezone(LOCAL).date()
    quick_all = paper._quick_rows()
    official_all = paper._paper_rows()
    quick_today = [t for t in quick_all if _stamp(t) == today]
    official_today = [t for t in official_all if _stamp(t) == today]

    decision = store.get("v4_last_analysis", {}) or {}
    research = decision.get("v4", {}) or {}
    support = research.get("nearest_support") or {}
    resistance = research.get("nearest_resistance") or {}
    macro = store.get("v4_macro", {}) or {}
    forecast = store.get("v4_news_forecast") or store.get("v4_news_prediction")
    if isinstance(forecast, dict):
        news_text = str(forecast.get("summary") or forecast.get("outlook") or forecast.get("text") or "توقع الخبر غير متاح")
    elif isinstance(forecast, str) and forecast.strip():
        news_text = forecast.strip()
    else:
        news_text = "لا يوجد توقع أخبار محفوظ في سجل V4 وقت إعداد التقرير."

    date_label = today.strftime("%Y-%m-%d")
    return (
        "📊 <b>تقرير أداء الذهب V4</b>\n"
        f"🗓️ {date_label} · 11:50 مساءً بتوقيت فلسطين\n"
        "━━━━━━━━━━━━\n"
        "📅 <b>نتائج اليوم</b>\n"
        + _line("⚡ M5 — الصفقات السريعة", quick_today) + "\n\n"
        + _line("🎯 M15 — الصفقات الرسمية", official_today) + "\n\n"
        + _line("📌 المجموع اليومي", quick_today + official_today) + "\n"
        "━━━━━━━━━━━━\n"
        "📚 <b>المجموع التراكمي</b>\n"
        + _line("⚡ M5 — الصفقات السريعة", quick_all) + "\n\n"
        + _line("🎯 M15 — الصفقات الرسمية", official_all) + "\n\n"
        + _line("📌 المجموع الكلي", quick_all + official_all) + "\n"
        "━━━━━━━━━━━━\n"
        "🧭 <b>حالة السوق وقت التقرير</b>\n"
        f"الاتجاه: {decision.get('side', 'غير متاح')} · "
        f"التذبذب: {research.get('volatility_regime', 'غير متاح')}\n"
        f"الماكرو: {research.get('macro_alignment') or macro.get('alignment') or 'غير متاح'}\n"
        f"الدعم: {support.get('center', '—')} · المقاومة: {resistance.get('center', '—')}\n"
        f"📰 <b>توقعات الأخبار:</b> {news_text}\n"
        "━━━━━━━━━━━━\n"
        "ℹ️ نسبة الفوز = الرابحة ÷ (الرابحة + الخاسرة + الجزئية). "
        "صافي R محسوب من النتائج الورقية المسجلة، وليس أرباح حساب الوسيط."
    )
