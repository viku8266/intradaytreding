"""Indicator math done in code, so the model doesn't do arithmetic by eye."""
from __future__ import annotations

from typing import Any


def _bar(c: Any) -> tuple[float, float, float, float, float]:
    """Accept [ts, open, high, low, close, volume] or a dict with those keys."""
    if isinstance(c, dict):
        g = lambda *ks: next(float(c[k]) for k in ks if k in c and c[k] is not None)  # noqa: E731
        return g("open", "o"), g("high", "h"), g("low", "l"), g("close", "c"), g("volume", "v")
    return float(c[1]), float(c[2]), float(c[3]), float(c[4]), float(c[5])


def ema(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    k = 2 / (period + 1)
    e = sum(values[:period]) / period
    for x in values[period:]:
        e = x * k + e * (1 - k)
    return e


def rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) <= period:
        return None
    gains, losses = [], []
    for a, b in zip(closes, closes[1:]):
        d = b - a
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    avg_g = sum(gains[:period]) / period
    avg_l = sum(losses[:period]) / period
    for g, l in zip(gains[period:], losses[period:]):
        avg_g = (avg_g * (period - 1) + g) / period
        avg_l = (avg_l * (period - 1) + l) / period
    if avg_l == 0:
        return 100.0
    return 100 - 100 / (1 + avg_g / avg_l)


def atr(bars: list[tuple], period: int = 14) -> float | None:
    if len(bars) <= period:
        return None
    trs = []
    for prev, cur in zip(bars, bars[1:]):
        _, h, l, _, _ = cur
        pc = prev[3]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    a = sum(trs[:period]) / period
    for tr in trs[period:]:
        a = (a * (period - 1) + tr) / period
    return a


def _time_of(c: Any):
    if isinstance(c, dict):
        for k in ("timestamp", "time", "ts", "datetime", "date", "t"):
            if k in c:
                return c[k]
        return None
    return c[0] if len(c) > 5 else None


def to_rows(candles: list[Any]) -> list[tuple]:
    """(iso_time, open, high, low, close, volume) for candles whose time can be read."""
    from trading.core import parse_time

    rows = []
    for c in candles or []:
        try:
            t = parse_time(_time_of(c))
            if t is not None:
                rows.append((t.isoformat(timespec="minutes"), *_bar(c)))
        except (TypeError, ValueError, IndexError, StopIteration):
            continue
    return rows


def summarize(candles: list[Any], prev_day_candles: list[Any] | None = None) -> dict:
    """candles: today's intraday bars, oldest first.
    prev_day_candles: the previous trading day's bars (same interval), oldest first.
    They seed EMA, RSI, ATR and the volume average, so those are ready from the
    first candles of the day. VWAP, day high/low and recent highs/lows use today only."""
    today = [_bar(c) for c in candles]
    prev = [_bar(c) for c in (prev_day_candles or [])]
    if len(today) < 3:
        return {"error": f"need at least 3 candles from today, got {len(today)}"}
    series = prev + today
    if len(series) < 22:
        return {"error": f"need at least 22 candles including the previous day, got {len(series)}; "
                         "pass prev_day_candles"}
    bars = today
    closes = [b[3] for b in series]
    pv = sum((b[1] + b[2] + b[3]) / 3 * b[4] for b in bars)
    vol = sum(b[4] for b in bars)
    last = bars[-1]
    vols = [b[4] for b in series[-21:-1]]
    r = lambda x: None if x is None else round(x, 2)  # noqa: E731
    e9, e21 = ema(closes, 9), ema(closes, 21)
    vwap = pv / vol if vol else None
    trend = "unclear"
    if e9 and e21 and vwap:
        if last[3] > vwap and e9 > e21:
            trend = "up"
        elif last[3] < vwap and e9 < e21:
            trend = "down"
    from trading.core import parse_time  # local import: core imports nothing from here

    t = parse_time(_time_of(candles[-1]))
    return {
        "bars_today": len(bars),
        "bars_prev_day": len(prev),
        "last_candle_time": t.isoformat(timespec="minutes") if t else None,
        "last_close": r(last[3]),
        "last_candle": "green" if last[3] > last[0] else "red" if last[3] < last[0] else "doji",
        "vwap": r(vwap),
        "ema9": r(e9),
        "ema21": r(e21),
        "rsi14": r(rsi(closes)),
        "atr14": r(atr(series)),
        "day_high": r(max(b[1] for b in bars)),
        "day_low": r(min(b[2] for b in bars)),
        "low_last3": r(min(b[2] for b in bars[-3:])),
        "high_last3": r(max(b[1] for b in bars[-3:])),
        "opening_range_high": r(max(b[1] for b in bars[:3])),   # first 15 minutes
        "opening_range_low": r(min(b[2] for b in bars[:3])),
        "volume_vs_avg20": r(last[4] / (sum(vols) / len(vols))) if vols and sum(vols) else None,
        "trend": trend,
    }
