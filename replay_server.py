"""Replay data server: stands in for the Groww MCP server during a replay.

Serves candles recorded in state/agent.db (table candles), but only those that
had finished by the simulated time in TRADING_CLOCK_FILE, so the agent can't
see the future. Read-only. Started by tools/replay.py under the name `groww`.
"""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcp.server.fastmcp import FastMCP  # noqa: E402

from trading import core, db  # noqa: E402

BAR = timedelta(minutes=5)
mcp = FastMCP("groww")


def _finished(symbol: str, day: str) -> list[list]:
    now = core.now_ist()
    rows = db.get_candles(symbol, day)
    return [list(r) for r in rows if core.parse_time(r[0]) + BAR <= now]


@mcp.tool()
def get_historical_candles(symbol: str, date: str, interval_minutes: int = 5) -> dict:
    """5-minute candles for one NSE stock (or NIFTY) on one date (YYYY-MM-DD),
    oldest first, as [time, open, high, low, close, volume]. For today, only
    candles that have already finished."""
    if interval_minutes != 5:
        return {"error": "only 5-minute candles are recorded"}
    today = core.now_ist().date().isoformat()
    if date > today:
        return {"error": "that date is in the future"}
    candles = _finished(symbol, date) if date == today else [list(r) for r in db.get_candles(symbol, date)]
    return {"symbol": symbol.upper(), "date": date, "candles": candles}


@mcp.tool()
def get_ltp(symbol: str) -> dict:
    """Last traded price: the close of the latest finished 5-minute candle today."""
    candles = _finished(symbol, core.now_ist().date().isoformat())
    if not candles:
        return {"error": f"no data for {symbol} yet today"}
    last = candles[-1]
    return {"symbol": symbol.upper(), "ltp": last[4], "as_of": core.parse_time(last[0]).__add__(BAR).isoformat()}


@mcp.tool()
def get_previous_trading_day(date: str) -> dict:
    """The most recent date before `date` that has recorded candles."""
    with db.closing(db.connect()) as conn:
        row = conn.execute("SELECT MAX(substr(ts, 1, 10)) FROM candles WHERE substr(ts, 1, 10) < ?", (date,)).fetchone()
    return {"date": row[0] if row else None}


if __name__ == "__main__":
    mcp.run()
