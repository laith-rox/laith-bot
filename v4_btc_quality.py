"""BTC signal-quality checks: spot microstructure, liquidity, session and risk.

All factors are observational; never submit orders or invent missing broker data.
"""
from datetime import timezone
import math
from statistics import median

from market import DataError
from v4_btc_correction import correction_forecast

UTC = timezone.utc


def btc_session(now):
    """UTC session label (research metadata, not a promised best trading time)."""
    hour = now.astimezone(UTC).hour
    if now.weekday() >= 5:
        return "WEEKEND"
    if 12 <= hour < 21:
        return "US"
    if 7 <= hour < 16:
        return "EU"
    return "ASIA"


def detect_liquidity(m15, side, atr15):
    """Use already completed bars; reference highs/lows exclude trigger bars."""
    if len(m15) < 15:
        raise DataError("btc_liquidity_history_short")
    reference = m15[-14:-2]
    high = max(b.high for b in reference)
    low = min(b.low for b in reference)
    previous, last = m15[-2:]
    buffer = max(atr15 * .07, high * .00005)
    if side == "BUY":
        wick_rejection = last.high > high + buffer and last.close < high
        failed_hold = previous.close > high + buffer and last.close < high and last.close < last.open
        sweep = last.low < low - buffer and last.close > low
        breakout = previous.close > high + buffer and last.close > high and last.low <= high + buffer
        pullback = last.low <= low + .35 * atr15 and last.close > low and last.close > last.open
    else:
        wick_rejection = last.low < low - buffer and last.close > low
        failed_hold = previous.close < low - buffer and last.close > low and last.close > last.open
        sweep = last.high > high + buffer and last.close < high
        breakout = previous.close < low - buffer and last.close < low and last.high >= low - buffer
        pullback = last.high >= high - .35 * atr15 and last.close < high and last.close < last.open
    fake = bool(wick_rejection or failed_hold)
    trap_reason = ("failed_break_and_reclaim" if failed_hold else
                   "wick_rejection" if wick_rejection else None)
    return {
        "fake_breakout": bool(fake),
        "trap_reason": trap_reason,
        "liquidity_sweep": bool(sweep),
        "confirmed_retest": bool(breakout),
        "support": low,
        "resistance": high,
        "pullback": bool(pullback),
        "context_ok": bool(sweep or breakout or pullback),
    }


def m5_sniper(m5, side):
    if len(m5) < 12:
        raise DataError("btc_m5_history_short")
    recent = m5[-4:]
    last = recent[-1]
    previous = recent[-2]
    midpoint = (previous.high + previous.low) / 2
    body = abs(last.close - last.open)
    span = max(last.high - last.low, 1e-9)
    if side == "BUY":
        return (last.close > last.open and last.close >= midpoint
                and last.close >= last.low + .55 * span and body >= .20 * span)
    return (last.close < last.open and last.close <= midpoint
            and last.close <= last.high - .55 * span and body >= .20 * span)


def volume_confirmation(volumes, session):
    """Require true Coinbase traded-volume data, not synthesized tick volume."""
    if volumes is None or len(volumes) < 22:
        return {"ok": False, "ratio": None, "reason": "volume_unavailable"}
    try:
        valid = [float(v) for v in volumes[-22:]]
    except (TypeError, ValueError, OverflowError):
        return {"ok": False, "ratio": None, "reason": "volume_invalid"}
    if any(not math.isfinite(v) or v < 0 for v in valid):
        return {"ok": False, "ratio": None, "reason": "volume_invalid"}
    baseline = median(valid[-21:-1])
    if baseline <= 0:
        return {"ok": False, "ratio": None, "reason": "volume_baseline_zero"}
    ratio = valid[-1] / baseline
    # Weekend liquidity may differ; use a stricter volume gate.
    return {"ok": ratio >= (1.15 if session == "WEEKEND" else .8),
            "ratio": round(ratio, 3), "reason": "ok" if ratio >= (1.15 if session == "WEEKEND" else .8) else "low_volume"}


def check_book(book, side):
    """REST level-2 snapshot only, not an integrated streaming order-flow feed."""
    if not isinstance(book, dict) or "bids" not in book or "asks" not in book:
        raise DataError("btc_book_unavailable")
    def top(rows):
        values = []
        for row in rows[:15]:
            if not isinstance(row, (list, tuple)) or len(row) < 2:
                raise DataError("btc_book_invalid")
            price, qty = float(row[0]), float(row[1])
            if not all(math.isfinite(v) and v > 0 for v in (price, qty)):
                raise DataError("btc_book_invalid")
            values.append((price, qty))
        if not values:
            raise DataError("btc_book_empty")
        return values
    bids, asks = top(book["bids"]), top(book["asks"])
    bid, ask = max(p for p, _ in bids), min(p for p, _ in asks)
    if ask <= bid:
        raise DataError("btc_crossed_book")
    midpoint = (bid + ask) / 2
    spread_bps = (ask - bid) / midpoint * 10000
    bid_notional = sum(p * q for p, q in bids)
    ask_notional = sum(p * q for p, q in asks)
    imbalance = (bid_notional - ask_notional) / (bid_notional + ask_notional)
    return {
        "spread_bps": round(spread_bps, 3),
        "imbalance": round(imbalance, 4),
        "bid": bid, "ask": ask,
        "spread_ok": spread_bps <= 6,
        "imbalance_ok": ((imbalance >= -.35) if side == "BUY" else (imbalance <= .35)),
        "ok": spread_bps <= 6 and
            ((imbalance >= -.35) if side == "BUY" else (imbalance <= .35)),
    }


def derivatives_context(payload, side, now):
    """Binance BTCUSDT perpetual evidence is a separate market from Coinbase spot.
    Missing/blocked source is explicitly unavailable, not zero funding/OI.
    """
    if not isinstance(payload, dict) or not payload.get("available"):
        return {"available": False, "risk": "UNVERIFIED"}
    try:
        funding = float(payload["funding"])
        oi = float(payload["open_interest"])
        previous_oi = float(payload["previous_open_interest"])
        stamp = float(payload["timestamp"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return {"available": False, "risk": "UNVERIFIED"}
    if (not all(math.isfinite(x) for x in (funding, oi, previous_oi, stamp))
            or oi <= 0 or previous_oi <= 0
            or not 0 <= now.timestamp() - stamp < 25 * 60):
        return {"available": False, "risk": "UNVERIFIED"}
    oi_change = (oi - previous_oi) / previous_oi
    crowded = ((side == "BUY" and funding > .0008) or
               (side == "SELL" and funding < -.0008)) and oi_change > .02
    return {"available": True, "risk": "CROWDED" if crowded else "NORMAL",
            "funding": round(funding, 6), "oi_change": round(oi_change, 4)}


def dynamic_risk(price, side, volatility, spread_bps, session):
    """Volatility-adjusted spot reference levels; fees and CFD basis unknown."""
    if not all(math.isfinite(x) and x > 0 for x in (price, volatility)):
        raise DataError("btc_bad_risk_inputs")
    ratio = volatility / price
    if ratio > .035:
        return {"status": "WAIT", "reason": "btc_extreme_volatility"}
    multiple = 1.75 if ratio > .012 else (1.55 if session == "WEEKEND" else 1.35)
    risk_distance = volatility * multiple
    spread_cost = price * max(0, spread_bps) / 10000
    if risk_distance <= 2 * spread_cost:
        return {"status": "WAIT", "reason": "btc_cost_exceeds_risk"}
    side_sign = 1 if side == "BUY" else -1
    stop = price - side_sign * risk_distance
    tp1 = price + side_sign * risk_distance * 1.8
    tp2 = price + side_sign * risk_distance * 2.8
    tp3 = price + side_sign * risk_distance * 3.8
    if min(stop, tp1, tp2, tp3) <= 0:
        return {"status": "WAIT", "reason": "btc_invalid_levels"}
    rr_after_spread = (1.8 * risk_distance - spread_cost) / (risk_distance + spread_cost)
    if rr_after_spread < 1.55:
        return {"status": "WAIT", "reason": "btc_spread_adjusted_rr_low"}
    return {"status": "OK", "sl": stop, "tp1": tp1, "tp2": tp2, "tp3": tp3,
            "rr_reference": round(rr_after_spread, 2), "volatility_regime": "HIGH" if ratio > .012 else "NORMAL",
            "sl_distance": risk_distance}


def quality_gate(now, side, price, m5, m15, atr15, volumes, book, derivatives):
    """Combines all approved filters; missing critical data = WAIT_DATA."""
    session = btc_session(now)
    liquidity = detect_liquidity(m15, side, atr15)
    if liquidity["fake_breakout"]:
        return {"status": "WAIT", "reason": "btc_false_breakout", "liquidity": liquidity}
    # Only genuine safety failures veto an otherwise valid M15 setup.
    # Liquidity context, M5 timing, modest volume, and ordinary book imbalance
    # become cautions rather than stacked independent hard stops.
    volume = volume_confirmation(volumes, session)
    market = check_book(book, side)
    if not market["spread_ok"]:
        return {"status": "WAIT", "reason": "btc_book_spread_too_wide", "book": market}
    extreme_imbalance = (market["imbalance"] <= -.80 if side == "BUY"
                         else market["imbalance"] >= .80)
    if extreme_imbalance:
        return {"status": "WAIT", "reason": "btc_extreme_book_imbalance", "book": market}
    d = derivatives_context(derivatives, side, now)
    if d["risk"] == "CROWDED":
        return {"status": "WAIT", "reason": "btc_crowded_derivatives", "derivatives": d}
    risk = dynamic_risk(price, side, atr15, market["spread_bps"], session)
    if risk["status"] != "OK":
        return risk
    cautions = []
    if not liquidity["context_ok"]:
        cautions.append("السيولة لم تعطِ تأكيداً كاملاً")
    if not m5_sniper(m5, side):
        cautions.append("توقيت M5 غير مثالي")
    if not volume["ok"]:
        cautions.append("الحجم ضعيف أو غير متاح")
    if not market["imbalance_ok"]:
        cautions.append("ميزان دفتر الأوامر غير مؤيد")
    if not d["available"]:
        cautions.append("بيانات المشتقات غير متاحة")
    return {
        "status": "OK", "liquidity": liquidity, "volume": volume, "book": market,
        "derivatives": d, "risk": risk, "session": session,
        "cautions": cautions,
        "trade_timeframe": "M15", "timing": "M5",
        "broker_spread_verified": False,
    }


def reversal_watch(h1, h4, m15, m5, atr15):
    """Early reversal-vs-pullback monitor; confidence is a heuristic evidence score,
    not a calibrated probability. Uses only completed candles.
    """
    if min(len(h1), len(h4), len(m15), len(m5)) < 55:
        return {"status": "UNAVAILABLE", "reason": "history_short"}
    def trend(bars):
        closes = [b.close for b in bars]
        fast, slow = ema(closes, 20), ema(closes, 50)
        if fast[-1] > slow[-1] and fast[-1] > fast[-4]:
            return "BUY"
        if fast[-1] < slow[-1] and fast[-1] < fast[-4]:
            return "SELL"
        return "WAIT"
    from engine import ema, rsi
    h1_side, h4_side = trend(h1), trend(h4)
    base = h4_side if h4_side in ("BUY", "SELL") else h1_side
    if base not in ("BUY", "SELL"):
        return {"status": "NEUTRAL", "base": "WAIT", "side": "WAIT",
                "kind": "غير واضح", "strength": 0, "signals": []}
    opposite = "SELL" if base == "BUY" else "BUY"
    last15, prev15 = m15[-1], m15[-2]
    last5 = m5[-1]
    recent = m15[-9:-1]
    upper, lower = max(b.high for b in recent), min(b.low for b in recent)
    fast15 = ema([b.close for b in m15], 20)
    rsi5 = rsi([b.close for b in m5[-70:]])
    # The M15 candle must itself close in the corrective direction; M5 alone cannot confirm.
    span15 = max(last15.high - last15.low, 1e-9)
    close_pos15 = (last15.close - last15.low) / span15
    m15_confirmation = (
        last15.close < last15.open and close_pos15 <= .42
        if base == "BUY" else
        last15.close > last15.open and close_pos15 >= .58
    )
    m5_confirmation = last5.close < last5.open if base == "BUY" else last5.close > last5.open
    # Early warnings: momentum loss, failed swing, and lower-timeframe structure break.
    momentum_flip = (fast15[-1] < fast15[-4] and last15.close < fast15[-1]) if base == "BUY" else (fast15[-1] > fast15[-4] and last15.close > fast15[-1])
    structure_break = (last15.close < lower - .05 * atr15) if base == "BUY" else (last15.close > upper + .05 * atr15)
    opposing_candle = bool(m15_confirmation and m5_confirmation)
    rsi_pressure = (rsi5 < 43) if base == "BUY" else (rsi5 > 57)
    h1_flip = h1_side == opposite
    h4_flip = h4_side == opposite
    failed_swing = (last15.high < prev15.high and last15.close < prev15.close) if base == "BUY" else (last15.low > prev15.low and last15.close > prev15.close)
    evidence = [momentum_flip, structure_break, opposing_candle, rsi_pressure, h1_flip, h4_flip, failed_swing]
    points = sum(bool(x) * w for x, w in zip(evidence, (12, 22, 10, 10, 18, 20, 8)))
    strength = min(95, points)
    if structure_break and m15_confirmation and (h1_flip or rsi_pressure) and (momentum_flip or opposing_candle):
        status, kind, side = "CONFIRMED", "انعكاس مؤكّد", opposite
    elif points >= 28:
        status, kind, side = "WARNING", "احتمال انعكاس مبكر", opposite
    elif points >= 16:
        status, kind, side = "PULLBACK", "تصحيح محتمل", opposite
    else:
        status, kind, side = "NONE", "الاتجاه مستمر غالبًا", "WAIT"

    target_low = target_high = target_price = target_probability = None
    if status in ("WARNING", "PULLBACK", "CONFIRMED") and atr15 > 0:
        # First opposing M15 swing level in the expected correction direction.
        if base == "BUY":
            levels = sorted(b.low for b in m15[-25:-1] if b.low < last15.close)
            target_price = levels[-1] if levels else last15.close - atr15
        else:
            levels = sorted((b.high for b in m15[-25:-1] if b.high > last15.close))
            target_price = levels[0] if levels else last15.close + atr15
        band = .15 * atr15
        target_low, target_high = target_price - band, target_price + band
        distance_atr = abs(last15.close - target_price) / atr15
        # Heuristic estimate only; not a statistically calibrated hit probability.
        target_probability = round(max(35, min(85, 35 + .45 * strength - 4 * max(0, distance_atr - 1))), 1)

    forecast = correction_forecast(base, m15, atr15)
    return {"status": status, "base": base, "side": side,
            "strength": strength, "signals": evidence,
            "h1": h1_side, "h4": h4_side, "rsi5": round(rsi5, 1),
            "structure_break": bool(structure_break),
            "m15_confirmation": bool(m15_confirmation),
            "target_price": round(target_price, 2) if target_price else None,
            "target_low": round(target_low, 2) if target_low else None,
            "target_high": round(target_high, 2) if target_high else None,
            "target_probability": target_probability,
            "bar_end": last15.end.timestamp(),
            "bar_high": last15.high, "bar_low": last15.low,
            "bar_close": last15.close, "atr15": atr15,
            "reference_high": upper, "reference_low": lower,
            "correction_forecast": forecast}
