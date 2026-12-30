"""Strict post-alert BTC observation journal. Read-only, never broker orders.

Every delivered manual recommendation is an independent record in SIGNALS_KEY.
Only complete 5m bars strictly AFTER the alert bar are evaluated.
Unobserved gaps and same-bar TP/SL ordering are not scored as wins/losses.
"""

from v4_btc_reversal_journal import reversal_stats_message
from datetime import datetime, timezone
import logging
from math import ceil, isfinite
from zoneinfo import ZoneInfo

LOG = logging.getLogger("laith.v4.btc.follow")
UTC = timezone.utc
LOCAL = ZoneInfo("Asia/Hebron")
# Legacy single-signal key: still mirrored for /last, chat replies and rollback.
ACTIVE_KEY = "v4_btc_observed_active"
SIGNALS_KEY = "v4_btc_signals"
JOURNAL_KEY = "v4_btc_observed_journal"
MAX_RECORDS = 1000
LANE_TTL = {"M15": 12 * 3600, "M5": 4 * 3600}
# An identical setup stays suppressed this long even if it has already closed.
REPEAT_WINDOW = 45 * 60


def _journal(store, event):
    history = store.get(JOURNAL_KEY) or []
    history.append(event)
    store.set(JOURNAL_KEY, history[-MAX_RECORDS:])


def load_signals(store):
    """All tracked records; imports the pre-upgrade single observation once."""
    records = store.get(SIGNALS_KEY)
    if records is not None:
        return records
    legacy = store.get(ACTIVE_KEY) or {}
    if legacy.get("status") != "OPEN":
        return []
    return [{"lane": "M15", "delivery": "SENT", **legacy}]


def open_signals(store):
    return [r for r in load_signals(store) if r.get("status") == "OPEN"]


def _save(store, records, now):
    records = [r for r in records if r.get("status") == "OPEN"
               or now.timestamp() - float(r.get("created", 0)) < REPEAT_WINDOW]
    store.set(SIGNALS_KEY, records)
    live = [r for r in records if r.get("status") == "OPEN"]
    shown = live or records
    if shown:
        store.set(ACTIVE_KEY, max(shown, key=lambda r: float(r.get("created", 0))))
    elif (store.get(ACTIVE_KEY) or {}).get("status") == "OPEN":
        store.set(ACTIVE_KEY, {})


def _number(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) and number > 0 else None


def find_duplicate(store, signal, now, lane="M15"):
    """Return the record describing the same opportunity, else None.

    Identity is lane + side + setup: the same structure level (within a quarter
    ATR) or practically the same entry (within half the original risk). A
    same-side setup at a new level AND a new price is a distinct opportunity.
    """
    entry = _number(signal.get("entry"))
    anchor = _number(signal.get("invalidation_level", signal.get("setup_level")))
    atr = _number(signal.get("atr15" if lane == "M15" else "atr5")) or 0.0
    for record in load_signals(store):
        if record.get("lane", "M15") != lane or record.get("side") != signal.get("side"):
            continue
        if (record.get("status") != "OPEN"
                and now.timestamp() - float(record.get("created", 0)) >= REPEAT_WINDOW):
            continue
        other = _number(record.get("anchor"))
        if anchor is not None and other is not None and abs(anchor - other) <= .25 * atr:
            return record
        old_entry = _number(record.get("entry"))
        old_sl = _number(record.get("original_sl"))
        if (entry and old_entry and old_sl
                and abs(entry - old_entry) < .5 * abs(old_entry - old_sl)):
            return record
    return None


def start_observation(store, signal, now, lane="M15", delivery="SENT"):
    """Track one model plan; it does not mean a manual trade was filled.

    Returns the new record id, or False for invalid levels or a duplicate.
    delivery="UNCONFIRMED" reserves the identity before Telegram is called.
    """
    try:
        side = signal["side"]
        entry, sl = float(signal["entry"]), float(signal["sl"])
        tp1, tp2 = float(signal["tp1"]), float(signal["tp2"])
        # The M5 card publishes two targets only; never invent a third.
        tp3 = float(signal.get("tp3", tp2)) if lane == "M15" else None
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    levels = [v for v in (entry, sl, tp1, tp2, tp3) if v is not None]
    if (side not in ("BUY", "SELL")
            or not all(isfinite(value) and value > 0 for value in levels)):
        return False
    final = tp2 if tp3 is None else tp3
    ordered = (sl < entry < tp1 <= tp2 <= final if side == "BUY"
               else final <= tp2 <= tp1 < entry < sl)
    if not ordered or find_duplicate(store, signal, now, lane):
        return False
    records = load_signals(store)
    invalidation = _number(signal.get("invalidation_level"))
    # Only a level on the losing side of entry can cancel the idea.
    if invalidation is not None and not (invalidation < entry if side == "BUY"
                                         else invalidation > entry):
        invalidation = None
    observed = {
        "id": f"btc-{lane.lower()}-{int(now.timestamp() * 1000)}-{side.lower()}",
        "lane": lane, "execution": "MANUAL_ONLY", "delivery": delivery,
        "created": float(now.timestamp()), "side": side,
        "entry": entry, "sl": sl,
        "original_sl": sl,
        "tp1": tp1, "tp2": tp2,
        "tp3": tp3,
        "anchor": _number(signal.get("invalidation_level", signal.get("setup_level"))),
        "invalidation_level": invalidation,
        "market_regime": signal.get("market_regime", {}).get("key", "UNCLASSIFIED"),
        "session": signal.get("session", "UNCLASSIFIED"),
        "setup_score": signal.get("score"),
        "checks": list(signal.get("checks") or []),
        "entry_mode": signal.get("entry_mode", "UNSPECIFIED"),
        "volatility_regime": signal.get("volatility_regime", "UNCLASSIFIED"),
        "rr_reference": signal.get("rr_reference"),
        "liquidity": dict(signal.get("liquidity") or {}),
        "brain_details": dict(signal.get("brain_details") or {}),
        "status": "OPEN", "tp1_seen": False, "tp1_alerted": False,
        "tp2_seen": False, "tp2_alerted": False, "tp3_seen": False,
        "last_bar_end": 0, "event": None,
    }
    _save(store, records + [observed], now)
    if delivery == "SENT":
        # Journal a compact, auditable snapshot of why the model emitted this signal.
        _journal(store, {"kind": "SIGNAL", **observed})
    return observed["id"]


def confirm_observation(store, signal_id, now):
    records = load_signals(store)
    for record in records:
        if record.get("id") == signal_id:
            record["delivery"] = "SENT"
            _save(store, records, now)
            _journal(store, {"kind": "SIGNAL", **record})


def discard_observation(store, signal_id, now):
    """Telegram did not accept the card, so there is nothing to track."""
    _save(store, [r for r in load_signals(store) if r.get("id") != signal_id], now)


def _hits(bar, trade):
    side = trade["side"]
    def reached(level):
        return level is not None and (bar.high >= level if side == "BUY" else bar.low <= level)
    stop = bar.low <= trade["sl"] if side == "BUY" else bar.high >= trade["sl"]
    first = not trade.get("tp1_seen") and reached(trade["tp1"])
    second = not trade.get("tp2_seen") and reached(trade["tp2"])
    third = reached(trade.get("tp3"))
    return stop, first, second, third


def _close(store, trade, reason, now, r_multiple=None):
    trade["status"] = "CLOSED"
    trade["event"] = reason
    trade["closed"] = now.timestamp()
    trade["r_multiple"] = r_multiple
    _journal(store, {"kind": "CLOSE", **trade})


def _r_at(trade, price):
    move = price - trade["entry"] if trade["side"] == "BUY" else trade["entry"] - price
    return move / abs(trade["entry"] - trade["original_sl"])


def _reference(trade):
    """Say which recommendation an update belongs to; several can be open."""
    side = "شراء" if trade["side"] == "BUY" else "بيع"
    at = datetime.fromtimestamp(trade["created"], LOCAL).strftime("%H:%M")
    return f"🔖 {trade.get('lane', 'M15')} · {side} · دخول {trade['entry']:,.2f}$ · {at}\n"


def _advance(store, trade, bars, now):
    """Apply new completed bars to one record; return (result, messages)."""
    ref = _reference(trade)
    expires = trade["created"] + LANE_TTL[trade.get("lane", "M15")]
    disclaimer = "النتيجة تحليلية فقط، لا تؤكد تنفيذ صفقة."
    messages = []

    def expire():
        _close(store, trade, "MODEL_EXPIRED_UNSCORED", now)
        messages.append(("expiry", "⌛ BTC/USD: انتهت صلاحية الإشارة دون حسم.\n" + disclaimer))
        return "expired", [(kind, ref + text) for kind, text in messages]

    def done(result):
        return result, [(kind, ref + text) for kind, text in messages]

    # A complete candle that started before Telegram delivery is never counted.
    first_allowed_start = int(ceil(trade["created"] / 300) * 300)
    prior_end = int(trade.get("last_bar_end") or first_allowed_start)
    candidates = [b for b in bars if b.start.timestamp() >= prior_end]
    for bar in candidates:
        if bar.end.timestamp() > expires:
            return expire()
        if int(bar.start.timestamp()) != prior_end:
            _close(store, trade, "DATA_GAP_UNVERIFIED", now)
            return done("gap")
        prior_end = int(bar.end.timestamp())
        trade["last_bar_end"] = prior_end
        stopped, tp1, tp2, tp3 = _hits(bar, trade)
        if stopped and (tp1 or tp2 or tp3):
            _close(store, trade, "SAME_BAR_AMBIGUOUS", now)
            return done("ambiguous")
        new_tp1, new_tp2 = tp1, tp2
        if tp1:
            trade["tp1_seen"] = True
        if tp2:
            trade["tp2_seen"] = True
        if tp3:
            trade["tp3_seen"] = True
        if stopped:
            _close(store, trade, "MODEL_STOP", now, _r_at(trade, trade["sl"]))
            messages.append(("stop",
                f"₿ نموذج متابعة BTC/USD: وصل مستوى الوقف المرجعي — {trade['sl']:,.2f}$.\n"
                "النتيجة تحليلية فقط، لا تؤكد تنفيذ صفقة أو خسارة فعلية."))
            return done("stop")
        if tp3:
            _close(store, trade, "MODEL_TP3", now, _r_at(trade, trade["tp3"]))
            messages.append(("tp3",
                f"₿ نموذج متابعة BTC/USD: وصل الهدف الثالث والأخير — {trade['tp3']:,.2f}$ 🏁\n"
                "اكتملت المتابعة الافتراضية؛ لا يثبت ذلك تنفيذ صفقة أو ربحاً فعلياً."))
            return done("tp3")
        if trade.get("tp3") is None and trade["tp2_seen"]:
            _close(store, trade, "MODEL_TP2", now, _r_at(trade, trade["tp2"]))
            messages.append(("tp2",
                f"₿ BTC/USD: وصل الهدف الثاني والأخير — {trade['tp2']:,.2f}$ 🏁\n" + disclaimer))
            return done("tp2")
        level = trade.get("invalidation_level")
        if (level is not None and prior_end % 900 == 0
                and (bar.close < level if trade["side"] == "BUY" else bar.close > level)):
            _close(store, trade, "MODEL_INVALIDATED", now, _r_at(trade, bar.close))
            messages.append(("invalidated",
                f"🧱 BTC/USD: أُلغيت الفكرة — إغلاق M15 خلف {level:,.2f}$.\n" + disclaimer))
            return done("invalidated")
        # The protective reference applies from the next completed candle.
        if new_tp1:
            trade["sl"] = trade["entry"]
        if new_tp2:
            trade["sl"] = trade["tp1"]
        if new_tp1 or new_tp2:
            milestones = []
            if new_tp1:
                milestones.append(f"وصل الهدف الأول {trade['tp1']:,.2f}$")
            if new_tp2:
                milestones.append(f"وصل الهدف الثاني {trade['tp2']:,.2f}$")
            protection = (f"الوقف النموذجي أصبح عند الهدف الأول {trade['tp1']:,.2f}$."
                          if trade["tp2_seen"] else
                          f"الوقف النموذجي أصبح عند الدخول {trade['entry']:,.2f}$.")
            messages.append(("milestone",
                "₿ BTC/USD: " + " + ".join(milestones) + " ✅\n"
                + "🛡️ " + protection + "\n"
                + "تحديث افتراضي للمتابعة فقط؛ لا يتم تحريك أي أمر حقيقي."))
    if now.timestamp() >= expires:
        return expire()
    return done("observing" if candidates else "no_new_closed_bar")


def btc_status_message(store):
    signal = store.get("v4_btc_status") or {}
    trades = open_signals(store)
    listed = "".join(
        f"\n• {t.get('lane', 'M15')} {t.get('side')}"
        + (f" · دخول {t['entry']:,.2f}$" if _number(t.get("entry")) else "")
        for t in trades[-10:])
    return (
        "₿ <b>حالة إشارات البيتكوين</b>\n"
        f"آخر تحليل: {signal.get('status', 'غير متاح')}\n"
        f"سبب الانتظار: {signal.get('reason', 'لا يوجد')}\n"
        f"قوة الشروط: {signal.get('score', 'غير متاح')}/8\n"
        f"إشارات قيد المراقبة: {len(trades) or 'لا يوجد'}{listed}\n"
        "المتابعة افتراضية ولا تؤكد تنفيذ صفقة فعلية."
    )


def btc_stats_message(store):
    events = store.get(JOURNAL_KEY) or []
    signals = [e for e in events if e.get("kind") == "SIGNAL"]
    closes = [e for e in events if e.get("kind") == "CLOSE"]
    scored = [
        e for e in closes
        if not isinstance(e.get("r_multiple"), bool)
        and isinstance(e.get("r_multiple"), (float, int))
        and isfinite(float(e["r_multiple"]))
    ]
    # M15 success is milestone-based: reaching TP1 counts as a win,
    # even if the later protective stop closes at breakeven. M5 keeps
    # its existing positive-R outcome definition unchanged.
    def is_win(event):
        if event.get("lane", "M15") == "M15":
            return bool(event.get("tp1_seen")) or event["r_multiple"] > 0
        return event["r_multiple"] > 0

    wins = [e for e in scored if is_win(e)]
    total_r = sum(e["r_multiple"] for e in scored)
    ambiguous = len(closes) - len(scored)
    rate = f"{len(wins) / len(scored) * 100:.1f}%" if scored else "غير متاح"
    gross_profit = sum(e["r_multiple"] for e in scored if e["r_multiple"] > 0)
    gross_loss = abs(sum(e["r_multiple"] for e in scored if e["r_multiple"] < 0))
    profit_factor = f"{gross_profit / gross_loss:.2f}" if gross_loss else ("∞" if gross_profit else "غير متاح")
    expectancy = total_r / len(scored) if scored else None
    equity, peak, max_drawdown = 0.0, 0.0, 0.0
    for event in scored:
        equity += event["r_multiple"]
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak - equity)

    target_lines = []
    for key, label in (("tp1_seen", "TP1"), ("tp2_seen", "TP2"), ("tp3_seen", "TP3")):
        # M5 plans have no third target, so they are not part of its sample.
        sample = [e for e in scored if not (key == "tp3_seen" and e.get("lane") == "M5")]
        hits = sum(bool(e.get(key)) for e in sample)
        target_lines.append(
            f"{label}: {hits}/{len(sample)} ({hits / len(sample) * 100:.1f}%)"
            if sample else f"{label}: غير متاح"
        )

    def grouped(field):
        buckets = {}
        for event in scored:
            key = event.get(field, "UNCLASSIFIED")
            bucket = buckets.setdefault(key, {"count": 0, "wins": 0, "r": 0.0})
            bucket["count"] += 1
            bucket["wins"] += int(is_win(event))
            bucket["r"] += event["r_multiple"]
        return "\n".join(
            f"{key}: {v['wins']}/{v['count']} موجبة · {v['r']:+.2f}R"
            for key, v in sorted(buckets.items())
        ) or "لا توجد نتائج كافية بعد"

    sample_note = (
        "العينة صغيرة؛ لا نستخدمها لتعديل الاستراتيجية."
        if len(scored) < 30 else
        "العينة بلغت 30 نتيجة قابلة للقياس؛ يلزم اختبار خارج العينة قبل أي تعديل."
    )
    expectancy_line = f"متوسط النتيجة: {expectancy:+.2f}R\n" if expectancy is not None else ""
    return (
        "₿ <b>سجل مراقبة البيتكوين</b>\n"
        f"إشارات أُرسلت: {len(signals)}\n"
        f"متابعات أُغلقت: {len(closes)}\n"
        f"نتائج قابلة للقياس: {len(scored)}\n"
        f"غير محسومة/غير مكتملة: {ambiguous}\n"
        f"نسبة النتائج الموجبة بالنموذج: {rate}\n"
        + expectancy_line
        + f"عامل الربح/الخسارة: {profit_factor}\n"
        + f"أقصى تراجع تراكمي: {max_drawdown:.2f}R\n"
        + f"مجموع R النموذجي قبل الرسوم: {total_r:+.2f}\n"
        + "نسبة وصول الأهداف:\n" + "\n".join(target_lines) + "\n"
        + "الأداء حسب المسار:\n" + grouped("lane") + "\n"
        + "الأداء حسب الاتجاه:\n" + grouped("side") + "\n"
        + "الأداء حسب حالة السوق:\n" + grouped("market_regime") + "\n"
        + "الأداء حسب الجلسة:\n" + grouped("session") + "\n"
        + reversal_stats_message(store) + "\n"
        + sample_note + "\n"
        + "هذه نتائج متابعة افتراضية، وليست أرباح حساب حقيقي ولا تفترض تنفيذ الإشارات."
    )


def follow_observation(store, notifier, provider, now):
    """5-minute BTC tick: follow open records, then run BTC-only side services.

    Only the live provider carries `intel` (memory, news, oil, daily report).
    """
    try:
        return _follow_records(store, notifier, provider, now)
    finally:
        intel = getattr(provider, "intel", None)
        if intel is not None:
            try:
                intel.tick(store, notifier, provider, now)
            except Exception:
                LOG.exception("btc_intel_tick_failed")


def _follow_records(store, notifier, provider, now):
    """Advance every open record independently from one completed-candle fetch."""
    records = load_signals(store)
    if not any(r.get("status") == "OPEN" for r in records):
        return "idle"
    try:
        m5 = provider.candles(now, 5)
    except Exception as exc:
        store.set("v4_btc_follow_error", type(exc).__name__)
        return "data_wait"
    if not m5:
        return "data_wait"
    results = {}
    for trade in records:
        if trade.get("status") != "OPEN":
            continue
        signal_id = trade.get("id")
        try:
            if trade.get("delivery") == "UNCONFIRMED":
                # Restarted mid-send: it may have reached Telegram, so keep tracking.
                trade["delivery"] = "UNCERTAIN"
                _journal(store, {"kind": "SIGNAL", **trade})
            results[signal_id], messages = _advance(store, trade, m5, now)
        except Exception:
            LOG.exception("btc_follow_record_failed id=%s", signal_id)
            continue
        # Persist before notifying so a restart never replays a closure.
        _save(store, records, now)
        if results[signal_id] not in ("observing", "no_new_closed_bar"):
            LOG.info("btc_signal_closed id=%s result=%s", signal_id, results[signal_id])
        for kind, message in messages:
            try:
                sent = notifier is not None and notifier.send(message) is True
            except Exception:
                LOG.exception("btc_follow_delivery_failed id=%s", signal_id)
                sent = False
            if sent and kind == "milestone":
                trade["tp1_alerted"] = bool(trade["tp1_seen"])
                trade["tp2_alerted"] = bool(trade["tp2_seen"])
                _save(store, records, now)
            elif not sent:
                LOG.warning("btc_follow_delivery_failed id=%s kind=%s", signal_id, kind)
    # One followed record keeps the original outcome string; several are summarised.
    return next(iter(results.values())) if len(results) == 1 else "observing"


def btc_daily_report_message(store, now=None):
    """Daily outcome report for M15 and M5 signals generated on the local day."""
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("btc_daily_report_requires_timezone_aware_now")
    day = now.astimezone(LOCAL).date()
    start = datetime.combine(day, datetime.min.time(), LOCAL).timestamp()
    end = start + 24 * 3600
    events = store.get(JOURNAL_KEY) or []
    signals_by_id = {}
    closes_by_id = {}
    for event in events if isinstance(events, list) else []:
        if not isinstance(event, dict):
            continue
        signal_id = event.get("id")
        if not signal_id:
            continue
        if event.get("kind") == "SIGNAL":
            try:
                created = float(event.get("created", 0))
            except (TypeError, ValueError):
                continue
            if start <= created < end:
                signals_by_id[signal_id] = event
        elif event.get("kind") == "CLOSE":
            closes_by_id[signal_id] = event

    open_ids = {
        item.get("id") for item in load_signals(store)
        if isinstance(item, dict) and item.get("status") == "OPEN"
        and item.get("id") in signals_by_id
    }

    def lane_line(lane):
        lane_signals = [item for item in signals_by_id.values()
                        if item.get("lane", "M15") == lane]
        outcomes = [closes_by_id[item["id"]] for item in lane_signals
                    if item["id"] in closes_by_id]
        measured = []
        for item in outcomes:
            value = item.get("r_multiple")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
                continue
            measured.append((item, float(value)))
        wins = sum(bool(item.get("tp1_seen")) or value > 0 for item, value in measured)
        losses = sum(not bool(item.get("tp1_seen")) and value < 0 for item, value in measured)
        flats = sum(not bool(item.get("tp1_seen")) and value == 0 for item, value in measured)
        unresolved = len(outcomes) - len(measured)
        opened = sum(item["id"] in open_ids for item in lane_signals)
        rate = f"{wins / len(measured) * 100:.1f}%" if measured else "—"
        net_r = sum(value for _, value in measured)
        return (
            f"📌 {lane}: {len(lane_signals)} إشارة | 🟢 {wins} نجاح TP1 | "
            f"🔴 {losses} خسارة | ⚪ {flats} تعادل | ⏳ {opened} مفتوحة | "
            f"⚠️ {unresolved} غير محسومة\n"
            f"نسبة النجاح: {rate} | صافي R النموذجي: {net_r:+.2f}R"
        )

    return (
        "₿ <b>التقرير اليومي — البيتكوين</b>\n"
        f"📅 {day.isoformat()} | 🕚 11:50 مساءً — توقيت فلسطين\n\n"
        + lane_line("M15") + "\n\n" + lane_line("M5") + "\n\n"
        + "الوصول إلى TP1 نجاح في المسارين. صافي R منفصل عن نسبة النجاح. "
        "هذه متابعة نموذجية للإشارات وليست أرباح حساب حقيقي أو إثبات تنفيذ."
    )
