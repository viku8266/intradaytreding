"""Backtest a strategy on stored 5-minute candles (state/agent.db, table candles).

Uses the same pieces as live trading: indicators.summarize for snapshots, the
strategy's signal + check, core.size_position for quantity, the config's limits
(entry window, trades per day, open positions, daily loss limit) and
core.order_charges. Deliberately conservative:
  - a signal on a candle's close fills at the NEXT candle's open, and is skipped
    if that open is more than 0.3% away;
  - a stop is filled at the stop, or at the open if the candle opens beyond it;
  - if one candle touches both stop and target, the stop counts first;
  - targets fill exactly at the target, never better;
  - open positions are closed at the close of the square-off candle.
No research briefs or daily plans exist for past days, so this measures the
strategy alone, on both sides unless told otherwise.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from trading import core, db, indicators, strategies

BAR_MINUTES = 5


def load_days(symbols: list[str], start: str | None = None, end: str | None = None) -> dict[str, dict[str, list]]:
    """{day: {symbol: [candle, ...]}} with candle = [iso_ts, o, h, l, c, v]."""
    out: dict[str, dict[str, list]] = defaultdict(dict)
    with db.closing(db.connect()) as conn:
        for sym in symbols:
            q = "SELECT ts, open, high, low, close, volume FROM candles WHERE symbol = ?"
            args: list = [sym.upper()]
            rows = conn.execute(q + " ORDER BY ts", args).fetchall()
            for r in rows:
                day = r[0][:10]
                if (start and day < start) or (end and day > end):
                    continue
                out[day].setdefault(sym.upper(), []).append(list(r))
    return dict(sorted(out.items()))


def _prev_days(symbols: list[str], first_day: str) -> dict[str, list]:
    """The last stored day before first_day for each symbol (to seed indicators)."""
    seed = {}
    with db.closing(db.connect()) as conn:
        for sym in symbols:
            row = conn.execute("SELECT MAX(substr(ts, 1, 10)) FROM candles WHERE symbol = ? AND substr(ts, 1, 10) < ?",
                               (sym.upper(), first_day)).fetchone()
            if row and row[0]:
                seed[sym.upper()] = [list(r) for r in db.get_candles(sym, row[0])]
    return seed


def _summary(trades: list[dict], days: list[str]) -> dict:
    wins = [t["net"] for t in trades if t["net"] > 0]
    losses = [t["net"] for t in trades if t["net"] <= 0]
    by_day = {d: 0.0 for d in days}
    for t in trades:
        by_day[t["day"]] = by_day.get(t["day"], 0.0) + t["net"]
    equity, peak, max_dd = 0.0, 0.0, 0.0
    for t in trades:
        equity += t["net"]
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    gross_win, gross_loss = sum(wins), -sum(losses)
    daily = [round(v, 2) for v in by_day.values()]
    return {
        "days": len(days),
        "days_traded": len({t["day"] for t in trades}),
        "trades": len(trades),
        "win_rate_pct": round(100 * len(wins) / len(trades), 1) if trades else 0.0,
        "gross_pnl": round(sum(t["pnl"] for t in trades), 2),
        "charges": round(sum(t["charges"] for t in trades), 2),
        "net_pnl": round(sum(t["net"] for t in trades), 2),
        "avg_win": round(gross_win / len(wins), 2) if wins else 0.0,
        "avg_loss": round(-gross_loss / len(losses), 2) if losses else 0.0,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else None,
        "expectancy_per_trade": round(sum(t["net"] for t in trades) / len(trades), 2) if trades else 0.0,
        "max_drawdown": round(max_dd, 2),
        "worst_day": min(daily) if daily else 0.0,
        "best_day": max(daily) if daily else 0.0,
        "losing_days": sum(1 for v in daily if v < 0),
        "days_hitting_loss_limit": 0,  # filled in by run()
    }


def run(cfg: dict, strategy: str, symbols: list[str], start: str | None = None, end: str | None = None,
        split: str | None = None, sides: str = "both", allow_drafts: bool = True) -> dict:
    strat = strategies.load(strategy, allow_drafts=allow_drafts)
    if strat is None:
        return {"error": f"strategy {strategy!r} not found (built-in or research/strategies/{strategy}.py)"}
    symbols = [s.upper() for s in symbols]
    days = load_days(symbols, start, end)
    if not days:
        return {"error": "no stored candles for those symbols and dates"}
    day_list = list(days)
    prev = _prev_days(symbols, day_list[0])
    entry_start, entry_end = core._hhmm(cfg["entry_start"]), core._hhmm(cfg["entry_end"])
    square = core._hhmm(cfg["square_off"])
    trades, skipped = [], defaultdict(int)
    halted_days = 0

    for day in day_list:
        bars = days[day]
        state = {"realized_pnl": 0.0, "charges": 0.0, "trades_today": 0, "positions": {}}
        halted = False
        pending: dict | None = None
        times = sorted({b[0] for sym_bars in bars.values() for b in sym_bars})
        index = {sym: {b[0]: i for i, b in enumerate(sym_bars)} for sym, sym_bars in bars.items()}

        for ts in times:
            bar_start = core.parse_time(ts)
            bar_end = (bar_start + timedelta(minutes=BAR_MINUTES)).time()

            # 1. fill a pending entry at this candle's open
            if pending and pending["symbol"] in bars and ts in index[pending["symbol"]]:
                p, pending = pending, None
                b = bars[p["symbol"]][index[p["symbol"]][ts]]
                o = b[1]
                if abs(o - p["entry"]) / p["entry"] > 0.003:
                    skipped["gap_at_fill"] += 1
                elif (p["side"] == "BUY" and o <= p["stop"]) or (p["side"] == "SELL" and o >= p["stop"]):
                    skipped["opened_beyond_stop"] += 1
                else:
                    size = core.size_position(cfg, state, o, p["stop"])
                    qty = size["quantity"]
                    risk = qty * abs(o - p["stop"])
                    if qty < 1 or risk + 2 * core.order_charges(cfg, qty * o) > core.loss_room(cfg, state):
                        skipped["no_size_or_loss_room"] += 1
                    else:
                        c_in = core.order_charges(cfg, qty * o)
                        state["charges"] += c_in
                        state["trades_today"] += 1
                        state["positions"][p["symbol"]] = {
                            "symbol": p["symbol"], "side": p["side"], "quantity": qty, "entry_price": o,
                            "stop_loss": p["stop"], "target": p["target"], "charges_in": c_in,
                            "opened_at": ts, "entry_index": index[p["symbol"]][ts]}

            # 2. exits on this candle
            for sym, pos in list(state["positions"].items()):
                if ts not in index.get(sym, {}):
                    continue
                _, o, h, l, c, _ = bars[sym][index[sym][ts]]
                stop, target, fill, why = pos["stop_loss"], pos["target"], None, None
                if pos["side"] == "BUY":
                    if o <= stop:
                        fill, why = o, "stop_loss"
                    elif l <= stop:
                        fill, why = stop, "stop_loss"
                    elif h >= target:
                        fill, why = target, "target"
                else:
                    if o >= stop:
                        fill, why = o, "stop_loss"
                    elif h >= stop:
                        fill, why = stop, "stop_loss"
                    elif l <= target:
                        fill, why = target, "target"
                if fill is None and bar_end >= square:
                    fill, why = c, "square_off"
                if fill is None:
                    continue
                sign = 1 if pos["side"] == "BUY" else -1
                pnl = round(sign * (fill - pos["entry_price"]) * pos["quantity"], 2)
                c_out = core.order_charges(cfg, pos["quantity"] * fill)
                state["realized_pnl"] += pnl
                state["charges"] += c_out
                del state["positions"][sym]
                charges = round(pos["charges_in"] + c_out, 2)
                trades.append({"day": day, "symbol": sym, "side": pos["side"], "quantity": pos["quantity"],
                               "entry_time": pos["opened_at"][11:16], "exit_time": ts[11:16],
                               "entry": pos["entry_price"], "exit": fill, "stop": stop, "target": target,
                               "exit_reason": why, "pnl": pnl, "charges": charges, "net": round(pnl - charges, 2)})
                if core.net_pnl(state) <= -cfg["daily_max_loss"]:
                    halted = True

            # 3. new signal on this candle's close (fills next candle)
            if halted or pending or not (entry_start <= bar_end < entry_end):
                continue
            if state["trades_today"] >= cfg["max_trades_per_day"] or len(state["positions"]) >= cfg["max_open_positions"]:
                continue
            for sym in symbols:
                if sym in state["positions"] or ts not in index.get(sym, {}):
                    continue
                today = bars[sym][: index[sym][ts] + 1]
                snap = indicators.summarize(today, prev.get(sym))
                if snap.get("error"):
                    continue
                sig = strat["signal"](snap, sides)
                if sig and not strat["check"](snap, sig["side"], sig["entry"], sig["stop"], sig["target"]):
                    pending = {"symbol": sym, **sig}
                    break

        halted_days += int(halted)
        for sym, sym_bars in bars.items():
            prev[sym] = sym_bars   # today seeds tomorrow

    result = {"strategy": strategy, "symbols": symbols, "from": day_list[0], "to": day_list[-1],
              "sides": sides, "summary": _summary(trades, day_list), "skipped_signals": dict(skipped),
              "trades": trades}
    result["summary"]["days_hitting_loss_limit"] = halted_days
    if split:
        ins = [d for d in day_list if d < split]
        outs = [d for d in day_list if d >= split]
        result["in_sample"] = _summary([t for t in trades if t["day"] < split], ins)
        result["out_of_sample"] = _summary([t for t in trades if t["day"] >= split], outs)
    return result


def text_report(r: dict) -> str:
    if r.get("error"):
        return r["error"]
    lines = [f"Backtest {r['strategy']} on {', '.join(r['symbols'])}, {r['from']} to {r['to']} (sides: {r['sides']})"]

    def block(name, s):
        pf = "-" if s["profit_factor"] is None else s["profit_factor"]
        lines.append(f"\n{name}: {s['trades']} trades over {s['days']} days ({s['days_traded']} with trades)")
        lines.append(f"  net Rs {s['net_pnl']:.2f} (gross {s['gross_pnl']:.2f}, charges {s['charges']:.2f}), "
                     f"win rate {s['win_rate_pct']}%, profit factor {pf}")
        lines.append(f"  avg win {s['avg_win']:.2f}, avg loss {s['avg_loss']:.2f}, expectancy {s['expectancy_per_trade']:.2f}/trade")
        lines.append(f"  max drawdown {s['max_drawdown']:.2f}, worst day {s['worst_day']:.2f}, "
                     f"losing days {s['losing_days']}, days at loss limit {s.get('days_hitting_loss_limit', 0)}")

    block("All days", r["summary"])
    if "in_sample" in r:
        block("In-sample", r["in_sample"])
        block("Out-of-sample", r["out_of_sample"])
    if r["skipped_signals"]:
        lines.append(f"\nSkipped signals: {r['skipped_signals']}")
    if r["summary"]["trades"] < 30:
        lines.append("\nNote: fewer than 30 trades. Too few to judge the strategy; record more days.")
    return "\n".join(lines)
