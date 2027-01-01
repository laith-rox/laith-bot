"""Experimental, read-only technical confirmation for Laith Single.

This module is deliberately NOT imported by bot.py and cannot alter entries.
It adds an independent ADX/DI + Bollinger context label for offline comparison.
"""
from math import isfinite, sqrt

from market import resample


def _true_ranges(bars):
    out = []
    for prev, bar in zip(bars, bars[1:]):
        out.append(max(bar.high - bar.low,
                       abs(bar.high - prev.close),
                       abs(bar.low - prev.close)))
    return out


def _wilder(values, period):
    if len(values) < period:
        return None
    current = sum(values[:period]) / period
    result = [current]
    for value in values[period:]:
        current = (current * (period - 1) + value) / period
        result.append(current)
    return result


def adx_di(bars, period=14):
    """Return latest ADX, +DI, -DI from completed OHLC bars; else None."""
    if len(bars) < period * 2 + 1:
        return None
    tr, plus_dm, minus_dm = [], [], []
    for prev, bar in zip(bars, bars[1:]):
        up, down = bar.high - prev.high, prev.low - bar.low
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
        tr.append(max(bar.high - bar.low, abs(bar.high - prev.close),
                      abs(bar.low - prev.close)))
    smooth_tr = _wilder(tr, period)
    smooth_plus = _wilder(plus_dm, period)
    smooth_minus = _wilder(minus_dm, period)
    if not smooth_tr or len(smooth_tr) != len(smooth_plus):
        return None
    dx = []
    for t, p, m in zip(smooth_tr, smooth_plus, smooth_minus):
        if t <= 0:
            return None
        pdi, mdi = 100 * p / t, 100 * m / t
        denom = pdi + mdi
        dx.append(100 * abs(pdi - mdi) / denom if denom else 0.0)
    adx_values = _wilder(dx, period)
    if not adx_values:
        return None
    t, p, m = smooth_tr[-1], smooth_plus[-1], smooth_minus[-1]
    return {"adx": adx_values[-1], "plus_di": 100 * p / t,
            "minus_di": 100 * m / t}


def bollinger(bars, period=20, deviations=2.0):
    """Return latest middle/upper/lower bands from completed closes."""
    if len(bars) < period:
        return None
    closes = [b.close for b in bars[-period:]]
    mean = sum(closes) / period
    variance = sum((x - mean) ** 2 for x in closes) / period
    width = deviations * sqrt(variance)
    return {"middle": mean, "upper": mean + width, "lower": mean - width}


def evaluate_confirmation(bars_5m, side):
    """Label an existing BUY/SELL idea as SUPPORTIVE/NEUTRAL/CONFLICT.

    Requires enough completed M15 candles. Never returns a trade instruction.
    """
    if side not in ("BUY", "SELL"):
        return {"label": "UNAVAILABLE", "reason": "no_directional_signal"}
    m15 = resample(bars_5m, 15)
    adx = adx_di(m15)
    bands = bollinger(m15)
    if adx is None or bands is None:
        return {"label": "UNAVAILABLE", "reason": "insufficient_history"}
    bar = m15[-1]
    directional = adx["plus_di"] > adx["minus_di"] if side == "BUY" else adx["minus_di"] > adx["plus_di"]
    close_side = bar.close > bands["middle"] if side == "BUY" else bar.close < bands["middle"]
    if adx["adx"] >= 18 and directional and close_side:
        label = "SUPPORTIVE"
    elif adx["adx"] >= 22 and not directional and not close_side:
        label = "CONFLICT"
    else:
        label = "NEUTRAL"
    values = [adx["adx"], adx["plus_di"], adx["minus_di"],
              bands["middle"], bands["upper"], bands["lower"]]
    if not all(isfinite(x) for x in values):
        return {"label": "UNAVAILABLE", "reason": "invalid_indicator"}
    return {"label": label, "adx": round(adx["adx"], 2),
            "plus_di": round(adx["plus_di"], 2),
            "minus_di": round(adx["minus_di"], 2),
            "bb_middle": round(bands["middle"], 2),
            "bb_upper": round(bands["upper"], 2),
            "bb_lower": round(bands["lower"], 2),
            "note": "research_only_no_entry_effect"}
