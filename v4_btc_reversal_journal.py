"""Outcome tracking for BTC reversal warnings. Manual research only; no orders."""
from math import isfinite

JOURNAL_KEY = "v4_btc_reversal_journal"
ACTIVE_KEY = "v4_btc_reversal_active"
MAX_RECORDS = 250
HORIZON_BARS = 16  # four hours of completed M15 candles


EPISODE_KEY = "v4_btc_reversal_episode"
RANK = {"PULLBACK": 1, "WARNING": 2, "CONFIRMED": 3}
QUIET_RESET = 60 * 60      # this long without evidence ends an episode
REMINDER = 4 * 3600


def reversal_alert_due(store, reversal, now):
    """One alert per episode: repeat only on escalation, new side or a long reminder."""
    episode = store.get(EPISODE_KEY) or {}
    rank = RANK.get(reversal.get("status"))
    stamp = now.timestamp()
    if rank is None:
        # Unavailable data is not evidence that the episode ended.
        if episode and reversal.get("status") in ("NONE", "NEUTRAL"):
            quiet = episode.setdefault("quiet_since", stamp)
            store.set(EPISODE_KEY, {} if stamp - quiet >= QUIET_RESET else episode)
        return False
    if episode.pop("quiet_since", None) is not None:
        store.set(EPISODE_KEY, episode)
    return (not episode or episode.get("side") != reversal.get("side")
            or rank > episode.get("rank", 0) or stamp - episode.get("sent_at", 0) >= REMINDER)


def reversal_alert_sent(store, reversal, now):
    store.set(EPISODE_KEY, {"side": reversal.get("side"), "rank": RANK[reversal["status"]],
                            "sent_at": now.timestamp()})


def _finite(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def record_reversal_alert(store, reversal, now, alert_key):
    """Start tracking only after Telegram confirms delivery of a real warning."""
    if not isinstance(reversal, dict) or reversal.get("status") not in ("WARNING", "PULLBACK", "CONFIRMED"):
        return False
    base = reversal.get("base")
    side = reversal.get("side")
    if base not in ("BUY", "SELL") or side != ("SELL" if base == "BUY" else "BUY"):
        return False
    values = {key: _finite(reversal.get(key)) for key in (
        "target_low", "target_high", "reference_high", "reference_low",
        "atr15", "bar_end", "bar_high", "bar_low", "bar_close",
    )}
    if any(value is None for value in values.values()):
        return False
    if (values["target_low"] <= 0 or values["target_high"] < values["target_low"]
            or values["atr15"] <= 0 or values["bar_end"] <= 0
            or values["bar_high"] < values["bar_low"]):
        return False
    journal = store.get(JOURNAL_KEY) or []
    if not isinstance(journal, list):
        journal = []
    if any(isinstance(item, dict) and item.get("id") == alert_key for item in journal):
        return False
    item = {
        "id": str(alert_key), "created": float(now.timestamp()),
        "base": base, "side": side, "alert_status": reversal.get("status"),
        "strength": int(reversal.get("strength") or 0),
        "m15_confirmation": bool(reversal.get("m15_confirmation")),
        **values, "last_bar_end": values["bar_end"], "bars_seen": 0,
        "target_reached": False, "outcome": "OPEN",
    }
    journal.append(item)
    store.set(JOURNAL_KEY, journal[-MAX_RECORDS:])
    active = store.get(ACTIVE_KEY) or []
    if not isinstance(active, list):
        active = []
    active.append(dict(item))
    store.set(ACTIVE_KEY, active[-20:])
    return True


def advance_reversal_observations(store, reversal, now):
    """Score only subsequent completed M15 bars; gaps and same-bar conflicts stay unscored."""
    if not isinstance(reversal, dict):
        return 0
    bar_end = _finite(reversal.get("bar_end"))
    high = _finite(reversal.get("bar_high"))
    low = _finite(reversal.get("bar_low"))
    close = _finite(reversal.get("bar_close"))
    atr15 = _finite(reversal.get("atr15"))
    h1, h4 = reversal.get("h1"), reversal.get("h4")
    if (None in (bar_end, high, low, close, atr15) or atr15 <= 0
            or high < low or bar_end <= 0):
        return 0
    active = store.get(ACTIVE_KEY) or []
    journal = store.get(JOURNAL_KEY) or []
    if not isinstance(active, list) or not isinstance(journal, list):
        return 0
    changed = 0
    remaining = []
    by_id = {item.get("id"): item for item in journal if isinstance(item, dict)}
    for item in active:
        if not isinstance(item, dict) or item.get("outcome") != "OPEN":
            continue
        if bar_end <= float(item.get("last_bar_end") or 0):
            remaining.append(item)
            continue
        # M15 bars should advance in exact 15-minute steps. Missing bars are not guessed.
        if bar_end - float(item["last_bar_end"]) != 900:
            item["outcome"] = "DATA_GAP_UNVERIFIED"
        else:
            item["last_bar_end"] = bar_end
            item["bars_seen"] = int(item.get("bars_seen") or 0) + 1
            base = item["base"]
            invalidated = (close > item["reference_high"] + .10 * item["atr15"]
                           if base == "BUY" else
                           close < item["reference_low"] - .10 * item["atr15"])
            target_hit = (low <= item["target_high"] and high >= item["target_low"])
            if invalidated and target_hit:
                item["outcome"] = "SAME_BAR_AMBIGUOUS"
            else:
                if target_hit:
                    item["target_reached"] = True
                if h1 == item["side"] and h4 == item["side"]:
                    item["outcome"] = "REVERSAL_CONFIRMED"
                elif invalidated:
                    item["outcome"] = "PULLBACK_ONLY" if item.get("target_reached") else "TREND_RESUMED"
                elif item["bars_seen"] >= HORIZON_BARS:
                    if item.get("target_reached"):
                        item["outcome"] = "PULLBACK_ONLY"
                    elif h1 == item["side"]:
                        item["outcome"] = "EARLY_REVERSAL_UNCONFIRMED"
                    else:
                        item["outcome"] = "UNRESOLVED_TIMEOUT"
        if item["outcome"] == "OPEN":
            remaining.append(item)
        else:
            item["closed"] = float(now.timestamp())
            changed += 1
        stored = by_id.get(item.get("id"))
        if stored is not None:
            stored.update(item)
    store.set(ACTIVE_KEY, remaining)
    store.set(JOURNAL_KEY, journal[-MAX_RECORDS:])
    return changed


def reversal_stats_message(store):
    journal = store.get(JOURNAL_KEY) or []
    if not isinstance(journal, list):
        journal = []
    outcomes = {}
    for item in journal:
        if not isinstance(item, dict):
            continue
        outcome = item.get("outcome")
        if outcome and outcome != "OPEN":
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
    active = sum(1 for item in journal if isinstance(item, dict) and item.get("outcome") == "OPEN")
    total = sum(outcomes.values())
    labels = {
        "REVERSAL_CONFIRMED": "انعكاس تأكد على H1 وH4",
        "PULLBACK_ONLY": "تصحيح وصل هدفه ثم عاد/لم يثبت انعكاساً",
        "TREND_RESUMED": "الاتجاه الأصلي استأنف قبل الهدف",
        "EARLY_REVERSAL_UNCONFIRMED": "انعكاس مبكر غير مكتمل",
        "UNRESOLVED_TIMEOUT": "انتهت المتابعة دون حسم",
        "DATA_GAP_UNVERIFIED": "بيانات ناقصة — غير محسوم",
        "SAME_BAR_AMBIGUOUS": "شمعة ملتبسة — غير محسوم",
    }
    lines = [f"{labels.get(key, key)}: {value}" for key, value in sorted(outcomes.items())]
    return (
        "🧭 <b>تقييم إنذارات الانعكاس</b>\n"
        f"إنذارات مسجلة: {len(journal)} · قيد المتابعة: {active}\n"
        f"نتائج مغلقة: {total}\n"
        + ("\n".join(lines) if lines else "لا توجد نتائج مغلقة بعد") + "\n"
        + "<i>تقييم تاريخي وصفي فقط؛ لا يمثل احتمالاً معايراً أو ربحاً فعلياً.</i>"
    )
