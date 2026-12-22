"""Approved strategies, as code. A proposal must pass its strategy's checks,
computed from an indicator snapshot the code produced (not numbers the model typed).

Add a strategy here only after it has been backtested, paper traded and
approved by the human (see PLAN.md, strategy pipeline).
"""
from __future__ import annotations

TOL = 1e-6


def _trend_pullback(snap: dict, side: str, entry: float, stop: float, target: float) -> list[str]:
    f: list[str] = []
    need = ("last_close", "vwap", "ema9", "ema21", "rsi14", "atr14", "low_last3", "high_last3",
            "day_high", "day_low", "volume_vs_avg20", "trend", "last_candle")
    missing = [k for k in need if snap.get(k) is None]
    if missing:
        return [f"snapshot is missing {', '.join(missing)}"]
    close, vwap, ema9, atr = snap["last_close"], snap["vwap"], snap["ema9"], snap["atr14"]
    risk = abs(entry - stop)

    if abs(entry - close) / close > 0.003:
        f.append(f"entry {entry} is more than 0.3% from the snapshot's last close {close}")
    if abs(close - vwap) / vwap > 0.03:
        f.append("price is more than 3% from VWAP (chasing)")
    if (snap["day_high"] - snap["day_low"]) / close > 0.03:
        f.append("day's range is more than 3% of price (too volatile)")
    if snap["volume_vs_avg20"] < 1.0:
        f.append(f"volume {snap['volume_vs_avg20']}x average is below 1.0x")
    min_risk = max(0.5 * atr, 0.0025 * entry)
    if risk + TOL < min_risk:
        f.append(f"stop is {risk:.2f} away; needs at least {min_risk:.2f} (0.5 x ATR and 0.25%)")
    if abs(target - entry) + TOL < 2 * risk * 0.99:
        f.append("target must be at least 2 x the risk")

    if side == "BUY":
        if snap["trend"] != "up":
            f.append(f"trend is {snap['trend']}, needs up")
        pull = min(abs(snap["low_last3"] - ema9), abs(snap["low_last3"] - vwap)) / close
        if pull > 0.003:
            f.append(f"no pullback: last-3 low is {pull * 100:.2f}% from EMA9/VWAP (max 0.3%)")
        if snap["last_candle"] != "green":
            f.append("last candle is not green")
        if not (50 <= snap["rsi14"] <= 70):
            f.append(f"RSI {snap['rsi14']} outside 50-70")
        if stop >= snap["low_last3"]:
            f.append(f"stop {stop} must be below the last-3 low {snap['low_last3']}")
    elif side == "SELL":
        if snap["trend"] != "down":
            f.append(f"trend is {snap['trend']}, needs down")
        pull = min(abs(snap["high_last3"] - ema9), abs(snap["high_last3"] - vwap)) / close
        if pull > 0.003:
            f.append(f"no pullback: last-3 high is {pull * 100:.2f}% from EMA9/VWAP (max 0.3%)")
        if snap["last_candle"] != "red":
            f.append("last candle is not red")
        if not (30 <= snap["rsi14"] <= 50):
            f.append(f"RSI {snap['rsi14']} outside 30-50")
        if stop <= snap["high_last3"]:
            f.append(f"stop {stop} must be above the last-3 high {snap['high_last3']}")
    else:
        f.append("side must be BUY or SELL")
    return f


STRATEGIES = {
    "trend_pullback": _trend_pullback,
}


def check(setup: str, snap: dict, side: str, entry: float, stop: float, target: float) -> list[str]:
    fn = STRATEGIES.get(setup)
    if fn is None:
        return [f"unknown setup {setup!r}; approved setups: {', '.join(STRATEGIES)}"]
    return fn(snap, side, entry, stop, target)
