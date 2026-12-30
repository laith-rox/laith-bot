"""Daily V4 performance report for trades generated on the Palestine-local day."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
import json

TZ = ZoneInfo("Asia/Hebron")


def _rows(store, table):
    return [json.loads(row[0]) for row in store.db.execute(f"SELECT data FROM {table} ORDER BY rowid")]


def _closed_stats(rows):
    closed = [t for t in rows if t.get("status") == "closed"]
    measured = []
    for trade in closed:
        try:
            value = float(trade.get("r"))
        except (TypeError, ValueError):
            continue
        if value == value and abs(value) != float("inf"):
            measured.append((trade, value))
    wins = sum(bool(t.get("tp1_hit")) or value > 0 for t, value in measured)
    losses = sum(not bool(t.get("tp1_hit")) and value < 0 for t, value in measured)
    flats = sum(not bool(t.get("tp1_hit")) and value == 0 for t, value in measured)
    partial = sum(bool(t.get("partial") or t.get("outcome") in ("PARTIAL", "partial")) for t in closed)
    open_count = sum(t.get("status") in ("active", "open", "pending") for t in rows)
    cancelled = sum(t.get("status") in ("cancelled", "canceled", "expired", "undelivered") for t in rows)
    unresolved = max(0, len(closed) - len(measured))
    net_r = sum(value for _, value in measured)
    return {
        "total": len(rows), "closed": len(closed), "wins": wins, "losses": losses,
        "flat": flats, "partial": partial, "open": open_count,
        "cancelled": cancelled, "unresolved": unresolved,
        "win_rate": (wins / len(measured) * 100) if measured else None,
        "net_r": net_r, "measured": len(measured),
    }


def _line(label, stats):
    rate = "—" if stats["win_rate"] is None else f'{stats["win_rate"]:.1f}%'
    return (
        f'{label}: {stats["total"]} مسجلة | {stats["closed"]} مغلقة | '
        f'🟢 {stats["wins"]} نجاح | 🔴 {stats["losses"]} خسارة | '
        f'⚪ {stats["flat"]} تعادل | ⏳ {stats["open"]} مفتوحة | '
        f'🚫 {stats["cancelled"]} ملغاة | ⚠️ {stats["unresolved"]} غير محسومة\n'
        f'نسبة النجاح: {rate} | صافي النتيجة: {stats["net_r"]:+.2f}R'
    )


def build_daily_report(store, now=None):
    now = (now or datetime.now(TZ)).astimezone(TZ)
    start = datetime.combine(now.date(), time.min, TZ).timestamp()
    end = (datetime.combine(now.date(), time.min, TZ) + timedelta(days=1)).timestamp()

    def generated_today(rows):
        result = []
        for trade in rows:
            try:
                created = float(trade.get("created", trade.get("announced", 0)) or 0)
            except (TypeError, ValueError):
                continue
            if start <= created < end:
                result.append(trade)
        return result

    official_today = generated_today(_rows(store, "v4_paper"))
    quick_today = generated_today(_rows(store, "v4_quick_paper"))
    active_official = store.get("v4_active")
    if isinstance(active_official, dict) and active_official.get("status") in ("active", "open", "pending"):
        try:
            created = float(active_official.get("created", active_official.get("announced", 0)) or 0)
        except (TypeError, ValueError):
            created = 0
        if start <= created < end and not any(t.get("id") == active_official.get("id") for t in official_today):
            official_today.append(active_official)

    sections = [
        "📊 <b>التقرير اليومي — Laith V4 | الذهب</b>",
        f"📅 {now.strftime('%Y-%m-%d')} | 🕚 11:50 مساءً — توقيت فلسطين",
        "",
        "⚡ <b>الصفقات السريعة M5</b>",
        _line("نتائج اليوم", _closed_stats(quick_today)),
        "",
        "📈 <b>الصفقات الرسمية M15</b>",
        _line("نتائج اليوم", _closed_stats(official_today)),
        "",
        "📌 الوصول إلى TP1 يُحتسب نجاحًا حتى لو أُغلقت الصفقة لاحقًا على التعادل. "
        "نسبة النجاح منفصلة عن صافي R؛ والصفقات المفتوحة تُنسب ليوم صدور الإشارة.",
    ]
    return "\n".join(sections)
