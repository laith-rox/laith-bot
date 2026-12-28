"""Evidence-weighted BTC market brain. Manual research alerts only; never places orders."""
from statistics import median
from engine import ema, rsi

CHECK_LABELS_AR = [
    "قراءة اتجاه H1 وH4",
    "سلوك السيولة",
    "بنية السوق",
    "قوة الاندفاع",
    "إعادة الاختبار",
    "سلوك شمعة M15 المغلقة",
    "الزخم والحجم",
    "جودة التنفيذ والمخاطرة",
]


def evaluate_seven_conditions(side, h1, h4, m15, m5, volumes, atr15, quality_ok,
                              previous_day=None):
    """Score competing directional hypotheses; no indicator checklist is a trade gate.

    The eight fields are explanatory evidence, not a probability. Daily candle
    context contributes to the directional score. Only valid history, a viable
    risk/market-quality assessment and a minimum multi-source evidence floor
    can qualify a manual alert.
    """
    if side not in ("BUY", "SELL") or min(len(h1), len(h4), len(m15), len(m5)) < 55:
        return {"score": 0, "checks": [False] * 8, "eligible": False,
                "reason": "history_or_direction_unavailable", "details": {}}
    up = side == "BUY"
    h1v, h4v, m15v = ([b.close for b in seq] for seq in (h1, h4, m15))
    fast1, slow1 = ema(h1v, 20), ema(h1v, 50)
    fast4, slow4 = ema(h4v, 20), ema(h4v, 50)
    trend_h1 = fast1[-1] > slow1[-1] if up else fast1[-1] < slow1[-1]
    trend_h4 = fast4[-1] > slow4[-1] if up else fast4[-1] < slow4[-1]
    trend_momentum = fast1[-1] > fast1[-4] if up else fast1[-1] < fast1[-4]
    trend_score = int(bool(trend_h1)) + int(bool(trend_h4)) + int(bool(trend_momentum))

    # Previous completed daily candle: body, close location, and range location.
    daily_score = 0
    daily_details = {"available": False}
    if previous_day is not None:
        day_range = max(previous_day.high - previous_day.low, 1e-9)
        close_pos = (previous_day.close - previous_day.low) / day_range
        body_ratio = abs(previous_day.close - previous_day.open) / day_range
        daily_direction = ("BUY" if previous_day.close > previous_day.open else
                           "SELL" if previous_day.close < previous_day.open else "WAIT")
        if daily_direction == side:
            daily_score += 1
        if (close_pos >= .65 if up else close_pos <= .35):
            daily_score += 1
        if body_ratio >= .45:
            daily_score += 1
        daily_details = {"available": True, "direction": daily_direction,
                         "close_position": round(close_pos, 3),
                         "body_ratio": round(body_ratio, 3), "score": daily_score}

    ref = m15[-14:-2]
    prior_high, prior_low = max(b.high for b in ref), min(b.low for b in ref)
    last, previous = m15[-1], m15[-2]
    pad = max(atr15 * .07, last.close * .00005)
    sweep = ((last.low < prior_low - pad and last.close > prior_low) if up else
             (last.high > prior_high + pad and last.close < prior_high))
    breakout = ((last.close > prior_high + pad and previous.close > prior_high) if up else
                (last.close < prior_low - pad and previous.close < prior_low))
    liquidity = bool(sweep or breakout)

    structure_ref = m15[-15:-3]
    swing_high, swing_low = max(b.high for b in structure_ref), min(b.low for b in structure_ref)
    structure = last.close > swing_high if up else last.close < swing_low
    span = max(last.high - last.low, 1e-9)
    body = abs(last.close - last.open)
    close_pos = (last.close - last.low) / span
    impulse = body >= .45 * atr15 and (close_pos >= .68 if up else close_pos <= .32)
    level = swing_high if up else swing_low
    retest = ((previous.close > level and last.low <= level + .20 * atr15 and last.close > level)
              if up else
              (previous.close < level and last.high >= level - .20 * atr15 and last.close < level))
    m15_confirm = bool(last.close > last.open and close_pos >= .58 if up else
                       last.close < last.open and close_pos <= .42)

    fast15, slow15 = ema(m15v, 20), ema(m15v, 50)
    rsi5 = rsi([b.close for b in m5[-70:]])
    momentum = (fast15[-1] > fast15[-4] and rsi5 >= 48) if up else (
        fast15[-1] < fast15[-4] and rsi5 <= 52)
    volume_ratio = None
    volume_ok = False
    if volumes is not None and len(volumes) >= 22:
        try:
            sample = [float(v) for v in volumes[-22:]]
            if all(v >= 0 for v in sample):
                baseline = median(sample[-21:-1])
                if baseline > 0:
                    volume_ratio = sample[-1] / baseline
                    volume_ok = volume_ratio >= .65
        except (TypeError, ValueError, OverflowError):
            pass
    momentum_volume = bool(momentum and volume_ok)

    # Evidence is deliberately soft: conflicting timeframes lower conviction,
    # but do not automatically suppress a counter-trend reversal hypothesis.
    checks = [trend_score >= 2, bool(liquidity), bool(structure), bool(impulse),
              bool(retest), m15_confirm, bool(momentum_volume), bool(quality_ok)]
    raw_score = (trend_score + daily_score + int(liquidity) + int(structure) +
                 int(impulse) + int(retest) + int(m15_confirm) +
                 int(momentum) + int(volume_ok))
    trigger = bool(liquidity or structure or impulse or retest or m15_confirm)
    # A real M15 price-action trigger plus 3 evidence points is enough to
    # qualify a cautious candidate. Remaining checks describe conviction;
    # they are not a checklist that every item must pass.
    eligible = bool(quality_ok and trigger and raw_score >= 3)
    return {
        "score": min(8, sum(checks)), "evidence_score": raw_score,
        "checks": checks, "eligible": eligible,
        "reason": None if eligible else "evidence_not_yet_convincing",
        "details": {
            "liquidity": liquidity, "structure_level": level,
            "structure": bool(structure), "impulse": bool(impulse),
            "retest": bool(retest), "trigger_ok": trigger,
            "m15_candle_confirm": m15_confirm,
            "rsi5": round(float(rsi5), 2),
            "volume_ratio": round(volume_ratio, 3) if volume_ratio is not None else None,
            "trend_h1": bool(trend_h1), "trend_h4": bool(trend_h4),
            "trend_score": trend_score, "daily": daily_details,
        },
    }



def classify_opportunity(evidence_score, directional_edge):
    """Classify evidence strength; this is a heuristic grade, not probability."""
    try:
        score, edge = int(evidence_score), int(directional_edge)
    except (TypeError, ValueError, OverflowError):
        return "WAIT"
    if edge < 1 or score < 3:
        return "WAIT"
    if score >= 6 and edge >= 2:
        return "STRONG"
    return "GOOD"
