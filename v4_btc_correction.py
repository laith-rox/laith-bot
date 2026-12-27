"""BTC correction depth and duration forecast from completed M15 candles.

Heuristic scenario ranges for manual research alerts; not calibrated probabilities.
"""
from math import ceil, floor, isfinite
from statistics import median


def correction_forecast(base, bars, atr15):
    """Return shallow/deep corrective levels and time windows in M15 bars."""
    if base not in ("BUY", "SELL") or len(bars) < 10:
        return {"available": False, "reason": "history_short"}
    try:
        atr_value = float(atr15)
        close = float(bars[-1].close)
    except (TypeError, ValueError, OverflowError, AttributeError):
        return {"available": False, "reason": "invalid_inputs"}
    if not isfinite(atr_value) or atr_value <= 0 or not isfinite(close) or close <= 0:
        return {"available": False, "reason": "invalid_inputs"}

    window = bars[-33:-1]
    pivots = []
    for i in range(1, len(window) - 1):
        prev, bar, nxt = window[i - 1], window[i], window[i + 1]
        if base == "BUY":
            if bar.low <= prev.low and bar.low <= nxt.low and bar.low < close - .05 * atr_value:
                pivots.append(float(bar.low))
        else:
            if bar.high >= prev.high and bar.high >= nxt.high and bar.high > close + .05 * atr_value:
                pivots.append(float(bar.high))

    if base == "BUY":
        levels = sorted(set(pivots), reverse=True)
        shallow = levels[0] if levels else min(float(b.low) for b in window)
        deep = levels[1] if len(levels) > 1 else min(float(b.low) for b in window)
        if deep >= shallow:
            deep = shallow - .65 * atr_value
    else:
        levels = sorted(set(pivots))
        shallow = levels[0] if levels else max(float(b.high) for b in window)
        deep = levels[1] if len(levels) > 1 else max(float(b.high) for b in window)
        if deep <= shallow:
            deep = shallow + .65 * atr_value

    recent = bars[-13:-1]
    opposing_bodies = [
        abs(float(b.close) - float(b.open))
        for b in recent
        if (b.close < b.open if base == "BUY" else b.close > b.open)
        and abs(float(b.close) - float(b.open)) > 0
    ]
    ranges = [max(float(b.high) - float(b.low), 0.0) for b in recent]
    pace = median(opposing_bodies) if len(opposing_bodies) >= 2 else (
        median(ranges) * .28 if ranges else atr_value * .25
    )
    pace = max(atr_value * .12, min(pace, atr_value * .85))

    def scenario(level):
        distance = abs(close - level)
        bars_needed = max(1.0, distance / pace)
        min_bars = max(1, min(32, floor(bars_needed * .75)))
        max_bars = max(min_bars, min(32, ceil(bars_needed * 1.35)))
        band = .12 * atr_value
        return {
            "price": round(level, 2),
            "low": round(level - band, 2),
            "high": round(level + band, 2),
            "duration_min_minutes": min_bars * 15,
            "duration_max_minutes": max_bars * 15,
            "eta_min_epoch": bars[-1].end.timestamp() + min_bars * 900,
            "eta_max_epoch": bars[-1].end.timestamp() + max_bars * 900,
        }

    return {
        "available": True,
        "method": "M15 swing pivots + recent corrective candle pace",
        "pace_per_m15": round(pace, 4),
        "shallow": scenario(shallow),
        "deep": scenario(deep),
    }
