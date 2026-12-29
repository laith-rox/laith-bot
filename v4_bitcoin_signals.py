"""Independent BTC-USD manual Telegram signal feed for experimental Laith V4.

Uses public Coinbase Exchange spot data only. No broker APIs or order execution.
BTC runs 24/7 independently of the gold broker-calendar gate.
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import logging
import math
import os

import requests

from engine import atr, ema, rsi
from market import Bar, DataError, require_fresh
from v4_btc_quality import quality_gate, reversal_watch
from v4_btc_brain import evaluate_seven_conditions, classify_opportunity, CHECK_LABELS_AR
from v4_btc_regime import classify_market_regime
from v4_btc_followups import (
    confirm_observation, discard_observation, find_duplicate, start_observation,
)
from v4_btc_reversal_journal import (
    advance_reversal_observations, record_reversal_alert, reversal_alert_due,
    reversal_alert_sent,
)
from v4_btc_intel import BTCIntel
import v4_btc_memory
from v4_btc_quarterly import weak_preview, quarterly_message

LOG = logging.getLogger("laith.v4.btc")
UTC = timezone.utc
PRODUCT = "BTC-USD"
URL = "https://api.exchange.coinbase.com/products/BTC-USD"
LOCAL = ZoneInfo("Asia/Hebron")


def _finite_positive(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise DataError("btc_invalid_number") from None
    if not math.isfinite(number) or number <= 0:
        raise DataError("btc_invalid_number")
    return number


def _bars(rows, minutes, now):
    if not isinstance(rows, list):
        raise DataError("btc_invalid_candles")
    unique = {}
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            raise DataError("btc_invalid_candles")
        stamp = _finite_positive(row[0])
        if stamp % (minutes * 60):
            raise DataError("btc_unaligned_candle")
        low, high, opened, closed = [_finite_positive(x) for x in row[1:5]]
        if not low <= min(opened, closed) <= max(opened, closed) <= high:
            raise DataError("btc_invalid_ohlc")
        bar = Bar(datetime.fromtimestamp(stamp, UTC), opened, high, low, closed, minutes)
        if stamp in unique and unique[stamp] != bar:
            raise DataError("btc_conflicting_candle")
        unique[stamp] = bar
    completed = sorted(
        (bar for bar in unique.values() if bar.end <= now - timedelta(seconds=10)),
        key=lambda bar: bar.start,
    )
    return completed


def _aggregate(bars, target_minutes):
    if not bars or target_minutes % bars[0].minutes:
        raise DataError("btc_aggregation_invalid")
    step = bars[0].minutes * 60
    width = target_minutes * 60
    groups = {}
    for bar in bars:
        slot = int(bar.start.timestamp()) // width * width
        groups.setdefault(slot, []).append(bar)
    result = []
    for slot, group in sorted(groups.items()):
        group.sort(key=lambda b: b.start)
        if [int(b.start.timestamp()) for b in group] != list(range(slot, slot + width, step)):
            continue
        result.append(Bar(
            datetime.fromtimestamp(slot, UTC),
            group[0].open,
            max(b.high for b in group),
            min(b.low for b in group),
            group[-1].close,
            target_minutes,
        ))
    return result


def _continuous_recent(bars, required):
    if len(bars) < required:
        raise DataError("btc_insufficient_history")
    tail = bars[-required:]
    step = tail[0].minutes * 60
    if any((b.start - a.start).total_seconds() != step for a, b in zip(tail, tail[1:])):
        raise DataError("btc_recent_data_gap")


class CoinbaseBTC:
    def __init__(self, session=None):
        self.session = session or requests.Session()
        # Injected sessions (tests, research) never reach news or oil sources.
        self.intel = BTCIntel() if session is None else None
        self.candle_source = {}

    def _get(self, path, **params):
        try:
            response = self.session.get(
                URL + path, params=params or None, timeout=(5, 15),
                headers={"User-Agent": "LaithV4-BTC-Signal-Research/1.0"},
            )
        except requests.RequestException:
            raise DataError("btc_connection_failed") from None
        if response.status_code != 200:
            raise DataError("btc_provider_unavailable")
        try:
            return response.json()
        except ValueError:
            raise DataError("btc_invalid_response") from None

    def _binance_candles(self, now, minutes):
        """Fallback candle history when Coinbase omits recent BTC intervals."""
        granularity = minutes * 60
        end_ms = int(now.timestamp() * 1000)
        start_ms = end_ms - 299 * granularity * 1000
        interval = "5m" if minutes == 5 else "1h"
        try:
            response = self.session.get(
                "https://api.binance.com/api/v3/klines",
                params={
                    "symbol": "BTCUSDT", "interval": interval,
                    "startTime": start_ms, "endTime": end_ms, "limit": 300,
                },
                timeout=(5, 15),
                headers={"User-Agent": "LaithV4-BTC-Candle-Fallback/1.0"},
            )
        except requests.RequestException:
            raise DataError("btc_fallback_provider_unavailable") from None
        if response.status_code != 200:
            raise DataError("btc_fallback_provider_unavailable")
        try:
            payload = response.json()
        except ValueError:
            raise DataError("btc_fallback_invalid_response") from None
        if not isinstance(payload, list):
            raise DataError("btc_fallback_invalid_response")

        normalized, volumes = [], {}
        for row in payload:
            if not isinstance(row, (list, tuple)) or len(row) < 6:
                raise DataError("btc_fallback_invalid_candles")
            try:
                stamp = int(float(row[0]) / 1000)
                volume = float(row[5])
            except (TypeError, ValueError, OverflowError):
                raise DataError("btc_fallback_invalid_candles") from None
            if not math.isfinite(volume) or volume < 0:
                raise DataError("btc_fallback_invalid_volume")
            # Normalize Binance [openTime, open, high, low, close, volume]
            # to the Coinbase candle shape consumed by _bars.
            normalized.append([stamp, row[3], row[2], row[1], row[4], volume])
            volumes[stamp] = volume

        bars = _bars(normalized, minutes, now)
        try:
            require_fresh(bars, now, 150 if minutes == 5 else 3900)
            _continuous_recent(bars, 3 if minutes == 5 else 2)
        except DataError as exc:
            LOG.error("btc_binance_fallback_rejected interval=%s reason=%s", interval, exc)
            raise DataError("btc_binance_" + str(exc)) from None
        if minutes == 5:
            self.last_volumes = [volumes.get(int(bar.start.timestamp())) for bar in bars]
            self.last_5m_bars = bars
        self.candle_source[minutes] = "binance_btcusdt"
        LOG.warning(
            "btc_candle_source_fallback source=binance interval=%s bars=%s reason=coinbase_recent_gap",
            interval, len(bars),
        )
        return bars

    def candles(self, now, minutes):
        if minutes not in (5, 60):
            raise ValueError("btc_unsupported_interval")
        granularity = minutes * 60
        end = int(now.timestamp())
        start = end - 299 * granularity
        rows = self._get(
            "/candles", start=datetime.fromtimestamp(start, UTC).isoformat(),
            end=datetime.fromtimestamp(end, UTC).isoformat(),
            granularity=granularity,
        )
        try:
            bars = _bars(rows, minutes, now)
            volume_by_stamp = {}
            if minutes == 5:
                for row in rows:
                    if isinstance(row, (list, tuple)) and len(row) >= 6:
                        try:
                            stamp, amount = int(float(row[0])), float(row[5])
                        except (TypeError, ValueError, OverflowError):
                            raise DataError("btc_volume_invalid") from None
                        if not math.isfinite(amount) or amount < 0:
                            raise DataError("btc_volume_invalid")
                        volume_by_stamp[stamp] = amount
            require_fresh(bars, now, 150 if minutes == 5 else 3900)
            # M5 entry timing needs the latest 3 consecutive candles; H1 trend context
            # only needs the latest 2. Requiring 3 on H1 rejected valid recent data
            # when an older hourly candle was missing, even though the active H1 pair
            # was continuous (and the fallback path already used 2).
            _continuous_recent(bars, 3 if minutes == 5 else 2)
        except DataError as exc:
            if str(exc) not in {"btc_recent_data_gap", "btc_insufficient_history", "market_closed_candles_stale", "market_no_closed_candles"}:
                raise
            LOG.warning("btc_coinbase_candle_gap fallback=binance reason=%s", exc)
            return self._binance_candles(now, minutes)
        self.candle_source[minutes] = "coinbase_spot"
        if minutes == 5:
            self.last_volumes = [volume_by_stamp.get(int(bar.start.timestamp())) for bar in bars]
            self.last_5m_bars = bars
        return bars

    def ticker(self, now):
        payload = self._get("/ticker")
        if not isinstance(payload, dict):
            raise DataError("btc_invalid_quote")
        price = _finite_positive(payload.get("price"))
        try:
            dt = datetime.fromisoformat(str(payload["time"]).replace("Z", "+00:00"))
        except (KeyError, ValueError, TypeError):
            raise DataError("btc_invalid_quote_time") from None
        if dt.tzinfo is None or not 0 <= (now - dt.astimezone(UTC)).total_seconds() <= 90:
            raise DataError("btc_quote_stale")
        return price

    def book(self):
        """Read-only top-15 market depth snapshot."""
        return self._get("/book", level=2)

    def derivatives(self):
        """Separate Binance BTCUSDT perpetual context; unavailable is not zero."""
        base = "https://fapi.binance.com"
        def get(path, params):
            try:
                response = self.session.get(base + path, params=params, timeout=(4, 8))
                if response.status_code != 200:
                    raise DataError("btc_futures_source_unavailable")
                return response.json()
            except (requests.RequestException, ValueError):
                raise DataError("btc_futures_source_unavailable") from None
        try:
            funding = get("/fapi/v1/premiumIndex", {"symbol": "BTCUSDT"})
            history = get("/futures/data/openInterestHist",
                          {"symbol": "BTCUSDT", "period": "5m", "limit": 3})
            if not isinstance(funding, dict) or not isinstance(history, list) or len(history) < 2:
                return {"available": False}
            return {
                "available": True, "funding": funding["lastFundingRate"],
                "open_interest": history[-1]["sumOpenInterest"],
                "previous_open_interest": history[-2]["sumOpenInterest"],
                "timestamp": min(float(funding["time"]), float(history[-1]["timestamp"])) / 1000.,
            }
        except (DataError, TypeError, KeyError, ValueError, OverflowError):
            return {"available": False}


def _trend(bars):
    values = [bar.close for bar in bars]
    if len(values) < 55:
        raise DataError("btc_insufficient_trend_history")
    fast, slow = ema(values, 20), ema(values, 50)
    if fast[-1] > slow[-1] and fast[-1] > fast[-4]:
        return "BUY"
    if fast[-1] < slow[-1] and fast[-1] < fast[-4]:
        return "SELL"
    return "WAIT"


def analyze_btc(now, provider):
    """Return a qualifying manual signal or a clear WAIT result; never an order."""
    m5 = provider.candles(now, 5)
    h1 = provider.candles(now, 60)
    m15, h4 = _aggregate(m5, 15), _aggregate(h1, 240)
    _continuous_recent(m15, 1)
    _continuous_recent(h4, 1)
    volatility_watch = atr(m15[-40:])
    reversal = reversal_watch(h1, h4, m15, m5, volatility_watch)
    if (now - m15[-1].end).total_seconds() > 1200:
        raise DataError("btc_m15_stale")
    if (now - h4[-1].end).total_seconds() > 4 * 3600 + 300:
        raise DataError("btc_h4_stale")

    direction = _trend(h1)
    four_hour_trend = _trend(h4)
    daily = _aggregate(h1, 1440)
    previous_day = daily[-2] if len(daily) >= 2 else None
    daily_context = {"previous_day": None}
    if previous_day is not None:
        day_range = max(previous_day.high - previous_day.low, 1e-9)
        close_position = (previous_day.close - previous_day.low) / day_range
        daily_side = "BUY" if previous_day.close > previous_day.open else ("SELL" if previous_day.close < previous_day.open else "WAIT")
        daily_context = {"previous_day": {"open": previous_day.open, "high": previous_day.high,
            "low": previous_day.low, "close": previous_day.close, "side": daily_side,
            "close_position": round(close_position, 3)}}
    market_regime = classify_market_regime(h1, h4)
    trend_context = {"h1_trend": direction, "h4_trend": four_hour_trend,
        "bias": direction if direction == four_hour_trend and direction != "WAIT" else "MIXED",
        "market_regime": market_regime, **daily_context, "reversal": reversal}
    ticker = getattr(provider, "ticker", None)
    price = ticker(now) if callable(ticker) else m5[-1].close
    volatility = atr(m15[-40:])
    if abs(price - m5[-1].close) > max(0.6 * volatility, price * 0.0015):
        return {"status": "WAIT", "reason": "btc_price_moved_too_far",
                "score": 1, "checks": [False] * 8, **trend_context}
    volumes = getattr(provider, "last_volumes", None)

    # Compare BUY and SELL as competing hypotheses. Trend disagreement,
    # volume gaps and a non-directional M15 candle are evidence, not gates.
    candidates = [
        evaluate_seven_conditions(side, h1, h4, m15, m5, volumes, volatility, True,
                                   previous_day=previous_day)
        for side in ("BUY", "SELL")
    ]
    ranked = sorted((("BUY", candidates[0]), ("SELL", candidates[1])),
                    key=lambda item: (item[1].get("evidence_score", 0), item[1].get("score", 0)),
                    reverse=True)
    direction, preliminary = ranked[0]
    runner_up = ranked[1][1]
    trend_context["brain_comparison"] = {
        "buy_evidence": candidates[0].get("evidence_score", 0),
        "sell_evidence": candidates[1].get("evidence_score", 0),
        "edge": candidates[0].get("evidence_score", 0) - candidates[1].get("evidence_score", 0),
    }
    directional_edge = preliminary.get("evidence_score", 0) - runner_up.get("evidence_score", 0)
    opportunity_grade = classify_opportunity(preliminary.get("evidence_score", 0), directional_edge)
    if not preliminary["eligible"] or opportunity_grade == "WAIT":
        return {"status": "WAIT", "reason": preliminary.get("reason") or "directional_edge_too_small",
                "side": direction, "score": preliminary["score"],
                "checks": preliminary["checks"], "brain_details": preliminary["details"],
                **trend_context}
    quality = quality_gate(
        now, direction, price, m5, m15, volatility,
        volumes, provider.book(), provider.derivatives(),
    )
    final = evaluate_seven_conditions(
        direction, h1, h4, m15, m5, volumes, volatility,
        quality.get("status") == "OK", previous_day=previous_day,
    )
    checks, score = final["checks"], final["score"]
    if quality["status"] != "OK" or not final["eligible"]:
        return {"status": quality.get("status", "WAIT"),
                "reason": quality.get("reason") or final.get("reason"),
                "score": score, "checks": checks,
                "brain_details": final["details"], **trend_context}
    midpoint = (quality["book"]["bid"] + quality["book"]["ask"]) / 2
    if abs(midpoint - price) / midpoint > .001:
        return {"status": "WAIT", "reason": "btc_quote_orderbook_mismatch", "score": score,
                "checks": checks, **trend_context}
    risk = quality["risk"]
    opportunity_grade = classify_opportunity(final.get("evidence_score", 0), directional_edge)
    if opportunity_grade == "WAIT":
        return {"status": "WAIT", "reason": "evidence_not_yet_convincing",
                "side": direction, "score": score, "checks": checks, **trend_context}
    return {
        "status": "SIGNAL", "side": direction, "score": score,
        "opportunity_grade": opportunity_grade,
        "opportunity_label": "فرصة قوية" if opportunity_grade == "STRONG" else "فرصة جيدة",
        "directional_edge": directional_edge,
        **trend_context,
        "entry": price, "entry_low": price - volatility * .10,
        "entry_high": price + volatility * .10,
        "entry_mode": ("دخول بعد إعادة الاختبار" if quality["liquidity"].get("confirmed_retest")
                       else "دخول بعد سحب السيولة" if quality["liquidity"].get("liquidity_sweep")
                       else "دخول بعد تأكيد الارتداد"),
        "sl": risk["sl"], "tp1": risk["tp1"], "tp2": risk["tp2"], "tp3": risk["tp3"],
        "invalidation_level": final["details"].get("structure_level"),
        "atr15": volatility, "checks": checks, "brain_details": final["details"],
        "liquidity": quality["liquidity"],
        "volume_ratio": quality["volume"]["ratio"],
        "quality_cautions": quality.get("cautions", []),
        "spot_spread_bps": quality["book"]["spread_bps"],
        "derivatives": quality["derivatives"],
        "session": quality["session"],
        "rr_reference": risk["rr_reference"],
        "risk_distance": risk["sl_distance"],
        "volatility_regime": risk["volatility_regime"],
    }


def _reversal_message(reversal):
    side = reversal.get("side", "WAIT")
    side_ar = "شراء" if side == "BUY" else "بيع" if side == "SELL" else "غير محدد"
    base = "شراء" if reversal.get("base") == "BUY" else "بيع" if reversal.get("base") == "SELL" else "غير واضح"
    trends = {"BUY": "شراء", "SELL": "بيع", "WAIT": "انتظار"}
    low, high = reversal.get("target_low"), reversal.get("target_high")
    target = (
        f"🎯 <b>منطقة وصول التصحيح:</b> <b>${low:,.2f} – ${high:,.2f}</b>\n"
        if low is not None and high is not None else
        "🎯 <b>منطقة الوصول:</b> غير متاحة — لا توجد بيانات كافية\n"
    )
    forecast = reversal.get("correction_forecast") or {}
    forecast_lines = ""
    if forecast.get("available"):
        for key, label in (("shallow", "السيناريو الأقرب"), ("deep", "السيناريو الأعمق")):
            item = forecast.get(key) or {}
            if not item:
                continue
            low, high = item.get("low"), item.get("high")
            duration_min = item.get("duration_min_minutes")
            duration_max = item.get("duration_max_minutes")
            eta_min, eta_max = item.get("eta_min_epoch"), item.get("eta_max_epoch")
            if None in (low, high, duration_min, duration_max, eta_min, eta_max):
                continue
            from_time = datetime.fromtimestamp(eta_min, UTC).astimezone(LOCAL).strftime("%H:%M")
            to_time = datetime.fromtimestamp(eta_max, UTC).astimezone(LOCAL).strftime("%H:%M")
            forecast_lines += (
                f"📍 <b>{label}:</b> <b>${low:,.2f} – ${high:,.2f}</b>\n"
                f"⏳ <b>المدة:</b> {duration_min // 60}س {duration_min % 60}د – "
                f"{duration_max // 60}س {duration_max % 60}د\n"
                f"🕒 <b>الانتهاء المحتمل:</b> {from_time} – {to_time} (فلسطين)\n"
            )
    else:
        forecast_lines = "⏳ <b>مدة التصحيح:</b> غير متاحة — البيانات لا تكفي\n"
    probability = reversal.get("target_probability")
    probability_line = (
        f"📊 <b>تقدير وصول المنطقة:</b> <b>{probability:.1f}%</b>\n"
        if probability is not None else ""
    )
    m15 = "✅ مؤكدة بإغلاق شمعة 15 دقيقة" if reversal.get("m15_confirmation") else "⏳ لم تتأكد شمعة 15 دقيقة بعد"
    return (
        "<b>⚠️ إنذار انعكاس البيتكوين</b>\n"
        f"🔎 <b>نوع الحركة:</b> {reversal.get('kind', 'مراقبة')}\n"
        f"📈 <b>الاتجاه الحالي:</b> {base}\n"
        f"🔄 <b>الاتجاه المحتمل:</b> {side_ar}\n"
        + target
        + probability_line
        + forecast_lines
        + f"🕯️ <b>تأكيد M15:</b> {m15}\n"
        + f"💪 <b>قوة الإشارات:</b> {reversal.get('strength', 0)}%\n"
        + f"🎚 <b>الثقة:</b> {'متوسطة' if reversal.get('status') == 'CONFIRMED' else 'منخفضة'} (غير مُعايرة)\n"
        + f"🕒 <b>اتجاه الساعة:</b> {trends.get(reversal.get('h1'), '—')}\n"
        + f"⏱ <b>اتجاه 4 ساعات:</b> {trends.get(reversal.get('h4'), '—')}\n"
        + f"📊 <b>RSI:</b> {reversal.get('rsi5', '—')}\n"
        + "<i>النسبة تقدير فني غير مُعاير إحصائياً وليست ضماناً. الإنذار للمراقبة فقط، ولا يوجد تنفيذ آلي.</i>"
    )


def _message(signal, now):
    """Clear Arabic RTL manual BTC plan; presentation only, no signal logic changes."""
    side = "🟢 شراء" if signal["side"] == "BUY" else "🔴 بيع"
    entry = signal["entry"]
    entry_low = signal.get("entry_low", entry)
    entry_high = signal.get("entry_high", entry)
    invalidation = signal.get("invalidation_level")
    # A level on the winning side of entry would read as already cancelled.
    if invalidation is not None and not (invalidation < entry if signal["side"] == "BUY"
                                         else invalidation > entry):
        invalidation = None
    regime = signal.get("market_regime", {}).get("label_ar", "غير متاح")
    checks = "\n".join(
        ("✅" if ok else "➖") + " " + label
        for ok, label in zip(signal.get("checks", []), CHECK_LABELS_AR)
    )
    invalidation_line = (
        f"🧱 <b>إلغاء الفكرة:</b> إغلاق M15 خلف <b>${invalidation:,.2f}</b>\n"
        if invalidation is not None else ""
    )
    local_time = now.astimezone(LOCAL).strftime("%H:%M")
    risk_distance = abs(entry - signal["sl"])
    rr_lines = []
    for label, target_key in (("TP1", "tp1"), ("TP2", "tp2"), ("TP3", "tp3")):
        target = signal.get(target_key, signal.get("tp2"))
        rr = abs(target - entry) / risk_distance if risk_distance > 0 and target is not None else None
        if rr is not None:
            rr_lines.append(f"{label}: 1:{rr:.2f}")
    rr_line = "📐 <b>العائد مقابل المخاطرة:</b> " + " · ".join(rr_lines) + "\n" if rr_lines else ""
    caution_lines = "".join("⚠️ " + item + "\n" for item in signal.get("quality_cautions", []))
    return (
        "<b>₿ البيتكوين | الإشارة الرئيسية · M15</b>\n"
        f"<b>{signal.get('opportunity_label', 'فرصة جيدة')} · {side}</b>\n"
        f"<i>قوة الأدلة: {signal['score']}/8 · ليست شروطاً إلزامية</i>\n"
        "━━━━━━━━━━━━━━\n"
        f"📍 <b>منطقة الدخول:</b> <b>${entry_low:,.2f} – ${entry_high:,.2f}</b>\n"
        f"💵 <b>السعر المرجعي:</b> <b>${entry:,.2f}</b>\n"
        f"🧭 <b>طريقة الدخول:</b> {signal.get('entry_mode', 'بعد التأكيد')}\n"
        f"🛑 <b>وقف الخسارة SL:</b> <b>${signal['sl']:,.2f}</b>\n"
        f"🎯 <b>الهدف الأول:</b> <b>${signal['tp1']:,.2f}</b>\n"
        f"🎯 <b>الهدف الثاني:</b> <b>${signal['tp2']:,.2f}</b>\n"
        f"🏁 <b>الهدف الثالث:</b> <b>${signal.get('tp3', signal['tp2']):,.2f}</b>\n"
        + rr_line
        + caution_lines
        + invalidation_line
        + v4_btc_memory.context_line(signal.get("memory") or {})
        + "━━━━━━━━━━━━━━\n"
        f"🌐 <b>حالة السوق:</b> {regime}\n"
        f"🕒 <b>وقت الإشارة:</b> {local_time} — توقيت فلسطين\n"
        "<b>فحص الشروط الثمانية:</b>\n"
        + (checks + "\n" if checks else "")
        + "📌 Coinbase Spot — سعر مرجعي فقط\n"
        + "<i>سعر مرجعي فقط · تنفيذ يدوي فقط.</i>"
    )

class BitcoinSignalPublisher:
    def __init__(self, store, notifier, provider=None):
        self.store = store
        self.notifier = notifier
        self.provider = provider or CoinbaseBTC()

    def _quarterly_enabled(self):
        return os.getenv("V4_BTC_QUARTERLY_REPORTS_ENABLED") == "1"

    def _quarterly_report(self, now, slot, state, note=None):
        """At most one NO-ENTRY research card per 15m slot; never a paper trade."""
        if self.store.get("v4_btc_quarterly_last_slot") == slot:
            return "already_sent"
        preview = weak_preview(now, self.provider, state, _aggregate)
        # An actionably qualified candidate in cooldown is NOT a weak setup.
        # Keep it labelled NO ENTRY without inventing fake signal statistics.
        if state.get("status") == "SIGNAL":
            preview = {
                "side": state.get("side", "WAIT"),
                "score": state.get("score"), "price": None,
            }
        message = quarterly_message(now, state, preview, note=note)
        try:
            delivered = self.notifier is not None and self.notifier.send(message) is True
        except Exception:
            LOG.exception("btc_quarterly_telegram_error")
            return "undelivered"
        if not delivered:
            LOG.warning("btc_quarterly_delivery_failed slot=%s", slot)
            return "undelivered"
        self.store.set("v4_btc_quarterly_last_slot", slot)
        self.store.set("v4_btc_quarterly_last", {
            "slot": slot, "time": now.isoformat(), "status": state.get("status"),
            "reason": state.get("reason"), "side": preview.get("side"),
            "score": preview.get("score"), "no_entry": True,
        })
        LOG.info("btc_quarterly_no_entry_sent slot=%s score=%s side=%s reason=%s",
                 slot, preview.get("score"), preview.get("side"), state.get("reason"))
        return "weak_sent"

    def cycle(self, now):
        if now.tzinfo is None:
            raise ValueError("btc_requires_timezone_aware_now")
        slot = int(now.timestamp() // 900)
        if self.store.get("v4_btc_last_sent_slot") == slot:
            return "already_sent"
        if self._quarterly_enabled() and self.store.get("v4_btc_quarterly_last_slot") == slot:
            return "already_sent"
        try:
            signal = analyze_btc(now, self.provider)
        except DataError as exc:
            self.store.set("v4_btc_status", {
                "status": "WAIT_DATA", "reason": str(exc),
                "time": now.isoformat(), "bias": "WAIT",
            })
            LOG.warning("btc_feed_wait reason=%s", exc)
            if self._quarterly_enabled():
                return self._quarterly_report(now, slot, self.store.get("v4_btc_status"))
            return "wait_data"
        self.store.set("v4_btc_status", signal)
        reversal = signal.get("reversal") or {}
        advance_reversal_observations(self.store, reversal, now)
        due = reversal_alert_due(self.store, reversal, now)
        reversal_status = reversal.get("status")
        if reversal_status in ("WARNING", "PULLBACK", "CONFIRMED"):
            reversal_key = str(slot) + ":" + str(reversal.get("status")) + ":" + str(reversal.get("side"))
            if due and self.store.get("v4_btc_reversal_last_key") != reversal_key:
                try:
                    delivered = self.notifier is not None and self.notifier.send(_reversal_message(reversal)) is True
                except Exception:
                    LOG.exception("btc_reversal_alert_error")
                    delivered = False
                if delivered:
                    self.store.set("v4_btc_reversal_last_key", reversal_key)
                    reversal_alert_sent(self.store, reversal, now)
                    record_reversal_alert(self.store, reversal, now, reversal_key)
                    LOG.warning("btc_reversal_alert status=%s side=%s strength=%s",
                                reversal_status, reversal.get("side"), reversal.get("strength"))
        LOG.info("btc_signal_check status=%s reason=%s score=%s", signal.get("status"), signal.get("reason"), signal.get("score"))
        if signal["status"] != "SIGNAL":
            if self._quarterly_enabled():
                return self._quarterly_report(now, slot, signal)
            return "wait"
        # Suppress only the same opportunity; open signals never block new ones.
        if find_duplicate(self.store, signal, now):
            if self._quarterly_enabled():
                return self._quarterly_report(now, slot, signal, note="duplicate")
            return "duplicate"
        # Last-second live reference guard before Telegram publishing.
        if hasattr(self.provider, "ticker") and abs((datetime.now(UTC) - now).total_seconds()) < 90:
            try:
                current_price = self.provider.ticker(datetime.now(UTC))
            except DataError:
                if self._quarterly_enabled():
                    return self._quarterly_report(now, slot, {"status": "WAIT_DATA", "reason": "btc_quote_stale", "time": now.isoformat()})
                return "wait_data"
            if abs(current_price - signal["entry"]) > .25 * abs(signal["entry"] - signal["sl"]):
                if self._quarterly_enabled():
                    return self._quarterly_report(now, slot, signal, note="price_moved")
                return "price_moved"
        # Remembered levels are shown as context; they never gate the signal.
        signal = {**signal, "memory": v4_btc_memory.context(self.store, signal["entry"], now)}
        # Reserve before sending: a crash mid-send must not repeat or orphan it.
        signal_id = start_observation(self.store, signal, now, delivery="UNCONFIRMED")
        if not signal_id:
            LOG.warning("btc_signal_rejected reason=untrackable_levels")
            return "invalid_levels"
        try:
            sent = self.notifier is not None and self.notifier.send(_message(signal, now)) is True
        except Exception:
            LOG.exception("btc_signal_delivery_exception")
            sent = False
        if not sent:
            discard_observation(self.store, signal_id, now)
            LOG.warning("btc_signal_delivery_failed")
            return "undelivered"
        confirm_observation(self.store, signal_id, now)
        self.store.set("v4_btc_last_sent_slot", slot)
        self.store.set("v4_btc_last_sent_at", now.timestamp())
        self.store.set("v4_btc_last_sent_side", signal["side"])
        LOG.info("btc_signal_sent side=%s score=%s slot=%s id=%s",
                 signal["side"], signal["score"], slot, signal_id)
        return "sent"
