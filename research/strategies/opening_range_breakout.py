"""DRAFT (not approved): opening-range breakout on 5-minute candles.

Long when price closes above the first 15 minutes' high on strong volume, in the
direction of the trend; short is the mirror image. Stop at the other side of
the opening range, no further than 1 x ATR and at least 0.25% away; target 2 x risk.
"""
from __future__ import annotations

import math

TICK = 0.05


def _down(x):
    return math.floor(x / TICK + 1e-9) * TICK


def _up(x):
    return math.ceil(x / TICK - 1e-9) * TICK


def check(snap, side, entry, stop, target):
    f = []
    need = ("last_close", "opening_range_high", "opening_range_low", "vwap", "atr14", "volume_vs_avg20", "last_candle")
    if any(snap.get(k) is None for k in need):
        return ["snapshot incomplete"]
    if snap.get("bars_today", 0) < 4:
        f.append("opening range not finished")
    if snap["volume_vs_avg20"] < 1.5:
        f.append("volume below 1.5x average")
    risk = abs(entry - stop)
    if risk < max(0.5 * snap["atr14"], 0.0025 * entry):
        f.append("stop too close")
    if abs(target - entry) < 2 * risk * 0.99:
        f.append("target below 2 x risk")
    if side == "BUY":
        if not (snap["last_close"] > snap["opening_range_high"] and snap["last_close"] > snap["vwap"]):
            f.append("no breakout above the opening range and VWAP")
        if snap["last_candle"] != "green":
            f.append("breakout candle not green")
    elif side == "SELL":
        if not (snap["last_close"] < snap["opening_range_low"] and snap["last_close"] < snap["vwap"]):
            f.append("no breakdown below the opening range and VWAP")
        if snap["last_candle"] != "red":
            f.append("breakdown candle not red")
    return f


def signal(snap, sides="both"):
    if any(snap.get(k) is None for k in ("last_close", "opening_range_high", "opening_range_low", "atr14")):
        return None
    e, atr = snap["last_close"], snap["atr14"]
    min_d = max(0.5 * atr, 0.0025 * e)
    if sides in ("long", "both") and e > snap["opening_range_high"]:
        stop = _down(min(e - min_d, max(snap["opening_range_low"], e - atr)))
        sig = {"side": "BUY", "entry": e, "stop": round(stop, 2), "target": round(_up(e + 2 * (e - stop)), 2)}
    elif sides in ("short", "both") and e < snap["opening_range_low"]:
        stop = _up(max(e + min_d, min(snap["opening_range_high"], e + atr)))
        sig = {"side": "SELL", "entry": e, "stop": round(stop, 2), "target": round(_down(e - 2 * (stop - e)), 2)}
    else:
        return None
    return sig if not check(snap, sig["side"], sig["entry"], sig["stop"], sig["target"]) else None
