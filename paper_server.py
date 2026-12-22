"""Paper broker MCP server. Claude Code talks to it as the `paper` server.

Simulates intraday trades with the risk rules from trading/core.py. Prices come
from the Groww MCP server (read-only); no real order is ever sent from here.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcp.server.fastmcp import FastMCP  # noqa: E402

from trading import core, indicators  # noqa: E402

mcp = FastMCP("paper")


def _ctx():
    cfg = core.load_config()
    now = core.now_ist()
    return cfg, core.load_state(now), now


@mcp.tool()
def get_account() -> dict:
    """Current paper account: phase of the trading day, P&L, open positions,
    loss room left, trades left, and whether trading is halted. Call this first
    in every cycle."""
    cfg, state, now = _ctx()
    return core.account_summary(cfg, state, now)


@mcp.tool()
def compute_indicators(candles: list[Any], prev_day_candles: list[Any] | None = None) -> dict:
    """Compute VWAP, EMA9, EMA21, RSI14, ATR14, recent highs/lows, trend and the
    latest candle's time (last_candle_time) from 5-minute candles, oldest first.
    candles: today's candles. prev_day_candles: the previous trading day's
    candles, which seed EMA/RSI/ATR so they are ready early in the day.
    Each candle is [timestamp, open, high, low, close, volume] or a dict with
    those keys. Pass the candles exactly as the Groww tool returned them."""
    return indicators.summarize(candles, prev_day_candles)


@mcp.tool()
def size_position(entry_price: float, stop_loss: float) -> dict:
    """Largest quantity allowed by the risk rules for this entry and stop."""
    cfg, state, _ = _ctx()
    return core.size_position(cfg, state, entry_price, stop_loss)


@mcp.tool()
def enter_trade(symbol: str, side: str, quantity: int, entry_price: float,
                stop_loss: float, target: float, reason: str, data_as_of: str) -> dict:
    """Open a paper intraday position. side is BUY (long) or SELL (short).
    entry_price must be the last traded price you just read from Groww.
    data_as_of is the time of the latest candle you used (last_candle_time from
    compute_indicators); stale data is refused.
    Rejected with a list of violations if any risk rule fails."""
    cfg, state, now = _ctx()
    order = dict(symbol=symbol, side=side, quantity=quantity, entry_price=entry_price,
                 stop_loss=stop_loss, target=target, reason=reason, data_as_of=data_as_of)
    return core.enter_trade(cfg, state, order, now)


@mcp.tool()
def check_exits(market: dict[str, Any]) -> dict:
    """Close any position whose stop-loss or target was touched, and square off
    everything from the square-off time. market maps each open symbol to
    {"ltp": last price, "high": highest high, "low": lowest low, "as_of": time of
    the latest candle} over the candles since the position was opened (or since
    the last check). Symbols with stale or undated data are left alone and listed
    under stale_data."""
    cfg, state, now = _ctx()
    return core.check_exits(cfg, state, market, now)


@mcp.tool()
def exit_trade(symbol: str, price: float, reason: str) -> dict:
    """Close a paper position early at the given last traded price."""
    cfg, state, now = _ctx()
    return core.close_position(cfg, state, symbol, price, reason or "manual", now)


if __name__ == "__main__":
    mcp.run()
