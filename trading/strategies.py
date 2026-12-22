"""Strategies as code. Each has:
  check(snap, side, entry, stop, target) -> list of failed rules (used live and in backtests)
  signal(snap, sides) -> {"side", "entry", "stop", "target"} or None (used by the backtester)

A strategy here is only a *candidate*. It may trade (live or paper) only when its
name is in `approved_strategies` in config.json, which only the human edits,
after a backtest and paper trading (PLAN.md, strategy pipeline).

Draft strategies Claude writes for testing go in research/strategies/<name>.py
(defining check and signal); the backtester can load them, trading never does.
"""
from __future__ import annotations

import importlib.util
import math
from pathlib import Path

TOL = 1e-6
TICK = 0.05
DRAFTS = Path(__file__).resolve().parent.parent / "research" / "strategies"


def round_down(x: float) -> float:
    return math.floor(x / TICK + 1e-9) * TICK


def round_up(x: float) -> float:
    return math.ceil(x / TICK - 1e-9) * TICK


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


def _trend_pullback_signal(snap: dict, sides: str = "both") -> dict | None:
    """The trade trend_pullback would propose on this snapshot, if any."""
    if any(snap.get(k) is None for k in ("last_close", "atr14", "low_last3", "high_last3", "trend")):
        return None
    entry, atr = snap["last_close"], snap["atr14"]
    dist = max(0.5 * atr, 0.0025 * entry)
    if snap["trend"] == "up" and sides in ("long", "both"):
        stop = round_down(min(snap["low_last3"] - TICK, entry - dist))
        target = round_up(entry + 2 * (entry - stop))
        side = "BUY"
    elif snap["trend"] == "down" and sides in ("short", "both"):
        stop = round_up(max(snap["high_last3"] + TICK, entry + dist))
        target = round_down(entry - 2 * (stop - entry))
        side = "SELL"
    else:
        return None
    sig = {"side": side, "entry": entry, "stop": round(stop, 2), "target": round(target, 2)}
    return sig if not _trend_pullback(snap, side, entry, sig["stop"], sig["target"]) else None


STRATEGIES = {
    "trend_pullback": {"check": _trend_pullback, "signal": _trend_pullback_signal},
}


def load(name: str, allow_drafts: bool = False) -> dict | None:
    """Built-in strategy by name, or (backtests only) a draft from research/strategies/."""
    if name in STRATEGIES:
        return STRATEGIES[name]
    if not allow_drafts or not name.isidentifier():
        return None
    path = DRAFTS / f"{name}.py"
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location(f"draft_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not (callable(getattr(mod, "check", None)) and callable(getattr(mod, "signal", None))):
        raise ValueError(f"draft {path} must define check() and signal()")
    return {"check": mod.check, "signal": mod.signal}


def approved(cfg: dict) -> list[str]:
    return [n for n in cfg.get("approved_strategies", []) if n in STRATEGIES]


def check(setup: str, snap: dict, side: str, entry: float, stop: float, target: float,
          cfg: dict | None = None) -> list[str]:
    strat = STRATEGIES.get(setup)
    if strat is None:
        return [f"unknown setup {setup!r}; known: {', '.join(STRATEGIES)}"]
    if cfg is not None and setup not in approved(cfg):
        return [f"setup {setup!r} is not in approved_strategies in config.json (the human approves strategies)"]
    return strat["check"](snap, side, entry, stop, target)
