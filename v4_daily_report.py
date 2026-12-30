"""Daily V4 Telegram performance report (Palestine local time)."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
import json

TZ = ZoneInfo("Asia/Hebron")


def _rows(store, table):
    return [json.loads(row[0]) for row in store.db.execute(f"SELECT data FROM {table} ORDER BY rowid")]


def _closed_stats(rows):
    closed = [t for t in rows if t.get("status") == "closed"]
    measured = [t for t in closed if isinstance(t.get("r"), (int, float))]
    # TP1 is a success milestone for official M15 trades, even when
    # the later protective stop closes at breakeven. Keep R/P&L unchanged.
    wins = sum(bool(t.get("tp1_hit")) or float(t["r"]) > 0 for t in measured)
    losses = sum(not bool(t.get("tp1_hit")) and float(t["r"]) < 0 for t in measured)
    flats = sum(not bool(t.get("tp1_hit")) and float(t["r"]) == 0 for t in measured)
    partial = sum(bool(t.get("partial") or t.get("outcome") in ("PARTIAL", "partial")) for t in closed)
    net_r = sum(float(t["r"]) for t in measured)
    return {
        "closed": len(closed), "wins": wins, "losses": losses, "flat": flats,
        "partial": partial, "open": sum(t.get("status") in ("active", "open", "pending") for t in rows),
        "cancelled": sum(t.get("status") in ("cancelled", "canceled", "expired", "undelivered") for t in rows),
        "win_rate": (wins / len(measured) * 100) if measured else None,
        "net_r": net_r, "measured": len(measured),
    }


def _line(label, stats):
    rate = "—" if stats["win_rate"] is None else f'{stats["win_rate"]:.1f}%'
    return (f'{label}: {stats["closed"]} مغلقة | 🟢 {stats["wins"]} ربح | '
            f'🔴 {stats["losses"]} خسارة | 🟡 {stats["partial"]} جزئية | '
            f'⏳ {stats["open"]} مفتوحة | 🚫 {stats["cancelled"]} ملغاة\n'
            f'نسبة الفوز: {rate} | صافي النتيجة: {stats["net_r"]:+.2f}R')


def build_daily_report(store, now=None):
    now = (now or datetime.now(TZ)).astimezone(TZ)
    start = datetime.combine(now.date(), time.min, TZ).timestamp()
    end = (datetime.combine(now.date(), time.min, TZ) + timedelta(days=1)).timestamp()

    official = _rows(store, "v4_paper")
    quick = _rows(store, "v4_quick_paper")
    def today(rows):
        return [t for t in rows if start <= float(t.get("created", t.get("announced", 0)) or 0) < end]

    official_today, quick_today = today(official), today(quick)
    active_official = store.get("v4_active")
    if active_official and active_official.get("status") in ("active", "open", "pending"):
        official_today = official_today + [active_official]

    sections = [
        "📊 <b>التقرير اليومي — Laith V4</b>",
        f"📅 {now.strftime('%Y-%m-%d')} | 🕚 11:50 مساءً — توقيت فلسطين",
        "",
        "⚡ <b>الصفقات السريعة M5</b>",
        _line("اليوم", _closed_stats(quick_today)),
        _line("الإجمالي", _closed_stats(quick)),
        "",
        "📈 <b>الصفقات الرسمية M15</b>",
        _line("اليوم", _closed_stats(official_today)),
        _line("الإجمالي", _closed_stats(official)),
    ]

    calendar = store.get("calendar") or {}
    events = calendar.get("events") or []
    todays_events = []
    for event in events:
        try:
            event_time = datetime.fromtimestamp(float(event["time"]), TZ)
        except (KeyError, TypeError, ValueError, OSError):
            continue
        if event_time.date() == now.date():
            todays_events.append((event_time, event))

    sections += ["", "📰 <b>الأخبار الاقتصادية المؤثرة</b>"]
    if todays_events:
        for event_time, event in todays_events[:8]:
            title = str(event.get("title") or "حدث اقتصادي").replace("<", "").replace(">", "")[:140]
            sections.append(f"• {event_time.strftime('%H:%M')} — {title} (تأثير مرتفع)")
        sections.append("التوقعات/النتائج الفعلية: تقويم الأخبار المحفوظ لا يوفّر قراءة التوقع والفعلي؛ لذلك لم تُختلق أرقام أو نتائج.")
    elif calendar:
        sections.append("لا توجد أحداث USD عالية التأثير مسجلة لهذا اليوم.")
    else:
        sections.append("بيانات التقويم غير متاحة/غير محفوظة اليوم؛ لا يمكن تأكيد الأحداث أو نتائجها.")

    sections += [
        "",
        "📌 <b>ملخص الأداء</b>",
        f'إجمالي الصفقات المغلقة: {len([t for t in quick + official if t.get("status") == "closed"])}',
        "التقرير مبني على سجل V4 الورقي فقط، ولا يتضمن النفط أو بيانات بوت البيتكوين.",
    ]
    return "\n".join(sections)
