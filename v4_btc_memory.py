"""Persistent BTC market memory: context only, never a rule or a prediction.

Every item carries its source and candle timestamps. Items decay (expire) and
are invalidated by completed closes. Only bars newer than the last processed
one are read, so a restart or an overlapping fetch never double counts.
"""
from datetime import datetime, timezone

from engine import atr
from v4_btc_quality import btc_session

UTC = timezone.utc
KEY = "v4_btc_memory"
TTL = {"M15": 48 * 3600, "H1": 10 * 86400}
MINUTES = {"M15": 15, "H1": 60}
SESSION_DAYS = 14
MAX_LEVELS = 120


def load(store):
    state = store.get(KEY)
    if not isinstance(state, dict):
        state = {}
    state.setdefault("levels", [])
    state.setdefault("cursor", {})
    state.setdefault("sessions", {})
    return state


def _merge(levels, item, tolerance):
    """Same kind at practically the same price is one level, touched again."""
    for old in levels:
        if (old["status"] == "ACTIVE" and old["tf"] == item["tf"] and old["kind"] == item["kind"]
                and abs(old["price"] - item["price"]) <= tolerance):
            old["touches"] += 1
            old["last_seen"] = item["last_seen"]
            old["expires"] = item["expires"]
            # Repeated swings at one price are where resting orders tend to sit.
            old["liquidity_zone"] = True
            return
    levels.append(item)


def _level(kind, price, bar, tf, source):
    stamp = bar.end.timestamp()
    return {"id": f"{tf}-{kind}-{int(stamp)}", "kind": kind, "tf": tf,
            "price": round(float(price), 2), "created": stamp, "last_seen": stamp,
            "expires": stamp + TTL[tf], "touches": 1, "status": "ACTIVE",
            "liquidity_zone": False, "source": source, "history": []}


def _react(level, bar, pad):
    """Structural update of one level from one completed bar."""
    stamp, price = bar.end.timestamp(), level["price"]
    if stamp <= level["created"]:
        return
    resistance = level["kind"] == "RESISTANCE"
    beyond = bar.close > price + pad if resistance else bar.close < price - pad
    if level.get("broken"):
        failed = bar.close < price - pad if resistance else bar.close > price + pad
        if failed:
            level["status"] = "INVALIDATED"
            level["invalidated"] = stamp
            level["history"].append({"event": "FAILED_BREAKOUT", "time": stamp})
        elif ((bar.low <= price + pad and bar.close >= price) if resistance
              else (bar.high >= price - pad and bar.close <= price)):
            level["history"].append({"event": "RETEST_HELD", "time": stamp})
            level["last_seen"] = stamp
            level["expires"] = stamp + TTL[level["tf"]]
    elif beyond:
        level["broken"] = stamp
        level["history"].append({"event": "BREAKOUT", "time": stamp})
    elif (bar.high >= price - pad if resistance else bar.low <= price + pad):
        level["history"].append({"event": "REJECTION", "time": stamp})
        level["touches"] += 1
        level["last_seen"] = stamp
    level["history"] = level["history"][-8:]


def _session_stats(state, bar):
    day = bar.start.astimezone(UTC).strftime("%Y-%m-%d")
    name = btc_session(bar.start)
    bucket = state["sessions"].setdefault(day, {}).setdefault(
        name, {"bars": 0, "range_pct": 0.0, "up": 0, "down": 0})
    bucket["bars"] += 1
    bucket["range_pct"] += (bar.high - bar.low) / bar.close * 100
    bucket["up"] += int(bar.close > bar.open)
    bucket["down"] += int(bar.close < bar.open)


def update(store, bars, tf, now, source="coinbase_spot"):
    """Feed completed bars of one timeframe ("M15" or "H1") into memory."""
    state = load(store)
    bars = [b for b in bars if b.end <= now and b.minutes == MINUTES[tf]]
    if len(bars) < 20:
        return state
    cursor = float(state["cursor"].get(tf) or 0)
    volatility = max(float(atr(bars[-40:])), 1e-9)
    pad, tolerance = .15 * volatility, .25 * volatility
    levels = state["levels"]
    for i in range(2, len(bars)):
        bar = bars[i]
        if bar.end.timestamp() <= cursor:
            continue
        for level in levels:
            if level["tf"] == tf and level["status"] == "ACTIVE":
                _react(level, bar, pad)
        # A swing is only known once two later bars have completed.
        if i >= 4:
            window = bars[i - 4:i + 1]
            pivot = window[2]
            if all(pivot.high > b.high for j, b in enumerate(window) if j != 2):
                _merge(levels, _level("RESISTANCE", pivot.high, pivot, tf,
                                      f"{source} {tf} swing high"), tolerance)
            if all(pivot.low < b.low for j, b in enumerate(window) if j != 2):
                _merge(levels, _level("SUPPORT", pivot.low, pivot, tf,
                                      f"{source} {tf} swing low"), tolerance)
        if tf == "M15":
            _session_stats(state, bar)
    state["cursor"][tf] = max(cursor, bars[-1].end.timestamp())
    stamp = now.timestamp()
    live = [x for x in levels if x["expires"] > stamp]
    state["levels"] = sorted(live, key=lambda x: x["last_seen"])[-MAX_LEVELS:]
    oldest = datetime.fromtimestamp(stamp - SESSION_DAYS * 86400, UTC).strftime("%Y-%m-%d")
    state["sessions"] = {d: v for d, v in state["sessions"].items() if d >= oldest}
    state.setdefault("volatility", {})[tf] = {
        "atr": round(volatility, 2), "atr_pct": round(volatility / bars[-1].close * 100, 3),
        "time": bars[-1].end.timestamp(), "source": source}
    store.set(KEY, state)
    return state


def context(store, price, now):
    """Nearest unexpired, uninvalidated levels around price, with provenance."""
    live = [x for x in load(store)["levels"]
            if x["status"] == "ACTIVE" and x["expires"] > now.timestamp()]
    above, below = [], []
    for level in live:
        flipped = bool(level.get("broken"))
        role = level["kind"]
        if flipped:
            role = "SUPPORT" if role == "RESISTANCE" else "RESISTANCE"
        if role == "RESISTANCE" and level["price"] > price:
            above.append(level)
        elif role == "SUPPORT" and level["price"] < price:
            below.append(level)
    return {"resistance": min(above, key=lambda x: x["price"], default=None),
            "support": max(below, key=lambda x: x["price"], default=None)}


def session_summary(store, name):
    days = [v[name] for v in load(store)["sessions"].values() if name in v]
    bars = sum(d["bars"] for d in days)
    if not bars:
        return None
    return {"days": len(days), "bars": bars,
            "avg_range_pct": round(sum(d["range_pct"] for d in days) / bars, 3),
            "up": sum(d["up"] for d in days), "down": sum(d["down"] for d in days)}


def context_line(found):
    """One concise Arabic card line, or nothing when memory has no level."""
    parts = []
    for key, label in (("support", "دعم"), ("resistance", "مقاومة")):
        level = found.get(key)
        if level:
            parts.append(f"{label} ${level['price']:,.0f} ({level['tf']}، لمسات {level['touches']})")
    return "🧠 <b>ذاكرة السوق:</b> " + " · ".join(parts) + "\n" if parts else ""
