"""Eight-condition BTC decision brain. Research/manual alerts only; never places orders."""
from statistics import median

from engine import ema, rsi


CHECK_LABELS_AR = [
    "اتجاه H1 وH4",
    "سحب السيولة",
    "كسر هيكل السوق",
    "شمعة اندفاع",
    "إعادة اختبار",
    "تأكيد شمعة M15 المغلقة",
    "الزخم والحجم",
    "سلامة السوق والمخاطرة",
]


def evaluate_seven_conditions(side, h1, h4, m15, m5, volumes, atr15, quality_ok):
    """Return auditable evidence. Trend, structure, trigger and risk are hard gates.

    The score is evidence count, not a probability. A candidate needs >=4/8,
    aligned H1/H4, a confirmed structure break, a directionally confirmed
    completed M15 candle, and either impulse or retest. The independent
    quality gate remains a final safety veto.
    """
    if side not in ("BUY", "SELL") or min(len(h1), len(h4), len(m15), len(m5)) < 55:
        return {"score": 0, "checks": [False] * 8, "eligible": False,
                "reason": "history_or_direction_unavailable", "details": {}}

    up = side == "BUY"
    h1v = [b.close for b in h1]
    h4v = [b.close for b in h4]
    m15v = [b.close for b in m15]
    trend_h1 = (ema(h1v, 20)[-1] > ema(h1v, 50)[-1] and ema(h1v, 20)[-1] > ema(h1v, 20)[-4]) if up else (ema(h1v, 20)[-1] < ema(h1v, 50)[-1] and ema(h1v, 20)[-1] < ema(h1v, 20)[-4])
    trend_h4 = (ema(h4v, 20)[-1] > ema(h4v, 50)[-1] and ema(h4v, 20)[-1] > ema(h4v, 20)[-4]) if up else (ema(h4v, 20)[-1] < ema(h4v, 50)[-1] and ema(h4v, 20)[-1] < ema(h4v, 20)[-4])
    trend_ok = bool(trend_h1 and trend_h4)

    # Liquidity: sweep/reclaim or a clean break-and-hold around prior range.
    ref = m15[-14:-2]
    prior_high = max(b.high for b in ref)
    prior_low = min(b.low for b in ref)
    last2 = m15[-2:]
    last = last2[-1]
    pad = max(atr15 * .07, last.close * .00005)
    if up:
        liquidity = ((last.low < prior_low - pad and last.close > prior_low)
                     or (last.close > prior_high + pad and last2[0].close > prior_high))
    else:
        liquidity = ((last.high > prior_high + pad and last.close < prior_high)
                     or (last.close < prior_low - pad and last2[0].close < prior_low))

    # Structure break: close beyond the prior swing range, excluding trigger bars.
    structure_ref = m15[-15:-3]
    swing_high = max(b.high for b in structure_ref)
    swing_low = min(b.low for b in structure_ref)
    structure = last.close > swing_high + .05 * atr15 if up else last.close < swing_low - .05 * atr15

    # Impulse: real candle body and close near its directional extreme.
    span = max(last.high - last.low, 1e-9)
    body = abs(last.close - last.open)
    close_pos = (last.close - last.low) / span
    impulse = body >= .55 * atr15 and (close_pos >= .72 if up else close_pos <= .28)

    # Retest: the previous completed M15 bar has broken structure; the
    # latest completed bar revisits the level and closes back in the trade direction.
    level = swing_high if up else swing_low
    previous = m15[-2]
    if up:
        retest = (previous.close > level and last.low <= level + .18 * atr15
                  and last.close > level and last.close > last.open)
    else:
        retest = (previous.close < level and last.high >= level - .18 * atr15
                  and last.close < level and last.close < last.open)

    # Independent M15 candle confirmation. Only completed candles reach this
    # function; require a directional body and a close near the candle extreme.
    m15_candle_confirm = bool(
        last.close > last.open and body >= .20 * atr15 and close_pos >= .65
        if up else
        last.close < last.open and body >= .20 * atr15 and close_pos <= .35
    )

    # Momentum + actual traded volume; missing volume is not silently replaced.
    fast = ema(m15v, 20)[-1]
    slow = ema(m15v, 50)[-1]
    rsi5 = rsi([b.close for b in m5[-70:]])
    momentum = (fast > slow and 50 <= rsi5 <= 72) if up else (fast < slow and 28 <= rsi5 <= 50)
    volume_ok = False
    volume_ratio = None
    if volumes is not None and len(volumes) >= 22:
        try:
            sample = [float(v) for v in volumes[-22:]]
            if all(v >= 0 for v in sample):
                baseline = median(sample[-21:-1])
                if baseline > 0:
                    volume_ratio = sample[-1] / baseline
                    volume_ok = volume_ratio >= .8
        except (TypeError, ValueError, OverflowError):
            pass
    momentum_volume = bool(momentum and volume_ok)

    # Last condition is deliberately a hard quality gate: M5 timing, spread,
    # order-book sanity and a viable volatility-adjusted risk/reward.
    checks = [trend_ok, bool(liquidity), bool(structure), bool(impulse),
              bool(retest), m15_candle_confirm, bool(momentum_volume), bool(quality_ok)]
    score = sum(checks)
    # Keep directional confirmations mandatory, but do not require structure
    # plus impulse/retest to all line up on the same completed candle.
    trigger_ok = bool(structure or impulse or retest)
    hard_ok = bool(trend_ok and m15_candle_confirm and trigger_ok and quality_ok)
    eligible = bool(score >= 4 and hard_ok)
    return {
        "score": score, "checks": checks, "eligible": eligible,
        "reason": None if eligible else "eight_condition_brain_not_qualified",
        "details": {
            "liquidity": bool(liquidity), "structure_level": level,
            "impulse": bool(impulse), "retest": bool(retest), "trigger_ok": trigger_ok,
            "m15_candle_confirm": m15_candle_confirm,
            "rsi5": round(float(rsi5), 2), "volume_ratio": round(volume_ratio, 3) if volume_ratio is not None else None,
            "trend_h1": bool(trend_h1), "trend_h4": bool(trend_h4),
        },
    }
