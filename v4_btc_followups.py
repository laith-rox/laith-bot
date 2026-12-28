"""Strict post-alert BTC observation journal. Read-only, never broker orders.

Only complete 5m bars strictly AFTER the alert bar are evaluated.
Unobserved gaps and same-bar TP/SL ordering are not scored as wins/losses.
"""

from v4_btc_reversal_journal import reversal_stats_message
from datetime import datetime, timezone
from math import ceil, isfinite

UTC = timezone.utc
ACTIVE_KEY = "v4_btc_observed_active"
JOURNAL_KEY = "v4_btc_observed_journal"
MAX_RECORDS = 250


def _journal(store, event):
    history = store.get(JOURNAL_KEY) or []
    history.append(event)
    store.set(JOURNAL_KEY, history[-MAX_RECORDS:])


def start_observation(store, signal, now):
    """Capture only a valid model plan; it does not mean a manual trade was filled."""
    existing = store.get(ACTIVE_KEY)
    if existing and existing.get("status") == "OPEN":
        # Keep one observation at a time, but do not let an obsolete direction
        # suppress a newly qualified opposite-side signal indefinitely.
        if existing.get("side") == signal.get("side"):
            return False
        superseded = dict(existing)
        superseded["status"] = "CLOSED"
        superseded["event"] = "SUPERSEDED_BY_OPPOSITE_SIGNAL"
        superseded["closed"] = float(now.timestamp())
        superseded["r_multiple"] = None
        store.set(ACTIVE_KEY, superseded)
        _journal(store, {"kind": "CLOSE", **superseded})
    try:
        side = signal["side"]
        entry, sl = float(signal["entry"]), float(signal["sl"])
        tp1, tp2 = float(signal["tp1"]), float(signal["tp2"])
        tp3 = float(signal.get("tp3", signal["tp2"]))
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    levels = (entry, sl, tp1, tp2, tp3)
    if (side not in ("BUY", "SELL")
            or not all(isfinite(value) and value > 0 for value in levels)):
        return False
    ordered = (sl < entry < tp1 <= tp2 <= tp3 if side == "BUY"
               else tp3 <= tp2 <= tp1 < entry < sl)
    if not ordered:
        return False
    observed = {
        "id": f"btc-{int(now.timestamp())}",
        "created": float(now.timestamp()), "side": side,
        "entry": entry, "sl": sl,
        "original_sl": sl,
        "tp1": tp1, "tp2": tp2,
        "tp3": tp3,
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
    store.set(ACTIVE_KEY, observed)
    # Journal a compact, auditable snapshot of why the model emitted this signal.
    _journal(store, {"kind": "SIGNAL", **observed})
    return True


def _hits(bar, trade):
    side = trade["side"]
    stop = bar.low <= trade["sl"] if side == "BUY" else bar.high >= trade["sl"]
    first = (not trade.get("tp1_seen") and
             (bar.high >= trade["tp1"] if side == "BUY" else bar.low <= trade["tp1"]))
    second = (not trade.get("tp2_seen") and
              (bar.high >= trade["tp2"] if side == "BUY" else bar.low <= trade["tp2"]))
    third = (bar.high >= trade["tp3"] if side == "BUY" else bar.low <= trade["tp3"])
    return stop, first, second, third


def _close(store, trade, reason, now, r_multiple=None):
    trade["status"] = "CLOSED"
    trade["event"] = reason
    trade["closed"] = now.timestamp()
    trade["r_multiple"] = r_multiple
    store.set(ACTIVE_KEY, trade)
    _journal(store, {"kind": "CLOSE", **trade})


def btc_status_message(store):
    signal = store.get("v4_btc_status") or {}
    trade = store.get(ACTIVE_KEY) or {}
    return (
        "₿ <b>حالة إشارات البيتكوين</b>\n"
        f"آخر تحليل: {signal.get('status', 'غير متاح')}\n"
        f"سبب الانتظار: {signal.get('reason', 'لا يوجد')}\n"
        f"قوة الشروط: {signal.get('score', 'غير متاح')}/8\n"
        f"إشارة قيد المراقبة: {trade.get('side', 'لا يوجد') if trade.get('status') == 'OPEN' else 'لا يوجد'}\n"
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
    wins = [e for e in scored if e["r_multiple"] > 0]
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
        hits = sum(bool(e.get(key)) for e in scored)
        target_lines.append(
            f"{label}: {hits}/{len(scored)} ({hits / len(scored) * 100:.1f}%)"
            if scored else f"{label}: غير متاح"
        )

    def grouped(field):
        buckets = {}
        for event in scored:
            key = event.get(field, "UNCLASSIFIED")
            bucket = buckets.setdefault(key, {"count": 0, "wins": 0, "r": 0.0})
            bucket["count"] += 1
            bucket["wins"] += int(event["r_multiple"] > 0)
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
        + "الأداء حسب الاتجاه:\n" + grouped("side") + "\n"
        + "الأداء حسب حالة السوق:\n" + grouped("market_regime") + "\n"
        + "الأداء حسب الجلسة:\n" + grouped("session") + "\n"
        + reversal_stats_message(store) + "\n"
        + sample_note + "\n"
        + "هذه نتائج متابعة افتراضية، وليست أرباح حساب حقيقي ولا تفترض تنفيذ الإشارات."
    )


def follow_observation(store, notifier, provider, now):
    trade = store.get(ACTIVE_KEY) or {}
    if trade.get("status") != "OPEN":
        return "idle"
    try:
        m5 = provider.candles(now, 5)
    except Exception as exc:
        store.set("v4_btc_follow_error", type(exc).__name__)
        return "data_wait"
    if not m5:
        return "data_wait"
    # A complete candle that started before Telegram delivery is never counted.
    first_allowed_start = int(ceil(trade["created"] / 300) * 300)
    prior_end = int(trade.get("last_bar_end") or first_allowed_start)
    candidates = [b for b in m5 if b.start.timestamp() >= prior_end]
    if not candidates:
        return "no_new_closed_bar"
    for bar in candidates:
        bar_start = int(bar.start.timestamp())
        if bar_start != prior_end:
            _close(store, trade, "DATA_GAP_UNVERIFIED", now)
            return "gap"
        prior_end = int(bar.end.timestamp())
        trade["last_bar_end"] = prior_end
        stopped, tp1, tp2, tp3 = _hits(bar, trade)
        if stopped and (tp1 or tp2 or tp3):
            _close(store, trade, "SAME_BAR_AMBIGUOUS", now)
            return "ambiguous"
        new_tp1 = tp1 and not trade.get("tp1_seen")
        new_tp2 = tp2 and not trade.get("tp2_seen")
        if tp1:
            trade["tp1_seen"] = True
        if tp2:
            trade["tp2_seen"] = True
        if tp3:
            trade["tp3_seen"] = True
        if stopped:
            risk = abs(trade["entry"] - trade["original_sl"])
            if trade["side"] == "BUY":
                result = (trade["sl"] - trade["entry"]) / risk
            else:
                result = (trade["entry"] - trade["sl"]) / risk
            _close(store, trade, "MODEL_STOP", now, result)
            if notifier:
                notifier.send(
                    f"₿ نموذج متابعة BTC/USD: وصل مستوى الوقف المرجعي — {trade['sl']:,.2f}$.\n"
                    "النتيجة تحليلية فقط، لا تؤكد تنفيذ صفقة أو خسارة فعلية."
                )
            return "stop"
        if tp3:
            risk = abs(trade["entry"] - trade["original_sl"])
            gain = abs(trade["tp3"] - trade["entry"]) / risk
            _close(store, trade, "MODEL_TP3", now, gain)
            if notifier:
                notifier.send(
                    f"₿ نموذج متابعة BTC/USD: وصل الهدف الثالث والأخير — {trade['tp3']:,.2f}$ 🏁\n"
                    "اكتملت المتابعة الافتراضية؛ لا يثبت ذلك تنفيذ صفقة أو ربحاً فعلياً."
                )
            return "tp3"
        if new_tp1:
            # The break-even reference applies from the next completed candle.
            trade["sl"] = trade["entry"]
        if new_tp2:
            # After TP2, protect the first target from the next completed candle.
            trade["sl"] = trade["tp1"]
        if new_tp1 or new_tp2:
            store.set(ACTIVE_KEY, trade)
            if notifier:
                milestones = []
                if new_tp1:
                    milestones.append(f"وصل الهدف الأول {trade['tp1']:,.2f}$")
                if new_tp2:
                    milestones.append(f"وصل الهدف الثاني {trade['tp2']:,.2f}$")
                protection = (f"الوقف النموذجي أصبح عند الهدف الأول {trade['tp1']:,.2f}$."
                              if trade["tp2_seen"] else
                              f"الوقف النموذجي أصبح عند الدخول {trade['entry']:,.2f}$.")
                sent = notifier.send(
                    "₿ BTC/USD: " + " + ".join(milestones) + " ✅\n"
                    + "🛡️ " + protection + "\n"
                    + "تحديث افتراضي للمتابعة فقط؛ لا يتم تحريك أي أمر حقيقي."
                )
                if new_tp1 and sent is True:
                    trade["tp1_alerted"] = True
                if new_tp2 and sent is True:
                    trade["tp2_alerted"] = True
    store.set(ACTIVE_KEY, trade)
    if now.timestamp() - trade["created"] >= 12 * 3600:
        _close(store, trade, "MODEL_EXPIRED_UNSCORED", now)
        return "expired"
    return "observing"
