"""BTC market-regime classifier. Descriptive context only; not a trade trigger."""
from engine import atr, ema


def classify_market_regime(h1, h4):
    """Classify trend/range/transition/volatility using completed H1/H4 bars.

    Returns an evidence summary, never a probability or standalone entry signal.
    """
    if min(len(h1), len(h4)) < 55:
        return {"key": "UNAVAILABLE", "label_ar": "غير متاح",
                "bias": "WAIT", "efficiency": None, "atr_pct": None,
                "ema_spread_atr": None}
    c1 = [bar.close for bar in h1]
    c4 = [bar.close for bar in h4]
    fast1, slow1 = ema(c1, 20), ema(c1, 50)
    fast4, slow4 = ema(c4, 20), ema(c4, 50)
    trend1 = "BUY" if fast1[-1] > slow1[-1] and fast1[-1] > fast1[-4] else (
        "SELL" if fast1[-1] < slow1[-1] and fast1[-1] < fast1[-4] else "WAIT")
    trend4 = "BUY" if fast4[-1] > slow4[-1] and fast4[-1] > fast4[-4] else (
        "SELL" if fast4[-1] < slow4[-1] and fast4[-1] < fast4[-4] else "WAIT")
    atr1 = max(float(atr(h1[-40:])), 1e-9)
    price = max(float(c1[-1]), 1e-9)
    atr_pct = atr1 / price
    spread = abs(fast1[-1] - slow1[-1]) / atr1
    sample = c1[-21:]
    path = sum(abs(b - a) for a, b in zip(sample, sample[1:]))
    efficiency = abs(sample[-1] - sample[0]) / path if path > 0 else 0.0

    if atr_pct >= .012:
        key, label, bias = "HIGH_VOLATILITY", "تذبذب مرتفع", "WAIT"
    elif trend1 == trend4 and trend1 in ("BUY", "SELL") and spread >= .55 and efficiency >= .30:
        key = "TRENDING_UP" if trend1 == "BUY" else "TRENDING_DOWN"
        label = "اتجاه صاعد" if trend1 == "BUY" else "اتجاه هابط"
        bias = trend1
    elif spread <= .30 and efficiency <= .25:
        key, label, bias = "RANGE", "سوق عرضي", "WAIT"
    else:
        key, label, bias = "TRANSITION", "مرحلة انتقالية", "WAIT"

    return {
        "key": key, "label_ar": label, "bias": bias,
        "efficiency": round(efficiency, 3),
        "atr_pct": round(atr_pct * 100, 3),
        "ema_spread_atr": round(spread, 3),
        "h1_trend": trend1, "h4_trend": trend4,
    }
