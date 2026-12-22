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

from trading import backtest, core, db, indicators, metrics, plans, proposals, research, review  # noqa: E402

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
def compute_indicators(symbol: str, candles: list[Any], prev_day_candles: list[Any] | None = None) -> dict:
    """Compute VWAP, EMA9, EMA21, RSI14, ATR14, recent highs/lows, trend and the
    latest candle's time (last_candle_time) from 5-minute candles, oldest first,
    and store the result as a snapshot. Returns snapshot_id: a trade proposal
    must reference it.
    candles: today's candles. prev_day_candles: the previous trading day's
    candles, which seed EMA/RSI/ATR so they are ready early in the day.
    Each candle is [timestamp, open, high, low, close, volume] or a dict with
    those keys. Pass the candles exactly as the Groww tool returned them."""
    result = indicators.summarize(candles, prev_day_candles)
    try:  # keep every candle for replay tests and backtests
        db.record_candles(symbol, indicators.to_rows(prev_day_candles) + indicators.to_rows(candles))
    except Exception:
        pass
    sid = db.add_snapshot(core.now_ist().isoformat(timespec="seconds"), symbol, result)
    return {"snapshot_id": sid, "symbol": symbol.upper(), **result}


@mcp.tool()
def save_stock_brief(brief: dict[str, Any]) -> dict:
    """Save today's research brief for one watchlist stock (see CLAUDE.md,
    section R, for the format). Every event, news item and checked page needs a
    source link from an approved research site. A stock with results or another
    company event today, a surveillance/ban flag, or a large gap must have
    trade_today false. After the open, a brief may only get stricter."""
    return research.save(core.load_config(), brief, core.now_ist())


@mcp.tool()
def get_stock_briefs() -> dict:
    """Today's latest research brief for each stock that has one."""
    briefs = db.get_briefs(core.now_ist().date().isoformat())
    return briefs or {"briefs": None, "note": "No briefs today yet. Do the research (CLAUDE.md, section R)."}


@mcp.tool()
def save_daily_plan(plan: dict[str, Any]) -> dict:
    """Save today's pre-market plan (see CLAUDE.md for the format): regime,
    market_notes, max_trades, and per watchlist symbol whether it is tradeable,
    allowed_setups and sides. After the market opens, a revision may only make
    the plan stricter."""
    return plans.save(core.load_config(), plan, core.now_ist())


@mcp.tool()
def get_daily_plan() -> dict:
    """Today's plan (latest revision), or a note that there is none yet."""
    plan = db.get_plan(core.now_ist().date().isoformat())
    return plan or {"plan": None, "note": "No plan for today yet. Make one with save_daily_plan."}


@mcp.tool()
def size_position(entry_price: float, stop_loss: float) -> dict:
    """Largest quantity allowed by the risk rules for this entry and stop."""
    cfg, state, _ = _ctx()
    return core.size_position(cfg, state, entry_price, stop_loss)


@mcp.tool()
def propose_trade(symbol: str, side: str, setup: str, quantity: int, entry_price: float,
                  stop_loss: float, target: float, snapshot_id: int, confidence: str,
                  reason: str) -> dict:
    """Propose one paper trade. side is BUY (long) or SELL (short); setup is an
    approved strategy (e.g. trend_pullback); entry_price is the last traded price
    you just read from Groww; snapshot_id comes from compute_indicators for this
    symbol; confidence is low, medium or high; reason names the indicator values.
    The code checks the risk rules, today's plan and the strategy rules.
    Returns proposal_id if approved, or the list of violations."""
    cfg, state, now = _ctx()
    return proposals.propose(cfg, state, dict(
        symbol=symbol, side=side, setup=setup, quantity=quantity, entry_price=entry_price,
        stop_loss=stop_loss, target=target, snapshot_id=snapshot_id, confidence=confidence,
        reason=reason), now)


@mcp.tool()
def enter_trade(proposal_id: int) -> dict:
    """Execute an approved trade proposal (paper). The proposal is checked again;
    it must be unused and younger than proposal_ttl_minutes."""
    cfg, state, now = _ctx()
    return proposals.execute(cfg, state, proposal_id, now)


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


@mcp.tool()
def lookup_history(symbol: str, setup: str | None = None, side: str | None = None) -> dict:
    """Past trades (last 60 days) for this stock, this stock + setup + side, and
    the setup across all stocks; recent mistakes from reviews that mention the
    stock; and the approved lessons. Required before proposing a trade in a
    stock (within 30 minutes)."""
    return review.history(core.load_config(), symbol, setup, side, core.now_ist())


@mcp.tool()
def get_lessons() -> dict:
    """Lessons the human has approved (follow them as guidance), and how many
    proposed lessons are waiting for the human."""
    return {"approved": [{"id": l["id"], "text": l["text"]} for l in db.get_lessons("approved")],
            "proposed_waiting": len(db.get_lessons("proposed"))}


@mcp.tool()
def get_day_review_facts(day: str | None = None) -> dict:
    """Facts for the end-of-day review (default today): plan, briefs, every
    trade with how far price moved for/against it and what happened after the
    exit, rejected proposals by type, hook blocks, approved lessons."""
    return review.facts(core.load_config(), day or core.now_ist().date().isoformat())


@mcp.tool()
def save_day_review(review_data: dict[str, Any]) -> dict:
    """Save the end-of-day review (CLAUDE.md, section C). Allowed after 15:30
    with no open positions. Needs summary, trade_verdicts for every trade,
    lessons_checked for every approved lesson, and optionally mistakes,
    went_well, notes_for_human and up to 3 proposed_lessons with evidence
    (trade or proposal ids). Claims about trades not in the journal are rejected."""
    return review.save(core.load_config(), review_data, core.now_ist())


@mcp.tool()
def store_historical_candles(symbol: str, candles: list[Any]) -> dict:
    """Store past 5-minute candles (from Groww) for backtests and replays.
    Each candle is [timestamp, open, high, low, close, volume] or a dict with
    those keys. Re-storing the same candles is harmless."""
    rows = indicators.to_rows(candles)
    return {"stored": db.record_candles(symbol, rows), "skipped": len(candles) - len(rows)}


@mcp.tool()
def run_backtest(strategy: str, symbols: list[str] | None = None, start: str | None = None,
                 end: str | None = None, split: str | None = None, sides: str = "both") -> dict:
    """Backtest a strategy (built-in, or a draft in research/strategies/<name>.py)
    on stored candles. start/end/split are YYYY-MM-DD; split is the first
    out-of-sample day. Returns the summary, in/out-of-sample results and the
    last 20 trades. Results after charges; see trading/backtest.py for fill rules."""
    cfg = core.load_config()
    r = backtest.run(cfg, strategy, symbols or cfg["watchlist"], start, end, split, sides)
    if "trades" in r:
        r["trades"] = r["trades"][-20:]
    return r


@mcp.tool()
def evaluate_agent(start: str, end: str) -> dict:
    """Failure-mode report for the agent between two dates (YYYY-MM-DD):
    proposal rejections by type, hook blocks, stale data, tool errors, tool calls
    per cycle, research coverage and net P&L."""
    return metrics.evaluate(start, end)


if __name__ == "__main__":
    mcp.run()
