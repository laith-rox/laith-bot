"""Telegram pairing and paper-trade notifications for Laith V4.

This transport is isolated from the official bot. It only reports V4 paper/research
state and never sends broker orders.
"""
import hashlib
import logging
import time

from transport import Telegram
from v4_btc_followups import btc_stats_message, btc_status_message

LOG = logging.getLogger("laith.v4.telegram")


def _fmt(value):
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return "—"


def _quick_history_line(trade):
    try:
        sample = int(trade.get("historical_sample", 0) or 0)
    except (TypeError, ValueError):
        sample = 0
    rate = trade.get("historical_positive_rate")
    positive = trade.get("historical_positive")
    if sample > 0 and rate is not None:
        return (
            f"📚 النتائج المرصودة: <b>{positive}/{sample} موجبة ({rate}%)</b> "
            "— وصف تاريخي للعينة، وليس احتمال نجاح للصفقة الحالية."
        )
    return "📚 النتائج المرصودة: لا توجد عينة مقاسة كافية بعد."


def _strength_adjustment_line(trade):
    raw = trade.get("raw_strength")
    shown = trade.get("strength")
    adjustments = trade.get("strength_adjustments") or []
    if raw and shown and raw != shown:
        reason = " — ".join(str(x) for x in adjustments) if adjustments else "معايرة المخاطرة"
        return f"🧭 القوة الخام: {raw} → المعروضة: <b>{shown}</b> ({reason})"
    return None


def welcome_message():
    return (
        "🧠 <b>Laith V4 — النظام التحليلي الجديد</b>\n\n"
        "📡 إشارات الذهب عبر Telegram فقط؛ تنفيذ الصفقات يدوي على MT5.\n"
        "🎯 نبحث عن فرص السوق ولا نفرض صفقة في كل فترة.\n"
        "🟢 الدخول لا يُعرض إلا بعد التحقق من السعر والاتجاه والمخاطرة.\n"
        "🟡 عند عدم اكتمال الشروط: انتظار، وليس أمر دخول.\n"
        "⚠️ لا توجد صفقات مضمونة ولا توصيات فول مارجن.\n"
        "🔧 قدرات تحليل الجلسات والأخبار والحماية المتقدمة قيد التطوير والاختبار؛ "
        "لن نعرضها كأنها مفعّلة قبل اكتمالها.\n\n"
        "الأوامر:\n"
        "/status — آخر تحليل وحالة V4\n"
        "/stats — نتائج الصفقات الرسمية المسجلة\n"
        "/quickstats — نتائج الصفقات السريعة المسجلة\n"
        "/btcstatus — حالة تحليل البيتكوين ومتابعته\n"
        "/btcstats — إحصاءات نتائج البيتكوين الافتراضية"
    )


def status_message(store):
    decision = store.get("v4_last_analysis", {}) or {}
    research = decision.get("v4", {}) or {}
    structure = store.get("v4_last_structure", {}) or {}
    correction = structure.get("correction", {}) or {}
    risk = structure.get("risk", {}) or {}
    active = store.get("v4_active")
    quick = store.get("v4_quick_last") or {}
    continuation = store.get("v4_last_continuation") or {}
    side = decision.get("side", "WAIT")
    reason = decision.get("reason", "—")
    market_state = store.get("v4_market_status") or "UNKNOWN"
    gold_gate_reasons = {
        "BROKER_CALENDAR_UNVERIFIED": "جلسات وسيط الذهب غير موثقة",
        "BROKER_SESSION_CLOSED": "جلسة وسيط الذهب مغلقة",
        "NEWS_CALENDAR_UNVERIFIED": "تقويم الأخبار غير موثق",
        "WEEKEND_CLOSED": "إغلاق نهاية الأسبوع",
        "DAILY_BREAK_CLOSED": "استراحة السوق اليومية",
    }
    lines = [
        "📊 <b>حالة Laith V4</b>",
        f"حالة سوق الذهب: <b>{market_state if market_state in gold_gate_reasons or market_state == 'OPEN' else 'UNKNOWN'}</b>",
    ]
    if market_state in gold_gate_reasons:
        lines.append(f"⛔️ لا توجد إشارة دخول ذهب: {gold_gate_reasons[market_state]}.")
    lines.extend([
        f"القرار الرسمي: <b>{side}</b>",
        f"السبب: {reason}",
        f"الجلسة: {research.get('session', '—')}",
        f"التذبذب: {research.get('volatility_regime', '—')} ({research.get('volatility_percentile', '—')}%)",
        f"الماكرو: {research.get('macro_alignment', '—')}",
        f"الدعم: {_fmt((structure.get('support') or {}).get('center'))}",
        f"المقاومة: {_fmt((structure.get('resistance') or {}).get('center'))}",
        f"التصحيح: {correction.get('direction', '—')} / {correction.get('strength', '—')}",
        f"وقف هيكلي مرجعي: {_fmt(risk.get('stop'))}",
    ])
    if active:
        lines.extend([
            "",
            "✅ <b>صفقة V4 الرسمية الورقية قائمة</b>",
            f"الاتجاه: {active.get('side', '—')}",
            f"الدخول: {_fmt(active.get('entry'))}",
            f"الوقف: {_fmt(active.get('stop'))}",
            f"TP1: {_fmt(active.get('tp1'))}",
            f"TP2: {_fmt(active.get('tp2'))}",
        ])
        if continuation:
            lines.extend([
                f"استمرارية آخر فحص: <b>{continuation.get('state', '—')}</b>",
                f"الشروط: {continuation.get('score', '—')}/7 = {continuation.get('condition_percent', '—')}%",
            ])
    else:
        lines.extend(["", "لا توجد صفقة رسمية ورقية قائمة حاليًا."])
    if quick:
        lines.extend([
            "",
            "⚡ <b>آخر صفقة سريعة</b>",
            f"الاتجاه: {quick.get('side', '—')} | القوة المعروضة: {quick.get('strength', '—')}",
            f"المخاطرة: {quick.get('risk_level', '—')}",
            f"الشروط: {quick.get('score', '—')}/7 = {quick.get('condition_percent', '—')}%",
        ])
        adjusted = _strength_adjustment_line(quick)
        if adjusted:
            lines.append(adjusted)
        lines.extend([
            _quick_history_line(quick),
            f"RSI: {_fmt(quick.get('rsi'))}",
            f"الدخول: {_fmt(quick.get('entry'))} | الهدف: {_fmt(quick.get('target'))}",
        ])
    return "\n".join(lines)


def stats_message(store):
    stats = store.get("v4_stats", {}) or {}
    measured = stats.get("measured", 0)
    return (
        "📈 <b>إحصاءات V4 الرسمية الورقية</b>\n"
        f"الصفقات المقاسة: {measured}\n"
        f"صافي R: {stats.get('net_r', 0.0):.3f}\n"
        f"Max Drawdown (R): {stats.get('max_drawdown_r', 0.0):.3f}\n"
        f"إجمالي المحفوظ: {stats.get('all_saved_trades', 0)}\n\n"
        "هذه نتائج تجريبية ولا تثبت أداءً مستقبليًا."
    )


def quick_stats_message(store):
    stats = store.get("v4_quick_stats", {}) or {}
    return (
        "⚡ <b>إحصاءات الصفقات السريعة — V4</b>\n"
        f"الإشارات المحفوظة: {stats.get('saved', 0)}\n"
        f"الصفقات المقاسة: {stats.get('measured', 0)}\n"
        f"صافي R: {stats.get('net_r', 0.0):.3f}\n"
        f"Max Drawdown (R): {stats.get('max_drawdown_r', 0.0):.3f}\n\n"
        "القوة ونسبة الشروط تصف اكتمال القواعد، وليست احتمال نجاح."
    )


def manual_risk_line(trade, broker_specs=None, risk_budget_usd=None):
    """Manual-only lot ceiling; never infer contract details or silently size orders."""
    from v4_manual_risk_budget import manual_risk_budget
    if not isinstance(broker_specs, dict) or risk_budget_usd is None:
        return "📐 حجم اللوت: غير محسوب — مواصفات عقد الوسيط وميزانية المخاطرة غير موثقة."
    result = manual_risk_budget(
        side=trade.get("side"), entry=trade.get("entry"), stop=trade.get("stop"),
        risk_budget_usd=risk_budget_usd,
        contract_oz_per_lot=broker_specs.get("contract_oz_per_lot"),
        usd_per_quote_unit=broker_specs.get("usd_per_quote_unit"),
        lot_step=broker_specs.get("lot_step"), min_lot=broker_specs.get("min_lot"),
        max_lot=broker_specs.get("max_lot"),
    )
    if result["status"] != "ADVISORY":
        return "📐 حجم اللوت: انتظار — لا توجد مواصفات/ميزانية موثوقة أو حجم آمن ضمن الحد."
    return (f"📐 سقف اللوت اليدوي: {result['lot_ceiling']:.4f} | "
            f"مخاطرة الوقف التقديرية: ${result['estimated_stop_risk_usd']:.2f} "
            "(لا تشمل السبريد والانزلاق والعمولات؛ ليست أمر تنفيذ).")


def quick_message(trade):
    """Compact color-priority quick alert; strategy and trade logic are untouched."""
    risk_level = trade.get("risk_level", "—")
    risk_number = "⛔️⑤" if risk_level in ("مرتفعة", "متوسطة") else "🟢⑤"
    reasons = trade.get("risk_reasons") or []
    entry_status = ("🔴 <b>لا تدخل الآن — سعر حي غير مؤكد</b>"
                    if trade.get("delayed_reference") or not trade.get("current_five_minute_candle")
                    else f"🟢 <b>دخول الآن — {trade.get('side', '—')}</b>")
    reason_text = f" — {str(reasons[0])}" if reasons else ""
    return (
        f"{entry_status} | V4 سريع 5د\n"
        f"🔵① القوة: <b>{trade.get('strength', '—')}</b> — {trade.get('score', '—')}/7\n"
        f"🟠② سعر الدخول المرجعي: <b>{_fmt(trade.get('entry'))}</b>\n"
        f"🔴③ وقف الخسارة: <b>{_fmt(trade.get('stop'))}</b>\n"
        f"🟢④ الهدف: <b>{_fmt(trade.get('target'))}</b> | R:R 1:{float(trade.get('rr', 0)):.2f}\n"
        f"{risk_number} المخاطرة: <b>{risk_level}</b>{reason_text}\n"
        f"🔵⑥ الشروط: <b>{trade.get('score', '—')}/7</b>\n"
        f"{manual_risk_line(trade, trade.get('verified_broker_specs'), trade.get('risk_budget_usd'))}\n"
        "📄 إشارة ورقية فقط، ليست أمر تنفيذ؛ تحقق من السعر الحالي قبل أي صفقة."
    )

def quick_no_entry_message(reason=None):
    """Plain-language WAIT notice, sent only on state transitions."""
    descriptions = {
        "quick_5m_wait": "شروط الدخول غير مكتملة",
        "quick_candle_time_not_aligned": "توقيت السعر غير موثوق",
        "degraded_reference_requires_7_of_7": "السعر الحي غير متاح وقوة الإشارة أقل من 7/7",
        "degraded_reference_requires_higher_alignment": "الاتجاه الأكبر لا يؤكد الدخول",
        "degraded_reference_cached_market": "بيانات السوق مخزنة وليست حديثة بما يكفي",
        "market_quote_stale": "السعر الحالي غير موثوق",
    }
    detail = descriptions.get(reason, "لا توجد فرصة مؤكدة حاليًا")
    return f"🔴 <b>لا تدخل الآن — V4 سريع 5د</b>\nالسبب: {detail}\n📄 متابعة إشارات ورقية فقط"


def continuation_message(snapshot):
    state = snapshot.get("state", "—")
    marker = "✅" if state == "قوية" else "🟡" if state == "متوسطة" else "🟠" if state == "ضعيفة" else "🔴"
    notes = []
    if snapshot.get("opposite_official"):
        notes.append("اتجاه رسمي معاكس")
    if snapshot.get("adverse_correction"):
        notes.append("تصحيح قوي عكس الصفقة")
    if snapshot.get("failed_break"):
        notes.append("كسر فاشل")
    warning = ("\n⚠️ " + " — ".join(notes[:2])) if notes else ""
    tp1_text = "✅" if snapshot.get("tp1_hit") else "⏳"
    return (
        "🔄 <b>تحديث 5د — صفقة V4</b>\n"
        f"🔴① الوقف الحالي: <b>{_fmt(snapshot.get('stop'))}</b>\n"
        f"🔵② الاستمرارية: <b>{state}</b> {marker} — {snapshot.get('score', '—')}/7\n"
        f"🟠③ السعر / الدخول: {_fmt(snapshot.get('price'))} / {_fmt(snapshot.get('entry'))}\n"
        f"🟢④ TP1: {_fmt(snapshot.get('tp1'))} {tp1_text}\n"
        f"🟢⑤ TP2: {_fmt(snapshot.get('tp2'))}\n"
        f"🟡⑥ التصحيح: {snapshot.get('correction_direction', '—')} / {snapshot.get('correction_strength', '—')}"
        f"{warning}\n"
        "📄 تحديث متابعة ورقي — بدون ضمان"
    )


def paper_open_message(trade):
    research = trade.get("research_v4") or {}
    return (
        "✅ <b>صفقة V4 الرسمية — ورقية</b>\n"
        f"🔵① القوة: <b>{trade.get('signal_strength', '—')}</b> — {trade.get('signal_score', '—')}/{trade.get('signal_total', 7)}\n"
        f"🟠② الدخول: <b>{_fmt(trade.get('entry'))}</b>\n"
        f"🔴③ وقف الخسارة: <b>{_fmt(trade.get('stop'))}</b>\n"
        f"🟢④ الهدف 1: <b>{_fmt(trade.get('tp1'))}</b>\n"
        f"🟢⑤ الهدف 2: <b>{_fmt(trade.get('tp2'))}</b>\n"
        f"🔵⑥ الاتجاه: <b>{trade.get('side', '—')}</b> | الجلسة: {research.get('session', '—')}\n"
        f"🟡⑦ الحالة: كسر {research.get('breakout_state', '—')} | ماكرو {research.get('macro_alignment', '—')}\n"
        "📄 صفقة بحثية ورقية — ليست تنفيذًا حقيقيًا"
    )


def paper_close_message(trade, stats):
    outcome = trade.get("outcome", "—")
    outcome_marker = "🟢" if outcome == "TP2" else "🔴" if outcome in ("STOP", "PROTECTED_STOP") else "🟡"
    return (
        "🏁 <b>إغلاق صفقة V4</b>\n"
        f"{outcome_marker}① النتيجة: <b>{outcome}</b>\n"
        f"🔵② الاتجاه: {trade.get('side', '—')}\n"
        f"🔵③ R للصفقة: {trade.get('r', '—')}\n"
        f"🔵④ صافي R: {stats.get('net_r', 0.0):.3f}\n"
        "📄 نتيجة ورقية/تجريبية"
    )


class V4Telegram:
    def __init__(self, token, store, chat_id=None, pair_code=None, client_cls=Telegram):
        self.store = store
        self.pair_code = str(pair_code or "").strip()
        self._recent_message_hashes = {}
        # Durable, cross-process duplicate guard. The SQLite database is on the
        # service's persistent volume and BEGIN IMMEDIATE makes claim atomic.
        if hasattr(self.store, "db"):
            self.store.db.execute(
                "CREATE TABLE IF NOT EXISTS telegram_message_dedupe "
                "(fingerprint TEXT PRIMARY KEY, claimed_at REAL NOT NULL)"
            )
            self.store.db.commit()
        self.client = None
        if token:
            saved = str(chat_id or store.get("v4_telegram_chat_id") or "0")
            self.client = client_cls(token, saved)
            if chat_id:
                self.store.set("v4_telegram_chat_id", str(chat_id))

    def paired_chat(self):
        return str(self.store.get("v4_telegram_chat_id") or "")

    def _claim_message(self, chat_id, message):
        fingerprint = hashlib.sha256(
            (str(chat_id) + "\\0" + str(message).strip()).encode("utf-8")
        ).hexdigest()
        now = time.time()
        window = 120.0
        db = getattr(self.store, "db", None)
        if db is not None:
            with db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT claimed_at FROM telegram_message_dedupe WHERE fingerprint=?",
                    (fingerprint,),
                ).fetchone()
                if row and now - float(row[0]) < window:
                    return None
                db.execute(
                    "INSERT INTO telegram_message_dedupe(fingerprint, claimed_at) VALUES (?, ?) "
                    "ON CONFLICT(fingerprint) DO UPDATE SET claimed_at=excluded.claimed_at",
                    (fingerprint, now),
                )
                db.execute(
                    "DELETE FROM telegram_message_dedupe WHERE claimed_at < ?",
                    (now - 86400,),
                )
            return (fingerprint, now, True)
        previous = self._recent_message_hashes.get(fingerprint)
        if previous is not None and now - previous < window:
            return None
        self._recent_message_hashes[fingerprint] = now
        return (fingerprint, now, False)

    def _release_message_claim(self, claim):
        fingerprint, claimed_at, durable = claim
        if durable:
            with self.store.db:
                self.store.db.execute(
                    "DELETE FROM telegram_message_dedupe WHERE fingerprint=? AND claimed_at=?",
                    (fingerprint, claimed_at),
                )
        elif self._recent_message_hashes.get(fingerprint) == claimed_at:
            self._recent_message_hashes.pop(fingerprint, None)

    def send(self, message):
        if not self.client:
            return False
        chat_id = self.paired_chat()
        if not chat_id:
            return False
        claim = self._claim_message(chat_id, message)
        if claim is None:
            LOG.warning("telegram_duplicate_suppressed window_seconds=120")
            return False
        self.client.chat_id = chat_id
        outcome = self.client.send(message)
        # Only release a claim when Telegram explicitly rejected the request.
        # Keep uncertain outcomes locked to avoid a second copy after a timeout.
        if outcome.status in ("failed", "retry"):
            self._release_message_claim(claim)
        LOG.info("telegram_delivery status=%s message_id=%s error=%s", outcome.status, outcome.message_id, outcome.error)
        return outcome.status == "sent"

    def send_photo(self, photo_bytes, caption=None):
        if not self.client:
            return False
        chat_id = self.paired_chat()
        if not chat_id:
            return False
        self.client.chat_id = chat_id
        outcome = self.client.send_photo(photo_bytes, caption=caption)
        LOG.info("telegram_photo_delivery status=%s message_id=%s error=%s",
                 outcome.status, outcome.message_id, outcome.error)
        return outcome.status == "sent"

    def poll(self):
        if not self.client:
            return
        offset = self.store.get("v4_telegram_update_offset", 0)
        try:
            updates = self.client.read("getUpdates", offset=offset, timeout=0, allowed_updates='[\"message\"]', limit=20)
        except RuntimeError as exc:
            LOG.warning("telegram_poll_error reason=%s", exc)
            return
        if not isinstance(updates, list):
            return
        for update in updates:
            # A malformed update must not crash the worker or advance its cursor.
            if not isinstance(update, dict):
                LOG.warning("telegram_update_invalid type=non_object")
                continue
            uid = update.get("update_id")
            # Skip replays before commands, not just when advancing the cursor.
            if type(uid) is not int:
                continue
            try:
                current_offset = max(0, int(self.store.get("v4_telegram_update_offset", 0)))
            except (TypeError, ValueError):
                current_offset = 0
            if uid < current_offset:
                continue
            message = update.get("message") or {}
            chat = message.get("chat") or {}
            sender = message.get("from") or {}
            text = (message.get("text") or "").strip()
            chat_id = str(chat.get("id") or "")
            sender_id = str(sender.get("id") or "")
            private = chat.get("type") == "private" and chat_id and chat_id == sender_id
            paired = self.paired_chat()
            words = text.split()
            command = words[0].split("@")[0].lower() if words else ""

            if private and not paired and command == "/start":
                supplied = words[1] if len(words) > 1 else ""
                if self.pair_code and supplied == self.pair_code:
                    self.store.set("v4_telegram_chat_id", chat_id)
                    self.client.chat_id = chat_id
                    self.client.send(welcome_message())
                    LOG.info("telegram_paired chat_id_suffix=%s", chat_id[-4:])
                elif self.pair_code:
                    self.client.chat_id = chat_id
                    self.client.send("🔐 كود الربط غير صحيح.")
            elif private and paired and chat_id == paired:
                self.client.chat_id = paired
                if command in ("/start", "/help"):
                    self.client.send(welcome_message())
                elif command == "/status":
                    self.client.send(status_message(self.store))
                elif command == "/stats":
                    self.client.send(stats_message(self.store))
                elif command == "/quickstats":
                    self.client.send(quick_stats_message(self.store))
                elif command == "/btcstatus":
                    self.client.send(btc_status_message(self.store))
                elif command == "/btcstats":
                    self.client.send(btc_stats_message(self.store))

            # Never rewind the cursor on overlapping/out-of-order updates.
            if type(uid) is int:
                current = self.store.get("v4_telegram_update_offset", 0)
                try:
                    current = max(0, int(current))
                except (TypeError, ValueError):
                    current = 0
                if uid + 1 > current:
                    self.store.set("v4_telegram_update_offset", uid + 1)
